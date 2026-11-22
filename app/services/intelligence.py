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
from app.infrastructure.db.models import (
    Document,
    Extraction,
    ExtractionSchema,
    TrainingSample,
)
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
    training: dict[str, Any] | None = None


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
                  pages: list[tuple[int, str]], stage: StageFn,
                  train: bool = False, feedback: str | None = None) -> IntelligenceResult:
        out = IntelligenceResult()
        feedback = (feedback or "").strip()[:2000] or None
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
        all_rules = await registry.rules_text()
        general = _join(f"Reviewer findings for this document: {feedback}" if feedback else "",
                        all_rules)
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
                    min_confidence=opts.classification_min_confidence, guidance=general)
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
                                              timeout, stage, out, general)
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
            if train:
                await self._train(s, adapter, doc, full_text, cls, None, {}, timeout, stage,
                                  out, feedback)
            return out

        t0 = time.perf_counter()
        try:
            result, comp = await agents.extract(
                adapter, text=full_text, specs=specs, timeout=timeout,
                document_type=schema.label if schema else None,
                guidance=_join(f"Reviewer findings for this document: {feedback}"
                               if feedback else "", _type_rules(schema)))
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
        if train:
            await self._train(s, adapter, doc, full_text, cls, schema, result.fields, timeout,
                              stage, out, feedback)
        return out

    async def _train(self, s: AsyncSession, adapter, doc: Document, text: str, cls,
                     schema: ExtractionSchema | None, extracted: dict[str, dict[str, Any]],
                     timeout: float, stage: StageFn, out: IntelligenceResult,
                     feedback: str | None = None) -> None:
        """Training mode (admin "Train document type"): list every field in the document with
        an LLM commonness estimate, record which fields this document had, and attach
        "seen in N of M training documents" counts."""
        is_new = schema is None or schema.status != SchemaStatus.APPROVED
        known = [] if is_new else [f["name"] for f in schema.fields]
        doc_type = schema.label if schema else (cls.subtype or None) if cls else None
        t0 = time.perf_counter()
        training: dict[str, Any] = {
            "is_new_type": is_new, "schema": _schema_ref(schema),
            "suggested_category": (schema.category if schema else None),
            "suggested_label": (schema.label if schema else ""),
            "suggested_description": (schema.description or "") if schema else "",
            "discovered": [], "seen": {}, "samples": 0}
        try:
            fields, comp = await agents.discover_fields(adapter, text=text, known=known,
                                                        document_type=doc_type, timeout=timeout,
                                                        guidance=feedback)
        except Exception as exc:  # training extras must never hide the extraction result
            code = exc.code if isinstance(exc, LLMError) else "FIELD_DISCOVERY_ERROR"
            exc = exc if isinstance(exc, LLMError) else LLMError(code, "Field discovery failed")
            stage("field_discovery", "failed", _ms(t0), error=exc.code)
            training.update(error_code=exc.code, message=exc.message)
            out.training = training
            return
        out.tokens += comp.total_tokens
        training["discovered"] = fields
        stage("field_discovery", "passed", _ms(t0), fields=len(fields))
        category = training["suggested_category"]
        if category:
            found = [agents._snake(n) for n, f in extracted.items()
                     if f.get("status") == "found"
                     and "evidence_not_found_in_document" not in f.get("warnings", [])] + \
                [f["name"] for f in fields if f["supported"]]
            await s.execute(delete(TrainingSample).where(
                TrainingSample.document_id == doc.id))     # a revision replaces the sample
            s.add(TrainingSample(category=category, document_id=doc.id,
                                 fields=sorted(set(found))))
            await s.flush()
            total, seen = await training_stats(s, category)
            training.update(samples=total, seen=seen)
        out.training = training

    async def _discover(self, s: AsyncSession, registry: SchemaRegistry, adapter, doc: Document,
                        text: str, approved: dict[str, ExtractionSchema], timeout: float,
                        stage: StageFn, out: IntelligenceResult,
                        guidance: str | None = None) -> ExtractionSchema | None:
        t0 = time.perf_counter()
        try:
            data, comp = await agents.discover_schema(adapter, text=text, timeout=timeout,
                                                      guidance=guidance,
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


async def training_stats(s: AsyncSession, category: str) -> tuple[int, dict[str, int]]:
    """(number of training documents of this type, {field: documents containing it})."""
    rows = (await s.scalars(select(TrainingSample.fields).where(
        TrainingSample.category == category))).all()
    seen: dict[str, int] = {}
    for fields in rows:
        for name in fields or []:
            seen[name] = seen.get(name, 0) + 1
    return len(rows), seen


def _join(*parts: str | None) -> str | None:
    text = "\n".join(p for p in parts if p)
    return text or None


def _type_rules(schema: ExtractionSchema | None) -> str | None:
    if schema is None or not schema.rules:
        return None
    return f"Rules for {schema.label}:\n" + "\n".join(f"- {r}" for r in schema.rules)
