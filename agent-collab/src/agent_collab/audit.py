"""Append-only JSONL audit log written before stream trimming."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict

from agent_collab.schema import utc_now_iso


class AuditLog:
    """Appends structured audit events to a local JSONL file."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def append(self, event: str, payload: Dict[str, Any]) -> None:
        record = {
            "ts": utc_now_iso(),
            "event": event,
            **payload,
        }
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")

    def read_all(self) -> list[Dict[str, Any]]:
        if not self.path.exists():
            return []
        lines = self.path.read_text(encoding="utf-8").splitlines()
        return [json.loads(line) for line in lines if line.strip()]
