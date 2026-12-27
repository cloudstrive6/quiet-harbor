#!/bin/bash
set -euo pipefail
cd "$1/music"; python -m pip install -q -r requirements.txt
s=$SECONDS; timeout 900 python tests/selftest.py > "$1/log.txt" 2>&1 && echo "selftest passed" || echo "selftest FAILED"; echo "selftest $((SECONDS-s)) s"; mkdir -p "$1/r"; cp "$1/log.txt" "$1/r/"
