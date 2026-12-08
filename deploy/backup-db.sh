#!/bin/sh
# Ежедневный сжатый дамп lpg_trace и удаление копий старше BACKUP_RETENTION_DAYS.
# Формат custom (-Fc) уже сжат; восстановление: pg_restore.
set -u

retention="${BACKUP_RETENTION_DAYS:-14}"
interval="${BACKUP_INTERVAL_SECONDS:-86400}"

case "${retention}" in
  ''|*[!0-9]*)
    echo "BACKUP_RETENTION_DAYS должен быть целым числом дней" >&2
    exit 1
    ;;
esac
case "${interval}" in
  ''|*[!0-9]*)
    echo "BACKUP_INTERVAL_SECONDS должен быть целым числом секунд" >&2
    exit 1
    ;;
esac

mkdir -p /backups

while true; do
  stamp=$(date -u +%Y%m%dT%H%M%SZ)
  out="/backups/lpg_trace-${stamp}.dump"
  if pg_dump \
    -h "${PGHOST}" \
    -U "${PGUSER}" \
    -d "${PGDATABASE}" \
    -Fc \
    -Z 6 \
    --no-owner \
    --file="${out}"
  then
    echo "backup written ${out}"
    find /backups -type f -name 'lpg_trace-*.dump' -mtime "+${retention}" -delete
  else
    status=$?
    rm -f "${out}"
    echo "backup failed (exit ${status})" >&2
  fi
  sleep "${interval}"
done
