import unittest

from src.core.orchestration.result_utils import is_empty_result


class ActionGuardTests(unittest.TestCase):
    def test_empty_result_without_signal_is_empty(self) -> None:
        self.assertTrue(is_empty_result({"findings": [], "evidence": [], "flag": ""}))

    def test_flag_or_evidence_makes_result_non_empty(self) -> None:
        self.assertFalse(is_empty_result({"flag": "flag{ok}"}))
        self.assertFalse(is_empty_result({"evidence": ["HTTP 200 response diff"]}))


if __name__ == "__main__":
    unittest.main()
