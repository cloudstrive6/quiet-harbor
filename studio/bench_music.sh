#!/bin/bash
set -euo pipefail
cd "$PWD/music"; mkdir -p ../r
s=$SECONDS; if timeout 900 "$PP_PY" tests/selftest.py > ../r/log.txt 2>&1; then echo "selftest passed"; else echo "selftest FAILED"; fi; echo "selftest $((SECONDS-s)) s"
