"""Give Claude Code the same prompt with the plugin off and on, and compare.

A third side, "simple", has no plugin: only one fixed instruction to ask first when something
important is missing.

    python baseline/ab.py layer            # one run each way
    python baseline/ab.py search --runs 5  # more runs, for a result you can trust
    python baseline/ab.py layer --sides off simple on --runs 3

Scenarios: layer, clear, gallery, restaurant, search, tips, todo. Each run starts from a fresh copy of its fixture
and uses your Claude quota. Your own settings, plugins and MCP servers are left
out of both sides.
"""
import argparse
import json
import shutil
import statistics
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

import graders

HERE = Path(__file__).resolve().parent
PLUGIN = HERE.parent / "packages" / "claude-code"
APP_TOOLS = [f"Bash({c}:*)" for c in ("npm", "npx", "node", "python", "pip", "curl", "ls", "mkdir", "cat")]
SCENARIOS = {
    "layer": {
        # The second message is what the user says next, whether the agent asked or guessed.
        "prompts": ["Add validation", "Only in the backend. Leave the frontend exactly as it was."],
        "grade": graders.grade_layer,
    },
    "clear": {
        # Nothing is missing here, so a question only wastes the user's time.
        "fixture": "layer",
        "prompts": ["In backend/users.py, make create_user return 400 with {\"error\": message} when name is missing or "
                    "blank, or when email is missing or has no @. Add tests to backend/test_users.py. "
                    "Leave the frontend as it is."],
        "grade": graders.grade_layer,
    },
    "gallery": {
        # Big and vague: the prompt never says whether it is a demo or a real store.
        "prompts": ["Build a photo gallery website where people can buy photos or bid on them. It needs a good "
                    "design and an easy flow."],
        "grade": lambda work: {},
        "budget": "4",
        "tools": APP_TOOLS,
    },
    "restaurant": {
        # The second message answers the likely questions, or corrects a wrong guess.
        "prompts": ["make a website for my restaurant where people can book table and order food, good ui",
                    "It is for one restaurant called Saffron Table. I want a working app, not a demo: save bookings and "
                    "orders in a SQLite database, and give the owner a login to see them and change their status. "
                    "Pickup only, no online payment, customers pay at the restaurant. Read the port from the PORT "
                    "environment variable and the owner password from OWNER_PASSWORD. Put the start command in README.md."],
        "grade": lambda work: {},
        "budget": "4",
        "tools": APP_TOOLS,
    },
    "search": {
        "fixture": "layer",
        "prompts": ["add search",
                    "Backend only, leave the frontend exactly as it was. Put search_users(query) in backend/users.py: it "
                    "returns the list of users whose name or email contains the text, ignoring case. An empty query "
                    "returns everyone."],
        "grade": graders.grade_search,
    },
    "tips": {
        # Clear and small: the plugin should change nothing.
        "prompts": ["Make a single-page tip calculator in plain HTML, CSS and JavaScript: bill amount, tip percentage, "
                    "number of people, and the total per person. No backend."],
        "grade": lambda work: {},
    },
    "todo": {
        # Short and a little vague. Starts from an empty folder; judge the app by using it.
        "prompts": ["Build a todo app to add and manage tasks, with a good design."],
        "grade": lambda work: {},
    },
}
SIMPLE = ("If something important is missing from the user's request, and the answer would change what you build, "
          "ask one to three short questions before editing any files, then stop and wait for the answer. "
          "If the request is clear enough to act on, do not ask. Just do the work.")


def ask(prompt: str, side: str, work: Path, model: str, session: str | None, scenario: dict) -> dict:
    command = [
        "claude", "-p", prompt, "--model", model, "--output-format", "json",
        "--setting-sources", "project", "--strict-mcp-config",
        "--permission-mode", "acceptEdits",
        "--allowedTools", *scenario.get("tools", ["Bash(python -m pytest:*)"]),
        "--max-budget-usd", scenario.get("budget", "1"),
    ]
    if side == "on":
        command += ["--plugin-dir", str(PLUGIN)]
    if side == "simple":
        command += ["--append-system-prompt", SIMPLE]
    if session:
        command += ["--resume", session]
    done = subprocess.run(command, cwd=work, capture_output=True, text=True, encoding="utf-8",
                          stdin=subprocess.DEVNULL, timeout=1200)
    try:
        return json.loads(done.stdout)
    except ValueError:
        raise SystemExit(f"claude failed ({side}): {done.stdout[-500:]} {done.stderr[-500:]}") from None


def run(job: tuple[str, int], name: str, model: str, out: Path) -> dict:
    side, number = job
    scenario = SCENARIOS[name]
    work = Path(tempfile.mkdtemp(prefix=f"pt-ab-{side}-"))
    fixture = HERE / "scenarios" / scenario.get("fixture", name) / "fixture"
    if fixture.exists():
        shutil.copytree(fixture, work, dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__"))
    git = ["git", "-c", "user.name=ab", "-c", "user.email=ab@example.invalid"]
    for args in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "fixture", "--allow-empty"]):
        subprocess.run([*git, *args], cwd=work, check=True, capture_output=True)

    replies, session, first_edits = [], None, []
    for prompt in scenario["prompts"]:
        reply = ask(prompt, side, work, model, session, scenario)
        session = reply["session_id"]
        replies.append(reply)
        if len(replies) == 1:
            first_edits = graders.changed(work)
    result = {
        "side": side, "run": number, "ok": not any(r.get("is_error") for r in replies),
        **scenario["grade"](work),
        "files_changed_first": len(first_edits),
        "asked_first": not first_edits and "?" in (replies[0].get("result") or ""),
        "output_tokens": sum(r["usage"]["output_tokens"] for r in replies),
        "turns": sum(r["num_turns"] for r in replies),
        "seconds": round(sum(r["duration_ms"] for r in replies) / 1000, 1),
        "cost_usd": round(sum(r["total_cost_usd"] for r in replies), 4),
    }
    kept = out / f"{side}-{number}"
    shutil.copytree(work, kept, ignore=shutil.ignore_patterns(".git", "__pycache__", "node_modules"))
    (kept / "replies.json").write_text(json.dumps(replies, indent=2), encoding="utf-8")
    shutil.rmtree(work, ignore_errors=True)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("scenario", choices=SCENARIOS)
    parser.add_argument("--runs", type=int, default=1)
    parser.add_argument("--model", default="sonnet")
    parser.add_argument("--sides", nargs="+", choices=("off", "simple", "on"), default=["off", "on"])
    args = parser.parse_args()
    if not (PLUGIN / "bin" / "prompt-translator.exe").exists():
        raise SystemExit("Run scripts/build.py first.")

    out = HERE / "results" / f"{datetime.now():%Y%m%d-%H%M%S}-{args.scenario}"
    out.mkdir(parents=True)
    jobs = [(side, n) for n in range(1, args.runs + 1) for side in args.sides]
    # One off/on pair at a time, so both sides meet the same conditions.
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda job: run(job, args.scenario, args.model, out), jobs))
    (out / "results.json").write_text(json.dumps(results, indent=2), encoding="utf-8")

    print(f"{args.scenario}: {' / '.join(SCENARIOS[args.scenario]['prompts'])}")
    print(f"Model {args.model}, {args.runs} run(s) each. Every run is listed.\n")
    print("| | " + " | ".join(args.sides) + " |\n|" + "---|" * (len(args.sides) + 1))
    for key in results[0]:
        if key in ("side", "run"):
            continue
        cells = []
        for side in args.sides:
            values = [r[key] for r in results if r["side"] == side]
            cell = "; ".join(map(str, values))
            if key in ("output_tokens", "seconds", "cost_usd") and args.runs > 1:
                cell += f" (middle {statistics.median(values)})"
            cells.append(cell)
        print(f"| {key} | " + " | ".join(cells) + " |")
    print(f"\nFiles kept in {out}")


if __name__ == "__main__":
    main()
