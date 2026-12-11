#!/usr/bin/env bash
# Shared path selection; never source output or trust inherited storage variables.
docker() { command docker --host unix:///var/run/docker.sock "$@"; }
read_storage_settings() {
  local entries key value count=0
  if [[ ${1:-check} != generation ]]; then
    python3 -B -I "$repo_root/bootstrap/storage-layout.py" check >/dev/null || return
  fi
  entries=$(python3 -B -I "$repo_root/bootstrap/storage-layout.py" settings) || return
  unset NVME_DATA_ROOT HDD_DATA_ROOT DATABASE_PLATFORM_STORAGE_MODE
  while IFS=$'\t' read -r key value; do
    case "$key" in
      NVME_DATA_ROOT) [[ -z ${NVME_DATA_ROOT+x} ]] || return 2; NVME_DATA_ROOT=$value ;;
      HDD_DATA_ROOT) [[ -z ${HDD_DATA_ROOT+x} ]] || return 2; HDD_DATA_ROOT=$value ;;
      DATABASE_PLATFORM_STORAGE_MODE) [[ -z ${DATABASE_PLATFORM_STORAGE_MODE+x} ]] || return 2; DATABASE_PLATFORM_STORAGE_MODE=$value ;;
      *) return 2 ;;
    esac
    ((count+=1))
  done <<< "$entries"
  [[ $count -eq 3 && -n $NVME_DATA_ROOT && -n $HDD_DATA_ROOT && -n $DATABASE_PLATFORM_STORAGE_MODE ]]
}

# Only fixed I/O actions use descriptor anchors. Compose keeps durable logical
# paths; container restart configuration must never contain a process FD path.
storage_guard() {
  local engine=$1 action=$2 entries key value
  shift 2
  case "$action" in start|backup|restore|verify-backup|metadata) ;; *) return 0;; esac
  if [[ ${DB_STORAGE_HOLDER:-} != "$$" ]] || ! entries=$(python3 -B -I "$repo_root/bootstrap/storage-layout.py" fd-settings 2>/dev/null); then
    exec python3 -B -I "$repo_root/bootstrap/storage-layout.py" run "$engine" "$action" "$@"
  fi
  while IFS=$'\t' read -r key value; do
    case "$key" in
      DB_STORAGE_RUNTIME_IO_ROOT) DB_STORAGE_RUNTIME_IO_ROOT=$value ;;
      DB_STORAGE_BACKUP_IO_ROOT) DB_STORAGE_BACKUP_IO_ROOT=$value ;;
      *) return 2 ;;
    esac
  done <<< "$entries"
  [[ -n ${DB_STORAGE_RUNTIME_IO_ROOT:-} && -n ${DB_STORAGE_BACKUP_IO_ROOT:-} ]]
  readonly DB_STORAGE_RUNTIME_IO_ROOT DB_STORAGE_BACKUP_IO_ROOT DB_STORAGE_HOLDER DB_STORAGE_RUNTIME_FD DB_STORAGE_BACKUP_FD
}

require_legacy_storage() {
  read_storage_settings
  [[ $NVME_DATA_ROOT == /dataNvme/DockerData && $HDD_DATA_ROOT == /data/DockerData &&
     $DATABASE_PLATFORM_STORAGE_MODE == separate-filesystems ]] || {
    echo 'Legacy DCFS migration requires the original, registered storage layout.' >&2
    return 2
  }
}
