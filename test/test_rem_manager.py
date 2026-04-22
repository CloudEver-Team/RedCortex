from __future__ import annotations

import json
import os
import stat
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from src.core.runtime.rem import RemManager


class RemManagerTest(unittest.TestCase):
    def _fake_rem(self, root: Path) -> Path:
        path = root / "rem"
        path.write_text(
            "#!/bin/sh\n"
            "printf '%s\\n' \"$@\" >> \"$REM_FAKE_LOG\"\n"
            "trap 'exit 0' TERM INT\n"
            "while true; do sleep 1; done\n",
            encoding="utf-8",
        )
        path.chmod(path.stat().st_mode | stat.S_IXUSR)
        return path

    def test_start_status_and_stop_listener(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            log_path = root / "fake_rem_args.log"
            fake_rem = self._fake_rem(root)
            with patch.dict(os.environ, {"REM_BIN": str(fake_rem), "REM_FAKE_LOG": str(log_path)}):
                manager = RemManager(state_dir=root / "state")
                result = manager.start_listener(
                    task_id="task/a",
                    listen_host="127.0.0.1",
                    listen_port=0,
                    secret="shared-key",
                    agent_name="agent/x",
                    ttl_seconds=60,
                )
                try:
                    deadline = time.time() + 2
                    while not log_path.exists() and time.time() < deadline:
                        time.sleep(0.05)

                    self.assertTrue(result["running"])
                    self.assertEqual(result["kind"], "listener")
                    self.assertEqual(result["secret"], "shared-key")
                    self.assertTrue(result["listen_url"].startswith("tcp://127.0.0.1:"))
                    self.assertTrue(Path(result["log_path"]).exists())

                    status_result = manager.status(task_id="task/a")
                    self.assertEqual(status_result["count"], 1)
                    self.assertTrue(status_result["tunnels"][0]["running"])

                    args_log = log_path.read_text(encoding="utf-8")
                    self.assertIn("-s", args_log)
                    self.assertIn("-k", args_log)
                    self.assertIn("shared-key", args_log)
                    self.assertIn("-a", args_log)
                    self.assertIn("agent-x", args_log)

                    stop_result = manager.stop(task_id="task/a", tunnel_id=result["tunnel_id"])
                    self.assertEqual(stop_result["count"], 1)
                    self.assertEqual(manager.status(task_id="task/a")["count"], 0)
                finally:
                    manager.stop_all(task_id="task/a")

    def test_start_socks_records_local_endpoint(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            fake_rem = self._fake_rem(root)
            with patch.dict(os.environ, {"REM_BIN": str(fake_rem), "REM_FAKE_LOG": str(root / "args.log")}):
                manager = RemManager(state_dir=root / "state")
                result = manager.start_socks(
                    task_id="task-b",
                    connect_url="tcp://127.0.0.1:34996",
                    bind_host="127.0.0.1",
                    bind_port=0,
                    secret="k",
                )
                try:
                    self.assertEqual(result["kind"], "socks")
                    self.assertTrue(result["local_url"].startswith("socks5://127.0.0.1:"))
                    self.assertEqual(result["remote_url"], "")
                    registry = json.loads((root / "state" / "registry.json").read_text(encoding="utf-8"))
                    self.assertEqual(len(registry), 1)
                    self.assertIn("-l", registry[0]["args"])
                finally:
                    manager.stop_all(task_id="task-b")

    def test_rejects_invalid_tunnel_url(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            fake_rem = self._fake_rem(root)
            with patch.dict(os.environ, {"REM_BIN": str(fake_rem), "REM_FAKE_LOG": str(root / "args.log")}):
                manager = RemManager(state_dir=root / "state")
                with self.assertRaises(ValueError):
                    manager.start_socks(task_id="task", connect_url="raw://127.0.0.1:1")


if __name__ == "__main__":
    unittest.main()
