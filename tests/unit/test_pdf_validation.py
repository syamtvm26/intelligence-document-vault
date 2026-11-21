import pytest

from app.domain.enums import ValidationCode
from app.services.pdf_validation import validate_pdf
from tests.fixtures import pdfs


def v(data, **kw):
    args = dict(filename="a.pdf", content_type="application/pdf", max_mb=5, max_pages=20)
    args.update(kw)
    return validate_pdf(data, **args)


def test_valid_text_pdf():
    r = v(pdfs.text_pdf(3))
    assert r.is_valid and r.code == ValidationCode.OK and r.page_count == 3
    assert {c.name for c in r.checks} >= {"pdf_signature", "parse", "page_count", "encryption"}


@pytest.mark.parametrize("data,code", [
    (b"hello world, not a pdf", ValidationCode.INVALID_PDF),
    (b"", ValidationCode.EMPTY_DOCUMENT),
    (pdfs.corrupted_pdf(), ValidationCode.CORRUPTED_PDF),
    (pdfs.encrypted_pdf(), ValidationCode.PASSWORD_PROTECTED_PDF),
])
def test_invalid_inputs(data, code):
    r = v(data)
    assert not r.is_valid and r.code == code


def test_owner_password_only_pdf_is_readable():
    r = v(pdfs.encrypted_pdf(user_password="", owner_password="owner"))
    assert r.is_valid and r.encrypted


def test_limits():
    assert v(pdfs.text_pdf(3), max_pages=2).code == ValidationCode.PAGE_LIMIT_EXCEEDED
    big = pdfs.text_pdf(1) + b"0" * (1024 * 1024 + 10)
    assert v(big, max_mb=1).code == ValidationCode.FILE_SIZE_EXCEEDED


def test_extension_mismatch_is_only_a_warning():
    r = v(pdfs.text_pdf(1), filename="scan.jpg", content_type="image/jpeg")
    assert r.is_valid and r.warnings


def test_javascript_flagged_not_rejected():
    r = v(pdfs.javascript_pdf())
    assert r.is_valid
    assert any("javascript" in w for w in r.warnings)


def test_truncated_file_is_handled():
    r = v(pdfs.truncated_pdf())
    assert r.code in (ValidationCode.CORRUPTED_PDF, ValidationCode.OK, ValidationCode.EMPTY_DOCUMENT)
