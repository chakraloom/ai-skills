"""Isolated fixtures for the Claude Code quota adapter (shapes from the documented
status line JSON and StopFailure hook input). No live Claude Code session is used."""

import json

import pytest

from agent_collab.claude_usage import (
    UsageUnavailable,
    read_usage,
    record_statusline,
    record_stop_failure,
    usage_summary,
)

NOW = 1_800_000_000


def statusline(rate_limits=None, **extra):
    data = {
        "cwd": "/private/project",
        "session_id": "abc123",
        "transcript_path": "/home/u/.claude/projects/x.jsonl",
        "model": {"id": "claude-opus-5-5", "display_name": "Opus"},
        "cost": {"total_cost_usd": 1.23},
        **extra,
    }
    if rate_limits is not None:
        data["rate_limits"] = rate_limits
    return json.dumps(data)


def win(used, reset_in=3600):
    return {"used_percentage": used, "resets_at": NOW + reset_in}


def test_lowest_remaining_window_wins_and_rounds_down(tmp_path):
    path = tmp_path / "claude_usage.json"
    record_statusline(statusline({"five_hour": win(42.4), "seven_day": win(79.6, 86400)}), path, NOW)
    assert read_usage(path, threshold=20, now=NOW + 10) == {
        "provider": "claude-code", "remaining_percent": 20, "available": True, "event": "low_quota",
    }


def test_snapshot_keeps_only_quota_fields(tmp_path):
    path = tmp_path / "claude_usage.json"
    record_statusline(statusline({"five_hour": win(10)}), path, NOW)
    text = path.read_text(encoding="utf-8")
    for private in ("/private/project", "abc123", "transcript", "claude-opus", "total_cost"):
        assert private not in text


@pytest.mark.parametrize("limits", [None, {}, {"five_hour": None}])
def test_absent_rate_limits_is_unavailable(tmp_path, limits):
    """API-key users, first turn of a session, or no subscription."""
    path = tmp_path / "u.json"
    record_statusline(statusline(limits), path, NOW)
    with pytest.raises(UsageUnavailable):
        read_usage(path, threshold=20, now=NOW)


def test_single_window_and_gateway_spend_limit(tmp_path):
    path = tmp_path / "u.json"
    record_statusline(statusline({"seven_day": win(50, 9000), "spend_limit": win(91, 9000)}), path, NOW)
    assert read_usage(path, threshold=20, now=NOW)["remaining_percent"] == 9


def test_expired_window_is_ignored_and_all_expired_is_unavailable(tmp_path):
    path = tmp_path / "u.json"
    record_statusline(statusline({"five_hour": win(99, 60), "seven_day": win(30, 86400)}), path, NOW)
    assert read_usage(path, threshold=20, now=NOW + 120)["remaining_percent"] == 70
    record_statusline(statusline({"five_hour": win(99, 60)}), path, NOW)
    with pytest.raises(UsageUnavailable):
        read_usage(path, threshold=20, now=NOW + 120)


@pytest.mark.parametrize("age", [301, -5])
def test_stale_or_future_snapshot_is_unavailable(tmp_path, age):
    path = tmp_path / "u.json"
    record_statusline(statusline({"five_hour": win(10)}), path, NOW)
    with pytest.raises(UsageUnavailable):
        read_usage(path, threshold=20, now=NOW + age)


@pytest.mark.parametrize("used", [True, "50", -1, 100.5, float("nan"), None])
def test_malformed_percentage_is_unavailable(used):
    snap = {"observed_at": NOW, "windows": {"five_hour": {"used_percentage": used, "resets_at": NOW + 60}}}
    with pytest.raises(UsageUnavailable):
        usage_summary(snap, threshold=20, now=NOW)


def test_rate_limit_stop_failure_marks_unavailable_until_next_reading(tmp_path):
    path = tmp_path / "u.json"
    record_statusline(statusline({"five_hour": win(60)}), path, NOW)
    record_stop_failure(json.dumps({"hook_event_name": "StopFailure", "error": "server_error"}), path, NOW + 1)
    assert read_usage(path, threshold=20, now=NOW + 2)["available"] is True
    record_stop_failure(json.dumps({"hook_event_name": "StopFailure", "error": "rate_limit",
                                    "error_details": "429 Too Many Requests"}), path, NOW + 3)
    result = read_usage(path, threshold=20, now=NOW + 4)
    assert result == {"provider": "claude-code", "remaining_percent": 0, "available": False, "event": "rate_limited"}
    assert "429" not in path.read_text(encoding="utf-8")
    record_statusline(statusline({"five_hour": win(5, 18000)}), path, NOW + 10)  # after reset
    assert read_usage(path, threshold=20, now=NOW + 11)["remaining_percent"] == 95


def test_exactly_twenty_percent_is_not_eligible_for_succession(tmp_path):
    """Owner policy: a candidate needs remaining quota strictly above 20%."""
    path = tmp_path / "u.json"
    record_statusline(statusline({"five_hour": win(80)}), path, NOW)
    assert read_usage(path, threshold=20, now=NOW)["event"] == "low_quota"
    record_statusline(statusline({"five_hour": win(79)}), path, NOW)
    assert read_usage(path, threshold=20, now=NOW)["event"] == "above_threshold"


def test_garbage_input_never_raises_from_hooks(tmp_path):
    path = tmp_path / "u.json"
    record_statusline("not json", path, NOW)
    record_stop_failure("[1,2]", path, NOW)
    assert not path.exists()
