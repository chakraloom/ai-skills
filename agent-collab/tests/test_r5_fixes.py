"""Round 5 regression tests: E5 (future-dated watermark) and R7 (incomplete lock file).

Written by Codex (QA) as the spec; fixes implemented by Claude Code.
"""
import json
import os
import time

import pytest

from agent_collab import sync as sync_mod
from agent_collab.schema import MessageType, TaskStatus
from test_r4_sync_and_rollback import _setup_team


def test_e5_clock_skew_does_not_hide_next_update(tmp_path, monkeypatch):
    from datetime import datetime, timedelta, timezone
    from agent_collab import crypto

    _, _, _, team = _setup_team(tmp_path)
    reader = team["dev-b"]
    task = "clock-skew"
    future = (datetime.now(timezone.utc) + timedelta(minutes=2)).isoformat()
    with monkeypatch.context() as clock:
        clock.setattr(crypto, "utc_now_iso", lambda: future)
        team["dev-a"].send_to_agent(
            recipient="dev-b", msg_type=MessageType.STATUS, task=task,
            status=TaskStatus.BLOCKED, data="Waiting for input.",
        )
    assert reader.read_inbox()
    assert reader.get_summary(task) is not None
    assert reader.get_detail(task) is not None

    team["orch"].send_to_agent(
        recipient="dev-b", msg_type=MessageType.TASK, task=task,
        status=TaskStatus.OPEN, data="Proceed with review.",
    )
    summary = reader.get_summary(task)
    detail = reader.get_detail(task)
    observed = (summary, detail.message.sender if detail else None)
    assert summary and "Proceed with review." in summary and observed[1] == "orch", observed


@pytest.mark.parametrize("contents", ["", "{", "{}", "null"])
def test_r7_incomplete_lock_respected_then_reclaimed(tmp_path, contents):
    lock = tmp_path / ".dev-a_sync.lock"
    lock.write_text(contents, encoding="utf-8")
    assert sync_mod._acquire_agent_lock(tmp_path, "dev-a") is None
    assert lock.read_text(encoding="utf-8") == contents

    old = time.time() - 3600
    os.utime(lock, (old, old))
    assert sync_mod._acquire_agent_lock(tmp_path, "dev-a") == lock
    assert json.loads(lock.read_text(encoding="utf-8"))["pid"] == os.getpid()
    assert sync_mod._acquire_agent_lock(tmp_path, "dev-a") is None




def test_n7_superseded_future_summary_cannot_be_restored(tmp_path, monkeypatch):
    """N7: after a genuine update, re-SETting the summary key to an earlier future-dated
    envelope (still inside the skew window) must not bring it back."""
    from datetime import datetime, timedelta, timezone
    from agent_collab import crypto

    _, _, _, team = _setup_team(tmp_path)
    reader = team["dev-b"]
    task = "rollback-future"
    future = (datetime.now(timezone.utc) + timedelta(minutes=4)).isoformat()
    with monkeypatch.context() as clock:
        clock.setattr(crypto, "utc_now_iso", lambda: future)
        team["dev-a"].send_to_agent(
            recipient="dev-b", msg_type=MessageType.STATUS, task=task,
            status=TaskStatus.DONE, data="Future-dated done.",
        )
    reader.read_inbox()
    skey = f"{reader.project}:summary:{task}"
    stale = reader.client.get(skey)
    assert "Future-dated done." in (reader.get_summary(task) or "")

    team["orch"].send_to_agent(
        recipient="dev-b", msg_type=MessageType.TASK, task=task,
        status=TaskStatus.BLOCKED, data="Genuine newer update.",
    )
    assert "Genuine newer update." in (reader.get_summary(task) or "")

    reader.client.set(skey, stale)
    assert reader.get_summary(task) is None