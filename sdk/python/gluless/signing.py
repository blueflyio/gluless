"""Runtime identity and attestation signing.

The ledger head is an integrity digest: it detects edits, drops and reorders
but not who produced the record. An attestation binds the head to a runtime
identity with an Ed25519 signature (no custom crypto: the `cryptography`
package in Python, `crypto/ed25519` in Go) and the identity is a W3C
`did:key` (multicodec ed25519-pub 0xed01, base58btc), so any verifier can
check it offline from the DID alone.

    attestation = {
      "signer":  "did:key:z6Mk...",
      "payload": {"contract": "<id>@sha256:<hex>", "run": "<run id>", "ledger_head": "sha256:<hex>", "status": "<status>"},
      "signature": "<base64url, no padding, 64 bytes>"
    }

The signed bytes are the IR canonical form of `payload` (the same form behind
every other digest), so Python and Go sign and verify byte-identically.

Keys never live in the repository or in a contract. The runtime loads a
32-byte Ed25519 seed from a file named by GLULESS_SIGNING_KEY_FILE (the
operator resolves it from a secret store); `gluless keygen` writes one.
"""

from __future__ import annotations

import base64
import os
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from gluless import ir

ENV_SIGNING_KEY_FILE = "GLULESS_SIGNING_KEY_FILE"
ED25519_MULTICODEC = b"\xed\x01"
_B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
PAYLOAD_KEYS = ("contract", "run", "ledger_head", "status")


class SigningError(ValueError):
    """A key could not be loaded, or an attestation is malformed or does not verify."""


def _require_crypto():
    try:
        from cryptography.hazmat.primitives.asymmetric import ed25519  # noqa: PLC0415
    except ImportError as e:  # pragma: no cover - exercised only without the extra
        raise SigningError("signing needs the 'cryptography' package: pip install 'gluless[sign]'") from e
    return ed25519


def b58encode(raw: bytes) -> str:
    n = int.from_bytes(raw, "big")
    out = ""
    while n:
        n, r = divmod(n, 58)
        out = _B58[r] + out
    pad = len(raw) - len(raw.lstrip(b"\0"))
    return "1" * pad + out


def b58decode(text: str) -> bytes:
    n = 0
    for ch in text:
        idx = _B58.find(ch)
        if idx < 0:
            raise SigningError(f"not base58btc: {text!r}")
        n = n * 58 + idx
    raw = n.to_bytes((n.bit_length() + 7) // 8, "big") if n else b""
    pad = len(text) - len(text.lstrip("1"))
    return b"\0" * pad + raw


def did_from_public_key(public: bytes) -> str:
    if len(public) != 32:
        raise SigningError("an Ed25519 public key is 32 bytes")
    return "did:key:z" + b58encode(ED25519_MULTICODEC + public)


def public_key_from_did(did: str) -> bytes:
    if not isinstance(did, str) or not did.startswith("did:key:z"):
        raise SigningError(f"not a did:key with base58btc multibase: {did!r}")
    raw = b58decode(did[len("did:key:z"):])
    if raw[:2] != ED25519_MULTICODEC or len(raw) != 34:
        raise SigningError(f"not an Ed25519 did:key: {did!r}")
    return raw[2:]


def _b64u(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _unb64u(text: str) -> bytes:
    if not isinstance(text, str) or not text or text.endswith("="):
        raise SigningError("signature must be base64url without padding")
    try:
        return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except ValueError as e:
        raise SigningError("signature is not base64url") from e


def signing_payload(contract_ref: str, run_id: str, ledger_head: str, status: str) -> Dict[str, str]:
    return {"contract": contract_ref, "run": run_id, "ledger_head": ledger_head, "status": status}


class Signer:
    """Holds an Ed25519 private key and signs attestations as its did:key."""

    def __init__(self, seed: bytes) -> None:
        ed25519 = _require_crypto()
        if len(seed) != 32:
            raise SigningError("an Ed25519 seed is 32 bytes")
        self._key = ed25519.Ed25519PrivateKey.from_private_bytes(seed)
        from cryptography.hazmat.primitives import serialization  # noqa: PLC0415

        public = self._key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        self.did = did_from_public_key(public)

    @classmethod
    def generate(cls) -> Tuple["Signer", bytes]:
        seed = os.urandom(32)
        return cls(seed), seed

    @classmethod
    def from_file(cls, path: Path) -> "Signer":
        try:
            seed = Path(path).read_bytes()
        except OSError as e:
            raise SigningError(f"cannot read signing key file: {e.__class__.__name__}") from e
        return cls(seed)

    @classmethod
    def from_env(cls) -> Optional["Signer"]:
        path = os.environ.get(ENV_SIGNING_KEY_FILE, "").strip()
        return cls.from_file(Path(path)) if path else None

    def attest(self, contract_ref: str, run_id: str, ledger_head: str, status: str) -> Dict[str, Any]:
        payload = signing_payload(contract_ref, run_id, ledger_head, status)
        signature = self._key.sign(ir.canonical_json(payload).encode("utf-8"))
        return {"signer": self.did, "payload": payload, "signature": _b64u(signature)}


def verify_attestation(attestation: Any, contract_ref: str, run_id: str, ledger_head: Any, status: Any) -> str:
    """Return the signer DID when `attestation` is well formed, binds exactly this
    record (contract, run, head, status) and its signature verifies. Raises SigningError otherwise."""
    ed25519 = _require_crypto()
    from cryptography.exceptions import InvalidSignature  # noqa: PLC0415

    if not isinstance(attestation, dict) or set(attestation) != {"signer", "payload", "signature"}:
        raise SigningError("attestation must have exactly signer, payload, signature")
    payload = attestation["payload"]
    if not isinstance(payload, dict) or tuple(sorted(payload)) != tuple(sorted(PAYLOAD_KEYS)):
        raise SigningError("attestation payload must have exactly contract, run, ledger_head, status")
    expected = signing_payload(contract_ref, run_id, ledger_head, status)
    if payload != expected:
        diff = [k for k in PAYLOAD_KEYS if payload.get(k) != expected[k]]
        raise SigningError("attestation payload does not name this record: " + ", ".join(diff))
    public = public_key_from_did(attestation["signer"])
    try:
        ed25519.Ed25519PublicKey.from_public_bytes(public).verify(
            _unb64u(attestation["signature"]), ir.canonical_json(payload).encode("utf-8")
        )
    except InvalidSignature as e:
        raise SigningError("signature does not verify for the named signer") from e
    return attestation["signer"]
