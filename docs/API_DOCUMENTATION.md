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

## Documents (Phase 2)

| Method | Path | Purpose |
| --- | --- | --- |
| POST | `/api/v1/documents/upload` | Upload a PDF (multipart) |
| GET | `/api/v1/documents` | List the project's documents (`?status=&limit=&cursor=`) |
| GET | `/api/v1/documents/{id}` | Full result: validation, checks, pages, stages |
| GET | `/api/v1/documents/{id}/status` | Lightweight status for polling |
| GET | `/api/v1/documents/{id}/extraction` | Stored extraction result (404 `EXTRACTION_NOT_FOUND` if none) |
| DELETE | `/api/v1/documents/{id}` | Delete the document, pages and stored files |

All require `X-API-Key`. A document of another project returns 404.

### Upload form fields

| Field | Required | Notes |
| --- | --- | --- |
| `file` | yes | The PDF. Size limit = project `max_file_mb` (and `DV_MAX_UPLOAD_MB`) → 413 |
| `extraction_mode` | no | `standard`, `custom`, `both` (default: project). `custom` needs `extract_fields` |
| `extract_fields` | no | JSON array or comma list, e.g. `["account number","due date"]`  |
| `options` | no | JSON object of overrides the project allows, e.g. `{"enable_ocr": false}`; others → 403 `OVERRIDE_NOT_ALLOWED` |
| `processing` | no | `auto` (default: sync up to `DV_SYNC_MAX_MB`), `sync`, `async` |
| header `Idempotency-Key` | no | Repeat uploads with the same key return the original document (200) |

Responses: **201** processed now, **202** queued (poll `/status`), **200** idempotent replay.

```bash
curl -H "X-API-Key: $KEY" -H "Idempotency-Key: inv-2026-11-0042" \
  -F file=@bill.pdf -F extraction_mode=both -F 'extract_fields=["account number"]' \
  http://localhost:8000/api/v1/documents/upload
```

### Result shape (abridged)

```json
{
  "success": true,
  "data": {
    "document_id": "doc_01m8…",
    "processing_status": "completed",
    "validation": {
      "is_valid": true, "is_readable": true, "readability": "readable", "code": "OK",
      "ocr_used": true, "page_count": 2, "quality_score": 0.92,
      "checks": [{"name": "pdf_signature", "passed": true, "detail": "%PDF- header found"}],
      "warnings": []
    },
    "pages": [{"page": 1, "method": "text_layer", "text_chars": 264, "readable": true},
              {"page": 2, "method": "ocr", "ocr_confidence": 0.96, "readable": true}],
    "document_type": "utility_bill",
    "classification": {"status": "completed", "category": "utility_bill", "subtype": "electricity",
                       "confidence": 0.93, "alternatives": [{"category": "invoice", "confidence": 0.2}],
                       "review_required": false, "provider": "Claude", "model": "claude-opus-5-5"},
    "extracted_data": {
      "status": "completed", "mode": "both", "review_required": false, "stored": true,
      "schema": {"category": "utility_bill", "version": 1, "status": "approved"},
      "standard": {
        "due_date": {"value": "2026-11-20", "raw": "November 20, 2026", "status": "found",
                     "confidence": 0.94, "page": 1, "evidence": "Due date: November 20, 2026",
                     "type": "date", "normalized": true, "warnings": []},
        "amount_due": {"value": 125.5, "currency": "CAD", "raw": "125.50 CAD", "status": "found", "…": "…"},
        "service_address": {"value": null, "status": "not_found", "confidence": 0.0, "…": "…"}
      },
      "custom": {"account number": {"value": "4410-2231", "…": "…"}},
      "warnings": [], "tokens": {"input": 1800, "output": 420}
    },
    "stored": {"original": false, "text": false},
    "stages": [{"stage": "validation", "status": "passed", "duration_ms": 4},
               {"stage": "text_extraction", "status": "passed", "duration_ms": 1155}]
  }
}
```

`processing_status` is about the pipeline (`received`, `processing`, `completed`, `failed`);
`validation.readability` is about the file:

| readability | code | Meaning |
| --- | --- | --- |
| `readable` | `OK` | All content pages readable (text layer or OCR) |
| `partially_readable` | `OK` | Some content pages readable; see `pages[].note` |
| `ocr_required` | `OCR_REQUIRED` | Scanned, but OCR is disabled or unavailable. Valid, not an error |
| `unreadable` | `UNREADABLE_DOCUMENT` / `EMPTY_DOCUMENT` | No readable text, or all pages blank |
| `invalid` | `INVALID_PDF`, `CORRUPTED_PDF`, `PASSWORD_PROTECTED_PDF`, `PAGE_LIMIT_EXCEEDED`, `EMPTY_DOCUMENT`, `FILE_SIZE_EXCEEDED` | Failed validation |

`classification.status` / `extracted_data.status` are `completed`, `skipped` (e.g.
`LLM_NOT_CONFIGURED`, `NOT_READABLE`, `NO_FIELDS`, disabled) or `failed` (`LLM_TIMEOUT`,
`LLM_AUTH_FAILED`, `LLM_RATE_LIMITED`, `LLM_PROVIDER_ERROR`, `LLM_REFUSED`, `LLM_BAD_OUTPUT`).
An LLM failure never changes `processing_status`; validation and OCR results are still returned.
`category` is `unknown` below the project's confidence threshold. Always check
`review_required` before trusting values automatically. Folders and search arrive in Phases 4–5.

## Extraction schemas (admin, Phase 3)

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/api/v1/admin/schemas` | List versions (`?status=proposed|approved|inactive&category=`) |
| POST | `/api/v1/admin/schemas` | Create a schema / new version (`category, label, description, fields[], approve`) |
| GET | `/api/v1/admin/schemas/{id}` | One version |
| POST | `/api/v1/admin/schemas/{id}/approve` | Make it the active version (the previous one becomes inactive) |
| POST | `/api/v1/admin/schemas/{id}/deactivate` | Stop using it |

Field types: `string, text, date, number, currency, email, phone, address, boolean, list`.
Names are snake_case; at most 40 fields.
