#!/usr/bin/env bash
# Targeted regression tests after placing schemes (never the full suite, never a bare pytest).
#
#   LEMELY_DATABASE__URL=postgresql+psycopg://.../lemely_test_<lane> scripts/scheme_pipeline/final.sh [OUT_FILE]
#
# Runs from the repo root this script lives in, with the interpreter on PATH (activate .venv first).
# LEMELY_DATABASE__URL must name your own throwaway lemely_test_* database: an unset URL makes the
# test conftest create databases on the shared server, so the script refuses to run without it.
set -u
cd "$(dirname "$0")/../.."
OUT="${1:-${TMPDIR:-/tmp}/scheme_pipeline_final.full}"
if [ -z "${LEMELY_DATABASE__URL:-}" ]; then
  echo "LEMELY_DATABASE__URL is not set: point it at your own lemely_test_* database" >&2
  exit 2
fi
git rev-parse --short HEAD
timeout 1500 python -m pytest --no-cov -q -rfE -p no:cacheprovider -W ignore \
  tests/architecture tests/test_marker_scored_one_formulation.py tests/test_include_deleted_scope.py tests/test_usage_route_coverage.py \
  tests/test_ai_scheme_parser_strip.py tests/test_fx_reference_isolation.py tests/test_tutoring_predicates_single_source.py \
  tests/test_ud13_no_hardcoded_rates.py tests/test_marking_options_wiring.py tests/test_refusal_reasons.py tests/test_access_gate.py \
  tests/test_plan_terms.py tests/test_teacher_paper_run_token_callers.py tests/test_billing_integration_guard.py tests/test_claude_tier_guard.py \
  tests/test_quiz_marking_guard.py tests/test_released_attempt_guards.py tests/test_team_school_guard.py \
  tests/test_selection_snapshot.py tests/test_paper_selection_readers.py tests/test_web_class_exams.py tests/test_paper_selection.py \
  tests/test_fin4_total_selection.py tests/test_fin4_parser.py tests/test_fin4_hierarchy.py \
  tests/test_migration_reference_automation.py tests/test_migration_practice_question_states.py tests/test_migration_0080_paper_selection.py \
  > "$OUT" 2>&1
echo "exit=$?"
grep -E "^(FAILED|ERROR)" "$OUT" | cut -c1-220
tail -c 400 "$OUT"
echo "=== DONE ==="
