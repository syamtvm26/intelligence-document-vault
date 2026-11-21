import httpx

from tests.integration.test_dashboard import csrf, login
from tests.integration.test_llm_providers import BASE, _create, mock_transport

OPENAI_MODELS = {"data": [{"id": "gpt-4o"}, {"id": "gpt-4o-mini"},
                          {"id": "text-embedding-3-small"}, {"id": "whisper-1"},
                          {"id": "tts-1"}]}


async def test_without_key_returns_offline_suggestions(admin_client):
    r = await admin_client.post(f"{BASE}/discover-models", json={"provider_type": "anthropic"})
    data = r.json()["data"]
    assert r.status_code == 200 and data["live"] is False and data["models"] == []
    assert data["suggested"] and "API key" in data["detail"]


async def test_live_lookup_filters_non_chat_models(admin_client, state):
    seen = []
    state.llm_transport = mock_transport(payload=OPENAI_MODELS, seen=seen)
    r = await admin_client.post(f"{BASE}/discover-models",
                                json={"provider_type": "openai", "api_key": "sk-typed-0000"})
    data = r.json()["data"]
    assert data["live"] and data["models"] == ["gpt-4o", "gpt-4o-mini"]
    assert seen[0].headers["authorization"] == "Bearer sk-typed-0000"
    assert "sk-typed" not in r.text


async def test_uses_saved_key_when_editing(admin_client, state):
    seen = []
    state.llm_transport = mock_transport(payload={"data": [{"id": "claude-x"}]}, seen=seen)
    pid = (await _create(admin_client)).json()["data"]["id"]
    r = await admin_client.post(f"{BASE}/discover-models",
                                json={"provider_type": "anthropic", "provider_id": pid})
    assert r.json()["data"]["models"] == ["claude-x"]
    assert seen[0].headers["x-api-key"] == "sk-ant-secret-1234"


async def test_failed_lookup_falls_back_to_suggestions(admin_client, state):
    state.llm_transport = mock_transport(status=401)
    data = (await admin_client.post(f"{BASE}/discover-models",
                                    json={"provider_type": "openai", "api_key": "bad"})).json()["data"]
    assert data["live"] is False and data["suggested"] and "Authentication" in data["detail"]


async def test_openai_compatible_needs_base_url(admin_client):
    data = (await admin_client.post(f"{BASE}/discover-models",
                                    json={"provider_type": "openai_compatible"})).json()["data"]
    assert "base URL" in data["detail"]


async def test_wrong_model_test_suggests_valid_ids(admin_client, state):
    state.llm_transport = mock_transport(payload=OPENAI_MODELS)
    pid = (await _create(admin_client, name="GPT", provider_type="openai", model="GPT-6")).json()
    res = (await admin_client.post(f"{BASE}/{pid['data']['id']}/test")).json()["data"]
    assert "not found" in res["detail"] and "gpt-4o" in res["detail"]
    assert "whisper-1" not in res["detail"]


async def test_dashboard_fetch_models_fragment(client, admin_user, state):
    state.llm_transport = httpx.MockTransport(lambda req: httpx.Response(200, json=OPENAI_MODELS))
    await login(client)
    page = await client.get("/admin/providers/new")
    assert 'list="model-options"' in page.text and "Fetch available models" in page.text
    token = csrf(page.text)
    r = await client.post("/admin/providers/models", headers={"X-CSRF-Token": token},
                          data={"csrf_token": token, "provider_type": "openai", "api_key": "sk-1"})
    assert r.status_code == 200
    assert 'data-model="gpt-4o-mini"' in r.text and "text-embedding" not in r.text
    assert 'id="model-options"' in r.text
