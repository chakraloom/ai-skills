# Offline Key Setup & Secure E2E Onboarding Guide

This guide explains **exact keys**, **what never leaves your machine**, and
**what you share offline** to get end-to-end encrypted, signed collaboration
working—both for **Solo Multi-Vendor** (one person running Gemini + Claude) and
**Team Mode** (multiple people across laptops).

---

## 1. Golden Rule: Private vs. Public

| Item | Where it lives | Share it? |
| --- | --- | --- |
| `<agent_id>.key.json` *(Ed25519 signing private key + X25519 decryption private key)* | `$AGENT_COLLAB_HOME/keys/` (outside git!) | **NEVER.** Keep only on that agent's machine. |
| **Redis password** (per ACL user) | Shared privately by Admin/Manager into each user's local env (`AGENT_COLLAB_REDIS_URL`) | Only privately with that specific user—never commit or post in channels. |
| **Public key bundle** (`agent_id`, `key_id`, `role`, `vendor`, `sign_public_b64`, `box_public_b64`) | Exported via `collab export-pubkey` | **YES — safe to share offline** (in-person, Slack/Teams DM, email, Signal). Verify the `key_id` fingerprint out-of-band! |

---

## 2. Mode A — Solo Multi-Vendor (1 Person: Gemini + Claude on One PC)

Everything runs locally in Docker with **zero manual key copying**. By default,
**full roles are enabled (`AGENT_COLLAB_MODE=roles`)** so you can run
e.g. **You = Manager**, **Gemini Neon = Orchestrator**, and **Claude Code +
Gemini Helium = Developers**:

```bash
# Default: full roles (manager, orchestrator, antigravity=developer, claude-code=developer)
docker compose up --build

# Optional: equal-peer mode (antigravity=peer, claude-code=peer)
AGENT_COLLAB_MODE=peer docker compose up --build

# Optional: custom team member names on your local machine
# AGENT_COLLAB_ROSTER='[{"id":"alice-mgr","role":"manager","vendor":"human"},{"id":"neon-orch","role":"orchestrator","vendor":"antigravity"},{"id":"priya-dev","role":"developer","vendor":"claude-code"}]'
```

*(Host `.env.<agent>` files intentionally omit `AGENT_COLLAB_HOME` so they never overwrite your Windows path with Docker's `/state`; pass `--home docker\runtime` or set `AGENT_COLLAB_HOME` on your host.)*

`bootstrap` automatically creates inside `docker/runtime/` (gitignored):
- Keypairs for `manager`, `orchestrator`, `antigravity`, `claude-code`
- Random strong passwords in `redis_credentials.json`
- Least-privilege Redis 7 `users.acl` (`user default off`, write-only `%W~` peer inboxes)
- Ready-to-use host env files: `.env.manager`, `.env.orchestrator`, `.env.antigravity`, `.env.claude-code`

Then load only the agent's own env vars with one command:
```powershell
collab --home docker/runtime env --agent antigravity --shell powershell
collab --home docker/runtime env --agent claude-code --shell bash
```

---

## 3. Mode B — Team Mode (Multiple People / Laptops)

Each person keeps their **own private key** on their own laptop. The **Manager**
approves everyone's public key before any encrypted messages are accepted.

### Step 1 — Each participant generates their own keypair locally
```bash
collab register --agent alice-dev --role developer --vendor claude-code
collab export-pubkey --agent alice-dev --out alice-dev.pub.json
```
*(Bob does the same with `--agent bob-dev --vendor antigravity`; the Orchestrator with `--role orchestrator`; the Manager with `--role manager`.)*

### Step 2 — Offline exchange (out-of-band)
1. Each teammate sends **only** `<agent_id>.pub.json` to the **Manager** (never `.key.json`!).
2. Verify the `key_id` fingerprint on a quick voice call / trusted DM so nobody can swap a key in transit.

### Step 3 — Manager imports & approves public keys
```bash
collab import-pubkey --file alice-dev.pub.json --approve
collab import-pubkey --file bob-dev.pub.json --approve
collab agents
```
The Manager distributes the approved `*.pub.json` bundles (or a single public
`registry.json`) back to the team so every laptop can encrypt *to* and verify
signatures *from* every approved teammate.

### Step 4 — Admin distributes each user's Redis ACL credentials
1. Admin generates `users.acl` using `generate_acl_file` (one unique random
   password per user, `user default off`).
2. Admin loads `users.acl` on the shared Redis 7 server (bind to VPN / private
   network + TLS in production).
3. Admin gives each teammate **only their own** `AGENT_COLLAB_REDIS_URL` privately.

### Step 5 — Verify E2E connection
```bash
# Alice sends an encrypted + signed task status to Bob
collab --project myproj send --agent alice-dev --to bob-dev \
  --type status --task onboarding-check --status done \
  --data "E2E crypto verified."

# Bob reads, verifies Alice's Ed25519 signature, decrypts, and acks
collab --project myproj inbox --agent bob-dev --ack
```

---

## 4. Rotating or Revoking a Key (Lost Laptop / Leaver)

```bash
# Immediately block the old key on send & receive:
collab revoke --agent alice-dev --reason laptop_lost

# Distribute updated revoked.json (or reload in your central sync).
# To rotate, Alice runs `collab register` again, sends the new .pub.json,
# and Manager imports + approves the new key_id.
```

---

## 5. Temporary Backup Handover (Manager / Orchestrator Away)

```bash
collab delegate --agent alice-dev --role orchestrator --by manager --ttl-minutes 240
```
After 240 minutes, Alice's elevated `orchestrator` role expires automatically.
