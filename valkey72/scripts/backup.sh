#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/../../scripts/common.sh"
load_env
stamp=$(date +%Y%m%d_%H%M%S)
backup_dir="$DB_STORAGE_BACKUP_IO_ROOT/valkey72/backup"
backup_name="valkey72_${stamp}.rdb"
temporary_name="$backup_name.partial"
mkdir -p "$backup_dir"
trap 'docker exec database-platform-valkey72 rm -f -- "/backup/$temporary_name" >/dev/null 2>&1 || true' EXIT
docker exec database-platform-valkey72 valkey-cli --no-auth-warning -a "$VALKEY72_PASSWORD" --rdb "/backup/$temporary_name" >/dev/null
docker exec database-platform-valkey72 valkey-check-rdb "/backup/$temporary_name" >/dev/null
docker exec database-platform-valkey72 mv -- "/backup/$temporary_name" "/backup/$backup_name"
prune_old_backups "$backup_dir" "$BACKUP_RETENTION_DAYS"
trap - EXIT
echo "Valkey 7.2 backup completed: $HDD_DATA_ROOT/valkey72/backup/$backup_name"
