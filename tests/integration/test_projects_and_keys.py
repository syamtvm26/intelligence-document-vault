from datetime import timedelta

from sqlalchemy import select

from app.infrastructure.db.base import utcnow
from app.infrastructure.db.models import ApiKey, AuditLog
from tests.conftest import create_project


async def test_create_project_returns_key_once_and_stores_only_hash(admin_client, db):
    data = await create_project(admin_client, "Acme HR")
    key = data["credentials"]["api_key"]
    assert key.startswith("dv_test_") and data["credentials"]["hmac_secret"]
    assert data["project"]["settings"]["store_original"] is False   # safe default

    detail = (await admin_client.get(f"/api/v1/admin/projects/{data['project']['id']}")).json()
    assert key not in str(detail)
    rows = (await db.scalars(select(ApiKey))).all()
    assert len(rows) == 1 and key not in rows[0].key_hash
    assert data["credentials"]["hmac_secret"] not in (rows[0].hmac_secret_encrypted or "")


async def test_key_authenticates_client(admin_client, client):
    data = await create_project(admin_client, "Acme HR")
    r = await client.get("/api/v1/me", headers={"X-API-Key": data["credentials"]["api_key"]})
    assert r.status_code == 200
    assert r.json()["data"]["project_id"] == data["project"]["id"]


async def test_missing_or_bad_key_is_401(client):
    for headers in ({}, {"X-API-Key": "garbage"},
                    {"X-API-Key": "dv_test_000000000000_notarealsecretvalue"}):
        r = await client.get("/api/v1/me", headers=headers)
        assert r.status_code == 401 and r.json()["error"]["code"] == "INVALID_API_KEY"


async def test_duplicate_slug_conflict(admin_client):
    await create_project(admin_client, "Acme HR")
    r = await admin_client.post("/api/v1/admin/projects", json={"name": "Acme  HR"})
    assert r.status_code == 409


async def test_list_and_paginate(admin_client):
    for i in range(3):
        await create_project(admin_client, f"Project {i}")
    page1 = (await admin_client.get("/api/v1/admin/projects?limit=2")).json()["data"]
    assert len(page1["items"]) == 2 and page1["next_cursor"]
    page2 = (await admin_client.get(
        f"/api/v1/admin/projects?limit=2&cursor={page1['next_cursor']}")).json()["data"]
    assert len(page2["items"]) == 1 and page2["next_cursor"] is None


async def test_update_settings_validated(admin_client):
    pid = (await create_project(admin_client))["project"]["id"]
    r = await admin_client.patch(f"/api/v1/admin/projects/{pid}",
                                 json={"settings": {"store_original": True, "max_pages": 50},
                                       "allowed_overrides": ["enable_ocr"]})
    assert r.status_code == 200
    s = r.json()["data"]["settings"]
    assert s["store_original"] is True and s["max_pages"] == 50 and s["enable_ocr"] is True
    bad = await admin_client.patch(f"/api/v1/admin/projects/{pid}",
                                   json={"settings": {"max_pages": -1}})
    assert bad.status_code == 422
    bad = await admin_client.patch(f"/api/v1/admin/projects/{pid}",
                                   json={"allowed_overrides": ["require_hmac"]})
    assert bad.status_code == 422
    bad = await admin_client.patch(f"/api/v1/admin/projects/{pid}",
                                   json={"settings": {"llm_provider_id": "llm_missing"}})
    assert bad.status_code == 422


async def test_rotation_keeps_old_key_during_grace(admin_client, client):
    data = await create_project(admin_client)
    pid, old = data["project"]["id"], data["credentials"]["api_key"]
    r = await admin_client.post(f"/api/v1/admin/projects/{pid}/rotate-key", json={"grace_hours": 24})
    new = r.json()["data"]["api_key"]
    assert new != old
    for k in (old, new):
        assert (await client.get("/api/v1/me", headers={"X-API-Key": k})).status_code == 200
    keys = (await admin_client.get(f"/api/v1/admin/projects/{pid}")).json()["data"]["api_keys"]
    assert sorted(k["status"] for k in keys) == ["active", "rotating"]


async def test_rotated_key_expires_after_grace(admin_client, client, db):
    data = await create_project(admin_client)
    pid, old = data["project"]["id"], data["credentials"]["api_key"]
    await admin_client.post(f"/api/v1/admin/projects/{pid}/rotate-key", json={"grace_hours": 1})
    key = (await db.scalars(select(ApiKey).where(ApiKey.status == "rotating"))).one()
    key.expires_at = utcnow() - timedelta(seconds=1)
    await db.commit()
    assert (await client.get("/api/v1/me", headers={"X-API-Key": old})).status_code == 401


async def test_rotation_without_grace_revokes_immediately(admin_client, client):
    data = await create_project(admin_client)
    pid, old = data["project"]["id"], data["credentials"]["api_key"]
    await admin_client.post(f"/api/v1/admin/projects/{pid}/rotate-key", json={"grace_hours": 0})
    assert (await client.get("/api/v1/me", headers={"X-API-Key": old})).status_code == 401


async def test_revoke_single_and_all(admin_client, client):
    data = await create_project(admin_client)
    pid, key = data["project"]["id"], data["credentials"]["api_key"]
    r = await admin_client.post(f"/api/v1/admin/projects/{pid}/revoke-key",
                                json={"key_id": data["credentials"]["key_id"]})
    assert r.json()["data"]["revoked"] == 1
    assert (await client.get("/api/v1/me", headers={"X-API-Key": key})).status_code == 401
    new = (await admin_client.post(f"/api/v1/admin/projects/{pid}/rotate-key")).json()["data"]
    r = await admin_client.post(f"/api/v1/admin/projects/{pid}/revoke-key")
    assert r.json()["data"]["revoked"] == 1
    assert (await client.get("/api/v1/me",
                             headers={"X-API-Key": new["api_key"]})).status_code == 401


async def test_disabled_project_is_403_and_revoked_is_permanent(admin_client, client):
    data = await create_project(admin_client)
    pid, key = data["project"]["id"], data["credentials"]["api_key"]
    await admin_client.patch(f"/api/v1/admin/projects/{pid}", json={"status": "disabled"})
    r = await client.get("/api/v1/me", headers={"X-API-Key": key})
    assert r.status_code == 403 and r.json()["error"]["code"] == "PROJECT_DISABLED"
    await admin_client.patch(f"/api/v1/admin/projects/{pid}", json={"status": "active"})
    assert (await client.get("/api/v1/me", headers={"X-API-Key": key})).status_code == 200
    await admin_client.patch(f"/api/v1/admin/projects/{pid}", json={"status": "revoked"})
    assert (await client.get("/api/v1/me", headers={"X-API-Key": key})).status_code == 401
    r = await admin_client.patch(f"/api/v1/admin/projects/{pid}", json={"status": "active"})
    assert r.status_code == 409
    assert (await admin_client.post(f"/api/v1/admin/projects/{pid}/rotate-key")).status_code == 409


async def test_actions_are_audited(admin_client, db):
    data = await create_project(admin_client)
    pid = data["project"]["id"]
    await admin_client.post(f"/api/v1/admin/projects/{pid}/rotate-key")
    actions = {a.action for a in (await db.scalars(select(AuditLog))).all()}
    assert {"admin.login", "project.created", "api_key.rotated"} <= actions
    logs = (await admin_client.get(f"/api/v1/admin/audit-logs?project_id={pid}")).json()["data"]
    assert logs and all(entry["project_id"] == pid for entry in logs)
    assert data["credentials"]["api_key"] not in str(logs)


async def test_config_defaults_endpoint(admin_client, client):
    data = await create_project(admin_client, allowed_overrides=["enable_ocr"])
    r = await client.get("/api/v1/config/defaults",
                         headers={"X-API-Key": data["credentials"]["api_key"]})
    body = r.json()["data"]
    assert body["allowed_overrides"] == ["enable_ocr"] and "store_original" in body["overridable_fields"]


async def test_usage_counter_increments(admin_client, client, db):
    from app.infrastructure.db.models import UsageCounter

    key = (await create_project(admin_client))["credentials"]["api_key"]
    for _ in range(3):
        await client.get("/api/v1/me", headers={"X-API-Key": key})
    row = (await db.scalars(select(UsageCounter))).one()
    assert row.api_calls == 3


async def test_api_rate_limit(state, admin_client, client):
    state.settings.rate_limit_api_per_minute = 2
    key = (await create_project(admin_client))["credentials"]["api_key"]
    codes = [(await client.get("/api/v1/me", headers={"X-API-Key": key})).status_code
             for _ in range(3)]
    assert codes == [200, 200, 429]
