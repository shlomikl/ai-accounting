#!/bin/sh
set -eu

BACKUP_DIR="${BACKUP_DIR:-/backups}"
RETENTION_DAYS="${BACKUP_RETENTION_DAYS:-14}"
DBS="${BACKUP_DATABASES:-accounting n8n}"
INCLUDE_ARCHIVE="${BACKUP_INCLUDE_ARCHIVE:-true}"
ARCHIVE_SRC="${ARCHIVE_SRC:-/files/processed}"
TS="$(date +%Y%m%d_%H%M%S)"

export PGHOST="${POSTGRES_HOST:-postgres}"
export PGPORT="${POSTGRES_PORT:-5432}"
export PGUSER="${POSTGRES_BACKUP_USER:-postgres}"
export PGPASSWORD="${POSTGRES_SUPER_PASSWORD}"
export PGSSLMODE="${POSTGRES_SSLMODE:-verify-full}"
export PGSSLROOTCERT="${POSTGRES_SSLROOTCERT:-/certs/ca.crt}"

mkdir -p "$BACKUP_DIR"

for db in $DBS; do
  out="$BACKUP_DIR/${db}_${TS}.dump"
  tmp="${out}.tmp"
  echo "[pg-backup] Dumping ${db} from ${PGHOST}:${PGPORT} (sslmode=${PGSSLMODE})..."
  pg_dump -Fc --no-owner --no-privileges -d "$db" -f "$tmp"
  pg_restore --list "$tmp" >/dev/null
  mv "$tmp" "$out"
  chmod 644 "$out"
  (cd "$BACKUP_DIR" && sha256sum "$(basename "$out")" > "${out}.sha256")
  echo "[pg-backup] Verified ${out} ($(du -h "$out" | cut -f1))"
done

if [ "$INCLUDE_ARCHIVE" = "true" ] && [ -d "$ARCHIVE_SRC" ]; then
  arch_out="$BACKUP_DIR/archive_${TS}.tar.gz"
  arch_tmp="${arch_out}.tmp"
  echo "[pg-backup] Archiving ${ARCHIVE_SRC}..."
  tar -czf "$arch_tmp" -C "$(dirname "$ARCHIVE_SRC")" "$(basename "$ARCHIVE_SRC")"
  tar -tzf "$arch_tmp" >/dev/null
  mv "$arch_tmp" "$arch_out"
  chmod 644 "$arch_out"
  (cd "$BACKUP_DIR" && sha256sum "$(basename "$arch_out")" > "${arch_out}.sha256")
  echo "[pg-backup] Verified ${arch_out} ($(du -h "$arch_out" | cut -f1))"
fi

find "$BACKUP_DIR" -maxdepth 1 \( -name "*.dump" -o -name "*.dump.sha256" -o -name "archive_*.tar.gz" -o -name "archive_*.tar.gz.sha256" \) -type f -mtime +"$RETENTION_DAYS" -delete
echo "[pg-backup] Completed backup run (${TS}); retention=${RETENTION_DAYS}d"
