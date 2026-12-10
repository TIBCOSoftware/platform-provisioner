#!/usr/bin/env bats
#
# Regression tests for PCP-27451: "Enable MCP Hub" and "Enable AI Agent Config" are derived from
# their Install toggles instead of being set on their own.
#
# Incident (ins-owen-mcp-83, 2026-10-27): "Install tibco-cp-mcp-hub" on, "Enable MCP Hub" off. The Hub
# was installed but the web-server ran with CP_MCP_HUB_ENABLED=false and the deploy-mcp-hub
# automation was skipped, so no MCP gateway was deployed on the Data Plane.
#
# What these guard:
#   - cp-core: TP_AI_ENABLE_MCP_HUB / CP_ENABLE_AI_AGENT_CONFIG follow the Install toggles, and a
#     stale GUI_TP_AI_ENABLE_MCP_HUB / GUI_CP_ENABLE_AI_AGENT_CONFIG cannot override them;
#   - automation: the gateway deploy stays the one visible "Deploy MCP Gateway" toggle, which the
#     on-prem install pipelines (cicinfra-cic2-provisioner-webui, tested there) set from
#     "Install tibco-cp-mcp-hub" when they also create the Data Plane;
#   - menus: the Enable toggles are gone, and each chart sub-option sits directly under its Install
#     toggle and greys out with it.
#
# Interpreter-free like test_db_engine_guard.bats: bats + yq, no helm.
#

bats_require_minimum_version 1.5.0

export PROJECT_ROOT="$(cd "$(dirname "${BATS_TEST_DIRNAME}")/../.." && pwd)"
RECIPES="${PROJECT_ROOT}/charts/provisioner-config-local/recipes"
CONFIG_DIR="${PROJECT_ROOT}/charts/provisioner-config-local/config"
CP_RECIPE="${RECIPES}/pp-deploy-cp-core-on-prem.yaml"
AUTO_RECIPE="${RECIPES}/tp-automation-o11y.yaml"

# Evaluate ONE .meta.globalEnvVariable derivation exactly the way common::export_variables
# does it (`eval export KEY=<value>`), so the recipe's own expression is what runs rather
# than a copy of it that can drift. Call inside $( ) so the assignment cannot leak.
eval_derived() {
  local recipe="$1" key="$2" expr
  expr="$(KEY="${key}" yq e '.meta.globalEnvVariable[strenv(KEY)]' "${recipe}")"
  [ -n "${expr}" ] && [ "${expr}" != "null" ] || return 1
  eval "export ${key}=${expr}"
  echo "${!key}"
}

# Evaluate a derivation with the given GUI_* inputs and nothing else from the caller's shell.
derive() {
  local recipe="$1" key="$2"
  shift 2
  # SYSTEMROOT is kept only for a native Windows yq; it is unset (and harmless) on Linux.
  env -i PATH="${PATH}" SYSTEMROOT="${SYSTEMROOT:-}" "$@" bash -c "$(declare -f eval_derived); eval_derived '${recipe}' '${key}'"
}

# The menu ends in a Helm `{{ .Files.Get … }}` line that is not YAML; drop it to parse the options.
menu() {
  grep -v '^{{' "${CONFIG_DIR}/$1" > "${BATS_TEST_TMPDIR}/menu.yaml"
  echo "${BATS_TEST_TMPDIR}/menu.yaml"
}

# The reference of the option right after the one with reference $2.
option_after() {
  REF="meta.guiEnv.$2" yq '.options as $o | ($o | to_entries | .[] | select(.value.reference == strenv(REF)) | .key) as $i | $o[$i + 1].reference' "$1"
}

# ---- cp-core recipe ------------------------------------------------------------------------

@test "cp-core: installed MCP Hub turns on cpwebserver.mcpHub even when the old Enable toggle is off (incident)" {
  run derive "${CP_RECIPE}" TP_AI_ENABLE_MCP_HUB GUI_CP_INSTALL_PLATFORM_MCP_HUB=true GUI_TP_AI_ENABLE_MCP_HUB=false
  [ "$status" -eq 0 ]
  [ "$output" = "true" ]
}

@test "cp-core: MCP Hub not installed keeps cpwebserver.mcpHub off even when the old Enable toggle is on" {
  run derive "${CP_RECIPE}" TP_AI_ENABLE_MCP_HUB GUI_CP_INSTALL_PLATFORM_MCP_HUB=false GUI_TP_AI_ENABLE_MCP_HUB=true
  [ "$output" = "false" ]
  run derive "${CP_RECIPE}" TP_AI_ENABLE_MCP_HUB
  [ "$output" = "false" ]
}

@test "cp-core: AI Agent config follows Install tibco-cp-ai-agent, never the old Enable toggle" {
  run derive "${CP_RECIPE}" CP_ENABLE_AI_AGENT_CONFIG GUI_CP_INSTALL_PLATFORM_AI_AGENT=true GUI_CP_ENABLE_AI_AGENT_CONFIG=false
  [ "$output" = "true" ]
  run derive "${CP_RECIPE}" CP_ENABLE_AI_AGENT_CONFIG GUI_CP_INSTALL_PLATFORM_AI_AGENT=false GUI_CP_ENABLE_AI_AGENT_CONFIG=true
  [ "$output" = "false" ]
  run derive "${CP_RECIPE}" CP_ENABLE_AI_AGENT_CONFIG
  [ "$output" = "false" ]
}

@test "cp-core: the web-server values read the derived variables" {
  run yq '.helmCharts[] | select(.name == "tibco-cp-base") | .values.content' "${CP_RECIPE}"
  [ "$status" -eq 0 ]
  [[ "$output" == *'enabled: ${CP_ENABLE_AI_AGENT_CONFIG}'* ]]
  [[ "$output" == *'enabled: ${TP_AI_ENABLE_MCP_HUB}'* ]]
}

@test "cp-core: the independent Enable toggles are gone from guiEnv" {
  run yq '.meta.guiEnv | has("GUI_TP_AI_ENABLE_MCP_HUB") or has("GUI_CP_ENABLE_AI_AGENT_CONFIG")' "${CP_RECIPE}"
  [ "$output" = "false" ]
}

# ---- automation recipe (05-tp-auto-deploy-dp.yaml / pp-maintain-tp-automation-o11y) ----------

@test "automation: the gateway deploy is the explicit Deploy MCP Gateway value (install pipelines set it)" {
  run derive "${AUTO_RECIPE}" TP_AI_ENABLE_MCP_HUB GUI_TP_AI_ENABLE_MCP_HUB=true
  [ "$output" = "true" ]
  run derive "${AUTO_RECIPE}" TP_AI_ENABLE_MCP_HUB GUI_TP_AI_ENABLE_MCP_HUB=false
  [ "$output" = "false" ]
  run derive "${AUTO_RECIPE}" TP_AI_ENABLE_MCP_HUB
  [ "$output" = "false" ]
}

@test "automation: no second key can silently override Deploy MCP Gateway on a re-run" {
  # A generated 05 recipe is re-run (run.sh 5, the maintain UI); a hidden key that wins over the
  # visible toggle would make unchecking "Deploy MCP Gateway" do nothing.
  run yq '.meta.guiEnv | has("GUI_CP_INSTALL_PLATFORM_MCP_HUB")' "${AUTO_RECIPE}"
  [ "$output" = "false" ]
  run yq '.meta.guiEnv.GUI_TP_AI_ENABLE_MCP_HUB' "${AUTO_RECIPE}"
  [ "$output" = "false" ]
}

@test "automation: deploy-mcp-hub is gated on TP_AI_ENABLE_MCP_HUB" {
  run yq '.tasks[] | select(.name == "deploy-mcp-hub") | .condition' "${AUTO_RECIPE}"
  [ "$output" = '${TP_AI_ENABLE_MCP_HUB}' ]
}

# ---- menus ---------------------------------------------------------------------------------

@test "cp-core menu: no Enable MCP Hub / Enable AI Agent Config option" {
  m="$(menu pp-deploy-cp-core-on-prem.yaml)"
  run yq '[.options[] | select(.reference == "meta.guiEnv.GUI_TP_AI_ENABLE_MCP_HUB" or .reference == "meta.guiEnv.GUI_CP_ENABLE_AI_AGENT_CONFIG")] | length' "$m"
  [ "$output" = "0" ]
}

@test "cp-core menu: each chart sub-option sits directly under its Install toggle and greys out with it" {
  m="$(menu pp-deploy-cp-core-on-prem.yaml)"
  while read -r parent child; do
    run option_after "$m" "${parent}"
    [ "$output" = "meta.guiEnv.${child}" ]
    run yq ".options[] | select(.reference == \"meta.guiEnv.${parent}\") | .enableOtherFieldsWhenSet | join(\",\")" "$m"
    [ "$output" = "meta.guiEnv.${child}" ]
    run yq "[.options[] | select(.reference == \"meta.guiEnv.${parent}\" or .reference == \"meta.guiEnv.${child}\") | .groupIndex] | unique | length" "$m"
    [ "$output" = "1" ]
    run yq ".options[] | select(.reference == \"meta.guiEnv.${child}\") | .description" "$m"
    [[ "$output" == *"Only applies when tibco-cp-"*" is installed."* ]]
  done <<'PAIRS'
GUI_CP_INSTALL_PLATFORM_INTEGRATION_BW GUI_TP_AI_ENABLE_BW_MCP_SERVER
GUI_CP_INSTALL_PLATFORM_INTEGRATION_FLOGO GUI_TP_AI_ENABLE_FLOGO_MCP_SERVER
GUI_CP_INSTALL_PLATFORM_MCP_HUB GUI_CP_MCP_HUB_PERSISTENCE
PAIRS
}

@test "maintain menu: the gateway action is labelled Deploy MCP Gateway" {
  m="$(menu pp-maintain-tp-automation-o11y.yaml)"
  run yq '.options[] | select(.reference == "meta.guiEnv.GUI_TP_AI_ENABLE_MCP_HUB") | .name' "$m"
  [ "$output" = "Deploy MCP Gateway" ]
}

@test "tp-base menus: test tools and Langfuse state which CP add-on they need" {
  for f in pp-deploy-tp-base-on-prem.yaml pp-deploy-tp-base-on-prem-cert.yaml; do
    m="$(menu "$f")"
    run yq '.options[] | select(.reference == "meta.guiEnv.GUI_TP_MCP_TEST_TOOLS_INSTALL") | .description' "$m"
    [[ "$output" == *"Install tibco-cp-mcp-hub"* ]]
    run yq '.options[] | select(.reference == "meta.guiEnv.GUI_TP_INSTALL_LANGFUSE") | .description' "$m"
    [[ "$output" == *"Install tibco-cp-ai-agent"* ]]
  done
}
