"""Least-privilege Redis 7 ACL generator mapping protocol roles to keys & commands.

Round 4 (Track A):
* A24/A26: `+client` narrowed to `+client|setinfo +client|id` (no SETNAME spoofing, no TRACKING etc.).
* A19/A20/A21: `inbox_mode="pair"` switches every non-admin user to per-pair inbox streams and
  per-sender shared-stream slices (see `agent_collab.redis_gate`), so no user ever holds write
  access to a stream carrying someone else's messages (XADD MAXLEN/MINID trimming and max-id
  bricking can then only hit the attacker's own outgoing stream). `legacy` keeps today's layout
  until the bridge is wired to the pair contract.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable

from agent_collab.redis_gate import INBOX_MODE_LEGACY, INBOX_MODES, acl_key_selectors, acl_lock_selectors
from agent_collab.schema import Role

# Only the CLIENT subcommands redis-py needs on connect (CLIENT SETINFO lib-name/lib-ver) and for ids.
CLIENT_SUBCOMMANDS = "+client|setinfo +client|id"

_WORKER_COMMANDS = (
    "+xadd +xread +xreadgroup +xack +xgroup|create +xrange +xlen "
    f"+get +set +exists +ping {CLIENT_SUBCOMMANDS} +hello -@dangerous"
)
_OVERSIGHT_COMMANDS = (
    "+xadd +xread +xreadgroup +xack +xgroup +xrange +xlen +xtrim "
    f"+get +set +exists +ping {CLIENT_SUBCOMMANDS} +hello -@dangerous"
)


# On restart Redis replays its append-only log as the `default` user, and checks permissions for
# commands inside MULTI/EXEC. Consumer-group progress (XCLAIM, XGROUP SETID) is logged that way, so a
# bare `user default off` made Redis drop it and deliver every old message again. These rights are
# for that replay only: the user stays off and has no password, so no client can log in as it.
AOF_REPLAY_USER = "user default off resetpass resetchannels ~* -@all +@write +select"


@dataclass(frozen=True)
class AclUserSpec:
    username: str
    password: str
    role: Role
    project: str
    inbox_mode: str = INBOX_MODE_LEGACY

    def to_acl_line(self) -> str:
        if self.inbox_mode not in INBOX_MODES:
            raise ValueError(f"Invalid inbox mode '{self.inbox_mode}'; expected one of {INBOX_MODES}.")
        p = self.project
        # Always deny dangerous commands; whitelist only needed stream/string commands.
        # Per-agent receipt keys (`~receipt:*:{self}` + `%R~receipt:*`) prevent receipt overwrite DoS (A8).
        if self.role == Role.ADMIN:
            return (
                f"user {self.username} on >{self.password} "
                f"~{p}:* +@read +@write +@stream +@keyspace +@connection -@dangerous -flushall -flushdb"
            )
        selectors = " ".join(acl_key_selectors(p, self.username, self.role, self.inbox_mode))
        commands = _OVERSIGHT_COMMANDS if self.role in (Role.MANAGER, Role.ORCHESTRATOR) else _WORKER_COMMANDS
        locks = " ".join(acl_lock_selectors(p, self.username))
        return f"user {self.username} on >{self.password} {selectors} {commands} {locks}"


def generate_acl_file(
    users: Iterable[AclUserSpec],
    output_path: Path,
    admin_password: str | None = None,
) -> Path:
    """Write a Redis 7 `users.acl` file with default user disabled."""
    lines = [AOF_REPLAY_USER]
    if admin_password:
        lines.append(
            f"user root on >{admin_password} ~* &* +@all"
        )
    for spec in users:
        lines.append(spec.to_acl_line())
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return output_path


def generate_default_passwords(names: Iterable[str]) -> Dict[str, str]:
    """Generate strong random passwords (never hard-coded in source)."""
    return {name: secrets.token_urlsafe(24) for name in names}
