#!/usr/bin/env bash
# Run offline checks in a fresh home outside every Git checkout.
set -euo pipefail
cd "$(dirname "$0")/../.."
python_bin="${PYTHON:-python}"
scratch="$("$python_bin" -c 'import tempfile;from pathlib import Path;p=Path(tempfile.mkdtemp(prefix="misaka-context-")).resolve();assert not any((x/".git").exists() for x in (p,*p.parents));print(p.as_posix())')"
export TMPDIR="$scratch" TMP="$scratch" TEMP="$scratch" GIT_CEILING_DIRECTORIES="$scratch"
export MISAKA_HOME="$scratch/home" PYTHONDONTWRITEBYTECODE=1 MISAKA_OFFLINE=1 GIT_CONFIG_COUNT=0
export HF_HUB_OFFLINE=1 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 PYTEST_PLUGINS=pytest_asyncio.plugin
printf 'Offline test directory %s\n' "$scratch"
"$python_bin" -B -m pytest -p no:cacheprovider --basetemp "$scratch/tests" --junitxml "$scratch/results.xml" -q \
  tests/test_board_boundary.py tests/test_extension_boundary.py tests/test_ask_user_layout.py \
  tests/test_trace_analysis.py tests/test_context_diagnostics.py tests/test_lcm_capacity_policy.py \
  tests/test_lcm_decision_budget.py tests/test_lcm_anchor_identity.py tests/test_lcm_closed_tool_batches.py \
  tests/test_research_modes_v3.py tests/test_research_v3_contract.py tests/test_research_navigation_v3.py \
  tests/test_research_publication_v3.py tests/test_research_fact_checks.py tests/test_research_verification.py \
  tests/test_research_recompute.py tests/test_research_long_artifacts.py tests/test_research_generation_follow.py \
  tests/test_research_output_limit.py tests/test_research_plan_approval.py "$@"
