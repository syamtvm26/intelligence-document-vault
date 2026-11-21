import pytest
from pydantic import ValidationError

from app.domain.project_settings import (
    ProjectSettings,
    resolve_effective_settings,
    validate_allowed_overrides,
)


def test_safe_defaults():
    s = ProjectSettings()
    assert s.store_original is False and s.enable_vector_index is False
    assert s.encrypt_at_rest is True


def test_unknown_setting_rejected():
    with pytest.raises(ValidationError):
        ProjectSettings.model_validate({"store_everything": True})


def test_only_overridable_fields_can_be_allowed():
    assert validate_allowed_overrides(["enable_ocr", "enable_ocr"]) == ["enable_ocr"]
    with pytest.raises(ValueError, match="require_hmac"):
        validate_allowed_overrides(["require_hmac"])


def test_resolve_applies_only_permitted_overrides():
    eff = resolve_effective_settings({}, ["store_original"], {"store_original": True})
    assert eff.store_original is True
    with pytest.raises(PermissionError):
        resolve_effective_settings({}, ["store_original"], {"enable_vector_index": True})
    assert resolve_effective_settings({"max_pages": 5}, [], None).max_pages == 5
