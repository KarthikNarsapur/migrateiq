#!/bin/bash
# Runs every backend test: the test files in two halves at the same time, then the speed
# tests with tight limits alone, because another process on the machine makes them fail at random.
# Usage: from backend/, with pytest installed: ../scripts/run_backend_tests.sh
set -euo pipefail

# Every second file by size, which takes about the same time for both halves.
mapfile -t files < <(find tests \( -name 'test_*.py' -o -name '*_test.py' \) -printf '%s %p\n' | LC_ALL=C sort -k1,1nr -k2 | cut -d' ' -f2-)
first=() second=()
for i in "${!files[@]}"; do
  if ((i % 2)); then second+=("${files[i]}"); else first+=("${files[i]}"); fi
done

log="$(mktemp)"
trap 'kill ${other:-} 2> /dev/null || true; rm -f "$log"' EXIT
pytest -p no:cacheprovider -m "not benchmark" "${second[@]}" > "$log" 2>&1 &
other=$!
failed=0
pytest -p no:cacheprovider -m "not benchmark" "${first[@]}" || failed=1
wait "$other" || failed=1
cat "$log"
pytest -p no:cacheprovider -m benchmark || failed=1
exit "$failed"
