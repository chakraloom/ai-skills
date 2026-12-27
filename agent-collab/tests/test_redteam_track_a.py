"""Antigravity red-team pen-test of Claude Code's Track A (`redis_gate.py`, `acl.py`,
`docker-compose.yml`, `bootstrap.py`) + end-to-end `CollabBridge(inbox_mode="pair")` tests
+ regression test for the `collab watch` >5s `socket_timeout` bug.

Destructive Redis checks run ONLY against a throwaway `redis:7-alpine` container.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import socket
import subprocess
import time
import uuid
from pathlib import Path

import fakeredis
import pytest
import redis

from agent_collab import cli
from agent_collab.acl import AclUserSpec, generate_acl_file, generate_default_passwords
from agent_collab.audit import AuditLog
from agent_collab.bridge import CollabBridge, inbox_key, detail_key, summary_key
from agent_collab.crypto import KeyStore
from agent_collab.redis_gate import (
    INBOX_MODE_LEGACY,
    INBOX_MODE_PAIR,
    pair_inbox_key,
    resolve_inbox_mode,
    safe_xadd,
    shared_sender_stream_key,
)
from agent_collab.schema import MessageType, Role, StreamName, TaskStatus
from agent_collab.sync import watch_once

REPO = Path(__file__).resolve().parents[1]
MAX_ID = "18446744073709551615-18446744073709551615"
P = "demo"


def _docker_ok() -> bool:
    if os.environ.get("AGENT_COLLAB_SKIP_DOCKER_TESTS") == "1" or not shutil.which("docker"):
        return False
    try:
        return subprocess.run(["docker", "info"], capture_output=True, timeout=20).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


docker_only = pytest.mark.skipif(not _docker_ok(), reason="Docker not available")


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _denied(fn) -> bool:
    try:
        fn()
    except redis.exceptions.NoPermissionError:
        return True
    except redis.exceptions.ResponseError as exc:
        return "NOPERM" in str(exc) or "No permissions" in str(exc)
    return False


@pytest.fixture(scope="module")
def rt_redis(tmp_path_factory):
    if not _docker_ok():
        pytest.skip("Docker not available")
    state = tmp_path_factory.mktemp("rt_track_a")
    users = ["manager", "orchestrator", "antigravity", "claude-code"]
    roles = {
        "manager": Role.MANAGER,
        "orchestrator": Role.ORCHESTRATOR,
        "antigravity": Role.DEVELOPER,
        "claude-code": Role.DEVELOPER,
    }
    pw = generate_default_passwords(users + ["root"])
    generate_acl_file(
        [AclUserSpec(u, pw[u], roles[u], P, inbox_mode=INBOX_MODE_PAIR) for u in users],
        state / "users.acl",
        admin_password=pw["root"],
    )
    name = f"rt-tracka-{uuid.uuid4().hex[:8]}"
    port = _free_port()
    cmd = [
        "docker", "run", "-d", "--rm", "--name", name, "-p", f"127.0.0.1:{port}:6379",
        "-v", f"{state}:/state:ro", "redis:7-alpine",
        "redis-server", "--aclfile", "/state/users.acl",
        "--proto-max-bulk-len", "1mb",
        "--client-query-buffer-limit", "4mb",
        "--maxmemory", "256mb",
        "--maxmemory-policy", "noeviction",
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    if res.returncode != 0:
        pytest.skip(f"could not start redis container: {res.stderr.strip()[:200]}")

    def conn(user, socket_timeout=10.0):
        return redis.Redis(
            host="127.0.0.1",
            port=port,
            username=user,
            password=pw[user],
            socket_timeout=socket_timeout,
            decode_responses=False,
        )

    root = conn("root")
    for _ in range(60):
        try:
            root.ping()
            break
        except redis.exceptions.ConnectionError:
            time.sleep(0.25)
    try:
        yield conn, port, pw
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=60)


@docker_only
def test_rt1_pair_mode_cross_stream_attacks_and_glob_tricks(rt_redis, tmp_path):
    conn, _, _ = rt_redis
    root, attacker, victim, cc = conn("root"), conn("antigravity"), conn("orchestrator"), conn("claude-code")
    victim_from_cc = pair_inbox_key(P, "orchestrator", "claude-code")
    safe_xadd(cc, victim_from_cc, {"envelope": "unread"})
    victim.xgroup_create(victim_from_cc, "orchestrator", id="0", mkstream=True)

    # Cross-stream XADD/trim/brick/XGROUP/XACK all denied.
    assert _denied(lambda: attacker.xadd(victim_from_cc, {"envelope": "x"}, maxlen=0, approximate=False))
    assert _denied(lambda: attacker.xadd(victim_from_cc, {"envelope": "x"}, minid="9999999999999-0", approximate=False))
    assert _denied(lambda: attacker.xadd(victim_from_cc, {"envelope": "x"}, id=MAX_ID))
    assert _denied(lambda: attacker.xgroup_create(victim_from_cc, "evil", id="0"))
    assert _denied(lambda: attacker.xgroup_destroy(victim_from_cc, "orchestrator"))
    assert _denied(lambda: attacker.xgroup_setid(victim_from_cc, "orchestrator", "$"))
    assert _denied(lambda: attacker.xack(victim_from_cc, "orchestrator", "0-0"))
    assert _denied(lambda: attacker.xadd(f"{P}:agent:orchestrator", {"envelope": "legacy"}))
    assert _denied(lambda: attacker.xadd(shared_sender_stream_key(P, "discussion", "claude-code"), {"envelope": "x"}))

    # Glob-trick orphan key: writable by %W~demo:agent:*:from:antigravity, NEVER read by bridge.
    glob_key = "demo:agent:orchestrator:from:claude-code:from:antigravity"
    safe_xadd(attacker, glob_key, {"envelope": "spoof"})
    assert root.xlen(glob_key) == 1

    ks = KeyStore(tmp_path / "glob_ks")
    for uid, role in (("manager", Role.MANAGER), ("orchestrator", Role.ORCHESTRATOR), ("antigravity", Role.DEVELOPER), ("claude-code", Role.DEVELOPER)):
        ks.register(uid, role=role, auto_approve=True, manager_id="manager")
    orch_bridge = CollabBridge(victim, project=P, agent_id="orchestrator", keystore=ks, inbox_mode=INBOX_MODE_PAIR)
    assert glob_key not in orch_bridge._pair_inbox_keys()


@docker_only
def test_rt2_oversight_cannot_damage_developer_streams(rt_redis):
    conn, _, _ = rt_redis
    mgr, orch, dev = conn("manager"), conn("orchestrator"), conn("claude-code")
    dev_pair = pair_inbox_key(P, "antigravity", "claude-code")
    dev_shared = shared_sender_stream_key(P, "implementation", "claude-code")
    safe_xadd(dev, dev_pair, {"envelope": "dev-dm"})
    safe_xadd(dev, dev_shared, {"envelope": "dev-status"})

    for oversight in (mgr, orch):
        assert oversight.xrange(dev_pair)
        assert oversight.xrange(dev_shared)
        for key in (dev_pair, dev_shared):
            assert _denied(lambda k=key, o=oversight: o.xadd(k, {"envelope": "x"}, maxlen=0, approximate=False))
            assert _denied(lambda k=key, o=oversight: o.xadd(k, {"envelope": "x"}, id=MAX_ID))
            assert _denied(lambda k=key, o=oversight: o.xtrim(k, maxlen=0))
            assert _denied(lambda k=key, o=oversight: o.xgroup_destroy(k, "antigravity"))


@docker_only
def test_rt3_client_subcommand_exhaustive_sweep(rt_redis):
    conn, _, _ = rt_redis
    dev = conn("claude-code")
    assert isinstance(dev.client_id(), int)
    assert dev.ping()

    denied_cmds = [
        ("SETNAME", "orchestrator"),
        ("GETNAME",),
        ("TRACKING", "on"),
        ("TRACKINGINFO",),
        ("CACHING", "yes"),
        ("NO-EVICT", "on"),
        ("NO-TOUCH", "on"),
        ("LIST",),
        ("KILL", "TYPE", "normal"),
        ("PAUSE", "100"),
        ("UNBLOCK", "1"),
        ("INFO",),
    ]
    for args in denied_cmds:
        assert _denied(lambda a=args: dev.execute_command("CLIENT", *a)), f"Expected CLIENT {args[0]} denied!"


@docker_only
def test_rt4_size_caps_and_pipeline_buffer(rt_redis):
    conn, _, _ = rt_redis
    root, dev = conn("root"), conn("claude-code")
    own = pair_inbox_key(P, "manager", "claude-code")

    with pytest.raises(redis.exceptions.RedisError):
        safe_xadd(conn("claude-code"), own, {"envelope": "A" * (2 * 1024 * 1024)})
    with pytest.raises(redis.exceptions.RedisError):
        conn("claude-code").set(f"{P}:summary:huge", "A" * (2 * 1024 * 1024))

    # 5 MB pipeline batch hits query buffer / bulk limit cleanly.
    pipe = conn("claude-code").pipeline(transaction=False)
    for i in range(10):
        pipe.xadd(own, {"envelope": "B" * (512 * 1024)}, id="*")
    try:
        pipe.execute()
    except redis.exceptions.RedisError:
        pass
    # Server must remain healthy after oversized attempt.
    assert root.ping() is True
    mem_cfg = root.config_get("maxmemory")
    assert int(mem_cfg["maxmemory"]) == 256 * 1024 * 1024
    assert root.config_get("maxmemory-policy")["maxmemory-policy"] == "noeviction"


def test_rt5_bootstrap_mode_switching_and_corrupt_creds(tmp_path, monkeypatch):
    monkeypatch.delenv("AGENT_COLLAB_INBOX_MODE", raising=False)
    monkeypatch.delenv("AGENT_COLLAB_KEY_FILE", raising=False)
    spec = importlib.util.spec_from_file_location("bootstrap_rt", REPO / "docker" / "bootstrap.py")
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)

    c1 = mod.bootstrap(tmp_path, project=P, mode="roles", inbox_mode=INBOX_MODE_LEGACY)
    c2 = mod.bootstrap(tmp_path, project=P, mode="roles", inbox_mode=INBOX_MODE_PAIR)
    c3 = mod.bootstrap(tmp_path, project=P, mode="roles", inbox_mode=INBOX_MODE_LEGACY)
    assert c1["passwords"] == c2["passwords"] == c3["passwords"]
    assert c1["inbox_mode"] == INBOX_MODE_LEGACY
    assert c2["inbox_mode"] == INBOX_MODE_PAIR
    assert c3["inbox_mode"] == INBOX_MODE_LEGACY

    # Hand-edited invalid inbox_mode MUST fail closed.
    creds_path = tmp_path / "redis_credentials.json"
    bad = json.loads(creds_path.read_text(encoding="utf-8"))
    bad["inbox_mode"] = "bogus"
    creds_path.write_text(json.dumps(bad), encoding="utf-8")
    with pytest.raises(ValueError, match="Invalid inbox mode"):
        resolve_inbox_mode(creds=bad)


@docker_only
def test_rt6_bridge_pair_mode_e2e_on_real_redis(rt_redis, tmp_path):
    conn, _, _ = rt_redis
    root = conn("root")
    ks = KeyStore(tmp_path / "pair_e2e")
    for uid, role in (("manager", Role.MANAGER), ("orchestrator", Role.ORCHESTRATOR), ("antigravity", Role.DEVELOPER), ("claude-code", Role.DEVELOPER)):
        ks.register(uid, role=role, vendor=uid, auto_approve=True, manager_id="manager")
    audit = AuditLog(tmp_path / "pair_e2e" / "audit" / f"{P}.jsonl")
    b = {
        uid: CollabBridge(conn(uid), project=P, agent_id=uid, keystore=ks, audit_log=audit, inbox_mode=INBOX_MODE_PAIR)
        for uid in ("manager", "orchestrator", "antigravity", "claude-code")
    }

    # 1. DM send -> peek -> read -> ack -> verified receipt.
    dm_id = b["orchestrator"].send_to_agent(
        recipient="claude-code",
        msg_type=MessageType.TASK,
        task="rt6-dm",
        status=TaskStatus.OPEN,
        data="Pair mode DM task.",
    )
    assert len(b["claude-code"].peek_inbox()) == 1
    dm_msgs = b["claude-code"].read_inbox()
    assert len(dm_msgs) == 1
    assert dm_msgs[0].stream == pair_inbox_key(P, "claude-code", "orchestrator")
    b["claude-code"].ack([dm_msgs[0].stream_id], messages=dm_msgs)
    assert b["claude-code"].peek_inbox() == []
    assert any(r.receiver == "claude-code" for r in b["orchestrator"].get_receipts(dm_id))

    # 2. Shared stream broadcast -> cursor-based peek & read (no XREADGROUP needed!).
    old_summary = root.get(summary_key(P, "rt6-dm"))
    old_detail = root.get(detail_key(P, "rt6-dm"))
    time.sleep(0.02)
    b["claude-code"].send_to_stream(
        stream=StreamName.IMPLEMENTATION,
        msg_type=MessageType.STATUS,
        task="rt6-dm",
        status=TaskStatus.READY_FOR_REVIEW,
        data="Done via pair shared slice.",
    )
    assert len(b["orchestrator"].peek_stream(StreamName.IMPLEMENTATION)) == 1
    feed = b["orchestrator"].read_stream(StreamName.IMPLEMENTATION)
    assert len(feed) == 1
    assert feed[0].stream == shared_sender_stream_key(P, StreamName.IMPLEMENTATION, "claude-code")
    b["orchestrator"].ack([feed[0].stream_id], messages=feed)
    assert b["orchestrator"].peek_stream(StreamName.IMPLEMENTATION) == []
    assert b["orchestrator"].read_stream(StreamName.IMPLEMENTATION) == []

    # 3. Rollback blocked in pair mode too.
    root.set(summary_key(P, "rt6-dm"), old_summary)
    root.set(detail_key(P, "rt6-dm"), old_detail)
    assert b["orchestrator"].get_summary("rt6-dm") is None
    assert b["orchestrator"].get_detail("rt6-dm") is None

    # 4. Legacy inbox message written by root during migration is still drained by pair-mode reader.
    legacy_b = CollabBridge(root, project=P, agent_id="orchestrator", keystore=ks, inbox_mode=INBOX_MODE_LEGACY)
    legacy_b.send_to_agent(
        recipient="antigravity",
        msg_type=MessageType.TASK,
        task="rt6-legacy-drain",
        status=TaskStatus.OPEN,
        data="Legacy migration task.",
    )
    drained = b["antigravity"].read_inbox()
    assert any(m.message.task == "rt6-legacy-drain" for m in drained)
    assert any(m.stream == inbox_key(P, "antigravity") for m in drained)


def test_rt7_watch_timeout_exceeding_5s_does_not_crash(tmp_path):
    ks = KeyStore(tmp_path / "watch_ks")
    ks.register("manager", role=Role.MANAGER, auto_approve=True, manager_id="manager")
    ks.register("dev-a", role=Role.DEVELOPER, auto_approve=True, manager_id="manager")
    r = fakeredis.FakeRedis()
    b = CollabBridge(r, project=P, agent_id="dev-a", keystore=ks, inbox_mode=INBOX_MODE_PAIR)

    # Track block_ms passed down -> must be chunked <= 5000ms so socket_timeout=5 never triggers.
    seen_blocks = []
    orig_read = b.read_inbox

    def spy_read(count=20, block_ms=0, group=None, consumer=None):
        seen_blocks.append(block_ms)
        if len(seen_blocks) == 3:
            # Deliver a message on the 3rd chunk so the test exits immediately instead of waiting 12s.
            mgr_b = CollabBridge(r, project=P, agent_id="manager", keystore=ks, inbox_mode=INBOX_MODE_PAIR)
            mgr_b.send_to_agent("dev-a", MessageType.TASK, "rt7-wake", TaskStatus.OPEN, data="wake")
            return orig_read(count=count, block_ms=0, group=group, consumer=consumer)
        return []

    b.read_inbox = spy_read  # type: ignore[method-assign]
    got = watch_once(b, timeout_seconds=12, ack=False)
    assert len(got) == 1 and got[0].message.task == "rt7-wake"
    assert len(seen_blocks) == 3 and all(ms <= 5000 for ms in seen_blocks)

    # Also verify cli._make_redis forwards socket_timeout cleanly.
    client = cli._make_redis(socket_timeout=25.0)
    assert client.connection_pool.connection_kwargs["socket_timeout"] == 25.0
    assert client.connection_pool.connection_kwargs["health_check_interval"] == 30
