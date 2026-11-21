"""Endpoints for client applications authenticated with a project API key."""

from __future__ import annotations

from fastapi import APIRouter

from app.api.deps import ProjectDep
from app.api.envelope import ok
from app.api.schemas import Envelope, MeOut
from app.domain.project_settings import OVERRIDABLE_FIELDS, ProjectSettings

router = APIRouter(prefix="/api/v1", tags=["client"])


@router.get("/me", response_model=Envelope[MeOut],
            summary="Return the calling project and its effective configuration")
async def me(ctx: ProjectDep) -> dict:
    return ok(MeOut(project_id=ctx.project_id, project_name=ctx.project_name, key_id=ctx.key_id,
                    settings=ctx.settings,
                    allowed_overrides=ctx.allowed_overrides).model_dump(mode="json"))


@router.get("/config/defaults", response_model=Envelope[dict],
            summary="Platform defaults and which settings may ever be overridden per request")
async def config_defaults(ctx: ProjectDep) -> dict:
    return ok({
        "platform_defaults": ProjectSettings().model_dump(mode="json"),
        "project_settings": ctx.settings.model_dump(mode="json"),
        "overridable_fields": sorted(OVERRIDABLE_FIELDS),
        "allowed_overrides": ctx.allowed_overrides,
    })
