# Agent workflow

Status: stages 1–3 and 10 run today (Phase 2), in the API for small files and in the ARQ worker
for large ones. Classification and extraction plug in after the readability stage in Phase 3.

The admin **Test console** (`/admin/console`) runs the same pipeline for a chosen project and
shows every stage, the validation checks, per-page method/OCR confidence/quality, and a text
preview that is not stored.

## Pipeline

| # | Stage | Kind | Phase |
| --- | --- | --- | --- |
| 1 | Upload + auth + config resolution | deterministic | 2 ✓ |
| 2 | PDF validation (signature, parser, encryption, size, pages, active content) | deterministic | 2 ✓ |
| 3 | Text extraction + OCR + readability score | deterministic | 2 ✓ |
| 4 | Classification | LLM | 3 |
| 5 | Schema selection / discovery (AI proposals need admin approval) | deterministic + LLM | 3 |
| 6 | Field extraction (standard / custom / both) | LLM | 3 |
| 7 | Extraction validation (types, nulls, evidence) | deterministic | 3 |
| 8 | Storage (per project settings, encrypted) | deterministic | 4 |
| 9 | Vector indexing | embeddings | 5 |
| 10 | Response / status | deterministic | 2 ✓ |

### Readability rules (stage 3)

- Each page: use the text layer if it has ≥ `DV_MIN_TEXT_CHARS_PER_PAGE` characters and a quality
  score ≥ 0.5 (length, share of letters/digits, share of real words).
- Otherwise render the page (pypdfium2). Near-uniform images are **blank**. Else OCR it with
  Tesseract (if enabled); OCR quality blends the text score with Tesseract's mean confidence.
- Document: ≥ 90% of non-blank pages readable → `readable`; some → `partially_readable`; scanned
  with OCR off/unavailable → `ocr_required`; none → `unreadable`; all blank → `EMPTY_DOCUMENT`.
- A scanned PDF is never `invalid` just because it lacks a text layer.

Small files run synchronously; large files return a document ID and run in the ARQ worker.
A failed indexing stage never invalidates a successful extraction.

## Provider interfaces (`app/domain/ports.py`)

| Port | Methods | Adapters |
| --- | --- | --- |
| `LLMProvider` | `health_check()`, `complete_json(system, user, json_schema, timeout)` | Anthropic, OpenAI, Gemini, Ollama, OpenAI-compatible |
| `EmbeddingProvider` | `embed(texts)`, `dimensions` | Phase 5 |
| `OCRProvider` | `ocr_image(image, languages, timeout)` | Tesseract (implemented) |
| `ObjectStorage` | `put`, `get`, `delete`, `exists` | Local volume (implemented); S3/MinIO in Phase 4 |
| `VectorStore` | `upsert`, `search`, `delete_by_document` | Qdrant, Phase 5 |
| `KeyProvider` | `encrypt`, `decrypt` | Local master key (implemented) |

## Choosing the LLM

Admins add providers in **Dashboard → LLM providers**: type, model, base URL (optional), API key,
temperature / max tokens / timeout. The model field offers common suggestions per provider, and
**Fetch available models** asks the provider (with the typed or saved key) for the exact model IDs
the account can use, hiding embedding/audio/image models. Then **Test** (calls the provider's model-list endpoint and
reports whether the model exists). One active provider is the platform default; a project can
select a different one in its settings. `LLMProviderService.resolve_for_project()` returns the
project's choice if active, else the default. Adapters are built from the stored row on each call,
so changes apply without a restart.
