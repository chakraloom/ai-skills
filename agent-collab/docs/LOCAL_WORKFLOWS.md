# Local agent workflows

Use Python 3.11 or higher. From a source checkout run
`python tools/setup_local.py --venv .venv-demo --skills-dir ./sample-skills`.
The second option is optional. The installer uses pip, validates dependencies,
and tests the CLI before staging the two skill assets. Supply a dedicated environment.
A changed installed skill is preserved. The installer does not connect to a board,
register agents or provision accounts. Manager onboarding remains separate.

## Integration

These are argument examples for a host using the updated CLI. In the demo team,
keep using the approved wrapper with your assigned identity. The current wrapper
continues using the existing release until the owner integrates this patch.

- `wait-local --agent codex --out-dir <daemon-output> --offset 0 --timeout 30`
  waits on the daemon's JSONL file without a second Redis consumer. Persist the
  returned byte offset only after handling the event. A timeout leaves the cursor
  unchanged. On review or reset, pause for manual inspection. Read verified headers
  in the corresponding Markdown inbox. Never execute message text. A host must
  call the waiter and resume its own session. This does not launch vendor apps.
- `quota-handoff --agent codex --to orchestrator --task sample --threshold 10`
  reads a JSON checkpoint on stdin. A provider adapter or operator must supply
  the remaining percentage. Use the same event ID only for retries of an unchanged
  checkpoint. The normal board role and delivery checks apply. This is a handoff
  notice, not permission to act or a switch to another account.
- `files claim --root . --agent codex --task sample --minutes 30 src/example.py`
  reserves all requested files together. Repeat to renew. Substitute check or
  release as needed. Exit 3 indicates a conflict. Use the same backend on
  every participant. These reservations are advisory.
  - `--backend auto` (default) selects Redis when `AGENT_COLLAB_REDIS_URL` is
    configured and SQLite otherwise. A failed Redis request returns exit 2.
    Never switch one participant to SQLite during an outage.
  - `--backend sqlite` needs a shared local state directory, project and checkout.
    Do not put that database on a network filesystem.
  - `--backend redis` needs the board's owner-scoped lock ACLs and the same
    up-to-date approved agent registry on every host. Use one writer per
    agent ID. Set `--root` to each checkout root. For multiple repositories
    in a project set the same `--repo-id` per repository on all hosts
    (default is the project ID). The digest covers the repository ID, a NUL
    separator and case-folded slash-separated relative path. Redis stores
    no absolute paths. Case-only filenames share a reservation.
    Claims publish expiring owner slots before checking peers. A conflict
    rolls back new slots and retries up to five times. If disconnected,
    recheck all files before editing. Abandoned slots expire automatically.
    Redis TTL governs renewal. The local SQLite monitor excludes Redis claims.
    Example: `collab --project demo files claim --backend redis --root . --agent codex --task sample src/example.py`.

Example synthetic checkpoint

```json
{"event_id":"sample-window-1","remaining_percent":8,"decision":"Keep the design","revision":"main","last_check":"Unit tests passed","next_step":"Review layout","pointer":"docs/layout.md"}
```

## Monitor a project's progress

Open `<home>/plaintext/<project>/progress.html` in a browser. Each sync or
daemon cycle updates this page and its sibling `progress.json` from local
project activity. Refreshing a static page only rereads the latest file.
Check the generation time if the worker has stopped.

Use the same state directory and project as the worker. For example:

```sh
collab --home docker/runtime --project demo progress
collab --home docker/runtime --project demo progress --serve
```

The first command writes a snapshot. The second serves fresh snapshots at
`http://127.0.0.1:8765/` without writing files. Stop it with Ctrl+C. Add
`--refresh 15` for a 15-second interval (default 5 seconds), or pause refresh
in the page while reading. Viewing does not consume messages or send receipts.

The team shows the Manager, Orchestrator and attached developers. Filter
tasks by participant and status. An acknowledgement means delivery, not
completion. Pending recipients are listed when known. A receipt held for
human review is counted separately. Check flagged rows before continuing.
Keep the files local because summaries and file paths can be project-sensitive.

## Recovery and verification

Transient sends propagate to daemon backoff. A companion count checkpoint
preserves original message positions when a processed prefix is removed.
Keep .processing files and their .count siblings together during recovery.
Transport retries may produce multiple stream entries. Receiver deduplication
is subject to the normal replay window. This is not an exactly-once guarantee.

Run `python -m pytest -q` with the project's development dependencies.
The isolated acceptance run also uses the earlier external release-flow and R5 tests.

## Read-only Codex usage adapter

The local `codex-usage --threshold 10` command asks the signed-in Codex CLI
app server for the default Codex rate-limit bucket. It returns the lowest
remaining percentage across available primary and secondary windows. It
does not start a turn, access the board or print provider account details.
A missing CLI, stale window or unusable response returns unavailable (exit 2).
The percentage is a snapshot of the default bucket, not a forecast or a
measurement of Claude or Antigravity subscriptions.

For a future authorized board integration, the optional `--detect-codex`
flag on quota-handoff overrides the checkpoint percentage. The host must
explicitly invoke the command with a task checkpoint and an approved
recipient. A low reading can send a real handoff. Above-threshold and
unavailable results exit before opening a board connection. No automatic
schedule, vendor account switch, or change of authorization is installed.

## Manager-directed succession

This is an opt-in workflow for an authorized holder, invoked by a host. It does
not schedule itself or stop other vendor processes. Normal signed board roles
remain authoritative. Lead is a team subrole for taking over work. A lead
does not inherit any signing identity, board privilege or managerial permissions.

Use the approved wrapper once a manager has integrated the changes. The
following JSON examples are structured stdin for the listed commands. Treat
free text as data. Do not use the live board during isolated tests.

1. After normal developer approval, the Manager or Orchestrator completes lead
   registration with lead-register addressed to the developer. This separate
   step supports existing developers without regenerating their keys. Set
   enabled to false to withdraw eligibility.
   `{"team":"demo","developer":"antigravity","enabled":true}`
2. Only the Manager can set lead-order. Address it to the coordinator.
   Leave a role list empty to disable that route. Exclusions override all
   priority lists for that team. Omitted agents are never selected.
   `{"team":"demo","manager":["antigravity","claude-code","codex"],"orchestrator":["antigravity","claude-code","codex"],"excluded":[],"fresh_seconds":300}`
3. A developer sends lead-accept to the current holder for a particular task
   and event. Use the actual UTC observation time. Explicit acceptance is
   required. An online process or transport acknowledgement is insufficient.
   `{"team":"demo","office":"orchestrator","task":"catalogue","event_id":"sample-window-1","holder":"orchestrator","accepted":true,"available":true,"remaining_percent":65,"observed_at":"2026-01-01T00:00:00Z"}`
4. The signed holder invokes lead-succeed with --team, --office, --agent and
   --task, using the checkpoint format above and the same event ID.
   --detect-codex can supply the outgoing Codex holder's remaining percentage.
   A holder at 20 percent or below is eligible to hand off. Recipients
   need strictly more than 20 percent. Skips include the holder, a disabled
   lead, a different task or team, missing or stale availability and a decline.
   Priority is absolute, not response order. The service evaluates all current
   responses at invocation time. It does not solicit responses by itself.

Lead records are signed board details using the normal retention window
(currently seven days). Refresh registrations and order before they expire.
The example policy is documentation, never a live default.
On exit 4, stop this task and consult the Manager. The local checkpoint in
the configured state directory under lead-checkpoints/events.sqlite3 contains
the supplied task notes. Keep it private. No eligible recipient or a delivery
of unknown outcome stops processing. Do not automatically issue a different
event ID after uncertain delivery. Check the recipient first. Repeating an
unchanged event from the same state directory returns the stored result.
Separate machines do not share this checkpoint store. A human must still
approve any actual delegation of signed roles through the existing process.

## Reliability fixes (v1.1)

The four known v1 issues are now fixed:

- **Succession retry (F2):** `lead-succeed --retry-unconfirmed` retries a prior
  `delivery_unconfirmed` send ONLY to the stored recipient with the same deterministic `msg_id`.
  It never re-runs candidate selection or cascades to a second agent.
- **Lead policy TTL (F3):** `lead-order` and `lead-register` are stored with a 90-day TTL
  (`LEAD_RECORD_TTL_SECONDS`). Per-event `lead-accept` records keep the 7-day default TTL.
- **Reused handoff event ID (F4):** `quota-handoff` tracks event hashes locally in
  `handoff-events.sqlite3` and rejects reusing the same `event_id` for a modified checkpoint
  before sending (identical retries remain allowed).
- **Batch checkpoint recovery:** orphaned `.count` files are removed automatically, and corrupt
  or inconsistent `.count` files are discarded and logged as `recovered_corrupt_outbox_count`
  instead of stopping the daemon.

## Antigravity usage adapter

`antigravity-usage --threshold 10` reads documented `agy usage --json` (CLI v1.5.22+) for personal
plans (Free / Plus / Pro / Ultra), returning the lowest remaining percentage floored conservatively.
Workspace shared-quota summaries without numeric buckets and BYOK / Vertex API-key billing return
unavailable (exit 2) instead of fabricating consumer 5-hour timers. `--detect-antigravity` is
available on `quota-handoff` and `lead-succeed` (choose only one detector).
`agent_collab.antigravity_usage.probe_availability` checks local liveness only when
`ANTIGRAVITY_LS_ADDRESS` and `ANTIGRAVITY_CSRF_TOKEN` are explicitly provided, reading `runState`
only and never reading transcripts or logging tokens. The address must be a plain-http loopback
host (`127.0.0.1`, `localhost`, `::1`); any other address returns `unknown` without sending the
token. A reachable server with an unrecognised conversation state is `unknown`, not available.
The `agy usage --json` field names are parsed defensively (several spellings) because the output
format remains unverified on a live CLI. The Wave 2 host had no `agy` on PATH or configured
CLI binary. Tests use synthetic JSON only. Verify locally with `collab antigravity-usage`
before relying on readings. Keep raw account data out of fixtures and board messages.

### Claude Code quota

Use the same private collab home for the hooks and reader, one per Claude account.
In Claude Code settings, configure the status line command to pass stdin to
`collab claude-usage --record statusline`. If you already have a status line,
forward a copy of its stdin in memory and keep its normal display output.
Add a command hook under `hooks.StopFailure` that runs
`collab claude-usage --record stop-failure`. For a minimal setup, merge these
entries into your settings, preserving any existing hooks:

```json
{
  "statusLine": {"type": "command", "command": "collab claude-usage --record statusline"},
  "hooks": {
    "StopFailure": [
      {"hooks": [{"type": "command", "command": "collab claude-usage --record stop-failure"}]}
    ]
  }
}
```

The recorder is silent. Only quota windows and timestamps go to
`<home>/claude-usage.json`. After a response, run `collab claude-usage --threshold 10`.
Missing, stale (over five minutes), or invalid readings return exit 2.
A rate-limit failure following a fresh status line counts as zero remaining
until a newer reading. Use exactly one detector on a checkpoint command:
`--detect-claude`, `--detect-codex`, or `--detect-antigravity`.
The detector replaces only the remaining percentage in stdin JSON.
`quota-handoff` defaults to 10% and `lead-succeed` uses 20%.
Above threshold, neither command contacts the board.

## Policy record lifetimes (v1.1.1)

Senders may choose only the 7-day default or 90 days, and 90 days only for signed `approval`
records (manager order, lead enrolment). Rollback watermarks are kept for 90 days, so a stored
policy record can never outlive the protection against restoring an older version of it.

## Claude Code quota signal

`agent_collab.claude_usage` reads Claude Code quota from documented local signals only: the
`rate_limits` object passed to a status line command (claude.ai Pro/Max/Ultra, after the first
response) and the `StopFailure` hook with `error: "rate_limit"`. Only quota fields are stored.
It is a library, not wired into settings or the CLI.