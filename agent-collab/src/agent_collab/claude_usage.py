"""Read Claude Code subscription quota from documented, local-only signals.

Claude Code has no command that reports remaining quota. It documents two signals:

* The status line command's stdin JSON carries ``rate_limits`` (claude.ai Pro/Max/Ultra
  subscribers, or a Claude apps gateway with a spend limit) after the first API response:
  ``five_hour``/``seven_day``/``spend_limit`` each with ``used_percentage`` (0-100) and
  ``resets_at`` (Unix seconds). Any window may be absent; expired windows are dropped.
* The ``StopFailure`` hook fires when a turn ends on an API error; ``error == "rate_limit"``
  means a usage limit was hit (no percentages or reset time are given).

``record_statusline`` and ``record_stop_failure`` keep ONLY those quota fields (never cwd,
transcript path, cost, model or session data) in a private snapshot file that
``usage_summary`` reads. Nothing here contacts a board, Anthropic, or prints account data.
"""

from __future__ import annotations

import json
import math
import os
import tempfile
from pathlib import Path
from typing import Any

from agent_collab.security import restrict_path_permissions

WINDOWS = ("five_hour", "seven_day", "spend_limit")
DEFAULT_MAX_AGE = 300  # matches the succession policy's five-minute freshness


class UsageUnavailable(Exception):
    """No trustworthy Claude Code quota measurement is available."""


def _number(value: Any) -> float:
    if type(value) not in (int, float) or (isinstance(value, float) and not math.isfinite(value)):
        raise UsageUnavailable
    try:
        return float(value)
    except OverflowError as exc:
        raise UsageUnavailable from exc


def _write(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False, encoding="utf-8") as fh:
        json.dump(payload, fh)
        tmp = Path(fh.name)
    try:
        restrict_path_permissions(tmp)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _load(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return {}
    return data if isinstance(data, dict) else {}


def record_statusline(stdin_json: str, path: Path, now: float) -> None:
    """Call from a status line command. Persists only ``rate_limits``; ignores bad input."""
    try:
        data = json.loads(stdin_json)
    except (ValueError, RecursionError):
        return
    limits = data.get("rate_limits") if isinstance(data, dict) else None
    snapshot = _load(path)
    snapshot["observed_at"] = now
    snapshot["windows"] = {}
    if isinstance(limits, dict):
        for name in WINDOWS:
            window = limits.get(name)
            if isinstance(window, dict):
                try:
                    snapshot["windows"][name] = {
                        "used_percentage": _number(window.get("used_percentage")),
                        "resets_at": _number(window.get("resets_at")),
                    }
                except UsageUnavailable:
                    # Invalidate this reading without saving arbitrary hook data.
                    snapshot["windows"] = {}
                    break
    _write(path, snapshot)


def record_stop_failure(hook_json: str, path: Path, now: float) -> None:
    """Call from a ``StopFailure`` hook. Only ``error == "rate_limit"`` is recorded."""
    try:
        data = json.loads(hook_json)
    except (ValueError, RecursionError):
        return
    if isinstance(data, dict) and data.get("error") == "rate_limit":
        snapshot = _load(path)
        snapshot["rate_limited_at"] = now
        _write(path, snapshot)


def usage_summary(snapshot: dict, *, threshold: int, now: float, max_age: int = DEFAULT_MAX_AGE) -> dict:
    """Lowest remaining percentage across live windows, rounded down (conservative)."""
    if type(threshold) is not int or not 0 <= threshold <= 100:
        raise ValueError("Expected a threshold between 0 and 100")
    observed = _number(snapshot.get("observed_at"))
    if not 0 <= now - observed <= max_age:
        raise UsageUnavailable  # stale or future-dated snapshot

    limited = snapshot.get("rate_limited_at")
    if limited is not None and _number(limited) >= observed:
        # A usage limit was hit after the last good reading: treat as exhausted.
        return {"provider": "claude-code", "remaining_percent": 0, "available": False, "event": "rate_limited"}

    windows = snapshot.get("windows")
    if not isinstance(windows, dict):
        raise UsageUnavailable
    remaining = []
    for name in WINDOWS:
        window = windows.get(name)
        if window is None:
            continue
        if not isinstance(window, dict):
            raise UsageUnavailable
        used = _number(window.get("used_percentage"))
        resets = _number(window.get("resets_at"))
        if not 0 <= used <= 100:
            raise UsageUnavailable
        if resets <= now:
            continue  # Claude Code drops a window once it resets; the reading is outdated
        remaining.append(math.floor(100 - used))
    if not remaining:
        raise UsageUnavailable  # API-key users, first turn, or every window expired
    percent = min(remaining)
    return {
        "provider": "claude-code",
        "remaining_percent": percent,
        "available": percent > 0,
        "event": "low_quota" if percent <= threshold else "above_threshold",
    }


def read_usage(path: Path, threshold: int, now: float, max_age: int = DEFAULT_MAX_AGE) -> dict:
    snapshot = _load(path)
    if not snapshot:
        raise UsageUnavailable
    return usage_summary(snapshot, threshold=threshold, now=now, max_age=max_age)
