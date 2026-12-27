import asyncio
import json
from unittest.mock import AsyncMock, Mock

import pytest

from agent_collab import cli, codex_usage
from agent_collab.codex_usage import UsageUnavailable, usage_summary


def test_uses_tightest_codex_window_and_drops_extra_fields():
    result = {
        "rateLimitsByLimitId": {
            "codex": {"primary": {"usedPercent": 15}, "secondary": {"usedPercent": 90, "resetsAt": 200}},
            "unrelated": {"primary": {"usedPercent": 100}},
        },
        "unrelated_metadata": "not for output",
    }
    assert usage_summary(result, threshold=10, now=100) == {
        "provider": "codex",
        "remaining_percent": 10,
        "event": "low_quota",
    }


@pytest.mark.parametrize(("used", "expected"), [(0, 100), (100, 0), (89, 11)])
def test_single_window(used, expected):
    data = {"rateLimits": {"primary": {"usedPercent": used}}}
    output = usage_summary(data, threshold=10, now=1)
    assert output["remaining_percent"] == expected
    assert output["event"] == ("low_quota" if expected <= 10 else "above_threshold")


@pytest.mark.parametrize(
    "data",
    [
        {},
        {"rateLimits": {}},
        {"rateLimitsByLimitId": {"other": {}}},
        {"rateLimits": {"primary": {"usedPercent": True}}},
        {"rateLimits": {"primary": {"usedPercent": -1}}},
        {"rateLimits": {"primary": {"usedPercent": 101}}},
        {"rateLimits": {"primary": {"usedPercent": 98, "resetsAt": 1}}},
        {"rateLimits": {"limitId": "other", "primary": {"usedPercent": 80}}},
    ],
)
def test_no_estimate_from_missing_invalid_or_stale_data(data):
    with pytest.raises(UsageUnavailable):
        usage_summary(data, threshold=10, now=1)


def test_only_initialize_and_usage_requests_are_sent():
    async def check():
        reader = asyncio.StreamReader()
        streams = [
            {"id": 1, "result": {}},
            {"method": "notification"},
            {"id": 2, "result": {"rateLimits": {}}},
        ]
        for obj in streams:
            reader.feed_data(json.dumps(obj).encode() + b"\n")
        reader.feed_eof()
        writer = Mock(drain=AsyncMock())
        assert await codex_usage._exchange(reader, writer) == {"rateLimits": {}}
        methods = [json.loads(call.args[0])["method"] for call in writer.write.call_args_list]
        assert methods == ["initialize", "initialized", "account/rateLimits/read"]

    asyncio.run(check())


def test_unavailable_provider_reports_no_private_details(monkeypatch, capsys):
    monkeypatch.setattr(codex_usage, "read_usage", AsyncMock(side_effect=UsageUnavailable("private")))
    assert cli.main(["codex-usage"]) == 2
    captured = capsys.readouterr()
    assert json.loads(captured.out) == {"provider": "codex", "event": "unavailable"}
    assert not captured.err


def test_detected_quota_triggers_one_local_handoff(tmp_path, monkeypatch, capsys):
    import io

    from test_r4_sync_and_rollback import _setup_team

    _, _, _, team = _setup_team(tmp_path)
    sender = team["dev-a"]
    monkeypatch.setattr(cli, "_make_bridge", lambda _: sender)
    monkeypatch.setattr(
        codex_usage,
        "read_usage",
        AsyncMock(
            return_value={
                "provider": "codex",
                "event": "low_quota",
                "remaining_percent": 6,
            }
        ),
    )
    checkpoint = {
        "event_id": "window-one",
        "revision": "main",
        "decision": "Keep current layout",
        "last_check": "Unit tests passed",
        "next_step": "Review spacing",
        "pointer": "notes/demo.md",
    }
    for _ in range(2):
        monkeypatch.setattr(cli.sys, "stdin", io.StringIO(json.dumps(checkpoint)))
        assert (
            cli.main(
                ["quota-handoff", "--agent", "dev-a", "--task", "layout", "--to", "orch", "--detect-codex"]
            )
            == 0
        )
        assert json.loads(capsys.readouterr().out)["event"] == "handoff_sent"
    messages = team["orch"].read_inbox()
    assert len(messages) == 1
    assert json.loads(messages[0].message.data)["remaining_percent"] == 6


@pytest.mark.parametrize("unavailable", [False, True])
def test_no_board_connection_without_low_signal(monkeypatch, unavailable, capsys):
    import io

    bridge = Mock()
    monkeypatch.setattr(cli, "_make_bridge", bridge)
    probe = AsyncMock(return_value={"event": "above_threshold", "remaining_percent": 60})
    if unavailable:
        probe.side_effect = UsageUnavailable
    monkeypatch.setattr(codex_usage, "read_usage", probe)
    checkpoint = {
        "event_id": "one",
        "revision": "main",
        "decision": "Keep current layout",
        "last_check": "OK",
        "next_step": "Review",
        "pointer": "notes/demo.md",
        "remaining_percent": 0,
    }
    monkeypatch.setattr(cli.sys, "stdin", io.StringIO(json.dumps(checkpoint)))
    status = cli.main(
        ["quota-handoff", "--agent", "dev-a", "--task", "layout", "--to", "orch", "--detect-codex"]
    )
    assert status == (2 if unavailable else 0)
    event = json.loads(capsys.readouterr().out)["event"]
    assert event == ("unavailable" if unavailable else "above_threshold")
    bridge.assert_not_called()
