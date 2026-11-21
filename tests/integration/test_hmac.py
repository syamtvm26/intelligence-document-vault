import time
import uuid

from app.core.security import compute_signature
from tests.conftest import create_project


def signed_headers(key, secret, method="GET", path="/api/v1/me", body=b"", ts=None, nonce=None):
    ts = str(ts or int(time.time()))
    nonce = nonce or uuid.uuid4().hex
    return {"X-API-Key": key, "X-Timestamp": ts, "X-Nonce": nonce,
            "X-Signature": compute_signature(secret, method, path, ts, nonce, body)}


async def _hmac_project(admin_client):
    data = await create_project(admin_client, settings={"require_hmac": True})
    return data["credentials"]["api_key"], data["credentials"]["hmac_secret"]


async def test_required_hmac_rejects_unsigned(admin_client, client):
    key, _ = await _hmac_project(admin_client)
    r = await client.get("/api/v1/me", headers={"X-API-Key": key})
    assert r.status_code == 401 and r.json()["error"]["code"] == "SIGNATURE_REQUIRED"


async def test_valid_signature_accepted(admin_client, client):
    key, secret = await _hmac_project(admin_client)
    r = await client.get("/api/v1/me", headers=signed_headers(key, secret))
    assert r.status_code == 200


async def test_replayed_nonce_rejected(admin_client, client):
    key, secret = await _hmac_project(admin_client)
    h = signed_headers(key, secret)
    assert (await client.get("/api/v1/me", headers=h)).status_code == 200
    r = await client.get("/api/v1/me", headers=h)
    assert r.status_code == 401 and r.json()["error"]["code"] == "REPLAYED_REQUEST"


async def test_old_timestamp_and_bad_signature_rejected(admin_client, client):
    key, secret = await _hmac_project(admin_client)
    r = await client.get("/api/v1/me", headers=signed_headers(key, secret, ts=int(time.time()) - 3600))
    assert r.json()["error"]["code"] == "SIGNATURE_EXPIRED"
    r = await client.get("/api/v1/me", headers=signed_headers(key, "wrong-secret"))
    assert r.json()["error"]["code"] == "INVALID_SIGNATURE"
    r = await client.get("/api/v1/me", headers=signed_headers(key, secret, path="/api/v1/other"))
    assert r.json()["error"]["code"] == "INVALID_SIGNATURE"


async def test_optional_signature_verified_when_sent(admin_client, client):
    data = await create_project(admin_client)
    key = data["credentials"]["api_key"]
    assert (await client.get("/api/v1/me", headers={"X-API-Key": key})).status_code == 200
    r = await client.get("/api/v1/me", headers=signed_headers(key, "not-the-secret"))
    assert r.status_code == 401
