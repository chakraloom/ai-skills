"""Redis Streams bridge sitting between Redis and local coding agents.

Responsibilities:
- Validate every message against the v1 schema (drops unknown versions / bad shapes).
- Enforce role-to-message-type permissions in code on BOTH sender AND receiver.
- Bind every signed envelope to its exact `target` stream/key and unique `msg_id`
  to prevent replay and cross-stream re-injection attacks.
- Scan outgoing messages for accidental secrets (blocks send).
- Scan BOTH `data` and `pointer` for prompt-injection phrases (flags for human review).
- Hybrid multi-recipient encrypt + sign EVERY Redis value (streams, summaries, details,
  and TCP-style delivery receipts) using libsodium (PyNaCl): ZERO plaintext ever enters Redis.
- Scope private DM summaries strictly to {sender, recipient} + oversight (never all agents).
- Preserve per-type detail keys (`detail:{task}:{type}`) alongside latest `detail:{task}`.
- Check Manager-signed approvals, revocation list, and message expiry on every message.
- Auto-XACK dropped/invalid entries so they never stall in the PEL.
- Support non-destructive `peek_inbox()` / `peek_stream()` reads.
- Append every accepted/rejected event to an audit log before trimming streams.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple

import redis
from pydantic import ValidationError

from agent_collab.audit import AuditLog
from agent_collab.crypto import KeyStore, seal_and_sign, verify_and_open
from agent_collab.redis_gate import (
    INBOX_MODE_LEGACY,
    INBOX_MODE_PAIR,
    INBOX_MODES,
    pair_inbox_key,
    pair_inbox_keys_for,
    safe_xadd,
    shared_cursor_key,
    shared_sender_stream_key,
)
from agent_collab.schema import (
    MAX_ENVELOPE_BYTES,
    ROLE_ALLOWED_MESSAGE_TYPES,
    DeliveryReceipt,
    MessageType,
    ProtocolMessage,
    Role,
    StreamName,
    SummaryPayload,
    TaskStatus,
    WireEnvelope,
    parse_utc_iso,
)
from agent_collab.security import scan_for_injection, scan_for_secrets

# Maximum entries kept in a Redis stream (after audit logging).
DEFAULT_STREAM_MAXLEN = 1000
SUMMARY_TTL_SECONDS = 60 * 60 * 24 * 7  # 7 days
LEAD_RECORD_TTL_SECONDS = 60 * 60 * 24 * 90  # 90 days (F3: policy records outlive weekly TTL)
# The only lifetimes a sender may choose. The long one is reserved for signed policy
# records (type `approval`, which only Manager/Orchestrator may send).
ALLOWED_DETAIL_TTLS = (SUMMARY_TTL_SECONDS, LEAD_RECORD_TTL_SECONDS)
# Rollback watermarks must outlive every record they protect: if a reader's watermark
# expired while a 90-day record was still stored, any agent could re-SET an older saved
# envelope (e.g. re-enable a disabled lead) and it would be accepted as current.
WATERMARK_TTL_SECONDS = max(ALLOWED_DETAIL_TTLS)
# P3b: envelopes older than the `seen` TTL are rejected so post-TTL replay is impossible.
MAX_ENVELOPE_AGE_SECONDS = SUMMARY_TTL_SECONDS
MAX_FUTURE_SKEW_SECONDS = 300  # 5 minutes clock skew tolerance


class SecretLeakError(ValueError):
    """Raised when an outgoing message matches a secret pattern."""


@dataclass
class ReceivedMessage:
    stream_id: str
    stream: str
    message: ProtocolMessage
    summary: str
    flagged_injection: bool
    injection_findings: List[str]
    msg_id: Optional[str] = None


@dataclass
class VerifiedReceipt:
    stream_id: str
    receiver: str
    receipt: DeliveryReceipt


def stream_key(project: str, stream: StreamName | str) -> str:
    name = stream.value if isinstance(stream, StreamName) else stream
    return f"{project}:{name}"


def inbox_key(project: str, agent_id: str) -> str:
    return f"{project}:agent:{agent_id}"


def summary_key(project: str, task: str) -> str:
    return f"{project}:summary:{task}"


def detail_key(project: str, task: str) -> str:
    return f"{project}:detail:{task}"


def detail_type_key(project: str, task: str, msg_type: MessageType | str) -> str:
    t = msg_type.value if isinstance(msg_type, MessageType) else msg_type
    return f"{project}:detail:{task}:{t}"


def receipt_key(project: str, stream_id: str, receiver: str) -> str:
    return f"{project}:receipt:{stream_id}:{receiver}"


def seen_key(project: str, receiver: str, msg_id: str) -> str:
    return f"{project}:seen:{receiver}:{msg_id}"


def dropped_key(project: str, receiver: str, stream_id: str) -> str:
    return f"{project}:seen:{receiver}:drop:{stream_id}"


def watermark_key(project: str, receiver: str, kind: str, task: str) -> str:
    return f"{project}:seen:{receiver}:wm:{kind}:{task}"


def _ts_micros(ts_str: str) -> int:
    dt = parse_utc_iso(ts_str)
    return int(round(dt.timestamp() * 1_000_000))


def _is_expired(expires_at: Optional[str], now: Optional[datetime] = None) -> bool:
    if not expires_at:
        return False
    ref = now or datetime.now(timezone.utc)
    try:
        exp = parse_utc_iso(expires_at)
    except (ValueError, TypeError):
        return True
    return ref >= exp


class CollabBridge:
    """High-level bridge client for one agent on a project's Redis Streams board."""

    def __init__(
        self,
        client: redis.Redis,
        project: str,
        agent_id: str,
        keystore: KeyStore,
        audit_log: Optional[AuditLog] = None,
        maxlen: int = DEFAULT_STREAM_MAXLEN,
        inbox_mode: str = INBOX_MODE_LEGACY,
    ) -> None:
        if inbox_mode not in INBOX_MODES:
            raise ValueError(f"Invalid inbox_mode '{inbox_mode}'; expected one of {INBOX_MODES}.")
        self.client = client
        self.project = project
        self.agent_id = agent_id
        self.keystore = keystore
        self.audit = audit_log
        self.maxlen = maxlen
        self.inbox_mode = inbox_mode
        self._staged_cursors: Dict[str, str] = {}

    def _log(self, event: str, payload: dict) -> None:
        if self.audit:
            self.audit.append(event, {"project": self.project, "agent": self.agent_id, **payload})

    @staticmethod
    def _effective_us(ts_str: str) -> int:
        """Envelope time clamped to the reader's clock (E5).

        Envelopes may be up to MAX_FUTURE_SKEW ahead and are still accepted, but a
        future-dated timestamp must not push the rollback watermark into the future:
        otherwise a genuine, newer update signed at real time looks "older" and is
        rejected until the clock catches up.
        """
        now_us = int(datetime.now(timezone.utc).timestamp() * 1_000_000)
        return min(_ts_micros(ts_str), now_us)

    _RETIRED_MSG_IDS = 32

    def _load_watermark(self, wkey: str) -> Optional[dict]:
        raw = self.client.get(wkey)
        if raw is None:
            return None
        try:
            cur = json.loads(raw.decode("utf-8") if isinstance(raw, bytes) else str(raw))
            return cur if isinstance(cur, dict) else None
        except (ValueError, TypeError, json.JSONDecodeError):
            return None

    def _store_watermark(
        self,
        wkey: str,
        new_us: int,
        msg_id: str,
        cur: Optional[dict],
        ttl_seconds: Optional[int] = None,
    ) -> None:
        # N7: remember envelopes this watermark has moved past, so an attacker cannot
        # re-SET the key to one of them later (e.g. its own future-dated envelope whose
        # clamped time would otherwise look "newer" again inside the skew window).
        retired = list((cur or {}).get("retired", []))
        prev = (cur or {}).get("msg_id")
        if prev and prev != msg_id:
            retired.append(prev)
        ex = max(WATERMARK_TTL_SECONDS, ttl_seconds or 0)
        self.client.set(
            wkey,
            json.dumps({"ts_us": new_us, "msg_id": msg_id, "retired": retired[-self._RETIRED_MSG_IDS:]}),
            ex=ex,
        )

    def _update_watermark(
        self,
        kind: str,
        task: str,
        ts_str: str,
        msg_id: str,
        ttl_seconds: Optional[int] = None,
    ) -> None:
        """Advance this agent's monotonic per-task watermark (R1/R2 rollback defense)."""
        try:
            new_us = self._effective_us(ts_str)
        except (ValueError, TypeError):
            return
        wkey = watermark_key(self.project, self.agent_id, kind, task)
        cur = self._load_watermark(wkey)
        if cur is not None:
            if cur.get("msg_id") == msg_id or msg_id in cur.get("retired", []):
                return
            try:
                if new_us <= int(cur.get("ts_us", -1)):
                    return
            except (ValueError, TypeError):
                pass
        self._store_watermark(wkey, new_us, msg_id, cur)

    def _check_and_advance_watermark(self, kind: str, task: str, ts_str: str, msg_id: str) -> bool:
        """Return False if the envelope is older than, or was superseded by, the watermark for (kind, task)."""
        try:
            new_us = self._effective_us(ts_str)
        except (ValueError, TypeError):
            return False
        wkey = watermark_key(self.project, self.agent_id, kind, task)
        cur = self._load_watermark(wkey)
        if cur is not None:
            if cur.get("msg_id") == msg_id:
                return True
            if msg_id in cur.get("retired", []):
                return False
            try:
                if new_us < int(cur.get("ts_us", -1)):
                    return False
            except (ValueError, TypeError):
                pass
        self._store_watermark(wkey, new_us, msg_id, cur)
        return True

    def ensure_group(self, key: str, group: Optional[str] = None) -> str:
        grp = group or self.agent_id
        try:
            self.client.xgroup_create(key, grp, id="0", mkstream=True)
        except redis.exceptions.ResponseError as exc:
            if "BUSYGROUP" not in str(exc):
                raise
        return grp

    def _resolve_box_keys(self, recipient_ids: List[str]) -> Dict[str, str]:
        box_keys: Dict[str, str] = {}
        for rid in sorted(set(recipient_ids)):
            rec = self.keystore.get_public(rid)
            if not rec or not self.keystore.is_approved(rid):
                raise PermissionError(f"Recipient '{rid}' is not registered/approved.")
            if self.keystore.is_revoked(rid, rec.key_id):
                raise PermissionError(f"Recipient '{rid}' key '{rec.key_id}' is revoked.")
            box_keys[rid] = rec.box_public_b64
        if not box_keys:
            raise ValueError("No approved active recipients available for encryption.")
        return box_keys

    def _oversight_ids(self) -> List[str]:
        active = self.keystore.approved_active_agents()
        ids: List[str] = []
        for aid in active:
            roles = self.keystore.effective_roles(aid)
            if Role.MANAGER in roles or Role.ORCHESTRATOR in roles:
                ids.append(aid)
        return ids

    def send(
        self,
        target: str,
        msg_type: MessageType,
        task: str,
        status: TaskStatus,
        data: str = "",
        pointer: Optional[str] = None,
        role: Optional[Role] = None,
        vendor: Optional[str] = None,
        expires_at: Optional[str] = None,
        recipient: Optional[str] = None,
        recipients: Optional[List[str]] = None,
        detail_recipients: Optional[List[str]] = None,
        broadcast: bool = False,
        msg_id: Optional[str] = None,
        detail_ttl_seconds: Optional[int] = None,
    ) -> str:
        """Validate, role-check, secret-scan, hybrid-encrypt, sign (with target + msg_id), audit-log, and push to Redis."""
        if detail_ttl_seconds is not None:
            if detail_ttl_seconds not in ALLOWED_DETAIL_TTLS:
                raise ValueError(f"detail_ttl_seconds must be one of {ALLOWED_DETAIL_TTLS}.")
            if detail_ttl_seconds != SUMMARY_TTL_SECONDS and msg_type != MessageType.APPROVAL:
                raise ValueError("Long-lived detail records are reserved for signed approval/policy records.")
        effective_ttl = detail_ttl_seconds if detail_ttl_seconds is not None else SUMMARY_TTL_SECONDS
        sender_pub = self.keystore.get_public(self.agent_id)
        if not sender_pub or not self.keystore.is_approved(self.agent_id):
            raise PermissionError(f"Sender '{self.agent_id}' is not registered/approved.")
        if self.keystore.is_revoked(self.agent_id, sender_pub.key_id):
            raise PermissionError(f"Sender '{self.agent_id}' key '{sender_pub.key_id}' is revoked.")

        effective_role = role or Role(sender_pub.role)
        allowed_roles = self.keystore.effective_roles(self.agent_id)
        if effective_role not in allowed_roles:
            raise PermissionError(
                f"Sender '{self.agent_id}' does not hold active role '{effective_role.value}'."
            )

        if msg_type not in ROLE_ALLOWED_MESSAGE_TYPES[effective_role]:
            self._log(
                "send_blocked_role",
                {"task": task, "role": effective_role.value, "type": msg_type.value},
            )
            raise PermissionError(
                f"Role '{effective_role.value}' is not permitted to send message type '{msg_type.value}'."
            )

        active_agents = self.keystore.approved_active_agents()
        all_active_ids = sorted(active_agents.keys())

        if broadcast:
            stream_recipient_ids = all_active_ids
        elif recipients is not None:
            stream_recipient_ids = list(recipients)
        elif recipient is not None:
            stream_recipient_ids = [recipient]
        else:
            raise ValueError("Provide recipient, recipients, or broadcast=True.")

        stream_box_keys = self._resolve_box_keys(stream_recipient_ids)

        if detail_recipients is not None:
            detail_box_keys = self._resolve_box_keys(detail_recipients)
        elif broadcast:
            detail_box_keys = stream_box_keys
        else:
            detail_ids = sorted(set(stream_recipient_ids) | {self.agent_id} | set(self._oversight_ids()))
            detail_box_keys = self._resolve_box_keys(detail_ids)

        # Fix #3: private DM summaries are NEVER wrapped for unrelated developers.
        summary_box_keys = stream_box_keys if broadcast else detail_box_keys

        msg = ProtocolMessage(
            sender=self.agent_id,
            role=effective_role,
            vendor=vendor or sender_pub.vendor,
            type=msg_type,
            task=task,
            status=status,
            data=data,
            pointer=pointer,
            expires_at=expires_at,
        )

        # Outgoing secret scan across free text and pointer.
        combined_text = f"{msg.data}\n{msg.pointer or ''}"
        scan = scan_for_secrets(combined_text)
        if not scan.ok:
            self._log("send_blocked_secret", {"task": task, "findings": scan.findings})
            raise SecretLeakError(f"Outgoing message blocked; detected secrets: {', '.join(scan.findings)}")

        # Fix #7: injection scan covers BOTH `data` and `pointer`.
        inj = scan_for_injection(combined_text)
        if not inj.ok:
            msg = msg.model_copy(update={"status": TaskStatus.NEEDS_HUMAN_REVIEW})

        sender_priv = self.keystore.get_private(self.agent_id)
        plaintext = msg.model_dump_json().encode("utf-8")

        dkey = detail_key(self.project, msg.task)
        dtkey = detail_type_key(self.project, msg.task, msg.type)
        skey = summary_key(self.project, msg.task)

        stream_envelope = seal_and_sign(
            plaintext=plaintext,
            sender_keys=sender_priv,
            recipient_box_public_keys=stream_box_keys,
            target=target,
            msg_id=msg_id,
        )
        detail_envelope = seal_and_sign(
            plaintext=plaintext,
            sender_keys=sender_priv,
            recipient_box_public_keys=detail_box_keys,
            target=dkey,
        )
        detail_type_envelope = seal_and_sign(
            plaintext=plaintext,
            sender_keys=sender_priv,
            recipient_box_public_keys=detail_box_keys,
            target=dtkey,
        )

        summary_payload = SummaryPayload(
            sender=msg.sender,
            role=msg.role,
            vendor=msg.vendor,
            type=msg.type,
            task=msg.task,
            status=msg.status,
            summary=msg.to_summary(),
            pointer=msg.pointer,
            timestamp=msg.timestamp,
            expires_at=msg.expires_at,
            flagged_injection=not inj.ok,
        )
        summary_envelope = seal_and_sign(
            plaintext=summary_payload.model_dump_json().encode("utf-8"),
            sender_keys=sender_priv,
            recipient_box_public_keys=summary_box_keys,
            target=skey,
        )

        # A22/A23: enforce serialized envelope size cap before writing to Redis.
        stream_json = stream_envelope.model_dump_json()
        summary_json = summary_envelope.model_dump_json()
        detail_json = detail_envelope.model_dump_json()
        detail_type_json = detail_type_envelope.model_dump_json()
        for label, blob in (
            ("stream", stream_json),
            ("summary", summary_json),
            ("detail", detail_json),
            ("detail_type", detail_type_json),
        ):
            if len(blob.encode("utf-8")) > MAX_ENVELOPE_BYTES:
                self._log("send_blocked_oversized", {"task": task, "envelope": label, "bytes": len(blob.encode("utf-8"))})
                raise ValueError(f"Serialized {label} envelope exceeds MAX_ENVELOPE_BYTES ({MAX_ENVELOPE_BYTES}).")

        # Audit BEFORE pushing / trimming.
        self._log(
            "message_sent",
            {
                "target": target,
                "msg_id": stream_envelope.msg_id,
                "recipients": stream_envelope.recipients,
                "task": msg.task,
                "type": msg.type.value,
                "status": msg.status.value,
                "summary": summary_payload.summary,
                "flagged_injection": not inj.ok,
                "injection_findings": inj.findings,
            },
        )

        if self.inbox_mode == INBOX_MODE_PAIR:
            entry_id = safe_xadd(self.client, target, {"envelope": stream_json})
        else:
            entry_id = self.client.xadd(
                target,
                {"envelope": stream_json},
                maxlen=self.maxlen,
                approximate=True,
            )
        # Only now is the message in Redis; links its stream ID to msg_id for delivery tracking.
        stored_id = entry_id.decode() if isinstance(entry_id, bytes) else str(entry_id)
        self._log("message_stored", {"task": msg.task, "msg_id": stream_envelope.msg_id, "stream_id": stored_id})
        # Encrypted summary key (scoped to recipients+oversight for DMs; zero plaintext in Redis).
        self.client.set(skey, summary_json, ex=effective_ttl)
        # Latest detail key AND per-type detail key (Fix #4: preserves original task spec).
        self.client.set(dkey, detail_json, ex=effective_ttl)
        self.client.set(dtkey, detail_type_json, ex=effective_ttl)
        # R1/R2: advance sender's own rollback watermarks.
        self._update_watermark("summary", msg.task, stream_envelope.timestamp, stream_envelope.msg_id, ttl_seconds=effective_ttl)
        self._update_watermark("detail", msg.task, stream_envelope.timestamp, stream_envelope.msg_id, ttl_seconds=effective_ttl)
        self._update_watermark(f"detail-{msg.type.value}", msg.task, stream_envelope.timestamp, stream_envelope.msg_id, ttl_seconds=effective_ttl)
        return stored_id

    def send_to_agent(
        self,
        recipient: str,
        msg_type: MessageType,
        task: str,
        status: TaskStatus,
        data: str = "",
        pointer: Optional[str] = None,
        role: Optional[Role] = None,
        expires_at: Optional[str] = None,
        msg_id: Optional[str] = None,
        detail_ttl_seconds: Optional[int] = None,
    ) -> str:
        target = (
            pair_inbox_key(self.project, recipient, self.agent_id)
            if self.inbox_mode == INBOX_MODE_PAIR
            else inbox_key(self.project, recipient)
        )
        return self.send(
            target=target,
            recipient=recipient,
            msg_type=msg_type,
            task=task,
            status=status,
            data=data,
            pointer=pointer,
            role=role,
            expires_at=expires_at,
            msg_id=msg_id,
            detail_ttl_seconds=detail_ttl_seconds,
        )

    def send_to_stream(
        self,
        stream: StreamName,
        msg_type: MessageType,
        task: str,
        status: TaskStatus,
        data: str = "",
        pointer: Optional[str] = None,
        role: Optional[Role] = None,
        expires_at: Optional[str] = None,
        msg_id: Optional[str] = None,
        detail_ttl_seconds: Optional[int] = None,
    ) -> str:
        target = (
            shared_sender_stream_key(self.project, stream, self.agent_id)
            if self.inbox_mode == INBOX_MODE_PAIR
            else stream_key(self.project, stream)
        )
        return self.send(
            target=target,
            broadcast=True,
            msg_type=msg_type,
            task=task,
            status=status,
            data=data,
            pointer=pointer,
            role=role,
            expires_at=expires_at,
            msg_id=msg_id,
            detail_ttl_seconds=detail_ttl_seconds,
        )

    def _pair_inbox_keys(self) -> List[str]:
        """Exact incoming pair-stream keys built from approved registry + legacy own inbox (never SCAN)."""
        senders = sorted(self.keystore.approved_active_agents().keys())
        keys = pair_inbox_keys_for(self.project, self.agent_id, senders)
        legacy_key = inbox_key(self.project, self.agent_id)
        if legacy_key not in keys:
            keys.append(legacy_key)
        return keys

    def _is_pair_shared_slice(self, key: str) -> bool:
        return (
            f":{StreamName.DISCUSSION.value}:from:" in key
            or f":{StreamName.IMPLEMENTATION.value}:from:" in key
        )

    def read_inbox(
        self,
        count: int = 20,
        block_ms: int = 0,
        group: Optional[str] = None,
        consumer: Optional[str] = None,
        include_pending: bool = False,
    ) -> List[ReceivedMessage]:
        """Read unacknowledged messages from this agent's inbox(es) via consumer group.

        `include_pending=True` first re-delivers entries this consumer already read but never
        acknowledged (e.g. local persistence failed), so nothing is lost before its receipt.
        """
        if self.inbox_mode == INBOX_MODE_PAIR:
            return self._read_streams(
                self._pair_inbox_keys(),
                count=count,
                block_ms=block_ms,
                group=group,
                consumer=consumer,
                include_pending=include_pending,
            )
        key = inbox_key(self.project, self.agent_id)
        return self._read_streams(
            [key], count=count, block_ms=block_ms, group=group, consumer=consumer, include_pending=include_pending
        )

    def read_stream(
        self,
        stream: StreamName,
        count: int = 20,
        block_ms: int = 0,
        group: Optional[str] = None,
        consumer: Optional[str] = None,
        include_pending: bool = False,
        commit_cursor: bool = True,
    ) -> List[ReceivedMessage]:
        """Read unacknowledged messages from a shared project stream (`discussion` or `implementation`).

        In pair mode, `commit_cursor=False` leaves the per-sender read cursors where they were and
        stages the new positions; call `commit_stream_cursors()` once the messages are safely
        persisted. Until then the same entries are re-delivered on the next read.
        """
        if self.inbox_mode != INBOX_MODE_PAIR:
            key = stream_key(self.project, stream)
            return self._read_streams(
                [key], count=count, block_ms=block_ms, group=group, consumer=consumer, include_pending=include_pending
            )

        senders = sorted(self.keystore.approved_active_agents().keys())
        if not senders:
            return []
        cursors: Dict[str, str] = {}
        stream_to_sender: Dict[str, str] = {}
        for s in senders:
            skey = shared_sender_stream_key(self.project, stream, s)
            ckey = shared_cursor_key(self.project, self.agent_id, stream, s)
            raw_cur = self.client.get(ckey)
            cur = raw_cur.decode("utf-8") if isinstance(raw_cur, bytes) else (str(raw_cur) if raw_cur else "0-0")
            cursors[skey] = cur
            stream_to_sender[skey] = s

        kwargs = {"count": count}
        if block_ms > 0:
            kwargs["block"] = block_ms
        resp = self.client.xread(cursors, **kwargs)
        if not resp:
            return []

        recipient_priv = self.keystore.get_private(self.agent_id)
        results: List[ReceivedMessage] = []
        for stream_name_raw, entries in resp:
            s_name = stream_name_raw.decode() if isinstance(stream_name_raw, bytes) else str(stream_name_raw)
            sender_id = stream_to_sender.get(s_name)
            last_id: Optional[str] = None
            for entry_id_raw, fields in entries:
                entry_id = entry_id_raw.decode() if isinstance(entry_id_raw, bytes) else str(entry_id_raw)
                last_id = entry_id
                raw_env = fields.get(b"envelope") or fields.get("envelope")
                if raw_env is None:
                    self._log("drop_missing_envelope", {"stream": s_name, "stream_id": entry_id})
                    self.client.set(dropped_key(self.project, self.agent_id, entry_id), "1", ex=SUMMARY_TTL_SECONDS)
                    continue
                env_str = raw_env.decode("utf-8") if isinstance(raw_env, bytes) else str(raw_env)
                parsed = self._open_and_validate(s_name, entry_id, env_str, recipient_priv, check_replay=True)
                if parsed is not None:
                    results.append(parsed)
                else:
                    self.client.set(dropped_key(self.project, self.agent_id, entry_id), "1", ex=SUMMARY_TTL_SECONDS)
            if last_id is not None and sender_id is not None:
                ckey = shared_cursor_key(self.project, self.agent_id, stream, sender_id)
                if commit_cursor:
                    self.client.set(ckey, last_id, ex=SUMMARY_TTL_SECONDS)
                else:
                    self._staged_cursors[ckey] = last_id
        return results

    def commit_stream_cursors(self) -> int:
        """Persist shared-stream cursor positions staged by `read_stream(commit_cursor=False)`."""
        staged = getattr(self, "_staged_cursors", {})
        for ckey, last_id in staged.items():
            self.client.set(ckey, last_id, ex=SUMMARY_TTL_SECONDS)
        n = len(staged)
        staged.clear()
        return n

    def discard_staged_cursors(self) -> None:
        """Forget staged cursor positions so the entries are re-delivered on the next read."""
        getattr(self, "_staged_cursors", {}).clear()

    def peek_inbox(self, count: int = 20) -> List[ReceivedMessage]:
        """Non-destructive read of unread messages in this agent's inbox(es) (does not advance consumer group)."""
        if self.inbox_mode != INBOX_MODE_PAIR:
            return self._peek_stream(inbox_key(self.project, self.agent_id), count=count)
        results: List[ReceivedMessage] = []
        for k in self._pair_inbox_keys():
            remaining = count - len(results)
            if remaining <= 0:
                break
            results.extend(self._peek_stream(k, count=remaining))
        return results

    def peek_stream(self, stream: StreamName, count: int = 20) -> List[ReceivedMessage]:
        """Non-destructive read of unread messages in a shared stream (does not advance cursor/group)."""
        if self.inbox_mode != INBOX_MODE_PAIR:
            return self._peek_stream(stream_key(self.project, stream), count=count)
        results: List[ReceivedMessage] = []
        for s in sorted(self.keystore.approved_active_agents().keys()):
            remaining = count - len(results)
            if remaining <= 0:
                break
            skey = shared_sender_stream_key(self.project, stream, s)
            ckey = shared_cursor_key(self.project, self.agent_id, stream, s)
            raw_cur = self.client.get(ckey)
            cur = raw_cur.decode("utf-8") if isinstance(raw_cur, bytes) else (str(raw_cur) if raw_cur else None)
            results.extend(self._peek_stream(skey, count=remaining, min_exclusive_id=cur))
        return results

    def _peek_stream(self, key: str, count: int = 20, min_exclusive_id: Optional[str] = None) -> List[ReceivedMessage]:
        start_id = f"({min_exclusive_id}" if min_exclusive_id and min_exclusive_id != "0-0" else "-"
        entries = self.client.xrange(key, start_id, "+", count=max(count * 4, 100))
        if not entries:
            return []
        recipient_priv = self.keystore.get_private(self.agent_id)
        results: List[ReceivedMessage] = []
        for entry_id_raw, fields in entries:
            entry_id = entry_id_raw.decode() if isinstance(entry_id_raw, bytes) else str(entry_id_raw)
            # Skip messages already acknowledged OR previously dropped on live read (S5).
            if self.client.get(receipt_key(self.project, entry_id, self.agent_id)):
                continue
            if self.client.get(dropped_key(self.project, self.agent_id, entry_id)):
                continue
            raw_env = fields.get(b"envelope") or fields.get("envelope")
            if raw_env is None:
                continue
            env_str = raw_env.decode("utf-8") if isinstance(raw_env, bytes) else str(raw_env)
            parsed = self._open_and_validate(
                key,
                entry_id,
                env_str,
                recipient_priv,
                check_replay=False,
                log_drops=False,
                peek_mode=True,
            )
            if parsed is not None:
                results.append(parsed)
                if len(results) >= count:
                    break
        return results

    def _read_streams(
        self,
        keys: List[str],
        count: int = 20,
        block_ms: int = 0,
        group: Optional[str] = None,
        consumer: Optional[str] = None,
        include_pending: bool = False,
    ) -> List[ReceivedMessage]:
        if not keys:
            return []
        grp = group or self.agent_id
        for k in keys:
            self.ensure_group(k, group=grp)
        cons = consumer or self.agent_id
        kwargs = {"count": count}
        resp = []
        if include_pending:
            # Own PEL first: entries read earlier but never acknowledged (no BLOCK for history reads).
            pending = self.client.xreadgroup(grp, cons, {k: "0" for k in keys}, count=count)
            resp = [(s, [e for e in entries if e and e[1]]) for s, entries in (pending or [])]
            resp = [(s, entries) for s, entries in resp if entries]
        if not resp:
            if block_ms > 0:
                kwargs["block"] = block_ms
            resp = self.client.xreadgroup(grp, cons, {k: ">" for k in keys}, **kwargs)
        results: List[ReceivedMessage] = []
        if not resp:
            return results

        recipient_priv = self.keystore.get_private(self.agent_id)
        for stream_name_raw, entries in resp:
            s_name = stream_name_raw.decode() if isinstance(stream_name_raw, bytes) else str(stream_name_raw)
            for entry_id_raw, fields in entries:
                entry_id = entry_id_raw.decode() if isinstance(entry_id_raw, bytes) else str(entry_id_raw)
                raw_env = fields.get(b"envelope") or fields.get("envelope")
                if raw_env is None:
                    self._log("drop_missing_envelope", {"stream": s_name, "stream_id": entry_id})
                    self.client.set(dropped_key(self.project, self.agent_id, entry_id), "1", ex=SUMMARY_TTL_SECONDS)
                    self.client.xack(s_name, grp, entry_id)
                    continue
                env_str = raw_env.decode("utf-8") if isinstance(raw_env, bytes) else str(raw_env)

                parsed = self._open_and_validate(s_name, entry_id, env_str, recipient_priv, check_replay=True)
                if parsed is not None:
                    results.append(parsed)
                else:
                    self.client.set(dropped_key(self.project, self.agent_id, entry_id), "1", ex=SUMMARY_TTL_SECONDS)
                    self.client.xack(s_name, grp, entry_id)
        return results

    def _read_stream(
        self,
        key: str,
        count: int = 20,
        block_ms: int = 0,
        group: Optional[str] = None,
        consumer: Optional[str] = None,
        include_pending: bool = False,
    ) -> List[ReceivedMessage]:
        return self._read_streams(
            [key], count=count, block_ms=block_ms, group=group, consumer=consumer, include_pending=include_pending
        )

    def _verify_and_decrypt_envelope(
        self,
        s_name: str,
        entry_id: str,
        env_str: str,
        recipient_priv,
        check_replay: bool = False,
        log_drops: bool = True,
        peek_mode: bool = False,
    ) -> Optional[Tuple[WireEnvelope, bytes]]:
        # A22/A23: drop oversized envelopes before parsing or decryption.
        env_bytes = len(env_str.encode("utf-8"))
        if env_bytes > MAX_ENVELOPE_BYTES:
            if log_drops:
                self._log(
                    "drop_oversized_envelope",
                    {"stream": s_name, "stream_id": entry_id, "bytes": env_bytes, "max_bytes": MAX_ENVELOPE_BYTES},
                )
            return None
        try:
            envelope = WireEnvelope.model_validate_json(env_str)
        except (ValidationError, ValueError) as exc:
            if log_drops:
                self._log("drop_invalid_envelope", {"stream": s_name, "stream_id": entry_id, "error": str(exc)})
            return None

        if self.agent_id not in envelope.wrapped_keys:
            # Not addressed to this agent; skip without logging as error.
            return None

        # Fix #2: enforce that the signed target key matches the key/stream we read from.
        if envelope.target != s_name:
            if log_drops:
                self._log(
                    "drop_target_mismatch",
                    {
                        "stream": s_name,
                        "stream_id": entry_id,
                        "signed_target": envelope.target,
                        "sender": envelope.sender,
                    },
                )
            return None

        sender_pub = self.keystore.get_public(envelope.sender)
        if not sender_pub or not self.keystore.is_approved(envelope.sender):
            if log_drops:
                self._log("drop_unapproved_sender", {"stream": s_name, "stream_id": entry_id, "sender": envelope.sender})
            return None

        if self.keystore.is_revoked(envelope.sender, envelope.key_id):
            if log_drops:
                self._log("drop_revoked_sender", {"stream": s_name, "stream_id": entry_id, "sender": envelope.sender})
            return None

        if sender_pub.key_id != envelope.key_id:
            if log_drops:
                self._log("drop_key_mismatch", {"stream": s_name, "stream_id": entry_id, "sender": envelope.sender})
            return None

        try:
            plaintext = verify_and_open(envelope, sender_pub.sign_public_b64, recipient_priv)
        except ValueError as exc:
            if log_drops:
                self._log("drop_invalid_payload", {"stream": s_name, "stream_id": entry_id, "error": str(exc)})
            return None

        # P3b / P3c / N3: reject naive, stale (>7d), or future (>5m) envelopes on both live read & peek.
        if check_replay or peek_mode:
            try:
                env_dt = parse_utc_iso(envelope.timestamp)
                age_seconds = (datetime.now(timezone.utc) - env_dt).total_seconds()
            except (ValueError, TypeError):
                if log_drops:
                    self._log("drop_stale_envelope", {"stream": s_name, "stream_id": entry_id, "reason": "bad_timestamp"})
                return None
            if age_seconds > MAX_ENVELOPE_AGE_SECONDS or age_seconds < -MAX_FUTURE_SKEW_SECONDS:
                if log_drops:
                    self._log(
                        "drop_stale_envelope",
                        {
                            "stream": s_name,
                            "stream_id": entry_id,
                            "sender": envelope.sender,
                            "age_seconds": round(age_seconds, 1),
                        },
                    )
                return None

            skey = seen_key(self.project, self.agent_id, envelope.msg_id)
            if peek_mode:
                if self.client.get(skey):
                    return None
            else:
                # The marker records WHERE this msg_id was delivered. Re-reading the very same
                # stream entry (our own unacked PEL entry, or a shared entry whose cursor was not
                # committed because local persistence failed) is a redelivery, not a replay. A copy
                # of the envelope injected into any other stream/entry is still dropped.
                location = f"{s_name}|{entry_id}"
                inserted = self.client.set(skey, location, nx=True, ex=SUMMARY_TTL_SECONDS)
                if not inserted:
                    prior = self.client.get(skey)
                    prior = prior.decode("utf-8") if isinstance(prior, bytes) else prior
                    inserted = prior == location
                if not inserted:
                    if log_drops:
                        self._log(
                            "drop_replay_message",
                            {"stream": s_name, "stream_id": entry_id, "msg_id": envelope.msg_id, "sender": envelope.sender},
                        )
                    return None

        return envelope, plaintext

    def _check_sender_role_and_type(
        self,
        s_name: str,
        entry_id: str,
        sender: str,
        role: Role,
        msg_type: MessageType,
        log_drops: bool = True,
    ) -> bool:
        """Fix #1: Receiver-side enforcement of effective_roles + ROLE_ALLOWED_MESSAGE_TYPES."""
        allowed_roles = self.keystore.effective_roles(sender)
        if role not in allowed_roles:
            if log_drops:
                self._log(
                    "drop_unauthorized_role",
                    {"stream": s_name, "stream_id": entry_id, "sender": sender, "claimed_role": role.value},
                )
            return False
        if msg_type not in ROLE_ALLOWED_MESSAGE_TYPES[role]:
            if log_drops:
                self._log(
                    "drop_unauthorized_type",
                    {
                        "stream": s_name,
                        "stream_id": entry_id,
                        "sender": sender,
                        "role": role.value,
                        "type": msg_type.value,
                    },
                )
            return False
        return True

    def _open_and_validate(
        self,
        s_name: str,
        entry_id: str,
        env_str: str,
        recipient_priv,
        check_replay: bool = False,
        log_drops: bool = True,
        peek_mode: bool = False,
    ) -> Optional[ReceivedMessage]:
        opened = self._verify_and_decrypt_envelope(
            s_name,
            entry_id,
            env_str,
            recipient_priv,
            check_replay=check_replay,
            log_drops=log_drops,
            peek_mode=peek_mode,
        )
        if opened is None:
            return None
        envelope, plaintext = opened

        try:
            msg = ProtocolMessage.model_validate_json(plaintext.decode("utf-8"))
        except (ValidationError, ValueError) as exc:
            if log_drops:
                self._log("drop_invalid_payload", {"stream": s_name, "stream_id": entry_id, "error": str(exc)})
            return None

        if msg.sender != envelope.sender:
            if log_drops:
                self._log("drop_sender_mismatch", {"stream": s_name, "stream_id": entry_id})
            return None

        # N4: reject inner vs outer timestamp desync beyond clock-skew tolerance.
        try:
            env_dt = parse_utc_iso(envelope.timestamp)
            msg_dt = parse_utc_iso(msg.timestamp)
            if abs((msg_dt - env_dt).total_seconds()) > MAX_FUTURE_SKEW_SECONDS:
                if log_drops:
                    self._log(
                        "drop_timestamp_mismatch",
                        {"stream": s_name, "stream_id": entry_id, "sender": msg.sender},
                    )
                return None
        except (ValueError, TypeError):
            if log_drops:
                self._log("drop_timestamp_mismatch", {"stream": s_name, "stream_id": entry_id, "sender": msg.sender})
            return None

        # Fix #1: never trust sender-claimed role/type without verifying against registry + delegations.
        if not self._check_sender_role_and_type(
            s_name, entry_id, envelope.sender, msg.role, msg.type, log_drops=log_drops
        ):
            return None

        if _is_expired(msg.expires_at):
            if log_drops:
                self._log(
                    "drop_expired_message",
                    {"stream": s_name, "stream_id": entry_id, "sender": msg.sender, "task": msg.task},
                )
            return None

        # Fix #7: scan BOTH `data` and `pointer` for prompt-injection phrases.
        inj = scan_for_injection(f"{msg.data}\n{msg.pointer or ''}")
        if not inj.ok:
            msg = msg.model_copy(update={"status": TaskStatus.NEEDS_HUMAN_REVIEW})
            if log_drops:
                self._log(
                    "flagged_injection",
                    {
                        "stream": s_name,
                        "stream_id": entry_id,
                        "sender": msg.sender,
                        "task": msg.task,
                        "findings": inj.findings,
                    },
                )

        if check_replay:
            # R1/R2: advance per-task watermarks when accepting a fresh live message.
            self._update_watermark("summary", msg.task, envelope.timestamp, envelope.msg_id)
            self._update_watermark("detail", msg.task, envelope.timestamp, envelope.msg_id)
            self._update_watermark(f"detail-{msg.type.value}", msg.task, envelope.timestamp, envelope.msg_id)

        return ReceivedMessage(
            stream_id=entry_id,
            stream=s_name,
            message=msg,
            summary=msg.to_summary(),
            flagged_injection=not inj.ok,
            injection_findings=inj.findings,
            msg_id=envelope.msg_id,
        )

    def write_receipt(
        self,
        stream_id: str,
        stream: str,
        original_sender: Optional[str] = None,
        task: Optional[str] = None,
        ack_status: str = "acked",
        msg_id: Optional[str] = None,
    ) -> DeliveryReceipt:
        """Write a TCP-style Ed25519-signed, hybrid-encrypted delivery ACK to Redis."""
        sender_pub = self.keystore.get_public(self.agent_id)
        if not sender_pub or not self.keystore.is_approved(self.agent_id):
            raise PermissionError(f"Sender '{self.agent_id}' is not registered/approved.")
        if self.keystore.is_revoked(self.agent_id, sender_pub.key_id):
            raise PermissionError(f"Sender '{self.agent_id}' key '{sender_pub.key_id}' is revoked.")

        receipt = DeliveryReceipt(
            stream_id=stream_id,
            stream=stream,
            receiver=self.agent_id,
            original_sender=original_sender,
            task=task,
            ack_status=ack_status,
        )

        active_agents = self.keystore.approved_active_agents()
        if original_sender:
            target_ids = sorted(({self.agent_id, original_sender} | set(self._oversight_ids())) & set(active_agents.keys()))
        else:
            target_ids = sorted(active_agents.keys())

        box_keys = {aid: active_agents[aid].box_public_b64 for aid in target_ids}
        if not box_keys:
            raise ValueError("No approved active recipients available for encrypted receipt.")

        rkey = receipt_key(self.project, stream_id, self.agent_id)
        sender_priv = self.keystore.get_private(self.agent_id)
        envelope = seal_and_sign(
            plaintext=receipt.model_dump_json().encode("utf-8"),
            sender_keys=sender_priv,
            recipient_box_public_keys=box_keys,
            target=rkey,
        )

        # A8: per-agent receipt key (`receipt:{stream_id}:{receiver}`) prevents overwrite DoS by other agents.
        self.client.set(rkey, envelope.model_dump_json(), ex=SUMMARY_TTL_SECONDS)

        self._log(
            "receipt_sent",
            {
                "stream_id": stream_id,
                "stream": stream,
                "original_sender": original_sender,
                "task": task,
                "ack_status": ack_status,
                "msg_id": msg_id,
            },
        )
        return receipt

    def ack(
        self,
        stream_ids: List[str],
        stream: Optional[str] = None,
        group: Optional[str] = None,
        messages: Optional[List[ReceivedMessage]] = None,
        send_receipt: bool = True,
    ) -> int:
        """Acknowledge processed messages and optionally emit signed TCP-style delivery ACKs."""
        if not stream_ids:
            return 0
        default_key = stream or inbox_key(self.project, self.agent_id)
        grp = group or self.agent_id
        by_id = {m.stream_id: m for m in (messages or [])}

        grouped: Dict[str, List[str]] = {}
        for sid in stream_ids:
            meta = by_id.get(sid)
            target_key = meta.stream if meta else default_key
            grouped.setdefault(target_key, []).append(sid)

        acked_count = 0
        for target_key, sids in grouped.items():
            # In pair mode, shared sender slices are read-only (no consumer group XACK needed).
            if self.inbox_mode == INBOX_MODE_PAIR and self._is_pair_shared_slice(target_key):
                acked_count += len(sids)
            else:
                acked_count += int(self.client.xack(target_key, grp, *sids))

        if send_receipt:
            for sid in stream_ids:
                meta = by_id.get(sid)
                receipt_stream = meta.stream if meta else default_key
                orig_sender = meta.message.sender if meta else None
                task = meta.message.task if meta else None
                ack_status = "needs_human_review" if (meta and meta.flagged_injection) else "acked"
                self.write_receipt(
                    stream_id=sid,
                    stream=receipt_stream,
                    original_sender=orig_sender,
                    task=task,
                    ack_status=ack_status,
                    msg_id=meta.msg_id if meta else None,
                )
        return acked_count

    def delivery_status(self, stream_id: str) -> dict:
        """Who has confirmed a message this agent sent, and who has not.

        Recipients come from this machine's audit log and confirmations from verified signed
        receipts in Redis, so the answer survives restarts of either side.
        """
        records = self.audit.read_all() if self.audit else []
        mine = [r for r in records if r.get("project") == self.project and r.get("agent") == self.agent_id]
        msg_id = next(
            (r.get("msg_id") for r in reversed(mine)
             if r.get("event") == "message_stored" and r.get("stream_id") == stream_id),
            None,
        )
        sent = next(
            (r for r in reversed(mine) if r.get("event") == "message_sent" and r.get("msg_id") == msg_id), None
        ) if msg_id else None
        if sent is None:
            raise LookupError(f"No local record of sending '{stream_id}'.")
        expected = sorted(set(sent["recipients"]) - {self.agent_id})
        status = {r.receiver: r.receipt.ack_status for r in self.get_receipts(stream_id)}
        return {
            "stream_id": stream_id,
            "msg_id": msg_id,
            "expected": expected,
            "acked": [a for a in expected if status.get(a) == "acked"],
            "needs_human_review": [a for a in expected if status.get(a) == "needs_human_review"],
            "pending": [a for a in expected if a not in status],
        }

    def get_receipts(self, stream_id: str) -> List[VerifiedReceipt]:
        """Fetch and verify all Ed25519-signed delivery ACKs recorded for a stream_id (per-agent keys)."""
        recipient_priv = self.keystore.get_private(self.agent_id)
        verified: List[VerifiedReceipt] = []
        for receiver_id in sorted(self.keystore.list_agents().keys()):
            rkey = receipt_key(self.project, stream_id, receiver_id)
            env_raw = self.client.get(rkey)
            if env_raw is None:
                continue
            env_str = env_raw.decode("utf-8") if isinstance(env_raw, bytes) else str(env_raw)
            opened = self._verify_and_decrypt_envelope(rkey, stream_id, env_str, recipient_priv, check_replay=False)
            if opened is None:
                continue
            envelope, plaintext = opened
            try:
                receipt = DeliveryReceipt.model_validate_json(plaintext.decode("utf-8"))
            except (ValidationError, ValueError) as exc:
                self._log("drop_invalid_receipt", {"stream": rkey, "stream_id": stream_id, "error": str(exc)})
                continue
            if receipt.receiver != envelope.sender or receipt.receiver != receiver_id or receipt.stream_id != stream_id:
                self._log("drop_receipt_mismatch", {"stream": rkey, "stream_id": stream_id, "receiver": receiver_id})
                continue
            verified.append(VerifiedReceipt(stream_id=stream_id, receiver=receiver_id, receipt=receipt))

        verified.sort(key=lambda item: item.receiver)
        return verified

    def get_summary(self, task: str) -> Optional[str]:
        """Fetch, verify, and decrypt the compact one-line summary stored for a task."""
        key = summary_key(self.project, task)
        raw = self.client.get(key)
        if raw is None:
            return None
        env_str = raw.decode("utf-8") if isinstance(raw, bytes) else str(raw)
        recipient_priv = self.keystore.get_private(self.agent_id)
        opened = self._verify_and_decrypt_envelope(key, "summary", env_str, recipient_priv, check_replay=False)
        if opened is None:
            return None
        envelope, plaintext = opened
        try:
            payload = SummaryPayload.model_validate_json(plaintext.decode("utf-8"))
        except (ValidationError, ValueError) as exc:
            self._log("drop_invalid_summary", {"stream": key, "stream_id": "summary", "error": str(exc)})
            return None
        if payload.sender != envelope.sender:
            self._log("drop_sender_mismatch", {"stream": key, "stream_id": "summary"})
            return None
        if not self._check_sender_role_and_type(key, "summary", envelope.sender, payload.role, payload.type):
            return None
        if _is_expired(payload.expires_at):
            self._log(
                "drop_expired_message",
                {"stream": key, "stream_id": "summary", "sender": payload.sender, "task": payload.task},
            )
            return None
        # R1/R2: reject rolled-back older summary envelopes for the same task.
        if not self._check_and_advance_watermark("summary", task, envelope.timestamp, envelope.msg_id):
            self._log(
                "drop_rollback_summary",
                {"stream": key, "stream_id": "summary", "sender": payload.sender, "task": task},
            )
            return None
        return payload.summary

    def get_detail(self, task: str, msg_type: Optional[MessageType] = None) -> Optional[ReceivedMessage]:
        """Fetch, verify, and decrypt the latest message for a task (or latest of a specific `msg_type`)."""
        key = detail_type_key(self.project, task, msg_type) if msg_type else detail_key(self.project, task)
        raw = self.client.get(key)
        if raw is None:
            return None
        env_str = raw.decode("utf-8") if isinstance(raw, bytes) else str(raw)
        recipient_priv = self.keystore.get_private(self.agent_id)
        parsed = self._open_and_validate(key, "detail", env_str, recipient_priv, check_replay=False)
        if parsed is None:
            return None
        envelope = WireEnvelope.model_validate_json(env_str)
        kind = f"detail-{msg_type.value}" if msg_type else "detail"
        # R1/R2: reject rolled-back older detail envelopes for the same task/kind.
        if not self._check_and_advance_watermark(kind, task, envelope.timestamp, envelope.msg_id):
            self._log(
                "drop_rollback_detail",
                {"stream": key, "stream_id": "detail", "sender": parsed.message.sender, "task": task, "kind": kind},
            )
            return None
        return parsed
