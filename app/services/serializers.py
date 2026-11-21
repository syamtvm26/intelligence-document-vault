from __future__ import annotations

from typing import Any

from app.infrastructure.db.models import Document
from app.services.processing import DocumentService


def _iso(dt) -> str | None:
    return dt.isoformat() if dt else None


def status_payload(doc: Document) -> dict[str, Any]:
    return {
        "document_id": doc.id, "filename": doc.original_filename,
        "processing_status": doc.status, "is_valid": doc.is_valid,
        "readability": doc.readability, "validation_code": doc.validation_code,
        "page_count": doc.page_count, "error_code": doc.error_code,
        "created_at": _iso(doc.created_at), "completed_at": _iso(doc.completed_at),
    }


async def document_payload(svc: DocumentService, doc: Document) -> dict[str, Any]:
    report = (doc.validation or {}).get("report") or {}
    readability = (doc.validation or {}).get("readability") or {}
    pages = await svc.pages(doc.id)
    jobs = await svc.jobs(doc.id)
    return {
        "success": doc.status != "failed",
        "document_id": doc.id,
        "filename": doc.original_filename,
        "size_bytes": doc.size_bytes,
        "sha256": doc.sha256,
        "source": doc.source,
        "processing_status": doc.status,
        "validation": {
            "is_valid": doc.is_valid,
            "is_readable": doc.readability in ("readable", "partially_readable"),
            "readability": doc.readability,
            "code": doc.validation_code,
            "message": readability.get("message") or report.get("message"),
            "ocr_used": doc.ocr_used,
            "page_count": doc.page_count,
            "quality_score": doc.quality_score,
            "text_chars": doc.text_chars,
            "checks": report.get("checks", []),
            "warnings": report.get("warnings", []),
        },
        "pages": [{"page": p.page_no, "method": p.method, "has_text_layer": p.has_text_layer,
                   "is_blank": p.is_blank, "text_chars": p.text_chars,
                   "ocr_confidence": p.ocr_confidence, "quality_score": p.quality_score,
                   "readable": p.readable, "note": p.note} for p in pages],
        "classification": None,      # Phase 3
        "extracted_data": None,      # Phase 3
        "extraction_mode": doc.extraction_mode,
        "extract_fields": doc.extract_fields or [],
        "stored": {"original": bool(doc.original_storage_key), "text": bool(doc.text_storage_key)},
        "stages": [{"stage": j.stage, "status": j.status, "duration_ms": j.duration_ms,
                    "error_code": j.error_code} for j in jobs],
        "error": ({"code": doc.error_code, "message": doc.error_message}
                  if doc.error_code else None),
        "processing_ms": doc.processing_ms,
        "created_at": _iso(doc.created_at),
        "completed_at": _iso(doc.completed_at),
        "retention_until": _iso(doc.retention_until),
    }
