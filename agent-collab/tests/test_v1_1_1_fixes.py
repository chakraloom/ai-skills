"""v1.1.1 regressions found in review of v1.1.0 (Claude Code)."""
import json

import pytest
from test_r4_sync_and_rollback import _setup_team

from agent_collab import antigravity_usage as au
from agent_collab.bridge import LEAD_RECORD_TTL_SECONDS, SUMMARY_TTL_SECONDS, WATERMARK_TTL_SECONDS
from agent_collab.schema import MessageType, TaskStatus
from agent_collab.succession import Lead, _read, _topic, publish_record


def test_disabled_lead_cannot_be_rolled_back_while_record_lives(tmp_path):
    """Reader watermarks must outlive 90-day policy records, or an agent can re-SET a saved
    older envelope (re-enable a disabled lead) once the watermark expires."""
    _, board, _, team = _setup_team(tmp_path)
    orch = team["orch"]
    roles = orch.keystore.effective_roles("orch")
    topic = _topic("lead", "demo", "dev-a")
    dkey = f"demo:detail:{topic}:approval"

    publish_record(orch, Lead(team="demo", developer="dev-a", enabled=True), "dev-a")
    old_enabled = board.get(dkey)
    assert _read(orch, topic, Lead, roles).enabled is True
    publish_record(orch, Lead(team="demo", developer="dev-a", enabled=False), "dev-a")
    assert _read(orch, topic, Lead, roles).enabled is False

    record_ttl = board.ttl(dkey)
    reader_wm_ttls = [board.ttl(k) for k in board.keys("demo:seen:orch:wm:*")]
    assert record_ttl > SUMMARY_TTL_SECONDS
    assert reader_wm_ttls and min(reader_wm_ttls) >= record_ttl

    board.set(dkey, old_enabled, ex=record_ttl)  # attacker restores the saved older envelope
    got = _read(orch, topic, Lead, roles)
    assert got is None or got.enabled is False


def test_watermark_ttl_covers_every_allowed_record_lifetime():
    assert WATERMARK_TTL_SECONDS >= LEAD_RECORD_TTL_SECONDS >= SUMMARY_TTL_SECONDS


def test_long_lived_records_reserved_for_policy_approvals(tmp_path):
    _, _, _, team = _setup_team(tmp_path)
    with pytest.raises(ValueError, match="reserved"):
        team["dev-a"].send_to_agent(
            "orch", MessageType.STATUS, "t", TaskStatus.OPEN, data="x", detail_ttl_seconds=LEAD_RECORD_TTL_SECONDS
        )
    with pytest.raises(ValueError, match="detail_ttl_seconds"):
        team["orch"].send_to_agent(
            "dev-a", MessageType.APPROVAL, "t", TaskStatus.OPEN, data="x", detail_ttl_seconds=365 * 86400
        )
    team["orch"].send_to_agent(
        "dev-a", MessageType.APPROVAL, "t", TaskStatus.OPEN, data="x", detail_ttl_seconds=LEAD_RECORD_TTL_SECONDS
    )


@pytest.mark.parametrize(
    "address",
    ["https://example.com", "example.com:443", "http://10.0.0.5:8080", "https://127.0.0.1:1",
     "http://127.0.0.1.evil.test", "http://user:pw@127.0.0.1:1", "http://127.0.0.1:1/x"],
)
def test_csrf_token_never_sent_off_loopback(address):
    called = []
    assert au.probe_availability(ls_address=address, csrf_token="tok",
                                 opener=lambda req, timeout: called.append(req.full_url)) == "unknown"
    assert called == []


@pytest.mark.parametrize("address", ["127.0.0.1:4999", "localhost:4999", "http://[::1]:4999", "http://127.0.0.1:4999/"])
def test_loopback_addresses_are_allowed(address):
    seen = []

    def opener(req, timeout):
        seen.append(req.full_url)
        raise OSError("down")

    assert au.probe_availability(ls_address=address, csrf_token="tok", opener=opener) is False
    assert seen and seen[0].startswith("http://") and seen[0].endswith("/ListConversations")


def test_unknown_conversation_state_is_not_available():
    class Resp:
        status = 200

        def read(self):
            return json.dumps({"state": {"runState": "RUN_STATE_SOMETHING_ELSE"}}).encode()

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    assert au.probe_availability(ls_address="127.0.0.1:1", csrf_token="t", conversation_id="c",
                                 opener=lambda req, timeout: Resp()) == "unknown"
