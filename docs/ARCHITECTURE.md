# Architecture

Document Vault is one deployable FastAPI application plus a background worker, organised in
clean-architecture layers. Dependencies point inward: the domain knows nothing about FastAPI,
SQLAlchemy or any provider SDK.

```
          ┌──────────────┐   ┌──────────────────┐
clients → │  API (/api)  │   │ Dashboard (/admin)│ ← admins
          └──────┬───────┘   └────────┬─────────┘
                 │   application services (use cases)
                 ▼                    ▼
          ┌──────────────────────────────────────┐
          │ services/  agents/ (Phase 3)          │
          └──────────────┬───────────────────────┘
                         │ ports (domain/ports.py)
          ┌──────────────▼───────────────────────┐
          │ infrastructure: db, crypto, LLM/OCR   │
          │ adapters, storage (S3), vector (Qdrant)│
          └───────────────────────────────────────┘
   PostgreSQL · Redis (sessions, rate limits, nonces, ARQ queue) · MinIO · Qdrant
```

## Code layout

| Path | Layer | Responsibility |
| --- | --- | --- |
| `app/main.py` | wiring | App factory, middleware, error handlers, routers |
| `app/core/` | cross-cutting | Settings, logging, errors, security primitives, KV store, rate limiting |
| `app/api/` | interface | Thin route handlers, schemas, auth dependencies |
| `app/dashboard/` | interface | Server-rendered admin UI (Jinja2 + HTMX + Bootstrap, vendored) |
| `app/domain/` | domain | Enums, project settings rules, provider interfaces |
| `app/services/` | application | Use cases: admin auth, projects + keys, LLM providers, audit |
| `app/agents/` | application | Orchestrator, classifier, extractor (Phase 3) |
| `app/infrastructure/` | infrastructure | SQLAlchemy models + repositories, crypto, provider adapters |
| `app/workers/` | runtime | ARQ worker (processing tasks from Phase 2) |
| `migrations/` | infrastructure | Alembic migrations |

## Key decisions

| Decision | Reason | Trade-off |
| --- | --- | --- |
| Modular monolith + worker | One image and codebase; easy to test and deploy | Scale API and worker separately rather than per component |
| ARQ (async) instead of Celery | Async-native, light, Redis-only | Fewer routing features; swappable later |
| Server-rendered admin | All Python, no frontend build, strong CSRF/session story | Less client-side interactivity |
| Front-end assets vendored | Dashboard works offline/air-gapped; strict CSP (`'self'` only) | Assets updated manually |
| Admin routes under `/api/v1/admin/*` | Makes the trust boundary visible in the URL | Differs from the spec's `/api/v1/projects` |
| Prefixed time-sortable IDs (`prj_…`) | Readable, unguessable, cursor-friendly | Not UUID type in the DB (stored as text) |
| JSONB project settings validated by Pydantic | Flexible, versionable settings | Validation lives in code, not DB constraints |
| KV abstraction (Redis / memory) | Fast tests without Redis | Memory mode refused in production |
| LLM providers stored in DB, chosen in the UI | Admins switch models without redeploying | Provider keys must be encrypted (done) |

## Request lifecycle (Phase 1)

1. `RequestContextMiddleware` assigns `X-Request-ID`, adds security headers.
2. For client routes, `get_project_context` rate-limits by key prefix, authenticates the key
   (hash compare), checks project status, verifies the HMAC signature if required or sent,
   increments usage, and yields a `ProjectContext`.
3. For admin routes, `get_admin_session` rejects any `X-API-Key`, loads the Redis session from
   the signed cookie and checks the CSRF header on unsafe methods.
4. Handlers call services; services write audit entries in the same transaction.
5. Errors become `{success: false, error: {code, message}}` with the request ID.
