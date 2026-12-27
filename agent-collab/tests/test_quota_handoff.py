import io
import json
from unittest.mock import Mock

import pytest
from pydantic import ValidationError
from test_r4_sync_and_rollback import _setup_team

from agent_collab import cli
from agent_collab.handoff import Checkpoint, handoff_if_low
from agent_collab.schema import MessageType


def record(**updates):
    return dict(
        {
            "event_id": "window-1",
            "remaining_percent": 10,
            "revision": "main",
            "decision": "Keep the current design",
            "last_check": "Unit tests passed",
            "next_step": "Review layout",
            "pointer": "notes/layout.md",
        },
        **updates,
    )


def test_handoff_retries_deliver_one_checkpoint(tmp_path):
    _, _, _, team = _setup_team(tmp_path)
    for _ in range(2):
        result = handoff_if_low(team["dev-a"], "orch", "layout", Checkpoint(**record()), 10)
        assert result["event"] == "handoff_sent"
    received = team["orch"].read_inbox()
    assert len(received) == 1
    msg = received[0].message
    assert msg.type == MessageType.HANDOFF
    assert msg.pointer == "notes/layout.md"
    assert json.loads(msg.data)["next_step"] == "Review layout"


def test_quota_recovered_is_noop():
    bridge = Mock(agent_id="qa")
    assert handoff_if_low(bridge, "orch", "test", Checkpoint(**record()), 9)["event"] == "above_threshold"
    bridge.send_to_agent.assert_not_called()


@pytest.mark.parametrize(
    "bad",
    [{"remaining_percent": -1}, {"remaining_percent": True}, {"next_step": " "}, {"extra": "unrequested"}],
)
def test_invalid_checkpoint(bad):
    with pytest.raises(ValidationError):
        Checkpoint(**record(**bad))


def test_cli_rejects_invalid_input_without_echo(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "_make_bridge", lambda *a, **kw: Mock())
    monkeypatch.setattr(cli.sys, "stdin", io.StringIO('{"unexpected":"private text"}'))
    rc = cli.main(
        ["--home", str(tmp_path), "quota-handoff", "--agent", "dev-a", "--task", "test", "--to", "orch"]
    )
    assert rc == 2
    assert "private text" not in capsys.readouterr().err
