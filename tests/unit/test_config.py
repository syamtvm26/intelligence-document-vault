import base64

import pytest
from pydantic import ValidationError

from tests.conftest import make_settings


def test_valid_settings_load():
    s = make_settings()
    assert len(s.master_key_bytes) == 32
    assert "master_key" not in repr(s) or "kkkk" not in repr(s)


def test_missing_secret_has_clear_message():
    with pytest.raises(ValidationError, match="DV_MASTER_KEY"):
        make_settings(master_key="")


def test_master_key_must_be_32_bytes():
    with pytest.raises(ValidationError, match="32 bytes"):
        make_settings(master_key=base64.b64encode(b"x" * 16).decode())


def test_short_pepper_rejected():
    with pytest.raises(ValidationError):
        make_settings(api_key_pepper="short")


def test_production_requires_secure_cookies_and_redis():
    with pytest.raises(ValidationError, match="COOKIE_SECURE"):
        make_settings(env="production", redis_url="redis://r:6379/0")
    with pytest.raises(ValidationError, match="memory"):
        make_settings(env="production", cookie_secure=True)
    s = make_settings(env="production", cookie_secure=True, redis_url="redis://r:6379/0")
    assert s.env == "production"
