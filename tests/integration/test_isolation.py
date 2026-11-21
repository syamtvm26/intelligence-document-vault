"""Tenant boundary tests. Phase 1 has no tenant documents yet, so these cover the credential
boundary; Phase 2+ extends this file to documents, folders and search."""

from tests.conftest import create_project


async def test_each_key_resolves_only_its_own_project(admin_client, client):
    a = await create_project(admin_client, "Tenant A")
    b = await create_project(admin_client, "Tenant B")
    ra = await client.get("/api/v1/me", headers={"X-API-Key": a["credentials"]["api_key"]})
    rb = await client.get("/api/v1/me", headers={"X-API-Key": b["credentials"]["api_key"]})
    assert ra.json()["data"]["project_id"] == a["project"]["id"]
    assert rb.json()["data"]["project_id"] == b["project"]["id"]


async def test_revoking_one_project_does_not_affect_another(admin_client, client):
    a = await create_project(admin_client, "Tenant A")
    b = await create_project(admin_client, "Tenant B")
    await admin_client.post(f"/api/v1/admin/projects/{a['project']['id']}/revoke-key")
    assert (await client.get("/api/v1/me", headers={"X-API-Key": a["credentials"]["api_key"]})
            ).status_code == 401
    assert (await client.get("/api/v1/me", headers={"X-API-Key": b["credentials"]["api_key"]})
            ).status_code == 200


async def test_cannot_revoke_another_projects_key_by_id(admin_client):
    a = await create_project(admin_client, "Tenant A")
    b = await create_project(admin_client, "Tenant B")
    r = await admin_client.post(f"/api/v1/admin/projects/{a['project']['id']}/revoke-key",
                                json={"key_id": b["credentials"]["key_id"]})
    assert r.status_code == 404


async def test_project_key_cannot_use_admin_api(admin_client, client):
    key = (await create_project(admin_client))["credentials"]["api_key"]
    client.cookies.clear()
    for method, path in [("GET", "/api/v1/admin/projects"), ("POST", "/api/v1/admin/projects"),
                         ("GET", "/api/v1/admin/llm-providers")]:
        r = await client.request(method, path, headers={"X-API-Key": key}, json={"name": "x"})
        assert r.status_code in (401, 403)


async def test_key_plus_admin_cookie_still_denied(admin_client):
    key = (await create_project(admin_client))["credentials"]["api_key"]
    r = await admin_client.get("/api/v1/admin/projects", headers={"X-API-Key": key})
    assert r.status_code == 403


async def test_key_for_one_project_is_not_accepted_with_altered_prefix(admin_client, client):
    a = await create_project(admin_client, "Tenant A")
    b = await create_project(admin_client, "Tenant B")
    ka, kb = a["credentials"]["api_key"], b["credentials"]["api_key"]
    forged = "_".join(kb.split("_")[:3] + [ka.split("_", 3)[3]])  # B's prefix + A's secret
    assert (await client.get("/api/v1/me", headers={"X-API-Key": forged})).status_code == 401


# ---------- documents (Phase 2) ----------
from tests.conftest import upload  # noqa: E402
from tests.fixtures import pdfs  # noqa: E402


async def test_documents_are_invisible_to_other_projects(admin_client, client):
    a = (await create_project(admin_client, "Tenant A"))["credentials"]["api_key"]
    b = (await create_project(admin_client, "Tenant B"))["credentials"]["api_key"]
    doc_id = (await upload(client, a, pdfs.text_pdf(1))).json()["data"]["document_id"]
    for method, path in [("GET", f"/api/v1/documents/{doc_id}"),
                         ("GET", f"/api/v1/documents/{doc_id}/status"),
                         ("DELETE", f"/api/v1/documents/{doc_id}")]:
        r = await client.request(method, path, headers={"X-API-Key": b})
        assert r.status_code == 404, (method, path)
    listing = (await client.get("/api/v1/documents", headers={"X-API-Key": b})).json()["data"]
    assert listing["items"] == []
    assert (await client.get(f"/api/v1/documents/{doc_id}",
                             headers={"X-API-Key": a})).status_code == 200


async def test_idempotency_keys_are_per_project(admin_client, client):
    a = (await create_project(admin_client, "Tenant A"))["credentials"]["api_key"]
    b = (await create_project(admin_client, "Tenant B"))["credentials"]["api_key"]
    h = {"Idempotency-Key": "same-key"}
    da = (await upload(client, a, pdfs.text_pdf(1), headers=h)).json()["data"]["document_id"]
    db_ = (await upload(client, b, pdfs.text_pdf(1), headers=h)).json()["data"]["document_id"]
    assert da != db_
