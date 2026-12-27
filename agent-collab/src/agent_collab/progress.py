"""Read-only project progress: snapshot, static files and a localhost viewer.

A snapshot is built from local state only: `registry.json`, `audit/<project>.jsonl` and the
project's unexpired rows in `reservations.sqlite3`. It never contacts Redis and never opens
key or credential files. Every record is checked against the requested project, so projects
sharing one home never mix.

Snapshot conventions (progress.json v1): unknown text values are null; `receipts` counts
deliveries (one per message per recipient, see `_receipts`); `attached` means the agent has recorded activity, a live claim or an assigned task here;
`active_agents` counts agents seen within ACTIVE_WINDOW_SECONDS or holding a live claim.
"""

from __future__ import annotations

import base64
import hashlib
import html
import importlib
import json
import os
import re
import sqlite3
import tempfile
import time
from contextlib import closing
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Iterator

from agent_collab.schema import Role, TaskStatus, parse_utc_iso, utc_now_iso, validate_safe_id
from agent_collab.security import redact_secrets, restrict_path_permissions

SCHEMA_VERSION = 1
MAX_EVENTS = 100
# Only the newest part of a large audit log is read, so the page stays fast however long a
# project runs. The first event says so when older history was left out.
MAX_LOG_BYTES = 16 * 1024 * 1024
MAX_LINE_BYTES = 256 * 1024
ACTIVE_WINDOW_SECONDS = 15 * 60
MAX_REFRESH_SECONDS = 3600
DEFAULT_PORT = 8765
SERVE_HOST = "127.0.0.1"

_BIDI_RE = re.compile(r"[\u200e\u200f\u202a-\u202e\u2066-\u2069]")
_POINTER_RE = re.compile(r"\(ref: ([^()]+)\)$")
# Signed lead policy records (see succession._topic), not work. "lead-succession" is a real task.
_POLICY_TOPIC_RE = re.compile(r"lead-[0-9a-f]{40}")
_STATUSES = {s.value for s in TaskStatus}
_LEAD_ROLES = {Role.MANAGER.value, Role.ORCHESTRATOR.value}


def _text(value: Any) -> str | None:
    """Displayable text: no bidi overrides, secret-looking values redacted."""
    if not isinstance(value, str) or not value:
        return None
    return redact_secrets(_BIDI_RE.sub("", value))


def _registry(home: Path) -> dict[str, dict]:
    try:
        data = json.loads((home / "registry.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {name: rec for name, rec in data.items() if isinstance(rec, dict)}


def _audit_path(home: Path, project: str) -> Path:
    return home / "audit" / f"{project}.jsonl"


def _log_truncated(home: Path, project: str) -> bool:
    try:
        return _audit_path(home, project).stat().st_size > MAX_LOG_BYTES
    except OSError:
        return False


def _parse_record(line: bytes, project: str) -> dict | None:
    """One audit record, or None if any part we use is damaged or from another project."""
    try:
        rec = json.loads(line)
        if rec["project"] != project or not isinstance(rec["agent"], str):
            return None
        parse_utc_iso(rec["ts"])
        for field in ("status", "ack_status", "msg_id"):  # used as dictionary keys
            if not isinstance(rec.get(field), (str, type(None))):
                return None
        if b"\\u" in line:
            json.dumps(rec, ensure_ascii=False).encode("utf-8")  # half a Unicode pair cannot be shown
    except (ValueError, KeyError, TypeError, AttributeError, OverflowError, RecursionError):
        return None
    return rec


def _audit_records(home: Path, project: str) -> Iterator[dict]:
    """This project's newest audit records, skipping damaged, oversized or half-written lines."""
    try:
        fh = _audit_path(home, project).open("rb")
    except OSError:
        return
    with fh:
        start = fh.seek(0, os.SEEK_END) - MAX_LOG_BYTES
        # Start one byte early: if that byte ends a line, the first whole line is kept.
        fh.seek(max(start - 1, 0))
        whole = start <= 0
        while line := fh.readline(MAX_LINE_BYTES):
            ended = line.endswith(b"\n")
            if whole and (ended or len(line) < MAX_LINE_BYTES):
                rec = _parse_record(line, project)
                if rec is not None:
                    yield rec
            whole = ended


def _live_claims(home: Path, project: str) -> list[dict]:
    path = home / "reservations.sqlite3"
    if not path.is_file():
        return []
    try:
        # mode=ro: a viewer must never create, migrate or prune the claims database.
        with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=1)) as db:
            rows = db.execute(
                "SELECT path, agent, task, expires FROM claims WHERE project=? AND expires>? ORDER BY path",
                (project, int(time.time())),
            ).fetchall()
    except sqlite3.Error:
        return []
    return [
        {
            "path": _text(path_),
            "agent_id": agent,
            "task": task,
            "expires_at": datetime.fromtimestamp(expires, timezone.utc).isoformat(),
        }
        for path_, agent, task, expires in rows
    ]


def _direct_recipient(project: str, target: Any) -> str | None:
    """Recipient of a direct message; None for the shared streams."""
    prefix = f"{project}:agent:"
    if not isinstance(target, str) or not target.startswith(prefix):
        return None
    return target[len(prefix):].split(":from:", 1)[0] or None


def _apply_message(tasks: dict[str, dict], rec: dict, project: str) -> None:
    task_id, sender = rec.get("task"), rec["agent"]
    if not isinstance(task_id, str) or not task_id or _POLICY_TOPIC_RE.fullmatch(task_id):
        return
    task = tasks.setdefault(
        task_id,
        {
            "task_id": task_id,
            "status": TaskStatus.OPEN.value,
            "owner": None,
            "last_sender": None,
            "last_type": None,
            "summary": None,
            "pointer": None,
            "updated_at": None,
            "flagged_injection": False,
            "participants": [],
        },
    )
    recipient = _direct_recipient(project, rec.get("target"))
    if rec.get("status") in _STATUSES:
        task["status"] = rec["status"]
    # The assignee owns the task; before any assignment, whoever raised it does.
    if rec.get("type") == "task" and recipient:
        task["owner"] = recipient
    elif task["owner"] is None:
        task["owner"] = sender
    task["last_sender"] = sender
    # Raw here: only the newest text is shown, so _finish_task cleans it once.
    task["last_type"] = rec.get("type")
    task["summary"] = rec.get("summary")
    # The audit log has no pointer field; a complete one ends the summary.
    found = _POINTER_RE.search(task["summary"]) if isinstance(task["summary"], str) else None
    if found:
        task["pointer"] = found.group(1)
    task["updated_at"] = rec["ts"]
    task["flagged_injection"] |= rec.get("flagged_injection") is True
    for name in (sender, recipient):
        if name and name not in task["participants"]:
            task["participants"].append(name)


def _finish_task(task: dict, sent: dict[tuple, list], confirmed: dict[tuple, dict]) -> None:
    for field in ("last_type", "summary", "pointer"):
        task[field] = _text(task[field])
    task["receipts"] = _receipts(sent, confirmed)


def _receipts(sent: dict[tuple, list], confirmed: dict[tuple, dict]) -> dict:
    """Delivery breakdown for one task: expected == acked + needs_human_review + pending.

    A receipt that names a message ID confirms exactly that message. Receipts written before
    v1.2.0 have no ID; they are matched by count to the remaining messages between the same
    sender and recipient. Repeated receipts for one stream entry count once.
    """
    totals = {"expected": 0, "acked": 0, "pending": 0, "needs_human_review": 0}
    pending: dict[str, int] = {}
    flagged: set[str] = set()
    for (sender, recipient), messages in sent.items():
        expected = len(messages)
        entries = list(confirmed.get((sender, recipient), {}).values())
        exact = {msg_id: status for msg_id, status in entries if msg_id}
        matched = [exact[m] for m in messages if m in exact]
        older = [status for msg_id, status in entries if not msg_id]
        review = matched.count("needs_human_review")
        acked = matched.count("acked")
        unmatched = expected - len(matched)
        extra = min(older.count("needs_human_review"), unmatched)
        review += extra
        acked += min(older.count("acked"), unmatched - extra)
        totals["expected"] += expected
        totals["acked"] += acked
        totals["needs_human_review"] += review
        totals["pending"] += expected - acked - review
        pending[recipient] = pending.get(recipient, 0) + expected - acked - review
        if review:
            flagged.add(recipient)
    return {
        **totals,
        # Everything confirmed, and nothing held back for human review.
        "acked_by": sorted(name for name, count in pending.items() if not count and name not in flagged),
        "pending_for": sorted(name for name, count in pending.items() if count),
    }


def _event(rec: dict) -> dict:
    return {
        "ts": rec["ts"],
        "event": _text(rec.get("event")),
        "agent": rec["agent"],
        "task": _text(rec.get("task")),
        "type": _text(rec.get("type")),
        "status": _text(rec.get("status") or rec.get("ack_status")),
        "summary": _text(rec.get("summary")),
        "flagged_injection": rec.get("flagged_injection") is True or rec.get("event") == "flagged_injection",
    }


def _current_task(owned: list[dict], posts: dict[str, int], assigned: dict[str, int]) -> dict | None:
    """What an agent is on now: its own task it last posted about, whatever that task's status.

    Once that task is done, a newer assignment replaces it. An older task left "in progress"
    never does, and a new assignment does not hide unfinished work.
    """
    posted = max((t for t in owned if t["task_id"] in posts), key=lambda t: posts[t["task_id"]], default=None)
    newest = max((t for t in owned if t["task_id"] in assigned), key=lambda t: assigned[t["task_id"]], default=None)
    if posted is None:
        return newest
    if (
        newest is not None
        and posted["status"] == TaskStatus.DONE.value
        and assigned[newest["task_id"]] > posts[posted["task_id"]]
    ):
        return newest
    return posted


def _agents(
    registry: dict, tasks: dict, claims: list, seen: dict, last_sent: dict, posts: dict, assignments: dict
) -> list[dict]:
    claim_counts: dict[str, int] = {}
    for claim in claims:
        claim_counts[claim["agent_id"]] = claim_counts.get(claim["agent_id"], 0) + 1
    leads = {name for name, rec in registry.items() if rec.get("role") in _LEAD_ROLES}
    owned: dict[str, list] = {}
    for task in tasks.values():
        if task["owner"]:
            owned.setdefault(task["owner"], []).append(task)

    agents = []
    for name in sorted(leads | set(seen) | set(claim_counts) | set(owned)):
        rec = registry.get(name, {})
        sent = last_sent.get(name, {})
        current = _current_task(owned.get(name, []), posts.get(name, {}), assignments.get(name, {}))
        agents.append(
            {
                "agent_id": name,
                "role": _text(rec.get("role")),
                "vendor": _text(rec.get("vendor")),
                "attached": name in seen or name in claim_counts or name in owned,
                "current_task": current["task_id"] if current else None,
                "current_status": current["status"] if current else None,
                "last_summary": _text(sent.get("summary")),
                "last_seen": seen.get(name),
                "active_claims": claim_counts.get(name, 0),
            }
        )
    return agents


def build_progress_snapshot(home: Path, project: str) -> dict:
    """Build the progress.json v1 snapshot for exactly one project."""
    validate_safe_id(project, "project")
    home = Path(home)
    tasks: dict[str, dict] = {}
    seen: dict[str, str] = {}
    last_sent: dict[str, dict] = {}
    events: list[dict] = []
    sent: dict[str, dict[tuple, list]] = {}  # task -> (sender, recipient) -> message IDs
    confirmed: dict[str, dict[tuple, dict]] = {}
    # agent -> task -> position in the log of its latest message, and of its latest assignment
    posts: dict[str, dict[str, int]] = {}
    assignments: dict[str, dict[str, int]] = {}

    for position, rec in enumerate(_audit_records(home, project)):
        seen[rec["agent"]] = rec["ts"]
        if rec.get("event") == "message_sent":
            last_sent[rec["agent"]] = rec
            task_id = str(rec.get("task"))
            posts.setdefault(rec["agent"], {})[task_id] = position
            assignee = _direct_recipient(project, rec.get("target")) if rec.get("type") == "task" else None
            if assignee:
                assignments.setdefault(assignee, {})[task_id] = position
            _apply_message(tasks, rec, project)
            names = rec.get("recipients")
            for name in {n for n in names if isinstance(n, str)} if isinstance(names, list) else ():
                if name != rec["agent"]:
                    sent.setdefault(task_id, {}).setdefault((rec["agent"], name), []).append(rec.get("msg_id"))
        elif rec.get("event") == "receipt_sent":
            key = (str(rec.get("original_sender")), rec["agent"])
            confirmed.setdefault(str(rec.get("task")), {}).setdefault(key, {})[f"{rec.get('stream')}|{rec.get('stream_id')}"] = (
                rec.get("msg_id"), rec.get("ack_status"))
        if rec.get("event") == "message_stored":
            continue  # bookkeeping for delivery tracking; the send itself is already listed
        events.append(rec)
        if len(events) > 2 * MAX_EVENTS:
            del events[:-MAX_EVENTS]

    for task in tasks.values():
        _finish_task(task, sent.get(task["task_id"], {}), confirmed.get(task["task_id"], {}))
    claims = _live_claims(home, project)
    agents = _agents(_registry(home), tasks, claims, seen, last_sent, posts, assignments)
    cutoff = datetime.now(timezone.utc) - timedelta(seconds=ACTIVE_WINDOW_SECONDS)
    count = {status: 0 for status in _STATUSES}
    for task in tasks.values():
        count[task["status"]] += 1

    shown = [_event(rec) for rec in reversed(events[-MAX_EVENTS:])]
    if _log_truncated(home, project):
        notice = f"Only the newest {MAX_LOG_BYTES // 2**20} MB of the log is read. Older tasks are not listed or counted."
        shown = [_event({"ts": utc_now_iso(), "event": "older_history_not_shown", "agent": "collab",
                         "summary": notice}), *shown[:MAX_EVENTS - 1]]

    return {
        "schema_version": SCHEMA_VERSION,
        "project": project,
        "generated_at": utc_now_iso(),
        "summary": {
            "total_tasks": len(tasks),
            "open": count["open"] + count["planned"],  # v1 has no separate "planned" count
            "in_progress": count["in_progress"],
            "ready_for_review": count["ready_for_review"],
            "done": count["done"],
            "blocked": count["blocked"],
            "needs_human_review": count["needs_human_review"],
            "active_agents": sum(
                bool(a["active_claims"] or (a["last_seen"] and parse_utc_iso(a["last_seen"]) >= cutoff))
                for a in agents
            ),
            "active_claims": len(claims),
        },
        "agents": agents,
        "tasks": sorted(tasks.values(), key=lambda t: parse_utc_iso(t["updated_at"]), reverse=True),
        "claims": claims,
        "events": shown,
    }


def _fallback_html(snapshot: dict, refresh_seconds: int) -> str:
    """Plain page used only while the `progress_ui` renderer is not installed."""
    esc = lambda value: html.escape("" if value is None else str(value))  # noqa: E731
    rows = "".join(
        f"<tr><td>{esc(t['task_id'])}</td><td>{esc(t['status'])}</td><td>{esc(t['owner'])}</td>"
        f"<td>{esc(t['updated_at'])}</td><td>{esc(t['summary'])}</td></tr>"
        for t in snapshot["tasks"]
    )
    return (
        '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
        f'<meta http-equiv="refresh" content="{refresh_seconds}">'
        f"<title>{esc(snapshot['project'])} progress</title></head><body>"
        f"<h1>{esc(snapshot['project'])} progress</h1><p>Updated {esc(snapshot['generated_at'])}</p>"
        "<table><thead><tr><th>Task</th><th>Status</th><th>Owner</th><th>Updated</th><th>Summary</th></tr></thead>"
        f"<tbody>{rows}</tbody></table></body></html>"
    )


def render_html(snapshot: dict, refresh_seconds: int = 5) -> str:
    if type(refresh_seconds) is not int or not 1 <= refresh_seconds <= MAX_REFRESH_SECONDS:
        raise ValueError(f"refresh_seconds must be between 1 and {MAX_REFRESH_SECONDS}")
    try:
        from agent_collab.progress_ui import render_progress_html
    except ModuleNotFoundError as exc:
        if exc.name != "agent_collab.progress_ui":
            raise
        return _fallback_html(snapshot, refresh_seconds)
    return render_progress_html(snapshot, refresh_seconds=refresh_seconds)


def _script_source() -> str:
    """CSP source for the renderer's one fixed script, or 'none'.

    The hash comes from the constant in progress_ui, never from a rendered page: hashing the
    page would also approve a script injected through message text.
    """
    try:
        script = getattr(importlib.import_module("agent_collab.progress_ui"), "PROGRESS_UI_SCRIPT", None)
    except ImportError:
        return "'none'"
    if not isinstance(script, str) or not script:
        return "'none'"
    return "'sha256-" + base64.b64encode(hashlib.sha256(script.encode("utf-8")).digest()).decode("ascii") + "'"


def _atomic_write(path: Path, content: str) -> None:
    """Readers see the old file or the new one, never a partial one."""
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(content)
        for attempt in range(5):
            try:
                os.replace(name, path)
                return
            except PermissionError:
                # Windows refuses while a browser or another agent's daemon has the file open.
                if attempt == 4:
                    raise
                time.sleep(0.05)
    finally:
        Path(name).unlink(missing_ok=True)


def write_progress_files(
    home: Path, project: str, out_dir: Path | None = None, *, refresh_seconds: int = 5
) -> dict[str, Path]:
    """Write progress.json and progress.html; returns their paths."""
    snapshot = build_progress_snapshot(home, project)
    page = render_html(snapshot, refresh_seconds)
    target = Path(out_dir) if out_dir is not None else Path(home) / "plaintext" / project
    if not target.is_dir():
        target.mkdir(parents=True, exist_ok=True)
        restrict_path_permissions(target)  # files inherit; an existing custom folder is left as it is
    paths = {"json": target / "progress.json", "html": target / "progress.html"}
    _atomic_write(paths["json"], json.dumps(snapshot, indent=2, ensure_ascii=False) + "\n")
    _atomic_write(paths["html"], page)
    return paths


def make_server(home: Path, project: str, port: int = DEFAULT_PORT, *, refresh_seconds: int = 5) -> ThreadingHTTPServer:
    """Read-only viewer bound to 127.0.0.1. Each request builds a fresh snapshot."""
    validate_safe_id(project, "project")
    script_source = _script_source()

    class Handler(BaseHTTPRequestHandler):
        server_version = "agent-collab"
        sys_version = ""
        timeout = 15  # drop connections that never send a request

        def _reply(self, status: int, content_type: str, body: str) -> None:
            data = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", f"{content_type}; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header(
                "Content-Security-Policy",
                f"default-src 'none'; script-src {script_source}; style-src 'unsafe-inline'; img-src data:; "
                "base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
            )
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:  # noqa: N802 (http.server API)
            # A web page could point its own hostname at 127.0.0.1 (DNS rebinding) to read this.
            bound = self.server.server_address[1]
            if self.headers.get("Host", "").lower() not in {f"127.0.0.1:{bound}", f"localhost:{bound}"}:
                self._reply(403, "text/plain", "Forbidden\n")
                return
            path = self.path.split("?", 1)[0]
            if path not in {"/", "/progress.json"}:
                self._reply(404, "text/plain", "Not found\n")
                return
            try:
                snapshot = build_progress_snapshot(home, project)
                if path == "/":
                    content_type, body = "text/html", render_html(snapshot, refresh_seconds)
                else:
                    content_type, body = "application/json", json.dumps(snapshot, ensure_ascii=False)
            except Exception:  # noqa: BLE001 - never expose local paths or tracebacks
                self._reply(500, "text/plain", "Could not build progress\n")
                return
            self._reply(200, content_type, body)

        def log_message(self, format: str, *args: Any) -> None:
            pass

    class Server(ThreadingHTTPServer):
        daemon_threads = True
        # On Windows SO_REUSEADDR would let a second process share an in-use port.
        allow_reuse_address = os.name != "nt"

    return Server((SERVE_HOST, port), Handler)
