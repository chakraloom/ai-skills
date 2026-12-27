import json

import pytest

from agent_collab import wake
from agent_collab.cli import main


def entry(task="demo", flagged=False):
    record = {
        "flagged_injection": flagged,
        "message": {
            "task": task,
            "sender": "orch",
            "role": "orchestrator",
            "type": "task",
            "status": "open",
            "data": "Private message body: café",
        },
    }
    return (json.dumps(record, ensure_ascii=False) + "\r\n").encode()


def test_daemon_append_wakes_waiter_without_exposing_body(tmp_path, monkeypatch, capsys):
    path = tmp_path / "qa_inbox.jsonl"
    monkeypatch.setattr(wake.time, "sleep", lambda _: path.write_bytes(entry() + entry("second")))
    assert main(["wait-local", "--agent", "qa", "--out-dir", str(tmp_path)]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result == {
        "event": "message",
        "offset": len(entry()),
        "task": "demo",
        "sender": "orch",
        "type": "task",
    }
    assert wake.wait_local(tmp_path, "qa", result["offset"], 0)["task"] == "second"
    assert path.read_bytes() == entry() + entry("second")


def test_incomplete_record_timeout_and_truncation(tmp_path):
    (tmp_path / "qa_inbox.jsonl").write_bytes(entry()[:-1])
    assert wake.wait_local(tmp_path, "qa", 0, 0) == {"event": "timeout", "offset": 0}
    assert wake.wait_local(tmp_path, "qa", 9999, 0) == {"event": "reset", "offset": 0}


def test_flagged_entry_stops_without_advancing(tmp_path):
    (tmp_path / "qa_inbox.jsonl").write_bytes(entry(flagged=True))
    assert wake.wait_local(tmp_path, "qa", 0, 0) == {"event": "review", "offset": 0}


@pytest.mark.parametrize("timeout", [-1, float("inf"), float("nan")])
def test_invalid_wait(tmp_path, timeout):
    with pytest.raises(ValueError):
        wake.wait_local(tmp_path, "qa", 0, timeout)


def test_invalid_record_is_held_for_review(tmp_path):
    (tmp_path / "qa_inbox.jsonl").write_bytes(b'{"message":null}\n')
    assert wake.wait_local(tmp_path, "qa", 0, 0) == {"event": "review", "offset": 0}
