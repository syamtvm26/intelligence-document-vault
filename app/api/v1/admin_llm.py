from __future__ import annotations

from fastapi import APIRouter, Request, status

from app.api.deps import AdminDep, DbDep, StateDep, admin_actor
from app.api.envelope import ok
from app.api.schemas import (
    DiscoverModelsRequest,
    DiscoverModelsResult,
    Envelope,
    LLMProviderCreate,
    LLMProviderOut,
    LLMProviderUpdate,
    ProviderTestResult,
)
from app.infrastructure.db.models import LLMProviderConfig
from app.infrastructure.db.repositories import LLMProviderRepository
from app.services.llm_providers import LLMProviderService

router = APIRouter(prefix="/api/v1/admin/llm-providers", tags=["admin: LLM providers"])


def serialize(p: LLMProviderConfig) -> dict:
    return LLMProviderOut(
        id=p.id, name=p.name, provider_type=p.provider_type, model=p.model, base_url=p.base_url,
        has_api_key=bool(p.api_key_encrypted), api_key_last4=p.api_key_last4,
        params=p.params or {}, is_default=p.is_default, is_active=p.is_active,
        last_test_ok=p.last_test_ok, last_tested_at=p.last_tested_at, created_at=p.created_at,
    ).model_dump(mode="json")


def _svc(db, state) -> LLMProviderService:
    return LLMProviderService(db, state.settings, state.keys, transport=state.llm_transport)


@router.get("", response_model=Envelope[list[LLMProviderOut]], summary="List LLM providers")
async def list_providers(admin: AdminDep, db: DbDep) -> dict:
    return ok([serialize(p) for p in await LLMProviderRepository(db).list()])


@router.post("", status_code=status.HTTP_201_CREATED, response_model=Envelope[LLMProviderOut],
             summary="Add an LLM provider (API key is write-only)")
async def create_provider(body: LLMProviderCreate, request: Request, admin: AdminDep,
                          state: StateDep, db: DbDep) -> dict:
    provider = await _svc(db, state).create(admin_actor(request, admin), **body.model_dump())
    return ok(serialize(provider))


@router.post("/discover-models", response_model=Envelope[DiscoverModelsResult],
             summary="List models a provider offers for the given credentials (nothing is saved)")
async def discover_models(body: DiscoverModelsRequest, admin: AdminDep, state: StateDep,
                          db: DbDep) -> dict:
    return ok(await _svc(db, state).discover_models(**body.model_dump()))


@router.get("/{provider_id}", response_model=Envelope[LLMProviderOut])
async def get_provider(provider_id: str, admin: AdminDep, state: StateDep, db: DbDep) -> dict:
    return ok(serialize(await _svc(db, state).get(provider_id)))


@router.patch("/{provider_id}", response_model=Envelope[LLMProviderOut])
async def update_provider(provider_id: str, body: LLMProviderUpdate, request: Request,
                          admin: AdminDep, state: StateDep, db: DbDep) -> dict:
    provider = await _svc(db, state).update(admin_actor(request, admin), provider_id,
                                            body.model_dump(exclude_unset=True))
    return ok(serialize(provider))


@router.delete("/{provider_id}", response_model=Envelope[dict])
async def delete_provider(provider_id: str, request: Request, admin: AdminDep, state: StateDep,
                          db: DbDep) -> dict:
    await _svc(db, state).delete(admin_actor(request, admin), provider_id)
    return ok({"deleted": True})


@router.post("/{provider_id}/test", response_model=Envelope[ProviderTestResult],
             summary="Test the connection and list available models")
async def test_provider(provider_id: str, request: Request, admin: AdminDep, state: StateDep,
                        db: DbDep) -> dict:
    result = await _svc(db, state).test(admin_actor(request, admin), provider_id)
    return ok(ProviderTestResult(**result.__dict__).model_dump())
