"""Wake a waiting host from the daemon's local inbox without consuming Redis."""

from __future__ import annotations

import json
import math
import time
from pathlib import Path

from agent_collab.schema import ProtocolMessage, TaskStatus, validate_safe_id


def wait_local(directory: Path, agent: str, offset: int, timeout: float) -> dict:
    """Return one complete record's metadata. The caller owns its byte offset."""
    validate_safe_id(agent, "agent")
    if offset < 0 or not math.isfinite(timeout) or timeout < 0:
        raise ValueError("Offset and timeout must be finite and non-negative")
    path = directory / f"{agent}_inbox.jsonl"
    deadline = time.monotonic() + timeout
    while True:
        try:
            with path.open("rb") as inbox:
                if inbox.seek(0, 2) < offset:
                    return {"event": "reset", "offset": 0}
                inbox.seek(offset)
                line = inbox.readline()
        except FileNotFoundError:
            line = b""

        if line.endswith(b"\n"):
            try:
                record = json.loads(line)
                message = ProtocolMessage.model_validate(record["message"])
            except (KeyError, TypeError, ValueError):
                # Preserve the cursor and avoid echoing a damaged message.
                return {"event": "review", "offset": offset}
            review = (
                record.get("flagged_injection") is not False
                or message.status == TaskStatus.NEEDS_HUMAN_REVIEW
                or "[REVIEW:SUSPICIOUS_DATA]" in message.data
            )
            if review:
                return {"event": "review", "offset": offset}
            return {
                "event": "message",
                "offset": offset + len(line),
                "task": message.task,
                "sender": message.sender,
                "type": message.type.value,
            }

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return {"event": "timeout", "offset": offset}
        time.sleep(min(0.5, remaining))
