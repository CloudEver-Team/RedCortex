"""Persistent evidence index and artifact helpers."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from pathlib import Path
from typing import Any


def _stringify(value: Any) -> str:
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, ensure_ascii=False, indent=2, default=str)
    except TypeError:
        return str(value)


class EvidenceStore:
    def __init__(self, state_dir: str | Path, artifacts_dir: str | Path) -> None:
        self.state_dir = Path(state_dir)
        self.artifacts_dir = Path(artifacts_dir)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.artifacts_dir.mkdir(parents=True, exist_ok=True)
        self.index_path = self.state_dir / "evidence_index.json"

    def load_index(self) -> list[dict[str, Any]]:
        if not self.index_path.exists():
            return []
        try:
            payload = json.loads(self.index_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return []
        return payload if isinstance(payload, list) else []

    def save_index(self, records: list[dict[str, Any]]) -> None:
        self.index_path.write_text(
            json.dumps(records, ensure_ascii=False, indent=2, default=str) + "\n",
            encoding="utf-8",
        )

    def record(
        self,
        *,
        kind: str,
        content: Any,
        source_task: str,
        summary: str = "",
        metadata: dict[str, Any] | None = None,
    ) -> str:
        text = _stringify(content).strip()
        if not text:
            return ""
        digest = hashlib.sha1(text.encode("utf-8")).hexdigest()[:12]
        evidence_id = f"ev-{digest}"
        artifact_name = f"{evidence_id}-{kind}.txt"
        artifact_path = self.artifacts_dir / artifact_name
        artifact_path.write_text(text + "\n", encoding="utf-8")
        records = self.load_index()
        records = [item for item in records if item.get("id") != evidence_id]
        records.append(
            {
                "id": evidence_id,
                "kind": kind,
                "summary": summary or text[:240],
                "source_task": source_task,
                "artifact_path": str(artifact_path),
                "metadata": dict(metadata or {}),
                "created_at": datetime.now().isoformat(),
            }
        )
        self.save_index(records)
        return evidence_id

    def record_result(self, result: dict[str, Any], *, source_task: str) -> list[str]:
        evidence_ids: list[str] = []
        for item in result.get("evidence", []) if isinstance(result.get("evidence"), list) else []:
            evidence_id = self.record(kind="worker-evidence", content=item, source_task=source_task)
            if evidence_id:
                evidence_ids.append(evidence_id)
        for item in result.get("findings", []) if isinstance(result.get("findings"), list) else []:
            evidence_id = self.record(kind="finding", content=item, source_task=source_task)
            if evidence_id:
                evidence_ids.append(evidence_id)
        flag = str(result.get("flag", "")).strip()
        if flag:
            evidence_id = self.record(
                kind="flag",
                content=flag,
                source_task=source_task,
                summary="Captured flag",
            )
            if evidence_id:
                evidence_ids.append(evidence_id)
        return evidence_ids
