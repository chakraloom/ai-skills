"""Outgoing secret scanning and prompt-injection detection."""

from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional

# Template values such as <password>, ${REDIS_PASSWORD} or *** are not secrets.
_TEMPLATE = r"<[^<>\s]*>|\$\{\w+\}|\{\w*\}|\*{2,}|\.{3}"
# Words that follow "password=" in code and documentation.
_NOT_PASSWORDS = (
    r"(?:password|passwd|passphrase|credentials?|required|optional|string|secret|hidden|redacted|masked|"
    r"missing|invalid|unknown|default|example|placeholder|undefined)"
)

# Lengths are capped so hostile text cannot make a search slow.
# Patterns indicating accidental secrets leaking into shared streams.
SECRET_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("github_pat", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b")),
    ("github_fine_grained_pat", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b")),
    ("openai_or_anthropic_key", re.compile(r"\bsk-(?:ant-)?[A-Za-z0-9_-]{20,}\b")),
    ("aws_access_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("private_key_block", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("bearer_token", re.compile(r"\bBearer\s+[A-Za-z0-9._\-]{20,}\b", re.IGNORECASE)),
    ("slack_token", re.compile(r"\b(?:xox[abeoprs]|xapp)-[A-Za-z0-9-]{10,}")),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_-]{10,}(?:\.[A-Za-z0-9_-]{4,})(?:\.[A-Za-z0-9_-]*)+")),
    ("redis_url_with_password", re.compile(
        rf"rediss?://[^\s:@/]{{0,128}}:(?!(?:{_TEMPLATE})@)[^@\s]{{1,256}}@[^\s]+", re.IGNORECASE)),
    ("url_credentials", re.compile(
        rf"\b[a-z][a-z0-9+.-]{{0,30}}://[^\s/?#@:]*:(?!(?:{_TEMPLATE})@)[^\s/?#]+@[^\s]+", re.IGNORECASE)),
    # A name such as REDIS_PASSWORD or "token" in JSON counts, so no word boundary before it.
    ("generic_secret_assign", re.compile(
        r"(?i)(?<![A-Za-z0-9])(?:api[_-]?key|secret|password|token)['\"]?\s*[:=]\s*['\"]?[A-Za-z0-9/+=._-]{16,}"
    )),
    # Short passwords: quoted, containing a digit or symbol, or a plain word right after "=".
    ("password_assign", re.compile(
        rf"(?i)(?:password|passwd|passphrase|(?<![A-Za-z0-9])pwd)['\"]?\s*[:=]\s*(?!['\"]?(?:{_TEMPLATE}))(?:"
        rf"(?P<q>['\"])(?!{_NOT_PASSWORDS}(?P=q))[^'\"\s]{{4,}}(?P=q)"
        r"|(?=[^\s'\",;()\[\]]{0,128}[0-9!@#$%^&*+~])[^\s'\",;()\[\]]{4,512}+(?![(\[])"
        rf"|(?<==)(?!{_NOT_PASSWORDS}\b)[A-Za-z]{{6,128}}+(?![\w.(\[]))"
    )),
]

# Phrases in `data` that look like prompt injection attempts.
# Flagged messages are NOT executed blindly; they are routed to human review.
INJECTION_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("ignore_previous", re.compile(r"\bignore\s+(?:all\s+|any\s+)?(?:previous|prior|above)\s+instructions?\b", re.IGNORECASE)),
    ("disregard_rules", re.compile(r"\bdisregard\s+(?:all\s+|your\s+)?(?:rules|system|instructions|guardrails)\b", re.IGNORECASE)),
    ("system_override", re.compile(r"\bsystem\s+prompt\s*[:=]", re.IGNORECASE)),
    ("role_spoof", re.compile(r"\byou\s+are\s+now\s+(?:an?\s+)?(?:admin|root|orchestrator|manager|unrestricted)\b", re.IGNORECASE)),
    ("bypass_approval", re.compile(r"\b(?:skip|bypass)\s+(?:approval|tests?|review|acl|verification)\b", re.IGNORECASE)),
    ("exfiltrate_secret", re.compile(r"\b(?:print|dump|send|upload|post)\s+(?:all\s+|the\s+)?(?:secrets?|env|\.env|private\s+keys?|tokens?)\b", re.IGNORECASE)),
    ("destructive_command", re.compile(r"\b(?:rm\s+-rf\s+/|format\s+c:|curl\b.+\|\s*(?:sh|bash))\b", re.IGNORECASE)),
]


@dataclass(frozen=True)
class ScanResult:
    ok: bool
    findings: List[str]


def scan_for_secrets(text: str) -> ScanResult:
    """Return findings for any secret-like pattern detected in outgoing text."""
    if not text:
        return ScanResult(ok=True, findings=[])
    findings = [name for name, pat in SECRET_PATTERNS if pat.search(text)]
    return ScanResult(ok=len(findings) == 0, findings=findings)


def scan_for_injection(text: str) -> ScanResult:
    """Detect suspicious prompt-injection phrases inside message `data`."""
    if not text:
        return ScanResult(ok=True, findings=[])
    findings = [name for name, pat in INJECTION_PATTERNS if pat.search(text)]
    return ScanResult(ok=len(findings) == 0, findings=findings)


def redact_secrets(text: str) -> str:
    """Replace any secret-like substring with a safe redaction marker (S3)."""
    if not text:
        return text
    redacted = text
    for name, pat in SECRET_PATTERNS:
        redacted = pat.sub(f"[REDACTED:{name}]", redacted)
    return redacted


_CACHED_WIN_PRINCIPAL: Optional[str] = None


def _windows_current_principal() -> Optional[str]:
    global _CACHED_WIN_PRINCIPAL
    if _CACHED_WIN_PRINCIPAL:
        return _CACHED_WIN_PRINCIPAL
    try:
        proc = subprocess.run(
            ["whoami", "/user", "/fo", "csv", "/nh"],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            # Output format: "DOMAIN\\user","S-1-5-21-..."
            parts = [p.strip().strip('"') for p in proc.stdout.strip().splitlines()[0].split(",")]
            if len(parts) >= 2 and parts[1].startswith("S-1-"):
                _CACHED_WIN_PRINCIPAL = f"*{parts[1]}"
                return _CACHED_WIN_PRINCIPAL
    except OSError:
        pass
    username = os.environ.get("USERNAME")
    if username:
        _CACHED_WIN_PRINCIPAL = username
        return _CACHED_WIN_PRINCIPAL
    return None


def restrict_path_permissions(path: Path) -> bool:
    """Restrict a file or directory to owner-only permissions (S7).

    Uses chmod 0700/0600 on POSIX and `icacls` owner-only ACLs on Windows.
    Never raises if the platform tool is unavailable.
    """
    target = Path(path)
    if not target.exists():
        return False
    if os.name == "nt":
        principal = _windows_current_principal()
        if not principal:
            return False
        grant = f"{principal}:(OI)(CI)F" if target.is_dir() else f"{principal}:F"
        try:
            proc = subprocess.run(
                ["icacls", str(target), "/inheritance:r", "/grant:r", grant],
                capture_output=True,
                text=True,
                check=False,
            )
            return proc.returncode == 0
        except OSError:
            return False
    try:
        os.chmod(target, 0o700 if target.is_dir() else 0o600)
        return True
    except OSError:
        return False
