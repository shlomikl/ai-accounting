#!/bin/sh
set -e
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<-EOSQL
  CREATE USER accounting_app WITH PASSWORD '${ACCOUNTING_DB_PASSWORD}';
  CREATE DATABASE accounting OWNER accounting_app;
  REVOKE ALL ON DATABASE accounting FROM PUBLIC;
  GRANT ALL PRIVILEGES ON DATABASE accounting TO accounting_app;

  CREATE USER n8n_app WITH PASSWORD '${N8N_DB_PASSWORD}';
  CREATE DATABASE n8n OWNER n8n_app;
  REVOKE ALL ON DATABASE n8n FROM PUBLIC;
  GRANT ALL PRIVILEGES ON DATABASE n8n TO n8n_app;
EOSQL

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "accounting" <<-EOSQL
  ALTER SCHEMA public OWNER TO accounting_app;
  GRANT ALL ON SCHEMA public TO accounting_app;
EOSQL

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "n8n" <<-EOSQL
  ALTER SCHEMA public OWNER TO n8n_app;
  GRANT ALL ON SCHEMA public TO n8n_app;
EOSQL
