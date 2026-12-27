"""F1: a message re-delivered after a failed ack must reach the local inbox (and wake a host) once."""
from unittest.mock import patch

import pytest
from redis.exceptions import ConnectionError as RedisConnectionError
from test_r4_sync_and_rollback import _setup_team

from agent_collab import sync
from agent_collab.bridge import CollabBridge
from agent_collab.redis_gate import INBOX_MODE_LEGACY, INBOX_MODE_PAIR
from agent_collab.schema import MessageType, StreamName, TaskStatus
from agent_collab.wake import wait_local


def _team(tmp_path, mode):
    store, board, audit, _ = _setup_team(tmp_path)
    return {
        a: CollabBridge(board, project="demo", agent_id=a, keystore=store, audit_log=audit, inbox_mode=mode)
        for a in ("orch", "dev-a", "dev-b")
    }


@pytest.mark.parametrize("mode", [INBOX_MODE_PAIR, INBOX_MODE_LEGACY])
def test_f1_ack_failure_after_local_write_wakes_host_once(tmp_path, mode):
    """Write succeeds, ack/receipt fails (Redis blip) -> redelivered next cycle.
    Expectation for an exactly-once local view: the host is woken once per message."""
    t = _team(tmp_path, mode)
    t["orch"].send_to_agent("dev-a", MessageType.TASK, "p1", TaskStatus.OPEN, data="do it")
    out = tmp_path / "pt"
    real_ack = t["dev-a"].ack
    calls = {"n": 0}

    def flaky_ack(*a, **kw):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RedisConnectionError("blip after local write")
        return real_ack(*a, **kw)

    with patch.object(t["dev-a"], "ack", flaky_ack):
        with pytest.raises(RedisConnectionError):
            sync.sync_once(t["dev-a"], out, streams=[])
        sync.sync_once(t["dev-a"], out, streams=[])

    events, offset = [], 0
    while True:
        e = wait_local(out, "dev-a", offset, 0)
        if e["event"] != "message":
            break
        events.append(e["task"])
        offset = e["offset"]
    assert events == ["p1"], f"host woken {len(events)}x for one task: {events}"


def test_f1_shared_stream_redelivery_written_once(tmp_path):
    t = _team(tmp_path, INBOX_MODE_PAIR)
    t["dev-b"].send_to_stream(StreamName.DISCUSSION, MessageType.STATUS, "p2", TaskStatus.IN_PROGRESS, data="x")
    out = tmp_path / "pt"
    real = t["dev-a"].commit_stream_cursors

    def boom():
        raise RedisConnectionError("blip")

    with patch.object(t["dev-a"], "commit_stream_cursors", boom):
        with pytest.raises(RedisConnectionError):
            sync.sync_once(t["dev-a"], out, streams=[StreamName.DISCUSSION])
    t["dev-a"].commit_stream_cursors = real
    sync.sync_once(t["dev-a"], out, streams=[StreamName.DISCUSSION])
    lines = (out / "dev-a_inbox.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1, f"{len(lines)} local copies of one shared message"
