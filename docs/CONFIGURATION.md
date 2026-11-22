# Configuration

All settings are environment variables with the `DV_` prefix (see `.env.example`). Settings are
validated at startup; missing secrets stop the app with a message naming the variable.

| Variable | Default | Notes |
| --- | --- | --- |
| `DV_ENV` | `development` | `development`, `test`, `production` (production enforces secure settings) |
| `DV_DEBUG` | `false` | Must be false in production |
| `DV_BASE_URL` | `http://localhost:8000` | Public URL |
| `DV_DATABASE_URL` | local Postgres | Async SQLAlchemy URL (`postgresql+asyncpg://…`) |
| `DV_REDIS_URL` | `redis://localhost:6379/0` | `memory://` allowed only outside production |
| `DV_MASTER_KEY` | **required** | base64 of 32 random bytes; encrypts provider keys and HMAC secrets |
| `DV_API_KEY_PEPPER` | **required** | ≥ 32 chars; changing it invalidates all API keys |
| `DV_SESSION_SECRET` | **required** | ≥ 32 chars; signs admin cookies |
| `DV_SESSION_TTL_MINUTES` | `480` | Admin session lifetime |
| `DV_COOKIE_SECURE` | `false` | Must be true in production |
| `DV_KEY_ROTATION_GRACE_HOURS` | `24` | Default grace period for rotated keys |
| `DV_HMAC_MAX_SKEW_SECONDS` | `300` | Allowed clock skew for signed requests |
| `DV_RATE_LIMIT_API_PER_MINUTE` | `120` | Per API key |
| `DV_RATE_LIMIT_LOGIN_PER_MINUTE` | `10` | Per IP |
| `DV_LOGIN_MAX_FAILURES` / `DV_LOGIN_LOCKOUT_MINUTES` | `5` / `15` | Account lockout |
| `DV_MAX_UPLOAD_MB` / `DV_MAX_PAGES` | `25` / `200` | Platform ceilings (Phase 2) |
| `DV_STORAGE_PATH` | `./var/storage` | Processing storage; a volume shared by api and worker (`/data/storage` in Docker) |
| `DV_SYNC_MAX_MB` | `5` | `processing=auto` handles uploads up to this size in the request |
| `DV_OCR_LANGUAGES` | `eng` | Tesseract languages, e.g. `eng+fra` (install `tesseract-ocr-fra`) |
| `DV_OCR_DPI` | `200` | Page render resolution for OCR |
| `DV_OCR_PAGE_TIMEOUT_SECONDS` | `60` | Per-page OCR timeout |
| `DV_PDF_PARSE_TIMEOUT_SECONDS` | `60` | Validation timeout (also the base of the extraction budget) |
| `DV_MIN_TEXT_CHARS_PER_PAGE` | `30` | Minimum text-layer characters before OCR is tried |
| `DV_S3_ENDPOINT_URL`, `DV_S3_BUCKET`, `DV_S3_ACCESS_KEY`, `DV_S3_SECRET_KEY` | MinIO | Phase 2/4 |
| `DV_QDRANT_URL` | `http://localhost:6333` | Phase 5 |
| `DV_LLM_TEST_TIMEOUT_SECONDS` | `15` | Connection-test timeout |
| `DV_LLM_TIMEOUT_SECONDS` | `90` | Per-call timeout for classification/extraction (a provider's `timeout_seconds` param overrides it) |
| `DV_LLM_MAX_INPUT_CHARS` | `60000` | Document text sent for extraction; longer text is truncated and flagged |
| `DV_CLASSIFICATION_INPUT_CHARS` | `12000` | Document text sent for classification |
| `DV_FORWARDED_ALLOW_IPS` | `127.0.0.1` | Reverse proxy IPs trusted for `X-Forwarded-*` (container) |

Generate secrets: `python -m app.cli generate-secrets`.

## Project settings (per project, admin-managed)

| Setting | Default | Overridable per request |
| --- | --- | --- |
| `store_original` | false | yes, if allowed |
| `store_text` | false | yes, if allowed |
| `store_extraction` | true | yes, if allowed |
| `enable_ocr` | true | yes, if allowed |
| `enable_classification` | true | no |
| `enable_extraction` | true | no |
| `enable_vector_index` | false | yes, if allowed |
| `encrypt_at_rest` | true | no |
| `retention_days` | 30 (null = keep) | yes, if allowed |
| `max_file_mb` / `max_pages` | 25 / 200 | no |
| `extraction_mode` | `both` | yes, if allowed |
| `classification_min_confidence` | 0.7 | no |
| `llm_provider_id` | null (platform default) | no |
| `require_hmac` | false | no |

A project's `allowed_overrides` lists which overridable settings its clients may change per
request; anything else is rejected.
