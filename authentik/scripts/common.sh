#!/usr/bin/env bash
set -euo pipefail

instance_dir=$(cd "$(dirname "${BASH_SOURCE[1]}")/.." && pwd)
repo_root=$(cd "$instance_dir/.." && pwd)
app_env="$instance_dir/.env"
images_env="$repo_root/.images.env"
compose_file="$instance_dir/compose.yml"

require_env() {
  [[ -r "$images_env" ]] || { echo "Missing $images_env" >&2; exit 1; }
  [[ -r "$app_env" ]] || { echo "Missing $app_env" >&2; exit 1; }
}

load_app_env() {
  require_env
  set -a
  # shellcheck disable=SC1090
  . "$app_env"
  set +a
}

compose() {
  require_env
  local files=(-f "$compose_file")
  if [[ -n ${DATABASE_PLATFORM_AUTHENTIK_BOOTSTRAP_HASH:-} ]]; then
    files+=(-f "$instance_dir/compose.bootstrap.yml")
  fi
  if [[ ${DATABASE_PLATFORM_OFFLINE:-0} == 1 && ${1:-} == up ]]; then
    shift
    set -- up --pull never --no-build "$@"
  fi
  docker compose --env-file "$images_env" --env-file "$app_env" "${files[@]}" "$@"
}
