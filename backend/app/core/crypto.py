"""Encryption of user data at rest: AES-256-GCM with a key per owner.

Every column that holds what a user typed or what the agent took from their emails is
stored as ciphertext (`bytea`). The database, its dumps and its backups never hold that
content in clear. See docs/DATA_SECURITY.md for what is encrypted and why.

Keys
----
- `DATA_ENCRYPTION_KEY` (32 random bytes, base64) lives in the environment / secret
  manager, never in the database. It is the only secret that unlocks the data: lose it
  and the data is gone; leak it together with a database copy and the data is readable.
- From it, HKDF-SHA-256 derives one AES-256 key per owner: per workspace for everything
  a workspace holds (prompt, records, app, runs, history), per user for their inbox
  connection (address, OAuth tokens). Derived keys are never stored.
- `DATA_ENCRYPTION_OLD_KEYS` (comma-separated) are still accepted for reading, so the
  main key can be rotated: put the old one there, set a new one, run
  `python -m app.core.reencrypt`, then drop the old one.

Format (v1, frozen: migrations depend on it)
--------------------------------------------
    version (1 byte, 0x01) | key id (4 bytes) | nonce (12 bytes) | ciphertext + GCM tag (16 bytes)

The plaintext inside starts with one flag byte (0 = raw, 1 = zlib) followed by UTF-8
text or JSON. The associated data binds each value to its column and owner
("workspaces.data/<workspace uuid>"), so a value copied to another row, column or user
fails to decrypt instead of being read in the wrong place.

Post-quantum: everything stored is symmetric (AES-256, SHA-256). Grover's algorithm
halves the effective strength to 128 bits, which stays out of reach; there is no
public-key step here for Shor's algorithm to break.

Models use `sealed` (a descriptor) so that `workspace.data` reads and writes plaintext
while the mapped column (`data_enc`) holds the ciphertext. Core statements (`update()`,
`insert()`, `text()`) bypass descriptors: they must call `<FIELD>.seal(value, owner_id)`
themselves. A plaintext value bound to a `bytea` column fails, so a forgotten call is an
error, never a silent plaintext write.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import uuid
import zlib
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Literal

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from sqlalchemy import event
from sqlalchemy.orm import Mapper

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
        raise RuntimeError("DATA_ENCRYPTION_KEY must be base64 (run `make setup`).") from e
    if len(key) != 32:
        raise RuntimeError("DATA_ENCRYPTION_KEY must be 32 bytes (run `make setup`).")
    return key


def key_id(master: bytes) -> bytes:
    """4 bytes naming a main key inside each value, so rotation knows which one to use."""
    return hashlib.sha256(b"demux-data-key-id" + master).digest()[:4]


def new_master_key() -> str:
    """A fresh DATA_ENCRYPTION_KEY (used by scripts/ensure_keys.py)."""
    return base64.b64encode(os.urandom(32)).decode()


@lru_cache(maxsize=1)
def _keyring(current: str, old: str) -> tuple[bytes, dict[bytes, bytes]]:
    if not current:
        raise RuntimeError("DATA_ENCRYPTION_KEY is not set (run `make setup`).")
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


def is_current(blob: bytes) -> bool:
    """Whether a value is encrypted with the current main key (rotation)."""
    master, _ = _masters()
    return bytes(blob[1:5]) == key_id(master)


@dataclass(frozen=True)
class SealedField:
    """One encrypted column. `label` is part of every value's associated data: it never
    changes, even if the column is renamed."""

    label: str  # "<table>.<field>"
    kind: Kind
    owner: OwnerKind

    def seal(self, value: Any, owner_id: uuid.UUID) -> bytes | None:
        if value is None:
            return None
        return encrypt(value, self.kind, self.label, self.owner, owner_id)

    def open(self, blob: bytes | None, owner_id: uuid.UUID) -> Any:
        if blob is None:
            return None
        return decrypt(blob, self.kind, self.label, self.owner, owner_id)


# ------------------------------------------------------------------ model descriptor

_PENDING = "_sealed_pending"
_CACHE = "_sealed_cache"


class sealed:  # noqa: N801 - used like a column declaration
    """Plaintext view of an encrypted column on a model.

        data_enc: Mapped[bytes | None] = mapped_column("data_enc", LargeBinary)
        data = sealed(WORKSPACE_DATA, column="data_enc", owner="id", default=dict)

    Reading decrypts (once per stored value, then cached on the instance); writing
    encrypts at once. A new row whose owner id is not known yet (a workspace before its
    first flush) keeps the value pending until the insert, which encrypts it. NULL reads
    as `default()`. `on_set(obj, value)` runs on every write (a clear column derived
    from the value, like `workspaces.record_count`).

    The class attribute (`Workspace.data`) is not a SQL column: comparing it or using it
    in a statement raises, instead of silently becoming `WHERE false`. Query the `_enc`
    column, or filter decrypted rows in Python.
    """

    def __init__(
        self,
        field: SealedField,
        *,
        column: str,
        owner: str,
        default: Callable[[], Any] | None = None,
        on_set: Callable[[Any, Any], None] | None = None,
    ):
        self.field = field
        self.column = column
        self.owner = owner
        self.default = default or (lambda: None)
        self.on_set = on_set
        self.name = ""

    def _not_sql(self, *_: Any) -> Any:
        raise TypeError(
            f"{self.field.label} is encrypted: it can't be used in SQL. Select "
            f"`{self.column}` and decrypt, or filter the loaded rows in Python."
        )

    __eq__ = __ne__ = __lt__ = __le__ = __gt__ = __ge__ = _not_sql
    __clause_element__ = _not_sql
    __hash__ = object.__hash__

    def __set_name__(self, cls: type, name: str) -> None:
        self.name = name
        fields = dict(getattr(cls, "__sealed__", {}))
        fields[name] = self
        cls.__sealed__ = fields  # type: ignore[attr-defined]

    def __get__(self, obj: Any, cls: type | None = None) -> Any:
        if obj is None:
            return self
        state = obj.__dict__
        pending = state.get(_PENDING)
        if pending and self.name in pending:
            return pending[self.name]
        blob = getattr(obj, self.column)
        cache = state.setdefault(_CACHE, {})
        hit = cache.get(self.name)
        if hit is not None and hit[0] is blob:
            return hit[1]
        if blob is None:
            value = self.default()
        else:
            value = self.field.open(blob, getattr(obj, self.owner))
        cache[self.name] = (blob, value)
        return value

    def __set__(self, obj: Any, value: Any) -> None:
        if self.on_set is not None:
            self.on_set(obj, value)
        owner_id = getattr(obj, self.owner, None)
        if owner_id is None:
            obj.__dict__.setdefault(_PENDING, {})[self.name] = value
            return
        blob = self.field.seal(value, owner_id)
        setattr(obj, self.column, blob)
        obj.__dict__.setdefault(_CACHE, {})[self.name] = (blob, value)


@event.listens_for(Mapper, "before_insert")
def _seal_pending(mapper: Mapper, connection: Any, target: Any) -> None:
    pending = target.__dict__.pop(_PENDING, None)
    if not pending:
        return
    fields: dict[str, sealed] = type(target).__sealed__
    for name, value in pending.items():
        desc = fields[name]
        if getattr(target, desc.owner, None) is None:
            if desc.owner != "id":
                raise RuntimeError(f"{type(target).__name__}.{desc.owner} is required")
            target.id = uuid.uuid4()  # the row is its own owner: give it its id now
        desc.__set__(target, value)
