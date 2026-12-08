"""AES-256-GCM values of the rolled-back encryption at rest (20261205). Migrations only.

Migration 5c1e9a7d2b40 encrypted user data with these functions; migration 9f4b2c6e1a37
decrypts it back into clear columns. The app itself no longer encrypts anything: nothing
outside `alembic/versions/` may import this module. The full design (sealed model
attributes, key rotation, docs/DATA_SECURITY.md) is on the `archive/privacy-encryption`
branch.

Keys: `DATA_ENCRYPTION_KEY` (32 bytes, base64; `DATA_ENCRYPTION_OLD_KEYS` for keys rotated
out). HKDF-SHA-256 derives one key per owner (a workspace, or a user for their inbox
connection). Each value is `version (0x01) | key id (4) | nonce (12) | ciphertext + tag`,
bound by its associated data to "<table>.<column>/<owner uuid>". The plaintext starts with
a flag byte (0 = raw, 1 = zlib), then UTF-8 text or JSON.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import uuid
import zlib
from functools import lru_cache
from typing import Any, Literal

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from app.core.config import settings

VERSION = 1
_HEADER = 1 + 4 + 12  # version, key id, nonce
_COMPRESS_FROM = 1024  # bytes; smaller values are stored raw
_RAW, _ZLIB = 0, 1

OwnerKind = Literal["workspace", "user"]
Kind = Literal["json", "text"]


class DecryptionError(Exception):
    """A value could not be decrypted: wrong key, wrong owner or column, or tampered."""


# ------------------------------------------------------------------ keys


def _decode_key(value: str) -> bytes:
    try:
        key = base64.b64decode(value.strip(), validate=True)
    except ValueError as e:
        raise RuntimeError("DATA_ENCRYPTION_KEY must be base64.") from e
    if len(key) != 32:
        raise RuntimeError("DATA_ENCRYPTION_KEY must be 32 bytes.")
    return key


def key_id(master: bytes) -> bytes:
    """4 bytes naming a main key inside each value, so rotation knows which one to use."""
    return hashlib.sha256(b"demux-data-key-id" + master).digest()[:4]


@lru_cache(maxsize=1)
def _keyring(current: str, old: str) -> tuple[bytes, dict[bytes, bytes]]:
    if not current:
        raise RuntimeError("DATA_ENCRYPTION_KEY is not set (the key the data was encrypted with).")
    master = _decode_key(current)
    ring = {key_id(master): master}
    for value in filter(None, (v.strip() for v in old.split(","))):
        k = _decode_key(value)
        ring.setdefault(key_id(k), k)
    return master, ring


def _masters() -> tuple[bytes, dict[bytes, bytes]]:
    return _keyring(settings.DATA_ENCRYPTION_KEY, settings.DATA_ENCRYPTION_OLD_KEYS)


@lru_cache(maxsize=20_000)
def _owner_key(master: bytes, owner: OwnerKind, owner_id: uuid.UUID) -> AESGCM:
    derived = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=None,
        info=f"demux/v1/{owner}/{owner_id}".encode(),
    ).derive(master)
    return AESGCM(derived)


# ------------------------------------------------------------------ values


def _encode(value: Any, kind: Kind) -> bytes:
    raw = (
        json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str).encode()
        if kind == "json"
        else str(value).encode()
    )
    if len(raw) >= _COMPRESS_FROM:
        packed = zlib.compress(raw, 6)
        if len(packed) < len(raw):
            return bytes([_ZLIB]) + packed
    return bytes([_RAW]) + raw


def _decode(payload: bytes, kind: Kind) -> Any:
    flag, body = payload[0], payload[1:]
    if flag == _ZLIB:
        body = zlib.decompress(body)
    elif flag != _RAW:
        raise DecryptionError("unknown payload flag")
    text = body.decode()
    return json.loads(text) if kind == "json" else text


def encrypt(value: Any, kind: Kind, label: str, owner: OwnerKind, owner_id: uuid.UUID) -> bytes:
    master, _ = _masters()
    nonce = os.urandom(12)
    aad = f"{label}/{owner_id}".encode()
    ct = _owner_key(master, owner, owner_id).encrypt(nonce, _encode(value, kind), aad)
    return bytes([VERSION]) + key_id(master) + nonce + ct


def decrypt(blob: bytes, kind: Kind, label: str, owner: OwnerKind, owner_id: uuid.UUID) -> Any:
    blob = bytes(blob)
    if len(blob) < _HEADER + 16 or blob[0] != VERSION:
        raise DecryptionError(f"{label}: not a v{VERSION} encrypted value")
    _, ring = _masters()
    master = ring.get(blob[1:5])
    if master is None:
        raise DecryptionError(f"{label}: encrypted with a key that is not configured")
    aad = f"{label}/{owner_id}".encode()
    try:
        payload = _owner_key(master, owner, owner_id).decrypt(blob[5:17], blob[17:], aad)
    except InvalidTag as e:
        raise DecryptionError(f"{label}: wrong owner, column or key, or tampered") from e
    return _decode(payload, kind)
