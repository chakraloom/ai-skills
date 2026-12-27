"""libsodium (PyNaCl) hybrid multi-recipient signing, sealing, key registry, pinned Manager root key,
Manager-signed approvals/delegations/revocations.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from nacl.exceptions import BadSignatureError, CryptoError
from nacl.public import PrivateKey, PublicKey, SealedBox
from nacl.secret import SecretBox
from nacl.signing import SigningKey, VerifyKey
from nacl.utils import random as nacl_random

from agent_collab.schema import (
    PROTOCOL_VERSION,
    Role,
    WireEnvelope,
    parse_utc_iso,
    utc_now_iso,
    validate_safe_id,
)
from agent_collab.security import restrict_path_permissions


def _b64e(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def _b64d(text: str) -> bytes:
    return base64.b64decode(text.encode("ascii"))


def _canonical_sign_bytes(
    version: str,
    msg_id: str,
    target: str,
    sender: str,
    recipients: List[str],
    key_id: str,
    wrapped_keys: Dict[str, str],
    ciphertext_b64: str,
    timestamp: str,
) -> bytes:
    payload = {
        "version": version,
        "msg_id": msg_id,
        "target": target,
        "sender": sender,
        "recipients": sorted(recipients),
        "key_id": key_id,
        "wrapped_keys": wrapped_keys,
        "ciphertext_b64": ciphertext_b64,
        "timestamp": timestamp,
    }
    return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")


@dataclass
class AgentPrivateKeys:
    agent_id: str
    key_id: str
    sign_private_b64: str
    box_private_b64: str
    sign_public_b64: str
    box_public_b64: str
    created_at: str

    def public_record(self, role: Role, vendor: str = "generic") -> "AgentPublicRecord":
        return AgentPublicRecord(
            agent_id=self.agent_id,
            key_id=self.key_id,
            role=role.value,
            vendor=vendor,
            sign_public_b64=self.sign_public_b64,
            box_public_b64=self.box_public_b64,
            created_at=self.created_at,
        )


@dataclass
class AgentPublicRecord:
    agent_id: str
    key_id: str
    role: str
    vendor: str
    sign_public_b64: str
    box_public_b64: str
    created_at: str
    approved: bool = False
    approved_by: Optional[str] = None
    approval_sig_b64: Optional[str] = None


def _approval_sign_bytes(rec: AgentPublicRecord) -> bytes:
    payload = {
        "agent_id": rec.agent_id,
        "key_id": rec.key_id,
        "role": rec.role,
        "vendor": rec.vendor,
        "sign_public_b64": rec.sign_public_b64,
        "box_public_b64": rec.box_public_b64,
        "approved": True,
    }
    return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _revocation_sign_bytes(agent_id: str, key_id: Optional[str], reason: str, revoked_at: str) -> bytes:
    payload = {
        "agent_id": agent_id,
        "key_id": key_id,
        "reason": reason,
        "revoked_at": revoked_at,
    }
    return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")


@dataclass
class RoleDelegation:
    agent_id: str
    role: str
    granted_by: str
    granted_at: str
    expires_at: str
    delegation_sig_b64: Optional[str] = None

    def is_active(self, now: Optional[datetime] = None) -> bool:
        ref = now or datetime.now(timezone.utc)
        try:
            exp = parse_utc_iso(self.expires_at)
        except (ValueError, TypeError):
            return False
        return ref < exp


def _delegation_sign_bytes(d: RoleDelegation) -> bytes:
    payload = {
        "agent_id": d.agent_id,
        "role": d.role,
        "granted_by": d.granted_by,
        "granted_at": d.granted_at,
        "expires_at": d.expires_at,
    }
    return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")


def generate_keypair(agent_id: str) -> AgentPrivateKeys:
    """Generate fresh Ed25519 signing + X25519 encryption keys using libsodium."""
    validate_safe_id(agent_id, label="agent_id")
    sign_sk = SigningKey.generate()
    box_sk = PrivateKey.generate()
    sign_pk = sign_sk.verify_key
    box_pk = box_sk.public_key
    key_id = hashlib.sha256(bytes(sign_pk) + bytes(box_pk)).hexdigest()[:16]
    return AgentPrivateKeys(
        agent_id=agent_id,
        key_id=key_id,
        sign_private_b64=_b64e(bytes(sign_sk)),
        box_private_b64=_b64e(bytes(box_sk)),
        sign_public_b64=_b64e(bytes(sign_pk)),
        box_public_b64=_b64e(bytes(box_pk)),
        created_at=utc_now_iso(),
    )


def save_private_keys(keys: AgentPrivateKeys, directory: Path) -> Path:
    validate_safe_id(keys.agent_id, label="agent_id")
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    restrict_path_permissions(directory)
    path = directory / f"{keys.agent_id}.key.json"
    path.write_text(json.dumps(asdict(keys), indent=2), encoding="utf-8")
    restrict_path_permissions(path)
    return path


def load_private_keys(path: Path) -> AgentPrivateKeys:
    data = json.loads(path.read_text(encoding="utf-8"))
    return AgentPrivateKeys(**data)


def seal_and_sign(
    plaintext: bytes,
    sender_keys: AgentPrivateKeys,
    recipient_box_public_keys: Dict[str, str],
    target: str,
    msg_id: Optional[str] = None,
    timestamp: Optional[str] = None,
) -> WireEnvelope:
    """Hybrid-encrypt plaintext once with SecretBox, wrap the key per recipient with X25519 SealedBox, and sign target + msg_id with Ed25519."""
    if not recipient_box_public_keys:
        raise ValueError("recipient_box_public_keys must not be empty.")
    if not target:
        raise ValueError("target must not be empty.")

    mid = msg_id or uuid.uuid4().hex
    ts = timestamp or utc_now_iso()
    msg_key = nacl_random(SecretBox.KEY_SIZE)
    ciphertext = SecretBox(msg_key).encrypt(plaintext)
    ciphertext_b64 = _b64e(bytes(ciphertext))

    recipients = sorted(recipient_box_public_keys.keys())
    wrapped_keys: Dict[str, str] = {}
    for rid in recipients:
        recipient_pk = PublicKey(_b64d(recipient_box_public_keys[rid]))
        wrapped = SealedBox(recipient_pk).encrypt(msg_key)
        wrapped_keys[rid] = _b64e(wrapped)

    sign_sk = SigningKey(_b64d(sender_keys.sign_private_b64))
    sig_input = _canonical_sign_bytes(
        PROTOCOL_VERSION,
        mid,
        target,
        sender_keys.agent_id,
        recipients,
        sender_keys.key_id,
        wrapped_keys,
        ciphertext_b64,
        ts,
    )
    signature_b64 = _b64e(sign_sk.sign(sig_input).signature)

    return WireEnvelope(
        version=PROTOCOL_VERSION,
        msg_id=mid,
        target=target,
        sender=sender_keys.agent_id,
        recipients=recipients,
        key_id=sender_keys.key_id,
        wrapped_keys=wrapped_keys,
        ciphertext_b64=ciphertext_b64,
        signature_b64=signature_b64,
        timestamp=ts,
    )


def verify_and_open(
    envelope: WireEnvelope,
    sender_sign_public_b64: str,
    recipient_keys: AgentPrivateKeys,
) -> bytes:
    """Verify Ed25519 signature FIRST (including target + msg_id), then unwrap per-recipient key and decrypt payload."""
    verify_key = VerifyKey(_b64d(sender_sign_public_b64))
    sig_input = _canonical_sign_bytes(
        envelope.version,
        envelope.msg_id,
        envelope.target,
        envelope.sender,
        envelope.recipients,
        envelope.key_id,
        envelope.wrapped_keys,
        envelope.ciphertext_b64,
        envelope.timestamp,
    )
    try:
        verify_key.verify(sig_input, _b64d(envelope.signature_b64))
    except BadSignatureError as exc:
        raise ValueError(f"Invalid signature from sender '{envelope.sender}'.") from exc

    if recipient_keys.agent_id not in envelope.wrapped_keys:
        raise ValueError(f"Envelope is not addressed to '{recipient_keys.agent_id}'.")

    recipient_sk = PrivateKey(_b64d(recipient_keys.box_private_b64))
    try:
        msg_key = SealedBox(recipient_sk).decrypt(_b64d(envelope.wrapped_keys[recipient_keys.agent_id]))
        return SecretBox(msg_key).decrypt(_b64d(envelope.ciphertext_b64))
    except CryptoError as exc:
        raise ValueError(f"Failed to decrypt envelope for '{recipient_keys.agent_id}'.") from exc


class KeyStore:
    """File-backed public key registry, pinned Manager root key, signed approvals/delegations/revocations.

    Stored outside git repositories (e.g. ~/.agent-collab/ or Docker mounted volume).
    """

    def __init__(self, base_dir: Path) -> None:
        self.base_dir = Path(base_dir)
        self.keys_dir = self.base_dir / "keys"
        self.registry_path = self.base_dir / "registry.json"
        self.revoked_path = self.base_dir / "revoked.json"
        self.delegations_path = self.base_dir / "delegations.json"
        self.manager_pub_path = self.base_dir / "manager.pub.json"
        self.base_dir.mkdir(parents=True, exist_ok=True)
        self.keys_dir.mkdir(parents=True, exist_ok=True)
        restrict_path_permissions(self.keys_dir)

    def agent_key_path(self, agent_id: str) -> Path:
        validate_safe_id(agent_id, label="agent_id")
        return self.keys_dir / agent_id / f"{agent_id}.key.json"

    def resolve_private_key_path(self, agent_id: str, key_file: Optional[Path] = None) -> Path:
        """Resolve an agent's private key path with per-agent isolation (P12)."""
        validate_safe_id(agent_id, label="agent_id")
        if key_file is not None:
            candidate = Path(key_file)
            if not candidate.exists():
                raise FileNotFoundError(f"Explicit key file not found at {candidate}.")
            loaded = load_private_keys(candidate)
            if loaded.agent_id != agent_id:
                raise PermissionError(
                    f"Key file '{candidate}' belongs to '{loaded.agent_id}', not '{agent_id}'."
                )
            return candidate

        env_key_file = os.environ.get("AGENT_COLLAB_KEY_FILE")
        if env_key_file:
            candidate = Path(env_key_file)
            if candidate.exists():
                try:
                    loaded = load_private_keys(candidate)
                    if loaded.agent_id == agent_id:
                        return candidate
                except (OSError, ValueError, TypeError):
                    pass

        env_keys_dir = os.environ.get("AGENT_COLLAB_KEYS_DIR")
        if env_keys_dir:
            base = Path(env_keys_dir)
            for candidate in (base / agent_id / f"{agent_id}.key.json", base / f"{agent_id}.key.json"):
                if candidate.exists():
                    return candidate

        isolated = self.agent_key_path(agent_id)
        if isolated.exists():
            return isolated

        legacy = self.keys_dir / f"{agent_id}.key.json"
        return legacy

    def has_private_key(self, agent_id: str) -> bool:
        try:
            return self.resolve_private_key_path(agent_id).exists()
        except (ValueError, PermissionError, FileNotFoundError):
            return False

    def isolate_manager_key(self, manager_id: str = "manager", offline_dir: Optional[Path] = None) -> Path:
        """Move the Manager private key out of `keys/` into a dedicated offline directory (P12)."""
        validate_safe_id(manager_id, label="manager_id")
        dest_dir = Path(offline_dir) if offline_dir is not None else (self.base_dir / "manager_offline")
        dest_dir.mkdir(parents=True, exist_ok=True)
        restrict_path_permissions(dest_dir)
        dest_path = dest_dir / f"{manager_id}.key.json"

        candidates = [self.agent_key_path(manager_id), self.keys_dir / f"{manager_id}.key.json"]
        src_path = next((p for p in candidates if p.exists()), None)
        if src_path is not None:
            dest_path.write_text(src_path.read_text(encoding="utf-8"), encoding="utf-8")
            restrict_path_permissions(dest_path)
            src_path.unlink(missing_ok=True)
            parent = src_path.parent
            if parent != self.keys_dir and parent.exists() and not any(parent.iterdir()):
                parent.rmdir()
        elif not dest_path.exists():
            raise FileNotFoundError(f"Manager private key not found for '{manager_id}'.")
        else:
            restrict_path_permissions(dest_path)
        return dest_path

    def _read_json(self, path: Path, default):
        if not path.exists():
            return default
        return json.loads(path.read_text(encoding="utf-8"))

    def _write_json(self, path: Path, payload) -> None:
        path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    # -- Pinned Manager Trust Root (closes P5) --
    def pin_manager_key(self, manager_id: str = "manager") -> Path:
        rec = self.get_public(manager_id)
        if not rec or Role(rec.role) != Role.MANAGER:
            raise ValueError(f"Agent '{manager_id}' must be registered with role 'manager' to pin.")
        payload = {
            "agent_id": rec.agent_id,
            "key_id": rec.key_id,
            "sign_public_b64": rec.sign_public_b64,
        }
        self._write_json(self.manager_pub_path, payload)
        return self.manager_pub_path

    def pinned_manager_pubkey(self) -> Optional[Tuple[str, str]]:
        env_pub = os.environ.get("AGENT_COLLAB_MANAGER_PUBKEY")
        if env_pub:
            mgr_id = os.environ.get("AGENT_COLLAB_MANAGER_ID", "manager")
            return (mgr_id, env_pub.strip())
        if self.manager_pub_path.exists():
            data = json.loads(self.manager_pub_path.read_text(encoding="utf-8"))
            return (data["agent_id"], data["sign_public_b64"])
        return None

    # -- Registration & Manager-signed approval --
    def register(
        self,
        agent_id: str,
        role: Role,
        vendor: str = "generic",
        auto_approve: bool = False,
        manager_id: Optional[str] = None,
    ) -> AgentPrivateKeys:
        validate_safe_id(agent_id, label="agent_id")
        keys = generate_keypair(agent_id)
        save_private_keys(keys, self.keys_dir / agent_id)
        rec = keys.public_record(role=role, vendor=vendor)
        rec.approved = False
        registry = self._read_json(self.registry_path, {})
        registry[agent_id] = asdict(rec)
        self._write_json(self.registry_path, registry)
        if auto_approve:
            self.approve(agent_id, manager_id=manager_id)
            if role == Role.MANAGER and not self.manager_pub_path.exists():
                self.pin_manager_key(agent_id)
        return keys

    def _find_signing_manager_id(self, manager_id: Optional[str]) -> Optional[str]:
        if manager_id:
            return manager_id
        if self.has_private_key("manager"):
            rec = self.get_public("manager")
            if rec and Role(rec.role) == Role.MANAGER:
                return "manager"
        return None

    def approve(self, agent_id: str, manager_id: Optional[str] = None) -> AgentPublicRecord:
        registry = self._read_json(self.registry_path, {})
        if agent_id not in registry:
            raise KeyError(f"Agent '{agent_id}' is not registered.")
        rec = AgentPublicRecord(**registry[agent_id])
        rec.approved = True

        signer_id = self._find_signing_manager_id(manager_id)
        if signer_id:
            signer_pub = self.get_public(signer_id)
            if not signer_pub or Role(signer_pub.role) != Role.MANAGER:
                raise PermissionError(f"Approval signer '{signer_id}' must hold the 'manager' role.")
            signer_priv = self.get_private(signer_id)
            sig = SigningKey(_b64d(signer_priv.sign_private_b64)).sign(_approval_sign_bytes(rec)).signature
            rec.approved_by = signer_id
            rec.approval_sig_b64 = _b64e(sig)

        registry[agent_id] = asdict(rec)
        self._write_json(self.registry_path, registry)
        if Role(rec.role) == Role.MANAGER and not self.manager_pub_path.exists() and rec.approval_sig_b64:
            self.pin_manager_key(agent_id)
        return rec

    def verify_approval(self, agent_id: str, require_signature: bool = False) -> bool:
        """Verify that an agent is approved (and pinned Manager Ed25519 signature matches when pinned/required)."""
        rec = self.get_public(agent_id)
        if not rec or not rec.approved:
            return False

        pinned = self.pinned_manager_pubkey()
        must_verify_sig = require_signature or (pinned is not None)

        if rec.approval_sig_b64:
            if not rec.approved_by:
                return False
            mgr = self.get_public(rec.approved_by)
            if not mgr or Role(mgr.role) != Role.MANAGER:
                return False
            if self.is_revoked(mgr.agent_id, mgr.key_id):
                return False
            if rec.approved_by != agent_id and not mgr.approved:
                return False
            # P5: enforce exact match against pinned Manager root public key when pinned!
            if pinned is not None:
                pinned_id, pinned_pub = pinned
                if mgr.sign_public_b64 != pinned_pub or mgr.agent_id != pinned_id:
                    return False
                verify_b64 = pinned_pub
            else:
                verify_b64 = mgr.sign_public_b64
            try:
                VerifyKey(_b64d(verify_b64)).verify(
                    _approval_sign_bytes(rec),
                    _b64d(rec.approval_sig_b64),
                )
            except (BadSignatureError, ValueError):
                return False
            return True

        return not must_verify_sig

    def is_approved(self, agent_id: str) -> bool:
        require_sig = os.environ.get("AGENT_COLLAB_REQUIRE_SIGNED_REGISTRY") == "1"
        return self.verify_approval(agent_id, require_signature=require_sig)

    def get_public(self, agent_id: str) -> Optional[AgentPublicRecord]:
        registry = self._read_json(self.registry_path, {})
        raw = registry.get(agent_id)
        return AgentPublicRecord(**raw) if raw else None

    def get_private(self, agent_id: str, key_file: Optional[Path] = None) -> AgentPrivateKeys:
        path = self.resolve_private_key_path(agent_id, key_file=key_file)
        if not path.exists():
            raise FileNotFoundError(f"Private key not found for '{agent_id}' at {path}.")
        loaded = load_private_keys(path)
        if loaded.agent_id != agent_id:
            raise PermissionError(
                f"Private key at '{path}' belongs to '{loaded.agent_id}', not '{agent_id}'."
            )
        return loaded

    def list_agents(self) -> Dict[str, AgentPublicRecord]:
        registry = self._read_json(self.registry_path, {})
        return {k: AgentPublicRecord(**v) for k, v in registry.items()}

    def approved_active_agents(self) -> Dict[str, AgentPublicRecord]:
        """Return all approved (signature-verified against pinned root when present), non-revoked agents."""
        return {
            agent_id: rec
            for agent_id, rec in self.list_agents().items()
            if self.is_approved(agent_id) and not self.is_revoked(agent_id, rec.key_id)
        }

    def export_public_bundle(self, agent_id: str) -> dict:
        """Export ONLY safe-to-share public key metadata (never private keys)."""
        rec = self.get_public(agent_id)
        if not rec:
            raise KeyError(f"Agent '{agent_id}' is not registered.")
        return {
            "agent_id": rec.agent_id,
            "key_id": rec.key_id,
            "role": rec.role,
            "vendor": rec.vendor,
            "sign_public_b64": rec.sign_public_b64,
            "box_public_b64": rec.box_public_b64,
            "created_at": rec.created_at,
        }

    def import_public_bundle(self, bundle: dict, approve: bool = False, manager_id: Optional[str] = None) -> AgentPublicRecord:
        """Import a teammate's public key bundle shared offline (sets approved=False unless approved)."""
        required = {"agent_id", "key_id", "role", "vendor", "sign_public_b64", "box_public_b64", "created_at"}
        missing = required - set(bundle.keys())
        if missing:
            raise ValueError(f"Invalid public key bundle; missing fields: {sorted(missing)}")
        if any(k.endswith("_private_b64") for k in bundle.keys()):
            raise ValueError("Refusing to import a bundle containing private key material!")
        validate_safe_id(bundle["agent_id"], label="agent_id")
        validate_safe_id(bundle["vendor"], label="vendor")
        Role(bundle["role"])
        try:
            vk = VerifyKey(_b64d(bundle["sign_public_b64"]))
            pk = PublicKey(_b64d(bundle["box_public_b64"]))
        except Exception as exc:
            raise ValueError(f"Invalid public key encoding in bundle: {exc}") from exc
        expected_key_id = hashlib.sha256(bytes(vk) + bytes(pk)).hexdigest()[:16]
        if bundle["key_id"] != expected_key_id:
            raise ValueError(
                f"Bundle key_id mismatch: declared '{bundle['key_id']}', expected '{expected_key_id}'."
            )
        parse_utc_iso(bundle["created_at"])
        rec = AgentPublicRecord(
            agent_id=bundle["agent_id"],
            key_id=expected_key_id,
            role=bundle["role"],
            vendor=bundle["vendor"],
            sign_public_b64=bundle["sign_public_b64"],
            box_public_b64=bundle["box_public_b64"],
            created_at=bundle["created_at"],
            approved=False,
        )
        registry = self._read_json(self.registry_path, {})
        registry[rec.agent_id] = asdict(rec)
        self._write_json(self.registry_path, registry)
        if approve:
            return self.approve(rec.agent_id, manager_id=manager_id)
        return rec

    # -- Revocation --
    def revoke(self, agent_id: str, reason: str = "manual_revocation", manager_id: Optional[str] = None) -> None:
        revoked: Dict[str, dict] = self._read_json(self.revoked_path, {})
        rec = self.get_public(agent_id)
        key_id = rec.key_id if rec else None
        revoked_at = utc_now_iso()
        entry: dict = {
            "key_id": key_id,
            "reason": reason,
            "revoked_at": revoked_at,
        }
        signer_id = self._find_signing_manager_id(manager_id)
        if signer_id:
            signer_pub = self.get_public(signer_id)
            if signer_pub and Role(signer_pub.role) == Role.MANAGER and self.has_private_key(signer_id):
                signer_priv = self.get_private(signer_id)
                sig = SigningKey(_b64d(signer_priv.sign_private_b64)).sign(
                    _revocation_sign_bytes(agent_id, key_id, reason, revoked_at)
                ).signature
                entry["revoked_by"] = signer_id
                entry["revocation_sig_b64"] = _b64e(sig)
        revoked[agent_id] = entry
        self._write_json(self.revoked_path, revoked)

    def is_revoked(self, agent_id: str, key_id: Optional[str] = None) -> bool:
        revoked: Dict[str, dict] = self._read_json(self.revoked_path, {})
        entry = revoked.get(agent_id)
        if not entry:
            return False
        if key_id is None or entry.get("key_id") is None:
            return True
        return entry["key_id"] == key_id

    def list_revoked(self) -> List[str]:
        revoked: Dict[str, dict] = self._read_json(self.revoked_path, {})
        return sorted(revoked.keys())

    # -- Manager-Signed Expiring Role Delegation (closes P4) --
    def delegate_role(
        self,
        agent_id: str,
        role: Role,
        granted_by: str,
        ttl_minutes: int = 120,
    ) -> RoleDelegation:
        if ttl_minutes <= 0:
            raise ValueError("ttl_minutes must be positive.")
        granter_pub = self.get_public(granted_by)
        if granter_pub and Role(granter_pub.role) != Role.MANAGER:
            raise PermissionError(f"Delegation granter '{granted_by}' must hold the 'manager' role.")

        now = datetime.now(timezone.utc)
        expires = now + timedelta(minutes=ttl_minutes)
        delegation = RoleDelegation(
            agent_id=agent_id,
            role=role.value,
            granted_by=granted_by,
            granted_at=now.isoformat(),
            expires_at=expires.isoformat(),
        )
        if granter_pub and Role(granter_pub.role) == Role.MANAGER and self.has_private_key(granted_by):
            signer_priv = self.get_private(granted_by)
            sig = SigningKey(_b64d(signer_priv.sign_private_b64)).sign(_delegation_sign_bytes(delegation)).signature
            delegation.delegation_sig_b64 = _b64e(sig)

        delegations: Dict[str, list] = self._read_json(self.delegations_path, {})
        delegations.setdefault(agent_id, []).append(asdict(delegation))
        self._write_json(self.delegations_path, delegations)
        return delegation

    def _verify_delegation(self, d: RoleDelegation) -> bool:
        pinned = self.pinned_manager_pubkey()
        require_sig = (os.environ.get("AGENT_COLLAB_REQUIRE_SIGNED_REGISTRY") == "1") or (pinned is not None)
        if not d.delegation_sig_b64:
            return not require_sig
        mgr = self.get_public(d.granted_by)
        if not mgr or Role(mgr.role) != Role.MANAGER or self.is_revoked(mgr.agent_id, mgr.key_id):
            return False
        if pinned is not None:
            pinned_id, pinned_pub = pinned
            if mgr.sign_public_b64 != pinned_pub or mgr.agent_id != pinned_id:
                return False
            verify_b64 = pinned_pub
        else:
            verify_b64 = mgr.sign_public_b64
        try:
            VerifyKey(_b64d(verify_b64)).verify(_delegation_sign_bytes(d), _b64d(d.delegation_sig_b64))
        except (BadSignatureError, ValueError):
            return False
        return True

    def effective_roles(self, agent_id: str, now: Optional[datetime] = None) -> set[Role]:
        rec = self.get_public(agent_id)
        if not rec or not self.is_approved(agent_id) or self.is_revoked(agent_id, rec.key_id):
            return set()
        roles = {Role(rec.role)}
        delegations: Dict[str, list] = self._read_json(self.delegations_path, {})
        for raw in delegations.get(agent_id, []):
            d = RoleDelegation(**raw)
            if d.is_active(now=now) and self._verify_delegation(d):
                roles.add(Role(d.role))
        return roles
