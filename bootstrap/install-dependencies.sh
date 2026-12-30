#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

repo_root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
[[ $EUID -eq 0 ]] || { echo 'Run with sudo.' >&2; exit 1; }
for tool in docker jq openssl python3; do command -v "$tool" >/dev/null || { echo "Missing tool: $tool" >&2; exit 1; }; done
docker compose version >/dev/null
# Strip profile selection before passing the original storage-only arguments.
profile_arguments=()
mount_review=()
storage_arguments=()
while [[ $# -gt 0 ]]; do
  case "$1" in
    --reviewed-parent-set)
      [[ $# -ge 2 && $2 =~ ^[a-f0-9]{64}$ && ${#mount_review[@]} == 0 ]] || exit 2
      mount_review=(--reviewed-parent-set "$2"); shift 2 ;;
    --resource-profile)
      [[ $# -ge 2 && -n $2 ]] || { echo 'Missing resource profile value.' >&2; exit 2; }
      profile_arguments=(--profile "$2"); shift 2 ;;
    *) storage_arguments+=("$1"); shift ;;
  esac
done
set -- "${storage_arguments[@]}"
profile_report=$(python3 -B -I "$repo_root/bootstrap/resource-profile.py" check "${profile_arguments[@]}")
DATABASE_PLATFORM_INSTALL_RESOURCE_PROFILE=$(jq -er '.profile' <<< "$profile_report")
export DATABASE_PLATFORM_INSTALL_RESOURCE_PROFILE
# Validate engine caches against their actual limits before creating credentials,
# registering storage, installing helpers or changing any service.
python3 -B -I "$repo_root/bootstrap/resource-profile.py" cache-check >/dev/null
# Plan and attest before credential, directory or service changes.
if [[ -L $repo_root/.env || -L $repo_root/.images.env ||
      ( -e $repo_root/.env && ! -e $repo_root/.images.env ) ||
      ( ! -e $repo_root/.env && -e $repo_root/.images.env ) ]]; then
  echo 'Incomplete or linked environment layout; restore it before continuing.' >&2
  exit 1
fi
source "$repo_root/scripts/storage.sh"
entries=$(python3 -B -I "$repo_root/bootstrap/storage-layout.py" plan "$@")
while IFS=$'\t' read -r key value; do
  case "$key" in NVME_DATA_ROOT) NVME_DATA_ROOT=$value;; HDD_DATA_ROOT) HDD_DATA_ROOT=$value;; DATABASE_PLATFORM_STORAGE_MODE) :;; *) exit 2;; esac
done <<< "$entries"
[[ -n ${NVME_DATA_ROOT:-} && -n ${HDD_DATA_ROOT:-} ]]
running_containers=$(timeout 15 docker ps --quiet --no-trunc)
containers=()
while IFS= read -r container; do
  [[ -n $container ]] || continue
  [[ $container =~ ^[0-9a-f]{64}$ ]] || exit 2
  containers+=("$container")
done <<< "$running_containers"
if [[ ${#containers[@]} -gt 0 ]]; then
  (( ${#containers[@]} <= 2048 )) || exit 2
  # Only container identity and mount details enter the
  # bounded storage reader. Do not collect environment or health probe logs.
  mount_format='{"Id":{{json .Id}},"Image":{{json .Image}},"StartedAt":{{json .State.StartedAt}},"Name":{{json .Name}},"Config":{"Labels":{"com.docker.compose.project":{{with .Config.Labels}}{{json (index . "com.docker.compose.project")}}{{else}}""{{end}}}},"Mounts":[{{range $i,$m := .Mounts}}{{if $i}},{{end}}{"Source":{{json $m.Source}},"Destination":{{json $m.Destination}},"RW":{{json $m.RW}},"Type":{{json $m.Type}},"Propagation":{{json $m.Propagation}}}{{end}}]}'
  timeout 30 docker container inspect --format "$mount_format" "${containers[@]}" |
    awk -v expected="${#containers[@]}" 'BEGIN {printf "["} {printf "%s%s", NR==1?"":",", $0} END {if (NR!=expected) exit 2; print "]"}' |
    python3 -B -I "$repo_root/bootstrap/storage-layout.py" container-check \
    --runtime-root "$NVME_DATA_ROOT" --backup-root "$HDD_DATA_ROOT" "${mount_review[@]}"
elif (( ${#mount_review[@]} )); then
  echo 'DB_STORAGE_REVIEW_CHANGED' >&2
  exit 2
fi
python3 -B -I "$repo_root/bootstrap/storage-layout.py" configure "$@" >/dev/null

if [[ ! -f $repo_root/.env && ! -f $repo_root/.images.env ]]; then
  "$repo_root/bootstrap/generate-env.sh"
elif [[ ! -f $repo_root/.env || ! -f $repo_root/.images.env ]]; then
  echo 'Incomplete environment layout; restore the missing private file before continuing.' >&2
  exit 1
fi

# Upgrade old environment layouts without changing existing credentials.
for key in WHALEDECK_POSTGRES_PASSWORD WHALEDECK_VALKEY_PASSWORD; do
  if ! grep -q "^${key}=" "$repo_root/.env"; then
    printf '%s=%s\n' "$key" "$(openssl rand -hex 32)" >> "$repo_root/.env"
  fi
done
chmod 0600 "$repo_root/.env"

# Pin the created directory inodes before any service can use them.
python3 -B -I "$repo_root/bootstrap/storage-layout.py" prepare
# The root-owned boot helper rejects a missing/replaced volume or namespace.
bash "$repo_root/bootstrap/install-docker-storage-dependencies.sh"

for stack in postgres mariaDb mongoDb sqlServer valkey valkey72; do
  docker compose --env-file "$repo_root/.images.env" --env-file "$repo_root/.env" \
    -f "$repo_root/$stack/compose.yml" config --quiet
  "$repo_root/$stack/scripts/start.sh"
done
"$repo_root/authentik/scripts/start.sh"
python3 -B -I "$repo_root/bootstrap/storage-layout.py" mark-authentik
chown --reference="$repo_root" "$repo_root/.env" "$repo_root/.images.env" "$repo_root/authentik/.env"
"$repo_root/bootstrap/bootstrap-whaledeck.sh"
"$repo_root/scripts/check-all.sh"
echo 'All database-platform-* dependencies are healthy.'
