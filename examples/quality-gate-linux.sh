#!/usr/bin/env bash
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$repo_root"

python_bin="${PYTHON:-python3}"
tests=(
  tests/test_cdp.py
  tests/test_bidi.py
  tests/test_browser_click_acceptance.py
  tests/test_browser_coordinate_space.py
  tests/test_browser_scan_acceptance.py
  tests/test_browser_shot_acceptance.py
  tests/test_browser_type_acceptance.py
  tests/test_cli_browser_exec.py
  tests/test_dom_probe_frames.py
  tests/test_dom_probe_shadow.py
  tests/test_mcp_bidi.py
  tests/test_atspi_backend.py
  tests/test_trust.py
  tests/test_trust_equivalence.py
  tests/test_trust_normalization.py
  tests/test_trust_corpus_extra.py
  tests/test_prompt_injection_bench.py
  tests/test_isolation.py
)

"$python_bin" -m ruff check .
"$python_bin" examples/bom-sweep.py
"$python_bin" examples/mcp-stdio-probe.py
"$python_bin" -m pytest -q "${tests[@]}"
