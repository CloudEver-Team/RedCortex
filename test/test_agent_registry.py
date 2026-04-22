import unittest

from src.core.registry.agents import (
    RECON_AGENT,
    SUPERVISOR_AGENT,
    WRITEUP_SUBMISSION_AGENT,
    get_workflow_agent_names,
    infer_owner_from_text,
)
from src.core.registry.arena_profiles import get_arena_allowed_routable_agents
from src.core.registry.workflow_profiles import DEFAULT_WORKFLOW_ID, normalize_workflow_id


class AgentRegistryTests(unittest.TestCase):
    def test_workflow_agent_names_include_control_workers_and_writeup(self) -> None:
        agent_names = get_workflow_agent_names()
        self.assertIn(SUPERVISOR_AGENT.name, agent_names)
        self.assertIn(RECON_AGENT.name, agent_names)
        self.assertIn(WRITEUP_SUBMISSION_AGENT.name, agent_names)
        self.assertNotIn("evidence-verification-agent", agent_names)

    def test_infer_owner_routes_common_specialist_cases(self) -> None:
        self.assertEqual(infer_owner_from_text("验证 oauth token 越权"), "api-auth-logic-agent")
        self.assertEqual(infer_owner_from_text("检查 kerberoast 与 dcsync 机会"), "ad-domain-agent")
        self.assertEqual(infer_owner_from_text("metadata iam s3 bucket"), "cloud-container-security-agent")

    def test_infer_owner_respects_arena_allowlist(self) -> None:
        unified_allowed = get_arena_allowed_routable_agents("")
        self.assertEqual(
            infer_owner_from_text("检查 kerberoast 与 dcsync 机会", fallback="web-vuln-agent", allowed_agent_names=unified_allowed),
            "ad-domain-agent",
        )

    def test_workflow_id_defaults_and_rejects_unknown_values(self) -> None:
        self.assertEqual(normalize_workflow_id(""), DEFAULT_WORKFLOW_ID)
        with self.assertRaises(ValueError):
            normalize_workflow_id("compact-dual-agent")


if __name__ == "__main__":
    unittest.main()
