"""Extraction schema registry: built-in, admin-authored and AI-proposed field definitions.

Rules:
- One ``approved`` version per category at a time; approving a version retires the previous one.
- AI-proposed schemas are stored as ``proposed`` and need an admin to approve them.
- Field definitions are strictly validated so neither an admin typo nor model output can
  inject odd names or types into prompts and results.
"""

from __future__ import annotations

import re
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, Conflict, NotFound
from app.domain.builtin_schemas import builtin_schemas
from app.domain.enums import FieldType, SchemaSource, SchemaStatus
from app.infrastructure.db.base import utcnow
from app.infrastructure.db.models import ExtractionSchema
from app.services import audit
from app.services.audit import Actor

MAX_FIELDS = 40
MAX_RULES = 30
RESERVED_CATEGORIES = {"other", "unknown", "none"}
_SNAKE = re.compile(r"^[a-z][a-z0-9_]{1,59}$")


def validate_category(category: str) -> str:
    cat = (category or "").strip().lower()
    if not _SNAKE.match(cat) or cat in RESERVED_CATEGORIES:
        raise AppError("Category must be snake_case (letters, digits, underscores), 2-60 chars, "
                       "and not other/unknown", code="SCHEMA_INVALID", status_code=422)
    return cat


def validate_fields(fields: Any) -> list[dict[str, Any]]:
    if not isinstance(fields, list) or not fields:
        raise AppError("A schema needs at least one field", code="SCHEMA_INVALID", status_code=422)
    if len(fields) > MAX_FIELDS:
        raise AppError(f"At most {MAX_FIELDS} fields per schema", code="SCHEMA_INVALID",
                       status_code=422)
    allowed = {t.value for t in FieldType}
    clean, seen = [], set()
    for f in fields:
        if not isinstance(f, dict):
            raise AppError("Each field must be an object", code="SCHEMA_INVALID", status_code=422)
        name = str(f.get("name", "")).strip()
        if not _SNAKE.match(name):
            raise AppError(f"Invalid field name '{name[:40]}': use snake_case",
                           code="SCHEMA_INVALID", status_code=422)
        if name in seen:
            raise AppError(f"Duplicate field '{name}'", code="SCHEMA_INVALID", status_code=422)
        ftype = str(f.get("type", "string")).strip().lower()
        if ftype not in allowed:
            raise AppError(f"Field '{name}' has unsupported type '{ftype[:20]}'",
                           code="SCHEMA_INVALID", status_code=422)
        seen.add(name)
        clean.append({"name": name, "type": ftype,
                      "description": str(f.get("description") or "")[:300].strip(),
                      "required": bool(f.get("required", False))})
    return clean


def schema_dict(s: ExtractionSchema) -> dict[str, Any]:
    return {"id": s.id, "category": s.category, "version": s.version, "label": s.label,
            "description": s.description, "fields": s.fields, "rules": s.rules or [],
            "status": s.status,
            "source": s.source, "proposed_by_model": s.proposed_by_model,
            "example_document_id": s.example_document_id, "approved_by": s.approved_by,
            "approved_at": s.approved_at.isoformat() if s.approved_at else None,
            "created_at": s.created_at.isoformat() if s.created_at else None}


class SchemaRegistry:
    def __init__(self, session: AsyncSession) -> None:
        self.s = session

    async def ensure_builtins(self) -> int:
        """Insert built-in schemas whose category has no rows yet. Idempotent."""
        existing = set((await self.s.scalars(select(ExtractionSchema.category).distinct())).all())
        added = 0
        for item in builtin_schemas():
            if item["category"] in existing:
                continue
            self.s.add(ExtractionSchema(
                category=item["category"], version=1, label=item["label"],
                description=item["description"], fields=item["fields"],
                status=SchemaStatus.APPROVED, source=SchemaSource.BUILTIN, approved_at=utcnow()))
            added += 1
        if added:
            await self.s.flush()
        return added

    async def list(self, *, status: str | None = None,
                   category: str | None = None) -> list[ExtractionSchema]:
        q = select(ExtractionSchema).order_by(ExtractionSchema.category,
                                              ExtractionSchema.version.desc())
        if status:
            q = q.where(ExtractionSchema.status == status)
        if category:
            q = q.where(ExtractionSchema.category == category)
        return list((await self.s.scalars(q)).all())

    async def get(self, schema_id: str) -> ExtractionSchema:
        row = await self.s.get(ExtractionSchema, schema_id)
        if not row:
            raise NotFound("Schema not found")
        return row

    async def approved(self) -> dict[str, ExtractionSchema]:
        rows = await self.list(status=SchemaStatus.APPROVED)
        out: dict[str, ExtractionSchema] = {}
        for r in rows:              # ordered by version desc: first one wins
            out.setdefault(r.category, r)
        return out

    async def proposed_for(self, category: str) -> ExtractionSchema | None:
        return await self.s.scalar(select(ExtractionSchema).where(
            ExtractionSchema.category == category,
            ExtractionSchema.status == SchemaStatus.PROPOSED)
            .order_by(ExtractionSchema.version.desc()).limit(1))

    async def _next_version(self, category: str) -> int:
        current = await self.s.scalar(select(func.max(ExtractionSchema.version)).where(
            ExtractionSchema.category == category))
        return int(current or 0) + 1

    async def create_version(self, actor: Actor, *, category: str, label: str,
                             description: str | None, fields: Any,
                             approve: bool = True,
                             rules: list[str] | None = None) -> ExtractionSchema:
        cat = validate_category(category)
        if rules is None:   # a new version keeps the rules of the latest version
            latest = await self.s.scalar(select(ExtractionSchema).where(
                ExtractionSchema.category == cat).order_by(ExtractionSchema.version.desc())
                .limit(1))
            rules = list(latest.rules or []) if latest else []
        row = ExtractionSchema(
            category=cat, version=await self._next_version(cat),
            label=(label or cat.replace("_", " ").title()).strip()[:120],
            description=(description or "").strip()[:1000] or None,
            fields=validate_fields(fields), status=SchemaStatus.PROPOSED,
            source=SchemaSource.ADMIN, rules=rules[:MAX_RULES])
        self.s.add(row)
        await self.s.flush()
        await audit.record(self.s, actor, "schema.created", target=row.id,
                           details={"category": cat, "version": row.version})
        if approve:
            await self.approve(actor, row.id)
        return row

    async def propose_from_ai(self, *, category: str, label: str, description: str,
                              fields: Any, model: str, document_id: str) -> ExtractionSchema:
        """Store a model-proposed schema. Reuses an open proposal for the same category."""
        cat = validate_category(category)
        existing = await self.proposed_for(cat)
        if existing:
            return existing
        row = ExtractionSchema(
            category=cat, version=await self._next_version(cat),
            label=(label or cat.replace("_", " ").title()).strip()[:120],
            description=(description or "").strip()[:1000] or None,
            fields=validate_fields(fields)[:MAX_FIELDS], status=SchemaStatus.PROPOSED,
            source=SchemaSource.AI, proposed_by_model=model[:200], example_document_id=document_id)
        self.s.add(row)
        await self.s.flush()
        await audit.record(self.s, Actor("system", None), "schema.proposed", target=row.id,
                           details={"category": cat, "version": row.version, "model": model})
        return row

    async def approve(self, actor: Actor, schema_id: str) -> ExtractionSchema:
        row = await self.get(schema_id)
        if row.status == SchemaStatus.APPROVED:
            return row
        for other in await self.list(status=SchemaStatus.APPROVED, category=row.category):
            other.status = SchemaStatus.INACTIVE
        row.status = SchemaStatus.APPROVED
        row.approved_by, row.approved_at = actor.id, utcnow()
        await audit.record(self.s, actor, "schema.approved", target=row.id,
                           details={"category": row.category, "version": row.version})
        return row

    async def deactivate(self, actor: Actor, schema_id: str) -> ExtractionSchema:
        row = await self.get(schema_id)
        if row.status == SchemaStatus.INACTIVE:
            raise Conflict("Schema is already inactive")
        row.status = SchemaStatus.INACTIVE
        await audit.record(self.s, actor, "schema.deactivated", target=row.id,
                           details={"category": row.category, "version": row.version})
        return row

    # ---------- training ----------
    async def add_fields(self, actor: Actor, schema_id: str, fields: Any) -> ExtractionSchema:
        """Publish a new approved version of a type with extra fields appended."""
        base = await self.get(schema_id)
        new = validate_fields(fields)
        existing = {f["name"] for f in base.fields}
        merged = list(base.fields) + [f for f in new if f["name"] not in existing]
        if len(merged) == len(base.fields):
            raise AppError("Those fields are already part of this document type",
                           code="SCHEMA_INVALID", status_code=422)
        return await self.create_version(actor, category=base.category, label=base.label,
                                         description=base.description, fields=merged)

    async def create_from_training(self, actor: Actor, *, category: str, label: str,
                                   description: str | None, fields: Any,
                                   from_category: str | None = None) -> ExtractionSchema:
        """Create (and approve) a document type from a training run. An open AI proposal for
        ``from_category`` is retired and its training counts move to the new type."""
        from sqlalchemy import update

        from app.infrastructure.db.models import TrainingSample

        cat = validate_category(category)
        if not from_category or from_category != cat:
            if await self.s.scalar(select(ExtractionSchema.id).where(
                    ExtractionSchema.category == cat,
                    ExtractionSchema.status == SchemaStatus.APPROVED)):
                raise Conflict(f"A document type named '{cat}' already exists; add fields to "
                               "it instead")
        carried: list[str] | None = None
        if from_category and from_category != cat:
            carried = []
            for p in await self.list(category=from_category):
                carried += [r for r in (p.rules or []) if r not in carried]
        row = await self.create_version(actor, category=cat, label=label,
                                        description=description, fields=fields,
                                        rules=carried)
        if from_category:
            for p in await self.list(status=SchemaStatus.PROPOSED, category=from_category):
                if p.id != row.id:
                    p.status = SchemaStatus.INACTIVE
            if from_category != cat:
                await self.s.execute(update(TrainingSample).where(
                    TrainingSample.category == from_category).values(category=cat))
        return row

    # ---------- rules (admin findings) ----------
    async def rules_text(self) -> str | None:
        """All rules of approved and proposed types, as guidance for classification."""
        rows = await self.list()
        lines, seen = [], set()
        for r in rows:
            if r.status == SchemaStatus.INACTIVE or not r.rules or r.category in seen:
                continue
            seen.add(r.category)
            lines.append(f"About '{r.category}' ({r.label}):")
            lines += [f"- {rule}" for rule in r.rules]
        return "\n".join(lines) or None

    async def add_rule(self, actor: Actor, schema_id: str, rule: str) -> ExtractionSchema:
        row = await self.get(schema_id)
        text = " ".join((rule or "").split())[:500]
        if len(text) < 5:
            raise AppError("Write the finding as a sentence (at least 5 characters)",
                           code="SCHEMA_INVALID", status_code=422)
        rules = list(row.rules or [])
        if text in rules:
            return row
        if len(rules) >= MAX_RULES:
            raise AppError(f"At most {MAX_RULES} rules per document type", code="SCHEMA_INVALID",
                           status_code=422)
        row.rules = rules + [text]
        await audit.record(self.s, actor, "schema.rule_added", target=row.id,
                           details={"category": row.category})
        return row

    async def remove_rule(self, actor: Actor, schema_id: str, index: int) -> ExtractionSchema:
        row = await self.get(schema_id)
        rules = list(row.rules or [])
        if not 0 <= index < len(rules):
            raise NotFound("Rule not found")
        rules.pop(index)
        row.rules = rules
        await audit.record(self.s, actor, "schema.rule_removed", target=row.id,
                           details={"category": row.category})
        return row
