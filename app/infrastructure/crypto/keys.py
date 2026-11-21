"""Encryption of secrets and files at rest behind a KeyProvider abstraction.

Strings: ``v1:<key_id>:<base64(nonce || ciphertext+tag)>`` (AES-256-GCM).
Bytes:   ``b"DVE1" | key_id (8 ascii) | nonce (12) | ciphertext+tag``.
The key id lets a master-key rotation or a future KMS/Vault provider decrypt old values.
"""

from __future__ import annotations

import base64
import hashlib
import os
from typing import Protocol

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM


class DecryptionError(Exception):
    pass


class KeyProvider(Protocol):
    def encrypt(self, plaintext: str, *, context: str = "") -> str: ...
    def decrypt(self, token: str, *, context: str = "") -> str: ...
    def encrypt_bytes(self, data: bytes, *, context: str = "") -> bytes: ...
    def decrypt_bytes(self, blob: bytes, *, context: str = "") -> bytes: ...


class LocalKeyProvider:
    """Uses one 32-byte master key from configuration. ``context`` is bound as AAD,
    so a ciphertext copied to another row/field fails to decrypt."""

    VERSION = "v1"
    _MAGIC = b"DVE1"

    def __init__(self, master_key: bytes, previous_keys: list[bytes] | None = None) -> None:
        if len(master_key) != 32:
            raise ValueError("master key must be 32 bytes")
        self._keys = {self._kid(master_key): master_key}
        for k in previous_keys or []:
            self._keys[self._kid(k)] = k
        self._current = self._kid(master_key)

    @staticmethod
    def _kid(key: bytes) -> str:
        return hashlib.sha256(b"dv-kid" + key).hexdigest()[:8]

    def encrypt(self, plaintext: str, *, context: str = "") -> str:
        nonce = os.urandom(12)
        ct = AESGCM(self._keys[self._current]).encrypt(nonce, plaintext.encode(), context.encode())
        return f"{self.VERSION}:{self._current}:{base64.b64encode(nonce + ct).decode()}"

    def decrypt(self, token: str, *, context: str = "") -> str:
        try:
            version, kid, blob = token.split(":", 2)
            if version != self.VERSION or kid not in self._keys:
                raise DecryptionError("unknown key version")
            raw = base64.b64decode(blob)
            return AESGCM(self._keys[kid]).decrypt(raw[:12], raw[12:], context.encode()).decode()
        except (ValueError, InvalidTag) as exc:
            raise DecryptionError("could not decrypt value") from exc

    def encrypt_bytes(self, data: bytes, *, context: str = "") -> bytes:
        nonce = os.urandom(12)
        ct = AESGCM(self._keys[self._current]).encrypt(nonce, data, context.encode())
        return self._MAGIC + self._current.encode() + nonce + ct

    def decrypt_bytes(self, blob: bytes, *, context: str = "") -> bytes:
        if not blob.startswith(self._MAGIC) or len(blob) < 4 + 8 + 12 + 16:
            raise DecryptionError("not an encrypted blob")
        kid = blob[4:12].decode(errors="replace")
        if kid not in self._keys:
            raise DecryptionError("unknown key version")
        try:
            return AESGCM(self._keys[kid]).decrypt(blob[12:24], blob[24:], context.encode())
        except InvalidTag as exc:
            raise DecryptionError("could not decrypt blob") from exc
