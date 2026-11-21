"""Project processing defaults and the rules for request-level overrides."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.domain.enums import ExtractionMode


class ProjectSettings(BaseModel):
    """Safe defaults: nothing is stored or indexed unless the admin turns it on."""

    model_config = ConfigDict(extra="forbid")

    store_original: bool = False
    store_text: bool = False
    store_extraction: bool = True
    enable_ocr: bool = True
    enable_classification: bool = True
    enable_extraction: bool = True
    enable_vector_index: bool = False
    encrypt_at_rest: bool = True
    retention_days: int | None = Field(default=30, ge=1, le=3650)
    max_file_mb: int = Field(default=25, ge=1, le=1024)
    max_pages: int = Field(default=200, ge=1, le=10000)
    extraction_mode: ExtractionMode = ExtractionMode.BOTH
    classification_min_confidence: float = Field(default=0.7, ge=0, le=1)
    llm_provider_id: str | None = None
    embedding_provider_id: str | None = None
    require_hmac: bool = False


# Settings a project may ever allow clients to override per request.
OVERRIDABLE_FIELDS: frozenset[str] = frozenset({
    "store_original", "store_text", "store_extraction", "enable_ocr",
    "enable_vector_index", "extraction_mode", "retention_days",
})


def validate_allowed_overrides(fields: list[str]) -> list[str]:
    unknown = sorted(set(fields) - OVERRIDABLE_FIELDS)
    if unknown:
        raise ValueError(f"These settings cannot be overridden per request: {', '.join(unknown)}")
    return sorted(set(fields))


def resolve_effective_settings(defaults: dict[str, Any], allowed: list[str],
                               overrides: dict[str, Any] | None) -> ProjectSettings:
    """Apply only permitted overrides; any other override is rejected."""
    base = ProjectSettings.model_validate(defaults)
    if not overrides:
        return base
    forbidden = sorted(set(overrides) - set(allowed))
    if forbidden:
        raise PermissionError(f"Override not permitted for this project: {', '.join(forbidden)}")
    return ProjectSettings.model_validate({**base.model_dump(), **overrides})
