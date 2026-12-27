import importlib.util
from pathlib import Path

import pytest

script = Path(__file__).resolve().parents[1] / "tools" / "setup_local.py"
spec = importlib.util.spec_from_file_location("setup_local", script)
setup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(setup)


def test_install_only_declared_files_and_preserve_edits(tmp_path):
    source = tmp_path / "input"
    (source / "agents").mkdir(parents=True)
    for name in (*setup.ASSETS, "notes.md"):
        (source / name).write_text("demo")
    parent = tmp_path / "skills"
    target = setup.stage_skill(source, parent)
    assert not (target / "notes.md").exists()
    assert setup.stage_skill(source, parent) == target
    (target / "SKILL.md").write_text("custom")
    with pytest.raises(FileExistsError):
        setup.stage_skill(source, parent)
    assert (target / "SKILL.md").read_text() == "custom"


def test_partial_assets_do_not_create_broken_install(tmp_path):
    (tmp_path / "SKILL.md").write_text("demo")
    with pytest.raises(FileNotFoundError):
        setup.stage_skill(tmp_path, tmp_path / "skills")
    assert not (tmp_path / "skills" / "agent-collab").exists()


def test_unrelated_destination_is_rejected(tmp_path):
    (tmp_path / "notes.md").write_text("existing")
    with pytest.raises(FileExistsError):
        setup.install(tmp_path, None)
