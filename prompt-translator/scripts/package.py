"""Build the ready-to-install Windows zip in the repo's dist folder."""
import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIST = ROOT.parent / "dist"
NAME = "prompt-translator"
AGENTS = ("claude-code", "codex", "antigravity")
DESCRIPTION = 'Asks before guessing in two cases: a prompt like "fix bug", or a change that could go in the frontend or the backend.'


def write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


subprocess.run([sys.executable, ROOT / "scripts" / "build.py"], check=True)
program = ROOT / "packages" / "claude-code" / "bin" / "prompt-translator.exe"
version = subprocess.run([program, "--version"], capture_output=True, text=True, check=True).stdout.split()[1]
for manifest in ("claude-code/.claude-plugin", "codex/.codex-plugin", "antigravity"):
    found = json.loads((ROOT / "packages" / manifest / "plugin.json").read_text(encoding="utf-8"))["version"]
    if found != version:
        raise SystemExit(f"{manifest}/plugin.json says {found}, but Cargo.toml says {version}")

folder = DIST / NAME
shutil.rmtree(folder, ignore_errors=True)
for agent in AGENTS:
    shutil.copytree(ROOT / "packages" / agent, folder / agent)
shutil.copy2(ROOT / "INSTALL.md", folder)
shutil.copy2(ROOT.parent / "LICENSE", folder)
write_json(folder / ".claude-plugin" / "marketplace.json", {
    "name": NAME,
    "owner": {"name": "chakraloom"},
    "plugins": [{"name": NAME, "source": "./claude-code", "description": DESCRIPTION}],
})
write_json(folder / ".agents" / "plugins" / "marketplace.json", {
    "name": NAME,
    "plugins": [{
        "name": NAME,
        "source": {"source": "local", "path": "./codex"},
        "policy": {"installation": "AVAILABLE", "authentication": "ON_INSTALL"},
        "category": "Developer Tools",
    }],
})

archive = Path(shutil.make_archive(str(DIST / f"{NAME}-{version}-windows-x64"), "zip", DIST, NAME))
digest = hashlib.sha256(archive.read_bytes()).hexdigest()
archive.with_name(archive.name + ".sha256").write_text(f"{digest}  {archive.name}\n", encoding="ascii")
print(archive, digest)
