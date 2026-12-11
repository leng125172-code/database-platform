#!/usr/bin/env bash
set -euo pipefail

repo_root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
[[ $EUID -eq 0 ]] || { echo 'Run with sudo.' >&2; exit 1; }
python3 -B -I "$repo_root/bootstrap/storage-layout.py" configure "$@" >/dev/null
python3 -B -I "$repo_root/bootstrap/storage-layout.py" prepare
# Kernel tuning remains an explicit administrator action, without a privileged container.
sysctl -w vm.overcommit_memory=1 >/dev/null
echo 'Prepared pinned dependency storage and Valkey kernel tuning.'
