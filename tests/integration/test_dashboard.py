import re

from tests.conftest import ADMIN_EMAIL, ADMIN_PASSWORD


def csrf(html: str) -> str:
    return re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)


async def login(client):
    r = await client.post("/admin/login", data={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD})
    assert r.status_code == 303
    return client


async def test_unauthenticated_redirects_to_login(client):
    r = await client.get("/admin/projects")
    assert r.status_code == 303 and r.headers["location"] == "/admin/login"
    assert (await client.get("/admin/login")).status_code == 200


async def test_bad_login_shows_error(client, admin_user):
    r = await client.post("/admin/login", data={"email": ADMIN_EMAIL, "password": "nope"})
    assert r.status_code == 401 and "Invalid email or password" in r.text


async def test_full_project_flow(client, admin_user):
    await login(client)
    page = await client.get("/admin")
    assert page.status_code == 200 and "Overview" in page.text
    token = csrf(page.text)

    r = await client.post("/admin/projects/new", data={"name": "Dash Project", "csrf_token": token})
    assert r.status_code == 200 and "shown only once" in r.text
    key = re.search(r'value="(dv_test_[^"]+)"', r.text).group(1)
    assert r.headers["cache-control"] == "no-store"

    pid = re.search(r'/admin/projects/(prj_[a-z0-9]+)', r.text).group(1)
    detail = await client.get(f"/admin/projects/{pid}")
    assert detail.status_code == 200 and key not in detail.text

    r = await client.post(f"/admin/projects/{pid}/settings", data={
        "csrf_token": token, "name": "Dash Project", "store_original": "on",
        "max_file_mb": "10", "max_pages": "20", "retention_days": "7",
        "classification_min_confidence": "0.8", "extraction_mode": "standard",
        "allowed_overrides": ["enable_ocr"]})
    assert r.status_code == 303
    api = await client.get("/api/v1/me", headers={"X-API-Key": key})
    s = api.json()["data"]["settings"]
    assert s["store_original"] is True and s["max_pages"] == 20 and s["enable_ocr"] is False

    r = await client.post(f"/admin/projects/{pid}/rotate", data={"csrf_token": token,
                                                                  "grace_hours": "0"})
    assert "New API key" in r.text
    assert (await client.get("/api/v1/me", headers={"X-API-Key": key})).status_code == 401


async def test_forms_require_csrf(client, admin_user):
    await login(client)
    r = await client.post("/admin/projects/new", data={"name": "x", "csrf_token": "bad"})
    assert r.status_code == 403


async def test_provider_pages_and_htmx_test(client, admin_user, state):
    import httpx
    state.llm_transport = httpx.MockTransport(
        lambda req: httpx.Response(200, json={"data": [{"id": "gpt-x"}]}))
    await login(client)
    token = csrf((await client.get("/admin/providers/new")).text)
    r = await client.post("/admin/providers/new", data={
        "csrf_token": token, "name": "OpenAI", "provider_type": "openai", "model": "gpt-x",
        "api_key": "sk-dashboard-5678", "temperature": "0.2", "is_default": "on"})
    assert r.status_code == 303
    listing = await client.get("/admin/providers")
    assert "OpenAI" in listing.text and "5678" in listing.text and "sk-dashboard" not in listing.text
    pid = re.search(r'/admin/providers/(llm_[a-z0-9]+)', listing.text).group(1)
    r = await client.post(f"/admin/providers/{pid}/test", headers={"X-CSRF-Token": token})
    assert r.status_code == 200 and "Connected" in r.text


async def test_account_and_audit_pages(client, admin_user):
    await login(client)
    assert (await client.get("/admin/account")).status_code == 200
    audit = await client.get("/admin/audit")
    assert audit.status_code == 200 and "admin.login" in audit.text
