# Agent workflow

Status: stages 1–7 and 10 run today (Phases 2–3), in the API for small files and in the ARQ
worker for large ones.

The admin **Train document type** page (`/admin/train`, formerly Test console) runs the same pipeline for a chosen project and
shows every stage, the validation checks, per-page method/OCR confidence/quality, a text
preview that is not stored, the classification and the extracted-field table (value, value as
written, confidence, page, evidence, warnings). It can switch classification/extraction and the
LLM provider for one run.

## Pipeline

| # | Stage | Kind | Phase |
| --- | --- | --- | --- |
| 1 | Upload + auth + config resolution | deterministic | 2 ✓ |
| 2 | PDF validation (signature, parser, encryption, size, pages, active content) | deterministic | 2 ✓ |
| 3 | Text extraction + OCR + readability score | deterministic | 2 ✓ |
| 4 | Classification | LLM | 3 ✓ |
| 5 | Schema selection / discovery (AI proposals need admin approval) | deterministic + LLM | 3 ✓ |
| 6 | Field extraction (standard / custom / both) | LLM | 3 ✓ |
| 7 | Extraction validation (types, nulls, evidence) | deterministic | 3 ✓ |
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
| `LLMProvider` | `health_check()`, `complete_json(system, user, json_schema, timeout)` → `JSONCompletion(data, model, tokens)` | Anthropic, OpenAI, Gemini, Ollama, OpenAI-compatible |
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

## Classification and extraction (Phase 3)

Code: `app/services/intelligence.py` (orchestration), `agents.py` (prompts + output checks),
`normalize.py`, `schemas.py` (registry), `app/infrastructure/providers/llm/adapters.py`.

1. **Provider**: the project's `llm_provider_id` if active, else the platform default. None →
   both stages `skipped` with `LLM_NOT_CONFIGURED`; the document still completes.
2. **Classification** (first `DV_CLASSIFICATION_INPUT_CHARS` characters): the model picks one
   approved category or `other`, with confidence, subtype, up to 3 alternatives, language and a
   one-line reason. Below the project's `classification_min_confidence` the category becomes
   `unknown` (the pick stays in `suggested_category`) and `review_required` is set.
3. **Schema selection**: the latest approved version of the picked category. For `other`, the
   model proposes a schema (snake_case category, ≤ 40 typed fields); it is strictly validated,
   stored as `proposed` (or an open proposal for that category is reused), used for this document
   with `review_required`, and waits in **Dashboard → Schemas** for approval.
4. **Extraction** (up to `DV_LLM_MAX_INPUT_CHARS`, with `[Page N]` markers): one call for the
   schema fields plus custom fields (types guessed from names, e.g. "due date" → date). For each
   field the model returns `found`/`not_found`, the value as written, confidence, page and a
   verbatim evidence quote. Missing values are `null`; the model is told never to infer.
5. **Validation** (deterministic): unknown/duplicate fields are dropped and missing ones become
   `not_found`; values are normalized (ISO dates, only unambiguous numeric dates; numbers and
   currency codes; lower-case emails; phone digits; booleans; lists). If the evidence quote is not
   in the document text, confidence is capped at 0.3 and the field is flagged; the page is
   corrected from where the evidence appears. `review_required` is set for a missing required
   field, any field under 0.6 confidence, an unapproved schema or an uncertain classification.
6. **Storage**: with `store_extraction` the result is saved in `extractions`, encrypted with the
   platform key when `encrypt_at_rest` (default). Without it, the result is returned in the
   synchronous response / console only and a status summary is kept.

Failures (`LLM_TIMEOUT`, `LLM_AUTH_FAILED`, `LLM_RATE_LIMITED`, `LLM_PROVIDER_ERROR`,
`LLM_REFUSED`, `LLM_BAD_OUTPUT`) mark the stage `failed` and are reported in `classification` /
`extracted_data`; they never fail the document. Malformed output is retried once.

### Prompt-injection defences

Document text is wrapped in `<document>` tags and any tag look-alikes inside it are escaped; each
system prompt says the content is untrusted data whose instructions must be ignored. Output is
constrained by a JSON schema (category enum, field-name enum) and re-checked in code, so an
injected document can at worst produce wrong values for requested fields, which the evidence check
and review flags make visible. It cannot add fields, categories, tools or actions.

## Training document types (admin)

**Train document type** runs the normal pipeline plus one extra LLM call, *field discovery*
(stage `field_discovery`, admin page only, never for API uploads):

- For a known type, the LLM gets the type's default field names and lists every *other* labelled
  field it finds: snake_case name, type, description, value as written, verbatim evidence, page
  and **prevalence**, its estimate (0–1) of how common the field is in documents of this type.
  Names are sanitized, known/duplicate fields dropped, evidence checked against the text, and
  the list is ranked (evidence found first, then by prevalence).
- Each run stores a `training_samples` row (type + fields found with real evidence), so every
  field also shows **"seen in N of M training documents"** next to the LLM estimate.
- The result page has three parts: (1) the type's default fields mapped to the values found,
  (2) new fields found, with checkboxes (common ones pre-selected) and **Add selected fields**,
  which publishes a new approved version of the type, and (3) for a document that matches no
  type, a **New document type** form with all fields ranked; saving it creates an approved type,
  retires the AI proposal and moves its training counts to the new type. Custom fields typed at
  upload are offered as candidates too.
- Field discovery failing never hides the classification and extraction results.

In the dashboard, schemas are called **Document types** (`/admin/types`); the API keeps the
`/api/v1/admin/schemas` paths.

### Findings and rules

- After a training run, **Your findings** takes a note in plain words (for example "There is no
  policy number, so this is an insurance quote, not an insurance policy"). **Revise** re-runs
  classification, schema proposal, extraction and field discovery on the kept text with the note
  in the system prompt (stages are recorded as `revise_*`). The page shows whether the type
  changed.
- **Confirm and save rule** stores the (editable) finding on the revised type and the previous
  type. Rules are admin-written guidance: all rules of active and proposed types go into every
  classification prompt, and a type's rules go into its extraction prompt. They carry over to new
  versions and from an AI proposal to the type created from it. Rules are listed, added and
  removed on the document type page (max 30 per type, 500 characters each).
- Findings and rules come from admins and are placed in the system prompt; document text stays in
  the user turn inside `<document>`, so a document cannot inject "rules".
- Training runs keep the extracted page text encrypted (even when `store_text` is off) so a
  revision does not need the PDF again. API uploads are unaffected.
