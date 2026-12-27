"""Round 6 reliability: nothing is acknowledged before it is persisted locally, lost
messages are re-delivered exactly once, and the daemon survives transient Redis outages.

The mock-bridge acceptance tests were written by Codex (QA); the fixes and the end-to-end
recovery tests are by Claude Code.
"""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from redis.exceptions import ConnectionError as RedisConnectionError

from agent_collab import sync
from agent_collab.bridge import CollabBridge
from agent_collab.redis_gate import INBOX_MODE_LEGACY, INBOX_MODE_PAIR
from agent_collab.schema import MessageType, StreamName, TaskStatus
from test_r4_sync_and_rollback import _setup_team


# ---- Codex acceptance tests (mock bridge, no board) ---------------------------------

@pytest.mark.parametrize("channel", ["inbox", "discussion"])
def test_delivery_waits_for_local_write(channel, tmp_path, monkeypatch):
    bridge = Mock(agent_id="qa", project="demo", inbox_mode=sync.INBOX_MODE_PAIR)
    batch = [SimpleNamespace(stream_id="1-0")]
    bridge.read_inbox.return_value = batch if channel == "inbox" else []
    bridge.read_stream.side_effect = [batch if channel == "discussion" else [], []]
    write = Mock(side_effect=OSError("local storage unavailable"))
    monkeypatch.setattr(sync, "_append_inbox_files", write)
    with pytest.raises(OSError):
        sync.sync_once(bridge, tmp_path)
    write.assert_called_once()
    bridge.ack.assert_not_called()


def test_worker_resumes_after_temporary_disconnect(tmp_path, monkeypatch):
    cycle = Mock(side_effect=[RedisConnectionError("temporary outage"), {"pulled": 0, "pushed": 0}])
    monkeypatch.setattr(sync, "sync_once", cycle)
    monkeypatch.setattr(sync.time, "sleep", lambda seconds: None)
    sync.run_daemon(Mock(), tmp_path, interval_seconds=0, max_cycles=2)
    assert cycle.call_count == 2


# ---- End-to-end recovery on the fake board ------------------------------------------

def _team(tmp_path, mode):
    ks, r, audit, _ = _setup_team(tmp_path)
    return r, {
        aid: CollabBridge(r, project="demo", agent_id=aid, keystore=ks, audit_log=audit, inbox_mode=mode)
        for aid in ("mgr", "orch", "dev-a", "dev-b")
    }


@pytest.mark.parametrize("mode", [INBOX_MODE_PAIR, INBOX_MODE_LEGACY])
def test_failed_local_write_is_redelivered_once_then_acked(tmp_path, monkeypatch, mode):
    _, b = _team(tmp_path, mode)
    dm_id = b["orch"].send_to_agent("dev-b", MessageType.TASK, "rel-1", TaskStatus.OPEN, data="direct task")
    b["dev-a"].send_to_stream(StreamName.DISCUSSION, MessageType.STATUS, "rel-1", TaskStatus.IN_PROGRESS,
                              data="shared update")
    out = tmp_path / "pt"

    real_write = sync._append_inbox_files
    monkeypatch.setattr(sync, "_append_inbox_files", Mock(side_effect=OSError("disk full")))
    with pytest.raises(OSError):
        sync.sync_once(b["dev-b"], out, streams=[StreamName.DISCUSSION])
    # Nothing acknowledged yet: no receipt for the direct task.
    assert not [r for r in b["orch"].get_receipts(dm_id) if "dev-b" in repr(r)]

    monkeypatch.setattr(sync, "_append_inbox_files", real_write)
    res = sync.sync_once(b["dev-b"], out, streams=[StreamName.DISCUSSION])
    assert res["pulled"] == 2
    text = (out / "dev-b_inbox.md").read_text(encoding="utf-8")
    assert text.count("direct task") == 1 and text.count("shared update") == 1
    assert [r for r in b["orch"].get_receipts(dm_id) if "dev-b" in repr(r)]

    # A third cycle delivers nothing new (no duplicates).
    assert sync.sync_once(b["dev-b"], out, streams=[StreamName.DISCUSSION])["pulled"] == 0
    assert (out / "dev-b_inbox.md").read_text(encoding="utf-8").count("direct task") == 1


def test_redelivery_does_not_reopen_replay_into_other_streams(tmp_path):
    """The redelivery allowance is bound to the original stream entry: copying the same signed
    envelope into a new entry is still dropped as a replay."""
    r, b = _team(tmp_path, INBOX_MODE_PAIR)
    b["orch"].send_to_agent("dev-b", MessageType.TASK, "rel-2", TaskStatus.OPEN, data="once only")
    first = b["dev-b"].read_inbox()
    assert [m.message.data for m in first] == ["once only"]
    key = "demo:agent:dev-b:from:orch"
    _, fields = r.xrange(key)[-1]
    r.xadd(key, {"envelope": fields[b"envelope"]})
    b["dev-b"].ack([m.stream_id for m in first], messages=first)
    assert b["dev-b"].read_inbox(include_pending=True) == []
