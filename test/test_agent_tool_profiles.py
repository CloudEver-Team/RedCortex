import unittest

from src.core.agent_tool_profiles import build_execute_code_env, get_agent_tool_profile, get_tool_profile


class AgentToolProfileTests(unittest.TestCase):
    def test_agent_profile_mapping_covers_core_roles(self) -> None:
        self.assertEqual(get_agent_tool_profile("supervisor-orchestrator").name, "control_readonly")
        self.assertEqual(get_agent_tool_profile("recon-agent").name, "recon_light")
        self.assertEqual(get_agent_tool_profile("web-vuln-agent").name, "web_specialist")
        self.assertEqual(get_agent_tool_profile("ad-domain-agent").name, "host_domain_specialist")

    def test_execute_code_env_contains_acl_fields(self) -> None:
        env = build_execute_code_env("recon-agent", "recon_light", "")
        self.assertEqual(env["SANDBOX_AGENT_NAME"], "recon-agent")
        self.assertEqual(env["SANDBOX_TOOL_PROFILE"], "recon_light")
        self.assertIn("http_ops", env["SANDBOX_ALLOWED_CAPABILITIES"])
        self.assertEqual(env["SANDBOX_ALLOW_TERMINAL"], "1")
        self.assertEqual(env["SANDBOX_ARENA_ID"], "unified")
        self.assertEqual(env["SANDBOX_ARENA_TOOL_BUDGET"], "unified")
        self.assertIn("httpx", env["SANDBOX_ARENA_PREFERRED_TOOLS"])

    def test_payload_profile_keeps_terminal_enabled(self) -> None:
        profile = get_tool_profile("payload_specialist")
        self.assertTrue(profile.allow_terminal)


if __name__ == "__main__":
    unittest.main()
