#!/usr/bin/env bats
#
# The MCP Hub chart (tibco-cp-mcp-hub) default is an EXACT GA version, never a range. PCP-26423.
#
# Bug: the on-prem and upgrade recipes defaulted the hub chart to "~1.17.0-0". A range that admits
# prereleases is resolved by helm (`helm pull --version`, charts/helm-install/scripts/_funcs_helm.sh)
# to the highest SemVer precedence in the repo index, and SemVer ranks an alphanumeric prerelease
# identifier above every numeric one. So a feature-branch build can outrank the numbered builds of
# its line: against the tibco/tp-helm-charts index, "~1.17.0-0" resolved to the branch build
# 1.17.1-alpha.95-db-lifecycle-4 (and "~1.22.0-0" to 1.22.0-alpha.52-PCP-25082), while the public
# index the recipes default to has no 1.17 hub chart at all, so there the default resolved to
# nothing. An exact version can only ever resolve to itself.
#
# The pin is bumped at each MCP Hub GA (the sync-public-chart-versions skill lists the hub chart),
# so this guard checks the SHAPE of the pin and that the four recipe sites that carry it agree,
# never a particular number: it needs no edit on a bump.
#
# Not covered here: docs/recipes/automation/tp-setup/bootstrap/mcps/tp_automation_mcp_server/config.py
# still carries "~1.17.0-0". It is latent (exported to automation tasks, read by none), and any
# runtime edit under bootstrap/ needs an automation image release, so it is aligned at the next one.
#
# Interpreter-free like the other recipe guards: the BATS runner has yq but no helm and no python,
# so the recipes are read from their SOURCE files.
#

bats_require_minimum_version 1.5.0

export PROJECT_ROOT="$(cd "$(dirname "${BATS_TEST_DIRNAME}")/../.." && pwd)"
ONPREM_RECIPE="${PROJECT_ROOT}/charts/provisioner-config-local/recipes/pp-deploy-cp-core-on-prem.yaml"
# The upgrade recipe is embedded as a string under .recipe of this GUI config.
UPGRADE_CONFIG="${PROJECT_ROOT}/charts/provisioner-config-local/config/pp-deploy-cp-core-upgrade.yaml"

HUB_CHART="tibco-cp-mcp-hub"

setup() {
  UPGRADE_RECIPE="${BATS_TEST_TMPDIR}/pp-deploy-cp-core-upgrade.recipe.yaml"
  yq '.recipe' "${UPGRADE_CONFIG}" > "${UPGRADE_RECIPE}"
}

# An exact GA version: MAJOR.MINOR.PATCH and nothing else. No range operator (~ ^ x * > < =),
# no prerelease (a pinned alpha is still a build, not a GA), no "v" prefix, no whitespace.
is_exact_ga() {
  [[ "$1" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]
}

gui_default() { # $1: recipe file
  yq '.meta.guiEnv.GUI_CP_PLATFORM_MCP_HUB_VERSION' "$1"
}

chart_version_template() { # $1: recipe file
  CHART="${HUB_CHART}" yq '.helmCharts[] | select(.name == strenv(CHART)) | .version' "$1"
}

# The version the pipeline hands to helm for the hub chart, for a given GUI value. Mirror of
# common::export_variables (charts/common-dependency/scripts/_functions.sh): every guiEnv and then
# every globalEnvVariable entry is applied as `eval export "${_key}"="${_value}"`. The chart entry is
# then rendered by envsubst; the wiring test below pins that entry to exactly
# ${CP_PLATFORM_MCP_HUB_VERSION}, so the evaluated variable IS the version helm receives.
pipeline_hub_version() { # $1: recipe file, $2: GUI_CP_PLATFORM_MCP_HUB_VERSION ("" = left empty)
  local _expr
  _expr="$(yq '.meta.globalEnvVariable.CP_PLATFORM_MCP_HUB_VERSION' "$1")"
  [ -n "${_expr}" ] && [ "${_expr}" != "null" ] || {
    echo "no globalEnvVariable.CP_PLATFORM_MCP_HUB_VERSION in $1" >&2
    return 1
  }
  (
    eval export GUI_CP_PLATFORM_MCP_HUB_VERSION="$2"
    eval export CP_PLATFORM_MCP_HUB_VERSION="${_expr}"
    printf '%s' "${CP_PLATFORM_MCP_HUB_VERSION}"
  )
}

# ============================================================================
# (a) The shape check itself: it must refuse every form that resolves to a build
# ============================================================================

@test "the shape check refuses ranges, prereleases and latest, and accepts an exact GA" {
  local refused
  for refused in "~1.17.0-0" "~1.22.0-0" "1.22.x-0" ">=1.22.0-0 <1.23.0-0" "^1.22.0-0" "^1.0.0" \
      "1.21.*" "1.21" "v1.21.0" "1.22.0-alpha.105" "1.22.0-alpha.52-PCP-25082" \
      "1.17.1-alpha.95-db-lifecycle-4" "latest" "" " 1.21.0" "1.21.0 " "null"; do
    if is_exact_ga "${refused}"; then
      echo "the shape check accepted '${refused}'" >&2
      return 1
    fi
  done
  is_exact_ga "1.21.0"
  is_exact_ga "1.22.0"
  is_exact_ga "10.0.12"
}

# ============================================================================
# (b) The on-prem install recipe
# ============================================================================

@test "on-prem: the GUI default for the hub chart is an exact GA version" {
  run gui_default "${ONPREM_RECIPE}"
  [ "$status" -eq 0 ]
  is_exact_ga "$output" || {
    echo "GUI_CP_PLATFORM_MCP_HUB_VERSION is '$output', not an exact GA version" >&2
    return 1
  }
}

@test "on-prem: with the GUI field left empty, the fallback is the same exact GA version" {
  local default_pin
  default_pin="$(gui_default "${ONPREM_RECIPE}")"
  run pipeline_hub_version "${ONPREM_RECIPE}" ""
  [ "$status" -eq 0 ]
  is_exact_ga "$output" || {
    echo "an empty GUI field resolves to '$output', not an exact GA version" >&2
    return 1
  }
  [ "$output" = "${default_pin}" ]
}

@test "on-prem: with the GUI default, helm receives that exact version" {
  local default_pin
  default_pin="$(gui_default "${ONPREM_RECIPE}")"
  run pipeline_hub_version "${ONPREM_RECIPE}" "${default_pin}"
  [ "$status" -eq 0 ]
  [ "$output" = "${default_pin}" ]
  is_exact_ga "$output"
}

@test "on-prem: the hub chart entry takes its version from CP_PLATFORM_MCP_HUB_VERSION" {
  run chart_version_template "${ONPREM_RECIPE}"
  [ "$status" -eq 0 ]
  [ "$output" = '${CP_PLATFORM_MCP_HUB_VERSION}' ]
}

# ============================================================================
# (c) The upgrade recipe (embedded in the GUI config)
# ============================================================================

@test "upgrade: the GUI default for the hub chart is an exact GA version" {
  run gui_default "${UPGRADE_RECIPE}"
  [ "$status" -eq 0 ]
  is_exact_ga "$output" || {
    echo "GUI_CP_PLATFORM_MCP_HUB_VERSION is '$output', not an exact GA version" >&2
    return 1
  }
}

@test "upgrade: with the GUI field left empty, the fallback is the same exact GA version" {
  local default_pin
  default_pin="$(gui_default "${UPGRADE_RECIPE}")"
  run pipeline_hub_version "${UPGRADE_RECIPE}" ""
  [ "$status" -eq 0 ]
  is_exact_ga "$output" || {
    echo "an empty GUI field resolves to '$output', not an exact GA version" >&2
    return 1
  }
  [ "$output" = "${default_pin}" ]
}

@test "upgrade: the hub chart entry takes its version from CP_PLATFORM_MCP_HUB_VERSION" {
  run chart_version_template "${UPGRADE_RECIPE}"
  [ "$status" -eq 0 ]
  [ "$output" = '${CP_PLATFORM_MCP_HUB_VERSION}' ]
}

# ============================================================================
# (d) One pin, four recipe sites: they cannot diverge
# ============================================================================

@test "the on-prem and upgrade recipes carry one pin at all four sites" {
  local onprem upgrade onprem_empty upgrade_empty
  onprem="$(gui_default "${ONPREM_RECIPE}")"
  upgrade="$(gui_default "${UPGRADE_RECIPE}")"
  onprem_empty="$(pipeline_hub_version "${ONPREM_RECIPE}" "")"
  upgrade_empty="$(pipeline_hub_version "${UPGRADE_RECIPE}" "")"
  is_exact_ga "${onprem}" || {
    echo "on-prem pin '${onprem}' is not an exact GA version" >&2
    return 1
  }
  local site
  for site in "${upgrade}" "${onprem_empty}" "${upgrade_empty}"; do
    [ "${site}" = "${onprem}" ] || {
      echo "hub chart pins diverge: on-prem='${onprem}' upgrade='${upgrade}'" \
        "on-prem-fallback='${onprem_empty}' upgrade-fallback='${upgrade_empty}'" >&2
      return 1
    }
  done
}
