"""Install an isolated CLI and optionally stage the skill for a local agent."""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import venv
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ("SKILL.md", "agents/openai.yaml")


def stage_skill(source: Path, parent: Path) -> Path:
    """Never replace an installed skill. Only distribute the two declared assets."""
    target = parent / "agent-collab"
    if target.exists():
        if all(
            (target / name).is_file() and (target / name).read_bytes() == (source / name).read_bytes()
            for name in ASSETS
        ):
            return target
        raise FileExistsError("Existing skill differs. Choose a new skills directory or merge manually.")
    parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=parent) as temporary:
        stage = Path(temporary) / "agent-collab"
        for name in ASSETS:
            (stage / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source / name, stage / name)
        stage.rename(target)
    return target


def install(destination: Path, skills_dir: Path | None) -> None:
    """Install and smoke-test before exposing skill instructions."""
    if sys.version_info < (3, 11):  # noqa: UP036 - runs before the package is installed
        raise RuntimeError("Python 3.11 or newer is required")
    env = destination.resolve()
    bin_dir = env / ("Scripts" if os.name == "nt" else "bin")
    python = bin_dir / ("python.exe" if os.name == "nt" else "python")
    cli = bin_dir / ("collab.exe" if os.name == "nt" else "collab")
    if env.exists() and not (env / "pyvenv.cfg").is_file() and any(env.iterdir()):
        raise FileExistsError("Choose an empty directory or an existing virtual environment")
    if not python.is_file():
        venv.create(env, with_pip=True)
    subprocess.run([str(python), "-I", "-m", "pip", "install", str(ROOT)], check=True)
    subprocess.run([str(python), "-I", "-m", "pip", "check"], check=True)
    clean_env = os.environ.copy()
    clean_env.pop("PYTHONPATH", None)
    subprocess.run([str(cli), "--help"], env=clean_env, check=True, stdout=subprocess.DEVNULL)
    if skills_dir:
        print("Skill installed at", stage_skill(ROOT / "skill" / "agent-collab", skills_dir))
    print("CLI ready at", cli)
    print("No board connection made. Ask the manager for your approved identity and wrapper.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--venv", type=Path, default=ROOT / ".venv")
    parser.add_argument("--skills-dir", type=Path, help="Optional parent for the agent-collab skill")
    args = parser.parse_args()
    try:
        install(args.venv, args.skills_dir)
    except (OSError, RuntimeError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"Setup failed: {exc}\n")
