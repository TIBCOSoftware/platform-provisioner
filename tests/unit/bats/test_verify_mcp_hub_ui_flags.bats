#!/usr/bin/env bats
#
# Tests for dev/verify-mcp-hub-ui-flags.sh (PCP-24947).
# Runs the script's own --self-test in CI, so its exit-code state machine (absent vs the string
# "false", BLIND = 3 when /config cannot be validated, a real false kept through the /config
# comparison, --json stdout kept to the document) cannot regress while CI stays green.
#

bats_require_minimum_version 1.5.0

export PROJECT_ROOT="$(cd "$(dirname "${BATS_TEST_DIRNAME}")/../.." && pwd)"

@test "verify-mcp-hub-ui-flags --self-test passes, /config fixtures included" {
  command -v jq >/dev/null || skip "jq not installed"
  run bash "${PROJECT_ROOT}/dev/verify-mcp-hub-ui-flags.sh" --self-test
  [ "$status" -eq 0 ]
  [[ "$output" == *"self-test: all cases passed"* ]]
  # The /config fixtures are skipped without jq; make sure they actually ran.
  [[ "$output" != *"skip (jq not on PATH)"* ]]
}
