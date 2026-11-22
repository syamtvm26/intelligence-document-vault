# Development roadmap

| Phase | Scope | Status |
| --- | --- | --- |
| 1 | Repository, FastAPI foundation, configuration, database + migrations, admin auth, projects, API keys (rotation, revocation, HMAC), LLM provider settings, admin dashboard, Docker | **Done** (2026-11-21) |
| 2 | Admin test console, PDF upload, validation, text extraction, OCR, readability results, async jobs | **Done** (2026-11-21) |
| 3 | Classification, schema registry/discovery, dynamic extraction, validation | **Done** (2026-11-22) |
| 4 | Storage settings, encryption of files, folders, retention and deletion | Next |
| 5 | Vector indexing (Qdrant), semantic search, authenticated retrieval | Planned |
| 6 | Full dashboard: documents, schemas, analytics, audit, monitoring | Planned |
| 7 | Security hardening, load/failure tests, production deployment, docs review | Planned |

## Phase 1 summary

- Model discovery for LLM providers (live list + offline suggestions) added after review.
- 87 automated tests (unit + API integration + isolation + HMAC + dashboard), passing on SQLite
  and PostgreSQL 16; 92% line coverage.
- Docker image builds and runs (`migrate`, `api`, `worker`, CLI) against Postgres and Redis.

## Phase 2 summary

- Upload/list/get/status/delete endpoints with sync (≤ 5 MB) and async (ARQ worker) processing,
  idempotency keys, permitted overrides.
- Validation codes for invalid, corrupted, password-protected, empty, oversized and page-limit
  PDFs; active-content warnings.
- Per-page text-layer vs OCR (Tesseract) with quality scoring and blank-page detection.
- Admin test console with stage timeline, checks, page table and text preview.
- 125 tests passing on SQLite and PostgreSQL (91% coverage); end-to-end check with real Redis,
  ARQ worker and Tesseract.

## Phase 3 summary

- Structured JSON completion for Anthropic (Messages API `output_config.format`), OpenAI
  (strict `json_schema`), OpenAI-compatible (falls back to `json_object`), Gemini
  (`responseSchema`) and Ollama (`format`), with one retry on 429/5xx and on malformed output.
- Schema registry (`extraction_schemas`) with 12 built-in approved schemas, admin versions,
  approval/deactivation, and AI-proposed schemas for documents that fit no category.
- Classification with a per-project confidence threshold (`unknown` + review below it).
- Extraction in `standard`, `custom` or `both` modes: per-field value, raw value, confidence,
  page, verbatim evidence; deterministic normalization; evidence check against the text.
- Results encrypted at rest in `extractions`; `GET /documents/{id}/extraction`; token usage
  counted per project; dashboard **Schemas** pages; Test console shows classification and fields.
- 187 tests passing on SQLite and PostgreSQL (92% coverage).

## Phase 3.1: training document types (2026-11-22)

- Test console renamed **Train document type**; Schemas renamed **Document types** in the UI.
- Field discovery with an LLM commonness estimate plus real "seen in N of M" counts from
  training runs; add selected fields to a type or create a new type from a sample document.
- Findings: revise a training result with plain-language notes, then save them as rules on
  document types (used in every later classification/extraction). Migration 0005.
- 198 tests passing on SQLite and PostgreSQL.

## Open decisions

- Production host / cloud and domain (affects TLS, storage and KMS choice).
- First real LLM provider/model to validate Phase 3 with on sample documents (the tests use a
  scripted provider; `live_provider` tests are opt-in).
- Whether multiple admin roles are needed (Phase 6).
- MinIO now uses `chainguard/minio:latest` behind the `storage` compose profile; pin a digest
  before production.
