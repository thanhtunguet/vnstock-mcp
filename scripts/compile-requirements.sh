#!/usr/bin/env bash
# Sinh requirements.txt và requirements-vnstock.txt kèm hash cho mọi nền tảng (gồm linux arm64/amd64).
set -euo pipefail
cd "$(dirname "$0")/.."
VNSTOCK_LINKS=(--find-links https://vnstocks.com/api/packages/vnstock --find-links https://vnstocks.com/api/packages/vnstock-oapi)
COMMON=(--universal --python-version 3.10 --generate-hashes --no-header --quiet)

uv pip compile requirements.in "${COMMON[@]}" -o requirements.txt
# Ràng buộc bằng requirements.txt để phiên bản dùng chung giữa hai tập luôn khớp.
uv pip compile requirements-vnstock.in "${COMMON[@]}" "${VNSTOCK_LINKS[@]}" -c requirements.txt -o requirements-vnstock.txt
python3 scripts/add_vnstock_hashes.py
