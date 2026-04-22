import asyncio
import json
import tempfile
import unittest
from pathlib import Path

from src.web import server


class FakeCompetitionClient:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def submit_flag(self, code: str, flag: str) -> dict:
        self.calls.append((code, flag))
        return {"correct": False, "flag_got_count": 0, "flag_count": 1}


class FlagSubmissionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.original_path = server.FLAG_SUBMISSION_STORE.path
        self.store_path = Path(self.tmpdir.name) / "submitted_flags.json"
        server.FLAG_SUBMISSION_STORE.reset(path=self.store_path)

    def tearDown(self) -> None:
        server.FLAG_SUBMISSION_STORE.reset(path=self.original_path)
        self.tmpdir.cleanup()

    def test_submit_each_flag_once_even_when_wrong(self) -> None:
        client = FakeCompetitionClient()
        run_result = {"flag": "flag{wrong_but_real_123}"}

        first = asyncio.run(server._submit_competition_flags(client, "chal-1", run_result))
        second = asyncio.run(server._submit_competition_flags(client, "chal-1", run_result))

        self.assertEqual(client.calls, [("chal-1", "flag{wrong_but_real_123}")])
        self.assertEqual(len(first), 1)
        self.assertEqual(second, [])

    def test_submission_attempt_dedupe_survives_memory_reset(self) -> None:
        client = FakeCompetitionClient()
        run_result = {"flag": "flag{wrong_but_real_456}"}

        first = asyncio.run(server._submit_competition_flags(client, "chal-2", run_result))
        server.FLAG_SUBMISSION_STORE.reset(path=self.store_path)
        second = asyncio.run(server._submit_competition_flags(client, "chal-2", run_result))

        payload = json.loads(self.store_path.read_text(encoding="utf-8"))
        self.assertEqual(client.calls, [("chal-2", "flag{wrong_but_real_456}")])
        self.assertEqual(payload, {"chal-2": ["flag{wrong_but_real_456}"]})
        self.assertEqual(len(first), 1)
        self.assertEqual(second, [])


if __name__ == "__main__":
    unittest.main()
