#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/common.sh"

"$instance_dir/scripts/provision.sh"
load_app_env
for directory in "$AUTHENTIK_DATA_ROOT/data" "$AUTHENTIK_DATA_ROOT/backup"; do
  if [[ ! -d $directory ]]; then
    install -d -o 1000 -g 1000 -m 0750 "$directory"
  fi
done
chmod 0750 "$AUTHENTIK_DATA_ROOT/data" "$AUTHENTIK_DATA_ROOT/backup"
templates_dir="$instance_dir/custom-templates"
[[ -d "$templates_dir" && ! -L "$templates_dir" ]] || {
  echo 'Authentik custom templates must be a directory inside the checkout.' >&2
  exit 1
}
# A private checkout can leave the bind source at 0700. Django needs to
# traverse it as the image user even when there are no custom templates.
chmod 0755 -- "$templates_dir"
compose config --quiet
if [[ ${DATABASE_PLATFORM_OFFLINE:-0} != 1 ]]; then
  compose pull
fi
wait_timeout=300
if [[ -n ${DATABASE_PLATFORM_AUTHENTIK_BOOTSTRAP_HASH:-} ]]; then
  wait_timeout=480
fi
compose up -d --wait --wait-timeout "$wait_timeout"
"$instance_dir/scripts/check.sh"
