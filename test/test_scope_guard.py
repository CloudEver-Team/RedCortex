import unittest

from src.core.runtime.scope import ScopePolicy, ScopeViolation, extract_target_hosts, validate_target_scope


class ScopeGuardTests(unittest.TestCase):
    def test_extracts_url_and_ip_targets(self) -> None:
        hosts = extract_target_hosts("入口 http://10.0.0.5:8080/，备用 https://target.local 和 192.168.1.10")
        self.assertEqual(hosts, ("10.0.0.5", "target.local", "192.168.1.10"))

    def test_private_targets_are_allowed_by_default(self) -> None:
        validate_target_scope("http://10.0.0.5:8080/login")
        validate_target_scope("172.20.0.3")

    def test_public_ip_is_rejected_without_explicit_authorization(self) -> None:
        with self.assertRaises(ScopeViolation):
            validate_target_scope("http://8.8.8.8/")

    def test_allow_list_can_authorize_domain_targets(self) -> None:
        policy = ScopePolicy(allowed_hosts=("example.com",))
        validate_target_scope("https://example.com/login", policy=policy)

    def test_public_targets_can_be_globally_enabled_for_authorized_runs(self) -> None:
        policy = ScopePolicy(allow_public_targets=True)
        validate_target_scope("https://example.com/login 8.8.8.8", policy=policy)


if __name__ == "__main__":
    unittest.main()
