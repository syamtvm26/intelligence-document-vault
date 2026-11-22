"""Document intake and the processing pipeline: validation, text + OCR, readability
(Phase 2), then classification, schema discovery and field extraction (Phase 3)."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

import httpx
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.errors import AppError, NotFound, PermissionDenied
from app.domain.enums import DocumentSource, DocumentStatus, ExtractionMode, Readability
from app.domain.project_settings import ProjectSettings, resolve_effective_settings
from app.infrastructure.crypto.keys import KeyProvider
from app.infrastructure.db.base import utcnow
from app.infrastructure.db.models import Document, DocumentPage, ProcessingJob, UsageCounter
from app.infrastructure.storage.local import LocalObjectStorage, StorageError
from app.services import audit
from app.services.audit import Actor
from app.services.pdf_validation import ValidationReport, check_size, validate_pdf
from app.services.projects import ProjectContext
from app.services.text_extraction import OCREngine, ReadabilityResult, extract_and_assess

log = logging.getLogger("processing")

MAX_CUSTOM_FIELDS = 50


@dataclass
class PipelineOutcome:
    document: Document
    validation: ValidationReport | None = None
    readability: ReadabilityResult | None = None
    stages: list[dict[str, Any]] = field(default_factory=list)
    stored: dict[str, bool] = field(default_factory=dict)
    classification: dict[str, Any] | None = None
    extraction: dict[str, Any] | None = None
    training: dict[str, Any] | None = None
    texts: list[tuple[int, str]] = field(default_factory=list)


def parse_extract_fields(raw: str | None) -> list[str]:
    if not raw:
        return []
    raw = raw.strip()
    try:
        items = json.loads(raw) if raw.startswith("[") else raw.split(",")
    except json.JSONDecodeError as exc:
        raise AppError("extract_fields must be a JSON array or comma-separated list",
                       code="VALIDATION_ERROR", status_code=422) from exc
    fields = []
    for item in items:
        name = str(item).strip()
        if not name:
            continue
        if len(name) > 80 or not all(c.isalnum() or c in " _-" for c in name):
            raise AppError(f"Invalid field name: {name[:40]}", code="VALIDATION_ERROR",
                           status_code=422)
        fields.append(name)
    if len(fields) > MAX_CUSTOM_FIELDS:
        raise AppError(f"At most {MAX_CUSTOM_FIELDS} custom fields", code="VALIDATION_ERROR",
                       status_code=422)
    return list(dict.fromkeys(fields))


def parse_overrides(raw: str | None) -> dict[str, Any] | None:
    if not raw:
        return None
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise AppError("options must be a JSON object", code="VALIDATION_ERROR",
                       status_code=422) from exc
    if not isinstance(value, dict):
        raise AppError("options must be a JSON object", code="VALIDATION_ERROR", status_code=422)
    return value


class DocumentService:
    def __init__(self, session: AsyncSession, settings: Settings, keys: KeyProvider,
                 storage: LocalObjectStorage) -> None:
        self.s = session
        self.settings = settings
        self.keys = keys
        self.storage = storage

    # ---------- intake ----------
    def effective_settings(self, ctx: ProjectContext, overrides: dict[str, Any] | None,
                           *, admin: bool = False) -> ProjectSettings:
        if admin:   # the admin console may try any setting without changing the project
            base = ctx.settings.model_dump()
            return ProjectSettings.model_validate({**base, **(overrides or {})})
        try:
            return resolve_effective_settings(ctx.settings.model_dump(), ctx.allowed_overrides,
                                              overrides)
        except PermissionError as exc:
            raise PermissionDenied(str(exc), code="OVERRIDE_NOT_ALLOWED") from exc
        except ValueError as exc:
            raise AppError("Invalid processing options", code="VALIDATION_ERROR",
                           status_code=422) from exc

    async def create(self, ctx: ProjectContext, actor: Actor, *, data: bytes, filename: str,
                     content_type: str | None, effective: ProjectSettings,
                     extraction_mode: str | None, extract_fields: list[str],
                     idempotency_key: str | None,
                     source: DocumentSource = DocumentSource.API) -> tuple[Document, bool]:
        """Returns (document, created). An Idempotency-Key replay returns the original."""
        if idempotency_key:
            existing = await self.s.scalar(select(Document).where(
                Document.project_id == ctx.project_id,
                Document.idempotency_key == idempotency_key))
            if existing:
                return existing, False
        limit_mb = min(effective.max_file_mb, self.settings.max_upload_mb)
        if not check_size(len(data), limit_mb).passed:
            raise AppError(f"File exceeds {limit_mb} MB", code="FILE_SIZE_EXCEEDED",
                           status_code=413)
        mode = ExtractionMode(extraction_mode or effective.extraction_mode)
        if mode == ExtractionMode.CUSTOM and not extract_fields:
            raise AppError("extraction_mode 'custom' needs extract_fields", code="VALIDATION_ERROR",
                           status_code=422)
        safe_name = (filename or "document.pdf").replace("\\", "/").split("/")[-1][:255]
        doc = Document(
            project_id=ctx.project_id, source=source, original_filename=safe_name,
            content_type=(content_type or "")[:120] or None, size_bytes=len(data),
            sha256=hashlib.sha256(data).hexdigest(), idempotency_key=idempotency_key,
            status=DocumentStatus.RECEIVED, extraction_mode=mode, extract_fields=extract_fields,
            options=effective.model_dump(mode="json"),
            retention_until=(utcnow() + timedelta(days=effective.retention_days)
                             if effective.retention_days else None),
        )
        self.s.add(doc)
        await self.s.flush()
        key = f"projects/{ctx.project_id}/documents/{doc.id}/original.pdf"
        blob = (self.keys.encrypt_bytes(data, context=f"doc:{doc.id}")
                if effective.encrypt_at_rest else data)
        await self.storage.put(key, blob, "application/pdf")
        doc.original_storage_key = key
        await self._count_upload(ctx.project_id)
        await audit.record(self.s, actor, "document.uploaded", project_id=ctx.project_id,
                           target=doc.id, details={"size": len(data), "source": source.value})
        return doc, True

    async def _count_upload(self, project_id: str) -> None:
        period = time.strftime("%Y-%m", time.gmtime())
        row = await self.s.scalar(select(UsageCounter).where(
            UsageCounter.project_id == project_id, UsageCounter.period == period))
        if row is None:
            self.s.add(UsageCounter(project_id=project_id, period=period, uploads=1))
        else:
            row.uploads += 1

    # ---------- reads (always scoped to the caller's project) ----------
    async def get(self, project_id: str, document_id: str) -> Document:
        doc = await self.s.scalar(select(Document).where(
            Document.id == document_id, Document.project_id == project_id))
        if not doc:
            raise NotFound("Document not found")
        return doc

    async def list(self, project_id: str, *, limit: int, cursor: str | None,
                   status: str | None = None) -> list[Document]:
        q = (select(Document).where(Document.project_id == project_id)
             .order_by(Document.id.desc()).limit(limit + 1))
        if cursor:
            q = q.where(Document.id < cursor)
        if status:
            q = q.where(Document.status == status)
        return list((await self.s.scalars(q)).all())

    async def pages(self, document_id: str) -> list[DocumentPage]:
        return list((await self.s.scalars(select(DocumentPage).where(
            DocumentPage.document_id == document_id).order_by(DocumentPage.page_no))).all())

    async def jobs(self, document_id: str) -> list[ProcessingJob]:
        return list((await self.s.scalars(select(ProcessingJob).where(
            ProcessingJob.document_id == document_id).order_by(ProcessingJob.id))).all())

    async def delete(self, project_id: str, document_id: str, actor: Actor) -> None:
        doc = await self.get(project_id, document_id)
        for key in (doc.original_storage_key, doc.text_storage_key):
            if key:
                await self.storage.delete(key)
        await self.s.delete(doc)
        await audit.record(self.s, actor, "document.deleted", project_id=project_id,
                           target=document_id)

    async def count(self, project_id: str | None = None) -> int:
        q = select(func.count()).select_from(Document)
        if project_id:
            q = q.where(Document.project_id == project_id)
        return int(await self.s.scalar(q) or 0)


class ProcessingService:
    """Runs the pipeline for one document. Safe to call from the API (sync) or the worker."""

    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession], settings: Settings,
                 keys: KeyProvider, storage: LocalObjectStorage, ocr: OCREngine | None,
                 llm_transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.sm = sessionmaker
        self.settings = settings
        self.keys = keys
        self.storage = storage
        self.ocr = ocr
        self.llm_transport = llm_transport

    async def run(self, document_id: str, *, train: bool = False) -> PipelineOutcome:
        async with self.sm() as s:
            doc = await s.get(Document, document_id)
            if doc is None:
                raise NotFound("Document not found")
            if doc.status == DocumentStatus.COMPLETED:
                return PipelineOutcome(document=doc)
            doc.status = DocumentStatus.PROCESSING
            await s.commit()
            outcome = PipelineOutcome(document=doc)
            started = time.perf_counter()
            try:
                await self._pipeline(s, doc, outcome, train=train)
                doc.status = DocumentStatus.COMPLETED
            except TimeoutError:
                doc.status, doc.error_code = DocumentStatus.FAILED, "PROCESSING_TIMEOUT"
                doc.error_message = "Processing took too long and was stopped"
                self._stage(s, doc, outcome, "pipeline", "failed", 0, error="PROCESSING_TIMEOUT")
            except Exception:
                log.exception("pipeline failed", extra={"extra_fields": {"document": doc.id}})
                doc.status, doc.error_code = DocumentStatus.FAILED, "INTERNAL_ERROR"
                doc.error_message = "Unexpected processing error"
                self._stage(s, doc, outcome, "pipeline", "failed", 0, error="INTERNAL_ERROR")
            doc.processing_ms = int((time.perf_counter() - started) * 1000)
            doc.completed_at = utcnow()
            await self._cleanup(doc, outcome)
            await s.commit()
            await s.refresh(doc)
            return outcome

    def _stage(self, s: AsyncSession, doc: Document, outcome: PipelineOutcome, stage: str,
               status: str, ms: int, error: str | None = None, **details: Any) -> None:
        s.add(ProcessingJob(document_id=doc.id, stage=stage, status=status, duration_ms=ms,
                            error_code=error, details=details))
        outcome.stages.append({"stage": stage, "status": status, "duration_ms": ms,
                               "error_code": error, **details})

    async def _load_bytes(self, doc: Document) -> bytes:
        blob = await self.storage.get(doc.original_storage_key or "")
        if (doc.options or {}).get("encrypt_at_rest", True):
            return self.keys.decrypt_bytes(blob, context=f"doc:{doc.id}")
        return blob

    async def _pipeline(self, s: AsyncSession, doc: Document, outcome: PipelineOutcome,
                        train: bool = False) -> None:
        opts = ProjectSettings.model_validate(doc.options or {})
        data = await self._load_bytes(doc)

        t0 = time.perf_counter()
        report = await asyncio.wait_for(asyncio.to_thread(
            validate_pdf, data, filename=doc.original_filename, content_type=doc.content_type,
            max_mb=min(opts.max_file_mb, self.settings.max_upload_mb),
            max_pages=min(opts.max_pages, self.settings.max_pages)),
            timeout=self.settings.pdf_parse_timeout_seconds)
        outcome.validation = report
        doc.page_count, doc.is_valid = report.page_count, report.is_valid
        doc.validation = {"report": report.as_dict()}
        self._stage(s, doc, outcome, "validation", "passed" if report.is_valid else "failed",
                    _ms(t0), error=None if report.is_valid else report.code.value)
        if not report.is_valid:
            doc.readability, doc.validation_code = Readability.INVALID, report.code.value
            return

        t0 = time.perf_counter()
        ocr_engine = self.ocr if opts.enable_ocr else None
        budget = self.settings.pdf_parse_timeout_seconds + \
            self.settings.ocr_page_timeout_seconds * (report.page_count or 1)
        result = await asyncio.wait_for(asyncio.to_thread(
            extract_and_assess, data, enable_ocr=opts.enable_ocr, ocr=ocr_engine,
            languages=self.settings.ocr_languages, dpi=self.settings.ocr_dpi,
            page_timeout=self.settings.ocr_page_timeout_seconds,
            min_chars=self.settings.min_text_chars_per_page), timeout=budget)
        outcome.readability = result
        for p in result.pages:
            s.add(DocumentPage(document_id=doc.id, page_no=p.page_no, method=p.method,
                               has_text_layer=p.has_text_layer, is_blank=p.is_blank,
                               text_chars=p.chars, ocr_confidence=p.ocr_confidence,
                               quality_score=p.quality, readable=p.readable, note=p.note))
        doc.ocr_used, doc.quality_score = result.ocr_used, result.quality
        doc.text_chars, doc.readability = result.text_chars, result.readability
        doc.validation_code = result.code.value
        doc.validation = {**doc.validation, "readability": {
            "status": result.readability.value, "code": result.code.value,
            "message": result.message, "quality_score": result.quality}}
        ocr_pages = sum(1 for p in result.pages if p.method == "ocr")
        self._stage(s, doc, outcome, "text_extraction",
                    "passed" if result.is_readable else "failed", _ms(t0),
                    error=None if result.is_readable else result.code.value,
                    ocr_pages=ocr_pages, readability=result.readability.value)

        # Training runs keep the text (always encrypted) so findings can revise the result.
        if (opts.store_text or train) and result.is_readable:
            key = f"projects/{doc.project_id}/documents/{doc.id}/text.json"
            payload = json.dumps([{"page": p.page_no, "text": p.text} for p in result.pages])
            blob = payload.encode()
            if opts.encrypt_at_rest or not opts.store_text:
                blob = self.keys.encrypt_bytes(blob, context=f"text:{doc.id}")
            await self.storage.put(key, blob, "application/json")
            doc.text_storage_key = key

        tokens = 0
        if result.is_readable:
            pages = [(p.page_no, p.text) for p in result.pages if p.text]
            tokens = await self._intelligence(s, doc, opts, pages, outcome, train)
        else:
            for name, enabled in (("classification", opts.enable_classification),
                                  ("extraction", opts.enable_extraction)):
                if enabled:
                    self._stage(s, doc, outcome, name, "skipped", 0, error="NOT_READABLE")

        period = time.strftime("%Y-%m", time.gmtime())
        usage = await s.scalar(select(UsageCounter).where(
            UsageCounter.project_id == doc.project_id, UsageCounter.period == period))
        if usage is not None:
            usage.pages += report.page_count or 0
            usage.llm_tokens += tokens

    async def _intelligence(self, s: AsyncSession, doc: Document, opts: ProjectSettings,
                            pages: list[tuple[int, str]], outcome: PipelineOutcome,
                            train: bool = False, feedback: str | None = None,
                            prefix: str = "") -> int:
        from app.services.intelligence import IntelligenceService

        def stage(name: str, status: str, ms: int, error: str | None = None, **details: Any):
            self._stage(s, doc, outcome, prefix + name, status, ms, error=error, **details)

        try:
            intel = await IntelligenceService(self.settings, self.keys, self.llm_transport).run(
                s, doc, opts, pages, stage, train=train, feedback=feedback)
        except Exception:   # never lose the validation/OCR result because of an LLM-stage bug
            log.exception("intelligence stage failed",
                          extra={"extra_fields": {"document": doc.id}})
            stage("extraction", "failed", 0, error="INTELLIGENCE_ERROR")
            return 0
        outcome.classification, outcome.extraction = intel.classification, intel.extraction
        outcome.training = intel.training
        doc.classification = intel.classification or {}
        ext = intel.extraction
        if ext is not None:
            summary = {k: ext.get(k) for k in ("status", "error_code", "message", "mode",
                                               "review_required") if ext.get(k) is not None}
            doc.validation = {**doc.validation, "extraction": {**summary,
                                                               "stored": intel.stored}}
        return intel.tokens

    async def load_text(self, doc: Document) -> list[tuple[int, str]]:
        if not doc.text_storage_key:
            return []
        blob = await self.storage.get(doc.text_storage_key)
        opts = doc.options or {}
        if opts.get("encrypt_at_rest", True) or not opts.get("store_text"):
            blob = self.keys.decrypt_bytes(blob, context=f"text:{doc.id}")
        return [(int(p["page"]), p["text"]) for p in json.loads(blob) if p.get("text")]

    async def revise(self, document_id: str, feedback: str) -> PipelineOutcome:
        """Re-run classification, extraction and field discovery for a training document,
        with the administrator's findings as extra guidance."""
        async with self.sm() as s:
            doc = await s.get(Document, document_id)
            if doc is None:
                raise NotFound("Document not found")
            pages = await self.load_text(doc)
            if not pages:
                raise AppError("The text of this document was not kept, so it cannot be "
                               "revised. Upload it again.", code="TEXT_NOT_AVAILABLE",
                               status_code=409)
            outcome = PipelineOutcome(document=doc)
            opts = ProjectSettings.model_validate(doc.options or {})
            tokens = await self._intelligence(s, doc, opts, pages, outcome, train=True,
                                              feedback=feedback, prefix="revise_")
            doc.validation = {**doc.validation, "findings": [
                *(doc.validation or {}).get("findings", []), feedback.strip()[:2000]]}
            period = time.strftime("%Y-%m", time.gmtime())
            usage = await s.scalar(select(UsageCounter).where(
                UsageCounter.project_id == doc.project_id, UsageCounter.period == period))
            if usage is not None:
                usage.llm_tokens += tokens
            await s.commit()
            await s.refresh(doc)
            outcome.stored = {"original": bool(doc.original_storage_key),
                              "text": bool(doc.text_storage_key), "metadata": True}
            outcome.texts = pages
            return outcome

    async def _cleanup(self, doc: Document, outcome: PipelineOutcome) -> None:
        """Delete the temporary original unless the project stores originals."""
        keep = bool((doc.options or {}).get("store_original")) and \
            doc.status == DocumentStatus.COMPLETED and bool(doc.is_valid)
        if not keep and doc.original_storage_key:
            try:
                await self.storage.delete(doc.original_storage_key)
            except StorageError:
                log.warning("temp cleanup failed", extra={"extra_fields": {"document": doc.id}})
            doc.original_storage_key = None
        outcome.stored = {"original": keep, "text": bool(doc.text_storage_key),
                          "metadata": True}


def _ms(t0: float) -> int:
    return int((time.perf_counter() - t0) * 1000)
