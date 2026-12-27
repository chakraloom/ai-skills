"""Advisory file reservations for cooperating agents using SQLite or a shared Redis board."""

from __future__ import annotations

import hashlib
import json
import os
import random
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from typing import Literal

import redis

from agent_collab.schema import MAX_TASK_LEN, validate_safe_id


def _canonical(root: Path, entry: str) -> str:
    """Resolve aliases and reject directories or paths outside this checkout."""
    relative = Path(entry)
    if not entry.strip() or relative.anchor or ".." in relative.parts:
        raise ValueError("Expected a project-relative file")
    target = (root / relative).resolve()
    if target.is_dir() or not target.is_relative_to(root):
        raise ValueError("Expected a file inside this checkout")
    return os.path.normcase(str(target.relative_to(root)))


class InvalidReservation(ValueError):
    """A shared claim lacks a required lease or metadata."""


def _read_slots(
    client: redis.Redis,
    slots: dict[str, tuple[str, str]],
    agent: str,
    task: str,
    *,
    created: set[str] | None = None,
) -> tuple[set[str], list[dict]]:
    """Use one MGET snapshot for the batch. Redis TTL is authoritative after renewal."""
    conflicts = []
    held = set()
    # Read our entries first from the same snapshot. Only existing leases
    # for this exact task may ignore later peer entries on the same path.
    existing_paths = set()
    keys = sorted(slots, key=lambda key: slots[key][1] != agent)
    for key, raw in zip(keys, client.mget(keys), strict=True):
        if raw is None:
            continue
        path, owner = slots[key]
        if owner != agent and path in existing_paths:
            continue
        ttl = client.pttl(key)
        if ttl == -1:
            raise InvalidReservation(
                "Redis reservation has no TTL. Ask the board operator to check it."
            )
        if ttl <= 0:
            continue
        try:
            record = json.loads(raw)
        except (ValueError, RecursionError) as exc:
            raise InvalidReservation("Invalid Redis reservation metadata.") from exc
        if (
            not isinstance(record, dict)
            or type(record.get("v")) is not int
            or record["v"] != 1
            or type(record.get("expires")) is not int
            or not isinstance(record.get("task"), str)
        ):
            raise InvalidReservation("Invalid Redis reservation metadata.")
        try:
            validate_safe_id(record["task"], "task", MAX_TASK_LEN)
        except ValueError as exc:
            raise InvalidReservation("Invalid Redis reservation task.") from exc
        if (owner, record["task"]) == (agent, task):
            held.add(key)
            if created is not None and key not in created:
                existing_paths.add(path)
        else:
            conflicts.append(
                {
                    "path": path,
                    "agent": owner,
                    "task": record["task"],
                    "expires": int(time.time() + ttl / 1000),
                }
            )
    return held, conflicts


def _reserve_redis(
    client: redis.Redis,
    project: str,
    repo_id: str,
    agent: str,
    task: str,
    paths: list[str],
    action: str,
    minutes: int,
    owners: set[str],
) -> dict:
    """Publish our intent before checking peers. Each agent writes only its own slots."""
    if agent not in owners:
        raise ValueError("Redis reservations require an active approved agent")
    validate_safe_id(repo_id, "repo_id")
    for owner in owners:
        validate_safe_id(owner, "owner")
    slots = {}
    for path in paths:
        digest = hashlib.sha256(f"{repo_id}\0{path}".encode()).hexdigest()
        for owner in sorted(owners):
            slots[f"{project}:lock:{digest}:{owner}"] = (path, owner)
    own = [key for key, (_, owner) in slots.items() if owner == agent]

    if action != "claim":
        held, conflicts = _read_slots(
            client, slots, agent, task, created=set() if action == "release" else None
        )
        if conflicts:
            return {"event": "conflict", "conflicts": conflicts}
        if action == "release" and held:
            client.delete(*sorted(held))
        return {
            "event": "released" if action == "release" else "available",
            "files": paths,
        }

    ttl = minutes * 60
    for attempt in range(6):
        if attempt:
            time.sleep(random.uniform(0.01, 0.1))
        expires = int(time.time()) + ttl
        value = json.dumps({"v": 1, "task": task, "expires": expires})
        created = set()
        try:
            for key in own:
                if client.set(key, value, nx=True, ex=ttl):
                    created.add(key)
            held, conflicts = _read_slots(client, slots, agent, task, created=created)
            if conflicts or len(held) != len(own):
                continue
            if not all(
                client.pexpire(key, ttl * 1000) for key in own if key not in created
            ):
                continue  # a previous claim expired while we were renewing
            created.clear()
            return {"event": "claimed", "files": paths, "expires": expires}
        finally:
            # Never roll back an earlier claim, even if another file conflicted.
            for key in created:
                raw = client.get(key)
                if raw in (value, value.encode("utf-8")):
                    client.delete(key)
    if conflicts:
        return {"event": "conflict", "conflicts": conflicts}
    raise redis.RedisError("Reservations expired while claiming. Retry the request.")


def reserve_files(
    *,
    state: Path,
    root: Path,
    project: str,
    agent: str,
    task: str,
    files: list[str],
    action: Literal["claim", "release", "check"],
    minutes: int = 30,
    redis_client: redis.Redis | None = None,
    owners: set[str] | None = None,
    repo_id: str | None = None,
) -> dict:
    """Coordinate a batch of files. Only a matching agent/task can renew."""
    validate_safe_id(project, "project")
    validate_safe_id(agent, "agent")
    validate_safe_id(task, "task", MAX_TASK_LEN)
    if (
        action not in {"claim", "release", "check"}
        or not files
        or not 1 <= minutes <= 1440
    ):
        raise ValueError("Invalid reservation request")
    root = root.resolve(strict=True)
    if not root.is_dir():
        raise ValueError("Expected a project directory")
    paths = sorted({_canonical(root, f) for f in files})
    if redis_client is not None:
        # Fold case on every host so a Windows checkout agrees with POSIX.
        portable = sorted({Path(path).as_posix().casefold() for path in paths})
        return _reserve_redis(
            redis_client,
            project,
            repo_id or project,
            agent,
            task,
            portable,
            action,
            minutes,
            owners or set(),
        )

    scope = (project, os.path.normcase(str(root)))
    state.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(state / "reservations.sqlite3", timeout=5)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            """CREATE TABLE IF NOT EXISTS claims (
                project TEXT, root TEXT, path TEXT, agent TEXT, task TEXT, expires INTEGER,
                PRIMARY KEY(project, root, path)
            )"""
        )
        now = int(time.time())
        db.execute("DELETE FROM claims WHERE expires <= ?", (now,))
        conflicts = []
        for path in paths:
            owner = db.execute(
                "SELECT agent, task, expires FROM claims WHERE project=? AND root=? AND path=?",
                (*scope, path),
            ).fetchone()
            if owner and owner[:2] != (agent, task):
                conflicts.append(
                    {
                        "path": path,
                        "agent": owner[0],
                        "task": owner[1],
                        "expires": owner[2],
                    }
                )
        if conflicts:
            return {"event": "conflict", "conflicts": conflicts}

        if action == "release":
            db.executemany(
                "DELETE FROM claims WHERE project=? AND root=? AND path=? AND agent=? AND task=?",
                [(*scope, p, agent, task) for p in paths],
            )
            return {"event": "released", "files": paths}
        if action == "check":
            return {"event": "available", "files": paths}

        expires = now + minutes * 60
        db.executemany(
            "INSERT OR REPLACE INTO claims VALUES (?, ?, ?, ?, ?, ?)",
            [(*scope, p, agent, task, expires) for p in paths],
        )
        return {"event": "claimed", "files": paths, "expires": expires}
