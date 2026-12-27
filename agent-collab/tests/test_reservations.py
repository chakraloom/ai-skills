from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from agent_collab import reservations
from agent_collab.cli import main


@pytest.fixture
def request_files(tmp_path):
    def request(agent="a", files=("a.py",), task="work", action="claim", **kwargs):
        return reservations.reserve_files(
            root=tmp_path,
            state=tmp_path / "state",
            project="demo",
            agent=agent,
            task=task,
            files=list(files),
            action=action,
            **kwargs,
        )

    return request


def test_conflicts_are_all_or_nothing(request_files):
    assert request_files()["event"] == "claimed"
    assert request_files("b", ("b.py", "./a.py"))["event"] == "conflict"
    assert request_files("c", ("b.py",))["event"] == "claimed"
    assert request_files(task="other", action="release")["event"] == "conflict"
    assert request_files("b", action="release")["event"] == "conflict"
    assert request_files("b", action="check")["event"] == "conflict"
    assert request_files(action="release")["event"] == "released"
    assert request_files("b")["event"] == "claimed"


def test_renew_and_expire(request_files, monkeypatch):
    now = 1000
    monkeypatch.setattr(reservations.time, "time", lambda: now)
    assert request_files(minutes=1)["expires"] == 1060
    now += 20
    assert request_files(minutes=1)["expires"] == 1080
    now = 1061
    assert request_files("b")["event"] == "conflict"
    now = 1080
    assert request_files("b")["event"] == "claimed"


def test_simultaneous_claims_have_one_winner(request_files):
    ready = Barrier(2)

    def compete(agent):
        ready.wait(timeout=5)
        return request_files(agent)["event"]

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(compete, ["a", "b"])) == ["claimed", "conflict"]


@pytest.mark.parametrize("path", ["", ".", "../outside", "sub/../../elsewhere"])
def test_invalid_path(request_files, path):
    with pytest.raises(ValueError):
        request_files(files=(path,))


def test_cli_conflict_exit_code(tmp_path):
    args = [
        "--home",
        str(tmp_path / "state"),
        "files",
        "claim",
        "--root",
        str(tmp_path),
        "--task",
        "feature",
        "--agent",
    ]
    assert main(args + ["dev-a", "a.py"]) == 0
    assert main(args + ["dev-b", "a.py"]) == 3
