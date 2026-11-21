from __future__ import annotations

from fastapi import APIRouter, Query, Request, status

from app.api.deps import AdminDep, DbDep, StateDep, admin_actor
from app.api.envelope import ok
from app.api.schemas import (
    ApiKeyOut,
    AuditLogOut,
    Envelope,
    IssuedCredentialsOut,
    Page,
    ProjectCreate,
    ProjectCreated,
    ProjectDetail,
    ProjectOut,
    ProjectUpdate,
    RevokeKeyRequest,
    RevokeResult,
    RotateKeyRequest,
)
from app.infrastructure.db.repositories import AuditRepository, ProjectRepository
from app.services.projects import ProjectService

router = APIRouter(prefix="/api/v1/admin", tags=["admin: projects"])


def _svc(db, state) -> ProjectService:
    return ProjectService(db, state.settings, state.keys)


def _detail(project, keys) -> dict:
    data = ProjectOut.model_validate(project).model_dump(mode="json")
    data["api_keys"] = [ApiKeyOut.model_validate(k).model_dump(mode="json") for k in keys]
    return data


@router.post("/projects", status_code=status.HTTP_201_CREATED,
             response_model=Envelope[ProjectCreated],
             summary="Create a project and its first API key (shown once)")
async def create_project(body: ProjectCreate, request: Request, admin: AdminDep,
                         state: StateDep, db: DbDep) -> dict:
    project, creds = await _svc(db, state).create(
        admin_actor(request, admin), name=body.name, slug=body.slug,
        description=body.description, settings=body.settings,
        allowed_overrides=body.allowed_overrides)
    return ok({"project": ProjectOut.model_validate(project).model_dump(mode="json"),
               "credentials": IssuedCredentialsOut(**creds.__dict__).model_dump()})


@router.get("/projects", response_model=Envelope[Page[ProjectOut]], summary="List projects")
async def list_projects(admin: AdminDep, db: DbDep, limit: int = Query(50, ge=1, le=200),
                        cursor: str | None = None) -> dict:
    rows = list(await ProjectRepository(db).list(limit=limit, cursor=cursor))
    next_cursor = rows[limit - 1].id if len(rows) > limit else None
    items = [ProjectOut.model_validate(p).model_dump(mode="json") for p in rows[:limit]]
    return ok({"items": items, "next_cursor": next_cursor})


@router.get("/projects/{project_id}", response_model=Envelope[ProjectDetail])
async def get_project(project_id: str, admin: AdminDep, state: StateDep, db: DbDep) -> dict:
    svc = _svc(db, state)
    project = await svc.get(project_id)
    return ok(_detail(project, await svc.list_keys(project_id)))


@router.patch("/projects/{project_id}", response_model=Envelope[ProjectDetail],
              summary="Update name, settings, allowed overrides or status")
async def update_project(project_id: str, body: ProjectUpdate, request: Request, admin: AdminDep,
                         state: StateDep, db: DbDep) -> dict:
    svc = _svc(db, state)
    project = await svc.update(admin_actor(request, admin), project_id,
                               body.model_dump(exclude_unset=True))
    return ok(_detail(project, await svc.list_keys(project_id)))


@router.post("/projects/{project_id}/rotate-key", response_model=Envelope[IssuedCredentialsOut],
             summary="Issue a new key; old keys stay valid for the grace period")
async def rotate_key(project_id: str, request: Request, admin: AdminDep, state: StateDep,
                     db: DbDep, body: RotateKeyRequest | None = None) -> dict:
    creds = await _svc(db, state).rotate_key(admin_actor(request, admin), project_id,
                                             body.grace_hours if body else None)
    return ok(IssuedCredentialsOut(**creds.__dict__).model_dump())


@router.post("/projects/{project_id}/revoke-key", response_model=Envelope[RevokeResult],
             summary="Revoke one key, or all keys when key_id is omitted")
async def revoke_key(project_id: str, request: Request, admin: AdminDep, state: StateDep,
                     db: DbDep, body: RevokeKeyRequest | None = None) -> dict:
    count = await _svc(db, state).revoke_key(admin_actor(request, admin), project_id,
                                             body.key_id if body else None)
    return ok({"revoked": count})


@router.get("/audit-logs", response_model=Envelope[list[AuditLogOut]], tags=["admin: audit"])
async def audit_logs(admin: AdminDep, db: DbDep, project_id: str | None = None,
                     limit: int = Query(50, ge=1, le=500)) -> dict:
    rows = await AuditRepository(db).recent(project_id=project_id, limit=limit)
    return ok([AuditLogOut.model_validate(r).model_dump(mode="json") for r in rows])
