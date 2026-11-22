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
        "page_count": doc.page_count, "document_type": doc.document_type, "error_code": doc.error_code,
        "created_at": _iso(doc.created_at), "completed_at": _iso(doc.completed_at),
    }


def classification_payload(doc: Document) -> dict[str, Any] | None:
    data = doc.classification or {}
    if not data:
        return None
    keys = ("status", "category", "suggested_category", "subtype", "confidence", "alternatives",
            "language", "reason", "review_required", "error_code", "message", "provider",
            "model")
    return {k: data[k] for k in keys if k in data}


async def extraction_payload(svc: DocumentService, doc: Document,
                             transient: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """Stored result, else the in-memory one from this request (store_extraction off),
    else the status summary recorded on the document."""
    from app.services.intelligence import load_extraction

    stored = await load_extraction(svc.s, svc.keys, doc.id)
    if stored is not None:
        return _public_extraction(stored)
    if transient is not None:
        return _public_extraction({**transient, "stored": False})
    summary = (doc.validation or {}).get("extraction")
    return dict(summary) if summary else None


def _public_extraction(data: dict[str, Any]) -> dict[str, Any]:
    data = dict(data)
    data.pop("provider_id", None)
    return data


async def document_payload(svc: DocumentService, doc: Document,
                           transient_extraction: dict[str, Any] | None = None) -> dict[str, Any]:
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
        "document_type": doc.document_type,
        "classification": classification_payload(doc),
        "extracted_data": await extraction_payload(svc, doc, transient_extraction),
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
