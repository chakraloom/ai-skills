"""Exercise the shared protocol using an isolated in-memory Redis server."""

import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import Mock

import fakeredis
import pytest
import redis

from agent_collab import cli, reservations


@pytest.fixture
def server():
    return fakeredis.FakeRedis()


@pytest.fixture
def reserve(tmp_path, server):
    for agent in ("a", "b"):
        (tmp_path / agent).mkdir()

    def call(
        agent="a", paths=("src/Example.py",), action="claim", task="work", **kwargs
    ):
        return reservations.reserve_files(
            state=tmp_path,
            root=tmp_path / agent,
            project="demo",
            agent=agent,
            task=task,
            files=list(paths),
            action=action,
            redis_client=server,
            owners={"a", "b"},
            **kwargs,
        )

    return call


def test_coordinate_across_checkouts(server, reserve):
    assert reserve(minutes=1)["event"] == "claimed"
    (key,) = server.keys()
    project, kind, digest, owner = key.decode().split(":")
    assert (project, kind, owner) == ("demo", "lock", "a")
    assert len(bytes.fromhex(digest)) == 32
    assert set(json.loads(server.get(key))) == {"v", "task", "expires"}
    assert 0 < server.pttl(key) <= 60000
    assert (
        reserve("b", ("./src/example.py",), action="check")["conflicts"][0]["agent"]
        == "a"
    )
    assert reserve("b", action="release")["event"] == "conflict"
    assert reserve(task="different", action="release")["event"] == "conflict"
    assert reserve(minutes=10)["event"] == "claimed"
    assert server.pttl(key) > 60000
    assert reserve("b", repo_id="another")["event"] == "claimed"
    assert reserve(action="release")["event"] == "released"
    assert reserve("b")["event"] == "claimed"


def test_rollback_preserves_old_claim_and_peer(reserve, server, monkeypatch):
    reserve("a", ("a",))
    reserve("b", ("b",))
    before = {key: server.get(key) for key in server.keys("demo:lock:*")}
    pause = Mock()
    monkeypatch.setattr(reservations.time, "sleep", pause)
    result = reserve("a", ("a", "b", "c"))
    assert result["event"] == "conflict"
    assert result["conflicts"][0]["agent"] == "b"
    assert pause.call_count == 5
    assert {key: server.get(key) for key in server.keys("demo:lock:*")} == before
    assert reserve("a", ("c",), action="check")["event"] == "available"
    assert reserve("a", ("a",), task="other")["event"] == "conflict"


def test_expiry_and_invalid_ttl(reserve, server):
    reserve()
    (key,) = server.keys()
    server.persist(key)
    with pytest.raises(ValueError, match="no TTL"):
        reserve("b")
    assert server.keys() == [key]
    server.pexpire(key, 0)
    assert reserve("b")["event"] == "claimed"


def test_concurrent_claims(reserve, server):
    barrier = Barrier(2)

    def compete(agent):
        barrier.wait(timeout=5)
        return reserve(agent, ("a", "b"))["event"]

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(compete, ("a", "b"))) == ["claimed", "conflict"]
    assert len(server.keys()) == 2
    assert len({key.split(b":")[-1] for key in server.keys("demo:lock:*")}) == 1


def test_disconnect_during_batch_rolls_back(reserve, server, monkeypatch):
    monkeypatch.setattr(server, "mget", Mock(side_effect=redis.ConnectionError))
    with pytest.raises(redis.ConnectionError):
        reserve(paths=("a", "b"))
    assert not server.keys()


def test_cli_auto_and_explicit_backends(tmp_path, server, monkeypatch, capsys):
    args = [
        "--home",
        str(tmp_path),
        "--project",
        "demo",
        "files",
        "claim",
        "--root",
        str(tmp_path),
        "--task",
        "work",
        "--agent",
    ]
    monkeypatch.delenv("AGENT_COLLAB_REDIS_URL", raising=False)
    monkeypatch.setattr(cli, "_make_redis", lambda: server)
    monkeypatch.setattr(cli, "_require_registry", lambda _: None)
    monkeypatch.setattr(
        cli.KeyStore, "approved_active_agents", lambda _: {"a": None, "b": None}
    )
    assert cli.main([*args, "a", "file"]) == 0
    assert not server.keys()
    assert cli.main([*args, "b", "--backend", "redis", "file"]) == 0
    monkeypatch.setenv("AGENT_COLLAB_REDIS_URL", "redis://example.invalid")
    assert cli.main([*args, "a", "file"]) == 3
    assert cli.main([*args, "a", "--backend", "sqlite", "file"]) == 0
    assert cli.main([*args, "unknown", "file"]) == 2
    monkeypatch.setattr(
        cli, "_make_redis", Mock(side_effect=redis.ConnectionError("private detail"))
    )
    assert cli.main([*args, "a", "unavailable"]) == 2
    assert "private detail" not in capsys.readouterr().err
    assert cli.main([*args, "b", "--backend", "sqlite", "unavailable"]) == 0


def test_renew_reclaims_if_previous_lease_expires(reserve, server, monkeypatch):
    reserve()

    def expire(key, milliseconds):
        server.delete(key)
        return False

    monkeypatch.setattr(server, "pexpire", expire)
    assert reserve()["event"] == "claimed"
    assert len(server.keys()) == 1


def test_invalid_shared_metadata_is_not_a_free_slot(reserve, server):
    reserve()
    (key,) = server.keys()
    server.set(key, "{}", ex=60)
    with pytest.raises(reservations.InvalidReservation):
        reserve("b")
    assert server.keys() == [key]
