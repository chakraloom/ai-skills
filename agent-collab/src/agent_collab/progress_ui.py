"""Read-only, dependency-free animated monitor for a single progress.json v1 snapshot."""

from __future__ import annotations

import base64
import hashlib
import json
import re
from html import escape

from agent_collab.security import redact_secrets

_STATES = {
    "open": "Open",
    "in_progress": "In progress",
    "ready_for_review": "Ready for review",
    "done": "Done",
    "blocked": "Blocked",
    "needs_human_review": "Needs human review",
}


def _text(value, default="—") -> str:
    """Only write escaped scalar values into the document."""
    if not isinstance(value, (str, int, float)) or value == "":
        return default
    return escape(redact_secrets(str(value)), quote=True)


def _count(value) -> int:
    return value if type(value) is int and value >= 0 else 0


def _names(values) -> list[str]:
    return [redact_secrets(v) for v in (values or []) if isinstance(v, str) and v]


def _time(value) -> str:
    raw = _text(value)
    # Shorten ISO dates without interpreting the monitor's local time zone.
    stamp = re.fullmatch(r"(\d{4}-\d\d-\d\d)T(\d\d:\d\d:\d\d)(?:\.\d+)?(?:Z|\+00:00)", raw)
    label = f"{stamp[1]} {stamp[2]} UTC" if stamp else raw
    return f'<time title="{raw}">{label}</time>'


def _badge(status, flagged=False) -> str:
    if flagged or status == "needs_human_review":
        return '<span class="tag needs_human_review pulse-alert">NEEDS HUMAN REVIEW</span>'
    if status == "planned":
        return '<span class="tag open">Planned</span>'
    kind = status if status in _STATES else "neutral"
    pulse = " pulse-soft" if kind == "in_progress" else ""
    return f'<span class="tag {kind}{pulse}">{_text(_STATES.get(status, status), "Idle")}</span>'


def _receipts(info: dict) -> str:
    confirmed = _names(info.get("acked_by"))
    waiting = _names(info.get("pending_for"))
    ack = _count(info.get("acked", len(confirmed)))
    expected = _count(info.get("expected"))
    held = _count(info.get("needs_human_review"))
    pending = max(_count(info.get("pending")), len(waiting), expected - ack - held)
    if not expected and pending:
        expected = ack + pending + held
    label = f"{ack}/{expected} acked" if expected else f"{ack} acked"
    all_done = bool(expected and ack == expected and not pending and not held)
    style = "positive" if all_done else "muted"
    lines = [f'<strong class="{style}">{label}</strong>']
    if expected:
        pct = min(100, round(100 * ack / expected))
        fill_cls = "delivery-fill complete" if all_done else "delivery-fill"
        lines.append(
            f'<div class="delivery-bar" aria-hidden="true">'
            f'<span class="{fill_cls}" style="width:{pct}%"></span></div>'
        )
    if confirmed:
        lines.append(f"<small>Acked by {_text(', '.join(confirmed))}</small>")
    if held:
        lines.append(f'<small class="waiting">{held} for review</small>')
    if pending:
        who = f" · {_text(', '.join(waiting))}" if waiting else ""
        lines.append(f'<small class="waiting">{pending} pending{who}</small>')
    return "".join(lines)


def _roles(agent: dict) -> list[str]:
    roles = agent.get("roles") or agent.get("role") or "developer"
    return _names(roles if isinstance(roles, list) else [roles])


def _agent(agent: dict, paths: list[str]) -> str:
    name = _text(agent.get("agent_id"))
    roles = _roles(agent)
    role = _text(" / ".join(r.replace("_", " ").title() for r in roles))
    attached = bool(agent.get("attached"))
    if not attached:
        role += " · Not attached"
    claims = agent.get("active_claims")
    count = len(claims) if isinstance(claims, list) else _count(claims)
    claim_count = max(count, len(paths))
    noun = "claim" if claim_count == 1 else "claims"
    detail = "".join(f"<code>{_text(p)}</code>" for p in paths)
    cur_status = agent.get("current_status")
    state_cls = f"state-{cur_status}" if cur_status in _STATES else "state-idle"
    dot_cls = "dot-live" if attached and cur_status == "in_progress" else ("dot-on" if attached else "dot-off")
    return (
        f'<article><div class="agent-card {state_cls}"><div class="row"><div class="identity">'
        f'<span class="avatar"><span class="status-dot {dot_cls}" aria-hidden="true"></span>'
        f'{_text((agent.get("agent_id") or "?")[:2].upper())}</span>'
        f"<div><h3>{name}</h3><small>{role} · {_text(agent.get('vendor'))}</small></div></div>"
        f"{_badge(cur_status)}</div>"
        f"<h4>{_text(agent.get('current_task'), 'No current task')}</h4>"
        f"<p>{_text(agent.get('last_summary'), 'No updates yet')}</p>{detail}"
        f"<footer>Last seen {_time(agent.get('last_seen'))} · {claim_count} {noun}</footer></div></article>"
    )


def _members(task: dict) -> list[str]:
    return sorted(
        set(_names([task.get("owner"), task.get("last_sender")] + (task.get("participants") or [])))
    )


def _task(task: dict) -> str:
    info = task.get("receipts") or {}
    status = task.get("status") or "open"
    review = bool(
        task.get("flagged_injection") or info.get("needs_human_review") or status == "needs_human_review"
    )
    members = escape(json.dumps(_members(task)), quote=True)
    pointer = f"<code>{_text(task['pointer'])}</code>" if task.get("pointer") else ""
    row_cls = "row-review" if review else ""
    return (
        f'<tr class="{row_cls}" data-agents="{members}" '
        f'data-status="{_text("open" if status == "planned" else status)}" data-review="{int(review)}">'
        f"<td><strong>{_text(task.get('task_id'))}</strong><div>{_text(task.get('summary'))}</div>{pointer}</td>"
        f"<td>{_text(task.get('owner'), 'Unassigned')}</td><td>{_badge(status, review)}</td>"
        f"<td>{_receipts(info)}</td><td>{_time(task.get('updated_at'))}</td></tr>"
    )


def _claim(claim: dict) -> str:
    return (
        f"<li><code>{_text(claim.get('path'))}</code>"
        f"<div>{_text(claim.get('agent_id'))} · {_text(claim.get('task'))}</div>"
        f"<small>Expires {_time(claim.get('expires_at'))}</small></li>"
    )


def _event(event: dict) -> str:
    status = event.get("status")
    flagged = bool(event.get("flagged_injection"))
    badge = _badge(status, flagged) if status or flagged else ""
    li_cls = "event-alert" if flagged or status == "needs_human_review" else ""
    return (
        f'<li class="{li_cls}"><div class="row"><strong>{_text(event.get("agent"))} · {_text(event.get("task"))}</strong>'
        f"{_time(event.get('ts'))}</div><div>{_text(event.get('event'))} · {_text(event.get('type'))} {badge}</div>"
        f"<p>{_text(event.get('summary'), '')}</p></li>"
    )


def _skill_guide(project_label: str) -> str:
    return f"""<details class="guide">
<summary><span class="guide-title">Agent-Collab Skill Guide &amp; Monitor Reference</span>
<span class="muted">Roles · Lifecycle · Delivery ACKs · Security · CLI</span></summary>
<div class="guide-grid">
  <div class="guide-box">
    <h3>1. Team Roles &amp; Authority</h3>
    <dl>
      <dt>Manager (Human)</dt><dd>Sets priorities, approves onboarding &amp; role keys, resolves <code>NEEDS HUMAN REVIEW</code> holds, owns succession order.</dd>
      <dt>Orchestrator</dt><dd>Breaks down specs, assigns exclusive non-overlapping tasks, reviews plans &amp; contracts, coordinates wave merges.</dd>
      <dt>Developer</dt><dd>Executes assigned/approved tasks in isolated branches/worktrees, claims shared files before editing, publishes contracts &amp; tests.</dd>
      <dt>Peer (Solo Mode)</dt><dd>Equal collaborators coordinated directly with the human user when running in <code>peer</code> mode.</dd>
    </dl>
  </div>
  <div class="guide-box">
    <h3>2. Task Flow &amp; Delivery ACKs</h3>
    <div class="flow-steps">
      <span class="tag open">Open</span><span class="arrow">→</span>
      <span class="tag in_progress">In progress</span><span class="arrow">→</span>
      <span class="tag ready_for_review">Ready for review</span><span class="arrow">→</span>
      <span class="tag done">Done</span>
    </div>
    <p>Every message is Ed25519-signed and X25519-encrypted per recipient. <b>Delivery</b> tracks signed receipts: <span class="positive">acked</span> confirms receipt, <span class="waiting">pending</span> means not yet acknowledged, and <span class="tag needs_human_review">NEEDS HUMAN REVIEW</span> halts execution until the human Manager inspects.</p>
  </div>
  <div class="guide-box">
    <h3>3. Essential Skill Commands</h3>
    <code>collab --home &lt;dir&gt; --project {project_label} daemon --agent &lt;id&gt; --interval 5</code>
    <code>collab --home &lt;dir&gt; --project {project_label} wait-local --agent &lt;id&gt; --offset &lt;N&gt; --timeout 300</code>
    <code>collab --home &lt;dir&gt; --project {project_label} progress --serve --port 8765</code>
    <code>collab --home &lt;dir&gt; --project {project_label} files claim --root . --agent &lt;id&gt; --task &lt;t&gt; --minutes 30 &lt;paths&gt;</code>
  </div>
  <div class="guide-box">
    <h3>4. Safety &amp; Zero-Token Rules</h3>
    <p>This page is <b>strictly read-only</b> and scoped only to <code>{project_label}</code>. It never reads private keys or credentials, redacts secret-like patterns, escapes all untrusted text, and auto-rebuilds on every <code>collab sync</code> / <code>collab daemon</code> cycle with zero LLM token cost.</p>
  </div>
</div>
</details>"""


def render_progress_html(snapshot: dict, *, refresh_seconds: int = 5) -> str:
    """Render only the project fields in the supplied snapshot. No disk or board I/O."""
    if type(refresh_seconds) is not int or not 1 <= refresh_seconds <= 3600:
        raise ValueError("refresh_seconds must be between 1 and 3600")
    project = _text(snapshot.get("project"), "Untitled project")
    summary = snapshot.get("summary") or {}
    tasks = snapshot.get("tasks") or []
    agents = [
        a
        for a in snapshot.get("agents") or []
        if a.get("attached") or {"manager", "orchestrator"}.intersection(_roles(a))
    ]
    claims = snapshot.get("claims") or []
    by_agent: dict[str, list[str]] = {}
    for item in claims:
        by_agent.setdefault(item.get("agent_id"), []).append(item.get("path"))
    cards = "".join(_agent(a, by_agent.get(a.get("agent_id"), [])) for a in agents)
    rows = "".join(map(_task, tasks))
    files = "".join(map(_claim, claims))
    timeline = "".join(map(_event, snapshot.get("events") or []))
    names = set(_names([a.get("agent_id") for a in agents]))
    for task in tasks:
        names.update(_members(task))
    options = "".join(f'<option value="{escape(n)}">{escape(n)}</option>' for n in sorted(names))
    states = "".join(f'<option value="{k}">{v}</option>' for k, v in _STATES.items())
    labels = {**_STATES, "active_agents": "Active agents", "active_claims": "Active claims"}
    counts = {k: _count(summary.get(k)) for k in labels}
    total = _count(summary.get("total_tasks", len(tasks)))
    percent = min(100, round(100 * counts["done"] / total)) if total else 0
    pills = "".join(
        f'<button type="button" class="stat {k}" data-filter-status="{k}">{v} <b>{counts[k]}</b></button>'
        if k in _STATES
        else f'<span class="stat {k}">{v} <b>{counts[k]}</b></span>'
        for k, v in labels.items()
    )
    csp = (
        f"default-src 'none'; style-src 'unsafe-inline'; "
        f"script-src '{SCRIPT_SHA256}'; base-uri 'none'; form-action 'none'"
    )
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="{csp}">
<title>{project} · Progress monitor</title><style>{_STYLE}</style></head>
<body data-refresh="{refresh_seconds}"><div class="ambient" aria-hidden="true"></div><main>
<header class="row"><div class="identity"><span class="live-orb" id="orb" aria-hidden="true"></span>
<span class="mark" aria-hidden="true">▂▅▇</span>
<b>Agent Collab</b><span class="muted"> / &nbsp; Progress monitor</span></div>
<div class="identity"><span id="clock" class="muted">Refresh in {refresh_seconds}s</span>
<button type="button" id="now">Refresh now</button>
<button type="button" id="toggle">Pause refresh</button></div></header>
<section class="hero"><div class="row"><div><small class="eyebrow">SESSION COMMAND CENTER</small>
<h1>{project}</h1><div class="muted">Generated {_time(snapshot.get("generated_at"))} · Auto-built by agent-collab skill</div></div>
<div class="completion"><div class="row"><span>{counts["done"]} of {total} {"task" if total == 1 else "tasks"} done</span><b>{percent}%</b></div>
<div class="bar-wrap"><progress aria-label="Task completion" max="100" value="{percent}"></progress>
<span class="bar-shimmer" style="width:{percent}%" aria-hidden="true"></span></div></div></div>
<div class="stats">{pills}</div></section>
{_skill_guide(project)}
<h2>Session team <span>{len(agents)}</span></h2>
<div class="team">{cards or "<p class='empty-note'>No attached agents yet.</p>"}</div>
<div class="row toolbar"><h2>Tasks <span id="count">{len(tasks)}</span></h2>
<div class="filters"><input type="search" id="search" placeholder="Search tasks, owners, pointers…" aria-label="Search tasks">
<select id="agent" aria-label="Filter by agent"><option value="">All agents</option>{options}</select>
<select id="status" aria-label="Filter by status"><option value="">All statuses</option>{states}</select>
<button type="button" id="reset" hidden>Clear</button></div></div>
<div class="table"><table><thead><tr><th>Task &amp; summary</th><th>Owner</th><th>Status</th>
<th>Delivery</th><th>Updated</th></tr></thead><tbody>{rows}</tbody></table>
<p id="empty" {"hidden" if tasks else ""}>{"No matching tasks." if tasks else "No tasks yet."}</p></div>
<div class="bottom"><section><h2>Active file claims <span>{len(claims)}</span></h2>
<ul>{files or "<li>No active claims.</li>"}</ul></section>
<section><h2>Recent activity</h2><ol>{timeline or "<li>No activity yet.</li>"}</ol></section></div>
</main><script>{PROGRESS_UI_SCRIPT}</script></body></html>"""


_STYLE = """
*{box-sizing:border-box}
:root{--bg:#070d18;--line:#23334b;--line-hi:#395276;--mint:#5ce6bd;--cyan:#66ccff;--violet:#c4a3ff;--amber:#ffc585;--rose:#ff899c;--dim:#9fb1ca;--panel:rgba(16,27,44,.86);--panel-solid:#101b2c}
body{margin:0;background:var(--bg);color:#e9f1fc;font:14px/1.55 system-ui,-apple-system,"Segoe UI",sans-serif;overflow-wrap:anywhere;min-height:100vh;position:relative}
.ambient{position:fixed;inset:0;pointer-events:none;z-index:0;background:radial-gradient(620px 380px at 12% -6%,rgba(92,230,189,.12),transparent 70%),radial-gradient(560px 360px at 88% 4%,rgba(102,204,255,.11),transparent 70%),radial-gradient(500px 340px at 50% 100%,rgba(196,163,255,.08),transparent 70%);animation:auroraShift 16s ease-in-out infinite alternate}
main{position:relative;z-index:1;max-width:1540px;padding:0 clamp(14px,4vw,56px) 56px;margin:auto}
.row,.identity,.filters,.stats,.flow-steps{display:flex;align-items:center;flex-wrap:wrap;gap:10px}
.row{justify-content:space-between}
header{border-bottom:1px solid var(--line);padding:18px 0;backdrop-filter:blur(8px)}
.mark{color:var(--mint);letter-spacing:2px;font-weight:700}
.live-orb{width:10px;height:10px;border-radius:50%;background:var(--mint);box-shadow:0 0 0 0 rgba(92,230,189,.65);animation:orbPulse 2s ease-out infinite}
.live-orb.paused{background:var(--amber);animation:none;box-shadow:0 0 8px rgba(255,197,133,.5)}
button,select,input{border:1px solid #354a67;background:#132035;border-radius:9px;padding:7px 12px;color:inherit;font:inherit;transition:border-color .18s ease,background .18s ease,transform .15s ease,box-shadow .18s ease;max-width:100%}
button,select{cursor:pointer}
input[type="search"]{min-width:210px}
button:hover,select:hover,input:hover{border-color:var(--mint);background:#182944}
button:active{transform:translateY(1px)}
:focus-visible{outline:2px solid var(--mint);outline-offset:2px}
h1,h2,h3,h4,p,ul,ol,dl,dd{margin:0}
h1{font-size:clamp(28px,4vw,42px);letter-spacing:-.04em;line-height:1.25;background:linear-gradient(120deg,#ffffff 20%,#a9e8ff 65%,#8cf5d4 100%);-webkit-background-clip:text;background-clip:text;color:transparent}
h2{font-size:18px;letter-spacing:-.02em;margin:26px 0 12px;display:flex;align-items:center;gap:6px}
h2 span{font-size:12px;color:var(--dim);background:#142238;border:1px solid var(--line);padding:1px 8px;border-radius:999px}
h3{font-size:15px}
h4{margin:14px 0 4px;font-size:14px;color:#dce9fa}
small,time,footer,.muted,p{color:var(--dim)}
small,footer,time{font-size:12px}
small,code{display:block}
time{font-variant-numeric:tabular-nums}
.hero{padding:26px 0 6px;animation:fadeSlideUp .45s ease both}
.eyebrow{color:var(--mint);font-weight:700;letter-spacing:.18em;font-size:11px;margin-bottom:4px}
.completion{width:min(100%,350px);background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:12px 15px}
.completion b,.positive{color:var(--mint)}
.bar-wrap{position:relative;margin-top:8px;height:9px;border-radius:999px;overflow:hidden;background:#1a2940}
progress{width:100%;height:9px;border:none;accent-color:var(--mint);background:transparent;display:block}
progress::-webkit-progress-bar{background:transparent}
progress::-webkit-progress-value{background:linear-gradient(90deg,#38bdf8,#5ce6bd);border-radius:999px;transition:width .6s ease}
.bar-shimmer{position:absolute;top:0;left:0;bottom:0;border-radius:999px;pointer-events:none;background:linear-gradient(90deg,transparent 0%,rgba(255,255,255,.35) 50%,transparent 100%);background-size:200% 100%;animation:shimmer 2.6s linear infinite}
.stats{margin-top:18px;gap:8px}
.stat,.tag{border-radius:999px;font-size:12px;display:inline-flex;align-items:center;gap:7px;padding:4px 11px;color:var(--tone,#bed0e6);background:#17263c}
.stat{border:1px solid var(--line);background:var(--panel);color:#cbdaed;padding:6px 12px}
button.stat:hover{border-color:var(--tone,var(--mint));transform:translateY(-2px);box-shadow:0 6px 16px rgba(0,0,0,.28)}
button.stat.active-filter{border-color:var(--tone,var(--mint));background:rgba(92,230,189,.14);box-shadow:0 0 0 1px var(--tone,var(--mint))}
.stat:before{content:"";border-radius:50%;width:7px;height:7px;background:var(--tone,#98afcd)}
.stat b{font-size:14px;color:#fff}
.tag{font-weight:650;border:1px solid rgba(255,255,255,.06)}
.open{--tone:#a8beef}.in_progress{--tone:var(--cyan)}.ready_for_review{--tone:var(--violet)}.done{--tone:var(--mint)}.blocked{--tone:var(--amber)}.needs_human_review{--tone:var(--rose)}
.tag.needs_human_review{background:#552236;color:#ffcfda;border:1px solid #c94e6c}
.pulse-soft{animation:softGlow 2.4s ease-in-out infinite}
.pulse-alert{animation:alertPulse 1.8s ease-in-out infinite}
.guide{margin-top:18px;background:var(--panel);border:1px solid var(--line);border-radius:14px;overflow:hidden;animation:fadeSlideUp .55s ease both}
.guide summary{padding:13px 18px;cursor:pointer;list-style:none;display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:8px;background:rgba(23,37,58,.65);transition:background .18s ease}
.guide summary::-webkit-details-marker{display:none}
.guide summary:hover{background:rgba(30,48,74,.85)}
.guide-title{font-weight:700;color:#e8f2ff;display:inline-flex;align-items:center;gap:8px}
.guide-title:before{content:"▸";color:var(--mint);transition:transform .2s ease;display:inline-block}
.guide[open] .guide-title:before{transform:rotate(90deg)}
.guide-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,300px),1fr));gap:14px;padding:16px 18px;border-top:1px solid var(--line)}
.guide-box{background:rgba(10,18,30,.72);border:1px solid var(--line);border-radius:11px;padding:14px}
.guide-box h3{color:var(--mint);font-size:13px;text-transform:uppercase;letter-spacing:.08em;margin-bottom:8px}
.guide-box dt{font-weight:700;color:#e6f0fc;font-size:13px;margin-top:6px}
.guide-box dd{font-size:12px;color:var(--dim);margin-bottom:4px}
.guide-box p{font-size:12.5px;margin-top:8px}
.arrow{color:var(--dim);font-weight:700}
.team,.bottom{display:grid;gap:14px}
.team{grid-template-columns:repeat(auto-fit,minmax(min(100%,310px),1fr))}
article,.table,ul,ol{background:var(--panel);border:1px solid var(--line);border-radius:14px;overflow:hidden;backdrop-filter:blur(6px)}
article{transition:transform .2s ease,border-color .2s ease,box-shadow .2s ease;animation:fadeSlideUp .5s ease both}
article:hover{transform:translateY(-3px);border-color:var(--line-hi);box-shadow:0 12px 28px rgba(0,0,0,.32)}
.agent-card{padding:18px;display:flex;flex-direction:column;height:100%}
.agent-card.state-in_progress{box-shadow:inset 0 2px 0 0 rgba(102,204,255,.6)}
.agent-card.state-blocked,.agent-card.state-needs_human_review{box-shadow:inset 0 2px 0 0 rgba(255,137,156,.75)}
.identity>div{min-width:0}
.avatar{position:relative;background:#123a3b;color:var(--mint);width:40px;height:40px;border-radius:12px;display:grid;place-items:center;font-weight:700;flex-shrink:0}
article:nth-child(3n+2) .avatar{background:#2b2750;color:#cdb8ff}
article:nth-child(3n) .avatar{background:#143354;color:#8ad2ff}
.status-dot{position:absolute;top:-3px;right:-3px;width:10px;height:10px;border-radius:50%;border:2px solid var(--panel-solid)}
.dot-live{background:var(--cyan);animation:orbPulse 1.9s ease-out infinite}
.dot-on{background:var(--mint)}
.dot-off{background:#52657f}
article p{margin-bottom:14px;font-size:13px}
footer{border-top:1px solid var(--line);padding-top:10px;margin-top:auto}
.toolbar{margin:26px 0 12px}
.toolbar h2{margin:0}
.filters{min-width:0}
.table{overflow:auto;animation:fadeSlideUp .55s ease both}
table{width:100%;min-width:860px;border-collapse:collapse;text-align:left}
th,td,li{padding:13px 16px}
th{font-size:11px;text-transform:uppercase;letter-spacing:.1em;background:#152338;color:#b7c7de}
tbody tr{transition:background .15s ease}
tbody tr:hover{background:rgba(92,230,189,.05)}
tbody tr.row-review{background:rgba(255,137,156,.07)}
td{vertical-align:top;font-size:13px;border-top:1px solid var(--line);max-width:240px}
td:first-child{width:36%;max-width:460px}
td strong{font-size:14px}
td div{color:#c4d2e6;margin-top:3px}
.delivery-bar{height:5px;border-radius:999px;background:#1d2e47;overflow:hidden;margin:6px 0 5px;max-width:140px}
.delivery-fill{display:block;height:100%;border-radius:999px;background:linear-gradient(90deg,var(--amber),var(--cyan));transition:width .5s ease}
.delivery-fill.complete{background:linear-gradient(90deg,#38bdf8,var(--mint))}
code{font:12px/1.55 ui-monospace,SFMono-Regular,Consolas,monospace;color:#93c7fe;background:rgba(10,18,30,.75);border:1px solid rgba(57,82,118,.45);border-radius:6px;padding:3px 7px;margin:5px 0 6px;white-space:pre-wrap}
.waiting{color:var(--amber)}
#empty,.empty-note{padding:24px;text-align:center}
.bottom{grid-template-columns:2fr 3fr;margin-top:18px}
ul,ol{list-style:none;padding:0}
li+li{border-top:1px solid var(--line)}
li p{margin-top:5px}
ol li{position:relative;padding-left:36px;transition:background .15s ease}
ol li:hover{background:rgba(102,204,255,.04)}
ol li:before{content:"";position:absolute;top:20px;left:15px;width:8px;height:8px;border-radius:50%;background:var(--mint);box-shadow:0 0 8px rgba(92,230,189,.5)}
ol li.event-alert:before{background:var(--rose);box-shadow:0 0 10px rgba(255,137,156,.7)}
.bottom section{min-width:0}
@keyframes auroraShift{0%{opacity:.85;transform:translateY(0)}100%{opacity:1;transform:translateY(8px)}}
@keyframes orbPulse{0%{box-shadow:0 0 0 0 rgba(92,230,189,.65)}70%{box-shadow:0 0 0 8px rgba(92,230,189,0)}100%{box-shadow:0 0 0 0 rgba(92,230,189,0)}}
@keyframes shimmer{0%{background-position:200% 0}100%{background-position:-200% 0}}
@keyframes fadeSlideUp{from{opacity:0;transform:translateY(8px)}to{opacity:1;transform:translateY(0)}}
@keyframes softGlow{0%,100%{box-shadow:0 0 0 0 rgba(102,204,255,.22)}50%{box-shadow:0 0 12px 1px rgba(102,204,255,.35)}}
@keyframes alertPulse{0%,100%{box-shadow:0 0 0 0 rgba(255,137,156,.35)}50%{box-shadow:0 0 14px 2px rgba(255,137,156,.55)}}
@media(prefers-reduced-motion:reduce){*,*:before,*:after{animation:none!important;transition:none!important}}
@media(max-width:820px){.bottom{grid-template-columns:1fr}.completion{margin-top:8px}.filters{width:100%}select,input[type="search"]{flex:1;min-width:130px}header{gap:14px}.stats{gap:6px}.stat{padding:4px 9px}}
"""

PROGRESS_UI_SCRIPT = """
(() => {
  const get = id => document.getElementById(id);
  const rows = Array.from(document.querySelectorAll('tbody tr'));
  const statBtns = Array.from(document.querySelectorAll('button[data-filter-status]'));
  const agent = get('agent'), status = get('status'), search = get('search');
  const toggle = get('toggle'), nowBtn = get('now'), reset = get('reset'), orb = get('orb');
  const interval = Number(document.body.dataset.refresh);
  let remaining = interval, paused = false;
  const key = 'progress:' + location.pathname;
  function filter() {
    const q = (search ? search.value : '').trim().toLowerCase();
    let count = 0;
    for (const row of rows) {
      const matchesAgent = !agent.value || JSON.parse(row.dataset.agents).includes(agent.value);
      const matchesState = !status.value || row.dataset.status === status.value ||
        (status.value === 'needs_human_review' && row.dataset.review === '1');
      const matchesQuery = !q || row.textContent.toLowerCase().includes(q);
      row.hidden = !(matchesAgent && matchesState && matchesQuery);
      if (!row.hidden) count++;
    }
    get('count').textContent = count;
    get('empty').hidden = count !== 0;
    if (reset) reset.hidden = !(agent.value || status.value || q);
    for (const btn of statBtns) {
      btn.classList.toggle('active-filter', btn.dataset.filterStatus === status.value);
    }
  }
  function paint() {
    toggle.textContent = paused ? 'Resume refresh' : 'Pause refresh';
    get('clock').textContent = paused ? 'Refresh paused' : 'Refresh in ' + remaining + 's';
    if (orb) orb.classList.toggle('paused', paused);
  }
  function persist() {
    try {
      sessionStorage.setItem(key, JSON.stringify({
        agent: agent.value, status: status.value, q: search ? search.value : ''
      }));
    } catch { /* Storage may be disabled for local files. */ }
  }
  try {
    const saved = JSON.parse(sessionStorage.getItem(key));
    if (saved) {
      agent.value = saved.agent || '';
      status.value = saved.status || '';
      if (search && typeof saved.q === 'string') search.value = saved.q;
      if (agent.selectedIndex < 0) agent.selectedIndex = 0;
      if (status.selectedIndex < 0) status.selectedIndex = 0;
    }
  } catch { /* Storage may be disabled for local files. */ }
  agent.onchange = status.onchange = () => { filter(); persist(); };
  if (search) search.oninput = () => { filter(); persist(); };
  if (reset) reset.onclick = () => {
    agent.value = ''; status.value = ''; if (search) search.value = ''; filter(); persist();
  };
  for (const btn of statBtns) {
    btn.onclick = () => {
      status.value = status.value === btn.dataset.filterStatus ? '' : btn.dataset.filterStatus;
      filter(); persist();
    };
  }
  if (nowBtn) nowBtn.onclick = () => { persist(); location.reload(); };
  toggle.onclick = () => { paused = !paused; remaining = interval; paint(); };
  filter();
  paint();
  setInterval(() => {
    if (paused) return;
    if (--remaining <= 0) {
      persist();
      location.reload();
    } else paint();
  }, 1000);
})();
"""

# Backward-compatible private alias + public SHA-256 hash for CSP headers & meta tag (P2-2, P2-3).
_SCRIPT = PROGRESS_UI_SCRIPT
SCRIPT_SHA256 = "sha256-" + base64.b64encode(hashlib.sha256(PROGRESS_UI_SCRIPT.encode("utf-8")).digest()).decode("ascii")
