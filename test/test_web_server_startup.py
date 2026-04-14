import unittest
from unittest.mock import AsyncMock, patch

import src.web.server as server


class WebServerStartupTests(unittest.IsolatedAsyncioTestCase):
    async def test_strict_startup_fails_before_mcp_manager_starts(self) -> None:
        with (
            patch.object(server, "_refresh_system_health", return_value={"status": "error", "failed_checks": ["x"], "checks": {"x": {"detail": "boom"}}}),
            patch.object(server, "summarize_failed_checks", return_value="boom"),
            patch.object(server, "strict_startup_enabled", return_value=True),
            patch.object(server, "_start_mcp_manager", new=AsyncMock()) as start_mock,
        ):
            with self.assertRaises(RuntimeError):
                await server.startup_mcp_manager()
            start_mock.assert_not_awaited()

    async def test_non_strict_startup_continues_with_degraded_mode(self) -> None:
        with (
            patch.object(server, "_refresh_system_health", return_value={"status": "error", "failed_checks": ["x"], "checks": {"x": {"detail": "boom"}}}),
            patch.object(server, "summarize_failed_checks", return_value="boom"),
            patch.object(server, "strict_startup_enabled", return_value=False),
            patch.object(server, "_start_mcp_manager", new=AsyncMock()) as start_mock,
        ):
            await server.startup_mcp_manager()
            start_mock.assert_awaited_once()

    async def test_shutdown_skips_close_when_manager_never_started(self) -> None:
        with patch.object(server, "MCP_MANAGER_STARTED", False), patch.object(server, "MCP_LIFESPAN_STACK") as stack_mock:
            await server.shutdown_mcp_manager()
            stack_mock.aclose.assert_not_called()


if __name__ == "__main__":
    unittest.main()
