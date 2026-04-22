"""Task-scoped logging helpers for the web runtime."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any


class TaskAwareFileHandler(logging.Handler):
    """Write log records to the workspace of the run bound to the current context."""

    def __init__(self, task_log_name: str, current_run_id: Any, run_results: dict[str, dict]) -> None:
        super().__init__()
        self.task_log_name = task_log_name
        self.current_run_id = current_run_id
        self.run_results = run_results

    @staticmethod
    def append_log_line(log_file: Path, message: str) -> None:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        with log_file.open("a", encoding="utf-8") as file_obj:
            file_obj.write(message + "\n")

    def emit(self, record: logging.LogRecord) -> None:
        try:
            run_id = str(self.current_run_id.get()).strip()
            workspace_dir = str(self.run_results.get(run_id, {}).get("workspace_dir", "")).strip()
            if not run_id or not workspace_dir:
                return
            task_log_file = Path(workspace_dir) / "logs" / self.task_log_name
            self.append_log_line(task_log_file, self.format(record))
        except Exception:
            self.handleError(record)
