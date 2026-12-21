# AI Accounting Read-Only PostgreSQL MCP Server

A local **stdio MCP server** providing safe, read-only SQL and schema inspection for the `accounting` PostgreSQL 16 database (`127.0.0.1:5432`).

## Security Model (Defense in Depth)

1. **Loopback + TLS (`verify-full`):** Connects exclusively to `127.0.0.1:5432` using [ca.crt](file:///c:/git/ai-accounting/certs/ca.crt) (`sslmode=verify-full`) and `scram-sha-256`.
2. **Least-Privilege PostgreSQL Role (`accounting_ro`):**
   - `NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT` with `default_transaction_read_only = on` and `statement_timeout = 10s`.
   - Granted `SELECT` on operational tables (`documents`, `customers`, `vendors`, `batches`, `audit_log`, `integration_runs`, `llm_rules`, `alembic_version`).
   - Column-level `SELECT` on `users` excluding `password_hash`.
   - No access to `sessions` or raw `settings` (exposes safe `settings_metadata` view only).
3. **Application SQL Guard:** Rejects multi-statement queries, non-`SELECT`/`WITH`/`SHOW`/`EXPLAIN` commands, DML/DDL keywords, and caps result rows (`max_rows <= 500`), while redacting any `enc:...` ciphertexts in output.

## Available MCP Tools & Resource

- **`list_tables()`** — List accessible tables/views, row estimates, and sizes.
- **`describe_table(table_name)`** — Inspect accessible columns, types, nullability, defaults, and indexes.
- **`run_readonly_query(sql, max_rows=100)`** — Run a validated read-only SQL query and return structured JSON + execution time.
- **`get_invoice_summary(client, status, limit)`** — Query parsed invoices with extracted JSONB fields (`vendor_name`, `customer_name`, `net_amount`, `vat_amount`, `total`, `issues_count`).
- **`get_table_stats()`** — Quick row counts across `documents` (by status) and core tables.
- **`postgres://accounting/schema`** (Resource) — Live schema overview for `accounting_ro`.

## Setup

The Python virtual environment is pre-created at `C:\git\ai-accounting\mcp-postgres-ro\.venv`:

```powershell
cd C:\git\ai-accounting\mcp-postgres-ro
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

Registered globally in Antigravity at `C:\Users\shlomikl\.gemini\config\mcp_config.json` without any hardcoded password (reads `ACCOUNTING_RO_PASSWORD` at runtime from `C:\git\ai-accounting\.env`).
