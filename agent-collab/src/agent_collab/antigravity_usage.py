"""Read Antigravity quota and opt-in local liveness from documented signals only.

Supported sources:
* `agy usage --json` (CLI v1.5.22+) for personal plan pools (Free / Plus / Pro / Ultra).
  Workspace shared-quota summaries without numeric buckets and BYOK / Vertex API-key
  billing raise `UsageUnavailable` instead of fabricating consumer 5-hour timers.
* Documented Connect HTTP+JSON `ConversationService` ONLY when
  `ANTIGRAVITY_LS_ADDRESS` and `ANTIGRAVITY_CSRF_TOKEN` are explicitly provided.
  Reads ONLY `state.runState` / HTTP reachability; never reads transcripts or logs tokens.
"""

from __future__ import annotations

import json
import math
import os
import subprocess
import urllib.error
import urllib.request
from collections.abc import Mapping
from datetime import UTC
from typing import Any, Literal

from agent_collab.codex_usage import executable_candidates, find_executable
from agent_collab.schema import parse_utc_iso

AvailabilityState = bool | Literal["unknown"]
_CONVERSATION_SERVICE = "product.v1.ConversationService"


class UsageUnavailable(Exception):
    """No trustworthy Antigravity quota measurement is available."""


def _classify_tier(raw: Mapping[str, Any]) -> str:
    joined = " ".join(
        str(raw.get(k) or "") for k in ("plan", "tier", "accountType", "account_type", "billingMode", "billing_mode")
    ).lower()
    if any(k in joined for k in ("byok", "gemini_api_key", "api_key", "api-key", "vertex")):
        return "byok_api"
    if any(k in joined for k in ("workspace", "business", "team standard", "team premium")):
        return "workspace_payg" if ("payg" in joined or "pay-as-you-go" in joined) else "workspace_team"
    for name in ("ultra", "pro", "plus", "free", "personal"):
        if name in joined:
            return f"personal_{'free' if name == 'personal' else name}"
    return "unknown"


def _extract_percent(entry: Mapping[str, Any]) -> float | None:
    for keys, maximum, used in (
        (("remainingPercent", "remaining_percent"), 100, False),
        (("remainingFraction", "remaining_fraction"), 1, False),
        (("usedPercent", "used_percent"), 100, True),
    ):
        for key in keys:
            if key not in entry:
                continue
            value = entry[key]
            if type(value) not in (int, float) or not 0 <= value <= maximum:
                raise UsageUnavailable("invalid quota measurement")
            if maximum == 1:
                return value * 100.0
            return 100.0 - value if used else float(value)
    return None


def _extract_reset(entry: Mapping[str, Any]) -> str | None:
    for key in ("resetsAt", "resets_at", "resetTime", "reset_time"):
        val = entry.get(key)
        if not val:
            continue
        try:
            dt = parse_utc_iso(str(val))
            return dt.astimezone(UTC).isoformat().replace("+00:00", "Z")
        except (ValueError, TypeError):
            return None
    return None


def _collect_buckets(raw: Mapping[str, Any]) -> list[tuple[str, Mapping[str, Any]]]:
    items: list[tuple[str, Mapping[str, Any]]] = []
    for key in ("buckets", "pools", "quotas", "models"):
        container = raw.get(key)
        if isinstance(container, list):
            for idx, entry in enumerate(container):
                if isinstance(entry, Mapping):
                    name = str(entry.get("name") or entry.get("pool") or entry.get("model") or f"{key}[{idx}]")
                    items.append((name, entry))
        elif isinstance(container, Mapping):
            for name, entry in container.items():
                if isinstance(entry, Mapping):
                    items.append((str(name), entry))
    return items


def parse_agy_usage(
    payload: str | Mapping[str, Any],
    *,
    threshold: int = 10,
    model_pool: str | None = None,
) -> dict[str, Any]:
    """Parse `agy usage --json` into a conservative quota summary."""
    if type(threshold) is not int or not 0 <= threshold <= 100:
        raise ValueError("Expected a threshold between 0 and 100")
    if isinstance(payload, str):
        try:
            data = json.loads(payload)
        except (ValueError, RecursionError) as exc:
            raise UsageUnavailable("unparseable agy usage JSON") from exc
    elif isinstance(payload, Mapping):
        data = dict(payload)
    else:
        raise UsageUnavailable("invalid agy usage payload")

    if not isinstance(data, Mapping) or not data:
        raise UsageUnavailable("empty agy usage payload")

    tier = _classify_tier(data)
    if tier == "byok_api":
        raise UsageUnavailable("BYOK / API-key billing is not tracked by agy usage")

    candidates: list[tuple[str, float, str | None]] = []
    for name, entry in _collect_buckets(data):
        pct = _extract_percent(entry)
        if pct is not None:
            candidates.append((name, pct, _extract_reset(entry)))
    if not candidates:
        top_pct = _extract_percent(data)
        if top_pct is not None:
            candidates.append(("default", top_pct, _extract_reset(data)))

    if not candidates:
        raise UsageUnavailable(
            "workspace shared-quota summary has no numeric bucket"
            if tier in ("workspace_team", "workspace_payg")
            else "no numeric quota bucket in agy usage output"
        )

    if model_pool is not None:
        target = model_pool.strip().lower()
        matches = [c for c in candidates if c[0].lower() == target]
        if not matches:
            raise UsageUnavailable("requested model pool not found")
        pool_name, raw_pct, resets_at = min(matches, key=lambda item: item[1])
    else:
        pool_name, raw_pct, resets_at = min(candidates, key=lambda item: item[1])

    # Workspace shared-quota tiers never fabricate consumer 5h reset timers.
    if tier in ("workspace_team", "workspace_payg"):
        resets_at = resets_at if resets_at else None

    percent = max(0, min(100, math.floor(raw_pct)))
    return {
        "provider": "antigravity",
        "remaining_percent": percent,
        "resets_at": resets_at,
        "available": percent > 0,
        "plan_tier": tier,
        "pool_name": pool_name,
        "event": "low_quota" if percent <= threshold else "above_threshold",
    }


_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1", "[::1]"}


def _loopback_base_url(address: str) -> str | None:
    """Plain-http base URL for a loopback host[:port], or None for anything else."""
    from urllib.parse import urlsplit

    raw = address.rstrip("/")
    parts = urlsplit(raw if "://" in raw else f"http://{raw}")
    if parts.scheme != "http" or parts.path not in ("", "/") or parts.query or parts.username or parts.password:
        return None
    host = (parts.hostname or "").lower()
    if host not in _LOOPBACK_HOSTS:
        return None
    try:
        port = parts.port
    except ValueError:
        return None
    netloc = f"[{host}]" if ":" in host else host
    return f"http://{netloc}:{port}" if port else f"http://{netloc}"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def probe_availability(
    *,
    ls_address: str | None = None,
    csrf_token: str | None = None,
    conversation_id: str | None = None,
    timeout: float = 3.0,
    opener: Any = None,
) -> AvailabilityState:
    """Opt-in liveness probe via documented `ConversationService` only."""
    address = (ls_address if ls_address is not None else os.environ.get("ANTIGRAVITY_LS_ADDRESS", "")).strip()
    token = (csrf_token if csrf_token is not None else os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "")).strip()
    if not address or not token:
        return "unknown"

    base_url = _loopback_base_url(address)
    if base_url is None:
        # The CSRF token authenticates the local language server: never send it off-host.
        return "unknown"
    if conversation_id:
        url = f"{base_url}/{_CONVERSATION_SERVICE}/GetConversation"
        body = json.dumps({"conversationId": conversation_id}).encode("utf-8")
    else:
        url = f"{base_url}/{_CONVERSATION_SERVICE}/ListConversations"
        body = b"{}"

    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Connect-Protocol-Version": "1",
            "x-antigravity-csrf-token": token,
        },
    )
    open_fn = opener
    if open_fn is None:
        open_fn = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect()).open
    try:
        with open_fn(req, timeout=timeout) as resp:
            status = getattr(resp, "status", 200)
            if status in (401, 403):
                return "unknown"
            if status >= 500:
                return False
            if status != 200:
                return "unknown"
            raw = resp.read()
    except urllib.error.HTTPError as exc:
        if exc.code >= 500:
            return False
        return "unknown"
    except (urllib.error.URLError, TimeoutError, OSError):
        return False

    if conversation_id:
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (ValueError, RecursionError):
            return "unknown"
        state = payload.get("state") if isinstance(payload, Mapping) else None
        if isinstance(state, Mapping) and state.get("runState") in {
            "RUN_STATE_IDLE",
            "RUN_STATE_RUNNING",
            "RUN_STATE_CANCELLING",
        }:
            return True
        return "unknown"  # reachable, but this conversation's state is not a known live state
    return True


def read_usage(
    *,
    threshold: int = 10,
    agy_bin: str | None = None,
    model_pool: str | None = None,
    timeout: float = 10.0,
) -> dict[str, Any]:
    """Invoke `agy usage --json` safely (`shell=False`) and return normalized summary."""
    override = agy_bin or os.environ.get("AGY_CLI_BIN")
    if override:
        # Let the OS open explicit candidates, never retry with a bare name.
        candidates = executable_candidates(override)
    else:
        resolved = find_executable("agy")
        candidates = iter([resolved] if resolved else [])
    for executable in candidates:
        try:
            completed = subprocess.run(
                [executable, "usage", "--json"],
                shell=False,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
            break
        except FileNotFoundError:
            continue
        except (subprocess.TimeoutExpired, OSError) as exc:
            raise UsageUnavailable("agy CLI failed") from exc
    else:
        raise UsageUnavailable("agy CLI not found")
    if completed.returncode != 0:
        raise UsageUnavailable(f"agy CLI exited {completed.returncode}")
    return parse_agy_usage(completed.stdout, threshold=threshold, model_pool=model_pool)
