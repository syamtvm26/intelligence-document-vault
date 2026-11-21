import os

import pytest

from app.infrastructure.crypto.keys import DecryptionError, LocalKeyProvider


def test_encrypt_decrypt_with_context():
    kp = LocalKeyProvider(os.urandom(32))
    token = kp.encrypt("sk-secret", context="llm:1")
    assert "sk-secret" not in token and token.startswith("v1:")
    assert kp.decrypt(token, context="llm:1") == "sk-secret"
    with pytest.raises(DecryptionError):
        kp.decrypt(token, context="llm:2")       # copied to another row


def test_wrong_key_and_tampering_fail():
    a, b = LocalKeyProvider(os.urandom(32)), LocalKeyProvider(os.urandom(32))
    token = a.encrypt("x")
    with pytest.raises(DecryptionError):
        b.decrypt(token)
    with pytest.raises(DecryptionError):
        a.decrypt(token[:-4] + "AAAA")


def test_previous_key_still_decrypts_after_rotation():
    old, new = os.urandom(32), os.urandom(32)
    token = LocalKeyProvider(old).encrypt("x")
    assert LocalKeyProvider(new, previous_keys=[old]).decrypt(token) == "x"


def test_master_key_length_enforced():
    with pytest.raises(ValueError):
        LocalKeyProvider(b"short")
