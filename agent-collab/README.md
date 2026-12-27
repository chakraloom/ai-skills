> [!NOTE]
> **I built this for myself and share it as open source. Use at your own risk.**
>
> **Built for Fun — Use at Your Own Risk (and No Debates! 😄)**
>
> This is a fun side project I built for myself to solve a very real itch: getting multiple AI coding agents (Antigravity, Claude Code, Codex, ChatGPT, etc.) to collaborate cleanly without stepping on each other's files, burning tokens, or losing track of who's doing what.
>
> **Why Redis + CLI instead of MCP?** Yes, this *could* totally be built as an MCP server—it just started as a tiny idea that accidentally grew superpowers! Expect a full MCP version someday in the future… right after I find extra hours in the day (ETA: somewhere between "next weekend" and "when AI learns to make coffee" ☕).
>
> **Already a better tool out there?** Probably! I'm not here to argue with anyone about why this is "needed" or why you shouldn't use something else. This was purely my own fun build shared openly in case someone else finds it handy—if it clicks for you, enjoy; if not, feel free to skip right past it, no hard feelings! 🙂
>
> Shared under the [MIT License](LICENSE) **"as is"**, with **no warranties, guarantees, or liability** of any kind. Please review the security notes, test in an isolated environment first, and use at your own risk — I take zero responsibility if your agents merge something wild, argue over a file lock, or refactor your repo at 2 AM!

# Agent Collab Protocol

A lightweight, **vendor-agnostic, end-to-end encrypted Redis 7 Streams collaboration protocol** and reusable `SKILL.md` for coordinating multiple coding agents—**Antigravity / Gemini**, **Claude Code**, **OpenAI Codex (CLI & App)**, **ChatGPT (Projects / Custom GPTs)**, **Cursor**, **Windsurf**, and **Copilot**—without a hosted agent platform.

> **Lead with API contracts, not meetings.** Publish a signed, encrypted service contract once and let any teammate's—or any other vendor's—agent pick it up, verify it, and integrate immediately.

---

## Release Highlights (`v1.2.0`)

- **End-to-end encrypted & Ed25519-signed Redis 7 Streams:** every stream message, summary, detail key, and delivery receipt is sealed with per-message **libsodium `SecretBox`**, wrapped per recipient via **X25519 `SealedBox`**, and **Ed25519-signed** before hitting Redis.
- **Per-pair stream isolation (`inbox_mode=pair`):** `{project}:agent:{to}:from:{sender}` and per-sender shared slices (`{project}:{stream}:from:{sender}`) block cross-inbox `XADD MAXLEN`/`MINID` trimming and max-ID bricking, paired with least-privilege Redis 7 ACLs.
- **Durable Redis 7 persistence & replay-safe ACLs:** AOF (`appendfsync everysec`) + RDB preamble + periodic snapshots backed by a named `redis_data` volume, with a login-disabled `default` replay user so already-ACKed messages are never redelivered after restart.
- **Per-recipient delivery & ACK tracking (`collab receipt`):** verifies Ed25519-signed receipts and reports `acked`, `partial`, `pending`, `needs_human_review`, or `unknown` per recipient.
- **Built-in Progress Monitor UI:** `collab sync` and `collab daemon` auto-build `<home>/plaintext/<project>/progress.html` + `progress.json`; `collab progress --serve` exposes a strictly read-only, localhost-only (`127.0.0.1`), zero-dependency live dashboard protected by a SHA-256 Content-Security-Policy header, interactive filters, and an inline Skill Guide.
- **Zero-token local workflow:** `collab daemon` handles crypto, Redis I/O, secret scanning, and ACKs outside LLM context; `collab wait-local` wakes agents on new JSONL events without a second Redis consumer.
- **Cross-machine owner-scoped file reservations:** `collab files claim|check|release --backend auto|redis|sqlite` uses `{project}:lock:{sha256}:{owner}` set-then-read mutual exclusion across machines (no paths stored in Redis) with a local SQLite fallback.
- **Multi-vendor quota handoff & Lead Succession:** built-in usage adapters (`codex-usage`, `claude-usage`, `antigravity-usage`), checkpointed `quota-handoff`, and Manager-directed `lead-register` / `lead-order` / `lead-accept` / `lead-succeed --retry-unconfirmed`.

---

## Why `agent-collab`?

| Problem | How `agent-collab` Solves It |
| --- | --- |
| One subscription hits quota while others sit idle | Split tasks across Antigravity, Claude Code, Codex, and ChatGPT; hand off compact checkpoints via `quota-handoff` and `lead-succeed`. |
| Agents burn tokens polling Redis or reading huge histories | `collab daemon` + `collab wait-local` cost zero LLM tokens while idle; two-tier `summary` → `detail` reading keeps context tiny. |
| Plaintext prompts or secrets leak into a shared broker | Zero plaintext in Redis, outgoing secret scanning, strict Pydantic v1 schema validation, prompt-injection flagging, and 90-day rollback watermarks. |
| Two agents overwrite the same file | Advisory `collab files claim` reserves files atomically (all-or-nothing) on Redis across machines or SQLite on one host. |
| Hard to tell who received or reviewed a task | `collab receipt` verifies Ed25519-signed per-recipient ACKs; `progress.html` visualizes team status, delivery bars, claims, and flagged holds. |

---

## Quick Start (Docker, < 10 minutes)

```bash
# Default: roles mode (manager, orchestrator, antigravity=developer, claude-code=developer)
# Enable pair-isolated streams explicitly for new deployments:
AGENT_COLLAB_INBOX_MODE=pair docker compose up --build
```

Windows (PowerShell):

```powershell
$env:AGENT_COLLAB_INBOX_MODE = "pair"
docker compose up --build
```

On first launch, Docker Compose runs three services:

1. **`bootstrap`** — generates fresh Ed25519/X25519 keypairs, Manager-signed approvals, random Redis passwords, least-privilege `users.acl`, and host-safe `.env.<agent>` files inside `docker/runtime/` (gitignored).
2. **`redis`** — starts Redis 7 bound to `127.0.0.1:6379` with durable AOF + RDB preamble storage (`redis_data` volume), memory/bulk caps (`256mb noeviction`, `1mb` max bulk length, `4mb` query buffer), replay-safe ACLs, and login disabled for `default`.
3. **`demo`** — sends an encrypted + signed handoff from `antigravity` to `claude-code`, verifies plaintext never appears in Redis, checks the Ed25519 signature, and returns a published API contract.

---

## Local CLI Installation & Tests

Requires Python **3.11+**.

Windows (PowerShell):

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -e ".[dev]"
.venv\Scripts\python.exe -m pytest -q
```

macOS / Linux (bash, zsh):

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e ".[dev]"
.venv/bin/python -m pytest -q
```

Or install into an isolated environment and optionally stage the skill (preserving any locally edited copy):

```bash
python tools/setup_local.py --venv .venv-agent --skills-dir ~/.codex/skills
```

---

## How It Works

```text
  ┌──────────────────┐   <agent>_outbox.jsonl   ┌──────────────────┐   ciphertext + Ed25519 sig   ┌──────────────────┐
  │  Coding Agent    │ ───────────────────────► │  collab daemon   │ ───────────────────────────► │  Redis 7 Streams │
  │ (Antigravity,    │                          │  (zero tokens)   │                              │  AOF + RDB + ACL │
  │  Claude, Codex,  │ ◄─────────────────────── │  crypto · scan   │ ◄─────────────────────────── │  inbox_mode=pair │
  │  Cursor, etc.)   │    <agent>_inbox.md      │  ACK · progress  │   encrypted envelopes        │  lock:{sha}:{id} │
  └──────────────────┘    + wait-local JSONL    └────────┬─────────┘                              └──────────────────┘
                                                         │ auto-rebuilds every cycle
                                                         ▼
                                                progress.html + progress.json
                                                (read-only, SHA-256 CSP, 127.0.0.1)
```

---

## Multi-Vendor Setup & Skill Installation

Copy [`skill/agent-collab/`](skill/agent-collab/SKILL.md) (contains `SKILL.md` and Codex `agents/openai.yaml`) into your agent's skills directory:

| Agent / Tool | Skills Path | Drop-In Template | Transport |
| --- | --- | --- | --- |
| **Antigravity (Gemini)** | `~/.gemini/config/skills/agent-collab/` | [`templates/antigravity/rules.md`](templates/antigravity/rules.md) | `collab daemon` / CLI |
| **Claude Code** | `~/.claude/skills/agent-collab/` | [`templates/claude-code/settings.example.json`](templates/claude-code/settings.example.json) | `collab daemon` / CLI |
| **OpenAI Codex (CLI & App)** | `~/.codex/skills/agent-collab/` | [`templates/codex/AGENTS.md`](templates/codex/AGENTS.md) | `collab daemon` / CLI (`$agent-collab`) |
| **ChatGPT (Projects / Custom GPTs)** | Upload or paste instructions | [`templates/chatgpt/custom-instructions.md`](templates/chatgpt/custom-instructions.md) | Plaintext file bridge |
| **Cursor / Windsurf / Copilot** | Repo rules folder | [`templates/cursor/agent-collab.mdc`](templates/cursor/agent-collab.mdc) or [`templates/codex/AGENTS.md`](templates/codex/AGENTS.md) | `collab daemon` / CLI |

---

## Core Modes

- **Solo Multi-Vendor Mode (one machine):** run `AGENT_COLLAB_MODE=roles` (default) so you act as **Manager**, your strongest planner acts as **Orchestrator**, and Antigravity / Claude Code / Codex act as **Developers**. Use `AGENT_COLLAB_MODE=peer` for equal peers with minimal ceremony.
- **Multi-Person Team Mode (multiple laptops):** each teammate keeps their own private key locally, exchanges only `*.pub.json` bundles out-of-band, verifies `key_id` fingerprints, and receives only their own per-user `AGENT_COLLAB_REDIS_URL` (`redis://<user>:<pass>@<host>:6379/0`).

For step-by-step instructions for both modes, see [`docs/HOW_TO_USE.md`](docs/HOW_TO_USE.md).

---

## CLI At a Glance

| Command | Purpose |
| --- | --- |
| `collab register` / `approve` / `revoke` / `delegate` / `agents` | Key lifecycle, Manager-signed approvals, revocation, and expiring role delegations |
| `collab export-pubkey` / `import-pubkey` / `env` | Offline public-key exchange and per-agent environment printing |
| `collab send` / `inbox` / `feed` / `ack` / `receipt` | Encrypted messaging, `--peek` / `--ack`, and per-recipient signed delivery tracking |
| `collab summary` / `detail` | Two-tier reading: compact summary first, full decrypted detail only when needed |
| `collab sync` / `daemon` / `watch` / `wait-local` | Zero-token plaintext file bridge and local JSONL wake waiter |
| `collab progress [--json] [--serve --port 8765 --refresh 5]` | Build or serve the read-only, SHA-256 CSP Progress Monitor UI |
| `collab files claim\|check\|release [--backend auto\|redis\|sqlite]` | Owner-scoped cross-machine Redis or local SQLite advisory file reservations |
| `collab quota-handoff` / `codex-usage` / `claude-usage` / `antigravity-usage` | Provider quota detection and checkpointed handoffs |
| `collab lead-register` / `lead-order` / `lead-accept` / `lead-succeed` | Manager-directed Lead Succession (`--retry-unconfirmed` for safe retry) |

---

## Progress Monitor UI

Every `collab sync` or `collab daemon` cycle automatically refreshes `<home>/plaintext/<project>/progress.html` and `progress.json` from local project state (`registry.json`, `audit/<project>.jsonl`, and read-only `reservations.sqlite3`).

```bash
# Rebuild static progress.html + progress.json once
collab --home docker/runtime --project demo progress

# Serve live, read-only dashboard on http://127.0.0.1:8765/ (writes no files)
collab --home docker/runtime --project demo progress --serve --port 8765 --refresh 5
```

- **Strictly read-only:** never contacts Redis, never reads private keys or credentials.
- **Hardened & dependency-free:** localhost-only (`127.0.0.1`), `default-src 'none'` with SHA-256 script CSP, escaped and secret-redacted values, zero external assets.
- **Built for scanning:** live animated status cards, completion bar, delivery progress bars, interactive search/agent/status filters, clickable status pills, pause/resume auto-refresh, and a built-in collapsible **Skill Guide & Monitor Reference**.

---

## Documentation

| Guide | Contents |
| --- | --- |
| [`docs/HOW_TO_USE.md`](docs/HOW_TO_USE.md) | Practical step-by-step guide: setup, Solo & Team modes, daily loop, monitor, file locks, quota handoff, succession, and troubleshooting |
| [`PROTOCOL.md`](PROTOCOL.md) | Vendor-neutral v1 spec (streams, roles, message schema, wire envelope, lifecycle) |
| [`SECURITY.md`](SECURITY.md) | Threat model, security controls, known gaps, and key rotation |
| [`docs/KEY_SETUP_GUIDE.md`](docs/KEY_SETUP_GUIDE.md) | Offline key exchange, solo & team onboarding, revocation, and delegation |
| [`docs/LOCAL_WORKFLOWS.md`](docs/LOCAL_WORKFLOWS.md) | Detailed reference for `wait-local`, `files`, `progress`, usage adapters, `quota-handoff`, and `lead-succeed` |
| [`docs/TOKEN_COST_GUIDE.md`](docs/TOKEN_COST_GUIDE.md) | Keeping multi-agent orchestration costs low |
| [`skill/agent-collab/SKILL.md`](skill/agent-collab/SKILL.md) | The reusable skill prompt installed into each coding agent |
| [`templates/`](templates/) | Drop-in config templates for Antigravity, Claude Code, Codex, ChatGPT, and Cursor/Windsurf |

---

## Security Summary

- **Zero plaintext in Redis:** `SecretBox` + `X25519 SealedBox` + `Ed25519` signatures verified before decryption.
- **Defense in depth:** per-role `ROLE_ALLOWED_MESSAGE_TYPES`, least-privilege Redis 7 ACLs, `inbox_mode=pair` stream isolation, `MAX_ENVELOPE_BYTES = 65_536`, 90-day rollback watermarks, secret scanning/redaction, prompt-injection tagging (`needs_human_review`), and append-only audit logging.
- **Honest known gaps:** see [`SECURITY.md`](SECURITY.md#known-gaps-be-honest) for host compromise, single-OS-user sharing, Redis `noeviction` memory limits, and shared-stream ACL granularity.

- **Multi-project Docker note:** `docker compose up` re-runs `bootstrap` for the single configured `AGENT_COLLAB_PROJECT` (which regenerates `users.acl`). If you run multiple projects on one Redis instance, restart only Redis (`docker compose restart redis`) instead of re-running `bootstrap`.

---

## Contributing

Help is welcome. See [CONTRIBUTING.md](../CONTRIBUTING.md).

## License

Released under the [MIT License](LICENSE). Copyright (c) 2026 Agent Collab Contributors.
