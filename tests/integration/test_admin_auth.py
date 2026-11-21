from tests.conftest import ADMIN_EMAIL, ADMIN_PASSWORD


async def test_login_sets_httponly_cookie(client, admin_user):
    r = await client.post("/api/v1/admin/auth/login",
                          json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD})
    assert r.status_code == 200
    cookie = r.headers["set-cookie"]
    assert "dv_admin=" in cookie and "HttpOnly" in cookie and "samesite=lax" in cookie.lower()
    assert r.json()["data"]["csrf_token"]


async def test_wrong_password_is_generic_401(client, admin_user):
    for email in (ADMIN_EMAIL, "nobody@example.com"):
        r = await client.post("/api/v1/admin/auth/login", json={"email": email, "password": "x"})
        assert r.status_code == 401
        assert r.json()["error"]["message"] == "Invalid email or password"


async def test_lockout_after_repeated_failures(client, admin_user, state):
    for _ in range(state.settings.login_max_failures):
        await client.post("/api/v1/admin/auth/login", json={"email": ADMIN_EMAIL, "password": "x"})
    r = await client.post("/api/v1/admin/auth/login",
                          json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD})
    assert r.status_code == 401 and r.json()["error"]["code"] == "ACCOUNT_LOCKED"


async def test_admin_routes_require_session(client):
    r = await client.get("/api/v1/admin/projects")
    assert r.status_code == 401 and r.json()["error"]["code"] == "ADMIN_LOGIN_REQUIRED"


async def test_unsafe_admin_request_requires_csrf(admin_client):
    token = admin_client.headers.pop("X-CSRF-Token")
    r = await admin_client.post("/api/v1/admin/projects", json={"name": "No CSRF"})
    assert r.status_code == 403 and r.json()["error"]["code"] == "CSRF_FAILED"
    admin_client.headers["X-CSRF-Token"] = "wrong"
    assert (await admin_client.post("/api/v1/admin/projects", json={"name": "x2"})).status_code == 403
    admin_client.headers["X-CSRF-Token"] = token
    assert (await admin_client.post("/api/v1/admin/projects", json={"name": "ok"})).status_code == 201


async def test_logout_invalidates_session(admin_client):
    assert (await admin_client.post("/api/v1/admin/auth/logout")).status_code == 200
    assert (await admin_client.get("/api/v1/admin/auth/me")).status_code == 401


async def test_change_password(admin_client):
    r = await admin_client.post("/api/v1/admin/auth/change-password",
                                json={"current_password": ADMIN_PASSWORD,
                                      "new_password": "An0therStrongPassword"})
    assert r.status_code == 200
    r = await admin_client.post("/api/v1/admin/auth/change-password",
                                json={"current_password": "wrong-one-123A",
                                      "new_password": "An0therStrongPassword"})
    assert r.status_code == 401


async def test_tampered_cookie_rejected(client, admin_user):
    client.cookies.set("dv_admin", "forged.value")
    assert (await client.get("/api/v1/admin/auth/me")).status_code == 401
