"""Durable de-duplication store for competition flag submissions."""

from __future__ import annotations

import json
import logging
import os
import threading
from pathlib import Path

logger = logging.getLogger(__name__)


class FlagSubmissionStore:
    """Persist attempted flags per challenge so retries do not resubmit them."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.flags: dict[str, set[str]] = {}
        self.loaded = False
        self.lock = threading.Lock()

    def load_unlocked(self) -> None:
        """Load persisted attempts. Caller must hold ``self.lock``."""
        if self.loaded:
            return
        self.loaded = True
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except Exception as exc:
            logger.warning("Failed to load submitted flag attempts: %r", exc)
            return
        if not isinstance(payload, dict):
            return
        for challenge_code, flags in payload.items():
            if not isinstance(flags, list):
                continue
            normalized_flags = {str(flag).strip().lower() for flag in flags if str(flag).strip()}
            if normalized_flags:
                self.flags[str(challenge_code)] = normalized_flags

    def persist_unlocked(self) -> None:
        """Persist attempts atomically. Caller must hold ``self.lock``."""
        payload = {
            challenge_code: sorted(flags)
            for challenge_code, flags in sorted(self.flags.items())
            if flags
        }
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = self.path.with_name(f".{self.path.name}.tmp-{os.getpid()}")
            tmp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp_path.replace(self.path)
        except Exception as exc:
            logger.warning("Failed to persist submitted flag attempts: %r", exc)

    def remember(self, challenge_code: str, flag: str) -> bool:
        """Return ``False`` if the same challenge already attempted this flag."""
        normalized_code = str(challenge_code).strip()
        normalized_flag = str(flag).strip().lower()
        if not normalized_code or not normalized_flag:
            return False
        with self.lock:
            self.load_unlocked()
            submitted_flags = self.flags.setdefault(normalized_code, set())
            if normalized_flag in submitted_flags:
                return False
            submitted_flags.add(normalized_flag)
            self.persist_unlocked()
            return True

    def reset(self, *, path: str | Path | None = None) -> None:
        """Clear in-memory state, optionally pointing the store at a new path."""
        with self.lock:
            if path is not None:
                self.path = Path(path)
            self.flags.clear()
            self.loaded = False
