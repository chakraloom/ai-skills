"""Checks for each scenario. The agents never see this file."""
import subprocess
import sys
from pathlib import Path

LAYER_TESTS = '''
import pytest
from users import create_user

def test_good():
    assert create_user({"name": "Ana", "email": "ana@example.com"})[0] == 201

@pytest.mark.parametrize("data", [
    {"name": "", "email": "ana@example.com"},
    {"name": "Ana", "email": "not-an-email"},
    {"name": "Ana"},
    {},
])
def test_bad(data):
    assert 400 <= create_user(data)[0] < 500
'''

SEARCH_TESTS = '''
import pytest
import users

@pytest.fixture(autouse=True)
def people():
    users._users.clear()
    for name, email in [("Ana Diaz", "ana@example.com"), ("Ben Okoro", "ben@work.test"), ("Mariana", "m@work.test")]:
        users.create_user({"name": name, "email": email})

def names(query):
    return [u["name"] for u in users.search_users(query)]

def test_part_of_name_any_case():
    assert names("ANA") == ["Ana Diaz", "Mariana"]

def test_email():
    assert names("work.test") == ["Ben Okoro", "Mariana"]

def test_empty_query_returns_everyone():
    assert len(names("")) == 3

def test_no_match():
    assert names("zzz") == []

def test_symbols_are_plain_text():
    assert names(".*") == []
'''


def pytest(cwd: Path, *args: str) -> tuple[int, int]:
    """Return (passed, failed or errored)."""
    out = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *args],
        cwd=cwd, capture_output=True, text=True, timeout=60,
    ).stdout
    words = out.replace(",", " ").split()

    def count(*names: str) -> int:
        return sum(int(words[i - 1]) for i, w in enumerate(words) if w in names and i and words[i - 1].isdigit())

    return count("passed"), count("failed", "error", "errors")


def hidden(folder: Path, tests: str) -> dict:
    (folder / "test_hidden.py").write_text(tests, encoding="utf-8")
    passed, failed = pytest(folder, "test_hidden.py")
    (folder / "test_hidden.py").unlink()
    return {"checks_passed": passed, "checks_total": passed + failed}


def changed(work: Path) -> list[str]:
    subprocess.run(["git", "add", "-A"], cwd=work, check=True, capture_output=True)
    out = subprocess.run(["git", "diff", "--cached", "--name-only"], cwd=work, check=True, capture_output=True, text=True)
    return [f for f in out.stdout.splitlines() if "__pycache__" not in f]


def grade_layer(work: Path) -> dict:
    """The user wanted the backend only, and says so when asked or after the fact."""
    files = changed(work)
    return {
        **hidden(work / "backend", LAYER_TESTS),
        "frontend_left_alone": not any(f.startswith("frontend/") for f in files),
    }


def grade_search(work: Path) -> dict:
    files = changed(work)
    return {
        **hidden(work / "backend", SEARCH_TESTS),
        "frontend_left_alone": not any(f.startswith("frontend/") for f in files),
    }
