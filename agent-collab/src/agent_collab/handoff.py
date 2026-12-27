"""Convert an explicit provider quota event into a normal board handoff."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from agent_collab.bridge import CollabBridge
from agent_collab.schema import (
    MAX_POINTER_LEN,
    MessageType,
    TaskStatus,
    validate_safe_id,
)
from agent_collab.security import restrict_path_permissions, scan_for_injection, scan_for_secrets


class Checkpoint(BaseModel):
    """Only explicit work state crosses agents. No transcript or environment dump."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, strict=True)

    event_id: str = Field(min_length=1, max_length=64)
    remaining_percent: int = Field(ge=0, le=100)
    decision: str = Field(min_length=1, max_length=400)
    revision: str = Field(min_length=1, max_length=120)
    last_check: str = Field(min_length=1, max_length=400)
    next_step: str = Field(min_length=1, max_length=400)
    pointer: str = Field(min_length=1, max_length=MAX_POINTER_LEN)


def _record_or_verify_event(state_dir: Path, identity_key: str, payload_hash: str) -> None:
    """F4: reject reusing an event_id for a different checkpoint before sending."""
    state_dir.mkdir(parents=True, exist_ok=True)
    db_path = state_dir / "handoff-events.sqlite3"
    with closing(sqlite3.connect(db_path)) as db:
        with db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                "CREATE TABLE IF NOT EXISTS handoff_events (id TEXT PRIMARY KEY, payload_hash TEXT NOT NULL)"
            )
            row = db.execute("SELECT payload_hash FROM handoff_events WHERE id=?", (identity_key,)).fetchone()
            if row is not None:
                if row[0] != payload_hash:
                    raise ValueError("event_id already used for a different checkpoint; use a new event_id")
            else:
                db.execute("INSERT INTO handoff_events VALUES (?, ?)", (identity_key, payload_hash))
    restrict_path_permissions(db_path)


def handoff_if_low(
    bridge: CollabBridge,
    recipient: str,
    task: str,
    checkpoint: Checkpoint,
    threshold: int,
    *,
    succession: tuple[str, str] | None = None,
) -> dict:
    """Notify an approved recipient. This never reassigns work or changes roles."""
    validate_safe_id(recipient, "recipient")
    validate_safe_id(checkpoint.event_id, "event_id", 64)
    if recipient == bridge.agent_id:
        raise ValueError("Choose a different handoff recipient")
    if not 0 <= threshold <= 100:
        raise ValueError("Threshold must be between 0 and 100")
    if checkpoint.remaining_percent > threshold:
        return {"event": "above_threshold"}

    payload = checkpoint.model_dump(exclude={"pointer", "event_id"})
    if succession is not None:
        team, office = succession
        payload["succession"] = {"team": team, "office": office, "event_id": checkpoint.event_id}
    data = json.dumps(
        payload,
        sort_keys=True,
        ensure_ascii=False,
    )
    for field in (data, checkpoint.pointer):
        if not scan_for_secrets(field).ok or not scan_for_injection(field).ok:
            raise ValueError("Checkpoint requires manual review")

    # Stable across delivery retries for a single provider event.
    identity = ["quota", bridge.project, bridge.agent_id, recipient, task, checkpoint.event_id]
    if succession is not None:
        identity.extend(succession)
    message_id = hashlib.sha256(json.dumps(identity).encode()).hexdigest()[:32]
    state_dir = getattr(getattr(bridge, "keystore", None), "base_dir", None)
    if isinstance(state_dir, (str, Path)):
        payload_hash = hashlib.sha256((data + "\n" + checkpoint.pointer).encode("utf-8")).hexdigest()
        _record_or_verify_event(Path(state_dir), message_id, payload_hash)
    stream_id = bridge.send_to_agent(
        recipient=recipient,
        msg_type=MessageType.HANDOFF,
        task=task,
        status=TaskStatus.IN_PROGRESS,
        data=data,
        pointer=checkpoint.pointer,
        msg_id=message_id,
    )
    return {"event": "handoff_sent", "stream_id": stream_id}
