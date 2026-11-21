"""Encryption of secrets at rest behind a KeyProvider abstraction.

Format: ``v1:<key_id>:<base64(nonce || ciphertext+tag)>`` using AES-256-GCM.
The key id lets a future KMS/Vault provider or a master-key rotation decrypt old values.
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


class LocalKeyProvider:
    """Uses one 32-byte master key from configuration. ``context`` is bound as AAD,
    so a ciphertext copied to another row/field fails to decrypt."""

    VERSION = "v1"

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
