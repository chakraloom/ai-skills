"""End-to-end Docker demo: orchestrator, antigravity, and claude-code exchange
hybrid-encrypted + signed messages over ACL-protected Redis 7 Streams, proving:
1. Orchestrator task assignment, TCP-style signed ACKs, and per-type task detail preservation.
2. Code-enforced role guardrails on BOTH sender AND receiver (forged [orchestrator/task] dropped!).
3. Replay & cross-stream protection (re-XADDed envelope dropped!).
4. Shared project stream (`implementation`) broadcast & read.
5. ZERO plaintext leakage across EVERY key in Redis (streams, summaries, details, receipts).
6. Real Redis 7 ACL enforcement (cross-inbox read AND XGROUP DESTROY rejected with NoPermissionError).
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import redis

from agent_collab.audit import AuditLog
from agent_collab.bridge import CollabBridge, inbox_key, stream_key
from agent_collab.crypto import KeyStore, seal_and_sign
from agent_collab.redis_gate import (
    INBOX_MODE_PAIR,
    pair_inbox_key,
    resolve_inbox_mode,
    shared_sender_stream_key,
)
from agent_collab.schema import MessageType, ProtocolMessage, Role, StreamName, TaskStatus


def _wait_for_redis(url: str, timeout: float = 20.0) -> redis.Redis:
    deadline = time.time() + timeout
    last_err: Exception | None = None
    while time.time() < deadline:
        try:
            client = redis.Redis.from_url(url, decode_responses=False)
            client.ping()
            return client
        except Exception as exc:
            last_err = exc
            time.sleep(0.5)
    raise RuntimeError(f"Redis did not become ready in time: {last_err}")


def main() -> None:
    state_dir = Path(os.environ.get("AGENT_COLLAB_HOME", "/state"))
    host = os.environ.get("REDIS_HOST", "redis")
    port = os.environ.get("REDIS_PORT", "6379")

    creds = json.loads((state_dir / "redis_credentials.json").read_text(encoding="utf-8"))
    project = creds["project"]
    mode = creds.get("mode", "roles")
    inbox_mode = resolve_inbox_mode(creds=creds)
    pw = creds["passwords"]

    ks = KeyStore(state_dir)
    audit = AuditLog(state_dir / "audit" / f"{project}.jsonl")

    root_client = _wait_for_redis(f"redis://root:{pw['root']}@{host}:{port}/0")
    orch_client = _wait_for_redis(f"redis://orchestrator:{pw['orchestrator']}@{host}:{port}/0")
    ag_client = _wait_for_redis(f"redis://antigravity:{pw['antigravity']}@{host}:{port}/0")
    cc_client = _wait_for_redis(f"redis://claude-code:{pw['claude-code']}@{host}:{port}/0")

    orch = CollabBridge(orch_client, project=project, agent_id="orchestrator", keystore=ks, audit_log=audit, inbox_mode=inbox_mode)
    ag = CollabBridge(ag_client, project=project, agent_id="antigravity", keystore=ks, audit_log=audit, inbox_mode=inbox_mode)
    cc = CollabBridge(cc_client, project=project, agent_id="claude-code", keystore=ks, audit_log=audit, inbox_mode=inbox_mode)

    def _ack_stream(default_stream: str | None) -> str | None:
        return None if inbox_mode == INBOX_MODE_PAIR else default_stream

    def _dm_key(recipient: str, sender: str) -> str:
        return pair_inbox_key(project, recipient, sender) if inbox_mode == INBOX_MODE_PAIR else inbox_key(project, recipient)

    def _shared_key(stream: StreamName, sender: str) -> str:
        return shared_sender_stream_key(project, stream, sender) if inbox_mode == INBOX_MODE_PAIR else stream_key(project, stream)

    task_id = "orders-api-e2e"
    secret_phrase = "Implement POST /orders with Pydantic validation"

    # 1. Orchestrator assigns task to Antigravity and checks TCP-style delivery ACK.
    task_entry_id = orch.send_to_agent(
        recipient="antigravity",
        msg_type=MessageType.TASK,
        task=task_id,
        status=TaskStatus.OPEN,
        data=secret_phrase,
        pointer="docs/orders-spec.md",
    )
    assert orch.get_receipts(task_entry_id) == [], "Expected PENDING receipt before ack!"
    ag_tasks = ag.read_inbox()
    assert len(ag_tasks) >= 1 and ag_tasks[-1].message.data == secret_phrase
    ag.ack([m.stream_id for m in ag_tasks], messages=ag_tasks)
    task_receipts = orch.get_receipts(task_entry_id)
    assert any(r.receiver == "antigravity" for r in task_receipts), "Expected signed ACK from antigravity!"
    print(f"[OK] antigravity received task & emitted signed ACK verified by orchestrator ({task_entry_id}).")

    # 2. Prove sender AND receiver role guardrails in `roles` mode.
    if mode == "roles":
        role_blocked = False
        try:
            ag.send_to_agent(
                recipient="claude-code",
                msg_type=MessageType.APPROVAL,
                task=task_id,
                status=TaskStatus.DONE,
                data="Unauthorized developer approval attempt.",
            )
        except PermissionError:
            role_blocked = True
        assert role_blocked, "Expected PermissionError when developer sends APPROVAL!"

        # Forged envelope signed directly by developer claiming [orchestrator/task] must be dropped by receiver!
        forged = ProtocolMessage(
            sender="antigravity",
            role=Role.ORCHESTRATOR,
            vendor="antigravity",
            type=MessageType.TASK,
            task="forged-poc",
            status=TaskStatus.OPEN,
            data="Forged orchestrator task from developer",
        )
        cc_pub = ks.get_public("claude-code")
        assert cc_pub is not None
        forged_target = _dm_key("claude-code", "antigravity")
        forged_env = seal_and_sign(
            forged.model_dump_json().encode("utf-8"),
            ks.get_private("antigravity"),
            {"claude-code": cc_pub.box_public_b64},
            target=forged_target,
        )
        ag_client.xadd(forged_target, {"envelope": forged_env.model_dump_json()})
        received_after_forgery = cc.read_inbox()
        assert not any(m.message.task == "forged-poc" for m in received_after_forgery), "Forged task was accepted!"
        print("[OK] Sender + receiver role guardrails verified: forged [orchestrator/task] dropped.")

    # 3. Antigravity sends an encrypted handoff to Claude Code AND posts status to implementation stream.
    handoff_id = ag.send_to_agent(
        recipient="claude-code",
        msg_type=MessageType.HANDOFF,
        task=task_id,
        status=TaskStatus.IN_PROGRESS,
        data=secret_phrase,
        pointer="branch:e2e/orders-api",
    )
    ag.send_to_stream(
        stream=StreamName.IMPLEMENTATION,
        msg_type=MessageType.STATUS,
        task=task_id,
        status=TaskStatus.IN_PROGRESS,
        data="Schema complete; handing API consumer work to claude-code.",
        pointer="branch:e2e/orders-api",
    )

    # 4. Orchestrator verifies multi-recipient summary, latest detail, AND preserved TASK detail (Fix #4).
    summary = orch.get_summary(task_id)
    detail = orch.get_detail(task_id)
    orig_task = orch.get_detail(task_id, msg_type=MessageType.TASK)
    assert summary is not None and task_id in summary
    assert detail is not None and detail.message.task == task_id
    assert orig_task is not None and orig_task.message.type == MessageType.TASK
    print(f"[OK] orchestrator oversight + preserved TASK detail verified: {summary}")

    # 5. Scan EVERY key in Redis as root to prove ZERO plaintext leakage anywhere.
    for key in root_client.keys("*"):
        ktype = root_client.type(key)
        if ktype == b"string":
            raw = root_client.get(key) or b""
            blob = raw.decode("utf-8", errors="ignore")
        elif ktype == b"stream":
            blob = repr(root_client.xrange(key))
        elif ktype == b"hash":
            blob = repr(root_client.hgetall(key))
        else:
            continue
        assert secret_phrase not in blob, f"Plaintext leaked into Redis key {key!r}!"
    print("[OK] Zero plaintext leakage verified across ALL Redis keys (streams, summaries, details, receipts).")

    # 6. Prove real Redis 7 ACL enforcement: cross-inbox read AND XGROUP DESTROY rejected.
    acl_read_blocked = False
    try:
        ag_client.xrange(_dm_key("claude-code", "orchestrator"))
    except redis.exceptions.NoPermissionError:
        acl_read_blocked = True
    except redis.exceptions.ResponseError as exc:
        if "NOPERM" in str(exc) or "No permissions" in str(exc):
            acl_read_blocked = True
        else:
            raise
    assert acl_read_blocked, "Expected NoPermissionError when reading another agent's inbox!"

    acl_xgroup_blocked = False
    try:
        ag_client.xgroup_destroy(_shared_key(StreamName.IMPLEMENTATION, "orchestrator"), "orchestrator")
    except redis.exceptions.NoPermissionError:
        acl_xgroup_blocked = True
    except redis.exceptions.ResponseError as exc:
        if "NOPERM" in str(exc) or "No permissions" in str(exc):
            acl_xgroup_blocked = True
        else:
            raise
    assert acl_xgroup_blocked, "Expected NoPermissionError when developer tries XGROUP DESTROY!"

    # A19/A20/A21 (pair mode): cross-inbox trim & max-ID brick blocked by Redis ACL.
    if inbox_mode == INBOX_MODE_PAIR:
        victim_stream = pair_inbox_key(project, "orchestrator", "claude-code")
        for label, fn in (
            ("MAXLEN trim", lambda: ag_client.xadd(victim_stream, {"envelope": "x"}, maxlen=0, approximate=False)),
            ("MAX_ID brick", lambda: ag_client.xadd(victim_stream, {"envelope": "x"}, id="18446744073709551615-18446744073709551615")),
        ):
            blocked = False
            try:
                fn()
            except redis.exceptions.NoPermissionError:
                blocked = True
            except redis.exceptions.ResponseError as exc:
                blocked = "NOPERM" in str(exc) or "No permissions" in str(exc)
            assert blocked, f"Expected NoPermissionError on pair-mode {label}!"

    # A8: developer CANNOT overwrite another agent's per-agent receipt key.
    acl_receipt_blocked = False
    try:
        ag_client.set(f"{project}:receipt:{task_entry_id}:claude-code", b"tampered")
    except redis.exceptions.NoPermissionError:
        acl_receipt_blocked = True
    except redis.exceptions.ResponseError as exc:
        if "NOPERM" in str(exc) or "No permissions" in str(exc):
            acl_receipt_blocked = True
        else:
            raise
    assert acl_receipt_blocked, "Expected NoPermissionError when developer tries overwriting another agent's receipt!"
    print("[OK] Redis 7 ACL verified: cross-inbox read, XGROUP DESTROY, AND receipt overwrite all blocked (NoPermissionError).")

    # 7. Claude Code reads inbox (including handoff), tests replay drop, reads feed, and returns contract.
    cc_msgs = cc.read_inbox()
    assert len(cc_msgs) >= 1 and any(m.message.data == secret_phrase for m in cc_msgs)
    cc.ack([m.stream_id for m in cc_msgs], messages=cc_msgs)

    # Replay the handoff envelope into claude-code inbox -> MUST be dropped!
    handoff_stream = _dm_key("claude-code", "antigravity")
    raw_handoff = root_client.xrange(handoff_stream, handoff_id, handoff_id)
    assert raw_handoff
    replayed_id = root_client.xadd(handoff_stream, raw_handoff[0][1])
    replay_read = cc.read_inbox()
    assert not any(m.stream_id == (replayed_id.decode() if isinstance(replayed_id, bytes) else str(replayed_id)) for m in replay_read)
    print("[OK] Replay protection verified: re-XADDed envelope dropped cleanly.")

    feed_msgs = cc.read_stream(StreamName.IMPLEMENTATION)
    if feed_msgs:
        cc.ack(
            [m.stream_id for m in feed_msgs],
            stream=_ack_stream(stream_key(project, StreamName.IMPLEMENTATION)),
            messages=feed_msgs,
        )
    print(f"[OK] claude-code read inbox + implementation feed: {cc_msgs[-1].summary}")

    cc.send_to_agent(
        recipient="antigravity",
        msg_type=MessageType.CONTRACT,
        task=task_id,
        status=TaskStatus.READY_FOR_REVIEW,
        data="POST /orders -> 201 {order_id, status}; tests passed.",
        pointer="docs/orders-contract.md",
    )
    replies = ag.read_inbox()
    assert len(replies) >= 1
    ag.ack([m.stream_id for m in replies], messages=replies)
    print(f"[OK] antigravity received contract: {replies[-1].summary}")

    # 8. In `roles` mode, orchestrator issues final APPROVAL.
    if mode == "roles":
        orch.send_to_agent(
            recipient="claude-code",
            msg_type=MessageType.APPROVAL,
            task=task_id,
            status=TaskStatus.DONE,
            data="Contract reviewed and approved. Task complete.",
            pointer="docs/orders-contract.md",
        )
        approvals = cc.read_inbox()
        assert len(approvals) >= 1 and approvals[-1].message.type == MessageType.APPROVAL
        cc.ack([m.stream_id for m in approvals], messages=approvals)
        print(f"[OK] claude-code received final APPROVAL from orchestrator: {approvals[-1].summary}")

    print(f"[OK] Demo complete (mode={mode}, inbox_mode={inbox_mode})! Audit log written to {audit.path}")


if __name__ == "__main__":
    main()
