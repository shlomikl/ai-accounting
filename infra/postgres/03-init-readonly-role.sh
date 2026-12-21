#!/bin/sh
set -eu

if [ -z "${ACCOUNTING_RO_PASSWORD:-}" ]; then
  echo "[03-init-readonly-role] ACCOUNTING_RO_PASSWORD is empty; skipping."
  exit 0
fi

PGUSER_ADMIN="${POSTGRES_USER:-postgres}"
if [ -z "${PGPASSWORD:-}" ] && [ -n "${POSTGRES_PASSWORD:-}" ]; then
  export PGPASSWORD="$POSTGRES_PASSWORD"
fi

psql -v ON_ERROR_STOP=1 --username "$PGUSER_ADMIN" --dbname "$PGUSER_ADMIN" -v ro_pass="$ACCOUNTING_RO_PASSWORD" <<'EOSQL'
SELECT CASE
  WHEN EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'accounting_ro')
    THEN format('ALTER ROLE accounting_ro WITH PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT LOGIN;', :'ro_pass')
  ELSE
    format('CREATE ROLE accounting_ro WITH PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT LOGIN;', :'ro_pass')
END \gexec

ALTER ROLE accounting_ro SET default_transaction_read_only = on;
ALTER ROLE accounting_ro SET statement_timeout = '10s';
GRANT CONNECT ON DATABASE accounting TO accounting_ro;
EOSQL

psql -v ON_ERROR_STOP=1 --username "$PGUSER_ADMIN" --dbname "accounting" <<'EOSQL'
GRANT USAGE ON SCHEMA public TO accounting_ro;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
REVOKE CREATE ON SCHEMA public FROM accounting_ro;

DO $$
DECLARE
  tbl TEXT;
  safe_tables TEXT[] := ARRAY[
    'documents',
    'customers',
    'vendors',
    'batches',
    'audit_log',
    'integration_runs',
    'llm_rules',
    'alembic_version'
  ];
BEGIN
  FOREACH tbl IN ARRAY safe_tables LOOP
    IF to_regclass('public.' || tbl) IS NOT NULL THEN
      EXECUTE format('REVOKE ALL ON TABLE public.%I FROM accounting_ro;', tbl);
      EXECUTE format('GRANT SELECT ON TABLE public.%I TO accounting_ro;', tbl);
    END IF;
  END LOOP;

  IF to_regclass('public.users') IS NOT NULL THEN
    REVOKE ALL ON TABLE public.users FROM accounting_ro;
    GRANT SELECT (
      id, username, display_name, role, is_active,
      must_change_password, failed_attempts, locked_until,
      created_at, last_login_at
    ) ON TABLE public.users TO accounting_ro;
  END IF;

  IF to_regclass('public.sessions') IS NOT NULL THEN
    REVOKE ALL ON TABLE public.sessions FROM accounting_ro;
  END IF;

  IF to_regclass('public.settings') IS NOT NULL THEN
    REVOKE ALL ON TABLE public.settings FROM accounting_ro;
    EXECUTE 'CREATE OR REPLACE VIEW public.settings_metadata AS SELECT key, updated_at, updated_by FROM public.settings;';
    EXECUTE 'ALTER VIEW public.settings_metadata OWNER TO accounting_app;';
    REVOKE ALL ON TABLE public.settings_metadata FROM PUBLIC;
    GRANT SELECT ON TABLE public.settings_metadata TO accounting_app, accounting_ro;
  END IF;
END
$$;
EOSQL
