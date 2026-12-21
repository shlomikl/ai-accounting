"""Read-only PostgreSQL MCP server for AI Accounting Demo (TLS verify-full + accounting_ro)."""
from __future__ import annotations

import json
import logging
import os
import re
import sys
import time
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
from psycopg.rows import dict_row
from mcp.server.fastmcp import FastMCP

# Send ALL diagnostics strictly to stderr so stdout stays pure JSON-RPC
logging.basicConfig(
    level=logging.INFO,
    stream=sys.stderr,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
log = logging.getLogger("mcp-postgres-ro")

mcp = FastMCP("ai-accounting-postgres-ro")

DEFAULT_ENV_FILE = r"C:\git\ai-accounting\.env"
DEFAULT_CA_CERT = r"C:\git\ai-accounting\certs\ca.crt"
MAX_ROWS_CAP = 500
STATEMENT_TIMEOUT_MS = 10000

_ENC_SECRET_RE = re.compile(r"enc:[A-Za-z0-9_\-=]+")
_FORBIDDEN_KEYWORDS = {
    "INSERT", "UPDATE", "DELETE", "DROP", "ALTER", "TRUNCATE", "CREATE",
    "GRANT", "REVOKE", "COPY", "CALL", "DO", "VACUUM", "MERGE", "LOCK",
    "SET", "RESET", "REINDEX", "CLUSTER", "COMMENT", "SECURITY", "EXECUTE",
    "PREPARE", "DEALLOCATE", "BEGIN", "COMMIT", "ROLLBACK", "SAVEPOINT",
}


def _load_password() -> str:
    direct = os.environ.get("PG_PASSWORD", "").strip() or os.environ.get("ACCOUNTING_RO_PASSWORD", "").strip()
    if direct:
        return direct
    env_file = Path(os.environ.get("PG_ENV_FILE", DEFAULT_ENV_FILE))
    if not env_file.exists():
        raise RuntimeError(f"PG_ENV_FILE not found: {env_file}")
    for line in env_file.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("ACCOUNTING_RO_PASSWORD="):
            pw = stripped.split("=", 1)[1].strip().strip('"').strip("'")
            if pw:
                return pw
    raise RuntimeError(f"ACCOUNTING_RO_PASSWORD not configured in {env_file}")


def _connect() -> psycopg.Connection:
    host = os.environ.get("PG_HOST", "127.0.0.1").strip() or "127.0.0.1"
    port = int(os.environ.get("PG_PORT", "5432"))
    dbname = os.environ.get("PG_DATABASE", "accounting").strip() or "accounting"
    user = os.environ.get("PG_USER", "accounting_ro").strip() or "accounting_ro"
    sslrootcert = os.environ.get("PG_SSLROOTCERT", DEFAULT_CA_CERT).strip() or DEFAULT_CA_CERT
    password = _load_password()

    return psycopg.connect(
        host=host,
        port=port,
        dbname=dbname,
        user=user,
        password=password,
        sslmode="verify-full",
        sslrootcert=sslrootcert,
        connect_timeout=5,
        options=f"-c default_transaction_read_only=on -c statement_timeout={STATEMENT_TIMEOUT_MS}",
        row_factory=dict_row,
    )


def _strip_comments_and_literals(sql: str) -> tuple[str, bool]:
    """Return SQL with comments stripped and string/quoted identifiers replaced by spaces, plus multi-statement flag."""
    out: list[str] = []
    i = 0
    n = len(sql)
    in_sq = False
    in_dq = False
    in_line_comment = False
    in_block_comment = False
    has_inner_semicolon = False

    while i < n:
        ch = sql[i]
        nxt = sql[i + 1] if i + 1 < n else ""

        if in_line_comment:
            if ch == "\n":
                in_line_comment = False
                out.append(" ")
            i += 1
            continue
        if in_block_comment:
            if ch == "*" and nxt == "/":
                in_block_comment = False
                out.append(" ")
                i += 2
            else:
                i += 1
            continue
        if in_sq:
            if ch == "'" and nxt == "'":
                i += 2
            elif ch == "'":
                in_sq = False
                out.append(" ")
                i += 1
            else:
                i += 1
            continue
        if in_dq:
            if ch == '"' and nxt == '"':
                i += 2
            elif ch == '"':
                in_dq = False
                out.append(" ")
                i += 1
            else:
                i += 1
            continue

        if ch == "-" and nxt == "-":
            in_line_comment = True
            i += 2
            continue
        if ch == "/" and nxt == "*":
            in_block_comment = True
            i += 2
            continue
        if ch == "'":
            in_sq = True
            out.append(" ")
            i += 1
            continue
        if ch == '"':
            in_dq = True
            out.append(" ")
            i += 1
            continue
        if ch == "$":
            # Reject PostgreSQL dollar-quoted blocks in ad-hoc readonly tool queries
            raise ValueError("Dollar-quoted strings ($$) are not permitted in read-only queries.")
        if ch == ";":
            tail = sql[i + 1:].strip()
            if tail:
                has_inner_semicolon = True
            i += 1
            continue

        out.append(ch)
        i += 1

    return "".join(out), has_inner_semicolon


def _validate_readonly_sql(sql: str) -> str:
    raw = (sql or "").strip()
    if not raw:
        raise ValueError("SQL query must not be empty.")
    stripped, multi = _strip_comments_and_literals(raw)
    if multi:
        raise ValueError("Multiple SQL statements are not allowed; provide a single SELECT/WITH/SHOW/EXPLAIN query.")

    tokens = re.findall(r"[A-Za-z_][A-Za-z0-9_]*", stripped.upper())
    if not tokens:
        raise ValueError("No valid SQL keywords found.")

    first = tokens[0]
    if first not in ("SELECT", "WITH", "SHOW", "EXPLAIN"):
        raise ValueError(f"Only SELECT, WITH, SHOW, or EXPLAIN queries are permitted (got {first}).")
    if first == "EXPLAIN" and "ANALYZE" in tokens[1:4]:
        raise ValueError("EXPLAIN ANALYZE is not permitted; use plain EXPLAIN.")

    bad = [t for t in tokens if t in _FORBIDDEN_KEYWORDS]
    if bad:
        raise ValueError(f"Forbidden SQL keyword(s) in read-only query: {', '.join(sorted(set(bad)))}")

    # Strip trailing semicolon cleanly
    return raw.rstrip().rstrip(";").strip()


def _sanitize_value(val: Any) -> Any:
    if val is None or isinstance(val, (bool, int, float)):
        return val
    if isinstance(val, Decimal):
        return float(val)
    if isinstance(val, (datetime, date)):
        return val.isoformat()
    if isinstance(val, UUID):
        return str(val)
    if isinstance(val, (bytes, bytearray, memoryview)):
        return f"<{len(val)} bytes>"
    if isinstance(val, dict):
        return {str(k): _sanitize_value(v) for k, v in val.items()}
    if isinstance(val, (list, tuple)):
        return [_sanitize_value(v) for v in val]
    s = str(val)
    return _ENC_SECRET_RE.sub("enc:***", s)


def _json_dumps(data: Any) -> str:
    return json.dumps(_sanitize_value(data), ensure_ascii=False, indent=2)


def _fetch_accessible_tables(conn: psycopg.Connection) -> list[dict[str, Any]]:
    sql = """
        SELECT
            c.relname AS name,
            CASE c.relkind
                WHEN 'r' THEN 'table'
                WHEN 'p' THEN 'partitioned_table'
                WHEN 'v' THEN 'view'
                WHEN 'm' THEN 'materialized_view'
                ELSE c.relkind::text
            END AS kind,
            COALESCE(s.n_live_tup, 0)::bigint AS estimated_rows,
            CASE WHEN c.relkind IN ('r', 'p') THEN pg_total_relation_size(c.oid)::bigint ELSE 0 END AS total_bytes
        FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        LEFT JOIN pg_stat_user_tables s ON s.relid = c.oid
        WHERE n.nspname = 'public'
          AND c.relkind IN ('r', 'p', 'v', 'm')
          AND (
            has_table_privilege(current_user, c.oid, 'SELECT')
            OR EXISTS (
              SELECT 1 FROM pg_attribute a
              WHERE a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped
                AND has_column_privilege(current_user, c.oid, a.attnum, 'SELECT')
            )
          )
        ORDER BY c.relname;
    """
    with conn.cursor() as cur:
        cur.execute(sql)
        return [dict(r) for r in cur.fetchall()]


@mcp.tool()
def list_tables() -> str:
    """List tables and views in the accounting database that accounting_ro can query."""
    with _connect() as conn:
        rows = _fetch_accessible_tables(conn)
    return _json_dumps({"database": "accounting", "role": "accounting_ro", "tables": rows})


@mcp.tool()
def describe_table(table_name: str) -> str:
    """Inspect accessible columns, types, nullability, defaults, and indexes for a public table or view."""
    tname = (table_name or "").strip().split(".")[-1].strip('"')
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", tname):
        raise ValueError("Invalid table name.")

    col_sql = """
        SELECT
            a.attname AS column_name,
            format_type(a.atttypid, a.atttypmod) AS data_type,
            NOT a.attnotnull AS nullable,
            pg_get_expr(ad.adbin, ad.adrelid) AS column_default
        FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        JOIN pg_attribute a ON a.attrelid = c.oid
        LEFT JOIN pg_attrdef ad ON ad.adrelid = c.oid AND ad.adnum = a.attnum
        WHERE n.nspname = 'public'
          AND c.relname = %s
          AND a.attnum > 0
          AND NOT a.attisdropped
          AND has_column_privilege(current_user, c.oid, a.attnum, 'SELECT')
        ORDER BY a.attnum;
    """
    idx_sql = """
        SELECT indexname, indexdef
        FROM pg_indexes
        WHERE schemaname = 'public' AND tablename = %s
        ORDER BY indexname;
    """
    with _connect() as conn:
        with conn.cursor() as cur:
            cur.execute(col_sql, (tname,))
            cols = [dict(r) for r in cur.fetchall()]
            if not cols:
                raise PermissionError(f"Table or view '{tname}' does not exist or is not accessible to accounting_ro.")
            cur.execute(idx_sql, (tname,))
            idxs = [dict(r) for r in cur.fetchall()]

    return _json_dumps({"table": tname, "columns": cols, "indexes": idxs})


@mcp.tool()
def run_readonly_query(sql: str, max_rows: int = 100) -> str:
    """Execute a read-only SQL query (SELECT, WITH, SHOW, EXPLAIN) against the accounting DB."""
    clean_sql = _validate_readonly_sql(sql)
    limit = min(max(int(max_rows or 100), 1), MAX_ROWS_CAP)

    t0 = time.monotonic()
    with _connect() as conn:
        with conn.transaction():
            with conn.cursor() as cur:
                cur.execute("SET LOCAL TRANSACTION READ ONLY;")
                cur.execute(clean_sql)
                columns = [desc.name for desc in (cur.description or [])]
                fetched = cur.fetchmany(limit + 1) if cur.description else []
    elapsed_ms = round((time.monotonic() - t0) * 1000, 1)

    truncated = len(fetched) > limit
    rows = fetched[:limit]
    return _json_dumps({
        "columns": columns,
        "rows": rows,
        "row_count": len(rows),
        "truncated": truncated,
        "max_rows": limit,
        "execution_ms": elapsed_ms,
    })


@mcp.tool()
def get_invoice_summary(
    client: str | None = None,
    status: str | None = None,
    limit: int = 50,
) -> str:
    """Return recent parsed invoices with extracted vendor, customer, VAT, total, and issue counts."""
    lim = min(max(int(limit or 50), 1), 200)
    clauses: list[str] = []
    params: list[Any] = []
    if client and client.strip():
        clauses.append("d.client = %s")
        params.append(client.strip())
    if status and status.strip():
        clauses.append("d.status = %s")
        params.append(status.strip())
    where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    params.append(lim)

    sql = f"""
        SELECT
            d.id,
            d.client,
            d.status,
            d.original_filename,
            d.mode,
            d.fields->>'doc_type' AS doc_type,
            d.fields->>'vendor_name' AS vendor_name,
            d.fields->>'vendor_tax_id' AS vendor_tax_id,
            d.fields->>'customer_name' AS customer_name,
            d.fields->>'invoice_number' AS invoice_number,
            d.fields->>'invoice_date' AS invoice_date,
            d.fields->>'expense_category' AS expense_category,
            NULLIF(d.fields->>'net_amount', '')::numeric AS net_amount,
            NULLIF(d.fields->>'vat_amount', '')::numeric AS vat_amount,
            NULLIF(d.fields->>'total', '')::numeric AS total,
            jsonb_array_length(COALESCE(d.issues, '[]'::jsonb)) AS issues_count,
            d.batch_id,
            d.external_sync_status,
            d.created_at,
            d.approved_by,
            d.approved_at
        FROM public.documents d
        {where_sql}
        ORDER BY d.id DESC
        LIMIT %s;
    """
    with _connect() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            rows = [dict(r) for r in cur.fetchall()]
    return _json_dumps({"count": len(rows), "invoices": rows})


@mcp.tool()
def get_table_stats() -> str:
    """Return high-level counts across documents (by status), customers, vendors, batches, llm_rules, and audit_log."""
    with _connect() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT status, COUNT(*)::bigint AS count FROM public.documents GROUP BY status ORDER BY count DESC;")
            docs_by_status = {r["status"]: r["count"] for r in cur.fetchall()}

            counts: dict[str, int] = {}
            for tbl in ("documents", "customers", "vendors", "batches", "llm_rules", "audit_log", "integration_runs"):
                cur.execute(f"SELECT COUNT(*)::bigint AS c FROM public.{tbl};")
                counts[tbl] = int(cur.fetchone()["c"])

    return _json_dumps({"documents_by_status": docs_by_status, "table_counts": counts})


@mcp.resource("postgres://accounting/schema")
def schema_resource() -> str:
    """Human- and LLM-readable schema overview of all accounting tables/views accessible to accounting_ro."""
    col_sql = """
        SELECT
            c.relname AS table_name,
            c.relkind AS kind,
            a.attname AS column_name,
            format_type(a.atttypid, a.atttypmod) AS data_type,
            NOT a.attnotnull AS nullable
        FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        JOIN pg_attribute a ON a.attrelid = c.oid
        WHERE n.nspname = 'public'
          AND c.relkind IN ('r', 'p', 'v', 'm')
          AND a.attnum > 0
          AND NOT a.attisdropped
          AND has_column_privilege(current_user, c.oid, a.attnum, 'SELECT')
        ORDER BY c.relname, a.attnum;
    """
    grouped: dict[str, list[str]] = {}
    with _connect() as conn:
        with conn.cursor() as cur:
            cur.execute(col_sql)
            for r in cur.fetchall():
                label = f"{r['table_name']} ({'view' if r['kind'] == 'v' else 'table'})"
                null_s = "NULL" if r["nullable"] else "NOT NULL"
                grouped.setdefault(label, []).append(f"  - {r['column_name']}: {r['data_type']} {null_s}")

    lines = ["# AI Accounting PostgreSQL Schema (Read-Only: accounting_ro)", ""]
    for tbl, cols in grouped.items():
        lines.append(f"## {tbl}")
        lines.extend(cols)
        lines.append("")
    return "\n".join(lines)


if __name__ == "__main__":
    mcp.run()
