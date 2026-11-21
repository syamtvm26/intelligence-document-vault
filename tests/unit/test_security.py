import pytest

from app.core.security import (
    compute_signature,
    generate_api_key,
    hash_api_key,
    hash_password,
    parse_api_key_prefix,
    validate_password_strength,
    verify_password,
)


def test_password_hash_roundtrip():
    h = hash_password("CorrectHorse9Battery")
    assert h.startswith("$argon2id$")
    assert verify_password(h, "CorrectHorse9Battery")
    assert not verify_password(h, "wrong")
    assert not verify_password("not-a-hash", "x")


@pytest.mark.parametrize("pw", ["short1A", "alllowercase123", "ALLUPPERCASE123", "NoDigitsHereAtAll"])
def test_weak_passwords_rejected(pw):
    with pytest.raises(ValueError):
        validate_password_strength(pw)


def test_api_key_format_and_hash():
    k = generate_api_key("pepper" * 6, "test")
    assert k.plaintext.startswith("dv_test_")
    assert parse_api_key_prefix(k.plaintext) == k.prefix
    assert k.key_hash == hash_api_key(k.plaintext, "pepper" * 6)
    assert k.key_hash != hash_api_key(k.plaintext, "other-pepper" * 4)
    assert k.plaintext not in k.key_hash


@pytest.mark.parametrize("bad", ["", "abc", "xx_test_123456789012_s", "dv_test_short_secret"])
def test_parse_prefix_rejects_garbage(bad):
    assert parse_api_key_prefix(bad) is None


def test_signature_changes_with_any_input():
    base = compute_signature("s", "POST", "/a", "1", "nonce123", b"{}")
    assert base != compute_signature("s", "POST", "/a", "1", "nonce123", b"{ }")
    assert base != compute_signature("s", "GET", "/a", "1", "nonce123", b"{}")
    assert base != compute_signature("t", "POST", "/a", "1", "nonce123", b"{}")
