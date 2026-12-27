"""Read Codex usage through the app-server protocol without starting a turn."""

from __future__ import annotations

import asyncio
import json
import os
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any


class UsageUnavailable(Exception):
    """No trustworthy rate-limit measurement is available."""


def executable_candidates(command: str) -> Iterator[str]:
    """Use only absolute PATH entries or an explicit absolute executable.

    Windows may implicitly prepend the working directory to a name lookup,
    even with an explicit search path. Always launch by absolute path.
    """
    requested = Path(command)
    if requested.is_absolute():
        directories = [requested.parent]
    elif requested.name == command:
        directories = [Path(part) for part in os.get_exec_path() if part]
    else:
        return
    cwd = Path.cwd().resolve()
    suffixes = ("",)
    if os.name == "nt" and not requested.suffix:
        suffixes = (".exe", ".com", ".bat", ".cmd")
    for directory in directories:
        if not directory.is_absolute():
            continue
        for suffix in suffixes:
            candidate = directory / (requested.name + suffix)
            try:
                if directory.resolve() == cwd or candidate.resolve().parent == cwd:
                    continue
            except (OSError, RuntimeError):
                continue
            yield str(candidate)


def find_executable(command: str) -> str | None:
    for path in executable_candidates(command):
        if os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    return None


def usage_summary(result: dict[str, Any], *, threshold: int, now: int) -> dict[str, Any]:
    """Use the default Codex bucket only. Never combine unrelated product limits."""
    if type(threshold) is not int or not 0 <= threshold <= 100:
        raise ValueError("Expected a threshold between 0 and 100")
    buckets = result.get("rateLimitsByLimitId")
    if buckets is not None and not isinstance(buckets, dict):
        raise UsageUnavailable
    snapshot = buckets.get("codex") if buckets else result.get("rateLimits")
    if not isinstance(snapshot, dict) or snapshot.get("limitId") not in (None, "codex"):
        raise UsageUnavailable

    remaining = []
    for key in ("primary", "secondary"):
        window = snapshot.get(key)
        if window is None:
            continue
        if not isinstance(window, dict):
            raise UsageUnavailable
        used = window.get("usedPercent")
        reset = window.get("resetsAt")
        if type(used) is not int or not 0 <= used <= 100:
            raise UsageUnavailable
        if reset is not None and (type(reset) is not int or reset <= now):
            raise UsageUnavailable
        remaining.append(100 - used)
    if not remaining:
        raise UsageUnavailable
    percent = min(remaining)
    return {
        "provider": "codex",
        "remaining_percent": percent,
        "event": "low_quota" if percent <= threshold else "above_threshold",
    }


async def _exchange(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> dict:
    """Use fixed RPC methods. Ignore asynchronous notifications and suppress raw errors."""

    async def send(payload: dict) -> None:
        writer.write(json.dumps(payload).encode("utf-8") + b"\n")
        await writer.drain()

    async def request(identifier: int, method: str, params: dict) -> dict:
        await send({"id": identifier, "method": method, "params": params})
        while line := await reader.readline():
            try:
                message = json.loads(line)
            except (ValueError, RecursionError) as exc:
                raise UsageUnavailable from exc
            if not isinstance(message, dict) or ("method" in message and "id" in message):
                raise UsageUnavailable
            if "id" not in message:
                continue
            if (
                message["id"] != identifier
                or "error" in message
                or not isinstance(message.get("result"), dict)
            ):
                raise UsageUnavailable
            return message["result"]
        raise UsageUnavailable

    await request(1, "initialize", {"clientInfo": {"name": "agent_collab", "version": "0.1.0"}})
    await send({"method": "initialized", "params": {}})
    return await request(2, "account/rateLimits/read", {"excludeResetCreditDetails": True})


async def read_usage(threshold: int) -> dict:
    """Start a short-lived stdio server. Never print account data or provider diagnostics."""
    executable = find_executable("codex")
    if not executable:
        raise UsageUnavailable
    child = await asyncio.create_subprocess_exec(
        executable,
        "app-server",
        "--listen",
        "stdio://",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        limit=1024 * 1024,
    )
    try:
        async with asyncio.timeout(20):
            response = await _exchange(child.stdout, child.stdin)
        return usage_summary(response, threshold=threshold, now=int(time.time()))
    finally:
        child.stdin.close()
        try:
            await asyncio.wait_for(child.wait(), timeout=3)
        except TimeoutError:
            if child.returncode is None:
                child.kill()
            await child.wait()
