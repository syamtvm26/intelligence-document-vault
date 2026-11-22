"""Admin API for the extraction schema registry."""

from __future__ import annotations

from fastapi import APIRouter, Query, Request, status

from app.api.deps import AdminDep, DbDep, admin_actor
from app.api.envelope import ok
from app.api.schemas import Envelope, ExtractionSchemaCreate, ExtractionSchemaOut
from app.domain.enums import SchemaStatus
from app.services.schemas import SchemaRegistry, schema_dict

router = APIRouter(prefix="/api/v1/admin/schemas", tags=["admin: extraction schemas"])


@router.get("", response_model=Envelope[list[ExtractionSchemaOut]],
            summary="List schemas (all versions, newest first per category)")
async def list_schemas(admin: AdminDep, db: DbDep, status: SchemaStatus | None = None,
                       category: str | None = Query(None, max_length=80)) -> dict:
    reg = SchemaRegistry(db)
    await reg.ensure_builtins()
    rows = await reg.list(status=status.value if status else None, category=category)
    return ok([schema_dict(r) for r in rows])


@router.post("", status_code=status.HTTP_201_CREATED, response_model=Envelope[ExtractionSchemaOut],
             summary="Create a schema or a new version of an existing category")
async def create_schema(body: ExtractionSchemaCreate, request: Request, admin: AdminDep,
                        db: DbDep) -> dict:
    row = await SchemaRegistry(db).create_version(
        admin_actor(request, admin), category=body.category, label=body.label,
        description=body.description, fields=[f.model_dump() for f in body.fields],
        approve=body.approve)
    return ok(schema_dict(row))


@router.get("/{schema_id}", response_model=Envelope[ExtractionSchemaOut])
async def get_schema(schema_id: str, admin: AdminDep, db: DbDep) -> dict:
    return ok(schema_dict(await SchemaRegistry(db).get(schema_id)))


@router.post("/{schema_id}/approve", response_model=Envelope[ExtractionSchemaOut],
             summary="Approve a version; the previously approved version becomes inactive")
async def approve_schema(schema_id: str, request: Request, admin: AdminDep, db: DbDep) -> dict:
    return ok(schema_dict(await SchemaRegistry(db).approve(admin_actor(request, admin),
                                                          schema_id)))


@router.post("/{schema_id}/deactivate", response_model=Envelope[ExtractionSchemaOut],
             summary="Stop using a version (documents of that category get custom fields only)")
async def deactivate_schema(schema_id: str, request: Request, admin: AdminDep,
                            db: DbDep) -> dict:
    return ok(schema_dict(await SchemaRegistry(db).deactivate(admin_actor(request, admin),
                                                             schema_id)))
