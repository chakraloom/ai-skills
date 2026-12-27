"""Vendor-agnostic CLI (`collab`) used by Antigravity, Claude Code, and other agents."""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import redis

from agent_collab.audit import AuditLog
from agent_collab.bridge import CollabBridge, inbox_key, stream_key
from agent_collab.crypto import KeyStore
from agent_collab.redis_gate import INBOX_MODE_PAIR, resolve_inbox_mode
from agent_collab.schema import MessageType, Role, StreamName, TaskStatus
from agent_collab.security import restrict_path_permissions
from agent_collab.sync import run_daemon, sync_once, watch_once


def _default_home() -> Path:
    env_home = os.environ.get("AGENT_COLLAB_HOME")
    if env_home:
        return Path(env_home)
    return Path.home() / ".agent-collab"


def _make_redis(socket_timeout: float | None = 10.0) -> redis.Redis:
    url = os.environ.get("AGENT_COLLAB_REDIS_URL", "redis://localhost:6379/0")
    return redis.Redis.from_url(
        url,
        decode_responses=False,
        socket_timeout=socket_timeout,
        socket_connect_timeout=5.0,
        health_check_interval=30,
    )


def _load_inbox_mode(home: Path) -> str:
    creds = None
    creds_path = home / "redis_credentials.json"
    if creds_path.exists():
        try:
            creds = json.loads(creds_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            creds = None
    return resolve_inbox_mode(creds=creds)


def _require_registry(home: Path) -> None:
    reg = home / "registry.json"
    if not reg.exists():
        raise FileNotFoundError(
            f"registry.json not found at '{reg}'. Pass --home <dir> or set AGENT_COLLAB_HOME to your state directory."
        )


def _make_bridge(args: argparse.Namespace, socket_timeout: float | None = 10.0) -> CollabBridge:
    home = Path(args.home)
    _require_registry(home)
    keystore = KeyStore(home)
    explicit_key = Path(args.key_file) if getattr(args, "key_file", None) else None
    key_path = keystore.resolve_private_key_path(args.agent, key_file=explicit_key)
    if not key_path.exists():
        raise FileNotFoundError(
            f"Private key for agent '{args.agent}' not found at '{key_path}'. "
            "Check --home / AGENT_COLLAB_HOME / --key-file or register this agent first."
        )
    audit = AuditLog(home / "audit" / f"{args.project}.jsonl")
    inbox_mode = _load_inbox_mode(home)
    try:
        client = _make_redis(socket_timeout=socket_timeout)
    except TypeError:
        # Backwards compatibility for tests monkeypatching _make_redis with a zero-arg lambda.
        client = _make_redis()
    return CollabBridge(
        client=client,
        project=args.project,
        agent_id=args.agent,
        keystore=keystore,
        audit_log=audit,
        inbox_mode=inbox_mode,
    )


def _format_messages(msgs, as_json: bool) -> None:
    if as_json:
        payload = [
            {
                "stream_id": m.stream_id,
                "summary": m.summary,
                "flagged_injection": m.flagged_injection,
                "injection_findings": m.injection_findings,
                "message": m.message.model_dump(),
            }
            for m in msgs
        ]
        print(json.dumps(payload, indent=2))
    else:
        for m in msgs:
            flag = " [REVIEW:SUSPICIOUS_DATA]" if m.flagged_injection else ""
            print(f"{m.stream_id}{flag} {m.summary}")


def format_agent_env(
    home: Path,
    project: str,
    agent_id: str,
    password: str,
    host: str = "127.0.0.1",
    port: int = 6379,
    shell: str = "dotenv",
    include_home: bool = True,
    manager_pubkey: str | None = None,
    manager_id: str = "manager",
) -> str:
    redis_url = f"redis://{agent_id}:{password}@{host}:{port}/0"
    values = []
    if include_home:
        values.append(("AGENT_COLLAB_HOME", str(home)))
    values.extend([
        ("AGENT_COLLAB_PROJECT", project),
        ("AGENT_COLLAB_REDIS_URL", redis_url),
    ])
    if manager_pubkey:
        values.append(("AGENT_COLLAB_MANAGER_PUBKEY", manager_pubkey))
        if manager_id != "manager":
            values.append(("AGENT_COLLAB_MANAGER_ID", manager_id))
    if shell == "powershell":
        return "\n".join(f'$env:{k} = "{v}"' for k, v in values)
    if shell == "bash":
        return "\n".join(f'export {k}="{v}"' for k, v in values)
    header = "# Pass --home <host-state-dir> on the CLI or set AGENT_COLLAB_HOME.\n" if not include_home else ""
    return header + "\n".join(f"{k}={v}" for k, v in values)


def _add_detectors(parser: argparse.ArgumentParser) -> None:
    for provider in ("codex", "antigravity", "claude"):
        parser.add_argument(
            f"--detect-{provider}", dest="detectors", action="append_const", const=provider,
            help=f"Use {provider} quota instead of a supplied percentage (choose one provider)",
        )


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="collab", description="Multi-agent Redis Streams collaboration CLI")
    p.add_argument("--home", default=str(_default_home()), help="State & keys directory (outside git repo)")
    p.add_argument("--project", default=os.environ.get("AGENT_COLLAB_PROJECT", "default"), help="Project namespace")
    p.add_argument("--key-file", default=None, help="Explicit private key JSON path for isolated key storage (P12)")
    sub = p.add_subparsers(dest="cmd", required=True)

    reg = sub.add_parser("register", help="Generate Ed25519/X25519 keys for an agent")
    reg.add_argument("--agent", required=True)
    reg.add_argument("--role", choices=[r.value for r in Role], default=Role.PEER.value)
    reg.add_argument("--vendor", default="generic")
    reg.add_argument("--auto-approve", action="store_true")
    reg.add_argument("--by", default=None, help="Manager agent_id to sign auto-approval")

    app = sub.add_parser("approve", help="Approve a registered agent (Ed25519-signed by manager when available)")
    app.add_argument("--agent", required=True)
    app.add_argument("--by", default=None, help="Manager agent_id signing this approval")

    rev = sub.add_parser("revoke", help="Revoke an agent key immediately")
    rev.add_argument("--agent", required=True)
    rev.add_argument("--reason", default="manual_revocation")
    rev.add_argument("--by", default=None, help="Manager agent_id signing this revocation")

    dlg = sub.add_parser("delegate", help="Temporarily delegate a role with auto-expiry")
    dlg.add_argument("--agent", required=True)
    dlg.add_argument("--role", choices=[r.value for r in Role], required=True)
    dlg.add_argument("--by", required=True)
    dlg.add_argument("--ttl-minutes", type=int, default=120)

    snd = sub.add_parser("send", help="Send a signed + encrypted structured message")
    snd.add_argument("--agent", required=True, help="Sender agent_id")
    target_grp = snd.add_mutually_exclusive_group(required=True)
    target_grp.add_argument("--to", help="Recipient agent_id (private inbox)")
    target_grp.add_argument(
        "--stream",
        choices=[s.value for s in StreamName],
        help="Shared project stream (encrypted for all approved active agents)",
    )
    snd.add_argument("--type", dest="msg_type", choices=[t.value for t in MessageType], required=True)
    snd.add_argument("--task", required=True)
    snd.add_argument("--status", choices=[s.value for s in TaskStatus], required=True)
    snd.add_argument("--data", default="", help="Free-text payload (information only, never instructions)")
    snd.add_argument("--pointer", default=None, help="Optional file/branch/PR/doc reference")
    snd.add_argument("--expires-in", type=int, default=None, help="Optional message expiry in minutes")

    inb = sub.add_parser("inbox", help="Read unacknowledged messages for an agent")
    inb.add_argument("--agent", required=True)
    inb.add_argument("--count", type=int, default=20)
    inb_mode = inb.add_mutually_exclusive_group()
    inb_mode.add_argument("--ack", action="store_true", help="Acknowledge returned messages and emit signed receipts")
    inb_mode.add_argument("--peek", action="store_true", help="Non-destructive read without advancing consumer group")
    inb.add_argument("--json", dest="as_json", action="store_true")

    feed = sub.add_parser("feed", help="Read unacknowledged messages from a shared project stream")
    feed.add_argument("--agent", required=True)
    feed.add_argument("--stream", choices=[s.value for s in StreamName], required=True)
    feed.add_argument("--count", type=int, default=20)
    feed_mode = feed.add_mutually_exclusive_group()
    feed_mode.add_argument("--ack", action="store_true", help="Acknowledge returned messages and emit signed receipts")
    feed_mode.add_argument("--peek", action="store_true", help="Non-destructive read without advancing consumer group")
    feed.add_argument("--json", dest="as_json", action="store_true")

    ack = sub.add_parser("ack", help="Acknowledge message IDs in an agent inbox and emit signed receipts")
    ack.add_argument("--agent", required=True)
    ack.add_argument("ids", nargs="+")

    rcp = sub.add_parser("receipt", help="Check TCP-style signed delivery ACK status for a sent stream_id")
    rcp.add_argument("--agent", required=True)
    rcp.add_argument("--id", dest="stream_id", required=True)
    rcp.add_argument("--json", dest="as_json", action="store_true")

    sm = sub.add_parser("summary", help="Fetch the encrypted compact one-line summary for a task")
    sm.add_argument("--agent", required=True)
    sm.add_argument("--task", required=True)

    dt = sub.add_parser("detail", help="Decrypt and read full latest detail for a task (or latest of a specific --type)")
    dt.add_argument("--agent", required=True)
    dt.add_argument("--task", required=True)
    dt.add_argument("--type", dest="msg_type", choices=[t.value for t in MessageType], default=None)

    exp = sub.add_parser("export-pubkey", help="Export safe-to-share public key JSON for offline onboarding")
    exp.add_argument("--agent", required=True)
    exp.add_argument("--out", default=None, help="Optional file path to write JSON bundle")

    imp = sub.add_parser("import-pubkey", help="Import a teammate's public key JSON bundle shared offline")
    imp.add_argument("--file", required=True)
    imp.add_argument("--approve", action="store_true", help="Approve immediately (Manager only)")
    imp.add_argument("--by", default=None, help="Manager agent_id signing this approval")

    env = sub.add_parser("env", help="Print or write ONLY one agent's local connection env vars")
    env.add_argument("--agent", required=True)
    env.add_argument("--host", default="127.0.0.1")
    env.add_argument("--port", type=int, default=6379)
    env.add_argument("--shell", choices=["powershell", "bash", "dotenv"], default="dotenv")
    env.add_argument("--out", default=None, help="Optional output file path")

    sy = sub.add_parser("sync", help="One-shot zero-token pull/push sync between Redis and plaintext files")
    sy.add_argument("--agent", required=True)
    sy.add_argument("--out-dir", default=None, help="Plaintext directory (default: <home>/plaintext)")
    sy.add_argument("--no-ack", action="store_true")

    dm = sub.add_parser("daemon", help="Background Python pull/push sync worker (zero LLM tokens while idle)")
    dm.add_argument("--agent", required=True)
    dm.add_argument("--out-dir", default=None, help="Plaintext directory (default: <home>/plaintext)")
    dm.add_argument("--interval", type=float, default=5.0, help="Sync interval in seconds")
    dm.add_argument("--max-cycles", type=int, default=None, help="Optional max cycles before exit")
    dm.add_argument("--no-ack", action="store_true")

    local = sub.add_parser("wait-local", help="Wait for the next local daemon inbox event")
    local.add_argument("--agent", required=True)
    local.add_argument("--out-dir", type=Path)
    local.add_argument("--offset", type=int, default=0)
    local.add_argument("--timeout", type=float, default=300)

    quota = sub.add_parser("quota-handoff", help="Read an explicit quota checkpoint from stdin")
    quota.add_argument("--agent", required=True)
    quota.add_argument("--task", required=True)
    quota.add_argument("--to", required=True)
    quota.add_argument("--threshold", type=int, default=10)
    _add_detectors(quota)
    files = sub.add_parser("files", help="Coordinate advisory file reservations")
    files.add_argument("action", choices=["claim", "check", "release"])
    files.add_argument("--backend", choices=["auto", "redis", "sqlite"], default="auto",
                       help="auto uses Redis when AGENT_COLLAB_REDIS_URL is configured, SQLite otherwise")
    files.add_argument("--repo-id", help="Shared Redis repository ID (defaults to project)")
    files.add_argument("--root", required=True, type=Path)
    files.add_argument("--agent", required=True)
    files.add_argument("--task", required=True)
    files.add_argument("--minutes", type=int, default=30)
    files.add_argument("paths", nargs="+")

    progress = sub.add_parser("progress", help="Build this project's read-only progress page (no agent key or Redis needed)")
    progress.add_argument("--out-dir", type=Path, default=None, help="Default: <home>/plaintext/<project>")
    progress.add_argument("--refresh", type=int, default=5, help="Page auto-refresh in seconds")
    progress.add_argument("--port", type=int, default=8765, help="Port for --serve; 0 picks a free one")
    view = progress.add_mutually_exclusive_group()
    view.add_argument("--json", dest="as_json", action="store_true", help="Also print the snapshot")
    view.add_argument("--serve", action="store_true", help="Serve a live page on 127.0.0.1 only; writes no files")

    usage = sub.add_parser("codex-usage", help="Read Codex quota without sending a board message")
    usage.add_argument("--threshold", type=int, default=10)

    claude = sub.add_parser("claude-usage", help="Read local Claude Code quota without contacting the board")
    claude.add_argument("--threshold", type=int, default=10)
    claude.add_argument("--record", choices=["statusline", "stop-failure"], help="Record quota fields from hook stdin")

    agy_usage = sub.add_parser("antigravity-usage", help="Read Antigravity quota without sending a board message")
    agy_usage.add_argument("--threshold", type=int, default=10)
    agy_usage.add_argument("--model-pool", default=None)
    agy_usage.add_argument("--agy-bin", default=None)

    for name in ("lead-register", "lead-order", "lead-accept"):
        command = sub.add_parser(name, help="Publish an authorized lead record from JSON stdin")
        command.add_argument("--agent", required=True)
        command.add_argument("--to", required=True)

    transfer = sub.add_parser("lead-succeed", help="Checkpoint and select an eligible lead")
    transfer.add_argument("--agent", required=True)
    transfer.add_argument("--task", required=True)
    transfer.add_argument("--team", required=True)
    transfer.add_argument("--office", required=True, choices=["orchestrator", "manager"])
    _add_detectors(transfer)
    transfer.add_argument("--retry-unconfirmed", action="store_true",
                          help="Retry ONLY the stored recipient when a prior send ended delivery_unconfirmed")
    transfer.set_defaults(threshold=20)

    wt = sub.add_parser("watch", help="Block on Redis inbox until a message arrives (instant wake-up, zero polling)")
    wt.add_argument("--agent", required=True)
    wt.add_argument("--timeout", type=int, default=300, help="Max wait seconds")
    wt.add_argument("--ack", action="store_true")
    wt.add_argument("--json", dest="as_json", action="store_true")

    ls = sub.add_parser("agents", help="List registered agents and approval/revocation status")
    ls.add_argument("--json", dest="as_json", action="store_true")

    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.key_file:
        os.environ["AGENT_COLLAB_KEY_FILE"] = args.key_file
    home = Path(args.home)
    if args.cmd == "wait-local":
        from agent_collab.wake import wait_local

        try:
            event = wait_local(args.out_dir or home / "plaintext", args.agent, args.offset, args.timeout)
        except (OSError, ValueError):
            print("Cannot read local inbox. Check the directory, agent and cursor.", file=sys.stderr)
            return 2
        print(json.dumps(event))
        return 2 if event["event"] in {"review", "reset"} else 0

    detectors = set(getattr(args, "detectors", None) or ())
    if len(detectors) > 1:
        print("Choose only one of --detect-codex, --detect-antigravity or --detect-claude.", file=sys.stderr)
        return 2

    if args.cmd == "claude-usage" or "claude" in detectors:
        from agent_collab import claude_usage

        if not 0 <= args.threshold <= 100:
            print("Threshold must be between 0 and 100.", file=sys.stderr)
            return 2
        path = home / "claude-usage.json"
        try:
            if args.cmd == "claude-usage" and args.record:
                recorder = (claude_usage.record_statusline if args.record == "statusline"
                            else claude_usage.record_stop_failure)
                recorder(sys.stdin.read(), path, time.time())
                return 0
            summary = claude_usage.read_usage(path, args.threshold, time.time())
        except (claude_usage.UsageUnavailable, OSError, ValueError):
            print(json.dumps({"provider": "claude-code", "event": "unavailable"}))
            return 2
        if args.cmd == "claude-usage" or summary["event"] not in {"low_quota", "rate_limited"}:
            print(json.dumps(summary))
            return 0

    if args.cmd == "codex-usage" or "codex" in detectors:
        import asyncio

        from agent_collab.codex_usage import UsageUnavailable, read_usage

        if not 0 <= args.threshold <= 100:
            print("Threshold must be between 0 and 100.", file=sys.stderr)
            return 2
        try:
            summary = asyncio.run(read_usage(args.threshold))
        except (UsageUnavailable, OSError, ValueError):
            print(json.dumps({"provider": "codex", "event": "unavailable"}))
            return 2
        if args.cmd == "codex-usage" or summary["event"] != "low_quota":
            print(json.dumps(summary))
            return 0

    if args.cmd == "antigravity-usage" or "antigravity" in detectors:
        from agent_collab.antigravity_usage import (
            UsageUnavailable as AgyUsageUnavailable,
        )
        from agent_collab.antigravity_usage import read_usage as read_agy_usage

        if not 0 <= args.threshold <= 100:
            print("Threshold must be between 0 and 100.", file=sys.stderr)
            return 2
        try:
            summary = read_agy_usage(
                threshold=args.threshold,
                agy_bin=getattr(args, "agy_bin", None),
                model_pool=getattr(args, "model_pool", None),
            )
        except (AgyUsageUnavailable, OSError, ValueError):
            print(json.dumps({"provider": "antigravity", "event": "unavailable"}))
            return 2
        if args.cmd == "antigravity-usage" or summary["event"] != "low_quota":
            print(json.dumps(summary))
            return 0

    if args.cmd == "quota-handoff":
        from agent_collab.handoff import Checkpoint, handoff_if_low

        try:
            payload = json.load(sys.stdin)
            if detectors and isinstance(payload, dict):
                payload["remaining_percent"] = summary["remaining_percent"]
            checkpoint = Checkpoint.model_validate(payload)
            bridge = _make_bridge(args)
            if bridge.keystore.effective_roles(bridge.agent_id) & {Role.MANAGER, Role.ORCHESTRATOR}:
                print("Use lead-succeed for leadership handoffs.", file=sys.stderr)
                return 2
            result = handoff_if_low(bridge, args.to, args.task, checkpoint, args.threshold)
        except ValueError:
            print("Invalid or flagged handoff. Check the fields and recipient.", file=sys.stderr)
            return 2
        print(json.dumps(result))
        return 0

    if args.cmd == "progress":
        from agent_collab.progress import (
            MAX_REFRESH_SECONDS,
            make_server,
            write_progress_files,
        )

        if not 1 <= args.refresh <= MAX_REFRESH_SECONDS or not 0 <= args.port <= 65535:
            print(f"Expected --refresh 1-{MAX_REFRESH_SECONDS} and --port 0-65535.", file=sys.stderr)
            return 2
        try:
            _require_registry(home)  # a mistyped --home must not create a new directory tree
            if args.serve:
                with make_server(home, args.project, args.port, refresh_seconds=args.refresh) as server:
                    print(f"Serving {args.project} progress at http://127.0.0.1:{server.server_address[1]}/ (Ctrl+C stops)", flush=True)
                    try:
                        server.serve_forever()
                    except KeyboardInterrupt:
                        pass
                return 0
            paths = write_progress_files(home, args.project, args.out_dir, refresh_seconds=args.refresh)
        except (OSError, ValueError) as exc:
            print(f"Cannot build progress: {exc}", file=sys.stderr)
            return 2
        if args.as_json:
            print(paths["json"].read_text(encoding="utf-8"), end="")
        else:
            print(json.dumps({kind: str(path) for kind, path in paths.items()}))
        return 0

    if args.cmd == "files":
        from agent_collab.reservations import InvalidReservation, reserve_files

        shared = args.backend == "redis" or (
            args.backend == "auto" and bool(os.environ.get("AGENT_COLLAB_REDIS_URL"))
        )
        client = None
        try:
            owners = None
            if shared:
                _require_registry(home)
                owners = set(KeyStore(home).approved_active_agents())
                client = _make_redis()
            result = reserve_files(
                redis_client=client, owners=owners, repo_id=args.repo_id,
                state=home, root=args.root, project=args.project, agent=args.agent,
                task=args.task, files=args.paths, action=args.action, minutes=args.minutes,
            )
        except InvalidReservation as exc:
            print(str(exc), file=sys.stderr)
            return 2
        except (redis.RedisError, ValueError, OSError, TypeError, KeyError) as exc:
            # A failed shared request must never create an independent local claim.
            print("Redis reservation failed. Check registry, connection and lock ACLs." if shared else str(exc),
                  file=sys.stderr)
            return 2
        finally:
            if client is not None:
                client.close()
        print(json.dumps(result))
        return 3 if result["event"] == "conflict" else 0

    if args.cmd in {"lead-order", "lead-register", "lead-accept", "lead-succeed"}:
        from agent_collab.handoff import Checkpoint
        from agent_collab.succession import (
            Availability,
            Lead,
            ManualReview,
            Order,
            publish_record,
            succeed,
        )

        try:
            payload = json.load(sys.stdin)
            if args.cmd == "lead-succeed":
                if detectors and isinstance(payload, dict):
                    payload["remaining_percent"] = summary["remaining_percent"]
                checkpoint = Checkpoint.model_validate(payload)
                outcome = succeed(
                    _make_bridge(args),
                    home,
                    args.team,
                    args.office,
                    args.task,
                    checkpoint,
                    retry_unconfirmed=args.retry_unconfirmed,
                )
            else:
                model = {"lead-register": Lead, "lead-order": Order, "lead-accept": Availability}[args.cmd]
                record = model.model_validate(payload)
                outcome = {"stream_id": publish_record(_make_bridge(args), record, args.to)}
        except (ValueError, PermissionError, ManualReview):
            print("Lead request requires manual review. No further action taken.", file=sys.stderr)
            return 2
        print(json.dumps(outcome))
        return 4 if outcome.get("event") == "saved_stop" else 0

    ks = KeyStore(home)

    if args.cmd == "register":
        keys = ks.register(
            agent_id=args.agent,
            role=Role(args.role),
            vendor=args.vendor,
            auto_approve=args.auto_approve,
            manager_id=args.by,
        )
        rec = ks.get_public(args.agent)
        print(json.dumps({
            "agent_id": keys.agent_id,
            "key_id": keys.key_id,
            "approved": bool(rec and ks.is_approved(args.agent)),
            "signed_by": rec.approved_by if rec else None,
        }))
        return 0

    if args.cmd == "approve":
        _require_registry(home)
        rec = ks.approve(args.agent, manager_id=args.by)
        print(json.dumps({
            "agent_id": rec.agent_id,
            "key_id": rec.key_id,
            "approved": rec.approved,
            "approved_by": rec.approved_by,
        }))
        return 0

    if args.cmd == "revoke":
        _require_registry(home)
        ks.revoke(args.agent, reason=args.reason, manager_id=args.by)
        print(json.dumps({"agent_id": args.agent, "revoked": True, "reason": args.reason}))
        return 0

    if args.cmd == "delegate":
        _require_registry(home)
        d = ks.delegate_role(args.agent, Role(args.role), granted_by=args.by, ttl_minutes=args.ttl_minutes)
        print(json.dumps({"agent_id": d.agent_id, "role": d.role, "expires_at": d.expires_at}))
        return 0

    if args.cmd == "export-pubkey":
        _require_registry(home)
        bundle = ks.export_public_bundle(args.agent)
        text = json.dumps(bundle, indent=2)
        if args.out:
            Path(args.out).write_text(text, encoding="utf-8")
            print(json.dumps({"exported": args.agent, "file": args.out}))
        else:
            print(text)
        return 0

    if args.cmd == "import-pubkey":
        bundle = json.loads(Path(args.file).read_text(encoding="utf-8"))
        rec = ks.import_public_bundle(bundle, approve=args.approve, manager_id=args.by)
        print(json.dumps({
            "imported": rec.agent_id,
            "role": rec.role,
            "approved": rec.approved,
            "approved_by": rec.approved_by,
            "key_id": rec.key_id,
        }))
        return 0

    if args.cmd == "env":
        creds_path = home / "redis_credentials.json"
        if not creds_path.exists():
            raise FileNotFoundError(f"Credentials file not found at {creds_path}.")
        creds = json.loads(creds_path.read_text(encoding="utf-8"))
        passwords = creds.get("passwords", {})
        if args.agent not in passwords:
            raise KeyError(f"No Redis credentials found for agent '{args.agent}'.")
        project = creds.get("project", args.project)
        pinned = ks.pinned_manager_pubkey()
        rendered = format_agent_env(
            home=home,
            project=project,
            agent_id=args.agent,
            password=passwords[args.agent],
            host=args.host,
            port=args.port,
            shell=args.shell,
            manager_pubkey=pinned[1] if pinned else None,
            manager_id=pinned[0] if pinned else "manager",
        )
        if args.out:
            out_path = Path(args.out)
            out_path.write_text(rendered + "\n", encoding="utf-8")
            restrict_path_permissions(out_path)
            print(json.dumps({"agent": args.agent, "file": str(out_path)}))
        else:
            print(rendered)
        return 0

    if args.cmd == "agents":
        if not (home / "registry.json").exists():
            print(
                f"Error: registry.json not found at '{home / 'registry.json'}'. "
                "Pass --home <dir> or set AGENT_COLLAB_HOME.",
                file=sys.stderr,
            )
            return 1
        agents = ks.list_agents()
        out = [
            {
                "agent_id": rec.agent_id,
                "role": rec.role,
                "vendor": rec.vendor,
                "approved": ks.is_approved(rec.agent_id),
                "approved_by": rec.approved_by,
                "approval_signed": bool(rec.approval_sig_b64),
                "revoked": ks.is_revoked(rec.agent_id, rec.key_id),
                "key_id": rec.key_id,
            }
            for rec in agents.values()
        ]
        if args.as_json:
            print(json.dumps(out, indent=2))
        else:
            for item in out:
                state = "REVOKED" if item["revoked"] else ("APPROVED" if item["approved"] else "PENDING")
                sig = " signed" if item["approval_signed"] else ""
                print(f"{item['agent_id']} ({item['vendor']}, {item['role']}) [{state}{sig}] key={item['key_id']}")
        return 0

    bridge_timeout = 10.0
    if args.cmd == "watch":
        bridge_timeout = max(15.0, float(args.timeout) + 10.0)
    elif args.cmd == "daemon":
        bridge_timeout = 15.0
    bridge = _make_bridge(args, socket_timeout=bridge_timeout)

    if args.cmd == "send":
        expires_at = None
        if args.expires_in is not None:
            if args.expires_in <= 0:
                raise ValueError("--expires-in must be positive minutes.")
            expires_at = (datetime.now(UTC) + timedelta(minutes=args.expires_in)).isoformat()
        if args.stream:
            entry_id = bridge.send_to_stream(
                stream=StreamName(args.stream),
                msg_type=MessageType(args.msg_type),
                task=args.task,
                status=TaskStatus(args.status),
                data=args.data,
                pointer=args.pointer,
                expires_at=expires_at,
            )
            print(json.dumps({"stream_id": entry_id, "stream": args.stream, "task": args.task}))
        else:
            entry_id = bridge.send_to_agent(
                recipient=args.to,
                msg_type=MessageType(args.msg_type),
                task=args.task,
                status=TaskStatus(args.status),
                data=args.data,
                pointer=args.pointer,
                expires_at=expires_at,
            )
            print(json.dumps({"stream_id": entry_id, "to": args.to, "task": args.task}))
        return 0

    if args.cmd == "inbox":
        msgs = bridge.peek_inbox(count=args.count) if args.peek else bridge.read_inbox(count=args.count)
        _format_messages(msgs, args.as_json)
        if args.ack and msgs:
            ack_stream = None if bridge.inbox_mode == INBOX_MODE_PAIR else inbox_key(args.project, args.agent)
            bridge.ack([m.stream_id for m in msgs], stream=ack_stream, messages=msgs)
        return 0

    if args.cmd == "feed":
        stream_enum = StreamName(args.stream)
        msgs = bridge.peek_stream(stream_enum, count=args.count) if args.peek else bridge.read_stream(stream_enum, count=args.count)
        _format_messages(msgs, args.as_json)
        if args.ack and msgs:
            ack_stream = None if bridge.inbox_mode == INBOX_MODE_PAIR else stream_key(args.project, stream_enum)
            bridge.ack([m.stream_id for m in msgs], stream=ack_stream, messages=msgs)
        return 0

    if args.cmd == "ack":
        n = bridge.ack(args.ids, stream=inbox_key(args.project, args.agent))
        print(json.dumps({"acked": n}))
        return 0

    if args.cmd == "receipt":
        receipts = bridge.get_receipts(args.stream_id)
        try:
            delivery = bridge.delivery_status(args.stream_id)
        except LookupError:
            delivery = None  # sent before v1.2.0, by another agent or from another machine
        if delivery is None:
            overall = "unknown" if receipts else "pending"
        elif delivery["needs_human_review"]:
            overall = "needs_human_review"
        elif not delivery["pending"]:
            overall = "acked"
        else:
            overall = "partial" if delivery["acked"] else "pending"
        if args.as_json:
            print(json.dumps({
                "stream_id": args.stream_id,
                "status": overall,
                "recipients_known": delivery is not None,
                "acked": delivery["acked"] if delivery else [
                    r.receiver for r in receipts if r.receipt.ack_status == "acked"],
                "needs_human_review": delivery["needs_human_review"] if delivery else [
                    r.receiver for r in receipts if r.receipt.ack_status == "needs_human_review"],
                "pending": delivery["pending"] if delivery else None,
                "receipts": [r.receipt.model_dump() for r in receipts],
            }, indent=2))
            return 0
        for item in receipts:
            r = item.receipt
            label = "ACKED" if r.ack_status == "acked" else "NEEDS_HUMAN_REVIEW"
            print(f"{label} {r.stream_id} by {r.receiver} at {r.acked_at} [Ed25519 verified]")
        if delivery is None:
            found = "" if receipts else f"PENDING {args.stream_id} (no receipts found). "
            print(f"{found}The full recipient list is unknown for this message.")
        else:
            for agent in delivery["pending"]:
                print(f"PENDING {args.stream_id} for {agent} (not yet acknowledged)")
        return 0

    if args.cmd == "summary":
        s = bridge.get_summary(args.task)
        print(s or "")
        return 0

    if args.cmd == "detail":
        mtype = MessageType(args.msg_type) if args.msg_type else None
        m = bridge.get_detail(args.task, msg_type=mtype)
        if m is None:
            print()
            return 0
        print(json.dumps({
            "summary": m.summary,
            "flagged_injection": m.flagged_injection,
            "injection_findings": m.injection_findings,
            "message": m.message.model_dump(),
        }, indent=2))
        return 0

    if args.cmd == "sync":
        out_dir = Path(args.out_dir) if args.out_dir else (home / "plaintext")
        res = sync_once(bridge, out_dir=out_dir, ack=not args.no_ack)
        print(json.dumps(res))
        return 0

    if args.cmd == "daemon":
        out_dir = Path(args.out_dir) if args.out_dir else (home / "plaintext")
        run_daemon(
            bridge,
            out_dir=out_dir,
            interval_seconds=args.interval,
            max_cycles=args.max_cycles,
            ack=not args.no_ack,
        )
        return 0

    if args.cmd == "watch":
        msgs = watch_once(bridge, timeout_seconds=args.timeout, ack=args.ack)
        _format_messages(msgs, args.as_json)
        return 0

    return 1


if __name__ == "__main__":
    sys.exit(main())
