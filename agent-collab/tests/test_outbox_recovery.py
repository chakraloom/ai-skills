"""Offline acceptance checks for resuming queued delivery."""

import json
from unittest.mock import Mock

import pytest
from redis.exceptions import ConnectionError as RedisConnectionError
from test_r4_sync_and_rollback import _setup_team

from agent_collab.sync import _process_outbox


def queue(folder, *tasks):
    items = [
        {"to": "orch", "type": "reply", "task": t, "status": "in_progress", "data": "QA update"}
        for t in tasks
    ]
    (folder / "qa_outbox.jsonl").write_text(
        "".join(json.dumps(item) + "\n" for item in items), encoding="utf-8"
    )


def test_outbox_recovers_after_disconnect(tmp_path):
    queue(tmp_path, "alpha")
    bridge = Mock(agent_id="qa")
    bridge.send_to_agent.side_effect = [RedisConnectionError("offline"), "1-0"]
    try:
        _process_outbox(bridge, tmp_path)
    except RedisConnectionError:
        pass
    _process_outbox(bridge, tmp_path)
    assert bridge.send_to_agent.call_count == 2
    sent = (tmp_path / "qa_sent.jsonl").read_text().splitlines()
    assert [json.loads(line)["task"] for line in sent] == ["alpha"]


def test_interrupted_second_message_keeps_delivery_id(tmp_path):
    queue(tmp_path, "alpha", "beta")
    bridge = Mock(agent_id="qa")
    bridge.send_to_agent.side_effect = ["1-0", KeyboardInterrupt(), "2-0"]
    with pytest.raises(KeyboardInterrupt):
        _process_outbox(bridge, tmp_path)
    _process_outbox(bridge, tmp_path)
    calls = bridge.send_to_agent.call_args_list
    assert [c.kwargs["task"] for c in calls] == ["alpha", "beta", "beta"]
    assert calls[1].kwargs["msg_id"] == calls[2].kwargs["msg_id"]


def test_repeated_failures_keep_identical_messages_distinct(tmp_path):
    queue(tmp_path, "same", "same", "same")
    bridge = Mock(agent_id="qa")
    bridge.send_to_agent.side_effect = ["1-0", RedisConnectionError("offline"), "2-0", TimeoutError(), "3-0"]
    for failure in (RedisConnectionError, TimeoutError):
        with pytest.raises(failure):
            _process_outbox(bridge, tmp_path)
    assert _process_outbox(bridge, tmp_path) == 1
    ids = [call.kwargs["msg_id"] for call in bridge.send_to_agent.call_args_list]
    assert ids[1] == ids[2] and ids[3] == ids[4]
    assert len(set(ids)) == 3
    assert not list(tmp_path.glob("*.processing"))
    assert not list(tmp_path.glob("*.count"))
    assert not (tmp_path / "qa_outbox_errors.jsonl").exists()


def test_checkpoint_failure_leaves_original_batch_recoverable(tmp_path, monkeypatch):
    from agent_collab import sync

    queue(tmp_path, "alpha", "beta")
    bridge = Mock(agent_id="qa")
    bridge.send_to_agent.side_effect = ["1-0", TimeoutError(), "1-0", "2-0"]
    replace = sync.os.replace

    def fail_trim(src, dst):
        if str(dst).endswith(".processing") and not str(src).endswith(".jsonl"):
            raise OSError("storage full")
        replace(src, dst)

    with monkeypatch.context() as m:
        m.setattr(sync.os, "replace", fail_trim)
        with pytest.raises(OSError, match="storage full"):
            _process_outbox(bridge, tmp_path)
    assert _process_outbox(bridge, tmp_path) == 2
    ids = [call.kwargs["msg_id"] for call in bridge.send_to_agent.call_args_list]
    assert ids[:2] == ids[2:]


def test_timeout_after_delivery_does_not_duplicate_on_receiver(tmp_path, monkeypatch):
    """Model an accepted write whose reply was lost before the client saw it."""
    _, _, _, team = _setup_team(tmp_path)
    sender = team["dev-a"]
    path = tmp_path / "dev-a_outbox.jsonl"
    records = [
        {"to": "orch", "type": "status", "task": task, "status": "in_progress"}
        for task in ("first", "second", "third")
    ]
    path.write_text("".join(json.dumps(row) + "\n" for row in records), encoding="utf-8")
    send = sender.send_to_agent

    def lose_reply(**kwargs):
        receipt = send(**kwargs)
        if kwargs["task"] == "second":
            raise TimeoutError("acknowledgement lost")
        return receipt

    with monkeypatch.context() as m:
        m.setattr(sender, "send_to_agent", lose_reply)
        with pytest.raises(TimeoutError):
            _process_outbox(sender, tmp_path)

    assert _process_outbox(sender, tmp_path) == 2
    received = team["orch"].read_inbox()
    assert [item.message.task for item in received] == ["first", "second", "third"]
