#!/usr/bin/env bash
# Run ingest_exam_dates for every reviewed file under exam-dates/. Arguments
# (e.g. --dry-run) are passed through. Stops at the first failing file; loading
# is idempotent, so a corrected run can simply be repeated.
set -euo pipefail
cd "$(dirname "$0")/.."
shopt -s nullglob
sources=(exam-dates/*/sources.json)
[ "${#sources[@]}" -gt 0 ] || { echo "no exam-dates/*/sources.json found" >&2; exit 1; }
for manifest in "${sources[@]}"; do
  dir="$(dirname "$manifest")"
  pairs="$(jq -er 'to_entries | if length == 0 then error("empty") else .[] | "\(.key)\t\(.value)" end' "$manifest")"
  while IFS=$'\t' read -r zone url; do
    "${PYTHON:-python}" -m scripts.ingest_exam_dates \
      --zone "$zone" --from-json "$dir/zone-$zone.json" --source "$url" "$@"
  done <<<"$pairs"
done
