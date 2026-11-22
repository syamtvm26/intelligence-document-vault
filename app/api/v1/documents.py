"""Document endpoints for client applications (project API key)."""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, File, Form, Header, Query, Request, UploadFile
from fastapi.responses import JSONResponse

from app.api.deps import DbDep, ProjectDep, StateDep, client_ip
from app.api.envelope import ok
from app.api.schemas import DocumentOut, DocumentStatusOut, Envelope, ExtractionOut, Page
from app.core.errors import AppError, NotFound
from app.domain.enums import DocumentStatus
from app.services.audit import Actor
from app.services.intelligence import load_extraction
from app.services.processing import DocumentService, parse_extract_fields, parse_overrides
from app.services.serializers import document_payload, status_payload

router = APIRouter(prefix="/api/v1/documents", tags=["documents"])

READ_CHUNK = 1024 * 1024


async def read_limited(file: UploadFile, limit_bytes: int) -> bytes:
    """Read the upload in chunks and stop as soon as it passes the limit."""
    chunks, total = [], 0
    while chunk := await file.read(READ_CHUNK):
        total += len(chunk)
        if total > limit_bytes:
            raise AppError(f"File exceeds {limit_bytes // 1048576} MB", code="FILE_SIZE_EXCEEDED",
                           status_code=413)
        chunks.append(chunk)
    return b"".join(chunks)


def _svc(db, state) -> DocumentService:
    return DocumentService(db, state.settings, state.keys, state.storage)


@router.post(
    "/upload", response_model=Envelope[DocumentOut], status_code=201,
    summary="Upload a PDF: validate, OCR, classify and extract fields",
    description=(
        "Multipart form. Small files are processed immediately (201 with results); larger files, "
        "or `processing=async`, return 202 with the document ID. Poll `/status` until "
        "`processing_status` is `completed` or `failed`, then read the document or "
        "`/extraction`. `classification` and `extracted_data` are filled when the project has "
        "an LLM provider; otherwise they report `LLM_NOT_CONFIGURED`."),
    responses={202: {"description": "Accepted for background processing"},
               413: {"description": "File too large"}},
)
async def upload(
    request: Request, ctx: ProjectDep, state: StateDep, db: DbDep,
    file: Annotated[UploadFile, File(description="The PDF file")],
    extraction_mode: Annotated[Literal["standard", "custom", "both"] | None,
                               Form(description="Default: project setting")] = None,
    extract_fields: Annotated[str | None, Form(
        description='Custom fields: JSON array (["iban","due date"]) or comma-separated')] = None,
    options: Annotated[str | None, Form(
        description='JSON object of permitted overrides, e.g. {"enable_ocr": false}')] = None,
    processing: Annotated[Literal["auto", "sync", "async"], Form()] = "auto",
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key", max_length=100)] = None,
) -> JSONResponse:
    svc = _svc(db, state)
    effective = svc.effective_settings(ctx, parse_overrides(options))
    limit = min(effective.max_file_mb, state.settings.max_upload_mb) * 1048576
    data = await read_limited(file, limit)
    doc, created = await svc.create(
        ctx, Actor("project", ctx.key_id, client_ip(request)), data=data,
        filename=file.filename or "document.pdf", content_type=file.content_type,
        effective=effective, extraction_mode=extraction_mode,
        extract_fields=parse_extract_fields(extract_fields), idempotency_key=idempotency_key)
    await db.commit()
    if not created:
        return JSONResponse(ok(await document_payload(svc, doc)), status_code=200)

    run_sync = processing == "sync" or (
        processing == "auto" and len(data) <= state.settings.sync_max_mb * 1048576)
    if run_sync:
        outcome = await state.processing().run(doc.id)
        return JSONResponse(ok(await document_payload(svc, outcome.document, outcome.extraction)),
                            status_code=201)
    await state.queue.enqueue_processing(doc.id)
    return JSONResponse(ok(await document_payload(svc, doc)), status_code=202)


@router.get("", response_model=Envelope[Page[DocumentStatusOut]], summary="List documents")
async def list_documents(ctx: ProjectDep, state: StateDep, db: DbDep,
                         limit: int = Query(50, ge=1, le=200), cursor: str | None = None,
                         status: DocumentStatus | None = None) -> dict:
    rows = await _svc(db, state).list(ctx.project_id, limit=limit, cursor=cursor,
                                      status=status.value if status else None)
    next_cursor = rows[limit - 1].id if len(rows) > limit else None
    return ok({"items": [status_payload(d) for d in rows[:limit]], "next_cursor": next_cursor})


@router.get("/{document_id}", response_model=Envelope[DocumentOut],
            summary="Document metadata, validation and page diagnostics")
async def get_document(document_id: str, ctx: ProjectDep, state: StateDep, db: DbDep) -> dict:
    svc = _svc(db, state)
    return ok(await document_payload(svc, await svc.get(ctx.project_id, document_id)))


@router.get("/{document_id}/extraction", response_model=Envelope[ExtractionOut],
            summary="Classification-driven field extraction result",
            responses={404: {"description": "Unknown document, or no stored extraction "
                                            "(EXTRACTION_NOT_FOUND)"}})
async def get_extraction(document_id: str, ctx: ProjectDep, state: StateDep, db: DbDep) -> dict:
    doc = await _svc(db, state).get(ctx.project_id, document_id)
    data = await load_extraction(db, state.keys, doc.id)
    if data is None:
        summary = (doc.validation or {}).get("extraction") or {}
        raise NotFound("No stored extraction for this document"
                       + (f" ({summary['error_code']})" if summary.get("error_code") else
                          " (the project may not store extraction results)"
                          if summary.get("status") == "completed" else ""),
                       code="EXTRACTION_NOT_FOUND")
    data.pop("provider_id", None)
    return ok(data)


@router.get("/{document_id}/status", response_model=Envelope[DocumentStatusOut],
            summary="Lightweight processing status for polling")
async def document_status(document_id: str, ctx: ProjectDep, state: StateDep, db: DbDep) -> dict:
    return ok(status_payload(await _svc(db, state).get(ctx.project_id, document_id)))


@router.delete("/{document_id}", response_model=Envelope[dict],
               summary="Delete a document, its pages and any stored files")
async def delete_document(document_id: str, request: Request, ctx: ProjectDep, state: StateDep,
                          db: DbDep) -> dict:
    await _svc(db, state).delete(ctx.project_id, document_id,
                                 Actor("project", ctx.key_id, client_ip(request)))
    return ok({"deleted": True})
