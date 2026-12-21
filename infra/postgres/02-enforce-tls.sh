#!/bin/sh
set -eu

PGDATA_DIR="${PGDATA:-/var/lib/postgresql/data}"
HBA="$PGDATA_DIR/pg_hba.conf"

cat > "$HBA" <<'EOF'
# TYPE  DATABASE        USER            ADDRESS                 METHOD
local   all             all                                     scram-sha-256

# Localhost loopback (host machine -> 127.0.0.1:5432, TLS mandatory)
hostssl accounting      accounting_app  127.0.0.1/32            scram-sha-256
hostssl accounting      accounting_app  ::1/128                 scram-sha-256
hostssl accounting      accounting_ro   127.0.0.1/32            scram-sha-256
hostssl accounting      accounting_ro   ::1/128                 scram-sha-256
hostssl n8n             n8n_app         127.0.0.1/32            scram-sha-256
hostssl n8n             n8n_app         ::1/128                 scram-sha-256
hostssl all             postgres        127.0.0.1/32            scram-sha-256
hostssl all             postgres        ::1/128                 scram-sha-256

# Internal Docker private bridge subnets only (never 0.0.0.0/0, TLS mandatory)
hostssl accounting      accounting_app  10.0.0.0/8              scram-sha-256
hostssl accounting      accounting_app  172.16.0.0/12           scram-sha-256
hostssl accounting      accounting_app  192.168.0.0/16          scram-sha-256
hostssl accounting      accounting_ro   10.0.0.0/8              scram-sha-256
hostssl accounting      accounting_ro   172.16.0.0/12           scram-sha-256
hostssl accounting      accounting_ro   192.168.0.0/16          scram-sha-256
hostssl n8n             n8n_app         10.0.0.0/8              scram-sha-256
hostssl n8n             n8n_app         172.16.0.0/12           scram-sha-256
hostssl n8n             n8n_app         192.168.0.0/16          scram-sha-256
hostssl all             postgres        10.0.0.0/8              scram-sha-256
hostssl all             postgres        172.16.0.0/12           scram-sha-256
hostssl all             postgres        192.168.0.0/16          scram-sha-256
EOF

chown postgres:postgres "$HBA"
chmod 600 "$HBA"
