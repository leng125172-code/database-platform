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
compose config --quiet
if [[ ${DATABASE_PLATFORM_OFFLINE:-0} != 1 ]]; then
  compose pull
fi
compose up -d --wait --wait-timeout 300
"$instance_dir/scripts/check.sh"
