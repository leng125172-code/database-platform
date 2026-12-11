#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/../../scripts/common.sh"
load_env
[[ $# -eq 2 && "$2" == --confirm ]] || { echo "Usage: $0 <mariadb_all.sql.gz> --confirm" >&2; exit 2; }
backup=$(realpath "$1")
backup_root=$(realpath "$HDD_DATA_ROOT/mariaDb/backup")
logical_backup=$backup_root
backup_root="$DB_STORAGE_BACKUP_IO_ROOT/mariaDb/backup"
[[ "$backup" == "$logical_backup"/* && -f "$backup" ]] || { echo "Backup must be a file under $backup_root" >&2; exit 2; }
backup="$backup_root/${backup#"$logical_backup/"}"
gzip -t "$backup"
gunzip -c "$backup" | docker exec -i database-platform-mariadb mariadb -uroot -p"$MARIADB_ROOT_PASSWORD"

