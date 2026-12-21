#!/bin/sh
set -e
mkdir -p /var/lib/postgresql/certs
cp /certs-ro/postgres.crt /var/lib/postgresql/certs/postgres.crt
cp /certs-ro/postgres.key /var/lib/postgresql/certs/postgres.key
cp /certs-ro/ca.crt /var/lib/postgresql/certs/ca.crt
chown -R postgres:postgres /var/lib/postgresql/certs
chmod 600 /var/lib/postgresql/certs/postgres.key
chmod 644 /var/lib/postgresql/certs/postgres.crt /var/lib/postgresql/certs/ca.crt

# Re-apply hardened pg_hba.conf on existing initialized data volumes too
PGDATA_DIR="${PGDATA:-/var/lib/postgresql/data}"
if [ -f "$PGDATA_DIR/PG_VERSION" ] && [ -f /docker-entrypoint-initdb.d/02-enforce-tls.sh ]; then
  /bin/sh /docker-entrypoint-initdb.d/02-enforce-tls.sh
fi

exec docker-entrypoint.sh postgres \
  -c ssl=on \
  -c ssl_cert_file=/var/lib/postgresql/certs/postgres.crt \
  -c ssl_key_file=/var/lib/postgresql/certs/postgres.key \
  -c ssl_ca_file=/var/lib/postgresql/certs/ca.crt \
  -c ssl_min_protocol_version=TLSv1.2 \
  -c password_encryption=scram-sha-256
