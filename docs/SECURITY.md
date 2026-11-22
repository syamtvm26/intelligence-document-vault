# Security

## Trust zones

| Zone | Credential | Can do |
| --- | --- | --- |
| Client application | Project API key (+ optional HMAC) | Act only on its own project's data |
| Administrator | Email/password → server-side session + CSRF token | Manage projects, keys, providers |
| Worker | Internal (queue) | Process jobs created by the API |

A project key can never call an admin route (rejected even when an admin cookie is also present).

## Credentials

- **API keys**: 256-bit random secret, format `dv_<env>_<prefix>_<secret>`. Stored as
  HMAC-SHA256(pepper, key); compared in constant time; shown once. Rotation keeps old keys valid
  for a grace period (default 24 h, `0` = revoke immediately). Revocation is immediate. Revoking a
  project revokes all keys permanently.
- **HMAC signing**: optional per project, timestamp window ±5 min, nonces stored in Redis to stop
  replays. Secrets are encrypted at rest and shown once.
- **Admin passwords**: Argon2id, minimum 12 characters with mixed case and digits, rehash on
  login when parameters change. Login is rate-limited per IP and locked per account after
  `DV_LOGIN_MAX_FAILURES` failures for `DV_LOGIN_LOCKOUT_MINUTES`. Unknown emails take the same
  time as wrong passwords. The first admin is created with the CLI; there is no default account.
- **Admin sessions**: random session ID in Redis, signed cookie, `HttpOnly`, `SameSite=Lax`,
  `Secure` in production, server-side logout. CSRF token required on every unsafe request (form
  field or `X-CSRF-Token` header).
- **LLM provider keys**: AES-256-GCM, bound to the provider row as associated data, decrypted only
  for the outbound call, never returned (only the last 4 characters are shown).

## Encryption at rest

`LocalKeyProvider` uses `DV_MASTER_KEY` (32 bytes). Ciphertexts carry a key ID so the master key
can be rotated (`previous_keys`) and a KMS/Vault provider can replace it without data changes.
Losing the master key means stored provider keys and HMAC secrets must be re-entered/re-issued.

## Tenant isolation strategy

1. The project is derived only from the authenticated key (`ProjectContext`); route handlers never
   take a `project_id` from clients.
2. Tenant repositories filter by the context's project ID; cross-project IDs return 404.
3. From Phase 2/5: storage keys are prefixed `projects/{id}/`, Qdrant queries filter by project
   **and** results are re-checked against Postgres before returning.
4. `tests/integration/test_isolation.py` holds the cross-tenant suite and grows with each phase.

## Web and transport

- Strict CSP (`default-src 'self'`, no inline scripts, vendored assets), `X-Frame-Options: DENY`,
  `nosniff`, `Referrer-Policy: no-referrer`, `Cache-Control: no-store` on admin pages, HSTS in
  production.
- HTTPS is terminated at a reverse proxy; set `DV_FORWARDED_ALLOW_IPS` to the proxy address.
- Startup refuses production with insecure cookies, debug mode or in-memory Redis.

## Abuse controls

- Per-key API rate limit, per-IP login rate limit (fixed window in Redis).
- Upload size is enforced while streaming (413 as soon as the limit is passed) and page limits
  at validation. Also limit body size at the reverse proxy.
- PDFs are parsed in a thread with timeouts (validation, per-page OCR, overall budget); large
  files run in the worker container. Active content (JavaScript, launch actions, embedded files)
  is detected and reported, never executed; only text is extracted.
- Filename and MIME type are treated as hints; the `%PDF-` signature and the parser decide.
- Uploaded files are written with `0600` permissions under a per-project path, encrypted with
  AES-256-GCM (`encrypt_at_rest`, default on), and deleted after processing unless the project
  keeps originals. Extracted text is stored only when `store_text` is on (encrypted).
- The Train document type page runs as the chosen project with admin-only overrides for that run; its text
  preview is rendered once and not stored.

## LLM safety (Phase 3)

- Document text is untrusted: it is only ever placed in the user turn inside `<document>` tags
  (tag look-alikes escaped), never in system prompts; system prompts tell the model to ignore
  instructions in the content.
- Agents have no tools and no network, filesystem or database access; the only output is JSON
  constrained by a schema (category and field-name enums) and re-validated in code.
- Every found value needs a verbatim evidence quote that must exist in the document text, else
  its confidence is capped and it is flagged. Low confidence yields `unknown` / `review_required`.
- AI-proposed schemas are validated (snake_case, allowed types, ≤ 40 fields) and never become
  active without admin approval.
- Extraction results are encrypted at rest (project `encrypt_at_rest`), never logged, and not
  stored at all when `store_extraction` is off. Classification reasons are asked to avoid
  personal data. Provider errors are reported by code without echoing keys.
- Fields chosen on the training page are re-validated on the server (snake_case, allowed
  types, ≤ 40 per type); checkbox values are never trusted as-is.
- Admin findings and type rules go into the system prompt only; document text can never add
  or change rules. Training runs keep page text encrypted so findings can revise them.
- Sampling parameters are not sent to Anthropic (current Claude models reject them).

## Logging and audit

Structured JSON logs with request IDs; secrets, document text and extracted values are never
logged. Every admin action, login (success and failure) and key event is written to `audit_logs`
in the same transaction as the change.

## Known limitations / to review

- Admin-entered provider `base_url` may point at internal hosts (admins are trusted; restrict
  egress at the network layer in production).
- Single admin role in Phase 1.
- `pip-audit`/`bandit` CI wiring arrives with the repository's CI (Phase 7 or when GitHub is
  connected); `ruff` already runs the `S` (bandit) rule set.
