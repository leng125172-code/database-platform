#!/usr/bin/env bash
set -euo pipefail
python3 -B -I "$(dirname "${BASH_SOURCE[0]}")/../../bootstrap/resource-tuning.py" check --engine sqlServer >/dev/null
source "$(dirname "${BASH_SOURCE[0]}")/../../scripts/common.sh"
compose config --quiet
compose up -d --wait

