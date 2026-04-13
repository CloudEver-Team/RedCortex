"""Layered multi-agent architecture implementation."""

from __future__ import annotations

import json
import logging
import traceback
from pathlib import Path
from typing import Any, Optional

from src.agents.prompt_loader import render_runtime_prompt
from src.core.agent_registry import (
    ATTACK_SURFACE_MAPPER_AGENT,
    EVIDENCE_VERIFICATION_AGENT,
    PLANNER_AGENT,
    SUPERVISOR_AGENT,
    WRITEUP_SUBMISSION_AGENT,
    AgentSpec,
    build_agent_catalog,
    get_agent_spec,
    get_routable_agents_for_names,
)
from src.core.agent_tool_profiles import build_execute_code_env
from src.core.arena_profiles import get_arena_allowed_routable_agents, get_arena_prompt, get_arena_role_guidance
from src.core.config import DEFAULT_MODEL
from src.core.knowledge_tool import build_knowledge_tool_guidance
from src.core.llm_runtime import LLMTool, MCPOnlyWorkerLLMAgent, ReadOnlyLLMAgent, run_sync_in_thread
from src.core.project_paths import DEFAULT_RUNTIME_DIR, PROJECT_ROOT
from src.core.run_events import emit_agent_output, emit_workflow_progress
from src.core.sandbox_session import build_worker_sandbox_session_name, cleanup_worker_sandbox_session

logger = logging.getLogger(__name__)

DEFAULT_TOPOLOGY_FILE = PROJECT_ROOT / "src" / "file" / "topology.md"


def _resolve_prompt_file(cwd: Path, prompt_filename: str) -> Path:
    for candidate in (cwd / prompt_filename, cwd / "system_prompt.md", cwd / "CLAUDE.md"):
        if candidate.is_file():
            return candidate
    raise FileNotFoundError(f"no prompt file found under {cwd}")


def _stringify_context(context: Optional[Any]) -> str:
    if context is None:
        return ""
    if isinstance(context, str):
        return context.strip()
    return str(context).strip()


_TOOLSET_API_REFERENCE = """\
Execute Python code in the sandbox MCP kernel.
Inside the kernel, `import toolset` exposes the following helpers.**务必优先使用 toolset API，而不是裸写 requests / subprocess。**

## toolset.pentest.http — HTTP 请求与对比
```python
import toolset

# 发送单次 HTTP 请求（自动处理 Cookie/重定向/编码）
r = toolset.pentest.http.request(
    url="http://target/api/user",
    method="POST",                   # GET|POST|PUT|DELETE|PATCH|OPTIONS
    headers={"Authorization": "Bearer xxx"},
    data={"id": 1},                  # str 或 dict
    timeout=10,
    raw_mode=False,                  # True 返回原始 bytes
    engine="ctf",                    # 默认 ctf；可选 requests
)

# 对比两个请求的响应差异（权限越权/逻辑对比）
diff = toolset.pentest.http.response_diff(
    baseline_request={"url": "http://target/api/user/1", "method": "GET", "headers": {"Cookie": "admin_session"}},
    candidate_request={"url": "http://target/api/user/1", "method": "GET", "headers": {"Cookie": "guest_session"}},
)

# 参数模糊测试（对 {fuzz} 占位符进行遍历）
result = toolset.pentest.http.fuzz(params={
    "url": "http://target/api/item/{fuzz}",
    "wordlist": ["1","2","../etc/passwd","{{7*7}}"],
})

# 竞态条件并发请求
race_result = toolset.pentest.http.race(
    url="http://target/api/transfer",
    method="POST",
    data='{"amount":1}',
    headers='{"Cookie":"session=abc"}',
    concurrent_count=10,
)
```

## toolset.pentest.scan — 扫描与漏洞研究
```python
import toolset

# Nmap 端口/服务扫描
r = toolset.pentest.scan.nmap(
    target="10.0.0.1",
    ports="80,443,8080",             # 空=默认端口
    scan_type="service",             # service|quick|full|udp
    scripts="http-title",            # NSE 脚本（可选）
    extra_args="--min-rate=1000",
)

# 目录/内容发现
r = toolset.pentest.scan.dirsearch(
    url="http://target",
    extensions="php,html,js,txt",
    extra_args="",
)

# Nuclei 漏洞扫描
r = toolset.pentest.scan.nuclei(
    target="http://target",
    templates="",                    # 空=全部；或指定模板路径/tag
    severity="critical,high",        # 空=全部
    tags="cve",                      # 空=全部
    timeout=180,
    rate_limit=150,
    concurrency=25,
)

# 搜索公开 Exploit
r = toolset.pentest.scan.search_exploit(keywords="apache 2.4.49", cve_id="CVE-2021-41773", max_results=10)

# 查看 Exploit 代码
r = toolset.pentest.scan.view_exploit(edb_id="12345", max_lines=200)
```

## toolset.pentest.payload — Payload 变形
```python
import toolset

decoded = toolset.pentest.payload.base64_decode("YWRtaW4=")
obfuscated = toolset.pentest.payload.js_obfuscate("alert(1)")
chain = toolset.pentest.payload.php_filter_chain("<?php system($_GET['cmd']);?>")
```

## toolset.pentest.oob — Out-of-Band 回调服务器
```python
import toolset

# 启动临时 OOB 回调服务器
srv = toolset.pentest.oob.start_server(
    routes=[{"path": "/callback", "response": "ok"}],
    port=8888,   # 可选，不填自动分配
)
server_id = srv["server_id"]
callback_url = srv["url"]   # 用于注入到 payload

# 检查是否收到回调
logs = toolset.pentest.oob.logs(server_id=server_id)

# 用完关闭
toolset.pentest.oob.stop_server(server_id=server_id)
```

## toolset.pentest.ad — AD/域/SMB/LDAP
```python
import toolset

# SMB 枚举
r = toolset.pentest.ad.smb_enum(target="10.0.0.1", username="admin", password="pass", domain="CORP")

# LDAP 查询
r = toolset.pentest.ad.ldap_search(
    target="10.0.0.1",
    base_dn="DC=corp,DC=local",
    bind_dn="CN=admin,DC=corp,DC=local",
    password="pass",
    query_filter="(objectClass=user)",
    attributes="cn,memberOf",
)

# Kerberos 用户枚举
r = toolset.pentest.ad.kerberos_user_enum(domain="corp.local", dc="10.0.0.1", usernames="admin,guest,svc_sql")
```

## toolset.terminal — 交互式终端（用于需要交互/持久会话/长时间运行的工具）
```python
import toolset
import time

# 创建终端会话
sid = toolset.terminal.new_session()

# 执行命令（enter=True 自动回车）
output = toolset.terminal.send_keys(session_id=sid, keys="nmap -sV 10.0.0.1", enter=True)

# 等待执行完成后读取更多输出
time.sleep(5)
output = toolset.terminal.get_output(session_id=sid)

# 发送 Ctrl+C 中断
toolset.terminal.send_keys(session_id=sid, keys="C-c", enter=False)

# 列出/关闭会话
sessions = toolset.terminal.list_sessions()
toolset.terminal.kill_session(session_id=sid)
```

## 选择指南
- **简单 HTTP 请求/对比/IDOR/越权** → `toolset.pentest.http.request` / `response_diff`
- **端口扫描/服务识别** → `toolset.pentest.scan.nmap`
- **目录扫描/路径爆破** → `toolset.pentest.scan.dirsearch`
- **已知漏洞扫描** → `toolset.pentest.scan.nuclei`
- **需要交互式 shell / 长时间运行工具（sqlmap, netexec, impacket）** → `toolset.terminal`
- **SSRF/XXE/RCE 回调验证** → `toolset.pentest.oob`
- **域环境枚举** → `toolset.pentest.ad`
- **Payload 编码/变形** → `toolset.pentest.payload`
"""


def _build_execute_code_tool(session_name: str, *, agent_name: str = "", tool_profile: str = "", arena_id: str = "") -> LLMTool:
    async def _execute_code(arguments: dict[str, Any]) -> Any:
        from service.python_executor_mcp import python_executor

        code = str(arguments.get("code", "")).rstrip()
        timeout = int(arguments.get("timeout") or 30)
        python_executor.configure_session_environment(
            session_name,
            build_execute_code_env(agent_name, tool_profile, arena_id),
        )
        return await run_sync_in_thread(
            python_executor.execute_code,
            session_name,
            code,
            timeout,
        )

    return LLMTool(
        name="mcp__sandbox__execute_code",
        description=_TOOLSET_API_REFERENCE,
        parameters={
            "type": "object",
            "properties": {
                "code": {"type": "string", "description": "Python code to run in the stateful sandbox kernel."},
                "timeout": {
                    "type": "integer",
                    "description": "Maximum runtime in seconds.",
                    "minimum": 1,
                    "maximum": 300,
                },
            },
            "required": ["code"],
            "additionalProperties": False,
        },
        handler=_execute_code,
    )


def _build_knowledge_search_tool() -> LLMTool:
    async def _knowledge_search(arguments: dict[str, Any]) -> Any:
        from src.core.knowledge_search import search_knowledge

        return await run_sync_in_thread(
            search_knowledge,
            query=str(arguments.get("query", "")).strip(),
            task_context=str(arguments.get("task_context", "")).strip(),
            max_docs=int(arguments.get("max_docs") or 3),
            sources=arguments.get("sources"),
        )

    return LLMTool(
        name="mcp__sandbox__knowledge_search",
        description="Search the local knowledge base. Explicitly specify ht / hth / patt / skill in sources.",
        parameters={
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "What you want to search in the local knowledge base."},
                "task_context": {"type": "string", "description": "Optional task-specific context used to improve ranking."},
                "max_docs": {"type": "integer", "description": "Maximum number of documents to return.", "minimum": 1, "maximum": 3},
                "sources": {"type": "string", "description": "Required source selector. Explicitly specify ht / hth / patt / skill, or a comma-separated combination."},
            },
            "required": ["query", "sources"],
            "additionalProperties": False,
        },
        handler=_knowledge_search,
    )


def _build_tools_for_spec(spec: AgentSpec, session_name: str = "", arena_id: str = "") -> list[LLMTool]:
    tools: list[LLMTool] = []
    if spec.use_execute_code:
        tools.append(
            _build_execute_code_tool(
                session_name,
                agent_name=spec.name,
                tool_profile=spec.tool_profile,
                arena_id=arena_id,
            )
        )
    if spec.use_knowledge_search:
        tools.append(_build_knowledge_search_tool())
    return tools


def _build_knowledge_role(spec: AgentSpec) -> str:
    if spec.name == "recon-agent":
        return "recon_worker"
    if spec.role in {"control", "analysis"}:
        return "path_planner"
    return "exploit_worker"


class _BasePromptAgent:
    def __init__(self, *, spec: AgentSpec, cwd: str | Path, system_prompt: str, tools: list[LLMTool] | None = None, max_turns: int | None = None) -> None:
        self.spec = spec
        self.agent_name = spec.name
        if tools:
            self.runner = MCPOnlyWorkerLLMAgent(
                agent_name=self.agent_name,
                system_prompt=system_prompt,
                model=DEFAULT_MODEL,
                max_turns=max_turns,
                tools=tools,
            )
        else:
            self.runner = ReadOnlyLLMAgent(
                agent_name=self.agent_name,
                system_prompt=system_prompt,
                model=DEFAULT_MODEL,
            )

    async def run(self, prompt: str) -> str:
        try:
            return await self.runner.run(prompt)
        except Exception:
            emit_agent_output(self.agent_name, traceback.format_exc().rstrip())
            logger.exception("Agent %s failed while processing prompt", self.agent_name)
            raise


class SupervisorAgent(_BasePromptAgent):
    def __init__(
        self,
        cwd: str | Path,
        topology_file: str | Path = DEFAULT_TOPOLOGY_FILE,
        arena_guidance: str = "",
        arena_id: str = "",
    ) -> None:
        cwd_path = Path(cwd)
        prompt_file = _resolve_prompt_file(cwd_path, SUPERVISOR_AGENT.prompt_filename)
        prompt = render_runtime_prompt(
            prompt_file,
            {
                "topology_file": str(Path(topology_file).resolve()),
                "arena_guidance": arena_guidance or get_arena_prompt(""),
                "arena_role_guidance": get_arena_role_guidance(arena_id, "supervisor"),
                "routable_agent_names": build_agent_catalog(
                    get_routable_agents_for_names(get_arena_allowed_routable_agents(arena_id)).values()
                ),
                "knowledge_guidance": build_knowledge_tool_guidance("path_planner", arena_id),
            },
        )
        super().__init__(
            spec=SUPERVISOR_AGENT,
            cwd=cwd,
            system_prompt=prompt,
            tools=_build_tools_for_spec(SUPERVISOR_AGENT, arena_id=arena_id),
            max_turns=10,
        )


class AttackSurfaceMapperAgent(_BasePromptAgent):
    def __init__(self, cwd: str | Path, topology_file: str | Path = DEFAULT_TOPOLOGY_FILE, arena_guidance: str = "", arena_id: str = "") -> None:
        cwd_path = Path(cwd)
        prompt_file = _resolve_prompt_file(cwd_path, ATTACK_SURFACE_MAPPER_AGENT.prompt_filename)
        prompt = render_runtime_prompt(
            prompt_file,
            {
                "topology_file": str(Path(topology_file).resolve()),
                "arena_guidance": arena_guidance or get_arena_prompt(""),
                "arena_role_guidance": get_arena_role_guidance(arena_id, "mapper"),
                "knowledge_guidance": build_knowledge_tool_guidance("path_planner", arena_id),
            },
        )
        super().__init__(
            spec=ATTACK_SURFACE_MAPPER_AGENT,
            cwd=cwd,
            system_prompt=prompt,
            tools=_build_tools_for_spec(ATTACK_SURFACE_MAPPER_AGENT, arena_id=arena_id),
            max_turns=8,
        )


class PlannerAgent(_BasePromptAgent):
    def __init__(
        self,
        cwd: str | Path,
        topology_file: str | Path = DEFAULT_TOPOLOGY_FILE,
        arena_guidance: str = "",
        arena_id: str = "",
    ) -> None:
        cwd_path = Path(cwd)
        prompt_file = _resolve_prompt_file(cwd_path, PLANNER_AGENT.prompt_filename)
        prompt = render_runtime_prompt(
            prompt_file,
            {
                "topology_file": str(Path(topology_file).resolve()),
                "arena_guidance": arena_guidance or get_arena_prompt(""),
                "arena_role_guidance": get_arena_role_guidance(arena_id, "planner"),
                "knowledge_guidance": build_knowledge_tool_guidance("path_planner", arena_id),
                "owner_agent_names": build_agent_catalog(
                    get_routable_agents_for_names(get_arena_allowed_routable_agents(arena_id)).values()
                ),
            },
        )
        super().__init__(
            spec=PLANNER_AGENT,
            cwd=cwd,
            system_prompt=prompt,
            tools=_build_tools_for_spec(PLANNER_AGENT, arena_id=arena_id),
            max_turns=8,
        )


class EvidenceVerificationAgent(_BasePromptAgent):
    def __init__(self, cwd: str | Path) -> None:
        cwd_path = Path(cwd)
        prompt_file = _resolve_prompt_file(cwd_path, EVIDENCE_VERIFICATION_AGENT.prompt_filename)
        prompt = prompt_file.read_text(encoding="utf-8").strip()
        super().__init__(
            spec=EVIDENCE_VERIFICATION_AGENT,
            cwd=cwd,
            system_prompt=prompt,
            tools=[],
            max_turns=None,
        )


class WriteupSubmissionAgent(_BasePromptAgent):
    def __init__(self, cwd: str | Path) -> None:
        cwd_path = Path(cwd)
        prompt_file = _resolve_prompt_file(cwd_path, WRITEUP_SUBMISSION_AGENT.prompt_filename)
        prompt = prompt_file.read_text(encoding="utf-8").strip()
        super().__init__(
            spec=WRITEUP_SUBMISSION_AGENT,
            cwd=cwd,
            system_prompt=prompt,
            tools=[],
            max_turns=None,
        )


class SpecialistWorkerAgent:
    """Route worker tasks to the corresponding capability/specialist runtime."""

    agent_name = "specialist-worker-router"

    def __init__(
        self,
        cwd_by_agent_name: dict[str, str | Path] | None = None,
        arena_guidance: str = "",
        arena_id: str = "",
    ) -> None:
        self.cwd_by_agent_name = {name: Path(path) for name, path in (cwd_by_agent_name or {}).items()}
        self.arena_guidance = arena_guidance or get_arena_prompt("")
        self.arena_id = str(arena_id or "").strip()

    def _load_worker_prompt(self, spec: AgentSpec, task_cwd: Path) -> str:
        prompt_file = _resolve_prompt_file(task_cwd, spec.prompt_filename)
        prompt = render_runtime_prompt(
            prompt_file,
            {
                "arena_guidance": self.arena_guidance,
                "knowledge_guidance": build_knowledge_tool_guidance(_build_knowledge_role(spec), self.arena_id),
            },
        )
        return prompt

    async def run_named_task(
        self,
        task_description: str,
        *,
        agent_name: str,
        context: Optional[Any] = None,
        branch_id: str = "",
        session_key: str = "",
        persist_session: bool = False,
        execution_scope: str = "",
    ) -> str:
        spec = get_agent_spec(agent_name)
        task_cwd = self.cwd_by_agent_name.get(agent_name)
        if task_cwd is None:
            raise ValueError(f"unknown worker runtime for agent: {agent_name}")

        sandbox_session_name = build_worker_sandbox_session_name(
            agent_name,
            branch_id=branch_id,
            session_key=session_key,
            persist=persist_session,
        )
        worker_runner = MCPOnlyWorkerLLMAgent(
            agent_name=agent_name,
            system_prompt=self._load_worker_prompt(spec, task_cwd),
            model=DEFAULT_MODEL,
            max_turns=None,
            task_reminder=task_description.strip(),
            execution_scope=execution_scope or session_key or branch_id or task_description[:80],
            tools=_build_tools_for_spec(spec, sandbox_session_name, self.arena_id),
        )

        pieces = [
            f"子agent身份: {spec.name}",
            f"子agent职责: {spec.description}",
        ]
        context_text = _stringify_context(context)
        if context_text:
            pieces.extend(["[当前全局渗透上下文]", context_text])
        pieces.extend(["[统一执行约束]", get_arena_role_guidance(self.arena_id or "", "worker")])
        pieces.extend(["[当前任务]", task_description.strip()])
        prompt = "\n".join(piece for piece in pieces if piece)

        try:
            emit_workflow_progress("node_started", agent_name=agent_name)
            response_text = await worker_runner.run(prompt)
        except Exception:
            emit_agent_output(agent_name, traceback.format_exc().rstrip())
            emit_workflow_progress("node_completed", agent_name=agent_name, data={"status": "error"})
            logger.exception("Agent %s failed while processing named task for %s", self.agent_name, agent_name)
            raise
        finally:
            cleanup_worker_sandbox_session(sandbox_session_name, persist=persist_session)

        if not response_text.strip():
            emit_agent_output(agent_name, f"RuntimeError: Agent {self.agent_name} returned no assistant text for {agent_name}")
            emit_workflow_progress("node_completed", agent_name=agent_name, data={"status": "error"})
            raise RuntimeError(f"Agent {self.agent_name} returned no assistant text for {agent_name}")

        emit_workflow_progress("node_completed", agent_name=agent_name, data={"status": "done"})
        return response_text


def build_verification_prompt(*, analysis_context: str, source_task: str, result_payload: dict[str, Any]) -> str:
    return "\n\n".join(
        section
        for section in (
            "[当前全局渗透上下文]",
            analysis_context.strip(),
            "[待裁决任务]",
            source_task.strip(),
            "[待裁决结果]",
            json.dumps(result_payload, ensure_ascii=False, indent=2, default=str),
        )
        if section
    )


def build_writeup_prompt(*, analysis_context: str, report_payload: dict[str, Any]) -> str:
    return "\n\n".join(
        section
        for section in (
            "[当前全局渗透上下文]",
            analysis_context.strip(),
            "[本轮结构化结果]",
            json.dumps(report_payload, ensure_ascii=False, indent=2, default=str),
        )
        if section
    )
