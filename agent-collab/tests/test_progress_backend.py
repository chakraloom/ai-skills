"""Progress snapshot, static files, sync hook, CLI and localhost viewer."""

import base64
import hashlib
import http.client
import json
import re
import socket
import sys
import threading
import time
import types
from datetime import datetime, timedelta, timezone

import pytest
from test_r4_sync_and_rollback import _setup_team

from agent_collab import cli, progress
from agent_collab.reservations import reserve_files
from agent_collab.schema import MessageType, TaskStatus
from agent_collab.succession import _topic
from agent_collab.sync import sync_once

NOW = datetime.now(timezone.utc)


def _ago(minutes):
    return (NOW - timedelta(minutes=minutes)).isoformat()


def _sent(project, agent, task, *, to=None, type_="status", status="in_progress", minutes=1, text="hi", **extra):
    target = f"{project}:agent:{to}:from:{agent}" if to else f"{project}:implementation:from:{agent}"
    return {
        "ts": _ago(minutes), "event": "message_sent", "project": project, "agent": agent, "target": target,
        "recipients": [to] if to else [], "task": task, "type": type_, "status": status,
        "summary": text, "flagged_injection": False, "injection_findings": [], **extra,
    }


def _home(tmp_path, records=(), project="alpha", raw=""):
    home = tmp_path / "home"
    (home / "audit").mkdir(parents=True, exist_ok=True)
    roles = {"boss": "manager", "lead": "orchestrator", "dev-a": "developer", "dev-b": "developer"}
    (home / "registry.json").write_text(
        json.dumps({n: {"agent_id": n, "role": r, "vendor": "v", "sign_public_b64": "PUBKEY"} for n, r in roles.items()}),
        encoding="utf-8",
    )
    lines = "".join(json.dumps(r) + "\n" for r in records)
    (home / "audit" / f"{project}.jsonl").write_text(lines + raw, encoding="utf-8")
    return home


def _claim(home, root, project, agent="dev-a", name="a.py", minutes=30):
    root.mkdir(exist_ok=True)
    reserve_files(state=home, root=root, project=project, agent=agent, task="t1", files=[name],
                  action="claim", minutes=minutes)


# --- snapshot ---------------------------------------------------------------


def test_snapshot_matches_v1_contract(tmp_path):
    home = _home(tmp_path, [
        _sent("alpha", "lead", "t1", to="dev-a", type_="task", status="open", minutes=9, text="Build it (ref: docs/x.md)"),
        _sent("alpha", "dev-a", "t1", to="lead", minutes=5, text="Working"),
        {"ts": _ago(4), "event": "receipt_sent", "project": "alpha", "agent": "lead", "task": "t1", "ack_status": "acked",
         "original_sender": "dev-a", "stream": "s", "stream_id": "1-0"},
    ])
    _claim(home, tmp_path / "root", "alpha")
    snap = progress.build_progress_snapshot(home, "alpha")

    assert set(snap) == {"schema_version", "project", "generated_at", "summary", "agents", "tasks", "claims", "events"}
    assert (snap["schema_version"], snap["project"]) == (1, "alpha")
    assert snap["summary"] == {
        "total_tasks": 1, "open": 0, "in_progress": 1, "ready_for_review": 0, "done": 0, "blocked": 0,
        "needs_human_review": 0, "active_agents": 2, "active_claims": 1,
    }
    [task] = snap["tasks"]
    assert task == {
        "task_id": "t1", "status": "in_progress", "owner": "dev-a", "last_sender": "dev-a", "last_type": "status",
        "summary": "Working", "pointer": "docs/x.md", "updated_at": _ago(5),
        "receipts": {"expected": 2, "acked": 1, "pending": 1, "needs_human_review": 0,
                     "acked_by": ["lead"], "pending_for": ["dev-a"]},
        "flagged_injection": False, "participants": ["lead", "dev-a"],
    }
    agents = {a["agent_id"]: a for a in snap["agents"]}
    # Leads are always listed; an idle developer is not.
    assert set(agents) == {"boss", "lead", "dev-a"}
    assert agents["dev-a"] == {
        "agent_id": "dev-a", "role": "developer", "vendor": "v", "attached": True, "current_task": "t1",
        "current_status": "in_progress", "last_summary": "Working", "last_seen": _ago(5), "active_claims": 1,
    }
    assert agents["boss"]["attached"] is False and agents["boss"]["last_seen"] is None
    assert set(snap["claims"][0]) == {"path", "agent_id", "task", "expires_at"}
    assert [e["event"] for e in snap["events"]] == ["receipt_sent", "message_sent", "message_sent"]
    assert set(snap["events"][0]) == {"ts", "event", "agent", "task", "type", "status", "summary", "flagged_injection"}


def test_projects_never_mix(tmp_path):
    # A foreign record inside alpha's own file must be ignored too, not only the other file.
    home = _home(tmp_path, [_sent("alpha", "dev-a", "alpha-task"), _sent("beta", "dev-b", "beta-task")])
    (home / "audit" / "beta.jsonl").write_text(json.dumps(_sent("beta", "dev-b", "beta-task")) + "\n", encoding="utf-8")
    _claim(home, tmp_path / "root", "beta", agent="dev-b", name="beta.py")
    text = json.dumps(progress.build_progress_snapshot(home, "alpha"))
    assert "alpha-task" in text
    assert "beta" not in text and "dev-b" not in text
    beta = progress.build_progress_snapshot(home, "beta")
    assert [t["task_id"] for t in beta["tasks"]] == ["beta-task"] and beta["claims"][0]["agent_id"] == "dev-b"


def test_missing_files_give_an_empty_snapshot_and_create_nothing(tmp_path):
    home = tmp_path / "empty"
    home.mkdir()
    snap = progress.build_progress_snapshot(home, "alpha")
    assert snap["agents"] == snap["tasks"] == snap["claims"] == snap["events"] == []
    assert set(snap["summary"].values()) == {0}
    assert list(home.iterdir()) == []


@pytest.mark.parametrize("project", ["../alpha", "a/b", "", "a\\b"])
def test_unsafe_project_names_are_rejected(tmp_path, project):
    with pytest.raises(ValueError):
        progress.build_progress_snapshot(tmp_path, project)


def test_damaged_audit_lines_are_skipped(tmp_path):
    raw = 'not json\n[]\nnull\n{"project":"alpha","agent":"dev-a","ts":"never"}\n{"project":"alpha","agent":["x"],"ts":"2026-01-01"}\n{"proj'
    snap = progress.build_progress_snapshot(_home(tmp_path, [_sent("alpha", "dev-a", "t1")], raw=raw), "alpha")
    assert len(snap["events"]) == 1 and snap["tasks"][0]["task_id"] == "t1"


def test_only_the_allowed_files_are_read(tmp_path):
    home = _home(tmp_path, [_sent("alpha", "dev-a", "t1")])
    _claim(home, tmp_path / "root", "alpha")
    (home / "keys").mkdir()
    for name in ("keys/dev-a.key.json", "redis_credentials.json", ".env.dev-a"):
        (home / name).write_text("TOPSECRETVALUE", encoding="utf-8")
    opened = []
    active = [True]
    sys.addaudithook(lambda ev, a: opened.append(str(a[0])) if active[0] and ev in {"open", "sqlite3.connect"} else None)
    try:
        text = json.dumps(progress.build_progress_snapshot(home, "alpha"))
    finally:
        active[0] = False
    inside = {p.replace("\\", "/").split("/home/")[-1].split("?")[0] for p in opened if "home" in p}
    assert inside == {"registry.json", "audit/alpha.jsonl", "reservations.sqlite3"}
    assert "TOPSECRETVALUE" not in text and "PUBKEY" not in text


def test_secrets_and_bidi_are_removed_from_text(tmp_path):
    token = "ghp_" + "a1B2" * 10
    home = _home(tmp_path, [_sent("alpha", "dev-a", "t1", text=f"token {token} \u202eevil")])
    text = json.dumps(progress.build_progress_snapshot(home, "alpha"), ensure_ascii=False)
    assert token not in text and "\u202e" not in text and "evil" in text


def test_expired_claims_are_hidden_and_the_database_is_not_changed(tmp_path):
    home = _home(tmp_path)
    _claim(home, tmp_path / "root", "alpha")
    db = home / "reservations.sqlite3"
    before = db.read_bytes()
    real = time.time
    try:
        progress.time.time = lambda: real() + 7200
        assert progress.build_progress_snapshot(home, "alpha")["claims"] == []
    finally:
        progress.time.time = real
    assert db.read_bytes() == before


def test_task_status_counts_flags_and_event_limit(tmp_path):
    records = [_sent("alpha", "dev-a", f"t{i}", status=s) for i, s in enumerate(
        ["open", "planned", "blocked", "ready_for_review", "done", "needs_human_review"])]
    records.append(_sent("alpha", "dev-a", "t0", status="open", flagged_injection=True))
    records.append(_sent("alpha", "dev-a", "t0", status="open"))
    records += [_sent("alpha", "dev-a", "t4", status="done", text=str(i)) for i in range(250)]
    snap = progress.build_progress_snapshot(_home(tmp_path, records), "alpha")
    s = snap["summary"]
    assert (s["total_tasks"], s["open"], s["blocked"], s["ready_for_review"], s["done"], s["needs_human_review"]) == (6, 2, 1, 1, 1, 1)
    assert next(t for t in snap["tasks"] if t["task_id"] == "t0")["flagged_injection"] is True
    assert len(snap["events"]) == progress.MAX_EVENTS and snap["events"][0]["summary"] == "249"
    # The latest task is shown as done, not replaced by an older unfinished one.
    assert (snap["agents"][1]["current_task"], snap["agents"][1]["current_status"]) == ("t4", "done")


def _receipt(agent, sender, stream_id, status="acked", task="t1", **extra):
    return {"ts": _ago(1), "event": "receipt_sent", "project": "alpha", "agent": agent, "task": task,
            "original_sender": sender, "stream": f"s:{sender}", "stream_id": stream_id, "ack_status": status, **extra}


def _receipts_for(tmp_path, records, task="t1"):
    snap = progress.build_progress_snapshot(_home(tmp_path, records), "alpha")
    return next(t["receipts"] for t in snap["tasks"] if t["task_id"] == task)


def test_receipts_show_who_is_still_pending(tmp_path):
    everyone = {"recipients": ["lead", "dev-a", "dev-b"]}  # a sender's own copy needs no receipt
    got = _receipts_for(tmp_path, [
        _sent("alpha", "lead", "t1", **everyone),
        _sent("alpha", "lead", "t1", to="dev-a"),
        _receipt("dev-a", "lead", "1-0"),
        _receipt("dev-a", "lead", "1-0"),  # redelivered after a restart: still one delivery
        _receipt("dev-b", "lead", "1-0", status="needs_human_review"),
    ])
    assert got == {"expected": 3, "acked": 1, "pending": 1, "needs_human_review": 1,
                   "acked_by": [], "pending_for": ["dev-a"]}


def test_receipts_with_message_ids_confirm_exactly_that_message(tmp_path):
    messages = [_sent("alpha", "lead", "t1", to="dev-a", msg_id=m) for m in ("m1", "m2")]
    # Two entries carrying the same message must not confirm the other one.
    got = _receipts_for(tmp_path, [*messages, _receipt("dev-a", "lead", "1-0", msg_id="m1"),
                                   _receipt("dev-a", "lead", "3-0", msg_id="m1"),
                                   _receipt("dev-a", "lead", "9-0", msg_id="unknown")])
    assert (got["expected"], got["acked"], got["pending"], got["pending_for"]) == (2, 1, 1, ["dev-a"])
    # An old receipt without an ID still counts, for a message that has no exact match.
    got = _receipts_for(tmp_path, [*messages, _receipt("dev-a", "lead", "1-0", msg_id="m1"), _receipt("dev-a", "lead", "2-0")])
    assert (got["acked"], got["pending"], got["acked_by"]) == (2, 0, ["dev-a"])


def test_assigned_agent_is_shown_before_it_connects(tmp_path):
    snap = progress.build_progress_snapshot(_home(tmp_path, [
        _sent("alpha", "lead", "t1", to="dev-a", type_="task", status="open")]), "alpha")
    dev = next(a for a in snap["agents"] if a["agent_id"] == "dev-a")
    assert (dev["attached"], dev["current_task"], dev["last_seen"]) == (True, "t1", None)
    assert snap["summary"]["active_agents"] == 1  # only the lead has been active
    assert "dev-b" not in {a["agent_id"] for a in snap["agents"]}


def test_receipts_match_the_right_sender_and_task_and_never_go_negative(tmp_path):
    got = _receipts_for(tmp_path, [
        _sent("alpha", "lead", "t1", to="dev-a"),
        _receipt("dev-a", "dev-b", "1-0"),  # confirms another sender's message
        _receipt("dev-a", "lead", "2-0", task="t2"),  # confirms another task
    ])
    assert (got["acked"], got["pending"], got["pending_for"]) == (0, 1, ["dev-a"])
    got = _receipts_for(tmp_path, [
        _sent("alpha", "lead", "t1", to="dev-a"),
        *[_receipt("dev-a", "lead", f"{i}-0") for i in range(3)],
    ])
    assert (got["expected"], got["acked"], got["pending"], got["acked_by"]) == (1, 1, 0, ["dev-a"])


def test_current_task_is_the_one_the_agent_last_posted_about(tmp_path):
    records = [
        _sent("alpha", "lead", "stale", to="dev-a", type_="task", status="open", minutes=99),
        _sent("alpha", "dev-a", "stale", to="lead", minutes=98),
        _sent("alpha", "lead", "doing", to="dev-a", type_="task", status="open", minutes=9),
        _sent("alpha", "dev-a", "doing", to="lead", status="ready_for_review", minutes=8),
        _sent("alpha", "lead", "queued", to="dev-a", type_="task", status="open", minutes=2),
    ]
    agents = {a["agent_id"]: a for a in progress.build_progress_snapshot(_home(tmp_path, records), "alpha")["agents"]}
    assert (agents["dev-a"]["current_task"], agents["dev-a"]["current_status"]) == ("doing", "ready_for_review")


def test_current_task_is_the_newest_assignment_before_any_post(tmp_path):
    records = [_sent("alpha", "lead", t, to="dev-a", type_="task", status="open", minutes=m)
               for t, m in (("older", 9), ("newer", 2))]
    records.append(_receipt("dev-a", "lead", "1-0"))
    agents = {a["agent_id"]: a for a in progress.build_progress_snapshot(_home(tmp_path, records), "alpha")["agents"]}
    assert agents["dev-a"]["current_task"] == "newer"


def test_lead_policy_records_are_not_tasks(tmp_path):
    topic = _topic("lead", "alpha", "dev-a")
    snap = progress.build_progress_snapshot(_home(tmp_path, [
        _sent("alpha", "boss", topic, to="dev-a", type_="approval", status="ready_for_review"),
        _sent("alpha", "dev-a", "lead-succession"),
    ]), "alpha")
    assert [t["task_id"] for t in snap["tasks"]] == ["lead-succession"] and snap["summary"]["total_tasks"] == 1
    assert topic in {e["task"] for e in snap["events"]}  # still visible as activity


# --- files ------------------------------------------------------------------


@pytest.fixture
def no_renderer(monkeypatch):
    monkeypatch.setitem(sys.modules, "agent_collab.progress_ui", None)  # import raises ModuleNotFoundError


def test_files_are_written_and_fallback_escapes_html(tmp_path, no_renderer):
    home = _home(tmp_path, [_sent("alpha", "dev-a", "t1", text="<script>alert(1)</script>")])
    paths = progress.write_progress_files(home, "alpha", refresh_seconds=7)
    assert paths["html"] == home / "plaintext" / "alpha" / "progress.html"
    page = paths["html"].read_text(encoding="utf-8")
    assert "<script" not in page and "&lt;script&gt;" in page and 'content="7"' in page
    assert json.loads(paths["json"].read_text(encoding="utf-8"))["tasks"][0]["task_id"] == "t1"
    assert sorted(p.name for p in paths["html"].parent.iterdir()) == ["progress.html", "progress.json"]


def test_installed_renderer_is_used_and_its_errors_are_not_hidden(tmp_path, monkeypatch):
    module = types.ModuleType("agent_collab.progress_ui")
    module.render_progress_html = lambda snapshot, *, refresh_seconds=5: f"UI {snapshot['project']} {refresh_seconds}"
    monkeypatch.setitem(sys.modules, "agent_collab.progress_ui", module)
    home = _home(tmp_path)
    assert progress.write_progress_files(home, "alpha")["html"].read_text(encoding="utf-8") == "UI alpha 5"

    def broken(snapshot, *, refresh_seconds=5):
        raise RuntimeError("bug")

    module.render_progress_html = broken
    with pytest.raises(RuntimeError):
        progress.write_progress_files(home, "alpha")


def test_failed_replace_keeps_the_old_file_and_leaves_no_temp(tmp_path, monkeypatch, no_renderer):
    home = _home(tmp_path)
    paths = progress.write_progress_files(home, "alpha")
    before = paths["json"].read_bytes()

    def denied(src, dst):
        raise PermissionError("in use")

    monkeypatch.setattr(progress.os, "replace", denied)
    with pytest.raises(PermissionError):
        progress.write_progress_files(home, "alpha")
    assert paths["json"].read_bytes() == before
    assert sorted(p.name for p in paths["json"].parent.iterdir()) == ["progress.html", "progress.json"]


def test_concurrent_writers_never_expose_a_partial_file(tmp_path, no_renderer):
    home = _home(tmp_path, [_sent("alpha", "dev-a", f"t{i}") for i in range(30)])
    path = progress.write_progress_files(home, "alpha")["json"]
    stop, bad = threading.Event(), []

    def write():
        while not stop.is_set():
            try:
                progress.write_progress_files(home, "alpha")
            except PermissionError:
                pass  # Windows: the other writer or the reader held the file; the old one stays valid

    writers = [threading.Thread(target=write) for _ in range(2)]
    for w in writers:
        w.start()
    reads = 0
    deadline = time.monotonic() + 1.5
    while time.monotonic() < deadline:
        try:
            if len(json.loads(path.read_text(encoding="utf-8"))["tasks"]) != 30:
                bad.append("short")
            reads += 1
        except PermissionError:
            pass
        except ValueError:
            bad.append("partial")
    stop.set()
    for w in writers:
        w.join()
    assert reads and not bad


# --- sync hook --------------------------------------------------------------


def test_sync_builds_the_page_for_its_own_project(tmp_path):
    _, _, _, team = _setup_team(tmp_path)
    orch = team["orch"]
    orch.send_to_agent("dev-a", MessageType.TASK, "t1", TaskStatus.OPEN, data="Build it")
    # The team helper has no audit log; write the record a real bridge logs.
    home = orch.keystore.base_dir
    (home / "audit").mkdir(exist_ok=True)
    (home / "audit" / "demo.jsonl").write_text(
        json.dumps(_sent("demo", "orch", "t1", to="dev-a", type_="task", status="open")) + "\n", encoding="utf-8")
    result = sync_once(team["dev-a"], tmp_path / "custom-out")
    assert result["pulled"] == 1
    snap = json.loads((home / "plaintext" / "demo" / "progress.json").read_text(encoding="utf-8"))
    assert snap["tasks"][0]["owner"] == "dev-a"
    assert (home / "plaintext" / "demo" / "progress.html").is_file()


def test_progress_failure_never_breaks_sync(tmp_path, monkeypatch, capsys):
    _, _, _, team = _setup_team(tmp_path)
    team["orch"].send_to_agent("dev-a", MessageType.TASK, "t1", TaskStatus.OPEN, data="Build it")

    def boom(*a, **k):
        raise RuntimeError("private detail")

    monkeypatch.setattr("agent_collab.sync.write_progress_files", boom)
    assert sync_once(team["dev-a"], tmp_path / "out")["pulled"] == 1
    err = capsys.readouterr().err
    assert "progress page not updated (RuntimeError)" in err and "private detail" not in err


# --- CLI --------------------------------------------------------------------


def test_cli_writes_files_and_prints_json(tmp_path, capsys, no_renderer):
    home = _home(tmp_path, [_sent("alpha", "dev-a", "t1")])
    out = tmp_path / "out"
    base = ["--home", str(home), "--project", "alpha", "progress"]
    assert cli.main([*base, "--out-dir", str(out), "--refresh", "9"]) == 0
    assert json.loads(capsys.readouterr().out)["html"] == str(out / "progress.html")
    assert 'content="9"' in (out / "progress.html").read_text(encoding="utf-8")
    assert not (home / "plaintext").exists()
    assert cli.main([*base, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["tasks"][0]["task_id"] == "t1"


def test_cli_rejects_bad_options_and_unknown_home(tmp_path, capsys):
    base = ["--home", str(_home(tmp_path)), "--project", "alpha", "progress"]
    assert cli.main([*base, "--refresh", "0"]) == 2
    assert cli.main([*base, "--serve", "--port", "70000"]) == 2
    with pytest.raises(SystemExit):
        cli.main([*base, "--json", "--serve"])
    missing = tmp_path / "typo"
    assert cli.main(["--home", str(missing), "--project", "alpha", "progress"]) == 2
    assert not missing.exists()
    assert "Traceback" not in capsys.readouterr().err


def test_cli_serve_starts_on_loopback_and_stops_cleanly(tmp_path, capsys, monkeypatch):
    bound = []

    def interrupted(self, *a, **k):
        bound.append(self.server_address)
        raise KeyboardInterrupt

    monkeypatch.setattr(progress.ThreadingHTTPServer, "serve_forever", interrupted)
    home = _home(tmp_path)
    assert cli.main(["--home", str(home), "--project", "alpha", "progress", "--serve", "--port", "0"]) == 0
    assert bound[0][0] == "127.0.0.1"
    assert re.search(r"http://127\.0\.0\.1:\d+/", capsys.readouterr().out)
    assert not (home / "plaintext").exists()


# --- server -----------------------------------------------------------------


@pytest.fixture
def served(tmp_path, no_renderer):
    home = _home(tmp_path, [_sent("alpha", "dev-a", "t1")])
    server = progress.make_server(home, "alpha", 0)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    thread.start()
    yield home, server.server_address[1]
    server.shutdown()
    server.server_close()
    thread.join()


def _request(port, method="GET", path="/", host=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request(method, path, headers={"Host": host} if host else {})
        resp = conn.getresponse()
        return resp.status, dict(resp.getheaders()), resp.read().decode("utf-8")
    finally:
        conn.close()


def test_server_serves_fresh_html_and_json(served):
    home, port = served
    status, headers, body = _request(port)
    assert status == 200 and headers["Content-Type"].startswith("text/html") and "t1" in body
    assert "default-src 'none'" in headers["Content-Security-Policy"] and headers["Cache-Control"] == "no-store"
    with (home / "audit" / "alpha.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(_sent("alpha", "dev-a", "t2")) + "\n")
    status, headers, body = _request(port, path="/progress.json")
    assert status == 200 and headers["Content-Type"].startswith("application/json")
    assert {t["task_id"] for t in json.loads(body)["tasks"]} == {"t1", "t2"}
    assert not (home / "plaintext").exists()


def _served_page(home):
    """(script-src policy, body) of one page load."""
    server = progress.make_server(home, "alpha", 0)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    thread.start()
    try:
        _, headers, body = _request(server.server_address[1])
        return re.search(r"script-src ([^;]+);", headers["Content-Security-Policy"])[1], body
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def _hashes(page):
    return ["'sha256-" + base64.b64encode(hashlib.sha256(s.encode()).digest()).decode() + "'"
            for s in re.findall(r"<script>(.*?)</script>", page, re.S)]


def test_real_page_script_matches_the_policy_exactly(tmp_path):
    hostile = "</script><script>evil()</script>"
    policy, body = _served_page(_home(tmp_path, [_sent("alpha", "dev-a", "t1", text=hostile)]))
    assert _hashes(body) == [policy]  # one script on the page, and it is the approved one
    assert "unsafe-inline" not in policy


def test_injected_script_is_never_approved(tmp_path, monkeypatch):
    module = types.ModuleType("agent_collab.progress_ui")
    module.PROGRESS_UI_SCRIPT = "\nlet fixed = 1;\n"
    # Even if a renderer bug lets message text add a script, the policy must not cover it.
    module.render_progress_html = lambda snapshot, *, refresh_seconds=5: (
        f"<script>{module.PROGRESS_UI_SCRIPT}</script>{snapshot['tasks'][0]['summary']}")
    monkeypatch.setitem(sys.modules, "agent_collab.progress_ui", module)
    policy, body = _served_page(_home(tmp_path, [_sent("alpha", "dev-a", "t1", text="<script>evil()</script>")]))
    fixed, evil = _hashes(body)
    assert policy == fixed != evil


def test_scripts_stay_blocked_without_a_renderer(tmp_path, no_renderer):
    assert _served_page(_home(tmp_path))[0] == "'none'"


def test_server_is_read_only_and_exposes_nothing_else(served):
    _, port = served
    for path in ("/registry.json", "/../registry.json", "/audit/alpha.jsonl", "/%2e%2e/registry.json"):
        assert _request(port, path=path)[0] == 404
    for method in ("POST", "PUT", "DELETE", "PATCH"):
        assert _request(port, method=method)[0] == 501


def test_server_rejects_foreign_host_names(served):
    _, port = served
    assert _request(port, host=f"evil.test:{port}")[0] == 403
    assert _request(port, host=f"localhost:{port}")[0] == 200


def test_server_is_bound_to_loopback_only(tmp_path):
    with progress.make_server(_home(tmp_path), "alpha", 0) as server:
        assert server.server_address[0] == "127.0.0.1"
        with pytest.raises(OSError):  # the port is not silently shared with a second viewer
            progress.make_server(_home(tmp_path), "alpha", server.server_address[1])
        addresses = {i[4][0] for i in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)}
        for address in addresses - {"127.0.0.1"}:
            with socket.socket() as probe:
                probe.settimeout(0.5)
                assert probe.connect_ex((address, server.server_address[1])) != 0


def test_server_errors_do_not_leak_details(served, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("C:/private/path")

    monkeypatch.setattr(progress, "build_progress_snapshot", boom)
    status, _, body = _request(served[1])
    assert status == 500 and "private" not in body
