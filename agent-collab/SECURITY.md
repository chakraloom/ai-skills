# Security Model

## What This Protects Against

| Threat | Control |
| --- | --- |
| **Plaintext exposed in Redis** | **Zero plaintext in Redis.** Every stream entry, summary (`SummaryPayload`), detail key, and delivery receipt (`DeliveryReceipt`) is encrypted with a fresh per-message **libsodium `SecretBox`** key wrapped per recipient via **X25519 SealedBox**. |
| **Forged delivery ACKs** | TCP-style delivery receipts stored in `{project}:receipt:{stream_id}` are **Ed25519-signed** by the acknowledging receiver and verified before returning `ACKED` (revoked receivers are dropped). |
| **Spoofed or tampered messages** | Every envelope is signed with **Ed25519** over canonical JSON fields (`version`, `sender`, `recipients`, `key_id`, `wrapped_keys`, `ciphertext_b64`, `timestamp`). Verification runs **before** decryption. |
| **Unauthorized task assignment / approval** | Enforced in code on **both sender and receiver** via `effective_roles` + `ROLE_ALLOWED_MESSAGE_TYPES` (`developer` cannot send or forge `task` or `approval`; blocked sends audited as `send_blocked_role`, forged receives dropped as `drop_unauthorized_role` / `drop_unauthorized_type`). |
| **Replay & cross-stream re-injection** | Every envelope signs its exact `target` stream/key and unique `msg_id`. Receivers reject mismatched targets (`drop_target_mismatch`) and deduplicate seen `msg_id`s per receiver (`drop_replay_message`). |
| **Private DM summary leakage** | Non-broadcast `summary:{task}` envelopes are wrapped strictly for `{sender, recipient(s)} + oversight` (never unrelated developers). |
| **Registry tampering in Team Mode** | Manager Ed25519-signs approvals (`approval_sig_b64`), revocations, AND role delegations (`delegation_sig_b64`), verified against the **pinned Manager root public key** (`manager.pub.json` or `AGENT_COLLAB_MANAGER_PUBKEY`, written into every `.env.<agent>`). Rogue self-signed managers and unsigned delegations are rejected (closes **P4**, **P5**, **P5b**). |
| **Per-agent key isolation & offline Manager key** | Each agent's private key lives in `keys/<agent>/<agent>.key.json` (or `--key-file` / `AGENT_COLLAB_KEY_FILE`), and bootstrap moves `manager.key.json` out of `keys/` into `manager_offline/` (closes **P12**). |
| **Markdown injection & fence breakout in sync inbox** | `sync.py` wraps every untrusted `data` payload as single-line JSON inside a dynamic tilde fence with Unicode bidi overrides stripped and explicit `VERIFIED_ENTRY_START` / `END` markers (closes **S1** / **N4b**). |
| **Outbox race, secret log leak & Windows BOM** | `sync.py` atomically renames outbox to `*.processing` before reading (**S2**), redacts secret patterns before logging rejected lines to `outbox_errors.jsonl` (**S3**), and parses with `encoding="utf-8-sig"` plus strict JSON object / positive `expires_in` checks (**S6**). |
| **Peek showing dropped entries** | Rejected entries on live read set a per-receiver `seen:{self}:drop:{stream_id}` marker (within existing ACLs), and `peek` checks both dropped and `seen` markers read-only without re-logging (**S5**). |
| **Windows ACLs on sensitive directories** | `restrict_path_permissions()` applies owner-only `icacls` (`/inheritance:r /grant:r *SID:F`) on Windows and `0700`/`0600` on POSIX across `keys/`, `manager_offline/`, `plaintext/`, `redis_credentials.json`, and `.env.*` (**S7**). |
| **Input & timestamp edge cases** | `validate_safe_id()` blocks path traversal in `KeyStore`/`sync` (**N1**); `parse_utc_iso()` rejects naive timestamps across schema/envelope/delegations (**N3**); receiver checks inner vs outer timestamp skew (**N4**); `import_public_bundle()` verifies `key_id` hash matches public keys (**N5**). |
| **Cross-inbox `XADD` trimming & max-ID bricking** | `inbox_mode="pair"` isolates every DM stream to `{p}:agent:{to}:from:{sender}` and shared streams to `{p}:{stream}:from:{sender}` with read-only `XREAD` cursors; no sender can trim (`MAXLEN`/`MINID`) or brick another sender's stream (closes **A19/A20/A21**). |
| **Oversized payloads & `CLIENT` abuse** | Bridge enforces `MAX_ENVELOPE_BYTES = 65_536` on send and receive; Redis Compose enforces `--proto-max-bulk-len 1mb`, `--client-query-buffer-limit 4mb`, `--maxmemory 256mb noeviction`; ACLs narrow `+client` to `+client|setinfo +client|id` (closes **A22/A23/A24/A26**). |
| **Summary/detail rollback & sync races** | Monotonic per-task watermarks reject rolled-back older `summary`/`detail` keys (**R1/R2**). `sync.py` uses per-agent lock + dead-PID-only `.processing` recovery (**R4**), preserves unsent lines on `Ctrl+C`/`SystemExit` (**R5**), derives deterministic `msg_id` per outbox line (**R5b**), and fences `pointer` inside JSON (**R6**). |
| **Post-TTL replay attacks** | Signed `envelope.timestamp` must be within `MAX_ENVELOPE_AGE_SECONDS` (7 days, matching `seen` TTL) and 5 min future skew (closes **P3b** & **P3c**). |
| **Receipt overwrite DoS** | Per-agent receipt keys (`{p}:receipt:{stream_id}:{receiver}`) with Redis ACL `~{p}:receipt:*:{self} %R~{p}:receipt:*` allow each agent to write ONLY its own receipt (closes **A8**). |
| **Over-privileged Redis clients** | Least-privilege Redis 7 ACLs use split selectors (`~{p}:agent:{self}`, write-only `%W~{p}:agent:*`, own `~{p}:seen:{self}:*`, own `~{p}:receipt:*:{self}`) and `+xgroup|create` (blocks `XGROUP DESTROY` / `SETID`); `@dangerous` commands are denied. |
| **Prompt injection in `data` or `pointer`** | Bridge scans **both** `data` and `pointer` for injection phrases and flags hits as `needs_human_review`. |
| **Stale messages & delegated authority** | Delegated `orchestrator` / `manager` roles require a positive TTL and expire automatically; messages carrying `expires_at` are dropped once expired. |
| **Lost laptop / leaver** | Explicit revocation list (`revoked.json`) is checked on every send and receive. |
| **Schema drift** | Strict Pydantic v1 schema rejects unknown versions, extra fields, and oversized payloads. |
| **Auditability** | Append-only JSONL audit log records every sent, blocked, dropped, and flagged event before stream trimming. |

## Known Gaps (Be Honest)

1. **Shared-stream Redis ACL granularity (A6, A7, A9):** Redis 7 ACLs cannot restrict consumer-group *names* on shared streams (`discussion` / `implementation`) or per-writer ownership on shared `summary:*`/`detail:*` keys. This allows suppression/overwrite DoS inside an authenticated team, **never** message forgery or decryption.
2. **Prompt injection via trusted senders:** A valid signature proves *who* sent
   a message, not that its text is safe. The bridge flags common injection
   phrases and flips status to `needs_human_review`, but regexes cannot catch
   every phrasing. Keep risky commands behind human approval and treat `data`
   strictly as untrusted data.
3. **Local key storage:** Private keys live in per-agent subdirectories under
   `AGENT_COLLAB_HOME/keys/<agent>/` (with `manager.key.json` moved to
   `manager_offline/`), outside git repos, locked to owner-only OS ACLs.
4. **Host-level compromise:** If an attacker controls the host where the bridge
   and private keys reside, they can sign as that agent.
5. **No built-in HSM / KMS yet:** Intended for local & small-team deployments;
   enterprise deployments should wrap key storage in a secrets manager.
6. **Global `noeviction` memory exhaustion DoS:** With `--maxmemory 256mb --maxmemory-policy noeviction`, an authenticated rogue agent flooding its *own* outgoing pair stream with 512 KB entries can fill Redis memory and reject writes globally until trimmed by root/admin.
7. **Single OS user on local solo machines:** Even with `keys/<agent>/` and `manager_offline/` split and owner-only `icacls`, agents running under the same OS user account share file access. Use separate OS accounts or keep `manager_offline/` on another device for multi-user threat models.

## Key Rotation & Backup Handover

- **Rotate:** Re-run `collab register --agent <id>` and approve the new key
  after revoking the old one (`collab revoke --agent <id> --reason rotated`).
- **Backup handover:** Use `collab delegate --agent <backup> --role orchestrator --by manager --ttl-minutes 240` so elevated access auto-expires.
