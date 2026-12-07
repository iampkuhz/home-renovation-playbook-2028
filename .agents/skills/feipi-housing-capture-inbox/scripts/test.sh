#!/usr/bin/env bash
# 兼容原 make test 入口；开发用例不随 skill 安装。
set -euo pipefail
exec bash "$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/tests/run.sh"
