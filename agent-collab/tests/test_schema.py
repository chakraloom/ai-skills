from __future__ import annotations

import pytest
from pydantic import ValidationError

from agent_collab.schema import (
    MAX_DATA_LEN,
    MAX_TASK_LEN,
    ROLE_ALLOWED_MESSAGE_TYPES,
    MessageType,
    ProtocolMessage,
    Role,
    SummaryPayload,
    TaskStatus,
    WireEnvelope,
)


def test_valid_message_and_summary():
    msg = ProtocolMessage(
        sender="antigravity-1",
        role=Role.PEER,
        vendor="antigravity",
        type=MessageType.HANDOFF,
        task="auth-api-v1",
        status=TaskStatus.IN_PROGRESS,
        data="Completed JWT middleware; unit tests green.",
        pointer="branch:feat/auth-api",
    )
    summary = msg.to_summary()
    assert "[auth-api-v1]" in summary
    assert "antigravity-1@antigravity" in summary
    assert "branch:feat/auth-api" in summary


def test_rejects_unknown_version():
    with pytest.raises(ValidationError):
        ProtocolMessage(
            version="99",
            sender="a",
            role=Role.PEER,
            type=MessageType.STATUS,
            task="t1",
            status=TaskStatus.OPEN,
        )


def test_rejects_extra_fields():
    with pytest.raises(ValidationError):
        ProtocolMessage(
            sender="a",
            role=Role.PEER,
            type=MessageType.STATUS,
            task="t1",
            status=TaskStatus.OPEN,
            extra_field="nope",
        )


def test_enforces_length_limits():
    with pytest.raises(ValidationError):
        ProtocolMessage(
            sender="a",
            role=Role.PEER,
            type=MessageType.STATUS,
            task="x" * (MAX_TASK_LEN + 1),
            status=TaskStatus.OPEN,
        )
    with pytest.raises(ValidationError):
        ProtocolMessage(
            sender="a",
            role=Role.PEER,
            type=MessageType.STATUS,
            task="t1",
            status=TaskStatus.OPEN,
            data="d" * (MAX_DATA_LEN + 1),
        )


def test_rejects_unsafe_identifier_and_multiline_pointer():
    with pytest.raises(ValidationError):
        ProtocolMessage(
            sender="bad sender!",
            role=Role.PEER,
            type=MessageType.STATUS,
            task="t1",
            status=TaskStatus.OPEN,
        )
    with pytest.raises(ValidationError):
        ProtocolMessage(
            sender="good",
            role=Role.PEER,
            type=MessageType.STATUS,
            task="t1",
            status=TaskStatus.OPEN,
            pointer="line1\nline2",
        )


def test_role_allowed_message_types_and_envelope_validation():
    assert MessageType.TASK not in ROLE_ALLOWED_MESSAGE_TYPES[Role.DEVELOPER]
    assert MessageType.APPROVAL not in ROLE_ALLOWED_MESSAGE_TYPES[Role.DEVELOPER]
    assert MessageType.CONTRACT in ROLE_ALLOWED_MESSAGE_TYPES[Role.DEVELOPER]
    assert MessageType.TASK in ROLE_ALLOWED_MESSAGE_TYPES[Role.ORCHESTRATOR]
    assert MessageType.APPROVAL in ROLE_ALLOWED_MESSAGE_TYPES[Role.MANAGER]
    assert ROLE_ALLOWED_MESSAGE_TYPES[Role.ADMIN] == frozenset({MessageType.STATUS})

    sp = SummaryPayload(
        sender="dev-a",
        role=Role.DEVELOPER,
        vendor="antigravity",
        type=MessageType.STATUS,
        task="t1",
        status=TaskStatus.IN_PROGRESS,
        summary="[t1] working",
    )
    assert sp.version == "1"

    with pytest.raises(ValidationError, match="wrapped_keys keys must exactly match recipients"):
        WireEnvelope(
            target="demo:agent:b",
            sender="a",
            recipients=["b", "c"],
            key_id="k1",
            wrapped_keys={"b": "abc"},
            ciphertext_b64="xyz",
            signature_b64="sig",
        )
