"""Leadership selection with signed messages on the in-memory test board."""

import json
import sqlite3
from datetime import UTC, datetime, timedelta

import pytest
from test_r4_sync_and_rollback import _setup_team

from agent_collab.handoff import Checkpoint
from agent_collab.schema import Role
from agent_collab.succession import Availability, Lead, Order, publish_record, succeed


@pytest.fixture
def team(tmp_path):
    return _setup_team(tmp_path)[3]


def checkpoint():
    return Checkpoint(
        event_id="round1",
        remaining_percent=20,
        decision="Keep the queue",
        revision="demo",
        last_check="Unit tests passed",
        next_step="Check delivery",
        pointer="notes/queue.md",
    )


def configure(team, *, exclude=(), office="orchestrator", order=("dev-a", "dev-b")):
    record = Order(team="demo", orchestrator=list(order), manager=["dev-b", "dev-a"], excluded=list(exclude))
    publish_record(team["mgr"], record, "orch")
    for agent in order:
        publish_record(team["orch"], Lead(team="demo", developer=agent, enabled=True), agent)


def signal(actors, name, age=0, **overrides):
    data = {
        "team": "demo",
        "holder": "orch",
        "task": "queue",
        "event_id": "round1",
        "office": "orchestrator",
        "accepted": True,
        "available": True,
        "remaining_percent": 21,
        "observed_at": (datetime.now(UTC) - timedelta(seconds=age)).isoformat(),
    }
    data.update(overrides)
    publish_record(actors[name], Availability(**data), data["holder"])


def run(team, tmp_path):
    return succeed(team["orch"], tmp_path, "demo", "orchestrator", "queue", checkpoint())


@pytest.mark.parametrize(
    "bad",
    [
        {"accepted": False},
        {"available": False},
        {"remaining_percent": 20},
        {"remaining_percent": None},
        {"age": 301},
        {"age": -60},
        {"event_id": "older"},
        {"team": "different"},
        {"task": "unrelated"},
        {"office": "manager"},
    ],
)
def test_skip_ineligible_first_lead(team, tmp_path, bad):
    configure(team)
    signal(team, "dev-a", **bad)
    signal(team, "dev-b")
    assert run(team, tmp_path)["recipient"] == "dev-b"


def test_manager_list_and_lease_authority_stay_separate(team, tmp_path):
    configure(team)
    for name in ("dev-a", "dev-b"):
        signal(team, name, holder="mgr", office="manager")
    result = succeed(team["mgr"], tmp_path, "demo", "manager", "queue", checkpoint())
    assert result["recipient"] == "dev-b"
    assert result["authority_changed"] is False
    assert team["mgr"].keystore.effective_roles("dev-b") == {Role.DEVELOPER}


def test_no_policy_means_save_and_stop(team, tmp_path):
    result = run(team, tmp_path)
    assert result["event"] == "saved_stop"
    assert run(team, tmp_path) == result
    db = sqlite3.connect(tmp_path / "lead-checkpoints/events.sqlite3")
    try:
        assert json.loads(db.execute("SELECT body FROM events").fetchone()[0])["revision"] == "demo"
    finally:
        db.close()
    assert team["dev-a"].read_inbox() == []


def test_order_wins_over_response_arrival_and_retry(team, tmp_path):
    configure(team)
    signal(team, "dev-b")
    signal(team, "dev-a")
    result = run(team, tmp_path)
    assert result["recipient"] == "dev-a"
    assert run(team, tmp_path) == result
    assert len([m for m in team["dev-a"].read_inbox() if m.message.task == "queue"]) == 1


def test_exclusion_and_withdrawn_lead_block_assignment(team, tmp_path):
    configure(team, exclude=["dev-a"])
    for name in ("dev-a", "dev-b"):
        signal(team, name)
    publish_record(team["mgr"], Lead(team="demo", developer="dev-b", enabled=False), "dev-b")
    assert run(team, tmp_path)["event"] == "saved_stop"


def test_only_manager_sets_order_and_only_supervisors_register_leads(team):
    with pytest.raises(PermissionError):
        publish_record(team["orch"], Order(team="demo", manager=[], orchestrator=[]), "mgr")
    with pytest.raises(PermissionError):
        publish_record(team["dev-a"], Lead(team="demo", developer="dev-b", enabled=True), "dev-b")


def test_unconfirmed_delivery_never_cascades(team, tmp_path, monkeypatch):
    configure(team)
    for name in ("dev-a", "dev-b"):
        signal(team, name)
    sent = []

    def fail(**kwargs):
        sent.append(kwargs["recipient"])
        raise TimeoutError

    monkeypatch.setattr(team["orch"], "send_to_agent", fail)
    result = run(team, tmp_path)
    assert result["reason"] == "delivery_unconfirmed"
    assert result == run(team, tmp_path)
    assert sent == ["dev-a"]


def test_work_notice_identifies_team_office_and_event(team, tmp_path):
    configure(team)
    signal(team, "dev-a")
    assert run(team, tmp_path)["recipient"] == "dev-a"
    (handoff,) = [m.message for m in team["dev-a"].read_inbox() if m.message.task == "queue"]
    assert json.loads(handoff.data)["succession"] == {
        "team": "demo",
        "office": "orchestrator",
        "event_id": "round1",
    }


def test_cli_with_real_messages_and_simulated_usage(team, tmp_path, monkeypatch, capsys):
    import io
    from unittest.mock import AsyncMock

    from agent_collab import cli, codex_usage

    def invoke(actor, command, args, payload, expected=0):
        monkeypatch.setattr(cli, "_make_bridge", lambda _: team[actor])
        monkeypatch.setattr(cli.sys, "stdin", io.StringIO(json.dumps(payload)))
        assert cli.main(["--home", str(tmp_path), command, "--agent", actor, *args]) == expected
        return json.loads(capsys.readouterr().out)

    invoke("mgr", "lead-order", ["--to", "orch"], {"team": "demo", "orchestrator": ["dev-a"], "manager": []})
    invoke(
        "orch", "lead-register", ["--to", "dev-a"], {"team": "demo", "developer": "dev-a", "enabled": True}
    )
    invoke(
        "dev-a",
        "lead-accept",
        ["--to", "orch"],
        {
            "team": "demo",
            "office": "orchestrator",
            "task": "queue",
            "holder": "orch",
            "event_id": "round1",
            "accepted": True,
            "available": True,
            "remaining_percent": 21,
            "observed_at": datetime.now(UTC).isoformat(),
        },
    )
    monkeypatch.setattr(
        codex_usage, "read_usage", AsyncMock(return_value={"event": "low_quota", "remaining_percent": 20})
    )
    result = invoke(
        "orch",
        "lead-succeed",
        ["--team", "demo", "--office", "orchestrator", "--task", "queue", "--detect-codex"],
        checkpoint().model_dump(exclude={"remaining_percent"}),
    )
    assert result["event"] == "handoff_sent"
    assert result["recipient"] == "dev-a"


def test_never_route_to_non_lead(team, tmp_path):
    publish_record(team["mgr"], Order(team="demo", manager=[], orchestrator=["dev-a"]), "orch")
    signal(team, "dev-a")
    assert run(team, tmp_path)["reason"] == "no_eligible_lead"


def test_no_second_send_when_checkpoint_changes(team, tmp_path):
    configure(team)
    signal(team, "dev-a")
    run(team, tmp_path)
    with pytest.raises(ValueError, match="already used"):
        succeed(
            team["orch"],
            tmp_path,
            "demo",
            "orchestrator",
            "queue",
            checkpoint().model_copy(update={"decision": "changed"}),
        )
