from enum import StrEnum


class ProjectStatus(StrEnum):
    ACTIVE = "active"
    DISABLED = "disabled"
    REVOKED = "revoked"


class ApiKeyStatus(StrEnum):
    ACTIVE = "active"
    ROTATING = "rotating"   # superseded, still valid until expires_at
    REVOKED = "revoked"


class AdminRole(StrEnum):
    SUPERADMIN = "superadmin"


class LLMProviderType(StrEnum):
    ANTHROPIC = "anthropic"
    OPENAI = "openai"
    GEMINI = "gemini"
    OLLAMA = "ollama"
    OPENAI_COMPATIBLE = "openai_compatible"


class ActorType(StrEnum):
    ADMIN = "admin"
    PROJECT = "project"
    SYSTEM = "system"


class ExtractionMode(StrEnum):
    STANDARD = "standard"
    CUSTOM = "custom"
    BOTH = "both"


class DocumentStatus(StrEnum):
    RECEIVED = "received"
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"


class Readability(StrEnum):
    READABLE = "readable"
    PARTIALLY_READABLE = "partially_readable"
    OCR_REQUIRED = "ocr_required"
    UNREADABLE = "unreadable"
    INVALID = "invalid"


class ValidationCode(StrEnum):
    OK = "OK"
    INVALID_PDF = "INVALID_PDF"
    CORRUPTED_PDF = "CORRUPTED_PDF"
    PASSWORD_PROTECTED_PDF = "PASSWORD_PROTECTED_PDF"  # noqa: S105
    EMPTY_DOCUMENT = "EMPTY_DOCUMENT"
    UNREADABLE_DOCUMENT = "UNREADABLE_DOCUMENT"
    OCR_REQUIRED = "OCR_REQUIRED"
    FILE_SIZE_EXCEEDED = "FILE_SIZE_EXCEEDED"
    PAGE_LIMIT_EXCEEDED = "PAGE_LIMIT_EXCEEDED"
    UNSUPPORTED_DOCUMENT = "UNSUPPORTED_DOCUMENT"
    PROCESSING_TIMEOUT = "PROCESSING_TIMEOUT"


class PageMethod(StrEnum):
    TEXT_LAYER = "text_layer"
    OCR = "ocr"
    NONE = "none"


class DocumentSource(StrEnum):
    API = "api"
    CONSOLE = "console"


class SchemaStatus(StrEnum):
    PROPOSED = "proposed"
    APPROVED = "approved"
    INACTIVE = "inactive"


class SchemaSource(StrEnum):
    BUILTIN = "builtin"
    AI = "ai"
    ADMIN = "admin"


class FieldType(StrEnum):
    STRING = "string"
    TEXT = "text"
    DATE = "date"
    NUMBER = "number"
    CURRENCY = "currency"
    EMAIL = "email"
    PHONE = "phone"
    ADDRESS = "address"
    BOOLEAN = "boolean"
    LIST = "list"
