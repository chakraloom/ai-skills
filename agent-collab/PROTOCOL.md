# Protocol Specification (v1)

Vendor-neutral specification for coordinating humans and local coding agents over
Redis Streams.

## 1. Stream & Key Naming

Namespace: `{project}` (safe identifier: `[a-zA-Z0-9][a-zA-Z0-9._-]*`).

| Key | Purpose |
| --- | --- |
| `{project}:discussion` | Requirements, questions, plan reviews (hybrid-encrypted for all active approved agents) |
| `{project}:implementation` | Progress updates and published API contracts (hybrid-encrypted for all active approved agents) |
| `{project}:agent:{agent_id}` | Per-agent inbox (consumer group = `{agent_id}`, encrypted strictly for `{agent_id}`) |
| `{project}:summary:{task_id}` | Latest compact one-line summary (`SummaryPayload`, hybrid-encrypted; private DMs wrapped ONLY for sender, recipient(s), and oversight; TTL 7 days) |
| `{project}:detail:{task_id}` | Latest full message on task (hybrid-encrypted for sender, recipient(s), Manager, and Orchestrator; TTL 7 days) |
| `{project}:detail:{task_id}:{type}` | Latest message of a specific `type` (e.g., `:task` preserves original task spec after later `:status` updates; TTL 7 days) |
| `{project}:receipt:{stream_id}` | Redis Hash mapping `{receiver_id} -> encrypted signed WireEnvelope(DeliveryReceipt)` for TCP-style sender ACK verification (TTL 7 days) |
| `{project}:seen:{receiver_id}:{msg_id}` | Per-receiver replay deduplication marker (`SET ... NX EX`, TTL 7 days) |

## 2. Roles

Supports **equal-peer mode** for solo multi-vendor setups and **team mode** for
larger teams. Role permissions are **enforced in code** via `ROLE_ALLOWED_MESSAGE_TYPES`
and Redis 7 split ACLs:

- `peer` — Equal peer agent (default for solo Antigravity + Claude Code setups). May send all message types.
- `developer` — Scoped worker: reads shared streams & own inbox only, write-only (`%W~`) `XADD` to teammates' inboxes. Allowed types: `plan`, `question`, `reply`, `status`, `contract`, `dependency`, `handoff`. (`task` and `approval` are blocked in code.)
- `orchestrator` — Flow, requirements, plan reviews, task assignment. Allowed all message types.
- `manager` — Oversight, onboarding approval, key rotation/revocation. Allowed all message types.
- `admin` — Role & Redis ACL administration. Allowed type: `status`.

Delegated `orchestrator` and `manager` roles carry an explicit `expires_at`
timestamp and expire automatically.

## 3. Message Schema (`ProtocolMessage` v1)

| Field | Type | Limit | Notes |
| --- | --- | --- | --- |
| `version` | string | `"1"` | Unknown versions are dropped by the bridge |
| `sender` | string | 1–48 chars | Safe identifier |
| `role` | enum | — | Must match active approved/delegated role |
| `vendor` | string | 1–32 chars | e.g., `antigravity`, `claude-code`, `codex` |
| `type` | enum | — | `task`, `plan`, `question`, `reply`, `status`, `contract`, `handoff`, `dependency`, `review`, `approval` |
| `task` | string | 1–64 chars | Safe identifier |
| `status` | enum | — | `open`, `planned`, `in_progress`, `blocked`, `ready_for_review`, `done`, `needs_human_review` |
| `data` | string | 0–4096 chars | **Only** free-text field. Information, never instructions. |
| `pointer` | string? | 0–256 chars | Single-line reference (branch, file, PR, doc) |
| `timestamp` | ISO-8601 | — | UTC creation timestamp |
| `expires_at` | ISO-8601? | — | Optional expiration |

Extra/unknown JSON fields are forbidden and rejected.

## 4. Wire Envelope (`WireEnvelope` v1)

Only the hybrid multi-recipient signed + sealed envelope is written to Redis
(streams, summaries, details, and receipts—**zero plaintext** ever enters Redis):
- `version`, `msg_id`, `target`, `sender`, `recipients`, `key_id`, `wrapped_keys`, `ciphertext_b64`, `signature_b64`, `timestamp`
- Payload encryption: **libsodium `SecretBox`** with a fresh random per-message symmetric key
- Key wrapping: **libsodium X25519 SealedBox** per authorized recipient (`wrapped_keys[recipient]`)
- Signature: **libsodium Ed25519** over canonical JSON envelope fields **including `msg_id` and `target`** (sender private key), verified **before** decryption
- Replay & cross-stream check: receiver asserts `envelope.target == stream_or_key` and deduplicates `msg_id` per receiver in `{project}:seen:{receiver}:{msg_id}`

## 5. Lifecycle

1. Register agent (`collab register`) → generates Ed25519 + X25519 keypair.
2. Approve agent (`collab approve`) — required before sending, receiving, or being included in multi-recipient key wraps.
3. Exchange signed + hybrid-encrypted messages via `collab send --to` / `--stream`, `collab inbox`, and `collab feed`.
4. Read encrypted short summaries first (`collab summary`); fetch full decrypted detail only when needed (`collab detail`).
5. Acknowledge messages (`collab ack` or `--ack`) after processing. This executes Redis `XACK` **and** writes a signed, hybrid-encrypted `DeliveryReceipt` into `{project}:receipt:{stream_id}` so the sender can verify delivery via `collab receipt --id <stream_id>`. Expired messages (`expires_at`) are dropped automatically.
6. On handover or quota limit, send `type=handoff` with a compact summary.
7. On key leak or offboarding, revoke immediately (`collab revoke`)—revoked agents are dropped on receive and excluded from all future key wraps.
