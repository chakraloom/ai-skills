"""Offline three-agent acceptance tests. Never start a live board or vendor session."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from test_r4_sync_and_rollback import _setup_team

from agent_collab.bridge import CollabBridge
from agent_collab.handoff import Checkpoint, handoff_if_low
from agent_collab.redis_gate import INBOX_MODE_LEGACY, INBOX_MODE_PAIR
from agent_collab.schema import MessageType, TaskStatus
from agent_collab.sync import sync_once
from agent_collab.wake import wait_local


@pytest.fixture(params=[INBOX_MODE_LEGACY, INBOX_MODE_PAIR])
def participants(tmp_path, request):
    store, board, audit, _ = _setup_team(tmp_path)
    return {
        actor: CollabBridge(
            board,
            project="demo",
            agent_id=actor,
            keystore=store,
            audit_log=audit,
            inbox_mode=request.param,
        )
        for actor in ("orch", "dev-a", "dev-b")
    }


def local_cli(root: Path, *args: str, expected: int = 0) -> dict:
    """Exercise fresh CLI processes with a private state directory and no board settings."""
    env = {name: value for name, value in os.environ.items() if not name.startswith("AGENT_COLLAB_")}
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1] / "src")
    result = subprocess.run(
        [sys.executable, "-m", "agent_collab.cli", "--home", str(root / "state"), "--project", "demo", *args],
        check=False,  # Conflicts deliberately return exit code 3.
        capture_output=True,
        text=True,
        timeout=20,
        cwd=root,
        env=env,
    )
    assert result.returncode == expected, result.stderr
    return json.loads(result.stdout)


def test_coordinator_reassigns_after_quota_handoff(participants, tmp_path):
    """A handoff is informational. Only an explicit new assignment transfers work."""
    coordinator = participants["orch"]
    first, second = participants["dev-a"], participants["dev-b"]
    task = "catalogue-filter"
    inbox = tmp_path / "messages"

    def assign(agent):
        return coordinator.send_to_agent(
            recipient=agent.agent_id,
            msg_type=MessageType.TASK,
            task=task,
            status=TaskStatus.OPEN,
            data="Check the catalogue filter.",
        )

    def files(actor, action, code=0):
        return local_cli(
            tmp_path,
            "files",
            action,
            "--root",
            str(tmp_path),
            "--agent",
            actor.agent_id,
            "--task",
            task,
            "catalogue.py",
            expected=code,
        )

    def wake(actor, offset=0):
        return local_cli(
            tmp_path,
            "wait-local",
            "--agent",
            actor.agent_id,
            "--out-dir",
            str(inbox),
            "--timeout",
            "0",
            "--offset",
            str(offset),
        )

    initial = assign(first)
    assert sync_once(first, inbox)["pulled"] == 1
    assert [r.receiver for r in coordinator.get_receipts(initial)] == ["dev-a"]
    event = wake(first)
    assert (event["type"], event["task"], event["sender"]) == ("task", task, "orch")
    assert wake(first, event["offset"])["event"] == "timeout"
    assert files(first, "claim")["event"] == "claimed"

    checkpoint = Checkpoint(
        event_id="sample-1",
        remaining_percent=5,
        revision="example",
        decision="Keep the existing filter API",
        last_check="Filters pass",
        next_step="Check the empty state",
        pointer="notes/catalogue.md",
    )
    for _ in range(2):
        handoff_if_low(first, "orch", task, checkpoint, threshold=10)

    assert sync_once(coordinator, inbox)["pulled"] == 1
    notice = wake(coordinator)
    assert (notice["type"], notice["sender"]) == ("handoff", "dev-a")
    assert sync_once(second, inbox)["pulled"] == 0
    assert wake(second)["event"] == "timeout"
    assert files(second, "claim", code=3)["conflicts"][0]["agent"] == "dev-a"
    assert files(first, "release")["event"] == "released"

    assign(second)
    assert sync_once(second, inbox)["pulled"] == 1
    assert wake(second)["type"] == "task"
    assert files(second, "claim")["event"] == "claimed"
    reply = {
        "to": "orch",
        "type": "reply",
        "task": task,
        "status": "ready_for_review",
        "data": "Empty state verified.",
    }
    (inbox / "dev-b_outbox.jsonl").write_text(json.dumps(reply) + "\n", encoding="utf-8")
    assert sync_once(second, inbox)["pushed"] == 1
    assert sync_once(coordinator, inbox)["pulled"] == 1
    ready = wake(coordinator, notice["offset"])
    assert (ready["sender"], ready["task"], ready["type"]) == ("dev-b", task, "reply")
    assert files(second, "release")["event"] == "released"
    assert wake(coordinator, ready["offset"])["event"] == "timeout"


def test_retry_and_restart_after_lost_reply(participants, tmp_path, monkeypatch):
    """Keep all logical records when the board accepts a send but the caller times out."""
    sender = participants["dev-a"]
    receiver = participants["orch"]
    queue = tmp_path / "dev-a_outbox.jsonl"
    items = [
        {"to": "orch", "task": task, "type": "status", "status": "in_progress"}
        for task in ("first", "second", "third")
    ]
    queue.write_text("".join(json.dumps(row) + "\n" for row in items), encoding="utf-8")
    original = sender.send_to_agent

    def lost_reply(**kwargs):
        result = original(**kwargs)
        if kwargs["task"] == "second":
            raise TimeoutError("Simulated lost reply")
        return result

    with monkeypatch.context() as m:
        m.setattr(sender, "send_to_agent", lost_reply)
        with pytest.raises(TimeoutError):
            sync_once(sender, tmp_path)
    assert sync_once(receiver, tmp_path)["pulled"] == 2

    # Keep durable board and filesystem state, discard all in-memory bridge state.
    def restart(previous: CollabBridge) -> CollabBridge:
        return CollabBridge(
            previous.client,
            project=previous.project,
            agent_id=previous.agent_id,
            keystore=previous.keystore,
            audit_log=previous.audit,
            inbox_mode=previous.inbox_mode,
        )

    sender, receiver = restart(sender), restart(receiver)
    assert sync_once(sender, tmp_path)["pushed"] == 2
    assert sync_once(receiver, tmp_path)["pulled"] == 1

    offset = 0
    for expected in ("first", "second", "third"):
        event = wait_local(tmp_path, "orch", offset, 0)
        assert event["task"] == expected
        offset = event["offset"]
    assert wait_local(tmp_path, "orch", offset, 0)["event"] == "timeout"
    assert sync_once(receiver, tmp_path)["pulled"] == 0
    assert not list(tmp_path.glob("*.processing"))
    assert not list(tmp_path.glob("*.count"))


def test_storage_error_requires_persistence_before_receipt(participants, tmp_path, monkeypatch):
    """An unavailable inbox must leave the task recoverable for the next cycle."""
    from agent_collab import sync

    sender, receiver = participants["orch"], participants["dev-a"]
    delivery = sender.send_to_agent(
        recipient=receiver.agent_id,
        msg_type=MessageType.TASK,
        task="catalogue",
        status=TaskStatus.OPEN,
        data="Check the empty state.",
    )

    def unavailable(*_args):
        raise OSError("Simulated storage outage")

    with monkeypatch.context() as m:
        m.setattr(sync, "_append_inbox_files", unavailable)
        with pytest.raises(OSError, match="storage outage"):
            sync_once(receiver, tmp_path)
    assert sender.get_receipts(delivery) == []
    assert wait_local(tmp_path, receiver.agent_id, 0, 0)["event"] == "timeout"

    assert sync_once(receiver, tmp_path)["pulled"] == 1
    event = wait_local(tmp_path, receiver.agent_id, 0, 0)
    assert event["task"] == "catalogue"
    assert [r.receiver for r in sender.get_receipts(delivery)] == [receiver.agent_id]
    assert sync_once(receiver, tmp_path)["pulled"] == 0
    assert wait_local(tmp_path, receiver.agent_id, event["offset"], 0)["event"] == "timeout"
