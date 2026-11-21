import httpx
from sqlalchemy import select

from app.infrastructure.db.models import LLMProviderConfig
from tests.conftest import create_project

BASE = "/api/v1/admin/llm-providers"


def mock_transport(status=200, payload=None, seen=None):
    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        return httpx.Response(status, json=payload if payload is not None else {})
    return httpx.MockTransport(handler)


async def _create(admin_client, **kw):
    body = {"name": "Claude main", "provider_type": "anthropic", "model": "claude-test-model",
            "api_key": "sk-ant-secret-1234", **kw}
    return await admin_client.post(BASE, json=body)


async def test_create_encrypts_key_and_never_returns_it(admin_client, db):
    r = await _create(admin_client)
    assert r.status_code == 201
    data = r.json()["data"]
    assert data["has_api_key"] and data["api_key_last4"] == "1234" and data["is_default"]
    assert "sk-ant-secret" not in r.text
    row = (await db.scalars(select(LLMProviderConfig))).one()
    assert "sk-ant-secret" not in row.api_key_encrypted
    listing = await admin_client.get(BASE)
    assert "sk-ant-secret" not in listing.text


async def test_validation_rules(admin_client):
    assert (await _create(admin_client, api_key=None)).status_code == 422          # key required
    r = await admin_client.post(BASE, json={"name": "Local", "provider_type": "openai_compatible",
                                            "model": "m"})
    assert r.status_code == 422                                                   # base_url required
    r = await _create(admin_client, name="Bad URL", base_url="file:///etc/passwd")
    assert r.status_code == 422
    r = await _create(admin_client, name="Bad params", params={"evil": 1})
    assert r.status_code == 422
    r = await admin_client.post(BASE, json={"name": "Ollama", "provider_type": "ollama",
                                            "model": "llama3.1"})
    assert r.status_code == 201                                                   # no key needed


async def test_only_one_default(admin_client):
    a = (await _create(admin_client)).json()["data"]
    b = (await _create(admin_client, name="GPT", provider_type="openai", model="gpt-x",
                       is_default=True)).json()["data"]
    listing = {p["id"]: p for p in (await admin_client.get(BASE)).json()["data"]}
    assert listing[b["id"]]["is_default"] and not listing[a["id"]]["is_default"]


async def test_update_rotates_key_and_hides_it(admin_client):
    pid = (await _create(admin_client)).json()["data"]["id"]
    r = await admin_client.patch(f"{BASE}/{pid}", json={"api_key": "sk-new-9999", "model": "m2"})
    assert r.json()["data"]["api_key_last4"] == "9999" and r.json()["data"]["model"] == "m2"
    assert "sk-new" not in r.text


async def test_connection_test_success_and_model_check(admin_client, state):
    seen = []
    state.llm_transport = mock_transport(payload={"data": [{"id": "claude-test-model"}]}, seen=seen)
    pid = (await _create(admin_client)).json()["data"]["id"]
    r = await admin_client.post(f"{BASE}/{pid}/test")
    res = r.json()["data"]
    assert res["ok"] and res["detail"] == "Connected"
    assert seen[0].url.path == "/v1/models"
    assert seen[0].headers["x-api-key"] == "sk-ant-secret-1234"   # decrypted only for the call

    state.llm_transport = mock_transport(payload={"data": [{"id": "other"}]})
    res = (await admin_client.post(f"{BASE}/{pid}/test")).json()["data"]
    assert res["ok"] and "not listed" in res["detail"]


async def test_connection_test_failures(admin_client, state):
    pid = (await _create(admin_client)).json()["data"]["id"]
    state.llm_transport = mock_transport(status=401)
    res = (await admin_client.post(f"{BASE}/{pid}/test")).json()["data"]
    assert not res["ok"] and "Authentication" in res["detail"]

    def boom(request):
        raise httpx.ConnectError("down")
    state.llm_transport = httpx.MockTransport(boom)
    res = (await admin_client.post(f"{BASE}/{pid}/test")).json()["data"]
    assert not res["ok"] and "Connection failed" in res["detail"]
    detail = (await admin_client.get(f"{BASE}/{pid}")).json()["data"]
    assert detail["last_test_ok"] is False


async def test_gemini_and_ollama_adapters(admin_client, state):
    seen = []
    state.llm_transport = mock_transport(payload={"models": [{"name": "models/gemini-x"}]}, seen=seen)
    g = (await _create(admin_client, name="Gem", provider_type="gemini", model="gemini-x")).json()
    assert (await admin_client.post(f"{BASE}/{g['data']['id']}/test")).json()["data"]["detail"] == "Connected"
    assert seen[-1].url.path == "/v1beta/models"
    state.llm_transport = mock_transport(payload={"models": [{"name": "llama3.1:latest"}]}, seen=seen)
    o = (await admin_client.post(BASE, json={"name": "Local", "provider_type": "ollama",
                                             "model": "llama3.1",
                                             "base_url": "http://ollama:11434"})).json()
    assert (await admin_client.post(f"{BASE}/{o['data']['id']}/test")).json()["data"]["detail"] == "Connected"
    assert str(seen[-1].url) == "http://ollama:11434/api/tags"


async def test_project_can_pick_provider_and_delete_is_blocked_while_used(admin_client):
    pid = (await _create(admin_client)).json()["data"]["id"]
    proj = await create_project(admin_client, settings={"llm_provider_id": pid})
    assert proj["project"]["settings"]["llm_provider_id"] == pid
    assert (await admin_client.delete(f"{BASE}/{pid}")).status_code == 409
    await admin_client.patch(f"/api/v1/admin/projects/{proj['project']['id']}",
                             json={"settings": {"llm_provider_id": None}})
    assert (await admin_client.delete(f"{BASE}/{pid}")).status_code == 200


async def test_resolve_for_project_prefers_override(admin_client, state):
    from app.services.llm_providers import LLMProviderService

    a = (await _create(admin_client)).json()["data"]
    b = (await _create(admin_client, name="Other", provider_type="openai", model="m")).json()["data"]
    async with state.sessionmaker() as s:
        svc = LLMProviderService(s, state.settings, state.keys)
        assert (await svc.resolve_for_project({})).id == a["id"]
        assert (await svc.resolve_for_project({"llm_provider_id": b["id"]})).id == b["id"]
