"""Tests for v1.1 reliability fixes (F2, F3, F4, .count recovery) and antigravity_usage."""

from __future__ import annotations

import json
import subprocess
import urllib.error
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import Mock

import pytest
import redis
from test_r4_sync_and_rollback import _setup_team

from agent_collab import antigravity_usage, cli
from agent_collab.bridge import LEAD_RECORD_TTL_SECONDS, SUMMARY_TTL_SECONDS
from agent_collab.handoff import Checkpoint, handoff_if_low
from agent_collab.schema import MessageType, Role, TaskStatus
from agent_collab.succession import Availability, Lead, Order, publish_record, succeed
from agent_collab.sync import _process_outbox


def _checkpoint(event_id: str = "evt-v11", remaining: int = 12, next_step: str = "Resume work") -> Checkpoint:
    return Checkpoint(
        event_id=event_id,
        remaining_percent=remaining,
        decision="Keep clean API",
        revision="collab@v1.1",
        last_check="pytest passed",
        next_step=next_step,
        pointer="docs/LOCAL_WORKFLOWS.md",
    )


def _prepare_succession(tmp_path: Path):
    ks, fake, _, team = _setup_team(tmp_path)
    ks.delegate_role("orch", Role.MANAGER, granted_by="mgr", ttl_minutes=60)
    mgr = team["mgr"]
    orch = team["orch"]
    dev_a = team["dev-a"]
    dev_b = team["dev-b"]
    publish_record(mgr, Order(team="demo", orchestrator=["dev-a", "dev-b"], manager=["dev-a"]), "orch")
    publish_record(mgr, Lead(team="demo", developer="dev-a", enabled=True), "dev-a")
    publish_record(mgr, Lead(team="demo", developer="dev-b", enabled=True), "dev-b")
    now_iso = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    for dev in (dev_a, dev_b):
        publish_record(
            dev,
            Availability(
                team="demo",
                office="orchestrator",
                task="sample",
                event_id="evt-f2",
                holder="orch",
                accepted=True,
                available=True,
                remaining_percent=75,
                observed_at=now_iso,
            ),
            "orch",
        )
    return fake, mgr, orch, dev_a, dev_b


# ---------------------------------------------------------------------------
# F2: safe retry on delivery_unconfirmed (same recipient only)
# ---------------------------------------------------------------------------

def test_f2_succeed_retry_unconfirmed_only_stored_recipient(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _, _, orch, dev_a, _ = _prepare_succession(tmp_path)
    cp = _checkpoint(event_id="evt-f2", remaining=10)
    orig_send = orch.send_to_agent
    calls: list[tuple[str, str | None]] = []

    def fail_once(**kwargs):
        calls.append((kwargs["recipient"], kwargs.get("msg_id")))
        if len(calls) == 1:
            raise redis.exceptions.ConnectionError("transient blip")
        return orig_send(**kwargs)

    monkeypatch.setattr(orch, "send_to_agent", fail_once)

    first = succeed(orch, tmp_path / "state", "demo", "orchestrator", "sample", cp)
    assert first["event"] == "saved_stop"
    assert first["reason"] == "delivery_unconfirmed"
    assert first["recipient"] == "dev-a"

    # Without flag, stored result is returned unchanged without re-sending.
    cached = succeed(orch, tmp_path / "state", "demo", "orchestrator", "sample", cp)
    assert cached["reason"] == "delivery_unconfirmed"
    assert len(calls) == 1

    # With retry_unconfirmed=True, retries ONLY dev-a with the exact same msg_id.
    retried = succeed(orch, tmp_path / "state", "demo", "orchestrator", "sample", cp, retry_unconfirmed=True)
    assert retried["event"] == "handoff_sent"
    assert retried["recipient"] == "dev-a"
    assert retried["authority_changed"] is False
    assert len(calls) == 2
    assert calls[0][0] == calls[1][0] == "dev-a"
    assert calls[0][1] == calls[1][1]
    assert [m.message.task for m in dev_a.read_inbox() if m.message.task == "sample"] == ["sample"]


# ---------------------------------------------------------------------------
# F3: 90-day TTL for Order/Lead; 7-day default for Availability
# ---------------------------------------------------------------------------

def test_f3_lead_policy_records_use_longer_ttl(tmp_path: Path) -> None:
    fake, mgr, _, dev_a, _ = _prepare_succession(tmp_path)
    # Inspect TTLs recorded on Redis detail keys.
    # Availability (status) keys should remain at 7-day SUMMARY_TTL_SECONDS; Order/Lead at 90 days.
    ttls = [fake.ttl(k) for k in fake.keys("*:detail:*")]
    assert ttls
    assert any(t > SUMMARY_TTL_SECONDS and t <= LEAD_RECORD_TTL_SECONDS for t in ttls)
    assert any(0 < t <= SUMMARY_TTL_SECONDS for t in ttls)

    # Confirm direct send_to_agent validation rejects out-of-bounds TTL.
    with pytest.raises(ValueError, match="detail_ttl_seconds"):
        mgr.send_to_agent(
            recipient="dev-a",
            msg_type=MessageType.STATUS,
            task="ttl-bad",
            status=TaskStatus.OPEN,
            detail_ttl_seconds=10,
        )


# ---------------------------------------------------------------------------
# F4: reject reused event_id for a different checkpoint locally
# ---------------------------------------------------------------------------

def test_f4_handoff_rejects_modified_checkpoint_with_same_event_id(tmp_path: Path) -> None:
    _, _, _, team = _setup_team(tmp_path)
    dev_a = team["dev-a"]
    cp1 = _checkpoint(event_id="evt-f4", remaining=8, next_step="Step one")
    cp2 = _checkpoint(event_id="evt-f4", remaining=5, next_step="Step two changed")

    first = handoff_if_low(dev_a, "orch", "sample", cp1, 10)
    assert first["event"] == "handoff_sent"

    # Retrying identical checkpoint with same event_id succeeds.
    retry = handoff_if_low(dev_a, "orch", "sample", cp1, 10)
    assert retry["event"] == "handoff_sent"

    # Reusing same event_id with a changed checkpoint fails locally before sending.
    with pytest.raises(ValueError, match="different checkpoint"):
        handoff_if_low(dev_a, "orch", "sample", cp2, 10)


# ---------------------------------------------------------------------------
# Batch .count checkpoint self-healing
# ---------------------------------------------------------------------------

def test_sync_recovers_corrupt_and_orphan_count_files(tmp_path: Path) -> None:
    orphan = tmp_path / "qa_outbox.99999.1.count"
    orphan.write_text("5", encoding="ascii")

    proc = tmp_path / "qa_outbox.99999.2.processing"
    proc.write_text(
        json.dumps({"to": "orch", "type": "status", "task": "heal-1", "status": "in_progress"}) + "\n",
        encoding="utf-8",
    )
    corrupt = proc.with_suffix(".count")
    corrupt.write_text("not-an-integer", encoding="ascii")

    bridge = Mock(agent_id="qa")
    bridge.send_to_agent.return_value = "10-0"

    pushed = _process_outbox(bridge, tmp_path)
    assert pushed == 1
    assert not orphan.exists()
    assert not corrupt.exists()
    assert not proc.exists()
    errors = (tmp_path / "qa_outbox_errors.jsonl").read_text(encoding="utf-8")
    assert "recovered_corrupt_outbox_count" in errors


# ---------------------------------------------------------------------------
# antigravity_usage adapter + CLI integration
# ---------------------------------------------------------------------------

def test_antigravity_usage_parse_tiers() -> None:
    ok = antigravity_usage.parse_agy_usage(
        {
            "plan": "Google AI Pro",
            "buckets": [
                {"name": "5h", "remainingFraction": 0.429, "resetTime": "2026-12-20T16:00:00Z"},
                {"name": "weekly", "remainingPercent": 88},
            ],
        },
        threshold=10,
    )
    assert ok["provider"] == "antigravity"
    assert ok["remaining_percent"] == 42
    assert ok["pool_name"] == "5h"
    assert ok["event"] == "above_threshold"

    low = antigravity_usage.parse_agy_usage({"plan": "Pro", "remainingPercent": 8.9}, threshold=10)
    assert low["remaining_percent"] == 8
    assert low["event"] == "low_quota"

    with pytest.raises(antigravity_usage.UsageUnavailable):
        antigravity_usage.parse_agy_usage({"plan": "Google Workspace Team Standard", "summary": "shared pool"})

    with pytest.raises(antigravity_usage.UsageUnavailable):
        antigravity_usage.parse_agy_usage({"billingMode": "gemini_api_key"})


def test_antigravity_probe_availability_and_no_secret_leak(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ANTIGRAVITY_LS_ADDRESS", raising=False)
    monkeypatch.delenv("ANTIGRAVITY_CSRF_TOKEN", raising=False)
    assert antigravity_usage.probe_availability() == "unknown"

    class _Resp:
        status = 200
        def read(self) -> bytes:
            return json.dumps({"state": {"runState": "RUN_STATE_IDLE"}, "transcript": "ignore"}).encode()
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return None

    assert antigravity_usage.probe_availability(
        ls_address="127.0.0.1:49999",
        csrf_token="FAKE_TOKEN",
        conversation_id="conv-1",
        opener=lambda req, timeout=3.0: _Resp(),
    ) is True

    def _down(req, timeout=3.0):
        raise urllib.error.URLError("down")

    assert antigravity_usage.probe_availability(
        ls_address="127.0.0.1:49999",
        csrf_token="FAKE_TOKEN",
        opener=_down,
    ) is False


def test_cli_antigravity_usage_missing_and_conflict(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.delenv("AGY_CLI_BIN", raising=False)
    monkeypatch.setattr("shutil.which", lambda _: None)
    assert cli.main(["antigravity-usage", "--threshold", "10"]) == 2
    assert json.loads(capsys.readouterr().out)["event"] == "unavailable"

    # Mutually exclusive flags.
    assert cli.main([
        "quota-handoff", "--agent", "dev-a", "--task", "t", "--to", "orch",
        "--detect-codex", "--detect-antigravity",
    ]) == 2
    capsys.readouterr()

    # Success with mocked agy subprocess.
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *a, **kw: subprocess.CompletedProcess(
            a[0], 0, stdout=json.dumps({"plan": "AI Pro", "remainingPercent": 64}), stderr=""
        ),
    )
    assert cli.main(["antigravity-usage", "--threshold", "10", "--agy-bin", "fake-agy"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["remaining_percent"] == 64
    assert out["event"] == "above_threshold"
