"""First-run bootstrap: generates PyNaCl keys, Manager-signed approvals, Redis 7 ACLs,
random passwords, and host-safe per-agent env files.

Supports:
- `AGENT_COLLAB_MODE=roles` (default) or `peer`
- Optional `AGENT_COLLAB_ROSTER` JSON array for custom team member names, e.g.:
  [{"id": "alice-mgr", "role": "manager", "vendor": "human"},
   {"id": "neon-orch", "role": "orchestrator", "vendor": "antigravity"},
   {"id": "helium-dev", "role": "developer", "vendor": "antigravity"},
   {"id": "claude-dev", "role": "developer", "vendor": "claude-code"}]

No secrets are hard-coded in the repository. Everything is written to the
runtime state directory (default: /state in Docker or ~/.agent-collab locally).
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from agent_collab.acl import AclUserSpec, generate_acl_file, generate_default_passwords
from agent_collab.redis_gate import resolve_inbox_mode
from agent_collab.cli import format_agent_env
from agent_collab.crypto import KeyStore
from agent_collab.schema import Role
from agent_collab.security import restrict_path_permissions

VALID_MODES = ("roles", "peer")


def _agent_specs(mode: str, roster_json: str | None = None) -> list[tuple[str, Role, str]]:
    if roster_json:
        parsed = json.loads(roster_json)
        return [(item["id"], Role(item["role"]), item.get("vendor", "generic")) for item in parsed]
    if mode not in VALID_MODES:
        raise ValueError(f"Invalid AGENT_COLLAB_MODE '{mode}'; expected one of {VALID_MODES}.")
    worker_role = Role.DEVELOPER if mode == "roles" else Role.PEER
    return [
        ("manager", Role.MANAGER, "human-or-agent"),
        ("orchestrator", Role.ORCHESTRATOR, "antigravity"),
        ("antigravity", worker_role, "antigravity"),
        ("claude-code", worker_role, "claude-code"),
    ]


def _write_agent_env_files(
    state_dir: Path,
    project: str,
    agent_ids: list[str],
    passwords: dict[str, str],
    manager_pubkey: str | None = None,
    manager_id: str = "manager",
) -> None:
    for agent_id in agent_ids:
        env_path = state_dir / f".env.{agent_id}"
        # Fix #7 + P5b: omit AGENT_COLLAB_HOME=/state and pin AGENT_COLLAB_MANAGER_PUBKEY out-of-band.
        content = format_agent_env(
            home=state_dir,
            project=project,
            agent_id=agent_id,
            password=passwords[agent_id],
            host="127.0.0.1",
            port=6379,
            shell="dotenv",
            include_home=False,
            manager_pubkey=manager_pubkey,
            manager_id=manager_id,
        )
        env_path.write_text(content + "\n", encoding="utf-8")
        restrict_path_permissions(env_path)


def _migrate_legacy_flat_keys(ks: KeyStore, agent_ids: list[str], manager_id: str | None) -> None:
    """Move legacy flat `keys/<agent>.key.json` into isolated per-agent subdirs (P12)."""
    for aid in agent_ids:
        if aid == manager_id:
            continue
        legacy = ks.keys_dir / f"{aid}.key.json"
        if legacy.exists():
            dest_dir = ks.keys_dir / aid
            dest_dir.mkdir(parents=True, exist_ok=True)
            restrict_path_permissions(dest_dir)
            dest = dest_dir / f"{aid}.key.json"
            if not dest.exists():
                dest.write_text(legacy.read_text(encoding="utf-8"), encoding="utf-8")
            restrict_path_permissions(dest)
            legacy.unlink(missing_ok=True)
        else:
            dest = ks.agent_key_path(aid)
            if dest.exists():
                restrict_path_permissions(dest.parent)
                restrict_path_permissions(dest)


def _lock_runtime_permissions(state_dir: Path, ks: KeyStore, creds_path: Path) -> None:
    """Enforce owner-only permissions across keys, offline manager key, plaintext, and creds (S7)."""
    restrict_path_permissions(ks.keys_dir)
    offline_dir = state_dir / "manager_offline"
    if offline_dir.exists():
        restrict_path_permissions(offline_dir)
        for kf in offline_dir.glob("*.key.json"):
            restrict_path_permissions(kf)
    plaintext_dir = state_dir / "plaintext"
    if plaintext_dir.exists():
        restrict_path_permissions(plaintext_dir)
        for item in plaintext_dir.iterdir():
            if item.is_file():
                restrict_path_permissions(item)
    if creds_path.exists():
        restrict_path_permissions(creds_path)


def bootstrap(
    state_dir: Path,
    project: str = "demo",
    mode: str = "roles",
    roster_json: str | None = None,
    inbox_mode: str | None = None,
) -> dict:
    state_dir.mkdir(parents=True, exist_ok=True)
    acl_path = state_dir / "users.acl"
    creds_path = state_dir / "redis_credentials.json"

    agents = _agent_specs(mode, roster_json=roster_json)
    agent_ids = [a[0] for a in agents]

    # Pick the manager agent to Ed25519-sign all approvals (Fix #6).
    manager_id = next((aid for aid, role, _ in agents if role == Role.MANAGER), None)

    ks = KeyStore(state_dir)
    # Register manager first so its key can sign every subsequent approval.
    ordered = sorted(agents, key=lambda a: 0 if a[0] == manager_id else 1)
    for agent_id, role, vendor in ordered:
        if ks.get_public(agent_id) is None:
            ks.register(agent_id=agent_id, role=role, vendor=vendor, auto_approve=False)

    # Migrate any legacy flat keys into per-agent subdirs before signing/locking (P12).
    _migrate_legacy_flat_keys(ks, agent_ids, manager_id)

    # Ensure every agent in registry is approved AND signed by manager (using offline key if already isolated).
    offline_mgr_key = state_dir / "manager_offline" / f"{manager_id}.key.json" if manager_id else None
    prev_env_key = os.environ.get("AGENT_COLLAB_KEY_FILE")
    try:
        if manager_id and offline_mgr_key and offline_mgr_key.exists() and not ks.has_private_key(manager_id):
            os.environ["AGENT_COLLAB_KEY_FILE"] = str(offline_mgr_key)
        for agent_id, _, _ in ordered:
            rec = ks.get_public(agent_id)
            if rec and (not rec.approved or (manager_id and not rec.approval_sig_b64)):
                ks.approve(agent_id, manager_id=manager_id)
    finally:
        if prev_env_key is None:
            os.environ.pop("AGENT_COLLAB_KEY_FILE", None)
        else:
            os.environ["AGENT_COLLAB_KEY_FILE"] = prev_env_key

    # Pin the Manager root public key so rogue self-signed managers in registry.json are rejected (P5).
    if manager_id and not ks.manager_pub_path.exists():
        ks.pin_manager_key(manager_id)

    # Isolate the Manager private key out of `keys/` into `manager_offline/` (P12).
    if manager_id and (
        ks.agent_key_path(manager_id).exists()
        or (ks.keys_dir / f"{manager_id}.key.json").exists()
        or (state_dir / "manager_offline" / f"{manager_id}.key.json").exists()
    ):
        ks.isolate_manager_key(manager_id)

    pinned = ks.pinned_manager_pubkey()
    pinned_id = pinned[0] if pinned else (manager_id or "manager")
    pinned_pub = pinned[1] if pinned else None

    if creds_path.exists():
        creds = json.loads(creds_path.read_text(encoding="utf-8"))
        creds.setdefault("mode", mode)
        # R4 (A19-A21): explicit arg/env wins, else keep the recorded mode, else legacy.
        resolved_inbox_mode = resolve_inbox_mode(inbox_mode, creds)
        if creds.get("inbox_mode") != resolved_inbox_mode:
            creds["inbox_mode"] = resolved_inbox_mode
            changed_mode = True
        else:
            changed_mode = False
        active_agents = _agent_specs(creds["mode"], roster_json=roster_json)
        # Ensure any newly added roster members also get random Redis passwords.
        changed = changed_mode
        for aid, _, _ in active_agents:
            if aid not in creds["passwords"]:
                creds["passwords"].update(generate_default_passwords([aid]))
                changed = True
        if changed:
            creds_path.write_text(json.dumps(creds, indent=2), encoding="utf-8")
        specs = [
            AclUserSpec(
                username=agent_id,
                password=creds["passwords"][agent_id],
                role=role,
                project=creds["project"],
                inbox_mode=creds["inbox_mode"],
            )
            for agent_id, role, _ in active_agents
        ]
        # Regenerate hardened users.acl from existing passwords without resetting keys.
        generate_acl_file(specs, acl_path, admin_password=creds["passwords"]["root"])
        _write_agent_env_files(
            state_dir,
            creds["project"],
            [a[0] for a in active_agents],
            creds["passwords"],
            manager_pubkey=pinned_pub,
            manager_id=pinned_id,
        )
        _lock_runtime_permissions(state_dir, ks, creds_path)
        return creds

    names = ["root"] + agent_ids
    passwords = generate_default_passwords(names)
    resolved_inbox_mode = resolve_inbox_mode(inbox_mode)
    specs = [
        AclUserSpec(username=agent_id, password=passwords[agent_id], role=role, project=project, inbox_mode=resolved_inbox_mode)
        for agent_id, role, _ in agents
    ]
    generate_acl_file(specs, acl_path, admin_password=passwords["root"])

    creds = {"project": project, "mode": mode, "inbox_mode": resolved_inbox_mode, "passwords": passwords}
    creds_path.write_text(json.dumps(creds, indent=2), encoding="utf-8")

    _write_agent_env_files(
        state_dir,
        project,
        agent_ids,
        passwords,
        manager_pubkey=pinned_pub,
        manager_id=pinned_id,
    )
    _lock_runtime_permissions(state_dir, ks, creds_path)
    return creds


def main() -> None:
    state_dir = Path(os.environ.get("AGENT_COLLAB_HOME", "/state"))
    project = os.environ.get("AGENT_COLLAB_PROJECT", "demo")
    mode = os.environ.get("AGENT_COLLAB_MODE", "roles")
    roster_json = os.environ.get("AGENT_COLLAB_ROSTER")
    creds = bootstrap(state_dir, project=project, mode=mode, roster_json=roster_json)
    print(
        f"Bootstrap complete: keys (Manager-signed approvals), Redis 7 ACLs, and host-safe .env.<agent> files ready in "
        f"{state_dir} (project={project}, mode={mode}, inbox_mode={creds.get('inbox_mode')})."
    )


if __name__ == "__main__":
    main()
