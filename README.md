# Document Vault

**A secure, multi-tenant document intelligence service.** Client applications upload PDFs with a
project API key. Document Vault checks that each file is a safe, readable PDF, extracts its text
(with OCR for scanned pages), works out what kind of document it is, and pulls out structured
fields using whichever LLM an administrator has configured. Results, originals and searchable
passages are stored encrypted, per project, under that project's own rules.

![Python](https://img.shields.io/badge/python-3.12-blue)
![FastAPI](https://img.shields.io/badge/FastAPI-async-009688)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-16-336791)
![Docker](https://img.shields.io/badge/deploy-Docker%20Compose-2496ED)
![Status](https://img.shields.io/badge/release-1.0.0-success)
![Tests](https://img.shields.io/badge/tests-292%20passing-success)
![Coverage](https://img.shields.io/badge/coverage-93%25-success)

![Admin dashboard overview](docs/screenshots/dashboard-overview.png)

---

## Contents

- [Why it exists](#why-it-exists)
- [Features](#features)
- [Architecture](#architecture)
- [Processing pipeline](#processing-pipeline)
- [Tech stack](#tech-stack)
- [Quick start](#quick-start)
- [Configuration](#configuration)
- [API overview](#api-overview)
- [Admin dashboard](#admin-dashboard)
- [Testing](#testing)
- [Deployment](#deployment)
- [Security](#security)
- [Project status](#project-status)
- [Documentation](#documentation)
- [License](#license)

## Why it exists

Many applications need the same thing from a PDF: *"Is this file usable, what is it, and what
does it say?"* Building that once per app means repeating file validation, OCR, prompt design,
encryption and storage rules each time. Document Vault does it once, as a service that many
applications share, while keeping each application's data strictly isolated from the others.

## Features

**Document processing**
- PDF validation: signature, end marker, parser check, encryption, size and page limits, and
  detection of active content (JavaScript, launch actions, embedded files).
- Text extraction from the text layer, with automatic per-page OCR (Tesseract) when a page is
  scanned or its text is poor. Each page gets a quality score, and the document gets a
  readability result: `readable`, `partially_readable`, `ocr_required` or `unreadable`.
- LLM classification with confidence scores and alternatives. Unknown document types are
  flagged for review instead of being forced into a wrong category.
- Field extraction in three modes: the document type's standard schema, the client's own
  custom fields, or both. Every value carries its confidence, page number, an evidence quote,
  the value as written and a normalized value (dates, currency, email and similar).
- Deterministic checks on every extraction, such as types, required fields, and whether the
  evidence quote really appears in the document, which raise review flags automatically.
- Small files are processed in the request. Large files go to a background worker, and the
  client polls their status.

**Multi-tenancy and access**
- Projects, each with its own API keys (shown once and stored only as peppered hashes), key
  rotation with a grace period, revocation, and optional HMAC request signing with replay
  protection.
- Per-project settings: OCR, which LLM provider to use, the extraction mode, what to keep
  (original, text, results), the storage backend, retention, vector indexing and the
  classification threshold.
- Strict tenant isolation: the project always comes from the key, never from the request
  body. A document that belongs to another project returns 404.

**Storage and encryption**
- Envelope encryption. Each project has its own data key, wrapped by a master key. Rotating
  keys does not require re-encrypting files, and deleting a project crypto-shreds its data.
- Pluggable storage: a local volume or any S3-compatible service (AWS S3, MinIO). The backend
  is recorded per document, so changing the default never orphans existing files.
- Folders, retention dates and a single deletion path that removes files, text, vectors and
  rows together, while keeping the audit trail.

**Search and retrieval**
- Optional per-project vector indexing in Qdrant, with semantic search across a project or
  within one document.
- Passage text stays encrypted in PostgreSQL. Qdrant holds only ids and metadata, and every
  search hit is re-checked against the database before it is returned.
- Authenticated download of kept originals and extracted text.

**Configurable LLMs**
- Anthropic, OpenAI, Gemini, Ollama and any OpenAI-compatible server, configured in the
  dashboard with no redeploy. Provider keys are stored encrypted.
- Model discovery that lists the models an account can actually use, plus a connection test.
- Separate providers for embeddings (OpenAI, Gemini, Ollama, OpenAI-compatible).

**Administration and operations**
- Server-rendered admin dashboard covering projects, keys, LLM providers, document types and
  schemas, a **Train document type** page, a documents browser with a review queue,
  re-processing, analytics, a filterable and exportable audit log, system status, and admin
  users with a read-only `viewer` role.
- AI-proposed schemas need an administrator's approval before they are used.
- Health and readiness probes, an optional token-protected Prometheus `/metrics` endpoint, and
  a worker heartbeat.

## Architecture

Document Vault is a modular monolith: one FastAPI application plus one background worker, built
from the same image and organised in clean-architecture layers. Dependencies point inward, so
the domain layer knows nothing about FastAPI, SQLAlchemy or any provider SDK, and every external
system sits behind a port.

```mermaid
flowchart TB
    clients["Client applications<br/>(X-API-Key, optional HMAC)"] --> api
    admins["Administrators"] --> dash

    subgraph app["Document Vault (one image)"]
        api["REST API<br/>/api/v1"]
        dash["Admin dashboard<br/>/admin (Jinja2 + HTMX)"]
        services["Application services and agents<br/>validation · OCR · classification · extraction · storage · indexing"]
        ports["Ports (domain interfaces)<br/>LLMProvider · EmbeddingProvider · OCRProvider · ObjectStorage · VectorStore · KeyProvider"]
        worker["ARQ worker<br/>large files · retention purge · heartbeat"]
        api --> services
        dash --> services
        worker --> services
        services --> ports
    end

    ports --> pg[("PostgreSQL<br/>metadata, encrypted results")]
    ports --> redis[("Redis<br/>sessions, rate limits, nonces, job queue")]
    ports --> s3[("Local volume or S3 / MinIO<br/>encrypted files")]
    ports --> qdrant[("Qdrant<br/>vectors (optional)")]
    ports --> llm["LLM and embedding providers"]
```

| Path | Layer | Responsibility |
| --- | --- | --- |
| `app/main.py` | wiring | App factory, middleware, error handlers, routers |
| `app/core/` | cross-cutting | Settings, logging, errors, security primitives, rate limiting |
| `app/api/` | interface | Thin route handlers, request and response schemas, auth dependencies |
| `app/dashboard/` | interface | Server-rendered admin UI with vendored assets and a strict CSP |
| `app/domain/` | domain | Enums, project settings rules, provider interfaces (ports) |
| `app/services/` | application | Use cases: projects and keys, processing, folders, encryption, lifecycle, indexing, analytics |
| `app/agents/` | application | Orchestrator, classifier and extractor |
| `app/infrastructure/` | infrastructure | SQLAlchemy models and repositories, crypto, LLM, OCR, storage and vector adapters |
| `app/workers/` | runtime | ARQ worker for background processing and scheduled jobs |
| `migrations/` | infrastructure | Alembic migrations |

The design decisions and their trade-offs are recorded in
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Processing pipeline

| # | Stage | Kind |
| --- | --- | --- |
| 1 | Upload, authentication and project settings | deterministic |
| 2 | PDF validation | deterministic |
| 3 | Text extraction, OCR and readability score | deterministic |
| 4 | Classification | LLM |
| 5 | Schema selection or discovery | deterministic + LLM |
| 6 | Field extraction (standard, custom or both) | LLM |
| 7 | Extraction validation (types, required fields, evidence) | deterministic |
| 8 | Encrypted storage, according to the project's settings | deterministic |
| 9 | Vector indexing (optional) | embeddings |
| 10 | Response and status | deterministic |

A failure in an optional stage, such as indexing, never invalidates a successful extraction.
Details are in [docs/AGENT_WORKFLOW.md](docs/AGENT_WORKFLOW.md).

![Document detail with extracted fields, evidence and review flags](docs/screenshots/document-detail.png)

## Tech stack

| Area | Technology |
| --- | --- |
| Language and framework | Python 3.12, FastAPI, Pydantic v2 |
| Data | PostgreSQL 16, SQLAlchemy 2 (async), Alembic |
| Queue, cache and sessions | Redis 7, ARQ |
| PDF and OCR | pypdf, pypdfium2, Tesseract |
| Object storage | Local volume, or S3 / MinIO |
| Vector search | Qdrant (REST over httpx) |
| LLMs | Anthropic, OpenAI, Gemini, Ollama, OpenAI-compatible |
| Admin UI | Jinja2, HTMX, Bootstrap (vendored, no build step) |
| Testing and quality | pytest, moto, Ruff, pip-audit, Bandit |
| Deployment | Docker, Docker Compose, Caddy (automatic TLS), GitHub Actions CI |

## Quick start

**Requirements:** Docker with Docker Compose. Python 3.12 is optional.

```bash
git clone https://github.com/<owner>/document-vault.git
cd document-vault

cp .env.example .env
docker compose run --rm api python -m app.cli generate-secrets   # paste the 3 values into .env
docker compose up -d --build
docker compose run --rm api python -m app.cli create-admin --email admin@example.com
```

Then open these pages. Port 8000 is published on `127.0.0.1` only.

| What | URL |
| --- | --- |
| Admin dashboard | http://localhost:8000/admin |
| Swagger UI | http://localhost:8000/docs (ReDoc at `/redoc`) |
| Health | http://localhost:8000/health and `/health/ready` |

In the dashboard, add an LLM provider (**LLM providers → Add provider → Test**), create a
project, and copy its API key, which is shown only once. Then try a document:

```bash
export KEY=dv_test_...
curl -H "X-API-Key: $KEY" http://localhost:8000/api/v1/me
curl -H "X-API-Key: $KEY" -F file=@invoice.pdf -F extraction_mode=both \
     http://localhost:8000/api/v1/documents/upload
```

To keep files in MinIO instead of the local volume, set `DV_STORAGE_BACKEND=s3` in `.env`, then:

```bash
docker compose --profile storage up -d
docker compose run --rm api python -m app.cli init-storage   # creates the bucket
```

### Local development without Docker

You need PostgreSQL, Redis and Tesseract running locally (`brew install tesseract` on macOS or
`apt install tesseract-ocr` on Debian and Ubuntu).

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env          # set secrets; point DV_DATABASE_URL and DV_REDIS_URL at local services
alembic upgrade head
python -m app.cli create-admin --email admin@example.com
uvicorn app.main:get_app --factory --reload
arq app.workers.worker.WorkerSettings      # in a second terminal
```

## Configuration

All settings are environment variables with the `DV_` prefix, read from `.env`.
[`.env.example`](.env.example) lists every one with a comment, and
[docs/CONFIGURATION.md](docs/CONFIGURATION.md) explains them along with the per-project settings.
The most important are:

| Variable | Purpose |
| --- | --- |
| `DV_MASTER_KEY` | Wraps every project's data key. **Back it up separately from the database.** |
| `DV_API_KEY_PEPPER` | Mixed into API-key hashes |
| `DV_SESSION_SECRET` | Signs admin session cookies |
| `DV_DATABASE_URL`, `DV_REDIS_URL` | Data stores |
| `DV_STORAGE_BACKEND` | `local` or `s3` |
| `DV_VECTOR_BACKEND` | `qdrant` or `none` |
| `DV_MAX_UPLOAD_MB`, `DV_MAX_PAGES`, `DV_SYNC_MAX_MB` | Upload limits and the size above which files go to the worker |
| `DV_ALLOWED_HOSTS`, `DV_EXPOSE_DOCS`, `DV_COOKIE_SECURE` | Production hardening |

Generate the three secrets with `python -m app.cli generate-secrets`. LLM providers are
configured in the dashboard rather than in environment variables.

## API overview

Every response uses one envelope: `{"success": true, "data": {...}, "request_id": "req_..."}`, or
`{"success": false, "error": {"code": "...", "message": "..."}, "request_id": "req_..."}` on errors.
Client routes authenticate with `X-API-Key`, and optionally with an HMAC signature
(`X-Timestamp`, `X-Nonce`, `X-Signature`). Admin routes live under `/api/v1/admin/*` and use an
admin session.

**Client API**

| Method | Path | Description |
| --- | --- | --- |
| `GET` | `/api/v1/me` | The calling project and its effective settings |
| `GET` | `/api/v1/config/defaults` | Platform defaults |
| `POST` | `/api/v1/documents/upload` | Upload a PDF to validate, OCR, classify and extract it |
| `GET` | `/api/v1/documents` | List documents, with cursor pagination and filters |
| `GET` | `/api/v1/documents/{id}` | Document details and results |
| `GET` | `/api/v1/documents/{id}/status` | Processing status, for large files |
| `GET` | `/api/v1/documents/{id}/extraction` | Extracted fields only |
| `GET` | `/api/v1/documents/{id}/file` | Download the original, if the project keeps it |
| `GET` | `/api/v1/documents/{id}/text` | Extracted text per page, if kept |
| `PATCH` / `DELETE` | `/api/v1/documents/{id}` | Move or rename, or delete everything about a document |
| `POST` / `DELETE` | `/api/v1/documents/{id}/reindex`, `/index` | Manage a document's vector index entry |
| `POST` | `/api/v1/search` | Semantic search across the project |
| `POST` | `/api/v1/documents/{id}/search` | Semantic search within one document |
| `GET` `POST` `PATCH` `DELETE` | `/api/v1/folders[/{id}]` | Folder management |

**Admin API** (`/api/v1/admin/...`): authentication, projects and keys (create, rotate,
revoke), data-key rotation, LLM providers (test and model discovery), schemas (approve and
deactivate), storage and retention, documents (review, re-process and re-index), analytics,
audit logs with export, system status and admin users.

The full reference, with request and response examples and an HMAC client snippet, is in
[docs/API_DOCUMENTATION.md](docs/API_DOCUMENTATION.md). Interactive docs are served at `/docs`.

## Admin dashboard

| Area | What it does |
| --- | --- |
| Overview | Key figures, uploads per day, recent failures and activity |
| Projects | Settings, API keys, HMAC, storage, retention, search index |
| Documents | Cross-project browser, review queue, re-processing, deletion |
| Document types and Train | Run sample PDFs through the full pipeline, refine fields, and keep the findings as type rules |
| LLM providers | Add, test and discover models for completion and embedding providers |
| Analytics | Volumes, success rates, readability, document types, monthly usage per project |
| Operations | Audit log (filter and CSV export), system status, admin users and roles |

![Training a new document type from a sample PDF: pick the fields to keep and save the type](docs/screenshots/train-document-type.png)

![Analytics page](docs/screenshots/analytics.png)

## Testing

```bash
pytest                 # in-memory SQLite; every external service is faked (S3 via moto)
pytest --cov           # with a coverage report
DV_TEST_DATABASE_URL=postgresql+asyncpg://vault:vault@localhost:5432/vault_test pytest
ruff check .
```

The suite has 292 unit and integration tests with 93% line coverage. They cover the API, the dashboard, HMAC signing,
encryption and key rotation, storage lifecycles, search, tenant isolation, failure handling and
hardening. Tests that call real providers are opt-in:

```bash
pytest -m live_provider                                          # real LLM provider
DV_TEST_QDRANT_URL=http://localhost:6333 pytest -m live_qdrant   # real Qdrant
```

[CI](.github/workflows/ci.yml) runs linting, the tests on SQLite and PostgreSQL, a live Qdrant
check, `pip-audit`, `bandit` and the Docker image build. A load-test script is included for
staging environments:

```bash
python scripts/load_test.py --base-url http://localhost:8000 --api-key dv_test_... \
    --uploads 50 --reads 500 --concurrency 10
```

## Deployment

On a host with a public DNS name and ports 80 and 443 open:

```bash
cp .env.example .env && python -m app.cli generate-secrets >> .env   # then edit .env
export DV_DOMAIN=vault.example.com
docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d --build
docker compose run --rm api python -m app.cli create-admin --email admin@example.com
```

Caddy obtains and renews the TLS certificate and is the only published service. To use your own
proxy or load balancer instead, keep `docker-compose.yml` and set `DV_BIND_ADDRESS` and
`DV_FORWARDED_ALLOW_IPS`.

**Production checklist**

- [ ] `DV_ENV=production`, `DV_BASE_URL=https://<domain>`, `DV_COOKIE_SECURE=true` and
      `DV_DEBUG=false`. Startup refuses unsafe combinations.
- [ ] `DV_ALLOWED_HOSTS=<domain>`, and `DV_EXPOSE_DOCS=false` unless clients need `/docs`.
- [ ] Fresh secrets, with `DV_MASTER_KEY` backed up **separately** from the database backups,
      and strong Postgres and MinIO passwords.
- [ ] The worker is running. **Dashboard → System** shows its heartbeat.
- [ ] Backups of Postgres, the document volume or bucket, and Qdrant (or plan to rebuild
      indexes).
- [ ] Monitoring on `/health/ready`, plus `/metrics` with `DV_METRICS_TOKEN` if you want it.
- [ ] At least two superadmins, and read-only staff on the `viewer` role.
- [ ] Outbound traffic restricted at the network layer if that matters to you, since admins
      can point providers at any URL.

## Security

Security is a core feature, not an add-on. In summary:

- **Authentication:** API keys are hashed with a pepper and compared in constant time. HMAC
  signing is available with timestamp and nonce replay protection. Admin sessions are
  server-side, with CSRF protection, login rate limits and lockout.
- **Encryption:** AES-GCM envelope encryption with a data key per project for files, text,
  extraction results and search passages. Provider keys and HMAC secrets are encrypted with
  the master key. Master-key rotation is supported (`python -m app.cli rotate-master-key`).
- **Isolation:** every query is scoped to the caller's project, and isolation tests try to
  cross project boundaries through every route.
- **Untrusted input:** PDFs are parsed with timeouts and limits, active content is detected,
  and document text is passed to LLMs as data, never as instructions.
- **Hardening:** strict CSP with no inline scripts, security headers, trusted hosts, request
  size limits, non-root read-only containers, no secrets or document content in logs, and an audit log of every admin action, login and key event.

The threat model and every control are described in [docs/SECURITY.md](docs/SECURITY.md).
Please report vulnerabilities privately, as described in [SECURITY.md](SECURITY.md).

## Project status

**Complete: release 1.0.0.** Every planned feature is implemented, tested and documented.

| Area | Status |
| --- | --- |
| Foundation: configuration, database, admin auth, projects, API keys, LLM providers, Docker | ✅ Done |
| Document processing: upload, validation, text extraction, OCR, readability | ✅ Done |
| Intelligence: classification, schema registry, field extraction, document-type training | ✅ Done |
| Storage: local and S3 backends, envelope encryption, folders, retention, deletion | ✅ Done |
| Search: vector indexing, semantic search, authenticated retrieval | ✅ Done |
| Operations: admin dashboard, review queue, analytics, audit log, monitoring | ✅ Done |
| Hardening: security controls, failure, isolation and load tests, production deployment | ✅ Done |

**Quality at release**

- 292 automated tests passing on SQLite and PostgreSQL 16, with 93% line coverage.
- Ruff lint clean; `pip-audit` and `bandit` (medium and high) clean in CI.
- The full Docker Compose stack has been run end to end, including Qdrant, MinIO, the worker
  and the Caddy TLS proxy.
- Load test on one API process: 60 uploads at 38 per second (p95 760 ms) and 600 reads at
  154 per second (p95 210 ms), with no errors.

Possible next steps include a cloud KMS key provider, per-project admin roles and pinned image
digests. See [docs/ROADMAP.md](docs/ROADMAP.md).

## Documentation

| Document | Contents |
| --- | --- |
| [ARCHITECTURE](docs/ARCHITECTURE.md) | Layers, components, decisions and trade-offs |
| [API_DOCUMENTATION](docs/API_DOCUMENTATION.md) | Auth model, envelope, endpoints, examples |
| [SECURITY](docs/SECURITY.md) | Threat model, controls, tenant isolation |
| [AGENT_WORKFLOW](docs/AGENT_WORKFLOW.md) | Processing pipeline and provider interfaces |
| [CONFIGURATION](docs/CONFIGURATION.md) | Every environment variable and project setting |
| [DATABASE_SCHEMA](docs/DATABASE_SCHEMA.md) | Tables, columns and relationships |
| [ROADMAP](docs/ROADMAP.md) | Delivered features and possible next steps |

## License

No license has been chosen yet, so all rights are reserved by default. Add a `LICENSE` file
(for example MIT or Apache-2.0) before accepting outside contributions or reuse.
