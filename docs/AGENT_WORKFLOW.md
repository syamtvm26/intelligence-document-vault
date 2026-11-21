# Agent workflow

Status: provider interfaces and LLM provider management are implemented (Phase 1). The pipeline
stages are implemented in Phases 2–5.

## Pipeline

| # | Stage | Kind | Phase |
| --- | --- | --- | --- |
| 1 | Upload + auth + config resolution | deterministic | 2 |
| 2 | PDF validation (signature, parser, encryption, size, pages) | deterministic | 2 |
| 3 | Text extraction + OCR + readability score | deterministic | 2 |
| 4 | Classification | LLM | 3 |
| 5 | Schema selection / discovery (AI proposals need admin approval) | deterministic + LLM | 3 |
| 6 | Field extraction (standard / custom / both) | LLM | 3 |
| 7 | Extraction validation (types, nulls, evidence) | deterministic | 3 |
| 8 | Storage (per project settings, encrypted) | deterministic | 4 |
| 9 | Vector indexing | embeddings | 5 |
| 10 | Response / status | deterministic | 2 |

Small files run synchronously; large files return a document ID and run in the ARQ worker.
A failed indexing stage never invalidates a successful extraction.

## Provider interfaces (`app/domain/ports.py`)

| Port | Methods | Adapters |
| --- | --- | --- |
| `LLMProvider` | `health_check()`, `complete_json(system, user, json_schema, timeout)` | Anthropic, OpenAI, Gemini, Ollama, OpenAI-compatible |
| `EmbeddingProvider` | `embed(texts)`, `dimensions` | Phase 5 |
| `OCRProvider` | `ocr_page(image)` | Tesseract, Phase 2 |
| `ObjectStorage` | `put`, `get`, `delete` | S3/MinIO, local, Phase 2/4 |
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
