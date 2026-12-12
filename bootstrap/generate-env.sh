#!/usr/bin/env bash
set -euo pipefail

repo_root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
# Serialize the existence checks and credential creation with an inherited
# directory lock; no user-controlled lock-file path or persistent lock artifact.
if [[ ${DB_ENV_GENERATION_HOLDER:-} != "$$" ]] || ! python3 -B -I "$repo_root/bootstrap/storage-layout.py" generation-lock-check 2>/dev/null; then
  exec python3 -B -I "$repo_root/bootstrap/storage-layout.py" generate "$@"
fi
readonly DB_ENV_GENERATION_HOLDER DB_ENV_GENERATION_FD
env_file="$repo_root/.env"
images_env="$repo_root/.images.env"
images_example="$repo_root/.images.env.example"

if [[ -e "$env_file" || -L "$env_file" ]]; then
  echo "Refusing to overwrite existing $env_file" >&2
  exit 1
fi
if [[ -e "$images_env" || -L "$images_env" ]]; then
  echo "Refusing to overwrite existing $images_env" >&2
  exit 1
fi

runtime_root= backup_root= storage_mode=
resource_profile_arguments=()
while [[ $# -gt 0 ]]; do
  case "$1" in
    --resource-profile)
      [[ $# -ge 2 && -n $2 ]] || { echo 'Missing resource profile value.' >&2; exit 2; }
      resource_profile_arguments=(--profile "$2")
      shift 2 ;;
    --runtime-root|--backup-root|--storage-mode)
      [[ $# -ge 2 && -n $2 ]] || { echo 'Missing storage option value.' >&2; exit 2; }
      case "$1" in --runtime-root) runtime_root=$2;; --backup-root) backup_root=$2;; --storage-mode) storage_mode=$2;; esac
      shift 2 ;;
    *) echo 'Unknown environment generation option.' >&2; exit 2 ;;
  esac
done
storage_options=()
[[ -z $runtime_root ]] || storage_options+=(--runtime-root "$runtime_root")
[[ -z $backup_root ]] || storage_options+=(--backup-root "$backup_root")
[[ -z $storage_mode ]] || storage_options+=(--storage-mode "$storage_mode")
entries=$(python3 -B -I "$repo_root/bootstrap/storage-layout.py" settings "${storage_options[@]}")
while IFS=$'\t' read -r key value; do
  case "$key" in NVME_DATA_ROOT) runtime_root=$value;; HDD_DATA_ROOT) backup_root=$value;; DATABASE_PLATFORM_STORAGE_MODE) :;; *) exit 2;; esac
done <<< "$entries"
[[ -n $runtime_root && -n $backup_root ]]

# Select and check public templates before creating credentials. Existing private
# settings and mismatched identity profiles are never rewritten.
resource_template=$(python3 -B -I "$repo_root/bootstrap/resource-profile.py" template "${resource_profile_arguments[@]}")
# Reject a conflicting identity namespace before creating any credentials.
python3 -B -I "$repo_root/bootstrap/storage-layout.py" authentik-root "${storage_options[@]}" >/dev/null
umask 077
printf '%s\n' "$resource_template" > "$env_file"
cp "$images_example" "$images_env"

sql_password="Aa9!$(openssl rand -hex 24)"
postgres_password=$(openssl rand -hex 32)
whaledeck_postgres_password=$(openssl rand -hex 32)
mariadb_password=$(openssl rand -hex 32)
mongodb_password=$(openssl rand -hex 32)
valkey_password=$(openssl rand -hex 32)
whaledeck_valkey_password=$(openssl rand -hex 32)
valkey72_password=$(openssl rand -hex 32)

sed -i \
  -e "s|^NVME_DATA_ROOT=.*$|NVME_DATA_ROOT=$runtime_root|" \
  -e "s|^HDD_DATA_ROOT=.*$|HDD_DATA_ROOT=$backup_root|" \
  -e "s|^MSSQL_SA_PASSWORD=<generate-a-strong-password>$|MSSQL_SA_PASSWORD=$sql_password|" \
  -e "s|^POSTGRES_PASSWORD=<generate-a-strong-password>$|POSTGRES_PASSWORD=$postgres_password|" \
  -e "s|^WHALEDECK_POSTGRES_PASSWORD=<generate-a-strong-password>$|WHALEDECK_POSTGRES_PASSWORD=$whaledeck_postgres_password|" \
  -e "s|^MARIADB_ROOT_PASSWORD=<generate-a-strong-password>$|MARIADB_ROOT_PASSWORD=$mariadb_password|" \
  -e "s|^MONGODB_ROOT_PASSWORD=<generate-a-strong-password>$|MONGODB_ROOT_PASSWORD=$mongodb_password|" \
  -e "s|^VALKEY_PASSWORD=<generate-a-strong-password>$|VALKEY_PASSWORD=$valkey_password|" \
  -e "s|^WHALEDECK_VALKEY_PASSWORD=<generate-a-strong-password>$|WHALEDECK_VALKEY_PASSWORD=$whaledeck_valkey_password|" \
  -e "s|^VALKEY72_PASSWORD=<generate-a-strong-password>$|VALKEY72_PASSWORD=$valkey72_password|" \
  "$env_file"

chmod 600 "$env_file"
chmod 0644 "$images_env"
echo "Created $env_file with mode 0600 and $images_env with mode 0644; secrets were not printed."
