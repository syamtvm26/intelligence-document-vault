# API documentation

The live, authoritative contract is the OpenAPI spec at `/openapi.json` (Swagger UI at `/docs`).
This page explains the conventions and gives examples.

## Conventions

- Base path `/api/v1`. JSON in and out.
- Success: `{"success": true, "data": …, "request_id": "req_…"}`
- Error: `{"success": false, "error": {"code": "INVALID_API_KEY", "message": "…", "details": …}, "request_id": "req_…"}`
- Every response has `X-Request-ID` (send your own, 8–64 chars `[A-Za-z0-9_.-]`, to correlate).
- Lists use cursor pagination: `?limit=50&cursor=<next_cursor>`.
- Status codes: 400 bad request · 401 unauthenticated · 403 forbidden/disabled · 404 not found
  (also for resources of another project) · 409 conflict · 422 validation · 429 rate limited
  (with `Retry-After`) · 502 provider error.

## Client authentication

```
X-API-Key: dv_live_<12-hex-prefix>_<secret>
```

Keys are shown once when a project is created or rotated. A key is a bearer credential: keep it
server-side, never in browsers or mobile apps.

### Optional HMAC signing

When a project has `require_hmac: true` (or whenever a client sends `X-Signature`), requests must
also carry:

| Header | Value |
| --- | --- |
| `X-Timestamp` | Unix seconds; must be within ±300 s (`DV_HMAC_MAX_SKEW_SECONDS`) |
| `X-Nonce` | 8–128 random characters, never reused (replays are rejected) |
| `X-Signature` | hex HMAC-SHA256 of the canonical string, keyed with the project's HMAC secret |

Canonical string (newline-separated): `METHOD`, `PATH?QUERY`, `X-Timestamp`, `X-Nonce`,
`hex(SHA256(raw body))`.

```python
import hashlib, hmac, time, uuid, httpx
def signed_get(url_path, key, secret, base="http://localhost:8000"):
    ts, nonce, body = str(int(time.time())), uuid.uuid4().hex, b""
    msg = "\n".join(["GET", url_path, ts, nonce, hashlib.sha256(body).hexdigest()])
    sig = hmac.new(secret.encode(), msg.encode(), hashlib.sha256).hexdigest()
    return httpx.get(base + url_path, headers={"X-API-Key": key, "X-Timestamp": ts,
                                               "X-Nonce": nonce, "X-Signature": sig})
```

## Admin authentication

`POST /api/v1/admin/auth/login` with `{"email", "password"}` sets an `HttpOnly` session cookie
and returns a `csrf_token`. Send it as `X-CSRF-Token` on every POST/PATCH/DELETE. Project API
keys are always rejected on admin routes.

## Endpoints (Phase 1)

| Method | Path | Auth | Purpose |
| --- | --- | --- | --- |
| GET | `/health` | none | Liveness |
| GET | `/health/ready` | none | Database + Redis readiness (503 if not ready) |
| GET | `/api/v1/me` | API key | Calling project and effective settings |
| GET | `/api/v1/config/defaults` | API key | Platform defaults, project settings, overridable fields |
| POST | `/api/v1/admin/auth/login` | none | Admin login |
| POST | `/api/v1/admin/auth/logout` | admin | End session |
| GET | `/api/v1/admin/auth/me` | admin | Current admin + CSRF token |
| POST | `/api/v1/admin/auth/change-password` | admin | Change password |
| POST | `/api/v1/admin/projects` | admin | Create project + first key (shown once) |
| GET | `/api/v1/admin/projects` | admin | List (paginated) |
| GET | `/api/v1/admin/projects/{id}` | admin | Detail incl. key metadata (never key values) |
| PATCH | `/api/v1/admin/projects/{id}` | admin | Name, description, settings, allowed overrides, status |
| POST | `/api/v1/admin/projects/{id}/rotate-key` | admin | New key; old keys valid for `grace_hours` |
| POST | `/api/v1/admin/projects/{id}/revoke-key` | admin | Revoke one (`key_id`) or all keys |
| GET | `/api/v1/admin/audit-logs` | admin | Audit trail (`?project_id=`) |
| GET/POST | `/api/v1/admin/llm-providers` | admin | List / add provider (API key write-only) |
| GET/PATCH/DELETE | `/api/v1/admin/llm-providers/{id}` | admin | Read / update / delete |
| POST | `/api/v1/admin/llm-providers/{id}/test` | admin | Test connection, list models |
| POST | `/api/v1/admin/llm-providers/discover-models` | admin | Models a provider offers for given credentials (nothing saved) |

## Examples

```bash
# Admin login, keep cookie and CSRF token
curl -c jar -X POST localhost:8000/api/v1/admin/auth/login \
  -H 'content-type: application/json' -d '{"email":"you@example.com","password":"…"}'

# Create a project (replace TOKEN with data.csrf_token from login)
curl -b jar -X POST localhost:8000/api/v1/admin/projects -H "X-CSRF-Token: TOKEN" \
  -H 'content-type: application/json' \
  -d '{"name":"HR Portal","settings":{"store_original":true},"allowed_overrides":["enable_ocr"]}'

# Add an LLM provider and test it
curl -b jar -X POST localhost:8000/api/v1/admin/llm-providers -H "X-CSRF-Token: TOKEN" \
  -H 'content-type: application/json' \
  -d '{"name":"Main","provider_type":"anthropic","model":"<model id>","api_key":"<key>","is_default":true}'
curl -b jar -X POST localhost:8000/api/v1/admin/llm-providers/<id>/test -H "X-CSRF-Token: TOKEN"
```

To find valid model IDs, call `discover-models` with `provider_type` and `api_key` (or
`provider_id` to reuse a saved key). It returns the chat-capable models the provider reports plus
offline `suggested` IDs. In the dashboard this is the **Fetch available models** button.

Provider types: `anthropic`, `openai`, `gemini`, `ollama`, `openai_compatible` (any server that
speaks the OpenAI API, e.g. vLLM, LM Studio, Azure-compatible gateways; `base_url` required).

## Coming in later phases

Documents (`/documents/upload`, status, extraction), folders, and search endpoints as listed in
the project specification, all scoped to the calling project.
