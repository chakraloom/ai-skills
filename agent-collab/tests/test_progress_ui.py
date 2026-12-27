"""Renderer contract checks. All records are synthetic and local."""

from copy import deepcopy
from html import escape
from html.parser import HTMLParser

import pytest

from agent_collab.progress_ui import render_progress_html


class Page(HTMLParser):
    def __init__(self, page: str):
        super().__init__()
        self.tags = []
        self.feed(page)
        self.close()

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))


@pytest.fixture
def snapshot():
    stamp = "2026-12-20T10:20:30.000000+00:00"
    return {
        "schema_version": 1,
        "project": "catalogue",
        "generated_at": stamp,
        "summary": {"total_tasks": 2, "done": 1, "in_progress": 1, "active_agents": 3, "active_claims": 1},
        "agents": [
            {"agent_id": "owner", "role": "manager", "vendor": "human", "attached": False},
            {"agent_id": "planner", "role": "orchestrator", "vendor": "demo", "attached": True},
            {
                "agent_id": "worker",
                "role": "developer",
                "vendor": "codex",
                "attached": True,
                "current_task": "filters",
                "current_status": "in_progress",
                "last_seen": stamp,
                "last_summary": "Checking search",
                "active_claims": 1,
            },
            {"agent_id": "unrelated", "role": "developer", "attached": False},
        ],
        "tasks": [
            {
                "task_id": "filters",
                "status": "in_progress",
                "owner": "worker",
                "participants": ["planner"],
                "summary": "Filter by format",
                "pointer": "docs/filter.md",
                "updated_at": stamp,
                "receipts": {
                    "expected": 2,
                    "acked": 1,
                    "pending": 1,
                    "pending_for": ["worker"],
                    "acked_by": ["planner"],
                },
            },
            {
                "task_id": "layout",
                "status": "done",
                "owner": "planner",
                "receipts": {"expected": 2, "acked": 2},
            },
        ],
        "claims": [{"agent_id": "worker", "task": "filters", "path": "src/search.py", "expires_at": stamp}],
        "events": [
            {
                "ts": stamp,
                "event": "assigned",
                "agent": "planner",
                "task": "filters",
                "type": "task",
                "status": "open",
                "summary": "Review mobile layout",
            }
        ],
    }


def test_empty():
    page = render_progress_html({"project": "demo"})
    for label in ("No attached agents", "No tasks yet", "No active claims", "No activity yet", "0 of 0"):
        assert label in page
    assert 'data-refresh="5"' in page
    assert "—" in render_progress_html({})


def test_session_details_and_filters(snapshot):
    original = deepcopy(snapshot)
    page = render_progress_html(snapshot, refresh_seconds=15)
    assert snapshot == original
    for text in (
        "catalogue",
        "2026-12-20 10:20:30 UTC",
        "Manager",
        "Orchestrator",
        "Developer",
        "Checking search",
        "src/search.py",
        "Filter by format",
        "docs/filter.md",
        "50%",
        "Review mobile layout",
        "1/2 acked",
        "2/2 acked",
        "1 pending · worker",
        "Acked by planner",
        'data-refresh="15"',
        'id="toggle"',
        'id="agent"',
        'id="status"',
    ):
        assert text in page
    assert "unrelated" not in page
    assert page.count("<article>") == 3
    rows = [attrs for tag, attrs in Page(page).tags if tag == "tr" and "data-agents" in attrs]
    assert rows[0]["data-agents"] == '["planner", "worker"]'
    assert rows[0]["data-status"] == "in_progress"
    assert "Agent-Collab Skill Guide" in page
    assert 'id="search"' in page and 'id="now"' in page
    assert "@keyframes orbPulse" in page


def test_meta_csp_uses_public_script_sha256_not_unsafe_inline(snapshot):
    import base64
    import hashlib
    from agent_collab.progress_ui import PROGRESS_UI_SCRIPT, SCRIPT_SHA256

    expected = "sha256-" + base64.b64encode(hashlib.sha256(PROGRESS_UI_SCRIPT.encode("utf-8")).digest()).decode("ascii")
    assert SCRIPT_SHA256 == expected
    page = render_progress_html(snapshot)
    assert f"script-src '{SCRIPT_SHA256}'" in page
    assert "script-src 'unsafe-inline'" not in page
    assert f"<script>{PROGRESS_UI_SCRIPT}</script>" in page


def test_multiple_roles_and_legacy_receipts(snapshot):
    snapshot["agents"][1]["roles"] = ["orchestrator", "developer"]
    snapshot["tasks"][0]["receipts"] = {"acked": 1}
    page = render_progress_html(snapshot)
    assert "Orchestrator / Developer" in page
    assert "1 acked" in page and "1/1 acked" not in page


@pytest.mark.parametrize(
    "change",
    [
        {"flagged_injection": True},
        {"status": "needs_human_review"},
        {"receipts": {"expected": 2, "acked": 1, "needs_human_review": 1}},
    ],
)
def test_review_is_prominent_and_not_pending(snapshot, change):
    snapshot["tasks"][0]["receipts"] = {}
    snapshot["tasks"][0].update(change)
    page = render_progress_html(snapshot)
    assert "NEEDS HUMAN REVIEW" in page
    assert 'data-review="1"' in page
    assert "1 pending" not in page


def test_untrusted_text_stays_text(snapshot):
    marker = """<em data-note="quoted">'&</em></script>"""
    snapshot["project"] = marker
    snapshot["agents"][2].update(agent_id=marker, vendor=marker, last_summary=marker)
    snapshot["tasks"][0].update(owner=marker, pointer=marker, participants=[marker], summary=marker)
    snapshot["claims"][0]["path"] = marker
    snapshot["events"][0].update(summary=marker, flagged_injection=True)
    page = render_progress_html(snapshot)
    assert marker not in page and page.count(escape(marker)) >= 7
    assert page.count("</script>") == 1
    assert all(tag != "em" for tag, _ in Page(page).tags)
    assert "innerHTML" not in page
    assert "NEEDS HUMAN REVIEW" in page


def test_standalone_and_redacted(snapshot):
    snapshot["unknown_field"] = "excluded-value"
    snapshot["events"][0]["summary"] = "token=" + "x" * 24
    page = render_progress_html(snapshot)
    assert "excluded-value" not in page and "x" * 24 not in page
    assert "REDACTED" in page
    assert "http://" not in page and "https://" not in page
    assert all(not {"href", "src", "action"}.intersection(attrs) for _, attrs in Page(page).tags)


@pytest.mark.parametrize("seconds", [0, -1, True, 3601, "5", None])
def test_invalid_refresh(seconds):
    with pytest.raises(ValueError):
        render_progress_html({}, refresh_seconds=seconds)
