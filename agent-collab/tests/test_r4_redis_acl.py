"""Round 4 Track A: Redis-side hardening (A19/A20/A21 pair streams, A22/A23 size caps, A24/A26 CLIENT).

Unit tests always run. Integration tests start a throwaway `redis:7-alpine` container with the
generated users.acl and the exact redis-server flags from docker-compose.yml; they are skipped when
Docker is unavailable (set AGENT_COLLAB_SKIP_DOCKER_TESTS=1 to force-skip).
"""

from __future__ import annotations

import os
import re
import shutil
import socket
import subprocess
import time
import uuid
from pathlib import Path

import pytest
import redis

from agent_collab.acl import AclUserSpec, generate_acl_file, generate_default_passwords
from agent_collab.redis_gate import (
    INBOX_MODE_LEGACY,
    INBOX_MODE_PAIR,
    acl_key_selectors,
    pair_inbox_key,
    pair_inbox_keys_for,
    resolve_inbox_mode,
    safe_xadd,
    shared_cursor_key,
    shared_sender_stream_key,
    stream_id_is_bricking,
)
from agent_collab.schema import Role

REPO = Path(__file__).resolve().parents[1]
MAX_ID = "18446744073709551615-18446744073709551615"
P = "demo"


# ---------------------------------------------------------------- unit: key contract
def test_pair_and_shared_key_contract():
    assert pair_inbox_key(P, "orchestrator", "claude-code") == "demo:agent:orchestrator:from:claude-code"
    assert shared_sender_stream_key(P, "discussion", "claude-code") == "demo:discussion:from:claude-code"
    assert shared_cursor_key(P, "orchestrator", "implementation", "claude-code") == (
        "demo:seen:orchestrator:cursor:implementation:claude-code"
    )
    assert pair_inbox_keys_for(P, "orchestrator", ["b", "a", "a"]) == [
        "demo:agent:orchestrator:from:a",
        "demo:agent:orchestrator:from:b",
    ]


@pytest.mark.parametrize("bad", ["a:b", "x:from:y", "", "../etc", "a b", "*"])
def test_key_helpers_reject_ids_that_could_collide_or_glob(bad):
    with pytest.raises(ValueError):
        pair_inbox_key(P, bad, "claude-code")
    with pytest.raises(ValueError):
        pair_inbox_key(P, "orchestrator", bad)


def test_shared_stream_name_is_validated():
    with pytest.raises(ValueError):
        shared_sender_stream_key(P, "agent", "claude-code")


def test_resolve_inbox_mode_precedence(monkeypatch):
    monkeypatch.delenv("AGENT_COLLAB_INBOX_MODE", raising=False)
    assert resolve_inbox_mode() == INBOX_MODE_LEGACY
    assert resolve_inbox_mode(creds={"inbox_mode": "pair"}) == INBOX_MODE_PAIR
    monkeypatch.setenv("AGENT_COLLAB_INBOX_MODE", "legacy")
    assert resolve_inbox_mode(creds={"inbox_mode": "pair"}) == INBOX_MODE_LEGACY
    assert resolve_inbox_mode("pair") == INBOX_MODE_PAIR
    with pytest.raises(ValueError):
        resolve_inbox_mode("open")


def test_stream_id_bricking_detector():
    now = int(time.time() * 1000)
    assert stream_id_is_bricking(MAX_ID)
    assert stream_id_is_bricking(f"{now + 3 * 86_400_000}-0", now_ms=now)
    assert not stream_id_is_bricking(f"{now}-5", now_ms=now)
    assert stream_id_is_bricking("garbage")


def test_safe_xadd_never_passes_trim_or_explicit_id():
    calls = []

    class Spy:
        def xadd(self, key, fields, **kw):
            calls.append((key, fields, kw))
            return b"1-0"

    safe_xadd(Spy(), "demo:agent:x:from:y", {"envelope": "e"})
    assert calls == [("demo:agent:x:from:y", {"envelope": "e"}, {"id": "*"})]


# ---------------------------------------------------------------- unit: ACL lines
def _line(role, mode, user="dev1"):
    return AclUserSpec(user, "pw", role, P, inbox_mode=mode).to_acl_line()


@pytest.mark.parametrize("role", [Role.MANAGER, Role.ORCHESTRATOR, Role.DEVELOPER, Role.PEER])
@pytest.mark.parametrize("mode", [INBOX_MODE_LEGACY, INBOX_MODE_PAIR])
def test_client_narrowed_everywhere(role, mode):
    line = _line(role, mode)
    assert "+client|setinfo +client|id" in line
    assert re.search(r"\+client(\s|$)", line) is None  # no bare +client (A24/A26)
    assert "-@dangerous" in line


def test_legacy_mode_layout_unchanged_for_bridge_compat():
    line = _line(Role.DEVELOPER, INBOX_MODE_LEGACY)
    assert "~demo:agent:dev1 %W~demo:agent:*" in line
    assert "~demo:discussion ~demo:implementation" in line


@pytest.mark.parametrize("role", [Role.MANAGER, Role.ORCHESTRATOR, Role.DEVELOPER, Role.PEER])
def test_pair_mode_has_no_write_access_to_foreign_streams(role):
    sel = acl_key_selectors(P, "dev1", role, INBOX_MODE_PAIR)
    writable = [s for s in sel if s.startswith("~") or s.startswith("%W") or s.startswith("%RW")]
    for s in writable:
        pattern = s.split("~", 1)[1]
        # Every writable stream pattern must be the user's own: its own incoming streams, or ends in :from:dev1.
        if ":agent:" in pattern or ":discussion" in pattern or ":implementation" in pattern:
            assert pattern in ("demo:agent:dev1", "demo:agent:dev1:from:*") or pattern.endswith(":from:dev1"), s
    assert "%W~demo:agent:*" not in sel
    assert "~demo:agent:*" not in sel
    assert "~demo:discussion" not in sel and "~demo:implementation" not in sel


def test_admin_line_unchanged():
    line = AclUserSpec("admin", "pw", Role.ADMIN, P, inbox_mode=INBOX_MODE_PAIR).to_acl_line()
    assert line.startswith("user admin on >pw ~demo:* ")


def test_invalid_mode_rejected():
    with pytest.raises(ValueError):
        AclUserSpec("dev1", "pw", Role.DEVELOPER, P, inbox_mode="open").to_acl_line()


def test_bootstrap_records_and_honours_inbox_mode(tmp_path, monkeypatch):
    import importlib.util

    monkeypatch.delenv("AGENT_COLLAB_INBOX_MODE", raising=False)
    monkeypatch.delenv("AGENT_COLLAB_KEY_FILE", raising=False)
    spec = importlib.util.spec_from_file_location("bootstrap_r4", REPO / "docker" / "bootstrap.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    creds = mod.bootstrap(tmp_path, project=P, mode="roles")
    assert creds["inbox_mode"] == INBOX_MODE_LEGACY
    acl = (tmp_path / "users.acl").read_text(encoding="utf-8")
    assert "%W~demo:agent:* " in acl

    creds2 = mod.bootstrap(tmp_path, project=P, mode="roles", inbox_mode=INBOX_MODE_PAIR)
    assert creds2["inbox_mode"] == INBOX_MODE_PAIR
    assert creds2["passwords"] == creds["passwords"]  # re-run never rotates passwords
    acl = (tmp_path / "users.acl").read_text(encoding="utf-8")
    assert "%W~demo:agent:*:from:claude-code" in acl
    assert "%W~demo:agent:* " not in acl
    # A later plain re-run keeps the recorded mode.
    assert mod.bootstrap(tmp_path, project=P, mode="roles")["inbox_mode"] == INBOX_MODE_PAIR


# ---------------------------------------------------------------- integration (real Redis 7)
def _compose_redis_flags() -> list[str]:
    """Return the redis-server args from docker-compose.yml (services.redis.command), without PyYAML."""
    text = (REPO / "docker-compose.yml").read_text(encoding="utf-8")
    block = text.split("\n  redis:\n", 1)[1]
    block = block.split("\n  demo:\n", 1)[0]
    cmd = block.split("command:", 1)[1]
    args = []
    for raw in cmd.splitlines()[1:]:
        s = raw.strip()
        if not s.startswith("- "):
            if s and not s.startswith("#"):
                break
            continue
        args.append(s[2:].strip().strip('"'))
    assert args[0] == "redis-server"
    # Drop persistence flags for a throwaway instance; keep everything else verbatim.
    out, skip = [], 0
    for a in args[1:]:
        if skip:
            skip -= 1
            continue
        if a == "--save":
            skip = 2
            continue
        if a == "--appendonly":
            skip = 1
            continue
        out.append(a)
    return out


def test_compose_sets_size_and_memory_limits():
    flags = _compose_redis_flags()
    pairs = dict(zip(flags[0::2], flags[1::2]))
    assert pairs["--proto-max-bulk-len"] == "1mb"
    assert pairs["--maxmemory-policy"] == "noeviction"
    assert "--maxmemory" in pairs and "--client-query-buffer-limit" in pairs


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


@pytest.fixture(scope="module")
def pair_redis(tmp_path_factory):
    if not _docker_ok():
        pytest.skip("Docker not available")
    state = tmp_path_factory.mktemp("r4acl")
    users = ["manager", "orchestrator", "antigravity", "claude-code"]
    roles = {"manager": Role.MANAGER, "orchestrator": Role.ORCHESTRATOR,
             "antigravity": Role.DEVELOPER, "claude-code": Role.DEVELOPER}
    pw = generate_default_passwords(users + ["root"])
    generate_acl_file(
        [AclUserSpec(u, pw[u], roles[u], P, inbox_mode=INBOX_MODE_PAIR) for u in users],
        state / "users.acl",
        admin_password=pw["root"],
    )
    name = f"r4acl-{uuid.uuid4().hex[:8]}"
    port = _free_port()
    cmd = ["docker", "run", "-d", "--rm", "--name", name, "-p", f"127.0.0.1:{port}:6379",
           "-v", f"{state}:/state:ro", "redis:7-alpine", "redis-server", "--aclfile", "/state/users.acl",
           *_compose_redis_flags()]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    if res.returncode != 0:
        pytest.skip(f"could not start redis container: {res.stderr.strip()[:200]}")

    def conn(user):
        return redis.Redis(host="127.0.0.1", port=port, username=user, password=pw[user])

    root = conn("root")
    for _ in range(60):
        try:
            root.ping()
            break
        except redis.exceptions.ConnectionError:
            time.sleep(0.25)
    try:
        yield conn
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=60)


def _denied(fn) -> bool:
    try:
        fn()
    except redis.exceptions.NoPermissionError:
        return True
    except redis.exceptions.ResponseError as exc:
        return "NOPERM" in str(exc)
    return False


@docker_only
def test_pair_mode_blocks_cross_inbox_trim_and_bricking(pair_redis):
    root, attacker, victim = pair_redis("root"), pair_redis("antigravity"), pair_redis("orchestrator")
    victim_in = pair_inbox_key(P, "orchestrator", "claude-code")  # messages FROM claude-code TO orchestrator
    for i in range(3):
        safe_xadd(pair_redis("claude-code"), victim_in, {"envelope": f"unread-{i}"})

    # A19 / A20: trimming someone else's channel is now impossible (no write access at all).
    assert _denied(lambda: attacker.xadd(victim_in, {"envelope": "x"}, maxlen=1, approximate=False))
    assert _denied(lambda: attacker.xadd(victim_in, {"envelope": "x"}, minid="9999999999999-0", approximate=False))
    # A21: explicit max id bricking.
    assert _denied(lambda: attacker.xadd(victim_in, {"envelope": "x"}, id=MAX_ID))
    # Legacy single-key inbox is no longer writable by others either.
    assert _denied(lambda: attacker.xadd(f"{P}:agent:orchestrator", {"envelope": "x"}))
    assert root.xlen(victim_in) == 3

    # The attacker can only write (and at worst damage) its own outgoing stream.
    own = pair_inbox_key(P, "orchestrator", "antigravity")
    assert safe_xadd(attacker, own, {"envelope": "hello"})
    assert _denied(lambda: attacker.xrange(own))  # write-only

    # Receiver workflow on its pair streams: group create, read, ack.
    victim.xgroup_create(victim_in, "orchestrator", id="0", mkstream=True)
    got = victim.xreadgroup("orchestrator", "orchestrator", {victim_in: ">"}, count=10)
    ids = [eid for _, entries in got for eid, _ in entries]
    assert len(ids) == 3 and victim.xack(victim_in, "orchestrator", *ids) == 3


@docker_only
def test_pair_mode_shared_slices_are_read_only_for_others(pair_redis):
    dev, other = pair_redis("claude-code"), pair_redis("antigravity")
    mine = shared_sender_stream_key(P, "discussion", "claude-code")
    assert safe_xadd(dev, mine, {"envelope": "status"})
    assert other.xread({mine: "0"}, count=5)  # readable via XREAD
    assert _denied(lambda: other.xadd(mine, {"envelope": "x"}, maxlen=0, approximate=False))
    assert _denied(lambda: other.xadd(mine, {"envelope": "x"}, id=MAX_ID))
    assert _denied(lambda: other.xgroup_create(mine, "antigravity", id="0"))  # no group state on others' slices
    # Legacy shared streams are closed in pair mode.
    assert _denied(lambda: other.xadd(f"{P}:discussion", {"envelope": "x"}, maxlen=0, approximate=False))
    # Reader cursor lives in its own seen namespace.
    assert other.set(shared_cursor_key(P, "antigravity", "discussion", "claude-code"), "0-0")


@docker_only
def test_oversight_reads_all_but_cannot_trim_others(pair_redis):
    orch = pair_redis("orchestrator")
    dev_out = pair_inbox_key(P, "manager", "claude-code")
    safe_xadd(pair_redis("claude-code"), dev_out, {"envelope": "x"})
    assert orch.xrange(dev_out)  # read-only oversight
    assert _denied(lambda: orch.xadd(dev_out, {"envelope": "x"}, maxlen=0, approximate=False))
    assert _denied(lambda: orch.xtrim(dev_out, maxlen=0))


@docker_only
def test_client_subcommands_narrowed(pair_redis):
    dev = pair_redis("claude-code")
    assert dev.ping()  # redis-py connect (HELLO + CLIENT SETINFO) still works
    assert isinstance(dev.client_id(), int)
    assert _denied(lambda: dev.client_setname("orchestrator"))
    assert _denied(lambda: dev.execute_command("CLIENT", "TRACKING", "on"))
    assert _denied(lambda: dev.client_list())
    assert _denied(lambda: dev.execute_command("CLIENT", "PAUSE", "100"))


@docker_only
def test_bulk_size_cap_from_compose(pair_redis):
    dev = pair_redis("claude-code")
    own = pair_inbox_key(P, "manager", "claude-code")
    assert safe_xadd(dev, own, {"envelope": "A" * (512 * 1024)})
    with pytest.raises(redis.exceptions.RedisError):
        safe_xadd(pair_redis("claude-code"), own, {"envelope": "A" * (2 * 1024 * 1024)})
    with pytest.raises(redis.exceptions.RedisError):
        pair_redis("claude-code").set(f"{P}:summary:big", "A" * (2 * 1024 * 1024))
    assert pair_redis("root").config_get("maxmemory-policy")["maxmemory-policy"] == "noeviction"
