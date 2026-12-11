#!/usr/bin/env bash
set -euo pipefail
repo_root=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd -P)
# Stopping a fixed local stack remains possible when storage or private files fail.
exec python3 -B -I "$repo_root/bootstrap/storage-layout.py" stop authentik
