"""Request/response models for the HTTP API (reflected in OpenAPI)."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Generic, TypeVar

from pydantic import BaseModel, ConfigDict, EmailStr, Field

from app.domain.enums import LLMProviderType, ProjectStatus
from app.domain.project_settings import ProjectSettings

T = TypeVar("T")


class Envelope(BaseModel, Generic[T]):
    success: bool = True
    data: T
    request_id: str | None = None


class ErrorBody(BaseModel):
    code: str
    message: str
    details: Any | None = None


class ErrorEnvelope(BaseModel):
    success: bool = False
    error: ErrorBody
    request_id: str | None = None


class Page(BaseModel, Generic[T]):
    items: list[T]
    next_cursor: str | None = None


# ---------- admin auth ----------
class LoginRequest(BaseModel):
    email: str = Field(max_length=320)
    password: str = Field(max_length=1024)


class AdminMe(BaseModel):
    id: str
    email: str
    csrf_token: str


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(max_length=1024)
    new_password: str = Field(min_length=12, max_length=1024)


# ---------- projects ----------
class ProjectCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=2, max_length=200)
    slug: str | None = Field(default=None, max_length=60)
    description: str | None = Field(default=None, max_length=2000)
    settings: dict[str, Any] = Field(default_factory=dict,
                                     description="Partial ProjectSettings; omitted = safe default")
    allowed_overrides: list[str] = Field(default_factory=list)


class ProjectUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(default=None, min_length=2, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    settings: dict[str, Any] | None = None
    allowed_overrides: list[str] | None = None
    status: ProjectStatus | None = None


class ApiKeyOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    name: str
    key_prefix: str
    status: str
    created_at: datetime
    expires_at: datetime | None
    revoked_at: datetime | None
    last_used_at: datetime | None


class ProjectOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    name: str
    slug: str
    description: str | None
    status: ProjectStatus
    settings: ProjectSettings
    allowed_overrides: list[str]
    created_at: datetime
    updated_at: datetime


class ProjectDetail(ProjectOut):
    api_keys: list[ApiKeyOut]


class IssuedCredentialsOut(BaseModel):
    key_id: str
    api_key: str = Field(description="Shown only once. Store it securely.")
    hmac_secret: str | None = Field(default=None,
                                    description="Shown only once. Used for optional HMAC signing.")


class ProjectCreated(BaseModel):
    project: ProjectOut
    credentials: IssuedCredentialsOut


class RotateKeyRequest(BaseModel):
    grace_hours: int | None = Field(default=None, ge=0, le=720,
                                    description="Old key stays valid this long. Default from config.")


class RevokeKeyRequest(BaseModel):
    key_id: str | None = Field(default=None, description="Omit to revoke all keys of the project")


class RevokeResult(BaseModel):
    revoked: int


# ---------- LLM providers ----------
class LLMProviderCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=2, max_length=120)
    provider_type: LLMProviderType
    model: str = Field(min_length=1, max_length=200)
    base_url: str | None = Field(default=None, max_length=500)
    api_key: str | None = Field(default=None, max_length=1000, description="Write-only")
    params: dict[str, Any] = Field(default_factory=dict)
    is_default: bool = False


class LLMProviderUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(default=None, min_length=2, max_length=120)
    model: str | None = Field(default=None, max_length=200)
    base_url: str | None = Field(default=None, max_length=500)
    api_key: str | None = Field(default=None, max_length=1000, description="Write-only")
    params: dict[str, Any] | None = None
    is_default: bool | None = None
    is_active: bool | None = None


class LLMProviderOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    name: str
    provider_type: LLMProviderType
    model: str
    base_url: str | None
    has_api_key: bool
    api_key_last4: str | None
    params: dict[str, Any]
    is_default: bool
    is_active: bool
    last_test_ok: bool | None
    last_tested_at: datetime | None
    created_at: datetime


class DiscoverModelsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    provider_type: LLMProviderType
    base_url: str | None = Field(default=None, max_length=500)
    api_key: str | None = Field(default=None, max_length=1000,
                                description="Used once for the lookup, never stored")
    provider_id: str | None = Field(default=None,
                                    description="Use this saved provider's key if api_key is empty")


class DiscoverModelsResult(BaseModel):
    live: bool = Field(description="True if the list came from the provider")
    models: list[str] = Field(description="Chat-capable models the provider reported")
    suggested: list[str] = Field(description="Offline suggestions; may be out of date")
    detail: str


class ProviderTestResult(BaseModel):
    ok: bool
    latency_ms: int
    detail: str
    models: list[str] | None = None


# ---------- client ----------
class MeOut(BaseModel):
    project_id: str
    project_name: str
    key_id: str
    settings: ProjectSettings
    allowed_overrides: list[str]


class AuditLogOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    created_at: datetime
    actor_type: str
    actor_id: str | None
    project_id: str | None
    action: str
    target: str | None
    ip: str | None
    request_id: str | None
    details: dict[str, Any]


__all__ = ["EmailStr"]


# ---------- documents ----------
class CheckOut(BaseModel):
    name: str
    passed: bool
    detail: str


class ValidationOut(BaseModel):
    is_valid: bool | None
    is_readable: bool
    readability: str | None = Field(description="readable, partially_readable, ocr_required, "
                                                "unreadable or invalid")
    code: str | None = Field(description="OK or a validation code such as PASSWORD_PROTECTED_PDF")
    message: str | None
    ocr_used: bool
    page_count: int | None
    quality_score: float | None
    text_chars: int | None
    checks: list[CheckOut]
    warnings: list[str]


class PageOut(BaseModel):
    page: int
    method: str = Field(description="text_layer, ocr or none")
    has_text_layer: bool
    is_blank: bool
    text_chars: int
    ocr_confidence: float | None
    quality_score: float
    readable: bool
    note: str | None


class StageOut(BaseModel):
    stage: str
    status: str
    duration_ms: int | None
    error_code: str | None


class ClassificationOut(BaseModel):
    status: str = Field(description="completed, skipped or failed")
    category: str | None = Field(None, description="Approved category, 'other' or 'unknown' "
                                                   "(below the project's confidence threshold)")
    suggested_category: str | None = Field(None, description="The model's pick before the "
                                                             "threshold was applied")
    subtype: str | None = None
    confidence: float | None = None
    alternatives: list[dict[str, Any]] = []
    language: str | None = None
    reason: str | None = None
    review_required: bool | None = None
    error_code: str | None = Field(None, description="e.g. LLM_NOT_CONFIGURED, LLM_TIMEOUT")
    message: str | None = None
    provider: str | None = None
    model: str | None = None


class ExtractedFieldOut(BaseModel):
    model_config = ConfigDict(extra="allow")

    value: Any = Field(description="Normalized value (ISO date, number, list...) or null")
    raw: str | None = Field(description="Value as written in the document")
    status: str = Field(description="found or not_found")
    confidence: float
    page: int | None
    evidence: str | None = Field(description="Verbatim quote supporting the value")
    type: str
    normalized: bool
    warnings: list[str]


class ExtractionOut(BaseModel):
    status: str = Field(description="completed, skipped or failed")
    mode: str | None = None
    schema_: dict[str, Any] | None = Field(None, alias="schema")
    standard: dict[str, ExtractedFieldOut] | None = None
    custom: dict[str, ExtractedFieldOut] | None = None
    review_required: bool | None = None
    warnings: list[str] = []
    error_code: str | None = None
    message: str | None = None
    provider: str | None = None
    model: str | None = None
    tokens: dict[str, int] | None = None
    truncated: bool | None = None
    stored: bool | None = Field(None, description="False when the project does not keep "
                                                  "extraction results")
    extraction_id: str | None = None
    created_at: str | None = None

    model_config = ConfigDict(populate_by_name=True, serialize_by_alias=True)


class DocumentOut(BaseModel):
    success: bool
    document_id: str
    filename: str
    size_bytes: int
    sha256: str
    source: str
    processing_status: str = Field(description="received, processing, completed or failed")
    validation: ValidationOut
    pages: list[PageOut]
    document_type: str | None = None
    classification: ClassificationOut | None
    extracted_data: ExtractionOut | None
    extraction_mode: str | None
    extract_fields: list[str]
    stored: dict[str, bool]
    stages: list[StageOut]
    error: ErrorBody | None
    processing_ms: int | None
    created_at: str | None
    completed_at: str | None
    retention_until: str | None


class DocumentStatusOut(BaseModel):
    document_id: str
    filename: str
    processing_status: str
    is_valid: bool | None
    readability: str | None
    validation_code: str | None
    page_count: int | None
    document_type: str | None = None
    error_code: str | None
    created_at: str | None
    completed_at: str | None


# ---------------- Phase 3: extraction schemas ----------------
class SchemaFieldIn(BaseModel):
    name: str = Field(description="snake_case", examples=["account_number"])
    type: str = Field("string", description="string, text, date, number, currency, email, "
                                            "phone, address, boolean or list")
    description: str = ""
    required: bool = False


class SchemaFieldOut(SchemaFieldIn):
    pass


class ExtractionSchemaCreate(BaseModel):
    category: str = Field(description="snake_case category, e.g. lease_agreement. Creating a "
                                      "schema for an existing category publishes a new version.")
    label: str
    description: str | None = None
    fields: list[SchemaFieldIn] = Field(min_length=1, max_length=40)
    approve: bool = Field(True, description="Make this the active version right away")


class ExtractionSchemaOut(BaseModel):
    id: str
    category: str
    version: int
    label: str
    description: str | None
    fields: list[SchemaFieldOut]
    rules: list[str] = Field([], description="Admin findings given to the LLM for this type")
    status: str = Field(description="proposed, approved or inactive")
    source: str = Field(description="builtin, ai or admin")
    proposed_by_model: str | None
    example_document_id: str | None
    approved_by: str | None
    approved_at: str | None
    created_at: str | None
