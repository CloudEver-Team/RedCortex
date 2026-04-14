"""Compatibility wrapper that mounts the original service-side Python executor MCP."""

from service.python_executor_mcp import sandbox_mcp_app, sandbox_mcp_session_manager

__all__ = ["sandbox_mcp_app", "sandbox_mcp_session_manager"]
