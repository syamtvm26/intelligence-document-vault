# Development roadmap

| Phase | Scope | Status |
| --- | --- | --- |
| 1 | Repository, FastAPI foundation, configuration, database + migrations, admin auth, projects, API keys (rotation, revocation, HMAC), LLM provider settings, admin dashboard, Docker | **Done** (2026-11-21) |
| 2 | PDF upload, validation, text extraction, OCR, readability results, async jobs | Next |
| 3 | Classification, schema registry/discovery, dynamic extraction, validation | Planned |
| 4 | Storage settings, encryption of files, folders, retention and deletion | Planned |
| 5 | Vector indexing (Qdrant), semantic search, authenticated retrieval | Planned |
| 6 | Full dashboard: documents, schemas, analytics, audit, monitoring | Planned |
| 7 | Security hardening, load/failure tests, production deployment, docs review | Planned |

## Phase 1 summary

- 80 automated tests (unit + API integration + isolation + HMAC + dashboard), passing on SQLite
  and PostgreSQL 16; 92% line coverage.
- Docker image builds and runs (`migrate`, `api`, `worker`, CLI) against Postgres and Redis.

## Open decisions

- Production host / cloud and domain (affects TLS, storage and KMS choice).
- First LLM provider and model to test Phase 3 with.
- Whether multiple admin roles are needed (Phase 6).
- MinIO's official image distribution changed in 2025; confirm the image source (or swap to
  another S3-compatible store) before Phase 2 uses storage.
