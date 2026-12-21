# AI Accounting Demo v2 — System Design & Architecture Specification

**Version:** 2.0  
**Target Domain:** Israeli Accounting & Bookkeeping Automation (On-Premise / Air-Gapped Capable)  
**Primary Stack:** FastAPI (Python 3.15) · Tesseract Hebrew OCR (`heb+eng`) · PostgreSQL 19 · n8n · Ollama (`qwen2.5:3b` + `gemma3:4b` vision fallback) · Caddy 2.8 · Mailpit · Docker Socket Proxy  

---

## 1. Executive Overview & Design Principles

The **AI Accounting Demo** is an on-premise, security-hardened invoice ingestion, validation, human-in-the-loop review, and accounting-software export platform tailored to Israeli accounting regulations (17%/18% VAT rules, Israel Invoice Model allocation numbers, and 9-digit company/dealer IDs).

### Core Architectural Principles

1. **AI Extracts; Deterministic Code Validates; Human Approves**
   - The local LLM (`qwen2.5:3b` for PDF/OCR text with concise structured JSON schema; `gemma3:4b` as automatic Vision fallback) is strictly bounded to structured JSON extraction. It never makes compliance decisions or writes directly to accounting books.
   - All Israeli VAT arithmetic, allocation-number thresholds, ח.פ. check digits, duplicate detection, and customer matching run deterministically in Python against configurable rules.
   - Bookkeepers retain full control via inline and side-by-side PDF review before any invoice enters an export batch or external accounting system.
2. **100% On-Premise Privacy & Zero Per-Document Cost**
   - Document parsing, LLM inference, database persistence, email inbox (in demo mode), and diagnostics run inside isolated local Docker containers on the office machine.
3. **Defense-in-Depth & Zero Plaintext Transport**
   - Only one reverse-proxy container (`caddy-proxy`) publishes host ports (`127.0.0.1:80`, `127.0.0.1:443`).
   - All browser-to-proxy, proxy-to-upstream, service-to-Postgres, service-to-Ollama, and SMTP connections are encrypted with TLS / STARTTLS backed by a dedicated local Certificate Authority (`certs/ca.crt`).
4. **Full Auditability & Reproducibility**
   - Every state transition, AI extraction, manual field correction (with original AI value preserved), approval, vendor-category learning event, and batch export is persisted in PostgreSQL (`audit_log`).

---

## 2. High-Level Architecture (HLD)

### 2.1 Container & Network Topology

```mermaid
flowchart LR
    B["Browser (Edge / Chrome)"] -- "HTTPS :443" --> CADDY["caddy-proxy (Caddy 2.8)"]
    CADDY -- "HTTPS :8443 (app_net)" --> API["accounting-api (FastAPI + UI)"]
    CADDY -- "HTTPS :5678 (app_net)" --> N8N["n8n-demo (Workflow Engine)"]
    CADDY -- "HTTPS :8025 (app_net)" --> MP["mailpit (Mail UI + SMTP)"]

    N8N -- "HTTPS :8443 + Bearer Token" --> API
    N8N -- "HTTPS :11435 via ollama-tls" --> CADDY
    API -- "HTTPS :11435 via ollama-tls" --> CADDY
    CADDY -- "HTTP :11434 (ollama_net)" --> OLLAMA["ollama-local (gemma3:4b)"]

    API -- "TLS verify-full :5432 (db_net)" --> PG[("postgres-db (PostgreSQL 19)")]
    N8N -- "TLS verify-ca :5432 (db_net)" --> PG
    API -- "SMTP STARTTLS :1025 (app_net)" --> MP
    API -- "HTTP :2375 read-only (ops_net)" --> DSP["docker-socket-proxy"]
    DSP -- "ro /var/run/docker.sock" --> HOST["Docker Engine"]

    API -. "HTTPS (optional)" .-> EXT["Rivhit Online / Hashavshevet WizCloud"]
```

### 2.2 Container Matrix

| Container | Image | Runtime User | Exposed Host Ports | Networks | Persistent Volumes / Mounts | Purpose |
|---|---|---|---|---|---|---|
| `caddy-proxy` | `caddy:2.8-alpine` | root (Caddy) | `127.0.0.1:80`, `127.0.0.1:443` | `app_net` (`ollama-tls`), `ollama_net` | `caddy_data`, `caddy_config`, `./infra/caddy/Caddyfile`, `./certs:ro` | Single TLS ingress (`localhost`, `n8n.localhost`, `mail.localhost`), HTTP→HTTPS redirect, internal TLS wrapper `:11435` for Ollama |
| `accounting-api` | Custom (`python:3.15-slim`) | `appuser` (UID 1000) | None | `app_net`, `db_net`, `ops_net` | `./config:ro`, `./certs:ro`, `./data`, `./input_invoices`, `./processed_invoices`, `./accounting-api/static:ro` | FastAPI backend, Alembic migrations, RTL SPA dashboard, validation/export/connector engines, diagnostics |
| `postgres-db` | `postgres:19-alpine` | `postgres` | `127.0.0.1:5432` | `db_net` (`internal: true`), `db_local_net` | `postgres_19_data` (`/var/lib/postgresql`), `./certs:ro`, `./infra/postgres/*:ro` | Dedicated PostgreSQL 19 server hosting separate `accounting` and `n8n` databases with local-only loopback TLS + role-scoped `pg_hba.conf` |
| `n8n-demo` | `docker.n8n.io/n8nio/n8n:latest` | `node` | None | `app_net`, `db_net` | `n8n_v2_data`, `./certs:ro`, `./input_invoices`, `./processed_invoices`, `./n8n` | Watches `/files/input`, orchestrates AI extraction & error routing, schedules daily summary |
| `ollama-local` | `ollama/ollama:latest` | root | None | `ollama_net` (`internal: true`) | `ai-accounting_ollama_data` (external) | Local LLM & Vision inference (`qwen2.5:3b` primary + `gemma3:4b` vision fallback, `OLLAMA_NUM_PARALLEL=2`, `OLLAMA_KEEP_ALIVE=30m`) |
| `mailpit` | `axllent/mailpit:latest` | default | None | `app_net` | `./certs:ro` | Local TLS web inbox (`:8025`) and STARTTLS SMTP sink (`:1025`) |
| `docker-socket-proxy` | `tecnativa/docker-socket-proxy:latest` | default | None | `ops_net` (`internal: true`) | `/var/run/docker.sock:ro` | Least-privilege read-only Docker API proxy (`CONTAINERS=1`, `INFO=1`, `VERSION=1`, `LOGS=1`; all mutations/exec `0`) |

### 2.3 Network Segmentation

- **`app_net` (bridge):** Connects `caddy-proxy` (with alias `ollama-tls`), `accounting-api`, `n8n-demo`, and `mailpit`.
- **`db_net` (`internal: true`):** Isolates container-to-container PostgreSQL traffic so only `accounting-api`, `pg-backup`, and `n8n-demo` can reach `postgres-db` internally. `postgres-db` also attaches to `db_local_net` solely to publish `127.0.0.1:5432` to the local host machine (never `0.0.0.0`), enforced with TLS `verify-full` and role/subnet-scoped `pg_hba.conf` rules.
- **`ollama_net` (`internal: true`):** Isolates `ollama-local` behind `caddy-proxy` so no direct plaintext access to Ollama `:11434` is possible from `app_net` or the host.
- **`ops_net` (`internal: true`):** Isolates `docker-socket-proxy` so only `accounting-api` can query read-only container metadata and logs.

---

## 3. End-to-End Workflows & Lifecycles

### 3.1 Invoice Ingestion & AI Extraction Flow

```mermaid
sequenceDiagram
    actor User as Bookkeeper / Folder Drop
    participant UI as Browser SPA
    participant API as accounting-api (:8443)
    participant N8N as n8n-demo
    participant OL as ollama-tls (:11435)
    participant PG as postgres-db (:5432)
    participant MP as mailpit (:1025)

    User->>UI: Drag & drop files (or drop into input_invoices)
    UI->>API: POST /api/upload (CSRF + magic bytes check)
    API-->>N8N: Writes atomic file to /files/input/<client>/
    N8N->>N8N: Watch Input Folder (localFileTrigger polling)
    N8N->>API: POST /api/ingest (Bearer N8N_SERVICE_TOKEN)
    API->>PG: Insert document (status='processing'), audit('received')
    API->>API: Move to _processing/, detect text vs vision vs corrupt
    alt Corrupt / Unreadable
        API->>PG: Move to _failed/, status='failed'
        API-->>N8N: status='failed', needs_alert=true
        N8N->>API: POST /api/documents/{id}/alert
        API->>MP: SMTP STARTTLS alert email
    else Valid PDF/Image
        API-->>N8N: mode ('text'|'vision') + ollama_request (with JSON Schema)
        N8N->>OL: POST /api/chat (HTTPS, 600s timeout)
        OL-->>N8N: Structured JSON response
        N8N->>API: POST /api/documents/{id}/extraction
        API->>API: Normalize + Vendor learning + Complete amounts
        API->>API: Match bill-to ('לכבוד') customer if connector active
        API->>API: Run deterministic validation rules
        API->>PG: Update fields/issues/status + file to pending/
        alt needs_review
            N8N->>API: POST /api/documents/{id}/alert
            API->>MP: SMTP STARTTLS alert email with deep link (#doc/id)
        end
    end
```

### 3.2 Document State Lifecycle

```mermaid
stateDiagram-v2
    [*] --> processing: Ingested from /files/input
    processing --> ready: All rules pass
    processing --> needs_review: One or more error rules fail
    processing --> failed: Corrupt or unreadable file

    needs_review --> ready: Inline or modal edit fixes errors
    ready --> needs_review: Edit introduces an error
    ready --> approved: Single or bulk approve
    needs_review --> approved: Force-approve with confirmation
    needs_review --> rejected: Reject with reason
    failed --> rejected: Move to rejected

    approved --> ready: Reopen for editing
    rejected --> ready: Reopen for editing
    approved --> exported: Export batch (Excel/TXT) or Direct API Import
    exported --> approved: Reverse batch (file batches only)
```

### 3.3 Authentication, Forced Password Change & CSRF Flow

```mermaid
sequenceDiagram
    actor U as User
    participant UI as Browser SPA
    participant API as accounting-api
    participant PG as postgres-db

    U->>UI: Open https://localhost
    UI->>API: GET /api/auth/me
    API-->>UI: 401 (no session cookie)
    UI->>U: Render Hebrew Login Screen
    U->>UI: Submit username + password
    UI->>API: POST /api/auth/login
    API->>PG: Verify Argon2id hash, check lock/rate-limit, insert Session
    API-->>UI: Set-Cookie acct_session (HttpOnly; Secure; SameSite=Strict) + csrf_token
    alt must_change_password == true
        UI->>U: Force Change Password Modal (all other APIs return 403)
        U->>UI: Submit new password (>= 8 chars, != admin)
        UI->>API: POST /api/auth/change-password (X-CSRF-Token)
        API->>PG: Update Argon2id hash, clear flag, rotate Session + CSRF
        API-->>UI: New session cookie + new csrf_token
    end
    UI->>API: Load /api/meta, /api/stats, /api/documents, /api/batches
```

---

## 4. Database Architecture & Schema (PostgreSQL 19)

### 4.1 Dedicated Container Initialization

- **`infra/postgres/entrypoint.sh`**: Copies TLS certs from read-only `/certs-ro` into `/var/lib/postgresql/certs`, applies `0600` ownership to `postgres:postgres`, re-applies `02-enforce-tls.sh` on initialized volumes, and launches `postgres` with `ssl=on`, `ssl_min_protocol_version=TLSv1.2`, and `password_encryption=scram-sha-256`.
- **`infra/postgres/01-init-dbs.sh`**: Creates isolated roles and databases:
  - `accounting_app` → `accounting` database (revokes `PUBLIC`, owns `public` schema).
  - `n8n_app` → `n8n` database (revokes `PUBLIC`, owns `public` schema).
- **`infra/postgres/02-enforce-tls.sh`**: Hardens `pg_hba.conf` (`0600`) to permit only `local` Unix-socket auth and `hostssl ... scram-sha-256` scoped strictly to loopback (`127.0.0.1/32`, `::1/128`) and private Docker RFC1918 subnets (`10/8`, `172.16/12`, `192.168/16`), plus strict role-to-DB mapping (`accounting_app` / `accounting_ro` -> `accounting`, `n8n_app` -> `n8n`) — rejecting any non-TLS or external connection. Local host tools (e.g., DBeaver/pgAdmin/`psql`) connect strictly via `127.0.0.1:5432` with `sslmode=verify-full` and `certs/ca.crt`.
- **`infra/postgres/03-init-readonly-role.sh` & `mcp-postgres-ro/`**: Provisions a least-privilege read-only role `accounting_ro` (`default_transaction_read_only = on`, `statement_timeout = 10s`, column-level `users` SELECT excluding `password_hash`, no access to `sessions`/`settings`, safe `settings_metadata` view) and exposes a local stdio **MCP server** (`mcp-postgres-ro/server.py`, registered in `~/.gemini/config/mcp_config.json`) with SQL query guards (`SELECT`/`WITH`/`SHOW`/`EXPLAIN` only), schema inspection, and invoice summary tools.
- **Schema Migrations**: Managed via Alembic (`accounting-api/alembic.ini`, `alembic/env.py`, `alembic/versions/0001_initial.py`), executed automatically on container start by `accounting-api/entrypoint.sh`.

### 4.2 Entity-Relationship Diagram

```mermaid
erDiagram
    users ||--o{ sessions : "owns"
    customers ||--o{ documents : "matched to"

    users {
        int id PK
        varchar username UK
        varchar display_name
        text password_hash
        varchar role
        bool is_active
        bool must_change_password
        int failed_attempts
        timestamptz locked_until
        timestamptz created_at
        timestamptz last_login_at
    }
    sessions {
        varchar id PK
        int user_id FK
        varchar csrf_token
        varchar ip_address
        varchar user_agent
        timestamptz created_at
        timestamptz last_seen_at
        timestamptz expires_at
    }
    settings {
        varchar key PK
        jsonb value
        timestamptz updated_at
        varchar updated_by
    }
    customers {
        int id PK
        varchar external_id UK
        varchar provider
        varchar name
        varchar tax_id
        varchar email
        varchar phone
        varchar account_key
        jsonb aliases
        timestamptz synced_at
    }
    documents {
        int id PK
        varchar client
        int customer_id FK
        float customer_match_confidence
        varchar customer_match_method
        varchar original_filename
        text stored_path
        varchar file_hash
        varchar status
        varchar mode
        text raw_text
        jsonb ai_fields
        jsonb fields
        jsonb edited_fields
        jsonb auto_fields
        jsonb issues
        varchar batch_id
        varchar external_sync_status
        varchar external_doc_id
        float processing_seconds
        varchar created_at
        varchar approved_by
    }
    audit_log {
        int id PK
        int document_id
        varchar ts
        varchar actor
        varchar action
        jsonb details
    }
    vendors {
        varchar key PK
        varchar name
        varchar tax_id
        varchar account
        varchar category
        int learned
        varchar updated_at
    }
    batches {
        varchar id PK
        varchar created_at
        varchar created_by
        varchar formats
        varchar client
        int doc_count
        float total
        varchar status
        jsonb files
    }
    integration_runs {
        int id PK
        varchar provider
        varchar action
        varchar actor
        varchar status
        int count
        jsonb details
        varchar created_at
    }
    llm_rules {
        int id PK
        varchar name
        varchar category
        varchar applies_to
        text instruction
        int priority
        boolean enabled
        boolean is_system
        varchar created_at
        varchar updated_at
        varchar updated_by
    }
```

### 4.3 Indexes & JSONB Usage

- **Indexes:** `users(username)` unique, `sessions(user_id)`, `customers(external_id)` unique, `customers(name)`, `customers(tax_id)`, `documents(client)`, `documents(customer_id)`, `documents(file_hash)`, `documents(status)`, `documents(batch_id)`, composite `documents(status, client)`, composite `llm_rules(enabled, priority)`, and `audit_log(document_id)`.
- **JSONB Columns:** `documents.ai_fields` (immutable AI baseline), `documents.fields` (current editable values), `documents.edited_fields`, `documents.auto_fields`, `documents.issues`, `settings.value`, `customers.aliases`, `batches.files`, `audit_log.details`, `integration_runs.details`.

---

## 5. Backend Modules Deep Dive (`accounting-api`)

### 5.1 `app/main.py` — FastAPI Application & Routing

Runs inside `accounting-api` as non-root `appuser` over HTTPS (`uvicorn` on `:8443` with `/certs/accounting-api.crt` and `.key`).

- **Middleware (`security_and_logging_middleware`)**: Generates a 12-char `X-Request-ID`, logs structured JSON access lines with secret redaction, and attaches HSTS, `X-Content-Type-Options: nosniff`, `X-Frame-Options: SAMEORIGIN`, `Referrer-Policy: no-referrer`, `Permissions-Policy`, and strict CSP (`default-src 'self'; img-src 'self' data: blob:; style-src 'self'; script-src 'self'; frame-src 'self'; frame-ancestors 'self'`).
- **Endpoint Groups (57 routes):**
  - **Public / Health:** `GET /`, `GET /api/health`, `POST /api/auth/login`.
  - **Auth (session required, allowed during forced password change):** `GET /api/auth/me`, `POST /api/auth/logout`, `POST /api/auth/change-password`.
  - **n8n Service Pipeline (`Bearer N8N_SERVICE_TOKEN`):** `POST /api/ingest`, `POST /api/documents/{doc_id}/extraction`, `POST /api/documents/{doc_id}/fail`, `POST /api/documents/{doc_id}/alert`, `POST /api/service/summary/send`, `POST /api/service/warmup`.
  - **Authenticated User (`admin` or `bookkeeper`, CSRF on mutations):**
    - Documents & Review: `GET /api/documents`, `GET /api/documents/{doc_id}`, `GET /api/documents/{doc_id}/file`, `GET /api/documents/{doc_id}/audit`, `POST /api/validate`, `PATCH /api/documents/{doc_id}`, `POST /api/documents/{doc_id}/approve`, `POST /api/documents/{doc_id}/reject`, `POST /api/documents/{doc_id}/revert`, `POST /api/documents/{doc_id}/reopen`, `POST /api/approve-all-valid`.
    - Upload & Stats: `POST /api/upload`, `GET /api/stats`, `GET /api/meta`, `POST /api/summary/send`, `POST /api/warmup`.
    - Batches & Integrations: `POST /api/batches`, `GET /api/batches`, `GET /api/batches/{batch_id}/files/{name}`, `POST /api/batches/{batch_id}/reverse`, `GET /api/customers`, `POST /api/integrations/import`, `GET /api/integrations/runs`.
  - **Admin-Only (`role == "admin"`, CSRF on mutations):**
    - Users: `GET /api/users`, `POST /api/users`, `PATCH /api/users/{uid}`.
    - Settings & Ollama: `GET /api/settings`, `PUT /api/settings`, `POST /api/settings/test-email`, `GET /api/ollama/models`, `POST /api/ollama/test`.
    - Dynamic LLM Rules: `GET /api/llm-rules`, `POST /api/llm-rules`, `PATCH /api/llm-rules/{rule_id}`, `DELETE /api/llm-rules/{rule_id}`, `POST /api/llm-rules/restore-defaults`, `GET /api/llm-rules/export`, `POST /api/llm-rules/import`, `GET /api/llm-rules/preview`.
    - Connectors & Diagnostics: `POST /api/integrations/test`, `POST /api/integrations/sync-customers`, `GET /api/diagnostics/status`, `GET /api/diagnostics/bundle`, `POST /api/admin/reset`.

### 5.2 `app/extraction.py` — Document Reading, Prompting & Structured Schema

- **Document Reading (`read_document`):**
  - Verifies `%PDF` header on PDFs, extracts up to 3 pages via `pypdf`. If extracted non-whitespace text is `< min_text_chars` (default 40), falls back to `"vision"` mode using `pdf2image` (`poppler-utils`) + `Pillow` (150 DPI, resized ≤ 1400px, base64 JPEG).
  - Direct images (`.jpg`, `.jpeg`, `.png`, `.webp`, `.bmp`, `.tif`, `.tiff`) apply EXIF orientation (`ImageOps.exif_transpose`) and route directly to `"vision"`.
- **Prompt & KV-Cache Isolation (`system_prompt(mode)`):**
  - Prefixes `"MODE: TEXT_DOCUMENT_EXTRACTION."` vs `"MODE: IMAGE_VISION_EXTRACTION."` so Ollama's LCP KV cache never restores a Vision checkpoint onto a Text prompt.
  - Queries `llm_rules_store.get_active_rules(mode)` and appends enabled rules matching `applies_to IN ("both", mode)` ordered by `(priority ASC, id ASC)`, driving n8n's Ollama step dynamically without workflow changes.
- **Structured JSON Schema (`extraction_json_schema()`):**
  - Passed in Ollama's `"format"` field (with `repeat_penalty: 1.15`, `num_predict: 512`, `temperature: 0.1`). Enforces all 14 required keys (`doc_type`, `vendor_name`, `vendor_tax_id`, `customer_name`, `customer_tax_id`, `invoice_number`, `invoice_date`, `allocation_number`, `amount_before_vat`, `vat_amount`, `total`, `currency`, `expense_category`, `description`) via llama.cpp GBNF grammar so empty `{}` outputs cannot occur.
- **Normalization & Fallbacks (`normalize`):**
  - Parses dates (`YYYY-MM-DD`, `DD/MM/YYYY`, `DD.MM.YYYY`, etc.), strips currency symbols, zero-pads 8-digit Israeli IDs to 9 digits, normalizes Hebrew document types and categories, and applies deterministic regex fallbacks (`regex_fallbacks`) for ח.פ. and מספר הקצאה if omitted by the model.

### 5.3 `app/rules.py` — Israeli Regulatory Validation Engine

- **`valid_israeli_id(num)`**: Validates 9-digit Israeli company/dealer numbers (ח.פ. / ע.מ.) using the standard Luhn-variant check-digit algorithm.
- **`complete_amounts(f)`**: Computes any single missing amount (`amount_before_vat`, `vat_amount`, `total`) or splits `total` into net + VAT (using the date-effective rate) for deductible document types.
- **`validate(fields, doc_id, file_hash)`**:
  - **Required fields:** `vendor_name`, `invoice_date`, `total`, `invoice_number`, `doc_type`.
  - **Date sanity:** Rejects future dates; warns on documents older than 365 days (`old_date`).
  - **VAT deductibility:** Flags receipts or payment confirmations (`קבלה`, `אישור תשלום`) as `not_tax_invoice` (input VAT cannot be deducted).
  - **Tax ID check:** Requires valid check-digit ח.פ. on VAT-deductible invoices.
  - **VAT arithmetic:** Checks `vat ≈ net × rate(date)` (17% before 2025-01-01, 18% from 2025-01-01) and `net + vat ≈ total` within `tolerance_ils` (₪1.00).
  - **Israel Invoice Model (`missing_allocation`):** Flags VAT-deductible invoices exceeding the date-effective threshold before VAT (₪25,000 in 2024 → ₪20,000 in 2025 → ₪10,000 Jan 2026 → ₪5,000 Jun 2026) when `allocation_number` is missing; warns if present but not 9 digits.
  - **Duplicates:** Detects identical SHA-256 `file_hash` (`duplicate_file`) or matching `(vendor_tax_id|vendor_name, invoice_number)` (`duplicate`) across earlier non-rejected/non-failed documents.

### 5.4 `app/customer_matcher.py` — "לכבוד" Customer Identification

- Active **only** when `integration.provider != "file"` and the `customers` table contains synced records.
- **Matching order:**
  1. Exact 9-digit match on `customer_tax_id` (`confidence = 1.0`, `method = "tax_id"`).
  2. Normalized Hebrew fuzzy match (`difflib.SequenceMatcher` on `customer_name` against `Customer.name` and `Customer.aliases`, stripping `בע"מ` / punctuation; threshold `>= 0.72`, `method = "name"`).
- **Resolution (`apply_customer_match`):**
  - If uploaded under `זיהוי_אוטומטי` / `ללא_לקוח`, automatically assigns `document.client = matched_customer.name` and records `"client"` in `auto_fields`.
  - If uploaded into an explicit client folder that differs (`similarity < 0.75`) from the matched customer, preserves the folder client and raises a `customer_mismatch` warning for bookkeeper review.

### 5.5 `app/vendors.py`, `app/filing.py` & `app/storage.py`

- **`vendors.py`:** Keys suppliers by `"id:<tax_id>"` or `"name:<normalized>"`, assigns sequential vendor account numbers starting at `accounts.vendor_base` (default `40000`), and sets `learned=1` upon document approval so subsequent invoices from that supplier automatically inherit the office's chosen `expense_category`.
- **`filing.py` & `storage.py` (Pluggable Archive & Retention):**
  - `input_invoices/` is treated strictly as a temporary inbox: on pickup, files move immediately to `/files/processed/_processing/<id>_<name>`, compute a SHA-256 `file_hash` stored in PostgreSQL (never storing large binaries as DB `BYTEA`), and are then archived to either:
    - **`local` backend:** `/files/processed/<client>/<YYYY-MM>/<pending|approved|rejected>/YYYY-MM-DD_Vendor_AmountILS.ext` (and `_failed/` on error), locking `approved`/`exported` files read-only (`0444`, `immutable_approved: true`) to prevent accidental edits.
    - **`s3` backend (Pure-Python AWS SigV4):** Uploads verified objects to `s3://<bucket>/<prefix>/<client>/<YYYY-MM>/<status>/<hash12>_<name>` with `x-amz-meta-sha256` and deletes the temporary local copy so multiple stateless API replicas share cloud object storage with zero shared filesystem bottlenecks.
  - **`GET /api/documents/{id}/file`** supports both local `FileResponse` and `s3://` downloads with strong `ETag` (`file_hash`) + `304 Not Modified` caching.
  - **Integrity & Retention (`POST /api/storage/verify`, `POST /api/storage/retention/run`, `POST /api/service/storage/retention/run`):** Never deletes `approved`, `exported`, `ready`, or `needs_review` files (7-year statutory retention); purges expired `rejected` (default `90d`) and `failed` (default `30d`) files while keeping PostgreSQL records/audit logs intact, cleans orphaned `_processing` temp files (`24h`), and prunes empty auto-detect subfolders in `input_invoices/`.

### 5.6 `app/exporter.py` — Hashavshevet & Rivhit Journal Export

- **`journal_lines(doc)`:** Produces balanced double-entry rows (`sum(debit) == sum(credit)`):
  - Deductible invoice with VAT: Debit `expense_account` (net), Debit `1510` מע"מ תשומות (VAT), Credit `vendor_account` (total).
  - Non-deductible receipt: Debit `expense_account` (total), Credit `vendor_account` (total).
  - Credit note (`credit_note`): Reverses debit/credit directions.
- **Profiles (`config/export_profiles.yaml`):**
  - **Hashavshevet (`pair` layout):** `BATCH-YYYY-MM-NNN_hashavshevet.xlsx` (RTL sheet `תנועות`, paired debit/credit accounts per row, references & account numbers forced to Excel text format `@` to preserve leading zeros).
  - **Rivhit (`single` layout):** `BATCH-YYYY-MM-NNN_rivhit.xlsx` (RTL sheet `פקודות יומן`, one row per account line) plus `BATCH-YYYY-MM-NNN_rivhit.txt` (CP1255-encoded tab-delimited text for Rivhit desktop).
  - **Summary Report:** `BATCH-YYYY-MM-NNN_report.xlsx` color-coded by status.

### 5.7 `app/connectors/` — Pluggable Accounting Integrations

- **`base.py` (`AccountingConnector`):** Abstract interface defining `test_connection()`, `fetch_customers()`, and `import_documents(docs, journal_builder)`.
- **`simulator.py` (`DemoSimulatorConnector`):** Built-in demo target (emulating Rivhit or Hashavshevet) with 5 preconfigured Israeli businesses (including aliases for fuzzy **לכבוד** matching), verifying debit/credit balance and returning voucher IDs (`RVH-YYYYMM-0001` / `HSH-YYYYMM-0001`).
- **`rivhit.py` (`RivhitOnlineConnector`):** Calls `https://api.rivhit.co.il/online/RivhitOnlineAPI.svc` (`Customer.List`, `Document.New`) over verified HTTPS using the Fernet-decrypted `rivhit_api_token`.
- **`hashavshevet.py` (`HashavshevetCloudConnector`):** Authenticates via WizCloud `createSession`, fetches `/accounts`, validates batches via `chkBatch`, and submits via `jtransApi` over verified HTTPS.

### 5.8 `app/llm_rules_store.py`, `app/settings_store.py`, `app/security.py`, `app/emailer.py`, `app/diagnostics.py`, `app/cli.py`

- **`llm_rules_store.py`:** Seeds 6 default extraction rules (`DEFAULT_LLM_RULES`) into PostgreSQL `llm_rules` (`0002_llm_rules` migration), provides CRUD, category/scope filtering (`both`/`text`/`vision`), restore-defaults (`merge`/`replace`), audit logging, and versioned JSON export/import (`schema_version: 1`).

- **`settings_store.py`:** Seeds `config/config.yaml` into PostgreSQL `settings` (`key='main'`), maintains a thread-safe in-memory cache invalidated on `PUT /api/settings`, encrypts/decrypts `email.smtp_password`, `integration.rivhit_api_token`, and `integration.wizcloud_private_key` using `APP_ENCRYPTION_KEY` (Fernet), and redacts secrets to `"***"` in API responses and diagnostics.
- **`security.py`:** Argon2id password hashing; HMAC-SHA256 hashed session tokens stored in `sessions` (60-minute idle / 8-hour absolute TTL); constant-time CSRF (`X-CSRF-Token`) and `N8N_SERVICE_TOKEN` checks; per-account 5-failure lockout (5 min, HTTP `423`) + per-IP sliding-window rate limit (20 attempts / 5 min, HTTP `429`); RBAC dependencies (`require_user`, `require_admin`, `require_service_token`); regex + env-secret log redaction (`redact_text`).
- **`emailer.py`:** Renders RTL Hebrew HTML alert and daily summary emails (with Excel report attachments) and delivers via `smtplib.SMTP` with `STARTTLS` verified against `/certs/ca.crt`.
- **`diagnostics.py`:** Queries `http://docker-socket-proxy:2375` over isolated `ops_net`, strips Docker's 8-byte multiplexed log framing, redacts secrets, merges `data/host_info.json` with live Docker Engine, PostgreSQL, n8n, Ollama, and Python package metadata into `versions.json`, and streams an in-memory ZIP (`logs/*.log`, `versions.json`, `config_redacted.json`, `containers.json`, `recent_errors.json`).
- **`cli.py`:** Provides `python -m app.cli reset [--all]` for resetting transactional data (or full factory reset to `admin`/`admin`) from host scripts.

---

## 6. Orchestration Layer (`n8n`)

Both workflows are stored as JSON under `C:\git\ai-accounting\n8n\`, imported into n8n's PostgreSQL database, and published in n8n 3.4.3.

### 6.1 `invoice_processor.json` (Non-Blocking Parallel Enqueue Dispatcher) + `app/worker.py` Pool

1. **Watch Input Folder** (`localFileTrigger` v1): Polls `/files/input` recursively (`usePolling: true`, `awaitWriteFinish: true`) for `add` events across Windows bind mounts.
2. **Enqueue Invoice for Worker Pool** (`httpRequest` v4.2): `POST https://accounting-api:8443/api/ingest/enqueue` using n8n `httpHeaderAuth` credential `Accounting API Service Token`. Atomically creates a `queued` document record (~20ms) after moving the file into `_processing/` and hashing it (`enqueuing` -> `queued`).
3. **Parallel `invoice-worker` Pool & Hebrew OCR (`app/worker.py`, `app/pipeline.py`, `app/extraction.py`):**
   - `docker-compose.yml` launches `WORKER_REPLICAS` (default `2`) `invoice-worker` containers, each running `ThreadPoolExecutor(max_workers=WORKER_CONCURRENCY)` (default `1` thread per container = 2 parallel OS processes matching `OLLAMA_NUM_PARALLEL=2` 1:1).
   - Workers atomically claim queued invoices via PostgreSQL `SELECT ... FOR UPDATE SKIP LOCKED`, extract text (`pypdf`) or run fast Python Hebrew+English Tesseract OCR (`tesseract-ocr-heb` + `pytesseract` on scanned PDFs/images), invoke Ollama (`/api/chat` with concise structured JSON schema (`num_predict=280`, `num_ctx=2048`) on `qwen2.5:3b`, 100% GPU), automatically fall back to Vision (`gemma3:4b`) if OCR yields insufficient text or incomplete fields, apply deterministic `לכבוד` & category fallbacks, validate & archive via `storage.py`, and send instant review/failure alerts via Mailpit.
   - A leader-locked periodic housekeeping loop re-queues stalled `processing` jobs (>10 min) and sweeps any missed files in `/files/input`.

### 6.2 `daily_summary.json` (2 Nodes)

- **Daily at 18:00** (`scheduleTrigger` v1.2) → **Send Daily Summary** (`httpRequest` v4.2 calling `POST https://accounting-api:8443/api/service/summary/send` with `Accounting API Service Token`).

### 6.3 `email_imap_ingestion.json`, `email_scheduled_poll.json` & `whatsapp_ingestion.json` (Channel Triggers)

- **UI-Configured Channel Ingestion (`app/channels.py`):** Admins can configure **Email Ingestion (IMAP / Microsoft Graph OAuth2)** and **WhatsApp Ingestion (Meta Cloud API / Twilio / Evolution / Custom Webhook)** directly in **Settings**, with all secrets (`imap_password`, `graph_client_secret`, `access_token`, `webhook_secret`) Fernet-encrypted in PostgreSQL and redacted as `***` via API/logs.
- **`email_scheduled_poll.json`:** Scheduled Trigger calling `POST https://accounting-api:8443/api/service/channels/email/poll` every 5 minutes using the UI-saved Email Ingestion configuration (`{ skipped: true }` when disabled). Admins can also test or poll manually via `POST /api/channels/email/test` and `POST /api/channels/email/poll`.
- **`email_imap_ingestion.json`:** Watches a mailbox directly via n8n **IMAP** (`downloadAttachments: true`; documented drop-in swap for **Microsoft Graph / Outlook Trigger**), encodes supported invoice attachments (`PDF`/`JPG`/`PNG`/`WEBP`) to Base64 with sender/subject metadata, and posts to `POST https://accounting-api:8443/api/ingest/upload` (`source: "email"`).
- **`whatsapp_ingestion.json` & Direct Webhook (`/api/webhooks/whatsapp`):** Admins can point WhatsApp providers directly to `GET/POST https://localhost/api/webhooks/whatsapp` (validated fail-closed by `X-Webhook-Secret` or Meta `X-Hub-Signature-256` HMAC-SHA256 + `hub.verify_token` handshake + optional `allowed_numbers` filter) or route via `POST https://n8n.localhost/webhook/whatsapp-invoice` -> `/api/ingest/upload` (`source: "whatsapp"`).
- Both direct endpoints and n8n channel workflows share `_save_channel_file(...)` and `customer_matcher.match_customer_by_sender(sender)` to route attachments into `/files/input/<client>/` (or `זיהוי_אוטומטי`), letting `invoice_processor.json` process them with zero downstream changes.

---

## 7. Frontend Architecture (`static/index.html`, `app.css`, `app.js`)

- **Zero Inline JS / Zero Inline Styles:** Written in vanilla ES6+ without build tooling; strictly complies with `script-src 'self'` and `style-src 'self'` CSP headers (all event listeners attached via `addEventListener`, dynamic progress/bar widths assigned via DOM `.style.width`).
- **Session & CSRF Handling:** Checks `/api/auth/me` on load, presents the Hebrew login gate (`#loginView`) when unauthenticated, enforces the password-change dialog (`#pwModal`) when `must_change_password === true`, and attaches `X-CSRF-Token` on every `fetch` and `XMLHttpRequest` mutation.
- **6 Views:**
  1. **`📋 לוח בקרה` (Dashboard):** 6 KPI cards, top horizontal row (Drag-and-Drop upload widget with per-file `XMLHttpRequest` progress bars + category breakdown + privacy card), and a **full-width** documents table with widened `חריגים` (`min-width: 340px`) pill badges, inline cell editing (double-click), and a split-screen PDF/image review modal (live debounced `/api/validate`, smart 18% VAT recalculation, `✎`/`⚙` provenance indicators, audit timeline, reject dialog, and deep-linking via `#doc/<id>`).
  2. **`📦 אצוות וייבוא להנה"ח` (Batches & Direct Import):** One-click direct connector import panel (when active), Hashavshevet/Rivhit file batch generator, batch download & reversal table, and external sync run history.
  3. **`⚙️ הגדרות` (Admin Configuration):** Live Ollama model picker + test button, vision model, context/temperature/keep-alive, date-effective VAT & allocation threshold editors, deductible document types, accounting connector settings + test + customer sync + customer list preview, SMTP + test email, chart of accounts editor, **Email Ingestion (IMAP / Microsoft Graph + Test & Poll Now)**, **WhatsApp Ingestion (Meta Cloud / Twilio / Evolution / Custom Webhook + Secret Generator + Webhook URL + Test)**, and office/ROI settings.
  4. **`🧠 חוקי AI` (Admin AI Prompt Rules):** Filterable table of PostgreSQL-persisted LLM extraction rules, live enable/disable toggles, Add/Edit modal, Restore Defaults dialog, JSON Export/Import (`merge` or `replace`), and Live System Prompt Preview (`Text` vs `Vision`).
  5. **`👥 משתמשים` (Admin User Management):** Create users (`admin`/`bookkeeper`), activate/deactivate, reset passwords (re-enforcing `must_change_password`).
  6. **`🩺 מערכת ולוגים` (Admin System & Diagnostics):** Live container health cards, host/runtime version banner, log time-window selector (`6h`/`24h`/`72h`), and one-click Diagnostics ZIP download.

---

## 8. Security Architecture & Threat Mitigations

### 8.1 PKI & Transport Encryption

Generated idempotently by `scripts/init_security.py`:
- **Root CA:** `certs/ca.crt` + `certs/ca.key` (RSA-4096, 10-year validity, `CN=AI Accounting Demo Local CA`). Installed into Windows Current User Trusted Root store via `install_ca.bat`.
- **Leaf Certificates:** 825-day RSA-2048 certs with `extendedKeyUsage=serverAuth` and exact SANs for `caddy`, `accounting-api`, `postgres`, `n8n`, and `mailpit`.

| Link | Protocol & Verification |
|---|---|
| Browser → Caddy | HTTPS (TLS 1.2/1.3, HTTP `:80` redirects permanently to HTTPS, HSTS) |
| Caddy → `accounting-api` / `n8n` / `mailpit` | HTTPS verified against `/certs/ca.crt` |
| `accounting-api` → `postgres-db` | PostgreSQL TLS (`sslmode=verify-full`, `sslrootcert=/certs/ca.crt`) |
| `n8n-demo` → `postgres-db` | PostgreSQL TLS (`DB_POSTGRESDB_SSL_ENABLED=true`, `DB_POSTGRESDB_SSL_CA_FILE=/certs/ca.crt`) |
| `n8n-demo` / `accounting-api` → Ollama | HTTPS via `https://ollama-tls:11435` verified against `/certs/ca.crt` (`NODE_EXTRA_CA_CERTS` / `SSL_CERT_FILE`) |
| `accounting-api` → `mailpit` | SMTP `STARTTLS` verified against `/certs/ca.crt` (`MP_SMTP_REQUIRE_STARTTLS=true`) |
| `n8n-demo` → `accounting-api` | HTTPS + constant-time `Authorization: Bearer <N8N_SERVICE_TOKEN>` |

### 8.2 Application & Container Controls

| Threat | Mitigation |
|---|---|
| Credential stuffing / brute force | Argon2id password hashes; 5-attempt account lockout (5 min, `423`); 20/5m IP sliding-window rate limit (`429`) |
| Weak default credentials | `admin`/`admin` seeded with `must_change_password=true`; all non-auth APIs return `403` until changed |
| Session hijacking / CSRF | HMAC-SHA256 hashed DB sessions; `HttpOnly; Secure; SameSite=Strict` cookies; `X-CSRF-Token` checked via `hmac.compare_digest` |
| Privilege escalation | `require_admin` dependency on settings, users, Ollama admin, customer sync, diagnostics, reset |
| XSS / Clickjacking | Strict `Content-Security-Policy`, `X-Frame-Options: SAMEORIGIN`, HTML escaping (`esc()`) in UI |
| SQL Injection | SQLAlchemy 2 ORM parameterized queries throughout |
| Malicious file uploads / Path traversal | Extension allowlist, 15 MB limit, magic-byte inspection (`%PDF-`, JPEG/PNG/WEBP), filename sanitization, `.resolve()` containment checks |
| Secret leakage | Secrets stored in `.env` (gitignored); integration/SMTP secrets Fernet-encrypted in DB; redacted from API responses, JSON logs, and Diagnostics ZIP |
| Container / Docker socket escape | `accounting-api` runs as non-root `appuser`; `docker-socket-proxy` exposes read-only container/log/version endpoints only (`POST=0`, `EXEC=0`) |

---

## 9. Operations & Scalability Path

### 9.1 Operational Scripts

- **`install_ca.bat`**: One-time Windows Current User root CA trust registration (`certutil -user -addstore Root`).
- **`start_demo.bat` / `start_demo.ps1`**: Bootstraps `.env`/certs if missing, runs `scripts/collect_host_info.ps1`, auto-detects NVIDIA GPU support via `docker-compose.gpu.yml` (falling back cleanly to CPU if absent), launches `docker compose up -d`, waits for API health, warms up the Ollama model, and opens `https://localhost`, `https://n8n.localhost`, and `https://mail.localhost`.
- **`reset_demo.bat` / `reset_demo.ps1`**: Clears PostgreSQL tables (optionally `--all` via `-ResetAll` to reset users/settings), wipes `input_invoices` & `processed_invoices`, clears Mailpit over TLS, warms up Ollama, and optionally `-Preload`s the synthetic dataset (`scripts/generate_samples.py`).
- **`scripts/backup_db.ps1` & `scripts/restore_db.ps1`**: Run immediate verified TLS `pg_dump -Fc` backups (`backups/<db>_<ts>.dump` + `.sha256`) or safely restore an archive into `accounting` or `n8n` with SHA-256 verification.

### 9.2 Implemented Production Office Scaling

- **GPU Acceleration, Python Hebrew OCR & Parallel Worker Pool (`docker-compose.gpu.yml` + `invoice-worker`, Implemented):** Automatically enabled by `start_demo.ps1` when an NVIDIA GPU is exposed in Docker. Runs **`qwen2.5:3b`** (`100% GPU` on 4 GB VRAM) with a **concise structured JSON schema (`num_predict=280`, `num_ctx=2048`)** plus deterministic `לכבוד` & `infer_category_fallback` helpers, and **Python Tesseract Hebrew OCR (`heb+eng`)** for scanned PDFs/receipt photos with automatic fallback to **`gemma3:4b` Vision** when OCR is insufficient (`OLLAMA_FLASH_ATTENTION=1`, `OLLAMA_KV_CACHE_TYPE=q8_0`, `OLLAMA_NUM_PARALLEL=2`). Two `invoice-worker` processes (`WORKER_REPLICAS=2 × WORKER_CONCURRENCY=1`) claim jobs via PostgreSQL `FOR UPDATE SKIP LOCKED` with automatic CPU fallback on Vision CUDA OOM.
- **Horizontal API & Worker Scaling (Implemented):**
  - `docker-compose.yml` scales both `accounting-api` (`API_REPLICAS=2`) and `invoice-worker` (`WORKER_REPLICAS=2`, `WORKER_CONCURRENCY=1`) independently.
  - `infra/caddy/Caddyfile` uses `dynamic a accounting-api 8443` with round-robin balancing, active `/api/health` checks (including PostgreSQL `SELECT 1`), and TLS SNI verification (`tls_server_name accounting-api`) with zero sticky sessions.
  - PostgreSQL advisory locks synchronize concurrent Alembic migrations (`8421001` in `alembic/env.py`) and FastAPI lifespan seeding (`8421002` in `app/main.py`).
  - `settings_store.py` polls `Setting.updated_at` (`2s` TTL) so UI configuration changes propagate across replicas automatically, while `security.py` enforces DB-backed sessions and PostgreSQL `audit_log` rate limiting across all replicas.
- **Managed HA PostgreSQL & Coordinated DB + Archive Backups (Implemented):**
  - **`pg-backup` Sidecar (`infra/postgres/backup.sh`):** Runs scheduled TLS-verified `pg_dump -Fc` backups of both `accounting` and `n8n` **plus** `tar -czf` snapshots of `/files/processed` (`archive_YYYYMMDD_HHMMSS.tar.gz`, when `BACKUP_INCLUDE_ARCHIVE=true`), verifies both with `pg_restore --list` / `tar -tzf` and `.sha256` checksums, and prunes archives after `BACKUP_RETENTION_DAYS` (default `14`). Active replicas, archive disk stats, inbox stuck-file warnings, and latest DB + file backups are visible in **`🩺 מערכת ולוגים` / System & Logs** (`GET /api/diagnostics/status`, `GET /api/admin/backups`, `GET /api/storage/stats`).
  - **Daily Archive Retention Workflow (`n8n/storage_retention_daily.json`):** Runs daily at 03:00 (`POST /api/service/storage/retention/run`) to enforce configurable retention rules without touching statutory 7-year approved documents.
  - **Managed Cloud PostgreSQL Override (`docker-compose.managed-db.yml` + `.env.production.example`):** Swaps out local `postgres-db` for AWS RDS / Azure Flexible Server / GCP Cloud SQL by setting `DATABASE_URL` (auto-normalized from `postgresql://` / `postgres://` to `postgresql+psycopg://`), `POSTGRES_*` / `N8N_POSTGRES_*`, and mounting `./certs/managed-ca.crt`.
- **Direct Mail (IMAP / Graph) & WhatsApp Ingestion (Implemented):**
  - **UI-Configured & Fernet-Encrypted Channels (`app/channels.py`, `settings_store.py`):** Configured directly in Dashboard Settings (`channels.email_ingest` and `channels.whatsapp`), with `test_email_channel`, `poll_email_channel` (on-demand via `POST /api/channels/email/poll` or n8n schedule via `POST /api/service/channels/email/poll`), and direct Meta/Twilio/Evolution/Custom WhatsApp webhook endpoints (`GET/POST /api/webhooks/whatsapp`).
  - `POST /api/ingest/upload` (Bearer-token authenticated) and direct channels share `_save_channel_file(...)` to validate attachments (allowed extensions, 15 MB cap, magic-byte inspection), resolve target client folders by explicit override or `customer_matcher.match_customer_by_sender(sender)` (email / phone tail match), atomically write into `/files/input/<client>/`, and audit `ingested_email` / `ingested_whatsapp` / `ingested_api` events.
  - Ready-to-configure n8n workflows live at `n8n/email_scheduled_poll.json`, `n8n/email_imap_ingestion.json`, and `n8n/whatsapp_ingestion.json`.
