import unittest
from unittest.mock import patch

from src.agents import layered
from src.core.registry.tool_profiles import build_execute_code_env, get_agent_tool_profile, get_tool_profile


class AgentToolProfileTests(unittest.TestCase):
    def test_agent_profile_mapping_covers_core_roles(self) -> None:
        self.assertEqual(get_agent_tool_profile("supervisor-orchestrator").name, "control_readonly")
        self.assertEqual(get_agent_tool_profile("recon-agent").name, "recon_light")
        self.assertEqual(get_agent_tool_profile("web-vuln-agent").name, "web_specialist")
        self.assertEqual(get_agent_tool_profile("ad-domain-agent").name, "host_domain_specialist")

    def test_execute_code_env_contains_acl_fields(self) -> None:
        env = build_execute_code_env("recon-agent", "recon_light")
        self.assertEqual(env["SANDBOX_TOOL_PROFILE"], "recon_light")
        self.assertIn("http_ops", env["SANDBOX_ALLOWED_CAPABILITIES"])
        self.assertEqual(env["SANDBOX_ALLOW_TERMINAL"], "1")

    def test_payload_profile_keeps_terminal_enabled(self) -> None:
        profile = get_tool_profile("payload_specialist")
        self.assertTrue(profile.allow_terminal)

    def test_remote_execute_code_receives_agent_environment(self) -> None:
        env = build_execute_code_env("web-vuln-agent", "web_specialist")
        with patch.object(layered, "_call_mcp_tool", return_value=[{"type": "ok"}]) as mocked_call:
            result = layered._call_mcp_execute_code("http://sandbox/mcp", "session-a", "print(1)", 3, env)

        self.assertEqual(result, [{"type": "ok"}])
        self.assertEqual(mocked_call.call_args.args[2], "execute_code")
        self.assertEqual(mocked_call.call_args.args[3]["environment"], env)


if __name__ == "__main__":
    unittest.main()
