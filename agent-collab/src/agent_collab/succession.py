"""Lead-only work handoff. Board authority is always granted separately."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

import redis
from pydantic import BaseModel, ConfigDict, Field, field_validator

from agent_collab.bridge import CollabBridge, LEAD_RECORD_TTL_SECONDS
from agent_collab.handoff import Checkpoint, handoff_if_low
from agent_collab.schema import (
    MAX_TASK_LEN,
    MessageType,
    Role,
    TaskStatus,
    parse_utc_iso,
    validate_safe_id,
)
from agent_collab.security import (
    restrict_path_permissions,
    scan_for_injection,
    scan_for_secrets,
)

Office = Literal["orchestrator", "manager"]
MINIMUM_RESERVE = 20


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    team: str

    @field_validator("team")
    @classmethod
    def check_team(cls, value: str) -> str:
        return validate_safe_id(value, "team")


class Order(Record):
    """The two explicit lists are also the team allowlists. Empty means nobody."""

    orchestrator: list[str]
    manager: list[str]
    excluded: list[str] = Field(default_factory=list)
    fresh_seconds: int = Field(default=300, ge=1, le=3600)

    @field_validator("manager", "orchestrator", "excluded")
    @classmethod
    def check_names(cls, names: list[str]) -> list[str]:
        if len(set(names)) != len(names):
            raise ValueError("Duplicate agent in list")
        return [validate_safe_id(name, "agent") for name in names]


class Lead(Record):
    developer: str
    enabled: bool


class Availability(Record):
    office: Office
    task: str
    event_id: str
    holder: str
    accepted: bool
    available: bool
    remaining_percent: int | None = Field(ge=0, le=100)
    observed_at: str


def _topic(*parts: str) -> str:
    return "lead-" + hashlib.sha256(json.dumps(parts).encode()).hexdigest()[:40]


def publish_record(bridge: CollabBridge, record: Record, recipient: str) -> str:
    """Use normal authenticated messages. No private keys or authority are transferred."""
    issuer = bridge.agent_id
    roles = bridge.keystore.effective_roles(issuer)
    kind = MessageType.APPROVAL
    if isinstance(record, Order):
        role = Role.MANAGER
        topic = _topic("order", record.team)
    elif isinstance(record, Lead):
        role = Role.MANAGER if Role.MANAGER in roles else Role.ORCHESTRATOR
        if record.enabled and Role.DEVELOPER not in bridge.keystore.effective_roles(record.developer):
            raise PermissionError("Lead must be an approved developer")
        topic = _topic("lead", record.team, record.developer)
    elif isinstance(record, Availability):
        role = Role.DEVELOPER
        kind = MessageType.STATUS
        if recipient != record.holder:
            raise ValueError("Acceptance must address the current holder")
        topic = _topic("accept", record.team, record.office, record.task, record.event_id, recipient, issuer)
    else:
        raise TypeError("Unknown lead record")
    if role not in roles:
        raise PermissionError("Missing required board role")
    detail_ttl = LEAD_RECORD_TTL_SECONDS if isinstance(record, (Order, Lead)) else None
    return bridge.send_to_agent(
        recipient=recipient,
        role=role,
        msg_type=kind,
        task=topic,
        status=TaskStatus.READY_FOR_REVIEW,
        data=record.model_dump_json(),
        detail_ttl_seconds=detail_ttl,
    )


class ManualReview(Exception):
    """Flagged records must halt selection."""


def _read(bridge, topic, model, permitted, sender=None):
    kind = MessageType.STATUS if model is Availability else MessageType.APPROVAL
    item = bridge.get_detail(topic, msg_type=kind)
    if item is None:
        return None
    msg = item.message
    if (
        item.flagged_injection
        or msg.status == TaskStatus.NEEDS_HUMAN_REVIEW
        or "[REVIEW:SUSPICIOUS_DATA]" in msg.data
    ):
        raise ManualReview
    if (
        msg.task != topic
        or msg.type != kind
        or msg.role not in permitted
        or msg.status != TaskStatus.READY_FOR_REVIEW
        or (sender and sender != msg.sender)
        or msg.role not in bridge.keystore.effective_roles(msg.sender)
    ):
        return None
    try:
        return model.model_validate_json(msg.data)
    except ValueError:
        return None


def _choose(bridge, team, office, task, event_id, now):
    order = _read(bridge, _topic("order", team), Order, {Role.MANAGER})
    if not order or order.team != team:
        return None
    priority = order.manager if office == "manager" else order.orchestrator
    for candidate in priority:
        if candidate == bridge.agent_id or candidate in order.excluded:
            continue
        if Role.DEVELOPER not in bridge.keystore.effective_roles(candidate):
            continue
        lead = _read(bridge, _topic("lead", team, candidate), Lead, {Role.MANAGER, Role.ORCHESTRATOR})
        if not lead or lead.team != team or lead.developer != candidate or not lead.enabled:
            continue
        scope = (team, office, task, event_id, bridge.agent_id)
        availability = _read(
            bridge, _topic("accept", *scope, candidate), Availability, {Role.DEVELOPER}, candidate
        )
        if (
            not availability
            or (
                availability.team,
                availability.office,
                availability.task,
                availability.event_id,
                availability.holder,
            )
            != scope
        ):
            continue
        try:
            age = (now - parse_utc_iso(availability.observed_at)).total_seconds()
        except ValueError:
            continue
        if (
            0 <= age <= order.fresh_seconds
            and availability.accepted
            and availability.available
            and availability.remaining_percent is not None
            and availability.remaining_percent > MINIMUM_RESERVE
        ):
            return candidate
    return None


def succeed(
    bridge: CollabBridge,
    state: Path,
    team: str,
    office: Office,
    task: str,
    checkpoint: Checkpoint,
    *,
    retry_unconfirmed: bool = False,
) -> dict:
    """Persist before dispatch. An ambiguous send never cascades to a second recipient."""
    validate_safe_id(team, "team")
    validate_safe_id(task, "task", MAX_TASK_LEN)
    validate_safe_id(checkpoint.event_id, "event_id", 64)
    if office not in ("manager", "orchestrator") or Role(office) not in bridge.keystore.effective_roles(
        bridge.agent_id
    ):
        raise PermissionError("Only an authorized holder can hand off this role")
    if checkpoint.remaining_percent > MINIMUM_RESERVE:
        return {"event": "above_threshold"}
    body = checkpoint.model_dump_json()
    if not scan_for_secrets(body).ok or not scan_for_injection(body).ok:
        raise ManualReview
    key = _topic(bridge.project, team, office, bridge.agent_id, task, checkpoint.event_id)
    folder = state / "lead-checkpoints"
    folder.mkdir(parents=True, exist_ok=True)
    restrict_path_permissions(folder)
    with closing(sqlite3.connect(folder / "events.sqlite3")) as db:
        with db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                "CREATE TABLE IF NOT EXISTS events (id TEXT PRIMARY KEY, scope TEXT, body TEXT, result TEXT)"
            )
            previous = db.execute("SELECT body,result FROM events WHERE id=?", (key,)).fetchone()
            if previous:
                if previous[0] != body:
                    raise ValueError("Event ID already used for another checkpoint")
                prev_result = json.loads(previous[1])
                if not (
                    retry_unconfirmed
                    and prev_result.get("reason") == "delivery_unconfirmed"
                    and prev_result.get("recipient")
                ):
                    return prev_result
                retry_target = str(prev_result["recipient"])
            else:
                retry_target = None
                scope = json.dumps([bridge.project, team, office, bridge.agent_id, task])
                result = {"event": "saved_stop", "reason": "selection_interrupted", "checkpoint": key}
                db.execute("INSERT INTO events VALUES (?, ?, ?, ?)", (key, scope, body, json.dumps(result)))

        def save(outcome):
            with db:
                db.execute("UPDATE events SET result=? WHERE id=?", (json.dumps(outcome), key))
            return outcome

        if retry_target is not None:
            # F2: retry ONLY the stored recipient with the same deterministic msg_id.
            # Never re-run _choose() and never cascade to a second candidate.
            try:
                sent = handoff_if_low(
                    bridge, retry_target, task, checkpoint, MINIMUM_RESERVE, succession=(team, office)
                )
            except ManualReview:
                return save({**prev_result, "reason": "human_review_required"})
            except (redis.exceptions.RedisError, OSError):
                return prev_result
            return save({**sent, "checkpoint": key, "recipient": retry_target, "authority_changed": False})

        try:
            target = _choose(bridge, team, office, task, checkpoint.event_id, datetime.now(UTC))
            if not target:
                return save({**result, "reason": "no_eligible_lead"})
            save({**result, "reason": "delivery_unconfirmed", "recipient": target})
            sent = handoff_if_low(
                bridge, target, task, checkpoint, MINIMUM_RESERVE, succession=(team, office)
            )
        except ManualReview:
            return save({**result, "reason": "human_review_required"})
        except (redis.exceptions.RedisError, OSError):
            return json.loads(db.execute("SELECT result FROM events WHERE id=?", (key,)).fetchone()[0])
        return save({**sent, "checkpoint": key, "recipient": target, "authority_changed": False})
