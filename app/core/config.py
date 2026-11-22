"""Application settings, loaded from environment variables (prefix ``DV_``).

Required secrets are validated at startup so a misconfigured deployment fails fast
with a clear message instead of running with weak defaults.
"""

from __future__ import annotations

import base64
import binascii
from functools import lru_cache
from typing import Literal

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="DV_", env_file=".env", extra="ignore")

    env: Literal["development", "test", "production"] = "development"
    debug: bool = False
    app_name: str = "Document Vault"
    base_url: str = "http://localhost:8000"

    database_url: str = "postgresql+asyncpg://vault:vault@localhost:5432/vault"
    redis_url: str = "redis://localhost:6379/0"

    master_key: str = Field(default="", repr=False)
    api_key_pepper: str = Field(default="", repr=False)
    session_secret: str = Field(default="", repr=False)

    session_ttl_minutes: int = Field(default=480, ge=5, le=60 * 24 * 7)
    cookie_secure: bool = False

    key_rotation_grace_hours: int = Field(default=24, ge=0, le=24 * 30)
    hmac_max_skew_seconds: int = Field(default=300, ge=30, le=3600)

    rate_limit_api_per_minute: int = Field(default=120, ge=1)
    rate_limit_login_per_minute: int = Field(default=10, ge=1)
    login_max_failures: int = Field(default=5, ge=1)
    login_lockout_minutes: int = Field(default=15, ge=1)

    max_upload_mb: int = Field(default=25, ge=1, le=1024)
    max_pages: int = Field(default=200, ge=1, le=10000)

    storage_path: str = "./var/storage"
    sync_max_pages: int = Field(default=10, ge=1, le=1000)
    sync_max_mb: int = Field(default=5, ge=1, le=1024)
    ocr_languages: str = "eng"
    ocr_dpi: int = Field(default=200, ge=72, le=600)
    ocr_page_timeout_seconds: int = Field(default=60, ge=5, le=600)
    pdf_parse_timeout_seconds: int = Field(default=60, ge=5, le=600)
    min_text_chars_per_page: int = Field(default=30, ge=1, le=10000)

    s3_endpoint_url: str = "http://localhost:9000"
    s3_bucket: str = "document-vault"
    s3_access_key: str = Field(default="", repr=False)
    s3_secret_key: str = Field(default="", repr=False)
    qdrant_url: str = "http://localhost:6333"

    llm_test_timeout_seconds: float = Field(default=15.0, gt=0, le=120)

    # Phase 3: classification and extraction
    llm_timeout_seconds: float = Field(default=90.0, gt=0, le=600)
    llm_max_input_chars: int = Field(default=60000, ge=2000, le=1_000_000)
    classification_input_chars: int = Field(default=12000, ge=1000, le=200_000)

    @field_validator("master_key")
    @classmethod
    def _master_key_is_32_bytes(cls, v: str) -> str:
        if not v:
            return v
        try:
            raw = base64.b64decode(v, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ValueError("DV_MASTER_KEY must be base64") from exc
        if len(raw) != 32:
            raise ValueError("DV_MASTER_KEY must decode to exactly 32 bytes")
        return v

    @model_validator(mode="after")
    def _required_secrets(self) -> Settings:
        missing = [
            name
            for name in ("master_key", "api_key_pepper", "session_secret")
            if not getattr(self, name)
        ]
        if missing:
            names = ", ".join(f"DV_{m.upper()}" for m in missing)
            raise ValueError(
                f"Missing required secret(s): {names}. "
                "Run `python -m app.cli generate-secrets` and put the values in .env."
            )
        if len(self.api_key_pepper) < 32 or len(self.session_secret) < 32:
            raise ValueError("DV_API_KEY_PEPPER and DV_SESSION_SECRET must be >= 32 characters")
        if self.env == "production":
            if not self.cookie_secure:
                raise ValueError("DV_COOKIE_SECURE must be true in production")
            if self.redis_url.startswith("memory://"):
                raise ValueError("DV_REDIS_URL=memory:// is not allowed in production")
            if self.debug:
                raise ValueError("DV_DEBUG must be false in production")
        return self

    @property
    def master_key_bytes(self) -> bytes:
        return base64.b64decode(self.master_key)


@lru_cache
def get_settings() -> Settings:
    return Settings()
