#!/usr/bin/env bash
#
# Run every test suite in the repo (each plugin's scripts/tests/test-*.py).
# Each suite runs even when an earlier one fails; the last line names the
# failed suites, and the exit status is nonzero if any failed. Works from any
# cwd.

# CDPATH would send a relative cd to another tree.
CDPATH= cd "$(dirname "${BASH_SOURCE[0]}")/.." || exit 2

shopt -s nullglob
suites=(plugins/*/scripts/tests/test-*.py)
if [ ${#suites[@]} -eq 0 ]; then
    echo "check: no suites found under plugins/*/scripts/tests/"
    exit 2
fi

failed=()
for suite in "${suites[@]}"; do
    echo "==> $suite"
    python3 "$suite" || failed+=("$(basename "$suite")")
done

if [ ${#failed[@]} -eq 0 ]; then
    echo "check: all ${#suites[@]} suites passed"
    exit 0
fi
echo "check: failed: ${failed[*]}"
exit 1
