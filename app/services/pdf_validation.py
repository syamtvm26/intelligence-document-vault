"""Deterministic PDF validation. Runs in a thread with a timeout; never trusts the client's
filename or MIME type as proof of format."""

from __future__ import annotations

import io
from dataclasses import dataclass, field
from typing import Any

from pypdf import PdfReader
from pypdf.errors import FileNotDecryptedError, PdfReadError

from app.domain.enums import ValidationCode

PDF_MAGIC = b"%PDF-"
_RISKY_KEYS = {"/JavaScript": "javascript", "/JS": "javascript", "/Launch": "launch_action",
               "/EmbeddedFile": "embedded_files", "/OpenAction": "open_action",
               "/AA": "auto_actions", "/RichMedia": "rich_media", "/XFA": "xfa_form"}


@dataclass
class Check:
    name: str
    passed: bool
    detail: str

    def as_dict(self) -> dict[str, Any]:
        return {"name": self.name, "passed": self.passed, "detail": self.detail}


@dataclass
class ValidationReport:
    is_valid: bool
    code: ValidationCode
    message: str
    page_count: int | None = None
    pdf_version: str | None = None
    encrypted: bool = False
    checks: list[Check] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {"is_valid": self.is_valid, "code": self.code.value, "message": self.message,
                "page_count": self.page_count, "pdf_version": self.pdf_version,
                "encrypted": self.encrypted, "checks": [c.as_dict() for c in self.checks],
                "warnings": self.warnings}


def check_size(size: int, max_mb: int) -> Check:
    limit = max_mb * 1024 * 1024
    return Check("file_size", size <= limit, f"{size / 1048576:.2f} MB (limit {max_mb} MB)")


def _scan_risky(reader: PdfReader) -> list[str]:
    """Shallow scan of the catalog and page objects for active content markers."""
    found: set[str] = set()

    def visit(obj: Any, depth: int) -> None:
        if depth > 6 or len(found) == len(set(_RISKY_KEYS.values())):
            return
        try:
            obj = obj.get_object() if hasattr(obj, "get_object") else obj
        except Exception:
            return
        if isinstance(obj, dict):
            for k, v in list(obj.items())[:200]:
                if k in _RISKY_KEYS:
                    found.add(_RISKY_KEYS[k])
                if k not in ("/Parent", "/P"):
                    visit(v, depth + 1)
        elif isinstance(obj, list):
            for v in obj[:200]:
                visit(v, depth + 1)

    try:
        visit(reader.trailer["/Root"], 0)
    except Exception:  # noqa: S110 - scan is best effort
        pass
    return sorted(found)


def validate_pdf(data: bytes, *, filename: str, content_type: str | None, max_mb: int,
                 max_pages: int) -> ValidationReport:
    checks: list[Check] = []
    warnings: list[str] = []

    def fail(code: ValidationCode, msg: str, **kw: Any) -> ValidationReport:
        return ValidationReport(False, code, msg, checks=checks, warnings=warnings, **kw)

    size_check = check_size(len(data), max_mb)
    checks.append(size_check)
    if not size_check.passed:
        return fail(ValidationCode.FILE_SIZE_EXCEEDED, "File is larger than the allowed size")

    ext_ok = filename.lower().endswith(".pdf")
    mime_ok = (content_type or "").split(";")[0].strip() in ("application/pdf", "application/x-pdf",
                                                             "application/octet-stream", "")
    checks.append(Check("extension_and_mime", ext_ok and mime_ok,
                        f"filename '{filename[-60:]}', type '{content_type or 'none'}' "
                        "(preliminary only)"))
    if not (ext_ok and mime_ok):
        warnings.append("Filename or MIME type does not look like PDF; content was checked anyway")

    if len(data) == 0:
        return fail(ValidationCode.EMPTY_DOCUMENT, "The file is empty")
    header_at = data[:1024].find(PDF_MAGIC)
    checks.append(Check("pdf_signature", header_at >= 0,
                        "%PDF- header found" if header_at >= 0 else "no %PDF- header"))
    if header_at < 0:
        return fail(ValidationCode.INVALID_PDF, "The file is not a PDF")
    version = data[header_at + 5: header_at + 8].decode("ascii", "replace")
    has_eof = b"%%EOF" in data[-2048:]
    checks.append(Check("end_marker", has_eof, "%%EOF present" if has_eof else
                        "%%EOF missing (file may be truncated)"))

    try:
        reader = PdfReader(io.BytesIO(data), strict=False)
        encrypted = reader.is_encrypted
        if encrypted:
            try:
                ok = reader.decrypt("")       # owner-password-only PDFs open with empty password
            except Exception:
                ok = 0
            checks.append(Check("encryption", bool(ok),
                                "encrypted, opened without password" if ok else
                                "requires a password"))
            if not ok:
                return fail(ValidationCode.PASSWORD_PROTECTED_PDF,
                            "The PDF is password protected", encrypted=True, pdf_version=version)
        else:
            checks.append(Check("encryption", True, "not encrypted"))
        page_count = len(reader.pages)
    except FileNotDecryptedError:
        return fail(ValidationCode.PASSWORD_PROTECTED_PDF, "The PDF is password protected",
                    encrypted=True, pdf_version=version)
    except (PdfReadError, ValueError, KeyError, TypeError, AttributeError, IndexError,
            RecursionError) as exc:
        checks.append(Check("parse", False, f"parser error: {type(exc).__name__}"))
        return fail(ValidationCode.CORRUPTED_PDF, "The PDF structure is damaged and cannot be read",
                    pdf_version=version)
    checks.append(Check("parse", True, "parsed successfully"))

    if page_count == 0:
        checks.append(Check("page_count", False, "0 pages"))
        return fail(ValidationCode.EMPTY_DOCUMENT, "The PDF has no pages", page_count=0,
                    pdf_version=version, encrypted=encrypted)
    within = page_count <= max_pages
    checks.append(Check("page_count", within, f"{page_count} pages (limit {max_pages})"))
    if not within:
        return fail(ValidationCode.PAGE_LIMIT_EXCEEDED, "The PDF has more pages than allowed",
                    page_count=page_count, pdf_version=version, encrypted=encrypted)

    risky = _scan_risky(reader)
    checks.append(Check("active_content", not risky,
                        "none found" if not risky else "found: " + ", ".join(risky)))
    if risky:
        warnings.append("Active content (" + ", ".join(risky) + ") was found. It is never "
                        "executed; text is extracted only.")
    if not has_eof:
        warnings.append("The file looks truncated but could still be parsed")

    return ValidationReport(True, ValidationCode.OK, "The PDF is valid", page_count=page_count,
                            pdf_version=version, encrypted=encrypted, checks=checks,
                            warnings=warnings)
