#!/usr/bin/env bash
# Puts downloaded run folders (run-TASK/) on the results branch under a label.
#   tools/save_results.sh RUNS_FOLDER LABEL     (from inside the repository)
set -euo pipefail
runs=$(realpath "$1"); label="$2"; keep=$(mktemp -d)
mkdir -p "$keep/tools" "$keep/signoff"
cp tools/lab.py "$keep/tools/"; cp signoff/__init__.py signoff/settings.py "$keep/signoff/"
git fetch -q origin
if git show-ref --verify --quiet refs/remotes/origin/results; then
  git switch -q -C results origin/results
else
  git switch -q --orphan results
fi
for dir in "$runs"/run-*/; do
  [ -f "$dir/results.json" ] || continue
  task=$(basename "$dir"); task="${task#run-}"
  rm -rf "${label:?}/$task"; mkdir -p "$label/$task"; cp -r "$dir/." "$label/$task/"
done
mkdir -p "$label"
python3 "$keep/tools/lab.py" table "$label" | tee "$label/README.md"
git add -A "$label"
if git diff --cached --quiet; then echo "nothing new"; else git commit -q -m "results: $label"; git push -q origin results; fi
