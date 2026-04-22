"""Layered multi-agent architecture implementation."""

from __future__ import annotations

import json
import logging
import threading
import traceback
from pathlib import Path
from typing import Any, Optional

import requests as _http_requests

from src.agents.prompt_loader import render_runtime_prompt
from src.core.registry.agents import (
    ATTACK_SURFACE_MAPPER_AGENT,
    CONTEXT_COMPACTOR_AGENT,
    PLANNER_AGENT,
    SUPERVISOR_AGENT,
    WRITEUP_SUBMISSION_AGENT,
    AgentSpec,
    build_agent_catalog,
    get_agent_spec,
    get_routable_agents_for_names,
)
from src.core.registry.tool_profiles import build_execute_code_env
from src.core.registry.arena_profiles import get_arena_allowed_routable_agents, get_arena_prompt, get_arena_role_guidance
from src.core.config import (
    DEFAULT_MAX_TURNS,
    DECISION_API_KEY,
    DECISION_BASE_URL,
    DECISION_FALLBACK_API_KEY,
    DECISION_FALLBACK_BASE_URL,
    DECISION_FALLBACK_FORMAT,
    DECISION_FALLBACK_MODEL,
    DECISION_FORMAT,
    DECISION_MODEL,
    WORKER_API_KEY,
    WORKER_BASE_URL,
    WORKER_FORMAT,
    WORKER_MODEL,
)
from src.core.knowledge.guidance import build_knowledge_tool_guidance
from src.core.runtime.llm import LLMTool, MCPOnlyWorkerLLMAgent, ReadOnlyLLMAgent, run_sync_in_thread
from src.core.project_paths import PROJECT_ROOT
from src.core.state.run_events import emit_agent_output, emit_workflow_progress
from src.core.runtime.sandbox_session import build_worker_sandbox_session_name, cleanup_worker_sandbox_session

logger = logging.getLogger(__name__)

DEFAULT_TOPOLOGY_FILE = PROJECT_ROOT / "src" / "file" / "topology.md"

# ---------------------------------------------------------------------------
# MCP Streamable-HTTP client helpers (call container sandbox via HTTP)
# ---------------------------------------------------------------------------
_mcp_sessions: dict[str, str] = {}  # base_url -> mcp-session-id
_mcp_lock = threading.Lock()
_mcp_call_counter = 0


def _mcp_post(
    base_url: str,
    body: dict,
    session_id: str = "",
    query_params: dict | None = None,
    timeout: int = 30,
) -> tuple[dict | None, str]:
    """POST JSON-RPC to an MCP Streamable-HTTP endpoint.

    Returns (parsed_json_rpc_response | None, session_id).
    Handles both ``application/json`` and ``text/event-stream`` responses.
    """
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }
    if session_id:
        headers["Mcp-Session-Id"] = session_id

    resp = _http_requests.post(
        base_url, json=body, headers=headers, params=query_params, timeout=timeout,
    )
    resp.raise_for_status()

    new_sid = resp.headers.get("Mcp-Session-Id", session_id)
    ct = resp.headers.get("content-type", "")

    if "text/event-stream" in ct:
        last_result: dict | None = None
        for line in resp.text.split("\n"):
            if line.startswith("data: "):
                try:
                    data = json.loads(line[6:])
                    if isinstance(data, dict) and ("result" in data or "error" in data):
                        last_result = data
                except (json.JSONDecodeError, ValueError):
                    pass
        return last_result, new_sid

    try:
        return resp.json(), new_sid
    except Exception:
        return None, new_sid


def _ensure_mcp_session(base_url: str) -> str:
    """Lazily initialise an MCP session against *base_url* and cache the ID."""
    with _mcp_lock:
        sid = _mcp_sessions.get(base_url, "")
        if sid:
            return sid

    init_body = {
        "jsonrpc": "2.0",
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {"name": "layered-agent-client", "version": "1.0.0"},
        },
        "id": 1,
    }
    _, sid = _mcp_post(base_url, init_body, timeout=15)
    # Send the required ``initialized`` notification
    _mcp_post(
        base_url,
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        session_id=sid,
        timeout=10,
    )
    with _mcp_lock:
        _mcp_sessions[base_url] = sid
    return sid


def _call_mcp_tool(
    base_url: str,
    session_name: str,
    tool_name: str,
    arguments: dict[str, Any],
    timeout: int,
) -> Any:
    """Call a tool on a remote MCP sandbox container."""
    global _mcp_call_counter
    sid = _ensure_mcp_session(base_url)

    with _mcp_lock:
        _mcp_call_counter += 1
        call_id = _mcp_call_counter

    body = {
        "jsonrpc": "2.0",
        "method": "tools/call",
        "params": {
            "name": tool_name,
            "arguments": arguments,
        },
        "id": call_id,
    }
    query = {"sandbox_session_name": session_name} if session_name else None
    result_data, _ = _mcp_post(
        base_url, body, session_id=sid, query_params=query, timeout=timeout + 30,
    )

    if result_data and "result" in result_data:
        mcp_result = result_data["result"]
        if isinstance(mcp_result, dict):
            content_items = mcp_result.get("content", [])
            texts = [
                item.get("text", "")
                for item in content_items
                if isinstance(item, dict)
            ]
            combined = "\n".join(texts)
            try:
                parsed = json.loads(combined)
                if isinstance(parsed, (list, dict)):
                    return parsed
                return [{"output_type": "execute_result", "text": combined}]
            except (json.JSONDecodeError, ValueError):
                return [{"output_type": "execute_result", "text": combined}]

    if result_data and "error" in result_data:
        err = result_data["error"]
        return [{"type": "error", "ename": "MCPError", "evalue": str(err), "traceback": []}]

    return [{"type": "error", "ename": "MCPError", "evalue": "MCP call returned no result", "traceback": []}]


def _call_mcp_execute_code(
    base_url: str,
    session_name: str,
    code: str,
    timeout: int,
    environment: dict[str, str],
) -> list[dict]:
    """Call the ``execute_code`` tool on a remote MCP sandbox container."""
    result = _call_mcp_tool(
        base_url,
        session_name,
        "execute_code",
        {"code": code, "timeout": timeout, "environment": environment},
        timeout,
    )
    return result if isinstance(result, list) else [{"output_type": "execute_result", "text": json.dumps(result, ensure_ascii=False)}]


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

## 系统命令执行 — toolset.terminal
使用 `toolset.terminal` 执行所有系统命令（nmap/curl/dirsearch/nuclei/sqlmap 等）。
**不要用 subprocess/os.system** — 统一用 toolset.terminal。

```python
import toolset
t = toolset.terminal

# 创建终端会话
sid = t.new_session()

# 执行命令（enter=True 自动回车）
output = t.send_keys(sid, "nmap -sV 10.0.0.1", enter=True)
print(output)  # 等1秒返回当前屏幕内容

# 如果命令需要更长时间，用 get_output 重新读
import time; time.sleep(10)
output = t.get_output(sid)
print(output)

# 交互式工具（msfconsole/mysql/python REPL 等）
t.send_keys(sid, "msfconsole -q", enter=True)
time.sleep(5)
output = t.get_output(sid)  # 查看当前状态
t.send_keys(sid, "use exploit/multi/handler", enter=True)

# 发送 Ctrl+C
t.send_keys(sid, "C-c", enter=False)

# 会话管理
sessions = t.list_sessions()  # 查看所有会话
t.kill_session(sid)            # 关闭会话
```

可用 CLI 工具: nmap, dirsearch, nuclei, sqlmap, ffuf, curl, httpx, katana, masscan, nc, ssh, wget, python3, crackmapexec, impacket-*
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


def _build_execute_code_description(tool_profile: str) -> str:
    """Build per-agent execute_code description with only relevant API docs."""
    from src.core.registry.tool_profiles import get_tool_profile, TOOL_PROFILES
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


def _build_execute_code_tool(session_name: str, *, agent_name: str = "", tool_profile: str = "", arena_id: str = "", mcp_base_url: str = "") -> LLMTool:
    async def _execute_code(arguments: dict[str, Any]) -> Any:
        code = str(arguments.get("code", "")).rstrip()
        timeout = int(arguments.get("timeout") or 30)

        if mcp_base_url:
            result = await run_sync_in_thread(
                _call_mcp_execute_code,
                mcp_base_url,
                session_name,
                code,
                timeout,
                build_execute_code_env(agent_name, tool_profile),
            )
        else:
            from service.python_executor_mcp import python_executor
            python_executor.configure_session_environment(
                session_name,
                build_execute_code_env(agent_name, tool_profile),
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



def _build_knowledge_search_tool() -> LLMTool:
    async def _knowledge_search(arguments: dict[str, Any]) -> Any:
        from src.core.knowledge.search import search_knowledge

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


REM_TOOL_PROFILES = {
    "recon_light",
    "web_specialist",
    "component_specialist",
    "cve_specialist",
    "foothold_specialist",
    "host_domain_specialist",
    "payload_specialist",
}


def _spec_can_use_rem(spec: AgentSpec) -> bool:
    return bool(spec.use_execute_code and (spec.tool_profile or "") in REM_TOOL_PROFILES)


def _rem_result_for_mcp(result: Any) -> Any:
    if isinstance(result, list) and len(result) == 1 and isinstance(result[0], dict):
        text = result[0].get("text")
        if isinstance(text, str):
            try:
                parsed = json.loads(text)
                if isinstance(parsed, (dict, list)):
                    return parsed
            except (json.JSONDecodeError, ValueError):
                return result
    return result


def _build_rem_tool(
    *,
    name: str,
    description: str,
    parameters: dict[str, Any],
    mcp_tool_name: str,
    session_name: str,
    mcp_base_url: str,
    local_method: str,
    timeout: int = 30,
) -> LLMTool:
    async def _handler(arguments: dict[str, Any]) -> Any:
        clean_args = dict(arguments or {})
        if mcp_base_url:
            return _rem_result_for_mcp(await run_sync_in_thread(
                _call_mcp_tool,
                mcp_base_url,
                session_name,
                mcp_tool_name,
                clean_args,
                timeout,
            ))

        from src.core.runtime.rem import REM_MANAGER

        method = getattr(REM_MANAGER, local_method)
        if local_method in {"status", "stop_all"}:
            return await run_sync_in_thread(method, task_id=session_name)
        if local_method == "stop":
            return await run_sync_in_thread(
                method,
                task_id=session_name,
                tunnel_id=str(clean_args.get("tunnel_id") or ""),
            )
        return await run_sync_in_thread(method, task_id=session_name, **clean_args)

    return LLMTool(
        name=name,
        description=description,
        parameters=parameters,
        handler=_handler,
    )


def _build_rem_tools(session_name: str, *, mcp_base_url: str = "") -> list[LLMTool]:
    common_ttl = {
        "ttl_seconds": {
            "type": "integer",
            "description": "Optional lifetime in seconds. 0 means no TTL.",
            "minimum": 0,
            "maximum": 86400,
        },
        "agent_name": {"type": "string", "description": "Optional rem agent alias (-a)."},
    }
    return [
        _build_rem_tool(
            name="mcp__sandbox__rem_start_listener",
            mcp_tool_name="rem_start_listener",
            local_method="start_listener",
            session_name=session_name,
            mcp_base_url=mcp_base_url,
            description=(
                "Start a managed rem listener for this task/session. Use this when the target "
                "needs to callback to this server or when building a relay. The returned secret "
                "and listen_url must be used by the peer."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "listen_url": {
                        "type": "string",
                        "description": "Optional full rem tunnel URL such as tcp://0.0.0.0:34996.",
                    },
                    "listen_host": {
                        "type": "string",
                        "description": "Listener bind host.",
                        "enum": ["0.0.0.0", "127.0.0.1", "localhost"],
                        "default": "0.0.0.0",
                    },
                    "listen_port": {
                        "type": "integer",
                        "description": "Listener port. Omit or use 0 to allocate a free managed port.",
                        "minimum": 0,
                        "maximum": 65535,
                    },
                    "transport": {
                        "type": "string",
                        "description": "rem tunnel transport.",
                        "enum": ["tcp", "udp", "http", "h2", "ws", "wss", "streamhttp"],
                        "default": "tcp",
                    },
                    "secret": {
                        "type": "string",
                        "description": "Optional shared secret (-k). If omitted, a random secret is generated.",
                    },
                    **common_ttl,
                },
                "additionalProperties": False,
            },
        ),
        _build_rem_tool(
            name="mcp__sandbox__rem_start_socks",
            mcp_tool_name="rem_start_socks",
            local_method="start_socks",
            session_name=session_name,
            mcp_base_url=mcp_base_url,
            description=(
                "Connect to a rem listener and expose SOCKS5. remote=false creates a local SOCKS5 "
                "entrypoint in this sandbox; remote=true asks the peer side to expose SOCKS5."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "connect_url": {"type": "string", "description": "rem listener URL, e.g. tcp://server-ip:34996."},
                    "bind_host": {
                        "type": "string",
                        "description": "SOCKS bind host.",
                        "enum": ["127.0.0.1", "localhost", "0.0.0.0"],
                        "default": "127.0.0.1",
                    },
                    "bind_port": {
                        "type": "integer",
                        "description": "SOCKS bind port. Omit or use 0 to allocate.",
                        "minimum": 0,
                        "maximum": 65535,
                    },
                    "remote": {
                        "type": "boolean",
                        "description": "False: local -l socks5. True: remote -r socks5.",
                        "default": False,
                    },
                    "secret": {"type": "string", "description": "Optional shared secret (-k)."},
                    **common_ttl,
                },
                "required": ["connect_url"],
                "additionalProperties": False,
            },
        ),
        _build_rem_tool(
            name="mcp__sandbox__rem_start_port_forward",
            mcp_tool_name="rem_start_port_forward",
            local_method="start_port_forward",
            session_name=session_name,
            mcp_base_url=mcp_base_url,
            timeout=45,
            description=(
                "Connect to a rem listener and create a managed TCP port forward. Default maps "
                "local port://bind_host:bind_port to raw://remote_host:remote_port on the peer side."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "connect_url": {"type": "string", "description": "rem listener URL, e.g. tcp://server-ip:34996."},
                    "remote_host": {"type": "string", "description": "Target host reached from the peer side."},
                    "remote_port": {
                        "type": "integer",
                        "description": "Target TCP port reached from the peer side.",
                        "minimum": 1,
                        "maximum": 65535,
                    },
                    "bind_host": {
                        "type": "string",
                        "description": "Local bind host.",
                        "enum": ["127.0.0.1", "localhost", "0.0.0.0"],
                        "default": "127.0.0.1",
                    },
                    "bind_port": {
                        "type": "integer",
                        "description": "Local bind port. Omit or use 0 to allocate.",
                        "minimum": 0,
                        "maximum": 65535,
                    },
                    "reverse": {
                        "type": "boolean",
                        "description": "False: local port -> peer raw target. True: reverse mapping.",
                        "default": False,
                    },
                    "secret": {"type": "string", "description": "Optional shared secret (-k)."},
                    **common_ttl,
                },
                "required": ["connect_url", "remote_host", "remote_port"],
                "additionalProperties": False,
            },
        ),
        _build_rem_tool(
            name="mcp__sandbox__rem_status",
            mcp_tool_name="rem_status",
            local_method="status",
            session_name=session_name,
            mcp_base_url=mcp_base_url,
            description="List managed rem tunnels for this task/session before creating another one.",
            parameters={"type": "object", "properties": {}, "additionalProperties": False},
        ),
        _build_rem_tool(
            name="mcp__sandbox__rem_stop",
            mcp_tool_name="rem_stop",
            local_method="stop",
            session_name=session_name,
            mcp_base_url=mcp_base_url,
            description="Stop one managed rem tunnel by tunnel_id.",
            parameters={
                "type": "object",
                "properties": {
                    "tunnel_id": {"type": "string", "description": "Tunnel ID returned by rem_start_*."},
                },
                "required": ["tunnel_id"],
                "additionalProperties": False,
            },
        ),
        _build_rem_tool(
            name="mcp__sandbox__rem_stop_all",
            mcp_tool_name="rem_stop_all",
            local_method="stop_all",
            session_name=session_name,
            mcp_base_url=mcp_base_url,
            description="Stop all managed rem tunnels for this task/session.",
            parameters={"type": "object", "properties": {}, "additionalProperties": False},
        ),
    ]


def _build_tool_decision_guide(spec: AgentSpec) -> str:
    """Generate tool-calling decision rules based on agent's available tools."""
    has_code = spec.use_execute_code
    has_ks = spec.use_knowledge_search
    has_rem = _spec_can_use_rem(spec)

    if not has_code and not has_ks and not has_rem:
        return ""

    lines = ["[工具调用决策规则 — 严格遵守]"]

    if has_code:
        lines.extend([
            "你拥有 `mcp__sandbox__execute_code` 工具，所有操作通过 Python 代码完成。",
            "• 实际调用名必须是 `mcp__sandbox__execute_code`，不要写成 `execute_code`。",
            "• 系统命令/CLI 工具 → 用 toolset.terminal（new_session / send_keys / get_output）",
            "• 结构化操作 → 用 toolset.pentest.http/payload/oob/ad 等 Python API",
            "• 禁止用 subprocess/os.system/os.popen — 统一用 toolset.terminal",
        ])

    if has_ks:
        lines.extend([
            "• 安全知识/漏洞信息查询 → 必须用 `mcp__sandbox__knowledge_search`（唯一的知识库检索方式）",
            "• 实际调用名必须是 `mcp__sandbox__knowledge_search`，不要写成 `knowledge_search`。",
        ])

    if has_rem:
        lines.extend([
            "• 内网代理/端口转发/回连隧道 → 优先用 `mcp__sandbox__rem_*` 托管工具，不要直接裸跑 rem。",
            "• 创建新 rem 隧道前先调用 `mcp__sandbox__rem_status`，避免重复开隧道。",
            "• rem 隧道只对当前题目/session 有效；每道题重启后必须重新验证，不要假设旧隧道仍存在。",
            "• 完成或发现隧道异常时调用 `mcp__sandbox__rem_stop` 或 `mcp__sandbox__rem_stop_all` 清理。",
        ])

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
    "• rem — 通过 `mcp__sandbox__rem_*` 托管工具启动/停止；不要直接裸跑 rem 进程",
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
    if not spec.use_execute_code:
        return ""

    profile = spec.tool_profile or ""
    sections: list[str] = ["[可用工具清单 — 已安装可直接使用]"]

    # CLI tools (via toolset.terminal)
    cli_groups = _PROFILE_TO_CLI_TOOLS.get(profile, (_COMMON_CLI_TOOLS,))
    seen: set[str] = set()
    cli_lines: list[str] = []
    for group in cli_groups:
        for line in group:
            if line not in seen:
                seen.add(line)
                cli_lines.append(line)
    if cli_lines:
        sections.append("CLI 工具 (通过 toolset.terminal 调用):")
        sections.extend(cli_lines)

    py_groups = _PROFILE_TO_PY_LIBS.get(profile, ())
    if py_groups:
        sections.append("Python 库 (通过 execute_code 使用):")
        for group in py_groups:
            sections.extend(group)

    if len(sections) <= 1:
        return ""
    return "\n".join(sections)


def _build_tools_for_spec(spec: AgentSpec, session_name: str = "", arena_id: str = "", mcp_base_url: str = "") -> list[LLMTool]:
    tools: list[LLMTool] = []
    if spec.use_execute_code:
        tools.append(
            _build_execute_code_tool(
                session_name,
                agent_name=spec.name,
                tool_profile=spec.tool_profile,
                arena_id=arena_id,
                mcp_base_url=mcp_base_url,
            )
        )
    if spec.use_knowledge_search:
        tools.append(_build_knowledge_search_tool())
    if _spec_can_use_rem(spec):
        tools.extend(_build_rem_tools(session_name, mcp_base_url=mcp_base_url))
    return tools


def _build_knowledge_role(spec: AgentSpec) -> str:
    if spec.name == "recon-agent":
        return "recon_worker"
    if spec.role in {"control", "analysis"}:
        return "path_planner"
    return "exploit_worker"


class _BasePromptAgent:
    def __init__(
        self,
        *,
        spec: AgentSpec,
        cwd: str | Path,
        system_prompt: str,
        tools: list[LLMTool] | None = None,
        max_turns: int | None = None,
        model: str = "",
        base_url: str = "",
        api_key: str = "",
        api_format: str = "",
        fallback_model: str = "",
        fallback_base_url: str = "",
        fallback_api_key: str = "",
        fallback_api_format: str = "",
        primary_max_attempts: int | None = None,
    ) -> None:
        self.spec = spec
        self.agent_name = spec.name
        _model = model or WORKER_MODEL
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
                fallback_model=fallback_model,
                fallback_base_url=fallback_base_url,
                fallback_api_key=fallback_api_key,
                fallback_api_format=fallback_api_format,
                primary_max_attempts=primary_max_attempts,
            )
        else:
            self.runner = ReadOnlyLLMAgent(
                agent_name=self.agent_name,
                system_prompt=system_prompt,
                model=_model,
                base_url=_base_url,
                api_key=_api_key,
                api_format=_api_format,
                fallback_model=fallback_model,
                fallback_base_url=fallback_base_url,
                fallback_api_key=fallback_api_key,
                fallback_api_format=fallback_api_format,
                primary_max_attempts=primary_max_attempts,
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
        fallback_model=DECISION_FALLBACK_MODEL,
        fallback_base_url=DECISION_FALLBACK_BASE_URL,
        fallback_api_key=DECISION_FALLBACK_API_KEY,
        fallback_api_format=DECISION_FALLBACK_FORMAT,
        primary_max_attempts=2,
    )


class SupervisorAgent(_BasePromptAgent):
    def __init__(self, cwd: str | Path, topology_file: str | Path = DEFAULT_TOPOLOGY_FILE, arena_guidance: str = "", arena_id: str = "") -> None:
        _init_decision_agent(
            self, SUPERVISOR_AGENT, cwd, topology_file, arena_guidance, arena_id,
            role_key="supervisor", max_turns=DEFAULT_MAX_TURNS,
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
            role_key="mapper", max_turns=DEFAULT_MAX_TURNS,
        )


class PlannerAgent(_BasePromptAgent):
    def __init__(self, cwd: str | Path, topology_file: str | Path = DEFAULT_TOPOLOGY_FILE, arena_guidance: str = "", arena_id: str = "") -> None:
        _init_decision_agent(
            self, PLANNER_AGENT, cwd, topology_file, arena_guidance, arena_id,
            role_key="planner", max_turns=DEFAULT_MAX_TURNS,
            extra_template_vars={
                "owner_agent_names": build_agent_catalog(
                    get_routable_agents_for_names(get_arena_allowed_routable_agents(arena_id)).values()
                ),
            },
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
            max_turns=DEFAULT_MAX_TURNS,
        )


class ContextCompactorAgent(_BasePromptAgent):
    def __init__(self, cwd: str | Path) -> None:
        cwd_path = Path(cwd)
        prompt_file = _resolve_prompt_file(cwd_path, CONTEXT_COMPACTOR_AGENT.prompt_filename)
        prompt = prompt_file.read_text(encoding="utf-8").strip()
        super().__init__(
            spec=CONTEXT_COMPACTOR_AGENT,
            cwd=cwd,
            system_prompt=prompt,
            tools=[],
            max_turns=DEFAULT_MAX_TURNS,
        )


class SpecialistWorkerAgent:
    """Route worker tasks to the corresponding capability/specialist runtime."""

    agent_name = "specialist-worker-router"

    def __init__(
        self,
        cwd_by_agent_name: dict[str, str | Path] | None = None,
        arena_guidance: str = "",
        arena_id: str = "",
        mcp_base_url: str = "",
    ) -> None:
        self.cwd_by_agent_name = {name: Path(path) for name, path in (cwd_by_agent_name or {}).items()}
        self.arena_guidance = arena_guidance or get_arena_prompt("")
        self.arena_id = str(arena_id or "").strip()
        self.mcp_base_url = mcp_base_url.strip() if mcp_base_url else ""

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
            model=WORKER_MODEL,
            max_turns=DEFAULT_MAX_TURNS,
            task_reminder=task_description.strip(),
            execution_scope=execution_scope or session_key or branch_id or task_description[:80],
            tools=_build_tools_for_spec(spec, sandbox_session_name, self.arena_id, mcp_base_url=self.mcp_base_url),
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
