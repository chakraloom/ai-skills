"""Local-only CLI tests. No provider account, real hook payload or live board."""

import io
import json
import time
from unittest.mock import Mock

import pytest

from agent_collab import antigravity_usage as agy
from agent_collab import cli

HANDOFF = ["quota-handoff", "--agent", "dev", "--task", "work", "--to", "lead"]
SUCCESSION = [
    "lead-succeed",
    "--agent",
    "lead",
    "--task",
    "work",
    "--team",
    "app",
    "--office",
    "manager",
]


@pytest.fixture
def run(tmp_path, monkeypatch):
    def invoke(args, data=None):
        monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(data)))
        return cli.main(["--home", str(tmp_path), *args])

    return invoke


def record(run, used):
    data = {
        "rate_limits": {
            "five_hour": {"used_percentage": used, "resets_at": time.time() + 600}
        },
        "session": "ignored",
    }
    assert run(["claude-usage", "--record", "statusline"], data) == 0


def test_claude_cli_minimal_snapshot(run, capsys, tmp_path):
    assert run(["claude-usage"]) == 2
    assert json.loads(capsys.readouterr().out)["event"] == "unavailable"
    record(run, 85)
    assert run(["claude-usage", "--threshold", "15"]) == 0
    assert json.loads(capsys.readouterr().out)["event"] == "low_quota"
    assert run(["claude-usage", "--threshold", "101"]) == 2
    record(run, "ignored")
    assert "ignored" not in (tmp_path / "claude-usage.json").read_text()
    assert run(["claude-usage"]) == 2


@pytest.mark.parametrize("args", [HANDOFF, SUCCESSION])
@pytest.mark.parametrize("provider", ["codex", "antigravity"])
def test_provider_exclusion(run, args, provider, capsys):
    assert run([*args, "--detect-claude", "--detect-" + provider]) == 2
    assert "Choose only one" in capsys.readouterr().err


@pytest.mark.parametrize("args", [HANDOFF, SUCCESSION])
def test_missing_and_sufficient_do_not_contact_board(run, args, monkeypatch):
    monkeypatch.setattr(cli, "_make_bridge", Mock(side_effect=AssertionError))
    assert run([*args, "--detect-claude"]) == 2
    record(run, 79)
    assert run([*args, "--detect-claude"]) == 0


@pytest.mark.parametrize(
    "args,used,expected", [(HANDOFF, 90, 10), (SUCCESSION, 80, 20), (HANDOFF, 10, 0)]
)
def test_detection_replaces_checkpoint(run, args, used, expected, monkeypatch):
    bridge = Mock()
    bridge.keystore.effective_roles.return_value = set()
    monkeypatch.setattr(cli, "_make_bridge", lambda _: bridge)
    handler = Mock(return_value={"event": "sent"})
    monkeypatch.setattr("agent_collab.handoff.handoff_if_low", handler)
    monkeypatch.setattr("agent_collab.succession.succeed", handler)
    record(run, used)
    if expected == 0:
        assert (
            run(["claude-usage", "--record", "stop-failure"], {"error": "rate_limit"})
            == 0
        )
    checkpoint = {
        "event_id": "sample",
        "remaining_percent": 99,
        "decision": "ok",
        "revision": "abc",
        "last_check": "green",
        "next_step": "review",
        "pointer": "example.py",
    }
    assert run([*args, "--detect-claude"], checkpoint) == 0
    assert (
        handler.call_args.args[3 if args == HANDOFF else 5].remaining_percent
        == expected
    )


@pytest.mark.parametrize(
    "field,value",
    [
        ("remainingFraction", 1.5),
        ("usedPercent", -1),
        ("remainingPercent", True),
        ("remaining_percent", 101),
        ("remainingFraction", float("nan")),
        ("used_percent", "80"),
        ("remainingPercent", 10**400),
    ],
)
def test_invalid_agy_does_not_become_a_valid_reading(field, value):
    with pytest.raises(agy.UsageUnavailable):
        agy.parse_agy_usage({"plan": "Pro", field: value})


def test_synthetic_agy_pool_variants():
    data = {
        "plan": "Pro",
        "pools": {"one": {"remaining_fraction": 0.25}, "two": {"used_percent": 91.5}},
    }
    assert agy.parse_agy_usage(json.dumps(data))["remaining_percent"] == 8
    assert agy.parse_agy_usage(data, model_pool="ONE")["remaining_percent"] == 25
    with pytest.raises(agy.UsageUnavailable):
        agy.parse_agy_usage(data, model_pool="absent")
