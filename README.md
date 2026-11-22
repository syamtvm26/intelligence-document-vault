# Document Vault

Secure, multi-tenant document intelligence microservice built with FastAPI. Client
applications upload PDFs with a project API key; Document Vault validates them, extracts text
(with OCR), classifies the document, extracts structured fields with an admin-selected LLM,
and optionally stores and indexes the results.

**Status: Phases 1–3 of 7 complete.** Foundation (config, database, admin auth, projects,
API keys, LLM provider settings, dashboard, Docker), PDF upload, validation, text extraction,
OCR, readability results, background processing, an admin **Train document type** page, and LLM
classification, schema registry/discovery and field extraction with evidence and review flags. See
[docs/DEVELOPMENT_ROADMAP.md](docs/DEVELOPMENT_ROADMAP.md).

## Stack

FastAPI · PostgreSQL 16 · Redis 7 (sessions, rate limits, job queue via ARQ) · MinIO (S3) ·
Qdrant · Jinja2 + HTMX + Bootstrap admin dashboard · Alembic · pytest.

## Quick start (Docker)

```bash
cp .env.example .env
python -m app.cli generate-secrets      # paste the 3 values into .env
# (or, without a local Python: docker compose run --rm api python -m app.cli generate-secrets)
docker compose up -d --build
docker compose run --rm api python -m app.cli create-admin --email you@example.com
```

Open:

- Admin dashboard: http://localhost:8000/admin
- Swagger UI: http://localhost:8000/docs (ReDoc at `/redoc`)
- Health: http://localhost:8000/health and `/health/ready`

Then in the dashboard: add an LLM provider (LLM providers → Add provider → Test), create a
project, and copy its API key (shown once). Try a PDF in **Train document type** (and add useful fields to its document type), or via the API:

```bash
curl -H "X-API-Key: dv_test_..." http://localhost:8000/api/v1/me
curl -H "X-API-Key: dv_test_..." -F file=@bill.pdf http://localhost:8000/api/v1/documents/upload
```

Local development without Docker needs Tesseract for OCR (`brew install tesseract` on macOS,
`apt install tesseract-ocr` on Debian/Ubuntu). Without it, scanned pages report `OCR_REQUIRED`.

## Local development (without Docker)

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env    # set secrets; point DV_DATABASE_URL / DV_REDIS_URL at local services
alembic upgrade head
python -m app.cli create-admin --email you@example.com
uvicorn app.main:get_app --factory --reload
arq app.workers.worker.WorkerSettings     # background worker (optional in Phase 1)
```

## Tests

```bash
pytest                                   # SQLite in memory, all external calls mocked
pytest --cov                             # with coverage
DV_TEST_DATABASE_URL=postgresql+asyncpg://vault:vault@localhost:5432/vault_test pytest
ruff check .
```

Real-provider tests are marked `live_provider` and are skipped by default.

## Documentation

| Document | Contents |
| --- | --- |
| [ARCHITECTURE](docs/ARCHITECTURE.md) | Layers, components, decisions and trade-offs |
| [API_DOCUMENTATION](docs/API_DOCUMENTATION.md) | Auth model, envelope, endpoints, examples |
| [SECURITY](docs/SECURITY.md) | Threat model, controls, tenant isolation |
| [AGENT_WORKFLOW](docs/AGENT_WORKFLOW.md) | Processing pipeline and provider interfaces |
| [CONFIGURATION](docs/CONFIGURATION.md) | Every environment variable and project setting |
| [DATABASE_SCHEMA](docs/DATABASE_SCHEMA.md) | Tables, columns, relationships |
| [DEVELOPMENT_ROADMAP](docs/DEVELOPMENT_ROADMAP.md) | Phases, status, open decisions |

## Deployment notes

- Put a TLS-terminating reverse proxy (nginx, Caddy, a cloud load balancer) in front of `api`
  and set `DV_COOKIE_SECURE=true`, `DV_ENV=production`.
- Never commit `.env`. Back up `DV_MASTER_KEY` securely: without it, stored provider keys and
  HMAC secrets cannot be decrypted.
