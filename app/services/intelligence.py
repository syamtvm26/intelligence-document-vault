"""Phase 3 pipeline stages: classification, schema discovery and extraction.

Runs after text extraction inside ``ProcessingService``. A missing or failing LLM never fails
the document: the stages are recorded as ``skipped``/``failed`` with a stable error code and
the validation and OCR results are still returned.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import httpx
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.domain.enums import ExtractionMode, LLMProviderType, SchemaStatus
from app.domain.project_settings import ProjectSettings
from app.infrastructure.crypto.keys import KeyProvider
from app.infrastructure.db.models import Document, Extraction, ExtractionSchema
from app.infrastructure.providers.llm.adapters import (
    DEFAULT_BASE_URLS,
    LLMError,
    ProviderConnection,
    build_adapter,
)
from app.services import agents
from app.services.agents import FieldSpec
from app.services.llm_providers import LLMProviderService
from app.services.normalize import guess_field_type
from app.services.schemas import SchemaRegistry

StageFn = Callable[..., None]


@dataclass
class IntelligenceResult:
    classification: dict[str, Any] | None = None
    extraction: dict[str, Any] | None = None
    tokens: int = 0
    stored: bool = False
    notes: list[str] = field(default_factory=list)


def _ms(t0: float) -> int:
    return int((time.perf_counter() - t0) * 1000)


def _spec(f: dict[str, Any]) -> FieldSpec:
    return FieldSpec(name=f["name"], type=f.get("type", "string"),
                     description=f.get("description", ""), required=bool(f.get("required")))


def _schema_ref(schema: ExtractionSchema | None) -> dict[str, Any] | None:
    if schema is None:
        return None
    return {"id": schema.id, "category": schema.category, "version": schema.version,
            "label": schema.label, "status": schema.status, "source": schema.source}


class IntelligenceService:
    def __init__(self, settings: Settings, keys: KeyProvider,
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.settings = settings
        self.keys = keys
        self.transport = transport

    async def run(self, s: AsyncSession, doc: Document, opts: ProjectSettings,
                  pages: list[tuple[int, str]], stage: StageFn) -> IntelligenceResult:
        out = IntelligenceResult()
        if not (opts.enable_classification or opts.enable_extraction):
            return out
        providers = LLMProviderService(s, self.settings, self.keys, transport=self.transport)
        provider = await providers.resolve_for_project(doc.options or {})
        if provider is None:
            for name in ("classification", "extraction"):
                stage(name, "skipped", 0, error="LLM_NOT_CONFIGURED")
            info = {"status": "skipped", "error_code": "LLM_NOT_CONFIGURED",
                    "message": "No active LLM provider is configured for this project"}
            out.classification = dict(info) if opts.enable_classification else None
            out.extraction = dict(info) if opts.enable_extraction else None
            return out
        ptype = LLMProviderType(provider.provider_type)
        timeout = float((provider.params or {}).get("timeout_seconds")
                        or self.settings.llm_timeout_seconds)
        adapter = build_adapter(ProviderConnection(
            provider_type=ptype, model=provider.model,
            base_url=provider.base_url or DEFAULT_BASE_URLS[ptype],
            api_key=providers.decrypt_key(provider), params=provider.params or {},
            timeout=timeout), transport=self.transport)
        meta = {"provider_id": provider.id, "provider": provider.name, "model": provider.model}

        registry = SchemaRegistry(s)
        await registry.ensure_builtins()
        approved = await registry.approved()
        full_text, truncated = agents.page_text(pages, self.settings.llm_max_input_chars)
        short_text, _ = agents.page_text(pages, self.settings.classification_input_chars)

        # ---- classification
        cls = None
        if opts.enable_classification:
            t0 = time.perf_counter()
            try:
                cls, comp = await agents.classify(
                    adapter, text=short_text, timeout=timeout,
                    categories={k: (v.description or v.label) for k, v in approved.items()},
                    min_confidence=opts.classification_min_confidence)
                out.tokens += comp.total_tokens
                out.classification = {"status": "completed", **cls.as_dict(), **meta,
                                      "tokens": comp.total_tokens}
                doc.document_type = cls.category
                doc.classification_confidence = cls.confidence
                stage("classification", "passed", _ms(t0), category=cls.category,
                      confidence=cls.confidence)
            except LLMError as exc:
                out.classification = {"status": "failed", "error_code": exc.code,
                                      "message": exc.message, **meta}
                stage("classification", "failed", _ms(t0), error=exc.code)
        else:
            stage("classification", "skipped", 0, error="CLASSIFICATION_DISABLED")

        # ---- extraction
        if not opts.enable_extraction:
            stage("extraction", "skipped", 0, error="EXTRACTION_DISABLED")
            return out
        mode = ExtractionMode(doc.extraction_mode or opts.extraction_mode)
        warnings: list[str] = []
        schema: ExtractionSchema | None = None
        if mode in (ExtractionMode.STANDARD, ExtractionMode.BOTH):
            if cls is None:
                warnings.append("Standard fields need classification; it was not available")
            elif cls.suggested_category in approved:
                schema = approved[cls.suggested_category]
                if cls.category == "unknown":
                    warnings.append("Low classification confidence: standard fields use the "
                                    f"closest match '{schema.category}'")
            elif cls.suggested_category == "other":
                schema = await self._discover(s, registry, adapter, doc, full_text, approved,
                                              timeout, stage, out)
                if schema is not None:
                    warnings.append(f"Uses AI-proposed schema '{schema.category}' "
                                    "(pending admin approval)")
        specs: list[FieldSpec] = [_spec(f) for f in (schema.fields if schema else [])]
        custom_names: list[str] = []
        if mode in (ExtractionMode.CUSTOM, ExtractionMode.BOTH):
            known = {sp.name for sp in specs}
            for name in doc.extract_fields or []:
                custom_names.append(name)
                if name not in known:
                    specs.append(FieldSpec(name=name, type=guess_field_type(name)))
                    known.add(name)
        if not specs and out.classification and out.classification["status"] == "failed":
            code = out.classification["error_code"]   # same root cause, e.g. LLM_TIMEOUT
            stage("extraction", "failed", 0, error=code)
            out.extraction = {"status": "failed", "error_code": code,
                              "message": "Classification failed, so there were no standard "
                                         "fields to extract", "warnings": warnings, **meta}
            return out
        if not specs:
            stage("extraction", "skipped", 0, error="NO_FIELDS")
            out.extraction = {"status": "skipped", "error_code": "NO_FIELDS",
                              "message": "No schema or custom fields to extract",
                              "warnings": warnings, **meta}
            return out

        t0 = time.perf_counter()
        try:
            result, comp = await agents.extract(
                adapter, text=full_text, specs=specs, timeout=timeout,
                document_type=schema.label if schema else None)
        except LLMError as exc:
            stage("extraction", "failed", _ms(t0), error=exc.code)
            out.extraction = {"status": "failed", "error_code": exc.code,
                              "message": exc.message, "warnings": warnings, **meta}
            return out
        out.tokens += comp.total_tokens
        std_names = [f["name"] for f in schema.fields] if schema else []
        review = result.review_required or bool(cls and cls.review_required) or bool(
            schema and schema.status != SchemaStatus.APPROVED)
        if truncated:
            warnings.append("Document text was truncated for the LLM; later pages were not read")
        out.extraction = {
            "status": "completed", "mode": mode.value, "schema": _schema_ref(schema),
            "standard": {n: result.fields[n] for n in std_names} if schema else None,
            "custom": ({n: result.fields[n] for n in custom_names}
                       if mode != ExtractionMode.STANDARD else None),
            "review_required": review, "warnings": warnings + result.warnings,
            "tokens": {"input": comp.input_tokens, "output": comp.output_tokens},
            "truncated": truncated, **meta,
        }
        found = sum(1 for f in result.fields.values() if f["status"] == "found")
        stage("extraction", "passed", _ms(t0), fields=len(specs), found=found,
              review_required=review)

        if opts.store_extraction:
            await self._store(s, doc, schema, mode, out.extraction, opts, comp, provider.id,
                              provider.model, review)
            out.stored = True
        return out

    async def _discover(self, s: AsyncSession, registry: SchemaRegistry, adapter, doc: Document,
                        text: str, approved: dict[str, ExtractionSchema], timeout: float,
                        stage: StageFn, out: IntelligenceResult) -> ExtractionSchema | None:
        t0 = time.perf_counter()
        try:
            data, comp = await agents.discover_schema(adapter, text=text, timeout=timeout,
                                                      existing=list(approved))
        except LLMError as exc:
            stage("schema_discovery", "failed", _ms(t0), error=exc.code)
            return None
        out.tokens += comp.total_tokens
        if data["category"] in approved:      # the model mapped it to a known type after all
            stage("schema_discovery", "passed", _ms(t0), category=data["category"],
                  reused=True)
            return approved[data["category"]]
        schema = await registry.propose_from_ai(
            category=data["category"], label=data.get("label", ""),
            description=data.get("description", ""), fields=data["fields"],
            model=comp.model, document_id=doc.id)
        stage("schema_discovery", "passed", _ms(t0), category=schema.category,
              schema_status=schema.status)
        return schema

    async def _store(self, s: AsyncSession, doc: Document, schema: ExtractionSchema | None,
                     mode: ExtractionMode, payload: dict[str, Any], opts: ProjectSettings,
                     comp, provider_id: str, model: str, review: bool) -> None:
        await s.execute(delete(Extraction).where(Extraction.document_id == doc.id))
        body = json.dumps(payload, default=str)
        encrypted = opts.encrypt_at_rest
        if encrypted:
            body = self.keys.encrypt(body, context=f"extraction:{doc.id}")
        s.add(Extraction(
            document_id=doc.id, project_id=doc.project_id,
            schema_id=schema.id if schema else None,
            schema_category=schema.category if schema else None,
            schema_version=schema.version if schema else None, mode=mode.value, payload=body,
            encrypted=encrypted, provider_id=provider_id, model=model,
            input_tokens=comp.input_tokens, output_tokens=comp.output_tokens,
            review_required=review))


async def load_extraction(s: AsyncSession, keys: KeyProvider,
                          document_id: str) -> dict[str, Any] | None:
    row = await s.scalar(select(Extraction).where(Extraction.document_id == document_id))
    if row is None:
        return None
    body = keys.decrypt(row.payload, context=f"extraction:{document_id}") if row.encrypted \
        else row.payload
    return {**json.loads(body), "stored": True, "extraction_id": row.id,
            "created_at": row.created_at.isoformat() if row.created_at else None}
