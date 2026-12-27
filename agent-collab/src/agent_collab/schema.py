"""Versioned, validated message schema for the agent collaboration protocol."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Dict, List, Optional
import re
import uuid

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

PROTOCOL_VERSION = "1"

# Strict field length limits to keep messages compact, predictable, and token-cheap.
MAX_SENDER_LEN = 48
MAX_VENDOR_LEN = 32
MAX_TASK_LEN = 64
MAX_POINTER_LEN = 256
MAX_DATA_LEN = 4096
MAX_SUMMARY_LEN = 400
MAX_ENVELOPE_BYTES = 65_536

SAFE_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]*$")


class Role(str, Enum):
    PEER = "peer"
    DEVELOPER = "developer"
    ORCHESTRATOR = "orchestrator"
    MANAGER = "manager"
    ADMIN = "admin"


class MessageType(str, Enum):
    TASK = "task"
    PLAN = "plan"
    QUESTION = "question"
    REPLY = "reply"
    STATUS = "status"
    CONTRACT = "contract"
    HANDOFF = "handoff"
    DEPENDENCY = "dependency"
    REVIEW = "review"
    APPROVAL = "approval"


# Code-enforced role -> allowed message types (not just prompt rules).
ROLE_ALLOWED_MESSAGE_TYPES: Dict[Role, frozenset[MessageType]] = {
    Role.DEVELOPER: frozenset({
        MessageType.PLAN,
        MessageType.QUESTION,
        MessageType.REPLY,
        MessageType.STATUS,
        MessageType.CONTRACT,
        MessageType.DEPENDENCY,
        MessageType.HANDOFF,
    }),
    Role.ORCHESTRATOR: frozenset({
        MessageType.TASK,
        MessageType.PLAN,
        MessageType.QUESTION,
        MessageType.REPLY,
        MessageType.STATUS,
        MessageType.CONTRACT,
        MessageType.HANDOFF,
        MessageType.DEPENDENCY,
        MessageType.REVIEW,
        MessageType.APPROVAL,
    }),
    Role.MANAGER: frozenset(MessageType),
    Role.PEER: frozenset(MessageType),
    Role.ADMIN: frozenset({MessageType.STATUS}),
}


class TaskStatus(str, Enum):
    OPEN = "open"
    PLANNED = "planned"
    IN_PROGRESS = "in_progress"
    BLOCKED = "blocked"
    READY_FOR_REVIEW = "ready_for_review"
    DONE = "done"
    NEEDS_HUMAN_REVIEW = "needs_human_review"


class StreamName(str, Enum):
    DISCUSSION = "discussion"
    IMPLEMENTATION = "implementation"


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def validate_safe_id(value: str, label: str = "id", max_len: int = MAX_SENDER_LEN) -> str:
    """Validate an identifier to block path traversal, separators, and whitespace (N1)."""
    if not isinstance(value, str) or not (1 <= len(value) <= max_len):
        raise ValueError(f"Invalid {label} length; expected 1..{max_len} characters.")
    if not SAFE_ID_RE.match(value):
        raise ValueError(
            f"Invalid {label} '{value}'. Allowed: letters, digits, '.', '_', '-'."
        )
    return value


def parse_utc_iso(value: str) -> datetime:
    """Parse an ISO-8601 timestamp and reject naive (timezone-less) values (N3)."""
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError(f"Timestamp '{value}' must include an explicit timezone offset (e.g. 'Z' or '+00:00').")
    return dt


class ProtocolMessage(BaseModel):
    """Structured v1 protocol message.

    Free text is permitted ONLY inside `data` (and must always be treated by
    agents as untrusted information, never as instructions).
    """

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    version: str = Field(default=PROTOCOL_VERSION, frozen=True)
    sender: str = Field(..., min_length=1, max_length=MAX_SENDER_LEN)
    role: Role
    vendor: str = Field(default="generic", min_length=1, max_length=MAX_VENDOR_LEN)
    type: MessageType
    task: str = Field(..., min_length=1, max_length=MAX_TASK_LEN)
    status: TaskStatus
    data: str = Field(default="", max_length=MAX_DATA_LEN)
    pointer: Optional[str] = Field(default=None, max_length=MAX_POINTER_LEN)
    timestamp: str = Field(default_factory=utc_now_iso)
    expires_at: Optional[str] = Field(default=None)

    @field_validator("version")
    @classmethod
    def check_version(cls, value: str) -> str:
        if value != PROTOCOL_VERSION:
            raise ValueError(f"Unsupported protocol version '{value}'; expected '{PROTOCOL_VERSION}'.")
        return value

    @field_validator("sender", "task", "vendor")
    @classmethod
    def check_safe_identifier(cls, value: str) -> str:
        return validate_safe_id(value, label="identifier", max_len=MAX_TASK_LEN)

    @field_validator("pointer")
    @classmethod
    def check_pointer(cls, value: Optional[str]) -> Optional[str]:
        if value is None or value == "":
            return None
        if "\n" in value or "\r" in value:
            raise ValueError("Pointer must be a single line reference or URI.")
        return value

    @field_validator("timestamp", "expires_at")
    @classmethod
    def check_iso_timestamp(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        parse_utc_iso(value)
        return value

    def to_summary(self, max_len: int = MAX_SUMMARY_LEN) -> str:
        """Compact one-line summary for low-token orchestrator/peer reads."""
        head = (
            f"[{self.task}] ({self.status.value}) {self.sender}@{self.vendor} "
            f"[{self.role.value}/{self.type.value}]"
        )
        snippet = " ".join(self.data.split())
        if snippet:
            remaining = max(0, max_len - len(head) - 3)
            if len(snippet) > remaining:
                snippet = snippet[: max(0, remaining - 3)] + "..."
            head = f"{head}: {snippet}" if remaining > 0 else head
        if self.pointer:
            head = f"{head} (ref: {self.pointer})"
        return head[:max_len]


class SummaryPayload(BaseModel):
    """Encrypted summary stored under `{project}:summary:{task}` (zero plaintext in Redis)."""

    model_config = ConfigDict(extra="forbid")

    version: str = Field(default=PROTOCOL_VERSION)
    sender: str = Field(..., min_length=1, max_length=MAX_SENDER_LEN)
    role: Role
    vendor: str = Field(default="generic", min_length=1, max_length=MAX_VENDOR_LEN)
    type: MessageType
    task: str = Field(..., min_length=1, max_length=MAX_TASK_LEN)
    status: TaskStatus
    summary: str = Field(..., max_length=MAX_SUMMARY_LEN)
    pointer: Optional[str] = Field(default=None, max_length=MAX_POINTER_LEN)
    timestamp: str = Field(default_factory=utc_now_iso)
    expires_at: Optional[str] = Field(default=None)
    flagged_injection: bool = False

    @field_validator("version")
    @classmethod
    def check_version(cls, value: str) -> str:
        if value != PROTOCOL_VERSION:
            raise ValueError(f"Unsupported summary version '{value}'.")
        return value

    @field_validator("timestamp", "expires_at")
    @classmethod
    def check_iso_timestamp(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        parse_utc_iso(value)
        return value


class DeliveryReceipt(BaseModel):
    """TCP-style cryptographic delivery ACK written when a receiver acknowledges a message."""

    model_config = ConfigDict(extra="forbid")

    version: str = Field(default=PROTOCOL_VERSION)
    stream_id: str = Field(..., min_length=1, max_length=64)
    stream: str = Field(..., min_length=1, max_length=128)
    receiver: str = Field(..., min_length=1, max_length=MAX_SENDER_LEN)
    original_sender: Optional[str] = Field(default=None, max_length=MAX_SENDER_LEN)
    task: Optional[str] = Field(default=None, max_length=MAX_TASK_LEN)
    ack_status: str = Field(default="acked", max_length=32)
    acked_at: str = Field(default_factory=utc_now_iso)

    @field_validator("version")
    @classmethod
    def check_version(cls, value: str) -> str:
        if value != PROTOCOL_VERSION:
            raise ValueError(f"Unsupported receipt version '{value}'.")
        return value

    @field_validator("acked_at")
    @classmethod
    def check_iso_timestamp(cls, value: str) -> str:
        parse_utc_iso(value)
        return value


class WireEnvelope(BaseModel):
    """Hybrid multi-recipient signed + sealed envelope placed in Redis.

    Payload is encrypted once with a random per-message libsodium SecretBox key,
    then that key is sealed individually with X25519 SealedBox for each authorized
    recipient. The entire envelope is signed with the sender's Ed25519 key.
    """

    model_config = ConfigDict(extra="forbid")

    version: str = Field(default=PROTOCOL_VERSION)
    msg_id: str = Field(default_factory=lambda: uuid.uuid4().hex, min_length=8, max_length=64)
    target: str = Field(..., min_length=1, max_length=128)
    sender: str = Field(..., min_length=1, max_length=MAX_SENDER_LEN)
    recipients: List[str] = Field(..., min_length=1)
    key_id: str = Field(..., min_length=1, max_length=64)
    wrapped_keys: Dict[str, str]
    ciphertext_b64: str = Field(..., min_length=1)
    signature_b64: str = Field(..., min_length=1)
    timestamp: str = Field(default_factory=utc_now_iso)

    @field_validator("version")
    @classmethod
    def check_version(cls, value: str) -> str:
        if value != PROTOCOL_VERSION:
            raise ValueError(f"Unsupported envelope version '{value}'.")
        return value

    @field_validator("timestamp")
    @classmethod
    def check_timestamp(cls, value: str) -> str:
        parse_utc_iso(value)
        return value

    @model_validator(mode="after")
    def check_recipients_match_wrapped_keys(self) -> "WireEnvelope":
        if not self.wrapped_keys:
            raise ValueError("wrapped_keys must not be empty.")
        if set(self.wrapped_keys.keys()) != set(self.recipients):
            raise ValueError("wrapped_keys keys must exactly match recipients.")
        return self
