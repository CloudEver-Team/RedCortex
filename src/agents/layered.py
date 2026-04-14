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
from src.core.config import DEFAULT_MODEL, DECISION_MODEL, DECISION_BASE_URL, DECISION_API_KEY, DECISION_FORMAT, WORKER_BASE_URL, WORKER_API_KEY, WORKER_FORMAT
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


# ---------------------------------------------------------------------------
# Modular API reference fragments — assembled per-agent based on capabilities
# ---------------------------------------------------------------------------

_TOOLSET_DOC_COMMON = """\
Execute Python code in the sandbox kernel. `toolset` is **already imported**.
所有 toolset 函数返回 dict，通常包含:
- `"output"` / `"result"` / `"data"` — 主要结果数据
- `"error"` — 错误信息（如有）
- `"status_code"` — HTTP 状态码（仅 HTTP 请求）
用 `print(r)` 或 `print(json.dumps(r, indent=2))` 查看完整结构。

如果看到 `PermissionError` — **不要重试**，改用其他方法。

⚠️ 系统命令（nmap/curl/dirsearch/nuclei/sqlmap 等）请使用 `shell_exec` 工具，不要在此工具中调用。
此工具仅用于需要 Python 逻辑或 toolset 专属 API 的场景。
"""

_TOOLSET_DOC_HTTP = """\
## toolset.pentest.http — 结构化 HTTP 请求
```python
# 发送 HTTP 请求（自动处理 Cookie/重定向/编码）
r = toolset.pentest.http.request(
    url="http://target/api/user",
    method="POST",                   # GET|POST|PUT|DELETE|PATCH|OPTIONS
    headers={"Authorization": "Bearer xxx"},
    data={"id": 1},                  # str 或 dict
    timeout=10,
    raw_mode=False,                  # True 返回原始 bytes
    engine="ctf",                    # 默认 ctf；可选 requests
)

# 对比两个请求的响应差异（权限越权/IDOR检测）
diff = toolset.pentest.http.response_diff(
    baseline_request={"url": "http://target/api/user/1", "method": "GET", "headers": {"Cookie": "admin_session"}},
    candidate_request={"url": "http://target/api/user/1", "method": "GET", "headers": {"Cookie": "guest_session"}},
)

# 参数模糊测试（{fuzz} 占位符遍历）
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
"""

_TOOLSET_DOC_PAYLOAD = """\
## toolset.pentest.payload — Payload 编码/变形
```python
decoded = toolset.pentest.payload.base64_decode("YWRtaW4=")
obfuscated = toolset.pentest.payload.js_obfuscate("alert(1)")
chain = toolset.pentest.payload.php_filter_chain("<?php system($_GET['cmd']);?>")
```
"""

_TOOLSET_DOC_OOB = """\
## toolset.pentest.oob — Out-of-Band 回调服务器
```python
# 启动 OOB 回调服务器
srv = toolset.pentest.oob.start_server(
    routes=[{"path": "/callback", "response": "ok"}],
    port=8888,   # 可选，不填自动分配
)
server_id = srv["server_id"]
callback_url = srv["url"]   # 注入到 payload 中

# 检查是否收到回调
logs = toolset.pentest.oob.logs(server_id=server_id)

# 用完关闭
toolset.pentest.oob.stop_server(server_id=server_id)
```
"""

_TOOLSET_DOC_AD = """\
## toolset.pentest.ad — AD/域/SMB/LDAP/Kerberos
```python
# SMB 枚举（共享、权限）
r = toolset.pentest.ad.smb_enum(
    target="10.0.0.1", username="admin", password="pass", domain="CORP",
    extra_args="",  # 额外 smbclient 参数
)

# LDAP 查询（用户、组、策略）
r = toolset.pentest.ad.ldap_search(
    target="10.0.0.1",
    base_dn="DC=corp,DC=local",
    bind_dn="CN=admin,DC=corp,DC=local",
    password="pass",
    query_filter="(objectClass=user)",
    attributes="cn,memberOf",
    use_ssl=False,
)

# Kerberos 用户枚举
r = toolset.pentest.ad.kerberos_user_enum(
    domain="corp.local", dc="10.0.0.1",
    usernames="admin,guest,svc_sql",  # 逗号分隔，或指定 userlist 文件路径
)
```
"""

# Map capability → doc fragment
_CAPABILITY_TO_DOC: dict[str, str] = {
    "http_ops": _TOOLSET_DOC_HTTP,
    "payload_ops": _TOOLSET_DOC_PAYLOAD,
    "oob_ops": _TOOLSET_DOC_OOB,
    "ad_ops": _TOOLSET_DOC_AD,
}

# ---------------------------------------------------------------------------
# Shell exec tool description — per-agent CLI tool reference
# ---------------------------------------------------------------------------

_SHELL_EXEC_DOC = """\
在有状态的 shell 会话中执行系统命令。
会话保持 cd 路径、环境变量、进程状态。不指定 session_id 时使用默认会话。

**这是执行所有系统命令/CLI 工具的唯一方式。**不要在 execute_code 中用 subprocess 或 toolset.terminal。

## 可用 CLI 工具
| 工具 | 用途 | 示例 |
|------|------|------|
| `nmap` | 端口/服务扫描 | `nmap -sV -p 80,443,8080 10.0.0.1` |
| `dirsearch` | 目录/路径发现 | `dirsearch -u http://target -e php,html,txt` |
| `nuclei` | 漏洞扫描 | `nuclei -u http://target -severity critical,high` |
| `sqlmap` | SQL 注入测试 | `sqlmap -u "http://target?id=1" --batch --dbs` |
| `ffuf` | Web 模糊测试 | `ffuf -u http://target/FUZZ -w /usr/share/seclists/Discovery/Web-Content/common.txt` |
| `curl` | HTTP 请求 | `curl -s -o /dev/null -w "%{http_code}" http://target` |
| `httpx` | HTTP 探测 | `httpx -l urls.txt -status-code -title` |
| `katana` | Web 爬虫 | `katana -u http://target -d 3` |
| `masscan` | 快速端口扫描 | `masscan 10.0.0.0/24 -p 80,443 --rate 1000` |
| `nc` | 网络连接/监听 | `nc -lvnp 4444` |
| `ssh` | SSH 连接 | `ssh user@10.0.0.1` |
| `wget` | 下载文件 | `wget http://target/file.txt` |
| `python3` | Python 脚本 | `python3 exploit.py` |
| `crackmapexec` | AD 横向移动 | `crackmapexec smb 10.0.0.0/24 -u admin -p pass` |
| `impacket-*` | AD 攻击工具 | `impacket-psexec CORP/admin:pass@10.0.0.1` |

## 会话管理
同一 session_id 内多次调用共享状态：
```
调用1: shell_exec("cd /tmp && mkdir work", session_id="atk")
调用2: shell_exec("pwd", session_id="atk")  → /tmp/work（状态保持）
调用3: shell_exec("export TARGET=10.0.0.1", session_id="atk")
调用4: shell_exec("nmap -sV $TARGET", session_id="atk")  → 环境变量可用
```

## 交互模式
设置 `interactive=true` 可操作交互式工具（msfconsole, mysql, python REPL 等）。
交互模式下命令直接发送到终端，等待 read_timeout 秒后返回当前输出。

```
# 启动 msfconsole
shell_exec(command="msfconsole -q", session_id="msf", interactive=true, read_timeout=10)
→ 返回 "msf6 > "

# 发送后续命令
shell_exec(command="use exploit/multi/handler", session_id="msf", interactive=true, read_timeout=5)
→ 返回 "msf6 exploit(multi/handler) > "

# 多条命令
shell_exec(command="set LHOST 0.0.0.0\\nset LPORT 4444\\nexploit -j", session_id="msf", interactive=true, read_timeout=15)
```

非交互工具优先使用 --batch 模式：
`sqlmap -u "http://target?id=1" --batch --level 5 --risk 3`
"""


_CAPABILITY_LABELS = {
    "http_ops": "HTTP 请求/对比/Fuzz/竞态 (toolset.pentest.http)",
    "scan_ops": "Nmap/Dirsearch/Nuclei/Exploit搜索 (toolset.pentest.scan)",
    "payload_ops": "Payload 编码/变形 (toolset.pentest.payload)",
    "oob_ops": "OOB 回调服务器 (toolset.pentest.oob)",
    "ad_ops": "AD/SMB/LDAP/Kerberos (toolset.pentest.ad)",
}


def _classify_execute_result(result: Any) -> Any:
    """Post-process kernel output to add actionable error hints."""
    if not isinstance(result, list):
        return result
    for item in result:
        if not isinstance(item, dict):
            continue
        if item.get("type") != "error":
            continue
        ename = str(item.get("ename") or "").strip()
        evalue = str(item.get("evalue") or "").strip()
        if ename == "PermissionError":
            item["_hint"] = (
                "⚠️ 当前 Agent profile 不允许此操作。请不要重试相同调用。"
                "改用其他方法或请求拥有该能力的 Agent 来执行。"
            )
            item["_error_type"] = "permission_denied"
        elif ename == "NameError" and "toolset" in evalue:
            item["_hint"] = "需要先执行 `import toolset`。请在代码开头添加 `import toolset`。"
            item["_error_type"] = "missing_import"
        elif ename in ("ModuleNotFoundError", "ImportError"):
            item["_hint"] = f"模块 {evalue} 不可用。请检查模块名是否正确。"
            item["_error_type"] = "import_error"
        elif ename == "TimeoutError" or "timeout" in evalue.lower():
            item["_hint"] = "执行超时。考虑增加 timeout 参数或简化操作。"
            item["_error_type"] = "timeout"
        elif ename == "ConnectionRefusedError" or "connection refused" in evalue.lower():
            item["_hint"] = "目标连接被拒绝。确认目标地址和端口是否正确。"
            item["_error_type"] = "connection_error"
    return result


def _build_profile_header(tool_profile: str) -> str:
    """Build a profile description header for the tool description."""
    from src.core.agent_tool_profiles import get_tool_profile, TOOL_PROFILES
    profile_name = str(tool_profile or "").strip()
    if not profile_name or profile_name not in TOOL_PROFILES:
        return ""
    profile = get_tool_profile(profile_name)
    lines = [f"## 当前 Agent Profile: {profile.name}"]
    if profile.capabilities:
        lines.append("允许的能力:")
        for cap in profile.capabilities:
            label = _CAPABILITY_LABELS.get(cap, cap)
            lines.append(f"  ✅ {label}")
    else:
        lines.append("⚠️ 当前 profile 没有 toolset 操作权限（只读/分析角色）。")
    denied = [cap for cap in _CAPABILITY_LABELS if cap not in profile.capabilities]
    if denied and profile.capabilities:
        lines.append("不允许的能力（调用会触发 PermissionError）:")
        for cap in denied:
            label = _CAPABILITY_LABELS.get(cap, cap)
            lines.append(f"  ❌ {label}")
    lines.append(f"终端访问: {'✅ 允许' if profile.allow_terminal else '❌ 禁止'}")
    return "\n".join(lines)


def _build_execute_code_description(tool_profile: str) -> str:
    """Build per-agent execute_code description with only relevant API docs."""
    from src.core.agent_tool_profiles import get_tool_profile, TOOL_PROFILES
    profile_name = str(tool_profile or "").strip()
    parts = [_TOOLSET_DOC_COMMON]
    if profile_name and profile_name in TOOL_PROFILES:
        profile = get_tool_profile(profile_name)
        for cap in profile.capabilities:
            doc = _CAPABILITY_TO_DOC.get(cap)
            if doc:
                parts.append(doc)
    else:
        for doc in _CAPABILITY_TO_DOC.values():
            parts.append(doc)
    return "\n".join(parts)


def _build_execute_code_tool(session_name: str, *, agent_name: str = "", tool_profile: str = "", arena_id: str = "") -> LLMTool:
    async def _execute_code(arguments: dict[str, Any]) -> Any:
        from service.python_executor_mcp import python_executor

        code = str(arguments.get("code", "")).rstrip()
        timeout = int(arguments.get("timeout") or 30)
        python_executor.configure_session_environment(
            session_name,
            build_execute_code_env(agent_name, tool_profile, arena_id),
        )
        result = await run_sync_in_thread(
            python_executor.execute_code,
            session_name,
            code,
            timeout,
        )
        return _classify_execute_result(result)

    description = _build_execute_code_description(tool_profile)

    return LLMTool(
        name="mcp__sandbox__execute_code",
        description=description,
        parameters={
            "type": "object",
            "properties": {
                "code": {"type": "string", "description": "Python code to run in the stateful sandbox kernel. `toolset` is already imported."},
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


def _build_shell_exec_tool(session_name: str, *, agent_name: str = "") -> LLMTool:
    """Build a stateful shell command execution tool backed by tmux sessions."""
    import asyncio

    _sessions: dict[str, int] = {}  # session_id → tmux local_id
    _last_output_len: dict[str, int] = {}  # session_id → last output length (for incremental reads)

    async def _get_or_create_session(session_id: str, terminal: Any) -> int:
        """Get existing tmux session or create a new one."""
        tmux_id = _sessions.get(session_id)
        if tmux_id is not None:
            entry = terminal._find_entry(tmux_id)
            if entry is None:
                tmux_id = None
        if tmux_id is None:
            tmux_id = await run_sync_in_thread(terminal.new_session)
            _sessions[session_id] = tmux_id
            _last_output_len[session_id] = 0
        return tmux_id

    async def _shell_exec(arguments: dict[str, Any]) -> Any:
        command = str(arguments.get("command", "")).strip()
        session_id = str(arguments.get("session_id") or f"{agent_name or 'default'}-shell").strip()
        timeout = int(arguments.get("timeout") or 60)
        interactive = bool(arguments.get("interactive", False))
        read_timeout = int(arguments.get("read_timeout") or 5)

        if not command:
            return {"error": "command is required"}

        try:
            from toolset.src.toolset.terminal.terminal import Terminal
        except ImportError:
            if interactive:
                return {"error": "Interactive mode requires tmux (toolset.terminal). Not available in fallback mode."}
            return await _shell_exec_fallback(command, timeout, session_id)

        terminal = Terminal()
        tmux_id = await _get_or_create_session(session_id, terminal)

        if interactive:
            return await _shell_exec_interactive(
                command, session_id, tmux_id, terminal, read_timeout
            )
        else:
            return await _shell_exec_normal(
                command, session_id, tmux_id, terminal, timeout
            )

    async def _shell_exec_interactive(
        command: str, session_id: str, tmux_id: int, terminal: Any, read_timeout: int
    ) -> dict:
        """Interactive mode: send command raw, wait read_timeout seconds, return incremental output."""
        import time as _time

        # Snapshot current output length before sending
        pre_output = await run_sync_in_thread(terminal.get_output, tmux_id, "-2000", "")
        pre_len = len(pre_output)

        # Send command raw (no end marker wrapping)
        await run_sync_in_thread(terminal.send_keys, tmux_id, command, True)

        # Wait for output to accumulate
        await asyncio.sleep(min(read_timeout, 2))
        deadline = _time.time() + max(read_timeout - 2, 0)
        post_output = ""
        while _time.time() < deadline:
            await asyncio.sleep(1.0)
            post_output = await run_sync_in_thread(terminal.get_output, tmux_id, "-2000", "")
            if len(post_output) > pre_len + len(command) + 5:
                # Got new output beyond the command echo, wait a bit more for stability
                await asyncio.sleep(0.5)
                post_output = await run_sync_in_thread(terminal.get_output, tmux_id, "-2000", "")
                break

        if not post_output:
            post_output = await run_sync_in_thread(terminal.get_output, tmux_id, "-2000", "")

        # Extract incremental output (new content after command)
        new_output = post_output[pre_len:].strip() if len(post_output) > pre_len else post_output.strip()

        # Remove the echoed command from the beginning if present
        lines = new_output.split("\n")
        result_lines = []
        skip_first = True
        for line in lines:
            if skip_first and command.rstrip().split("\n")[0] in line:
                skip_first = False
                continue
            result_lines.append(line)

        stdout = "\n".join(result_lines).strip() or new_output

        return {
            "stdout": stdout,
            "session_id": session_id,
            "mode": "interactive",
        }

    async def _shell_exec_normal(
        command: str, session_id: str, tmux_id: int, terminal: Any, timeout: int
    ) -> dict:
        """Normal mode: send command with end marker, wait for completion."""
        import time as _time

        end_marker = f"__SHELL_DONE_{id(command)}_{int(asyncio.get_event_loop().time() * 1000) % 100000}__"
        wrapped = f'{command}; echo "EXIT_CODE=$?"; echo "{end_marker}"'
        await run_sync_in_thread(terminal.send_keys, tmux_id, wrapped, True)

        # Poll for completion
        deadline = _time.time() + timeout
        output = ""
        while _time.time() < deadline:
            await asyncio.sleep(1.0)
            output = await run_sync_in_thread(terminal.get_output, tmux_id, "-500", "")
            if end_marker in output:
                break

        # Parse output: extract between command echo and end marker
        lines = output.split("\n")
        result_lines = []
        capture = False
        exit_code = -1
        for line in lines:
            if end_marker in line:
                capture = False
                break
            if capture:
                if line.strip().startswith("EXIT_CODE="):
                    try:
                        exit_code = int(line.strip().split("=", 1)[1])
                    except (ValueError, IndexError):
                        pass
                else:
                    result_lines.append(line)
            if command.rstrip() in line and not capture:
                capture = True

        stdout = "\n".join(result_lines).strip()
        timed_out = end_marker not in output

        result = {
            "stdout": stdout if stdout else output.strip(),
            "exit_code": exit_code,
            "session_id": session_id,
        }
        if timed_out:
            result["warning"] = f"Command did not complete within {timeout}s. Output may be partial. Use same session_id to continue."
        return result

    async def _shell_exec_fallback(command: str, timeout: int, session_id: str) -> dict:
        """Fallback using asyncio subprocess when tmux is unavailable."""
        import asyncio
        try:
            proc = await asyncio.create_subprocess_shell(
                command,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
            return {
                "stdout": stdout.decode(errors="replace").strip(),
                "stderr": stderr.decode(errors="replace").strip(),
                "exit_code": proc.returncode or 0,
                "session_id": session_id,
            }
        except asyncio.TimeoutError:
            proc.kill()
            return {
                "stdout": "",
                "stderr": f"Command timed out after {timeout}s",
                "exit_code": -1,
                "session_id": session_id,
                "warning": "timeout",
            }

    return LLMTool(
        name="mcp__sandbox__shell_exec",
        description=_SHELL_EXEC_DOC,
        parameters={
            "type": "object",
            "properties": {
                "command": {
                    "type": "string",
                    "description": "Shell command to execute or send to interactive session.",
                },
                "session_id": {
                    "type": "string",
                    "description": "Session ID for state persistence. Same ID shares cd/env. Default: auto-generated per agent.",
                },
                "timeout": {
                    "type": "integer",
                    "description": "Maximum wait time in seconds (normal mode). Default: 60.",
                    "minimum": 1,
                    "maximum": 600,
                },
                "interactive": {
                    "type": "boolean",
                    "description": "Enable interactive mode for tools like msfconsole/mysql/python. Sends command raw and returns output after read_timeout. Default: false.",
                },
                "read_timeout": {
                    "type": "integer",
                    "description": "Seconds to wait for output in interactive mode. Default: 5.",
                    "minimum": 1,
                    "maximum": 120,
                },
            },
            "required": ["command"],
            "additionalProperties": False,
        },
        handler=_shell_exec,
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


def _build_tool_decision_guide(spec: AgentSpec) -> str:
    """Generate tool-calling decision rules based on agent's available tools."""
    has_shell = getattr(spec, "use_shell_exec", False)
    has_code = spec.use_execute_code
    has_ks = spec.use_knowledge_search

    if not has_shell and not has_code and not has_ks:
        return ""

    lines = ["[工具调用决策规则 — 严格遵守]"]

    if has_shell and has_code:
        lines.extend([
            "你同时拥有 shell_exec 和 execute_code 两个工具，职责互不重叠：",
            "• 系统命令/CLI 工具 → 必须用 shell_exec（nmap, curl, sqlmap, nuclei, dirsearch, ssh, cat, whoami, find 等）",
            "• Python 逻辑/结构化操作 → 必须用 execute_code（toolset.pentest.http/payload/oob/ad 等 Python API）",
            "• 禁止在 execute_code 中用 subprocess/os.system/os.popen 运行系统命令",
            "• 禁止在 execute_code 中用 toolset.terminal — 终端操作统一走 shell_exec",
        ])
    elif has_shell and not has_code:
        lines.extend([
            "你只有 shell_exec 工具，所有操作通过系统命令完成。",
            "• 所有 CLI 工具、文件查看、网络操作都通过 shell_exec 执行",
        ])
    elif has_code and not has_shell:
        lines.extend([
            "你只有 execute_code 工具，所有操作通过 Python 代码完成。",
            "• 使用 toolset 提供的 Python API 进行操作",
        ])

    if has_ks:
        lines.append("• 安全知识/漏洞信息查询 → 必须用 knowledge_search（唯一的知识库检索方式）")

    lines.append("• 每次操作选择唯一正确的工具，不要重复尝试同一操作的不同路径")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Per-agent available tool inventory (injected into worker task context)
# ---------------------------------------------------------------------------

_COMMON_CLI_TOOLS = (
    "• nmap — 端口扫描与服务识别 (nmap -sV -sC <target>)",
    "• masscan — 高速端口扫描 (masscan <target> -p1-65535 --rate=1000)",
    "• curl — HTTP 请求与 API 测试",
    "• wget — 文件下载",
    "• cat/grep/find/awk — 文件查看与搜索",
    "• jq — JSON 处理 (echo '{\"a\":1}' | jq '.a')",
    "• xxd/base64/strings — 二进制分析与编解码",
    "• file/binwalk — 文件类型识别与固件分析",
    "• ssh — 远程连接与端口转发 (-L/-R/-D)",
    "• openssl — SSL/TLS 测试 (openssl s_client -connect <host>:<port>)",
    "• python2.7 — Python 2 脚本执行 (用于旧版 exploit)",
    "• git — 版本控制与代码获取",
)

_WEB_CLI_TOOLS = (
    "• dirsearch — 目录爆破 (dirsearch -u <url>)",
    "• ffuf — 高速目录/参数 fuzz (ffuf -u <url>/FUZZ -w /usr/share/seclists/Discovery/Web-Content/common.txt)",
    "• feroxbuster — 递归目录爆破 (feroxbuster -u <url>)",
    "• gobuster — 目录/DNS/vhost 枚举 (gobuster dir -u <url> -w <wordlist>)",
    "• wfuzz — Web fuzz (wfuzz -c -z file,<wordlist> <url>/FUZZ)",
    "• nikto — Web 漏洞扫描 (nikto -h <url>)",
    "• nuclei — 漏洞模板扫描 (nuclei -u <url> -t <template>)，模板已预缓存在 ~/nuclei-templates/",
    "• sqlmap — SQL 注入自动化 (sqlmap -u <url> --batch)",
    "• commix — 命令注入自动化 (commix -u <url> --batch)",
    "• whatweb — Web 指纹识别",
    "• httpx — HTTP 探测与技术栈检测 (httpx -u <url> -title -status-code -tech-detect)",
    "• wpscan — WordPress 扫描 (wpscan --url <target> --enumerate u,p,t)",
    "• flask-unsign — Flask session 解码/伪造 (flask-unsign --decode --cookie '<val>' / --sign --secret '<key>')",
    "• searchsploit — ExploitDB 本地搜索 (searchsploit <product> <version>)，数据库在 /usr/share/exploitdb/",
)

_NETWORK_CLI_TOOLS = (
    "• proxychains4 — 代理链 (proxychains4 <command>)",
    "• chisel — SOCKS5/端口转发隧道 (chisel server/client)",
    "• socat — 高级端口转发与隧道",
    "• nc/ncat — Netcat 网络工具 (反弹 shell、端口监听)",
    "• frp — 内网穿透 (frpc/frps)",
)

_AD_CLI_TOOLS = (
    "• impacket-psexec — 远程命令执行 (impacket-psexec <domain>/<user>:<pass>@<target>)",
    "• impacket-secretsdump — 凭据提取/DCSync (impacket-secretsdump <domain>/<user>@<target>)",
    "• impacket-GetNPUsers — AS-REP Roasting",
    "• impacket-GetUserSPNs — Kerberoasting",
    "• impacket-smbexec / impacket-wmiexec / impacket-atexec / impacket-dcomexec — 横向移动",
    "• certipy — AD CS 证书攻击 (certipy find -u <user>@<domain> -p <pass> -dc-ip <ip>)",
    "• bloodhound-python — AD 信息收集 (bloodhound-python -u <user> -p <pass> -d <domain> -ns <dc>)",
    "• bloodyAD — AD 属性修改与利用 (bloodyAD -u <user> -p <pass> -d <domain> --host <dc> ...)",
    "• netexec / crackmapexec — 多协议枚举与横向 (netexec smb <target> -u <user> -p <pass>)",
    "• evil-winrm — WinRM 远程 Shell (evil-winrm -i <target> -u <user> -p <pass>)",
    "• ldapsearch — LDAP 查询 (ldapsearch -x -H ldap://<dc> -b 'DC=...' -D '<user>' -w '<pass>')",
    "• rpcclient — RPC 枚举 (rpcclient -U '<user>%<pass>' <target>)",
    "• smbclient — SMB 共享操作 (smbclient //<target>/<share> -U '<user>%<pass>')",
    "• enum4linux — SMB/NetBIOS 枚举 (enum4linux -a <target>)",
    "• hashcat — 哈希破解 (hashcat -m <mode> <hash_file> <wordlist>)",
    "• john — 密码破解 (john --format=<fmt> <hash_file>)",
    "• hydra — 在线爆破 (hydra -l <user> -P /usr/share/wordlists/rockyou.txt <target> <service>)",
    "• medusa — 多协议在线爆破 (medusa -h <target> -u <user> -P <wordlist> -M <module>)",
    "• responder — LLMNR/NBT-NS 毒化 (responder -I <iface>)",
    "• mimikatz — Windows 凭据转储",
)

_CLOUD_CLI_TOOLS = (
    "• kubectl — K8s 集群管理",
    "• docker — 容器操作与逃逸测试",
)

_PAYLOAD_CLI_TOOLS = (
    "• msfvenom — Payload 生成 (msfvenom -p <payload> LHOST=<ip> LPORT=<port> -f <fmt>)",
    "• msfconsole — Metasploit 框架 (msfconsole -q -x 'use <module>;set RHOSTS <ip>;exploit')",
    "• ysoserial — Java 反序列化利用 (java8 -jar /opt/exploit-tools/ysoserial.jar <gadget> '<cmd>')，需用 java8",
    "• gcc/python3/perl/php — 多语言编译与脚本编写",
    "• jsfuck — JS 混淆/编码 (node -e \"require('jsfuck').JSFuck.encode('alert(1)')\")",
)

_BRUTE_FORCE_CLI_TOOLS = (
    "• hydra — 在线爆破 (hydra -l <user> -P /usr/share/wordlists/rockyou.txt <target> <service>)",
    "• medusa — 多协议在线爆破",
    "• hashcat — 哈希破解 (hashcat -m <mode> <hash_file> <wordlist>)",
    "• john — 密码破解 (john --format=<fmt> <hash_file>)",
)

_RESOURCE_PATHS = (
    "[常用资源路径]",
    "• /usr/share/wordlists/rockyou.txt — 密码字典 (已解压)",
    "• /usr/share/seclists/ — SecLists 集合 (Discovery/Fuzzing/Passwords/...)",
    "• /usr/share/seclists/Discovery/Web-Content/common.txt — 通用 Web 字典",
    "• /usr/share/seclists/Discovery/Web-Content/directory-list-2.3-medium.txt — 中型目录字典",
    "• /usr/share/exploitdb/ — ExploitDB 离线数据库 (配合 searchsploit)",
    "• ~/nuclei-templates/ — Nuclei 漏洞检测模板 (已预缓存)",
    "• /opt/exploit-tools/ysoserial.jar — Java 反序列化工具",
)

_JAVA_RUNTIME_INFO = (
    "[Java 多版本环境]",
    "• java / javac — 默认 Java 17 (JAVA_HOME=/opt/java/17)",
    "• java8 / javac8 — Java 8 (ysoserial 等旧版工具需要)",
    "• java17 / javac17 — Java 17",
    "• java21 / javac21 — Java 21",
    "• mvn — Maven 构建 (用于编译 Java exploit)",
)

_PYTHON_LIB_AD = (
    "• ldap3 — Python LDAP 库 (import ldap3; conn = ldap3.Connection(...))",
    "• impacket — Python 渗透库 (from impacket.smbconnection import SMBConnection)",
    "• dnspython — DNS 操作 (import dns.resolver)",
    "• bloodhound — AD 信息收集 Python 库",
    "• certipy-ad — AD CS 攻击 Python 库",
    "• bloodyAD — AD 属性修改 Python 库",
)

_PYTHON_LIB_WEB = (
    "• pycryptodome — 加解密 (from Crypto.Cipher import AES)",
    "• pyjwt — JWT 操作 (import jwt; jwt.decode(token, key, algorithms=['HS256']))",
    "• python-jose — JOSE/JWK/JWS/JWE 操作",
    "• flask-unsign — Flask session 伪造 (import flask_unsign)",
    "• itsdangerous — Flask 签名库 (用于伪造 session cookie)",
    "• jinja2 / mako — 模板引擎 (SSTI 利用时参考语法)",
    "• httpx — 异步 HTTP 客户端 (import httpx; httpx.get(url))",
    "• aiohttp — 异步 HTTP (import aiohttp)",
    "• beautifulsoup4/lxml — HTML 解析 (from bs4 import BeautifulSoup)",
    "• playwright — 无头浏览器自动化 (from playwright.sync_api import sync_playwright)",
    "• pymysql — MySQL 客户端 (import pymysql; conn = pymysql.connect(...))",
    "• psycopg2 — PostgreSQL 客户端",
    "• redis — Redis 客户端 (import redis; r = redis.Redis(host=...))",
    "• pymongo — MongoDB 客户端 (import pymongo)",
    "• paramiko — SSH 库 (import paramiko; ssh = paramiko.SSHClient())",
)

_PYTHON_LIB_EXPLOIT = (
    "• pycryptodome — 加解密 (from Crypto.Cipher import AES/DES/RSA)",
    "• paramiko — SSH 库 (import paramiko)",
    "• httpx — HTTP 客户端 (import httpx)",
    "• beautifulsoup4/lxml — HTML 解析",
)

# Mapping from tool_profile to CLI tool tuples
_PROFILE_TO_CLI_TOOLS: dict[str, tuple[tuple[str, ...], ...]] = {
    "recon_light": (_COMMON_CLI_TOOLS, _WEB_CLI_TOOLS, _BRUTE_FORCE_CLI_TOOLS, _NETWORK_CLI_TOOLS, _RESOURCE_PATHS),
    "web_specialist": (_COMMON_CLI_TOOLS, _WEB_CLI_TOOLS, _RESOURCE_PATHS),
    "cve_specialist": (_COMMON_CLI_TOOLS, _WEB_CLI_TOOLS, _PAYLOAD_CLI_TOOLS, _JAVA_RUNTIME_INFO, _RESOURCE_PATHS),
    "component_specialist": (_COMMON_CLI_TOOLS, _WEB_CLI_TOOLS, _CLOUD_CLI_TOOLS, _RESOURCE_PATHS),
    "foothold_specialist": (_COMMON_CLI_TOOLS, _WEB_CLI_TOOLS, _NETWORK_CLI_TOOLS, _AD_CLI_TOOLS, _RESOURCE_PATHS),
    "host_domain_specialist": (_COMMON_CLI_TOOLS, _NETWORK_CLI_TOOLS, _AD_CLI_TOOLS, _RESOURCE_PATHS),
    "payload_specialist": (_COMMON_CLI_TOOLS, _PAYLOAD_CLI_TOOLS, _JAVA_RUNTIME_INFO, _RESOURCE_PATHS),
}

# Mapping from tool_profile to Python library tuples (for execute_code users)
_PROFILE_TO_PY_LIBS: dict[str, tuple[tuple[str, ...], ...]] = {
    "web_specialist": (_PYTHON_LIB_WEB,),
    "cve_specialist": (_PYTHON_LIB_WEB, _PYTHON_LIB_EXPLOIT),
    "component_specialist": (_PYTHON_LIB_WEB,),
    "foothold_specialist": (_PYTHON_LIB_AD, _PYTHON_LIB_EXPLOIT),
    "host_domain_specialist": (_PYTHON_LIB_AD,),
    "payload_specialist": (_PYTHON_LIB_EXPLOIT,),
}


def _build_tool_inventory(spec: AgentSpec) -> str:
    """Build available tool inventory text based on agent's profile."""
    if not getattr(spec, "use_shell_exec", False) and not spec.use_execute_code:
        return ""

    profile = spec.tool_profile or ""
    sections: list[str] = ["[可用工具清单 — 已安装可直接使用]"]

    if getattr(spec, "use_shell_exec", False):
        cli_groups = _PROFILE_TO_CLI_TOOLS.get(profile, (_COMMON_CLI_TOOLS,))
        seen: set[str] = set()
        cli_lines: list[str] = []
        for group in cli_groups:
            for line in group:
                if line not in seen:
                    seen.add(line)
                    cli_lines.append(line)
        if cli_lines:
            sections.append("CLI 工具 (通过 shell_exec 调用):")
            sections.extend(cli_lines)

    if spec.use_execute_code:
        py_groups = _PROFILE_TO_PY_LIBS.get(profile, ())
        if py_groups:
            sections.append("Python 库 (通过 execute_code 使用):")
            for group in py_groups:
                sections.extend(group)

    if len(sections) <= 1:
        return ""
    return "\n".join(sections)


def _build_tools_for_spec(spec: AgentSpec, session_name: str = "", arena_id: str = "") -> list[LLMTool]:
    tools: list[LLMTool] = []
    # shell_exec: available to agents with use_shell_exec flag (or terminal-capable profiles)
    if getattr(spec, "use_shell_exec", False):
        tools.append(
            _build_shell_exec_tool(
                session_name,
                agent_name=spec.name,
            )
        )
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
    def __init__(self, *, spec: AgentSpec, cwd: str | Path, system_prompt: str, tools: list[LLMTool] | None = None, max_turns: int | None = None, model: str = "", base_url: str = "", api_key: str = "", api_format: str = "") -> None:
        self.spec = spec
        self.agent_name = spec.name
        _model = model or DEFAULT_MODEL
        _base_url = base_url or WORKER_BASE_URL
        _api_key = api_key or WORKER_API_KEY
        _api_format = api_format or WORKER_FORMAT
        if tools:
            self.runner = MCPOnlyWorkerLLMAgent(
                agent_name=self.agent_name,
                system_prompt=system_prompt,
                model=_model,
                max_turns=max_turns,
                tools=tools,
                base_url=_base_url,
                api_key=_api_key,
                api_format=_api_format,
            )
        else:
            self.runner = ReadOnlyLLMAgent(
                agent_name=self.agent_name,
                system_prompt=system_prompt,
                model=_model,
                base_url=_base_url,
                api_key=_api_key,
                api_format=_api_format,
            )

    async def run(self, prompt: str) -> str:
        try:
            return await self.runner.run(prompt)
        except Exception:
            emit_agent_output(self.agent_name, traceback.format_exc().rstrip(), structured={
                "event": "agent_error",
                "summary": f"Agent {self.agent_name} 运行异常",
            })
            logger.exception("Agent %s failed while processing prompt", self.agent_name)
            raise


def _init_decision_agent(
    agent_class: type,
    spec: AgentSpec,
    cwd: str | Path,
    topology_file: str | Path,
    arena_guidance: str,
    arena_id: str,
    role_key: str,
    max_turns: int,
    extra_template_vars: dict[str, str] | None = None,
) -> None:
    """Common initialization for decision-layer agents (Supervisor/Mapper/Planner)."""
    cwd_path = Path(cwd)
    prompt_file = _resolve_prompt_file(cwd_path, spec.prompt_filename)
    template_vars = {
        "topology_file": str(Path(topology_file).resolve()),
        "arena_guidance": arena_guidance or get_arena_prompt(""),
        "arena_role_guidance": get_arena_role_guidance(arena_id, role_key),
        "knowledge_guidance": build_knowledge_tool_guidance("path_planner", arena_id),
    }
    if extra_template_vars:
        template_vars.update(extra_template_vars)
    prompt = render_runtime_prompt(prompt_file, template_vars)
    _BasePromptAgent.__init__(
        agent_class,
        spec=spec,
        cwd=cwd,
        system_prompt=prompt,
        tools=_build_tools_for_spec(spec, arena_id=arena_id),
        max_turns=max_turns,
        model=DECISION_MODEL,
        base_url=DECISION_BASE_URL,
        api_key=DECISION_API_KEY,
        api_format=DECISION_FORMAT,
    )


class SupervisorAgent(_BasePromptAgent):
    def __init__(self, cwd: str | Path, topology_file: str | Path = DEFAULT_TOPOLOGY_FILE, arena_guidance: str = "", arena_id: str = "") -> None:
        _init_decision_agent(
            self, SUPERVISOR_AGENT, cwd, topology_file, arena_guidance, arena_id,
            role_key="supervisor", max_turns=10,
            extra_template_vars={
                "routable_agent_names": build_agent_catalog(
                    get_routable_agents_for_names(get_arena_allowed_routable_agents(arena_id)).values()
                ),
            },
        )


class AttackSurfaceMapperAgent(_BasePromptAgent):
    def __init__(self, cwd: str | Path, topology_file: str | Path = DEFAULT_TOPOLOGY_FILE, arena_guidance: str = "", arena_id: str = "") -> None:
        _init_decision_agent(
            self, ATTACK_SURFACE_MAPPER_AGENT, cwd, topology_file, arena_guidance, arena_id,
            role_key="mapper", max_turns=8,
        )


class PlannerAgent(_BasePromptAgent):
    def __init__(self, cwd: str | Path, topology_file: str | Path = DEFAULT_TOPOLOGY_FILE, arena_guidance: str = "", arena_id: str = "") -> None:
        _init_decision_agent(
            self, PLANNER_AGENT, cwd, topology_file, arena_guidance, arena_id,
            role_key="planner", max_turns=8,
            extra_template_vars={
                "owner_agent_names": build_agent_catalog(
                    get_routable_agents_for_names(get_arena_allowed_routable_agents(arena_id)).values()
                ),
            },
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
            base_url=WORKER_BASE_URL,
            api_key=WORKER_API_KEY,
            api_format=WORKER_FORMAT,
        )

        pieces = [
            f"子agent身份: {spec.name}",
            f"子agent职责: {spec.description}",
        ]
        context_text = _stringify_context(context)
        if context_text:
            pieces.extend(["[当前全局渗透上下文]", context_text])
        # Inject tool decision rules so agents know which tool to use for what
        decision_guide = _build_tool_decision_guide(spec)
        if decision_guide:
            pieces.append(decision_guide)
        # Inject available tool inventory so agents know what's installed
        tool_inventory = _build_tool_inventory(spec)
        if tool_inventory:
            pieces.append(tool_inventory)
        pieces.extend(["[统一执行约束]", get_arena_role_guidance(self.arena_id or "", "worker")])
        pieces.extend(["[当前任务]", task_description.strip()])
        prompt = "\n".join(piece for piece in pieces if piece)

        try:
            emit_workflow_progress("node_started", agent_name=agent_name)
            response_text = await worker_runner.run(prompt)
        except Exception:
            emit_agent_output(agent_name, traceback.format_exc().rstrip(), structured={
                "event": "agent_error",
                "summary": f"Agent {agent_name} 执行任务异常",
            })
            emit_workflow_progress("node_completed", agent_name=agent_name, data={"status": "error"})
            logger.exception("Agent %s failed while processing named task for %s", self.agent_name, agent_name)
            raise
        finally:
            cleanup_worker_sandbox_session(sandbox_session_name, persist=persist_session)

        if not response_text.strip():
            emit_agent_output(agent_name, f"RuntimeError: Agent {self.agent_name} returned no assistant text for {agent_name}", structured={
                "event": "agent_error",
                "summary": f"Agent {agent_name} 返回空文本",
            })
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
