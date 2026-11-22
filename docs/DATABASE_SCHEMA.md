# Database schema

PostgreSQL 16, managed with Alembic (`migrations/versions/`). IDs are prefixed, time-sortable
strings (`adm_`, `prj_`, `key_`, `llm_`). JSON columns are `JSONB` on Postgres.

## Phase 1 tables

### admin_users
| Column | Type | Notes |
| --- | --- | --- |
| id | varchar(40) PK | `adm_…` |
| email | varchar(320) unique | lower-cased |
| password_hash | varchar(255) | Argon2id |
| role | varchar(32) | `superadmin` |
| is_active | bool | |
| last_login_at, created_at, updated_at | timestamptz | |

### projects
| Column | Type | Notes |
| --- | --- | --- |
| id | varchar(40) PK | `prj_…` |
| name | varchar(200) | |
| slug | varchar(80) unique | |
| description | text | |
| status | varchar(16) | `active`, `disabled`, `revoked` |
| settings | jsonb | validated `ProjectSettings` |
| allowed_overrides | jsonb | list of setting names |
| created_at, updated_at | timestamptz | |

### api_keys
| Column | Type | Notes |
| --- | --- | --- |
| id | varchar(40) PK | `key_…` |
| project_id | FK → projects (cascade) | indexed with status |
| name | varchar(120) | |
| key_prefix | varchar(16) unique | public lookup handle |
| key_hash | varchar(64) | HMAC-SHA256(pepper, key) |
| hmac_secret_encrypted | text | AES-GCM |
| status | varchar(16) | `active`, `rotating`, `revoked` |
| expires_at, revoked_at, last_used_at, created_at, updated_at | timestamptz | |

### llm_providers
| Column | Type | Notes |
| --- | --- | --- |
| id | varchar(40) PK | `llm_…` |
| name | varchar(120) unique | |
| provider_type | varchar(32) | `anthropic`, `openai`, `gemini`, `ollama`, `openai_compatible` |
| base_url | varchar(500) | null = provider default |
| model | varchar(200) | |
| api_key_encrypted | text | AES-GCM, AAD = provider id |
| api_key_last4 | varchar(4) | display only |
| params | jsonb | temperature, max_tokens, timeout_seconds, top_p |
| is_default, is_active | bool | exactly one active default (enforced in service) |
| last_test_ok, last_tested_at | bool, timestamptz | |

### audit_logs
`id` bigserial, `created_at`, `actor_type` (`admin`/`project`/`system`), `actor_id`, `project_id`
(indexed with created_at), `action`, `target`, `ip`, `request_id`, `details` jsonb (never secrets).

### usage_counters
`project_id` FK, `period` (`YYYY-MM`, unique per project), `api_calls`, `uploads`, `pages`,
`llm_tokens`.

## Phase 2 tables

### documents
`id` (`doc_…`), `project_id` FK (cascade), `folder_id` (Phase 4), `source` (`api`/`console`),
`original_filename`, `content_type`, `size_bytes`, `sha256`, `idempotency_key` (unique per
project), `status` (`received`/`processing`/`completed`/`failed`), `page_count`, `is_valid`,
`readability`, `validation_code`, `validation` jsonb (checks, warnings, readability verdict),
`ocr_used`, `quality_score`, `text_chars`, `document_type` + `classification_confidence` +
`classification` jsonb (Phase 3; no personal data), `extraction_mode`, `extract_fields` jsonb, `options` jsonb (effective settings snapshot),
`original_storage_key`, `text_storage_key`, `error_code`, `error_message`, `processing_ms`,
`completed_at`, `retention_until`, timestamps. Index on (`project_id`, `created_at`).

### document_pages
`document_id` FK (cascade), `page_no` (unique per document), `method`
(`text_layer`/`ocr`/`none`), `has_text_layer`, `is_blank`, `text_chars`, `ocr_confidence`,
`quality_score`, `readable`, `note`. Page text itself is not stored here.

### processing_jobs
`document_id` FK (cascade), `stage`, `status`, `attempts`, `error_code`, `started_at`,
`duration_ms`, `details` jsonb.

## Phase 3 tables

### extraction_schemas
`id` (`sch_…`), `category` (snake_case), `version` (unique with category), `label`,
`description`, `fields` jsonb (`[{name, type, description, required}]`), `rules` jsonb (admin findings used
as LLM guidance), `status`
(`proposed`/`approved`/`inactive`; one approved version per category), `source`
(`builtin`/`ai`/`admin`), `proposed_by_model`, `example_document_id`, `approved_by`,
`approved_at`, timestamps. Index on (`category`, `status`). Built-ins are seeded at startup.

### extractions
`id` (`ext_…`), `document_id` FK (cascade, unique), `project_id`, `schema_id`,
`schema_category`, `schema_version`, `mode`, `payload` (result JSON; AES-256-GCM with context
`extraction:{document_id}` when `encrypted`), `encrypted`, `provider_id`, `model`,
`input_tokens`, `output_tokens`, `review_required`, `created_at`.

### training_samples
`id`, `category`, `document_id`, `fields` jsonb (field names found with evidence),
`created_at`. One row per "Train document type" run; drives the "seen in N of M" counts.

## Relationships

```
projects 1─* api_keys
projects 1─* usage_counters
projects 1─* documents 1─* document_pages
                       1─* processing_jobs
                       1─1 extractions *─1 extraction_schemas (by id, no FK: versions are history)
projects *─1 llm_providers   (via settings.llm_provider_id; delete blocked while referenced)
audit_logs ─ references actors/projects by id (no FK, append-only history)
```

## Planned (later phases)

`folders` (Phase 4) · `vector_chunks` (Phase 5).
