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
