#!/usr/bin/env bash
set -euo pipefail
test_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
bash "$test_dir/test_legacy.sh"
PYTHONDONTWRITEBYTECODE=1 python3 "$test_dir/test_housing.py"
PYTHONDONTWRITEBYTECODE=1 python3 "$test_dir/test_frame_review.py"

PYTHONDONTWRITEBYTECODE=1 python3 "$test_dir/test_delivery_bundle.py"

node --test "$test_dir/test_openclaw_inbox.mjs"

PYTHONDONTWRITEBYTECODE=1 python3 "$test_dir/test_nas_publish.py"
PYTHONDONTWRITEBYTECODE=1 python3 "$test_dir/test_mobile_review.py"
