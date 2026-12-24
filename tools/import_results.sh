#!/usr/bin/env bash
# Imports every measured task of an experiment into an entry's artifacts/.
#   tools/import_results.sh PLE_CLONE ENTRY RESULTS_FOLDER
set -euo pipefail
ple=$(realpath "$1"); entry=$(realpath "$2"); results=$(realpath "$3")
rm -rf "$entry/artifacts"
for run in "$results"/*/; do
  [ ! -f "$run/cut_short.txt" ] || { echo "skipped $(basename "$run"): cut short by a daily limit"; continue; }
  [ -f "$run/artifacts/manifest.json" ] || { echo "skipped $(basename "$run"): no files"; continue; }
  (cd "$ple" && uv run -q python -m kit artifacts "$entry" --from "$run") | grep -E "copied|refus|error" || true
done
cd "$ple" && uv run -q python -m kit artifacts "$entry" || true
