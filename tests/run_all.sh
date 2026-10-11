#!/usr/bin/env sh
# Runs every test layer: native Dva suites, Python integration and benchmark-tool
# tests, and the long memory soaks that are otherwise opt-in. Exits nonzero on
# the first failure. Set EDVA to override the compiler path.
set -eu

ROOT=$(cd "$(dirname "$0")/.." && pwd)
EDVA=${EDVA:-../edva/edva}
cd "$ROOT"

echo "== build"
"$EDVA" build

echo "== Dva suites"
"$EDVA" test

echo "== Python tests (integration, benchmark tools)"
python3 -m unittest tests.test_benchmark_tools tests.test_load_test tests.test_transfer_integration tests.test_resource_exhaustion

echo "== long memory soaks"
EDVIN_LONG_MEMORY=1 python3 -m unittest tests.test_transfer_integration -k long_memory

echo "all test layers passed"
