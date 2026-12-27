"""Delivery progress survives Redis restarts; delivery status and lock permissions are exact.

Integration tests use throwaway `redis:7-alpine` containers with the generated users.acl and the
exact redis-server flags from docker-compose.yml, on their own data volume.
"""

from __future__ import annotations

import json
import random
import subprocess
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
import redis
from test_r4_redis_acl import REPO, _docker_ok, _free_port
from test_r4_sync_and_rollback import _setup_team

from agent_collab import cli, reservations
from agent_collab.acl import AOF_REPLAY_USER, AclUserSpec, generate_acl_file, generate_default_passwords
from agent_collab.bridge import CollabBridge
from agent_collab.redis_gate import INBOX_MODE_PAIR, lock_key, lock_keys_for
from agent_collab.schema import MessageType, Role, StreamName, TaskStatus

USERS = {"mgr": Role.MANAGER, "orch": Role.ORCHESTRATOR, "dev-a": Role.DEVELOPER, "dev-b": Role.DEVELOPER}
RES = "a" * 64


def _compose_flags() -> list[str]:
    text = (REPO / "docker-compose.yml").read_text(encoding="utf-8")
    command = text.split("\n  redis:\n", 1)[1].split("command:", 1)[1].splitlines()[1:]
    args = []
    for raw in command:
        line = raw.strip()
        if line.startswith("- "):
            args.append(line[2:].strip().strip('"'))
        elif not line.startswith("#"):
            break
    assert args[0] == "redis-server" and "--aclfile" in args
    return args


class Board:
    """A disposable Redis with real per-agent logins."""

    def __init__(self, state: Path):
        self.state, self.name, self.port = state, f"w2ack-{uuid.uuid4().hex[:8]}", _free_port()
        self.pw = generate_default_passwords([*USERS, "root"])
        self.write_acl()
        self._docker("run", "-d", "--name", self.name, "-p", f"127.0.0.1:{self.port}:6379",
                     "-v", f"{state}:/state:ro", "redis:7-alpine", *_compose_flags())
        self.wait()

    @staticmethod
    def _docker(*args) -> str:
        res = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=90)
        assert res.returncode == 0, res.stderr[-300:]
        return res.stdout + res.stderr

    def write_acl(self) -> None:
        specs = [AclUserSpec(u, self.pw[u], r, "demo", inbox_mode=INBOX_MODE_PAIR) for u, r in USERS.items()]
        generate_acl_file(specs, self.state / "users.acl", admin_password=self.pw["root"])

    def client(self, user: str) -> redis.Redis:
        return redis.Redis(host="127.0.0.1", port=self.port, username=user, password=self.pw[user], socket_timeout=5)

    def wait(self) -> None:
        for _ in range(80):
            try:
                self.client("root").ping()
                return
            except redis.exceptions.RedisError:
                time.sleep(0.15)
        raise AssertionError("Redis did not become ready")

    def restart(self, kill: bool = False) -> None:
        time.sleep(1.2)  # appendfsync everysec: let the last write reach disk
        self._docker("kill" if kill else "stop", self.name)
        self._docker("start", self.name)
        self.wait()

    def rejected(self) -> int:
        return self._docker("logs", self.name).count("AOF-loading-client")

    def close(self) -> None:
        subprocess.run(["docker", "rm", "-f", "-v", self.name], capture_output=True, timeout=60)


@pytest.fixture
def board(tmp_path):
    if not _docker_ok():
        pytest.skip("Docker not available")
    state = tmp_path / "state"
    state.mkdir()
    b = Board(state)
    try:
        yield b
    finally:
        b.close()


def _bridges(tmp_path, board):
    ks, _, audit, _ = _setup_team(tmp_path)
    return {
        u: CollabBridge(board.client(u), project="demo", agent_id=u, keystore=ks, audit_log=audit,
                        inbox_mode=INBOX_MODE_PAIR)
        for u in USERS
    }


def _send(bridge, to, text):
    return bridge.send_to_agent(to, MessageType.TASK, "t1", TaskStatus.OPEN, data=text)


def _ids(messages):
    return [m.stream_id for m in messages]


# --- restart ----------------------------------------------------------------


@pytest.mark.parametrize("how", ["stop", "kill", "rewrite"])
def test_acked_pending_and_unread_messages_keep_their_state(tmp_path, board, how):
    team = _bridges(tmp_path, board)
    acked, pending = _send(team["orch"], "dev-a", "one"), _send(team["orch"], "dev-a", "two")
    first = team["dev-a"].read_inbox(count=1)
    assert _ids(first) == [acked] and team["dev-a"].ack([acked], messages=first) == 1
    assert _ids(team["dev-a"].read_inbox(count=1)) == [pending]  # read, not acknowledged
    unread = _send(team["orch"], "dev-a", "three")
    if how == "rewrite":  # compact the log into its binary snapshot form first
        board.client("root").bgrewriteaof()
    board.restart(kill=how == "kill")

    assert board.rejected() == 0
    team = _bridges_again(team, board)
    assert _ids(team["dev-a"].peek_inbox()) == [unread]
    status = team["orch"].delivery_status(acked)
    assert (status["acked"], status["pending"]) == (["dev-a"], [])
    assert team["orch"].delivery_status(pending)["pending"] == ["dev-a"]
    again = team["dev-a"].read_inbox(include_pending=True)  # unfinished work first, then new work
    assert _ids(again) == [pending] and team["dev-a"].ack([pending], messages=again) == 1
    assert _ids(team["dev-a"].read_inbox(include_pending=True)) == [unread]
    assert team["orch"].delivery_status(pending)["pending"] == []


def _bridges_again(team, board):
    """Same agents, new connections (as after a real restart)."""
    return {
        u: CollabBridge(board.client(u), project="demo", agent_id=u, keystore=b.keystore, audit_log=b.audit,
                        inbox_mode=INBOX_MODE_PAIR)
        for u, b in team.items()
    }


def test_existing_board_recovers_with_the_new_acl(tmp_path, board):
    """The old ACL loses progress on restart (the bug); the same log replays fully with the new one."""
    acl = board.state / "users.acl"
    acl.write_text(acl.read_text(encoding="utf-8").replace(AOF_REPLAY_USER, "user default off"), encoding="utf-8", newline="\n")
    board.restart()
    team = _bridges(tmp_path, board)
    sid = _send(team["orch"], "dev-a", "one")
    got = team["dev-a"].read_inbox()
    team["dev-a"].ack([sid], messages=got)

    board.restart()
    assert board.rejected() > 0
    root = board.client("root")
    [group] = root.xinfo_groups("demo:agent:dev-a:from:orch")
    assert group["last-delivered-id"] == b"0-0"  # everything would be delivered again

    board.write_acl()
    before = board.rejected()
    board.restart()
    assert board.rejected() == before
    [group] = board.client("root").xinfo_groups("demo:agent:dev-a:from:orch")
    assert group["last-delivered-id"].decode() == sid and group["pending"] == 0


def test_replay_rights_give_no_client_access(board):
    for login in ({}, {"username": "default", "password": ""}, {"username": "default", "password": "guess"}):
        client = redis.Redis(host="127.0.0.1", port=board.port, socket_timeout=5, **login)
        with pytest.raises(redis.exceptions.RedisError):
            client.set("x", "1")
    root = board.client("root")
    default = root.acl_getuser("default")
    assert "off" in default["flags"] and "nopass" not in default["flags"] and default["passwords"] == []
    # Agents cannot turn the user on or change any ACL.
    for user in USERS:
        with pytest.raises(redis.exceptions.NoPermissionError):
            board.client(user).execute_command("ACL", "SETUSER", "default", "on", "nopass")


def test_compose_persistence_settings(board):
    flags = _compose_flags()
    pairs = dict(zip(flags, flags[1:]))
    assert (pairs["--appendonly"], pairs["--appendfsync"], pairs["--aof-use-rdb-preamble"]) == ("yes", "everysec", "yes")
    assert "redis_data:/data" in (REPO / "docker-compose.yml").read_text(encoding="utf-8")
    live = board.client("root").config_get()
    assert (live["appendonly"], live["appendfsync"], live["aof-use-rdb-preamble"]) == ("yes", "everysec", "yes")


# --- delivery status --------------------------------------------------------


def test_delivery_status_lists_each_recipient(tmp_path):
    _, _, audit, team = _setup_team(tmp_path)
    sid = team["orch"].send_to_stream(StreamName.IMPLEMENTATION, MessageType.STATUS, "t1", TaskStatus.OPEN, data="hi")
    assert team["orch"].delivery_status(sid) == {
        "stream_id": sid, "msg_id": audit.read_all()[-1]["msg_id"], "expected": ["dev-a", "dev-b", "mgr"],
        "acked": [], "needs_human_review": [], "pending": ["dev-a", "dev-b", "mgr"],
    }
    got = team["dev-a"].read_stream(StreamName.IMPLEMENTATION)
    team["dev-a"].ack(_ids(got), stream=got[0].stream, messages=got)
    status = team["orch"].delivery_status(sid)
    assert (status["acked"], status["pending"]) == (["dev-a"], ["dev-b", "mgr"])
    receipt = [e for e in audit.read_all() if e["event"] == "receipt_sent"][-1]
    assert receipt["msg_id"] == status["msg_id"] == got[0].msg_id


def test_cli_receipt_reports_every_recipient(tmp_path, monkeypatch, capsys):
    _, r, audit, team = _setup_team(tmp_path)
    monkeypatch.setattr(cli, "_make_redis", lambda: r)
    sid = team["orch"].send_to_stream(StreamName.IMPLEMENTATION, MessageType.STATUS, "t1", TaskStatus.OPEN, data="hi")

    def show(*extra):
        assert cli.main(["--home", str(tmp_path / "team"), "--project", "demo",
                         "receipt", "--agent", "orch", "--id", sid, *extra]) == 0
        return capsys.readouterr().out

    def ack(agent, **kwargs):
        got = team[agent].read_stream(StreamName.IMPLEMENTATION)
        team[agent].ack(_ids(got), stream=got[0].stream, messages=got, **kwargs)

    assert json.loads(show("--json"))["status"] == "pending"
    ack("dev-a")
    out = show()
    assert f"ACKED {sid} by dev-a" in out and f"PENDING {sid} for dev-b" in out and f"PENDING {sid} for mgr" in out
    got = json.loads(show("--json"))
    assert (got["status"], got["acked"], got["pending"]) == ("partial", ["dev-a"], ["dev-b", "mgr"])
    ack("dev-b")
    ack("mgr")
    got = json.loads(show("--json"))
    assert (got["status"], got["recipients_known"], got["pending"]) == ("acked", True, [])
    assert "PENDING" not in show()

    # Sent before v1.2.0: receipts are shown, but never as a complete delivery.
    audit.path.write_text("", encoding="utf-8")
    got = json.loads(show("--json"))
    assert (got["status"], got["recipients_known"], got["pending"]) == ("unknown", False, None)
    assert got["acked"] == ["dev-a", "dev-b", "mgr"]
    assert "full recipient list is unknown" in show()


def test_cli_receipt_never_shows_a_review_as_acked(tmp_path, monkeypatch, capsys):
    _, r, _, team = _setup_team(tmp_path)
    monkeypatch.setattr(cli, "_make_redis", lambda: r)
    sid = _send(team["orch"], "dev-a", "one")
    msg = team["dev-a"].read_inbox()[0]
    team["dev-a"].write_receipt(sid, msg.stream, "orch", "t1", ack_status="needs_human_review", msg_id=msg.msg_id)
    base = ["--home", str(tmp_path / "team"), "--project", "demo", "receipt", "--agent", "orch", "--id", sid]
    assert cli.main(base) == 0
    out = capsys.readouterr().out
    assert "NEEDS_HUMAN_REVIEW" in out and "ACKED" not in out
    assert cli.main([*base, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "needs_human_review"


def test_delivery_status_needs_a_message_this_agent_sent(tmp_path):
    _, _, _, team = _setup_team(tmp_path)
    sid = _send(team["orch"], "dev-a", "one")
    for bridge, stream_id in ((team["dev-a"], sid), (team["orch"], "1-0")):
        with pytest.raises(LookupError):
            bridge.delivery_status(stream_id)


def test_a_failed_send_is_not_recorded_as_stored(tmp_path, monkeypatch):
    _, _, audit, team = _setup_team(tmp_path)

    def down(*a, **k):
        raise redis.exceptions.ConnectionError("down")

    monkeypatch.setattr(team["orch"].client, "xadd", down)
    with pytest.raises(redis.exceptions.ConnectionError):
        _send(team["orch"], "dev-a", "one")
    assert "message_stored" not in {e["event"] for e in audit.read_all()}


# --- locks ------------------------------------------------------------------


@pytest.mark.parametrize("resource", ["", "A" * 64, "a" * 63, "a" * 65, "*", f"{'a' * 63}:", "a" * 64 + "\n"])
def test_lock_key_rejects_anything_but_a_digest(resource):
    with pytest.raises(ValueError):
        lock_key("demo", resource, "dev-a")


def test_lock_keys_belong_to_their_owner(board):
    a, b, orch = board.client("dev-a"), board.client("dev-b"), board.client("orch")
    mine = lock_key("demo", RES, "dev-a")
    assert mine == f"demo:lock:{RES}:dev-a"
    assert a.set(mine, "v", nx=True, ex=60)
    assert b.mget(lock_keys_for("demo", RES, USERS)) == [b"v", None, None, None]
    assert b.pttl(mine) > 0

    def denied(call):
        with pytest.raises(redis.exceptions.NoPermissionError):
            call()

    for other in (b, orch):  # nobody else can release, replace, or shorten it, not even a lead
        denied(lambda: other.delete(mine))
        denied(lambda: other.set(mine, "stolen", ex=60))
        denied(lambda: other.expire(mine, 1))
    denied(lambda: b.set(f"other:lock:{RES}:dev-b", "v", ex=60))  # another project
    denied(lambda: b.get(f"other:lock:{RES}:dev-a"))
    for call in (lambda: a.keys("*"), lambda: a.scan(), lambda: a.flushdb(), lambda: a.eval("return 1", 0)):
        denied(call)
    a.set("demo:summary:t1", "v")
    denied(lambda: a.delete("demo:summary:t1"))  # DEL and EXPIRE exist for lock keys only
    denied(lambda: a.expire("demo:summary:t1", 1))
    assert a.expire(mine, 30) and a.delete(mine) == 1


def test_file_reservations_work_with_real_agent_permissions(tmp_path, board):
    """The shipped reservation code, each agent on its own restricted login, across a restart."""

    def reserve(agent, *files, action="claim", minutes=5):
        return reservations.reserve_files(
            state=tmp_path, root=tmp_path, project="demo", agent=agent, task=f"work-{agent}", files=list(files),
            action=action, minutes=minutes, redis_client=board.client(agent), owners=set(USERS))

    assert reserve("dev-a", "a.py", "b.py")["event"] == "claimed"
    got = reserve("dev-b", "b.py", "c.py")
    assert got["event"] == "conflict" and [c["agent"] for c in got["conflicts"]] == ["dev-a"]
    assert reserve("dev-b", "c.py", action="check")["event"] == "available"  # nothing left half-claimed
    assert reserve("dev-b", "b.py", action="release")["event"] == "conflict"
    assert reserve("dev-a", "a.py", "b.py", minutes=9)["event"] == "claimed"  # renew
    board.restart()
    assert reserve("dev-b", "a.py")["event"] == "conflict"
    assert reserve("dev-a", "a.py", "b.py", action="release")["event"] == "released"
    assert reserve("dev-b", "a.py", "b.py")["event"] == "claimed"

    with ThreadPoolExecutor(3) as pool:
        for n in range(8):
            agents = ("dev-a", "dev-b", "orch")
            events = list(pool.map(lambda a, n=n: reserve(a, f"x{n}.py", f"y{n}.py")["event"], agents))
            assert events.count("claimed") <= 1


def test_lock_protocol_never_gives_two_owners(board):
    """The published contract: write your own claim, read all claims, back off if another exists,
    then retry a few times after a random pause (agents starting together would all back off)."""
    clients = {u: board.client(u) for u in ("dev-a", "dev-b", "orch")}
    keys = {u: lock_key("demo", RES, u) for u in clients}

    def attempt(user):
        c, others = clients[user], [k for u, k in keys.items() if u != user]
        for _ in range(5):
            assert c.set(keys[user], "v", nx=True, ex=30)
            if not any(c.mget(others)):
                return True
            c.delete(keys[user])
            time.sleep(random.uniform(0.005, 0.05))
        return False

    wins = 0
    with ThreadPoolExecutor(3) as pool:
        for _ in range(60):
            owners = [u for u, ok in zip(clients, pool.map(attempt, clients)) if ok]
            assert len(owners) <= 1
            wins += len(owners)
            for u in owners:
                clients[u].delete(keys[u])
    assert wins >= 50  # contention nearly always ends with an owner, not only back-offs
