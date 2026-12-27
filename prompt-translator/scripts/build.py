"""Build the program and put a copy in each plugin's bin folder.

The copy is called prompt-translator.exe on every system, so the hook files can
name one path. Linux and macOS ignore the extension.
"""
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BUILT = ROOT / "target" / "release" / ("prompt-translator" + (".exe" if sys.platform == "win32" else ""))

subprocess.run(["cargo", "build", "--release", "--bin", "prompt-translator"], cwd=ROOT, check=True)
for package in ("claude-code", "codex", "antigravity"):
    target = ROOT / "packages" / package / "bin" / "prompt-translator.exe"
    target.parent.mkdir(exist_ok=True)
    shutil.copy2(BUILT, target)
    print(target)
