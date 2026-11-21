async def test_health(client):
    r = await client.get("/health")
    assert r.status_code == 200 and r.json() == {"status": "ok"}
    assert r.headers["X-Request-ID"].startswith("req_")
    assert r.headers["X-Content-Type-Options"] == "nosniff"


async def test_ready_checks_db_and_kv(client):
    r = await client.get("/health/ready")
    assert r.status_code == 200
    assert r.json()["checks"] == {"database": True, "redis": True}


async def test_request_id_is_propagated(client):
    r = await client.get("/health", headers={"X-Request-ID": "my-trace-12345"})
    assert r.headers["X-Request-ID"] == "my-trace-12345"


async def test_unknown_route_uses_error_envelope(client):
    r = await client.get("/api/v1/nope")
    body = r.json()
    assert r.status_code == 404 and body["success"] is False
    assert body["error"]["code"] == "NOT_FOUND" and body["request_id"]


async def test_openapi_documents_auth_and_routes(client):
    spec = (await client.get("/openapi.json")).json()
    paths = spec["paths"]
    for p in ["/api/v1/me", "/api/v1/admin/projects", "/api/v1/admin/projects/{project_id}/rotate-key",
              "/api/v1/admin/llm-providers", "/api/v1/admin/llm-providers/{provider_id}/test"]:
        assert p in paths
    assert not any(p.startswith("/admin") for p in paths)  # dashboard hidden from API docs
