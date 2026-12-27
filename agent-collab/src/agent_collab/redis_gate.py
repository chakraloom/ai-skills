"""Redis-side write gate contract for Round 4 (A19/A20/A21): per-pair inbox streams.

Why per-pair streams instead of a Lua/FCALL gate
------------------------------------------------
Redis 7 ACLs cannot restrict *arguments* of a permitted command, so any user allowed to
XADD into a key can also pass ``MAXLEN``/``MINID`` (trimming the victim's unread entries)
or an explicit maximum ID (``18446744073709551615-18446744073709551615``) that makes every
later ``XADD *`` fail. FCALL does not help either: keys touched by a function are still
checked against the caller's ACL, so the caller would need write access to the victim key.

The fix is to make sure no sender ever has write access to a stream that carries anyone
else's messages:

* inbox:  ``{p}:agent:{to}:from:{sender}``  - only ``sender`` may write, only ``to`` may read/ack.
* shared: ``{p}:{stream}:from:{sender}``    - only ``sender`` may write, everyone may read (XREAD/XRANGE).

A sender can still trim or brick its *own* outgoing stream, but that only hurts its own
messages. Receivers must build the exact keys from the registry (never SCAN a pattern):
agent ids match ``SAFE_ID_RE`` (no ``:``), so ``{p}:agent:{to}:from:{sender}`` is unambiguous.

Contract for the bridge (Track B), unchanged otherwise:
* send DM:      ``safe_xadd(client, pair_inbox_key(p, to, me), fields)`` and sign ``target`` = that key.
* read inbox:   for each approved sender ``s``: XREADGROUP group=me on ``pair_inbox_key(p, me, s)``
                (keep draining the legacy ``{p}:agent:{me}`` stream during migration).
* broadcast:    ``safe_xadd(client, shared_sender_stream_key(p, stream, me), fields)``.
* read shared:  ``XREAD`` (not XREADGROUP: readers have read-only access) over
                ``shared_sender_stream_key(p, stream, s)`` for each approved sender, storing the
                last-read id per sender in the reader's own ``shared_cursor_key`` (under ``seen:{me}:``).
* mode switch:  ``redis_credentials.json["inbox_mode"]`` (or env ``AGENT_COLLAB_INBOX_MODE``):
                ``legacy`` (current single-key inboxes) or ``pair``.
"""

from __future__ import annotations

import os
import re
import time
from typing import Iterable, List, Mapping, Optional

from agent_collab.schema import Role, StreamName, validate_safe_id

INBOX_MODE_LEGACY = "legacy"
INBOX_MODE_PAIR = "pair"
INBOX_MODES = (INBOX_MODE_LEGACY, INBOX_MODE_PAIR)

SHARED_STREAMS = tuple(s.value for s in StreamName)

# Stream ids whose millisecond part is this far in the future indicate an explicit-ID
# bricking attempt (A21): every later `XADD *` on that key would fail.
FUTURE_ID_ALERT_MS = 24 * 60 * 60 * 1000


def resolve_inbox_mode(explicit: Optional[str] = None, creds: Optional[Mapping] = None) -> str:
    """Pick the inbox mode: explicit arg > env AGENT_COLLAB_INBOX_MODE > creds['inbox_mode'] > legacy."""
    mode = explicit or os.environ.get("AGENT_COLLAB_INBOX_MODE") or (creds or {}).get("inbox_mode") or INBOX_MODE_LEGACY
    if mode not in INBOX_MODES:
        raise ValueError(f"Invalid inbox mode '{mode}'; expected one of {INBOX_MODES}.")
    return mode


def _sid(value: str, label: str) -> str:
    return validate_safe_id(value, label=label)


def _stream_name(stream: StreamName | str) -> str:
    name = stream.value if isinstance(stream, StreamName) else stream
    if name not in SHARED_STREAMS:
        raise ValueError(f"Unknown shared stream '{name}'; expected one of {SHARED_STREAMS}.")
    return name


def pair_inbox_key(project: str, to: str, sender: str) -> str:
    """Direct-message stream that only `sender` can write and only `to` can read."""
    return f"{_sid(project, 'project')}:agent:{_sid(to, 'recipient')}:from:{_sid(sender, 'sender')}"


def pair_inbox_keys_for(project: str, receiver: str, senders: Iterable[str]) -> List[str]:
    """Exact keys a receiver must read (one per approved sender; never SCAN a pattern)."""
    return [pair_inbox_key(project, receiver, s) for s in sorted(set(senders))]


def shared_sender_stream_key(project: str, stream: StreamName | str, sender: str) -> str:
    """Per-sender slice of a shared stream (discussion/implementation)."""
    return f"{_sid(project, 'project')}:{_stream_name(stream)}:from:{_sid(sender, 'sender')}"


def shared_cursor_key(project: str, reader: str, stream: StreamName | str, sender: str) -> str:
    """Reader-owned last-read id for one sender's shared slice (lives under seen:{reader}:)."""
    return f"{_sid(project, 'project')}:seen:{_sid(reader, 'reader')}:cursor:{_stream_name(stream)}:{_sid(sender, 'sender')}"


_LOCK_RESOURCE_RE = re.compile(r"[0-9a-f]{64}")


def lock_key(project: str, resource: str, owner: str) -> str:
    """`owner`'s claim on `resource` (a lowercase SHA-256 hex digest, so no path is stored in Redis).

    Each agent writes only its own claim key and can read everyone's. A single shared key would let
    any agent delete or replace another agent's lock.
    """
    if not _LOCK_RESOURCE_RE.fullmatch(resource):
        raise ValueError("Lock resource must be a lowercase SHA-256 hex digest.")
    return f"{_sid(project, 'project')}:lock:{resource}:{_sid(owner, 'owner')}"


def lock_keys_for(project: str, resource: str, owners: Iterable[str]) -> List[str]:
    """Exact claim keys to MGET for one resource (one per approved agent; never SCAN)."""
    return [lock_key(project, resource, o) for o in sorted(set(owners))]


def acl_lock_selectors(project: str, agent_id: str) -> List[str]:
    """Separate Redis 7 selectors, so DEL/EXPIRE never apply to any other key."""
    p, me = _sid(project, "project"), _sid(agent_id, "agent_id")
    return [
        f"(~{p}:lock:*:{me} -@all +set +get +mget +del +expire +pexpire)",
        f"(%R~{p}:lock:* -@all +get +mget +exists +ttl +pttl)",
    ]


def safe_xadd(client, key: str, fields: Mapping) -> bytes | str:
    """XADD with a server-generated id and no trimming options (never MAXLEN/MINID/explicit id)."""
    return client.xadd(key, dict(fields), id="*")


def stream_id_is_bricking(stream_id: str | bytes, now_ms: Optional[int] = None) -> bool:
    """True if a stream id's ms part is implausibly far in the future (A21 health check)."""
    sid = stream_id.decode() if isinstance(stream_id, bytes) else str(stream_id)
    try:
        ms = int(sid.split("-", 1)[0])
    except ValueError:
        return True
    now = int(time.time() * 1000) if now_ms is None else now_ms
    return ms > now + FUTURE_ID_ALERT_MS


def acl_key_selectors(project: str, agent_id: str, role: Role, inbox_mode: str = INBOX_MODE_LEGACY) -> List[str]:
    """Redis 7 key selectors for one user (commands are added by `acl.AclUserSpec`)."""
    p = _sid(project, "project")
    me = _sid(agent_id, "agent_id")
    if inbox_mode not in INBOX_MODES:
        raise ValueError(f"Invalid inbox mode '{inbox_mode}'.")
    oversight = role in (Role.MANAGER, Role.ORCHESTRATOR)

    common_tail = [
        f"~{p}:summary:*",
        f"~{p}:detail:*",
        f"~{p}:receipt:*:{me}",
        f"%R~{p}:receipt:*",
        f"~{p}:seen:{me}:*",
    ]
    if oversight:
        common_tail.append(f"~{p}:audit:*")

    if inbox_mode == INBOX_MODE_LEGACY:
        if oversight:
            head = [f"~{p}:discussion", f"~{p}:implementation", f"~{p}:agent:*"]
        else:
            head = [f"~{p}:discussion", f"~{p}:implementation", f"~{p}:agent:{me}", f"%W~{p}:agent:*"]
        return head + common_tail

    # Pair mode: no user ever holds write access to a stream that carries another sender's messages.
    head = [
        f"~{p}:agent:{me}",            # legacy own inbox: drain only (others can no longer write it)
        f"~{p}:agent:{me}:from:*",     # own incoming pair streams: XGROUP CREATE / XREADGROUP / XACK
        f"%W~{p}:agent:*:from:{me}",   # own outgoing pair streams: write-only
    ]
    for s in SHARED_STREAMS:
        head += [f"%W~{p}:{s}:from:{me}", f"%R~{p}:{s}:from:*"]
    if oversight:
        head += [f"%R~{p}:agent:*", f"%R~{p}:discussion", f"%R~{p}:implementation"]  # read-only oversight
    return head + common_tail
