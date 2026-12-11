#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/../../scripts/common.sh"
load_env
[[ $# -eq 2 && "$2" == --confirm ]] || { echo "Usage: $0 <valkey72.rdb> --confirm" >&2; exit 2; }
backup=$(realpath "$1")
backup_root=$(realpath "$HDD_DATA_ROOT/valkey72/backup")
logical_backup=$backup_root
backup_root="$DB_STORAGE_BACKUP_IO_ROOT/valkey72/backup"
data_root="$DB_STORAGE_RUNTIME_IO_ROOT/valkey72/data"
[[ "$backup" == "$logical_backup"/* && -f "$backup" ]] || { echo "Backup must be a file under $backup_root" >&2; exit 2; }
backup="$backup_root/${backup#"$logical_backup/"}"
[[ $(realpath "$data_root") == "$NVME_DATA_ROOT/valkey72/data" ]] || { echo "Unexpected data path." >&2; exit 2; }

# Docker/runc refuses procfs magic-link bind sources. Bind the registered logical
# paths without automatic directory creation, then verify both opened directory
# identities and the anchored archive digest inside the helper before any write.
backup_name=$(basename "$backup")
[[ $backup_name =~ ^valkey72_[0-9]{8}_[0-9]{6}\.rdb$ ]] || { echo 'Unexpected snapshot filename.' >&2; exit 2; }
data_identity=$(stat -Lc '%d:%i' "$data_root")
backup_identity=$(stat -Lc '%d:%i' "$backup_root")
archive_sha256=$(sha256sum "$backup")
archive_sha256=${archive_sha256%% *}
[[ $data_identity =~ ^[0-9]+:[0-9]+$ && $backup_identity =~ ^[0-9]+:[0-9]+$ && $archive_sha256 =~ ^[a-f0-9]{64}$ ]]
docker exec database-platform-valkey72 valkey-check-rdb "/backup/$backup_name" >/dev/null
compose down
stamp=$(date +%Y%m%d_%H%M%S)
docker run --pull never --rm --user 0 --network none \
  --cpus "$VALKEY72_CPU_LIMIT" --memory "$VALKEY72_MEMORY_LIMIT" --pids-limit 256 \
  --log-driver local --log-opt max-size=20m --log-opt max-file=5 \
  --entrypoint /bin/sh \
  --mount "type=bind,source=$NVME_DATA_ROOT/valkey72/data,target=/data" \
  --mount "type=bind,source=$logical_backup,target=/backup" \
  "$VALKEY72_IMAGE" -euc '
    [ "$(stat -c "%d:%i" /data)" = "$1" ] && [ "$(stat -c "%d:%i" /backup)" = "$2" ] || {
      echo "Restore directory identity changed." >&2; exit 2;
    }
    printf "%s  %s\n" "$5" "/backup/$4" | sha256sum -c - >/dev/null
    valkey-check-rdb "/backup/$4" >/dev/null
    previous="/backup/pre-restore-$3"
    mkdir -m 0700 "$previous"
    if [ -f /data/dump.rdb ]; then mv /data/dump.rdb "$previous/"; fi
    if [ -d /data/appendonlydir ]; then mv /data/appendonlydir "$previous/"; fi
    chown -R 1000:1000 "$previous"
    chmod -R u+rwX,go-rwx "$previous"
    cp "/backup/$4" /data/dump.rdb
    # Production enables AOF. Loading an RDB directly with AOF enabled can
    # create an empty AOF and silently lose the restored snapshot. Load the
    # RDB in an isolated, socket-only server, then complete an AOF rewrite.
    server_pid=
    conversion_stage=load-rdb
    cleanup() {
      status=$?
      trap - EXIT
      if [ -n "$server_pid" ]; then
        kill "$server_pid" 2>/dev/null || true
        wait "$server_pid" 2>/dev/null || true
      fi
      if [ "$status" -ne 0 ]; then
        echo "Snapshot conversion failed at $conversion_stage; production remains stopped and previous files are preserved." >&2
      fi
      exit "$status"
    }
    trap cleanup EXIT
    valkey-server --port 0 --unixsocket /tmp/dbp-restore.sock --unixsocketperm 700 \
      --dir /data --appendonly no --aof-use-rdb-preamble yes --save "" --maxmemory "$6" --maxmemory-policy noeviction \
      > /dev/null 2>&1 &
    server_pid=$!
    deadline=$(( $(date +%s) + 300 ))
    until timeout 5 valkey-cli -s /tmp/dbp-restore.sock PING 2>/dev/null | grep -qx PONG; do
      kill -0 "$server_pid"
      [ "$(date +%s)" -lt "$deadline" ]
      sleep 1
    done
    conversion_stage=enable-aof
    timeout 5 valkey-cli -s /tmp/dbp-restore.sock CONFIG SET appendonly yes | grep -qx OK
    conversion_stage=wait-aof-rewrite
    while :; do
      state=$(timeout 5 valkey-cli -s /tmp/dbp-restore.sock INFO persistence | tr -d "\r")
      if printf "%s\n" "$state" | grep -qx "aof_enabled:1" &&
         printf "%s\n" "$state" | grep -qx "aof_rewrite_in_progress:0" &&
         printf "%s\n" "$state" | grep -qx "aof_rewrite_scheduled:0" &&
         printf "%s\n" "$state" | grep -qx "aof_last_bgrewrite_status:ok" &&
         [ -f /data/appendonlydir/appendonly.aof.manifest ]; then break; fi
      kill -0 "$server_pid"
      [ "$(date +%s)" -lt "$deadline" ]
      sleep 1
    done
    conversion_stage=shutdown-converter
    timeout 5 valkey-cli -s /tmp/dbp-restore.sock SHUTDOWN NOSAVE
    wait "$server_pid"
    server_pid=
    # The pinned Valkey 9 checker detects only REDIS headers when dispatching
    # a manifest base file. Check native RDB bases explicitly with check-rdb,
    # retain RDB preambles (including supported data types), and validate each
    # incremental AOF after strictly checking the generated manifest.
    conversion_stage=verify-manifest
    entries=0 bases=0 increments=0
    while read -r tag file seq_tag sequence type_tag kind extra; do
      [ "$tag" = file ] && [ "$seq_tag" = seq ] && [ "$type_tag" = type ] && [ -z "$extra" ]
      case "$sequence" in ""|*[!0-9]*) exit 2;; esac
      entries=$((entries + 1)); [ "$entries" -le 2 ]
      case "$kind" in
        b)
          printf "%s\n" "$file" | grep -Eq "^appendonly[.]aof[.][0-9]+[.]base[.]rdb$"
          conversion_stage=verify-rdb-base
          valkey-check-rdb "/data/appendonlydir/$file" > /dev/null
          bases=$((bases + 1)) ;;
        i)
          printf "%s\n" "$file" | grep -Eq "^appendonly[.]aof[.][0-9]+[.]incr[.]aof$"
          conversion_stage=verify-incremental-aof
          valkey-check-aof "/data/appendonlydir/$file" > /dev/null
          increments=$((increments + 1)) ;;
        *) exit 2 ;;
      esac
    done < /data/appendonlydir/appendonly.aof.manifest
    [ "$entries" -eq 2 ] && [ "$bases" -eq 1 ] && [ "$increments" -eq 1 ]
    conversion_stage=ownership
    chown -R valkey:valkey /data
  ' _ "$data_identity" "$backup_identity" "$stamp" "$backup_name" "$archive_sha256" "$VALKEY72_MAXMEMORY"
compose up -d --wait
