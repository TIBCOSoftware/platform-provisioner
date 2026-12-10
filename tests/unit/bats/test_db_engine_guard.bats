#!/usr/bin/env bats
#
# Regression tests for the DB engine selector shared by the on-prem base recipes
# (tp-base-on-prem.yaml, tp-base-on-prem-https.yaml) and the Control Plane recipe
# (pp-deploy-cp-core-on-prem.yaml).
#
# The engine is picked in the GUI as a string (postgres | oracle) and everything else is
# DERIVED from it inside .meta.globalEnvVariable: TP_INSTALL_ORACLE becomes the literal
# "true"/"false" a helmCharts condition can be compared against, and the CP DB host / port
# / user name / name switch to the in-cluster Oracle service. Those derivations are plain
# `$(if ...)` command substitutions evaluated in DECLARATION ORDER, so a key that reads
# ${CP_DB_ENGINE} before CP_DB_ENGINE is declared silently resolves to the empty string:
# no error, no failed task, just a Control Plane quietly wired to the wrong database.
# Group (b) is the guard for exactly that.
#
# Coverage is deliberately interpreter-free: the BATS job has bats-core + yq (and gettext)
# but no helm and no python, so the recipes are asserted against their SOURCE files rather
# than a helm-rendered artifact. The rendered ConfigMap is covered separately by
# charts/provisioner-config-local/tests/config_test.yaml.
#

bats_require_minimum_version 1.5.0

export PROJECT_ROOT="$(cd "$(dirname "${BATS_TEST_DIRNAME}")/../.." && pwd)"
RECIPES="${PROJECT_ROOT}/charts/provisioner-config-local/recipes"
CP_RECIPE="${RECIPES}/pp-deploy-cp-core-on-prem.yaml"
BASE_RECIPE="${RECIPES}/tp-base-on-prem.yaml"
BASE_HTTPS_RECIPE="${RECIPES}/tp-base-on-prem-https.yaml"
GUARD_TASK="validate-db-engine"

guard_body() {
  yq e '.preTasks[0].script.content' "$1"
}

guard_field() {
  yq e ".preTasks[0].${2}" "$1"
}

# Position of a key inside .meta.globalEnvVariable, in declaration order. Empty when the
# key is absent, which every caller asserts against before comparing.
env_index() {
  KEY="$2" yq e '.meta.globalEnvVariable | keys | to_entries | .[] | select(.value == strenv(KEY)) | .key' "$1"
}

# Mirror of common::replace_env_variables (charts/common-dependency/scripts/_functions.sh):
# envsubst is SCOPED to the keys declared under .meta.globalEnvVariable.
envsubst_keys() {
  yq e '.meta.globalEnvVariable | keys | .[] | " $" + .' "$1" | tr '\n' ' '
}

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

# Run an extracted guard body. Both variables are pre-seeded empty so an ambient CP_DB_*
# in the developer's shell cannot decide the verdict; `env` applies assignments left to
# right, so "$@" overrides.
# tibco-cp-base is seeded ON (the recipe default) and every JDBC driver input EMPTY, so an
# oracle row only passes when it names a driver itself, and an ambient CP_JDBC_DRIVER_*
# cannot quietly satisfy the driver check.
# The MCP Hub inputs are seeded to the recipe defaults (Hub off, disable) for
# the same reason: an ambient CP_INSTALL_PLATFORM_MCP_HUB=true must not decide an oracle row.
run_cp_guard() {
  env CP_DB_ENGINE= CP_MANAGE_DB_SCHEMA= CP_ORACLE_VERSION=19c CP_ORACLE_DB_NAME=ORCLPDB1 \
    CP_INSTALL_TIBCO_CP_BASE=true \
    CP_INSTALL_PLATFORM_MCP_HUB=false CP_DB_SSL_MODE=disable \
    CP_JDBC_DRIVER_SOURCE= CP_JDBC_DRIVER_IMAGE_NAME= CP_JDBC_DRIVER_IMAGE_TAG= CP_JDBC_DRIVER_PVC_CLAIM= \
    "$@" bash "${CP_BODY}"
}

# A complete JDBC driver from each source, as the derived globals hand it to the guard. An
# oracle row that is not ABOUT the driver passes one of these, so it still reaches the arm
# it is testing.
JDBC_IMAGE=(CP_JDBC_DRIVER_SOURCE=image CP_JDBC_DRIVER_IMAGE_NAME=tp-idm-oracle-jdbc CP_JDBC_DRIVER_IMAGE_TAG=23.5.0.24.07 CP_JDBC_DRIVER_PVC_CLAIM=)
JDBC_PVC=(CP_JDBC_DRIVER_SOURCE=pvc CP_JDBC_DRIVER_IMAGE_NAME= CP_JDBC_DRIVER_IMAGE_TAG= CP_JDBC_DRIVER_PVC_CLAIM=oracle-jdbc)

# The oracle arm makes TWO lookups against on-premises-third-party: `helm show chart` has
# to name the oracledb dependency, and `helm show values` has to carry a preset for the
# selected Oracle version. These stubs decide whether each lookup succeeds, so the guard
# logic is what is under test rather than network reachability.
# Both are piped into a content check, so the stub must control the OUTPUT, not just the
# exit code: a chart that resolves but declares no oracledb dependency has to be refused
# (which is the case the public repo actually ships), and so does one that resolves with
# the subchart but predates the version presets.
# $1 is the dependency answer; HELM_PRESET=0 makes it an older, preset-less chart.
stub_helm() {
  mkdir -p "${BATS_TEST_TMPDIR}/bin"
  local _deps _values
  if [ "$1" = "0" ]; then
    _deps='dependencies:\n- name: postgresql\n- name: oracledb\n'
  else
    _deps='dependencies:\n- name: postgresql\n- name: redis\n'
  fi
  # The guard probes the SELECTOR (.oracledb.database.version), not the preset table:
  # `helm show values` exposes the parent chart's values only, and the preset table lives
  # in the oracledb subchart. "1" is a chart that understands the selector; "0" is one that
  # predates it and would drop database.version as an unknown key.
  if [ "${HELM_PRESET:-1}" = "1" ]; then
    _values='oracledb:\n  database:\n    version: "23ai"\n'
  else
    _values='oracledb:\n  database:\n    sid: ""\n'
  fi
  cat > "${BATS_TEST_TMPDIR}/bin/helm" <<EOF
#!/usr/bin/env bash
if [ "\$2" = "values" ]; then
  printf '${_values}'
else
  printf '${_deps}'
fi
exit 0
EOF
  chmod +x "${BATS_TEST_TMPDIR}/bin/helm"
}

# The Oracle version defaults to the COHERENT 19c set, so a row that does not care about
# the version still reaches the oracle arm; rows that do care override one member of the
# set to prove the consistency check actually looks at it.
run_base_guard() {
  stub_helm "${HELM_RC:-0}"
  env PATH="${BATS_TEST_TMPDIR}/bin:${PATH}" TP_DB_ENGINE= \
    TP_ORACLE_VERSION=19c TP_ORACLE_SID=ORCLCDB TP_ORACLE_PDB=ORCLPDB1 \
    "$@" bash "${BASE_BODY}"
}

run_https_guard() {
  stub_helm "${HELM_RC:-0}"
  env PATH="${BATS_TEST_TMPDIR}/bin:${PATH}" TP_DB_ENGINE= \
    TP_ORACLE_VERSION=19c TP_ORACLE_SID=ORCLCDB TP_ORACLE_PDB=ORCLPDB1 \
    "$@" bash "${BASE_HTTPS_BODY}"
}

setup() {
  CP_BODY="${BATS_TEST_TMPDIR}/cp-guard.sh"
  BASE_BODY="${BATS_TEST_TMPDIR}/base-guard.sh"
  BASE_HTTPS_BODY="${BATS_TEST_TMPDIR}/base-https-guard.sh"
  guard_body "${CP_RECIPE}" > "${CP_BODY}"
  guard_body "${BASE_RECIPE}" > "${BASE_BODY}"
  guard_body "${BASE_HTTPS_RECIPE}" > "${BASE_HTTPS_BODY}"
}

# ============================================================================
# (a) Source-recipe structure — asserted against the source YAML, not a render
# ============================================================================

@test "all three edited recipes are parseable YAML" {
  # One `run` per file: a recipe broken by the engine edit must red on its own line
  # rather than hide behind whichever file yq happened to reach first.
  run yq e '.' "${CP_RECIPE}"
  [ "$status" -eq 0 ]
  run yq e '.' "${BASE_RECIPE}"
  [ "$status" -eq 0 ]
  run yq e '.' "${BASE_HTTPS_RECIPE}"
  [ "$status" -eq 0 ]
}

@test "the engine guard is the FIRST preTask of all three recipes" {
  # First, so it refuses a bad engine before any task touches the cluster.
  run guard_field "${CP_RECIPE}" name
  [ "$output" = "${GUARD_TASK}" ]
  run guard_field "${BASE_RECIPE}" name
  [ "$output" = "${GUARD_TASK}" ]
  run guard_field "${BASE_HTTPS_RECIPE}" name
  [ "$output" = "${GUARD_TASK}" ]
}

@test "the engine guard fails the run: ignoreErrors is false everywhere" {
  # ignoreErrors: true turns the whole task into an expensive echo.
  run guard_field "${CP_RECIPE}" script.ignoreErrors
  [ "$output" = "false" ]
  run guard_field "${BASE_RECIPE}" script.ignoreErrors
  [ "$output" = "false" ]
  run guard_field "${BASE_HTTPS_RECIPE}" script.ignoreErrors
  [ "$output" = "false" ]
}

@test "the engine guard is unconditional" {
  # A condition on a validation task is a way to skip validation.
  run guard_field "${CP_RECIPE}" condition
  [ "$output" = "null" ]
  run guard_field "${BASE_RECIPE}" condition
  [ "$output" = "null" ]
  run guard_field "${BASE_HTTPS_RECIPE}" condition
  [ "$output" = "null" ]
}

@test "the engine guard pins fileName: script.sh so the runner cannot execute a different file" {
  # run_task resolves what it EXECUTES from .fileName, else ${PIPELINE_RUNNER_SCRIPT_NAME_SH},
  # else script.sh. Leave it unset with that global pointing elsewhere and the guard silently
  # vanishes — fail-open is the worst outcome for a task whose only job is to fail the run.
  run guard_field "${CP_RECIPE}" script.fileName
  [ "$output" = "script.sh" ]
  run guard_field "${BASE_RECIPE}" script.fileName
  [ "$output" = "script.sh" ]
  run guard_field "${BASE_HTTPS_RECIPE}" script.fileName
  [ "$output" = "script.sh" ]
}

@test "every guard body is valid bash and fails the task on an unknown engine" {
  [ -s "${CP_BODY}" ]
  run bash -n "${CP_BODY}"
  [ "$status" -eq 0 ]
  # Fatal arms: an unknown engine, an unknown Oracle version, an empty PDB name, an
  # explicit PDB that is the OTHER version's, and an oracle install of tibco-cp-base with
  # no complete JDBC driver (identity management ships none for Oracle), and one for the
  # MCP Hub on oracle: a CP SSL mode that is neither disable nor verify-full (the only two
  # the Hub's Oracle arm takes). verify-full with the Hub only notes what it needs.
  run grep -c 'exit 1' "${CP_BODY}"
  [ "$output" = "6" ]

  [ -s "${BASE_BODY}" ]
  run bash -n "${BASE_BODY}"
  [ "$status" -eq 0 ]
  # Five refusal paths now: an unresolvable oracle chart, an unknown Oracle version, an
  # incoherent version/sid/pdb set, a chart carrying no preset for that version,
  # and an unknown engine.
  run grep -c 'exit 1' "${BASE_BODY}"
  [ "$output" = "5" ]

  [ -s "${BASE_HTTPS_BODY}" ]
  run bash -n "${BASE_HTTPS_BODY}"
  [ "$status" -eq 0 ]
  run grep -c 'exit 1' "${BASE_HTTPS_BODY}"
  [ "$output" = "5" ]
}

@test "no guard body uses a construct envsubst cannot render" {
  # envsubst has no :- default support; ${VAR:-x} renders as the empty string, which here
  # would turn a valid engine into the unknown-engine arm. grep exits 2 on a missing file
  # (which also satisfies "-ne 0"), so require a non-empty body and grep to exit exactly 1.
  [ -s "${CP_BODY}" ]
  run grep -nE '\$\{[A-Za-z_][A-Za-z0-9_]*:-' "${CP_BODY}"
  [ "$status" -eq 1 ]
  # The JDBC driver check is in the CP body, so the rule above actually covers its lines.
  grep -q 'CP_JDBC_DRIVER_' "${CP_BODY}"
  [ -s "${BASE_BODY}" ]
  run grep -nE '\$\{[A-Za-z_][A-Za-z0-9_]*:-' "${BASE_BODY}"
  [ "$status" -eq 1 ]
  [ -s "${BASE_HTTPS_BODY}" ]
  run grep -nE '\$\{[A-Za-z_][A-Za-z0-9_]*:-' "${BASE_HTTPS_BODY}"
  [ "$status" -eq 1 ]
}

# ============================================================================
# (b) Declaration ORDER inside .meta.globalEnvVariable — the silent-breakage
#     guard. The derived keys are `$(if ...)` substitutions that read an
#     EARLIER key; move the engine below a consumer and the consumer sees "".
# ============================================================================

@test "base recipe: TP_DB_ENGINE is declared before the TP_INSTALL_ORACLE it derives" {
  local engine oracle
  engine="$(env_index "${BASE_RECIPE}" TP_DB_ENGINE)"
  oracle="$(env_index "${BASE_RECIPE}" TP_INSTALL_ORACLE)"
  # One assertion per name: a renamed key must red here, not later as an "integer
  # expression expected" from a -lt on an empty string.
  [ -n "$engine" ]
  [ -n "$oracle" ]
  [ "$engine" -lt "$oracle" ]
}

@test "base cert recipe: TP_DB_ENGINE is declared before the TP_INSTALL_ORACLE it derives" {
  local engine oracle
  engine="$(env_index "${BASE_HTTPS_RECIPE}" TP_DB_ENGINE)"
  oracle="$(env_index "${BASE_HTTPS_RECIPE}" TP_INSTALL_ORACLE)"
  [ -n "$engine" ]
  [ -n "$oracle" ]
  [ "$engine" -lt "$oracle" ]
}

@test "CP recipe: CP_DB_ENGINE is declared before every CP_DB_* value derived from it" {
  local engine host port user name driver
  engine="$(env_index "${CP_RECIPE}" CP_DB_ENGINE)"
  host="$(env_index "${CP_RECIPE}" CP_DB_HOST)"
  port="$(env_index "${CP_RECIPE}" CP_DB_PORT)"
  user="$(env_index "${CP_RECIPE}" CP_DB_USER_NAME)"
  name="$(env_index "${CP_RECIPE}" CP_DB_NAME)"
  # CP_DB_DRIVER defaults to CP_DB_ENGINE, so declaring it first would default it to
  # nothing and ship an empty driver. This list is by name, so a new CP_DB_* derived
  # from the engine must be ADDED here or it lands untested.
  driver="$(env_index "${CP_RECIPE}" CP_DB_DRIVER)"
  [ -n "$engine" ]
  [ -n "$host" ]
  [ -n "$port" ]
  [ -n "$user" ]
  [ -n "$name" ]
  [ -n "$driver" ]
  [ "$engine" -lt "$host" ]
  [ "$engine" -lt "$port" ]
  [ "$engine" -lt "$user" ]
  [ "$engine" -lt "$name" ]
  [ "$engine" -lt "$driver" ]
}

@test "base recipes: TP_ORACLE_VERSION is declared before every TP_ORACLE_* derived from it" {
  # Same trap as TP_INSTALL_ORACLE: declared below either of them and that one resolves to
  # "", which here means an empty sid or an empty pdb -- a database that boots under a name
  # nothing connects to.
  local recipe version key index
  for recipe in "${BASE_RECIPE}" "${BASE_HTTPS_RECIPE}"; do
    version="$(env_index "${recipe}" TP_ORACLE_VERSION)"
    [ -n "$version" ]
    for key in TP_ORACLE_SID TP_ORACLE_PDB; do
      index="$(env_index "${recipe}" "${key}")"
      [ -n "$index" ]
      [ "$version" -lt "$index" ]
    done
  done
}

@test "base recipes: every TP_ORACLE_* referenced in the recipe is also DECLARED" {
  # envsubst is scoped to the declared keys, so an undeclared one is left in the rendered
  # recipe as the LITERAL string ${TP_ORACLE_X} -- silently, with no error, and helm then
  # installs an image whose tag is that literal.
  local recipe declared ref
  for recipe in "${BASE_RECIPE}" "${BASE_HTTPS_RECIPE}"; do
    declared="$(yq e '.meta.globalEnvVariable | keys | .[]' "${recipe}")"
    for ref in $(grep -oE '\$\{TP_ORACLE_[A-Z_]+\}' "${recipe}" | tr -d '${}' | sort -u); do
      echo "${declared}" | grep -qx "${ref}"
    done
  done
}

@test "CP recipe: CP_ORACLE_VERSION is declared before the CP_ORACLE_DB_NAME it derives, which precedes CP_DB_NAME" {
  local version pdb name
  version="$(env_index "${CP_RECIPE}" CP_ORACLE_VERSION)"
  pdb="$(env_index "${CP_RECIPE}" CP_ORACLE_DB_NAME)"
  name="$(env_index "${CP_RECIPE}" CP_DB_NAME)"
  [ -n "$version" ]
  [ -n "$pdb" ]
  [ -n "$name" ]
  [ "$version" -lt "$pdb" ]
  [ "$pdb" -lt "$name" ]
}

@test "CP recipe: the GUI Oracle PDB default is EMPTY so the version-derived value can win" {
  # A non-empty GUI default would satisfy ${GUI_CP_ORACLE_DB_NAME:-...} on every run and
  # pin both Oracle versions to the same PDB. This is the same contract GUI_CP_DB_DRIVER
  # has, and it is the whole reason the derivation is reachable at all.
  run yq e '.meta.guiEnv.GUI_CP_ORACLE_DB_NAME' "${CP_RECIPE}"
  [ "$output" = "" ]
  run yq e '.meta.guiEnv.GUI_CP_ORACLE_VERSION' "${CP_RECIPE}"
  [ "$output" = "19c" ]
}

@test "base recipes: the Oracle version selector defaults to 19c in BOTH meta blocks" {
  local recipe
  for recipe in "${BASE_RECIPE}" "${BASE_HTTPS_RECIPE}"; do
    run yq e '.meta.guiEnv.GUI_TP_ORACLE_VERSION' "${recipe}"
    [ "$output" = "19c" ]
    run yq e '.meta.globalEnvVariable.TP_ORACLE_VERSION' "${recipe}"
    [ "$output" = '${GUI_TP_ORACLE_VERSION:-"19c"}' ]
  done
}

@test "base recipes: the oracledb values block sends NO image at all, only the version" {
  # The image belongs to the chart preset and to nothing else. A repository sent from here
  # is composed ONTO the preset's own registry, so a repository that carries a registry host
  # renders "docker.io/docker.io/..." -- a reference that lints, templates and then cannot
  # be pulled. The only safe number of recipe-side copies of the image is zero.
  local recipe values
  for recipe in "${BASE_RECIPE}" "${BASE_HTTPS_RECIPE}"; do
    values="$(yq e '.helmCharts[] | select(.releaseName == "oracle") | .values.content' "${recipe}")"
    [ -n "${values}" ]
    run grep -nE 'gvenzl/oracle-free|pgcalixto|23-slim|19\.3\.0-ee|FREEPDB1|ORCLPDB1|ORCLCDB' <<< "${values}"
    [ "$status" -eq 1 ]
    # No image key, and no derived image variable reaching it.
    run yq e '.oracledb.image' <<< "${values}"
    [ "$output" = "null" ]
    run grep -nE 'TP_ORACLE_IMAGE_' <<< "${values}"
    [ "$status" -eq 1 ]
    grep -q 'version: ${TP_ORACLE_VERSION}' <<< "${values}"
    grep -q 'sid: ${TP_ORACLE_SID}' <<< "${values}"
    grep -q 'pdb: ${TP_ORACLE_PDB}' <<< "${values}"
    # A mirrored preset leaves its registry empty and follows the configured registry, so
    # this release must not pin the global registry to "".
    grep -q 'url: "${TP_CONTAINER_REGISTRY_URL}"' <<< "${values}"
  done
}

@test "base recipes: no TP_ORACLE_IMAGE_* derivation survives anywhere in the recipe" {
  local recipe
  for recipe in "${BASE_RECIPE}" "${BASE_HTTPS_RECIPE}"; do
    run grep -nE 'TP_ORACLE_IMAGE_[A-Z_]+' "${recipe}"
    [ "$status" -eq 1 ]
  done
}

@test "CP recipe: the Keycloak DB keys are declared after the CP DB keys they fall back to" {
  # Keycloak always talks to the shared PostgreSQL pod, so on the postgres arm
  # CP_KEYCLOAK_DB_HOST/PORT echo CP_DB_HOST/CP_DB_PORT. Declared first, they would
  # echo nothing and Keycloak would get "jdbc:postgresql://:/keycloak".
  local engine host port kc_host kc_port kc_password
  engine="$(env_index "${CP_RECIPE}" CP_DB_ENGINE)"
  host="$(env_index "${CP_RECIPE}" CP_DB_HOST)"
  port="$(env_index "${CP_RECIPE}" CP_DB_PORT)"
  kc_host="$(env_index "${CP_RECIPE}" CP_KEYCLOAK_DB_HOST)"
  kc_port="$(env_index "${CP_RECIPE}" CP_KEYCLOAK_DB_PORT)"
  kc_password="$(env_index "${CP_RECIPE}" CP_KEYCLOAK_DB_PASSWORD)"
  [ -n "$engine" ]
  [ -n "$host" ]
  [ -n "$port" ]
  [ -n "$kc_host" ]
  [ -n "$kc_port" ]
  [ -n "$kc_password" ]
  [ "$engine" -lt "$kc_host" ]
  [ "$engine" -lt "$kc_port" ]
  [ "$engine" -lt "$kc_password" ]
  [ "$host" -lt "$kc_host" ]
  [ "$port" -lt "$kc_port" ]
  [ "$host" -lt "$kc_password" ]
}

@test "CP recipe: the JDBC driver PVC claim is declared before the source derived from it" {
  # CP_JDBC_DRIVER_SOURCE is "pvc" when a claim is given, else "image". Declared above the
  # claim it would always read "" and pick image, so a PVC-only install ships no driver.
  local engine claim source
  engine="$(env_index "${CP_RECIPE}" CP_DB_ENGINE)"
  claim="$(env_index "${CP_RECIPE}" CP_JDBC_DRIVER_PVC_CLAIM)"
  source="$(env_index "${CP_RECIPE}" CP_JDBC_DRIVER_SOURCE)"
  [ -n "$engine" ]
  [ -n "$claim" ]
  [ -n "$source" ]
  [ "$claim" -lt "$source" ]
  [ "$engine" -lt "$claim" ]
  [ "$engine" -lt "$source" ]
}

@test "CP recipe: the JDBC driver source is pvc when a claim is given, else image" {
  local claim
  # Default run: nothing set. No claim, so the source is image (which then needs a name+tag).
  claim="$(GUI_CP_JDBC_DRIVER_PVC_CLAIM= eval_derived "${CP_RECIPE}" CP_JDBC_DRIVER_PVC_CLAIM)"
  [ -z "$claim" ]
  [ "$(CP_JDBC_DRIVER_PVC_CLAIM= eval_derived "${CP_RECIPE}" CP_JDBC_DRIVER_SOURCE)" = "image" ]

  claim="$(GUI_CP_JDBC_DRIVER_PVC_CLAIM=oracle-jdbc eval_derived "${CP_RECIPE}" CP_JDBC_DRIVER_PVC_CLAIM)"
  [ "$claim" = "oracle-jdbc" ]
  [ "$(CP_JDBC_DRIVER_PVC_CLAIM="$claim" eval_derived "${CP_RECIPE}" CP_JDBC_DRIVER_SOURCE)" = "pvc" ]

  # A claim wins even when an image is ALSO given: the two sources never both reach the chart.
  [ "$(CP_JDBC_DRIVER_PVC_CLAIM=oracle-jdbc CP_JDBC_DRIVER_IMAGE_NAME=tp-idm-oracle-jdbc \
       CP_JDBC_DRIVER_IMAGE_TAG=23.5.0.24.07 eval_derived "${CP_RECIPE}" CP_JDBC_DRIVER_SOURCE)" = "pvc" ]
}

@test "CP recipe: every CP_JDBC_DRIVER_* is in the envsubst scope" {
  # Undeclared, it reaches the chart as the LITERAL string ${CP_JDBC_DRIVER_X}: a driver image
  # whose name is that literal, which renders and then fails to pull.
  local keys key
  keys="$(envsubst_keys "${CP_RECIPE}")"
  for key in CP_JDBC_DRIVER_SOURCE CP_JDBC_DRIVER_IMAGE_NAME CP_JDBC_DRIVER_IMAGE_TAG CP_JDBC_DRIVER_PVC_CLAIM; do
    [[ " ${keys} " == *" \$${key} "* ]]
  done
}

# The values a named helmCharts entry is handed, re-parsed as YAML.
hub_values() {
  yq e '.helmCharts[] | select(.name == "tibco-cp-mcp-hub") | .values.content' "${CP_RECIPE}" \
    | yq e "$1" -
}

# Same, for tibco-cp-base: the only release that takes the JDBC driver.
base_values() {
  yq e '.helmCharts[] | select(.name == "tibco-cp-base") | .values.content' "${CP_RECIPE}" \
    | yq e "$1" -
}

@test "CP recipe: tibco-cp-base receives the JDBC driver from the CP_JDBC_DRIVER_* globals" {
  local key
  run base_values '.global.tibco.jdbcDriver | tag'
  [ "$status" -eq 0 ]
  [ "$output" = "!!map" ]
  run base_values '.global.tibco.jdbcDriver.image.tag'
  [ "$output" = '${CP_JDBC_DRIVER_IMAGE_TAG}' ]
  # Every input reaches the block as its own placeholder, never as a literal.
  run base_values '.global.tibco.jdbcDriver | .. | select(tag == "!!str")'
  [ "$status" -eq 0 ]
  for key in CP_JDBC_DRIVER_SOURCE CP_JDBC_DRIVER_IMAGE_NAME CP_JDBC_DRIVER_IMAGE_TAG CP_JDBC_DRIVER_PVC_CLAIM; do
    [[ "$output" == *"\${${key}}"* ]]
  done
}

@test "CP recipe: the JDBC driver block carries no registry, repository, pull secret or subPath" {
  # The driver image follows the CP container registry and its pull secret, and the chart
  # owns the mount path. A recipe-side copy of any of them is a second source that drifts.
  run base_values '[.global.tibco.jdbcDriver | .. | select(tag == "!!map") | keys | .[]] | .[]'
  [ "$status" -eq 0 ]
  [ -n "$output" ]
  run grep -inE '^(registry|repository|pullSecrets?|imagePullSecrets?|subPath)$' <<< "$output"
  [ "$status" -eq 1 ]
}

@test "CP recipe: the MCP Hub release does NOT receive the JDBC driver" {
  # The driver is a tibco-cp-base (identity management) concern only.
  local hub
  hub="$(yq e '.helmCharts[] | select(.name == "tibco-cp-mcp-hub") | .values.content' "${CP_RECIPE}")"
  [ -n "$hub" ]
  run grep -nE 'jdbcDriver|CP_JDBC_DRIVER_' <<< "$hub"
  [ "$status" -eq 1 ]
}

@test "envsubst: the rendered JDBC driver image tag stays a STRING" {
  # A tag such as 23.5 is a YAML float unquoted, and the chart would be handed 23.5 as a
  # number (or 23.50 as 23.5). The recipe must quote it.
  if ! command -v envsubst >/dev/null 2>&1; then
    skip "envsubst (gettext) not available"
  fi
  local content keys tag
  content="$(yq e '.helmCharts[] | select(.name == "tibco-cp-base") | .values.content' "${CP_RECIPE}")"
  [ -n "$content" ]
  keys="$(envsubst_keys "${CP_RECIPE}")"
  for tag in 23.5.0.24.07 23.5; do
    run yq e '.global.tibco.jdbcDriver.image.tag | tag' - \
      <<< "$(env -i PATH="${PATH}" CP_JDBC_DRIVER_SOURCE=image CP_JDBC_DRIVER_IMAGE_NAME=tp-idm-oracle-jdbc \
               CP_JDBC_DRIVER_IMAGE_TAG="${tag}" envsubst "${keys}" <<< "${content}")"
    [ "$status" -eq 0 ]
    [ "$output" = "!!str" ]
    run yq e '.global.tibco.jdbcDriver.image.tag' - \
      <<< "$(env -i PATH="${PATH}" CP_JDBC_DRIVER_IMAGE_TAG="${tag}" envsubst "${keys}" <<< "${content}")"
    [ "$output" = "${tag}" ]
  done
}

@test "CP recipe: the MCP Hub release receives its OWN engine, from CP_DB_ENGINE" {
  run hub_values '.global.tibco.mcpHub.db.type'
  [ "$status" -eq 0 ]
  [ "$output" = '${CP_DB_ENGINE}' ]
}

@test "CP recipe: the MCP Hub release also receives the CP engine, so the chart guard is armed" {
  run hub_values '.global.external.db_type'
  [ "$status" -eq 0 ]
  [ "$output" = '${CP_DB_ENGINE}' ]
}

@test "CP recipe: both MCP Hub engine keys are the SAME variable, never a literal" {
  run hub_values '[.global.tibco.mcpHub.db.type, .global.external.db_type] | unique | length'
  [ "$output" = "1" ]
  run hub_values '.global.tibco.mcpHub.db.type | test("^\\$\\{CP_DB_ENGINE\\}$")'
  [ "$output" = "true" ]
}

ai_agent_values() {
  yq e '.helmCharts[] | select(.name == "tibco-cp-ai-agent") | .values.content' "${CP_RECIPE}" \
    | yq e "$1" -
}

@test "CP recipe: the ai-agent release receives the CP engine, so oracle CPs get the oracle schema Job" {
  # The chart treats a missing db_type as postgres and runs psql against the Oracle listener.
  run ai_agent_values '.global.external.db_type'
  [ "$status" -eq 0 ]
  [ "$output" = '${CP_DB_ENGINE}' ]
}

@test "CP recipe: the ai-agent release receives the CP DB name, which its oracle validator requires" {
  run ai_agent_values '.global.external.db_name'
  [ "$status" -eq 0 ]
  [ "$output" = '${CP_DB_NAME}' ]
}

@test "CP recipe: the ai-agent release keeps db_ssl_mode at disable, the only value it accepts on oracle" {
  run ai_agent_values '.global.external.db_ssl_mode'
  [ "$status" -eq 0 ]
  [ "$output" = 'disable' ]
}

@test "CP recipe: the MCP Hub release does NOT receive manageDbSchema" {
  # Deliberate divergence from base/hawk/ai-agent. Setting it false drops the Hub's db-setup
  # Job while leaving the check-sql-schema-version initContainer, so the Hub never starts.
  run hub_values '.global.tibco | has("manageDbSchema")'
  [ "$output" = "false" ]
}

@test "CP recipe: every copy of the MCP Hub version constraint agrees" {
  # Several places carry this string and nothing else binds them, so a one-line repin half-lands.
  # The pin is an exact GA, moved at each MCP Hub GA (PCP-26423, and
  # test_mcp_hub_chart_version_pin_guard.bats). An Oracle install still needs a hub chart that
  # carries the Oracle arm, which no GA does yet: pin that one explicitly.
  # Not checked here until it is aligned: the automation MCP server's config.py still carries
  # "~1.17.0-0". It is latent (no task reads it), and any runtime edit under bootstrap/ needs an
  # automation image release, so it moves at the next one (PCP-26423); re-add its grep then.
  local want
  want="$(yq e '.meta.guiEnv.GUI_CP_PLATFORM_MCP_HUB_VERSION' "${CP_RECIPE}")"
  [ -n "$want" ]
  run yq e '.meta.globalEnvVariable.CP_PLATFORM_MCP_HUB_VERSION' "${CP_RECIPE}"
  [ "$output" = "\${GUI_CP_PLATFORM_MCP_HUB_VERSION:-\"${want}\"}" ]
  # The upgrade file is the GUI form: its whole recipe is a `recipe: |` block scalar, so the
  # meta keys only exist once that string is re-parsed as YAML.
  local up="${PROJECT_ROOT}/charts/provisioner-config-local/config/pp-deploy-cp-core-upgrade.yaml"
  [ "$(yq e '.recipe' "$up" | yq e '.meta.guiEnv.GUI_CP_PLATFORM_MCP_HUB_VERSION' -)" = "$want" ]
  [ "$(yq e '.recipe' "$up" | yq e '.meta.globalEnvVariable.CP_PLATFORM_MCP_HUB_VERSION' -)" = "\${GUI_CP_PLATFORM_MCP_HUB_VERSION:-\"${want}\"}" ]
  # Anchored to the MCP Hub row: an exact GA such as 1.21.0 is a string other rows share.
  grep -qF "| \`GUI_CP_PLATFORM_MCP_HUB_VERSION\` | \`${want}\`" \
    "${PROJECT_ROOT}/.ai/skills/guide-tp-recipe/resources/4-cp-chart-versions.md"
}

# ============================================================================
# (c) Behavioural — the CP verdict, driven by the real preTask body
# ============================================================================

@test "CP guard: postgres passes silently" {
  run run_cp_guard CP_DB_ENGINE=postgres CP_MANAGE_DB_SCHEMA=true
  [ "$status" -eq 0 ]
  [ -z "$output" ]
}

@test "CP guard: oracle with schema management on proceeds, naming the chart requirement" {
  # Oracle schema management became possible once core-cp-scripts gained an Oracle client
  # and the schema Job started emitting ORACLE_HOST/ORACLE_PORT. The guard now informs
  # rather than refuses; only an unrecognised engine is fatal.
  run run_cp_guard "${JDBC_IMAGE[@]}" CP_DB_ENGINE=oracle CP_MANAGE_DB_SCHEMA=true
  [ "$status" -eq 0 ]
  [[ "$output" == *"WARNING"* ]]
  [[ "$output" == *"CP Manage DB Schema is on"* ]]
}

@test "CP guard: oracle with schema management off proceeds, with a warning" {
  run run_cp_guard "${JDBC_IMAGE[@]}" CP_DB_ENGINE=oracle CP_MANAGE_DB_SCHEMA=false
  [ "$status" -eq 0 ]
  [[ "$output" == *"WARNING"* ]]
  [[ "$output" != *"CP Manage DB Schema is on"* ]]
}

@test "CP guard: 'Oracle' is REFUSED, the arm is matched exactly and casing is not folded" {
  # The chart globals and the derived CP_DB_* substitutions both compare against the exact
  # lowercase string, so a capitalised value would deploy postgres wiring under an Oracle
  # engine selection. Refusing is the only safe answer.
  run run_cp_guard CP_DB_ENGINE=Oracle CP_MANAGE_DB_SCHEMA=false
  [ "$status" -eq 1 ]
  [[ "$output" == *"ERROR"* ]]
  [[ "$output" == *"Oracle"* ]]
}

@test "CP guard: an unknown Oracle version is REFUSED, not warned about" {
  # Everything else on this arm is advisory, but a PDB name the base pipeline never created
  # cannot be recovered from at runtime, so this one is fatal.
  run run_cp_guard "${JDBC_IMAGE[@]}" CP_DB_ENGINE=oracle CP_MANAGE_DB_SCHEMA=false CP_ORACLE_VERSION=21c
  [ "$status" -eq 1 ]
  [[ "$output" == *"ERROR"* ]]
  [[ "$output" == *"21c"* ]]
}

@test "CP guard: an empty PDB name is REFUSED" {
  run run_cp_guard "${JDBC_IMAGE[@]}" CP_DB_ENGINE=oracle CP_MANAGE_DB_SCHEMA=false CP_ORACLE_DB_NAME=
  [ "$status" -eq 1 ]
  [[ "$output" == *"ERROR"* ]]
}

@test "CP guard: the OTHER version's PDB is REFUSED, not merely warned about" {
  # FREEPDB1 is what this field was hardcoded to before the selector existed, so every
  # recipe saved, exported or checked in before this change still carries it. Paired with
  # the 19c default it is a database that comes up healthy and fails every connection with
  # ORA-12514, which is the exact failure the selector exists to prevent.
  run run_cp_guard "${JDBC_IMAGE[@]}" CP_DB_ENGINE=oracle CP_MANAGE_DB_SCHEMA=false CP_ORACLE_VERSION=19c CP_ORACLE_DB_NAME=FREEPDB1
  [ "$status" -eq 1 ]
  [[ "$output" == *"ERROR"* ]]
  [[ "$output" == *"ORCLPDB1"* ]]
  # and the mirror image, so neither direction is special-cased
  run run_cp_guard "${JDBC_IMAGE[@]}" CP_DB_ENGINE=oracle CP_MANAGE_DB_SCHEMA=false CP_ORACLE_VERSION=23ai CP_ORACLE_DB_NAME=ORCLPDB1
  [ "$status" -eq 1 ]
  [[ "$output" == *"ERROR"* ]]
  [[ "$output" == *"FREEPDB1"* ]]
}

@test "CP guard: the version's own PDB is silent, a genuinely custom one only WARNS" {
  # Explicit-override-wins has to keep working for a PDB this pipeline did not create, so
  # only the unambiguous mistake above is fatal.
  run run_cp_guard "${JDBC_IMAGE[@]}" CP_DB_ENGINE=oracle CP_MANAGE_DB_SCHEMA=false CP_ORACLE_VERSION=19c CP_ORACLE_DB_NAME=ORCLPDB1
  [ "$status" -eq 0 ]
  [[ "$output" != *"explicit PDB"* ]]

  run run_cp_guard "${JDBC_IMAGE[@]}" CP_DB_ENGINE=oracle CP_MANAGE_DB_SCHEMA=false CP_ORACLE_VERSION=19c CP_ORACLE_DB_NAME=MYPDB
  [ "$status" -eq 0 ]
  [[ "$output" == *"explicit PDB MYPDB"* ]]
}

@test "CP guard: 23ai passes and names the PDB it will connect to" {
  run run_cp_guard "${JDBC_IMAGE[@]}" CP_DB_ENGINE=oracle CP_MANAGE_DB_SCHEMA=false CP_ORACLE_VERSION=23ai CP_ORACLE_DB_NAME=FREEPDB1
  [ "$status" -eq 0 ]
  [[ "$output" == *"23ai"* ]]
  [[ "$output" == *"FREEPDB1"* ]]
}

@test "CP recipe: the derived PDB follows the Oracle version, and an explicit name still wins" {
  local version pdb
  # Default run: nothing set at all. The GUI default is 19c, so the PDB must be ORCLPDB1 --
  # the hardcoded FREEPDB1 this selector replaces is exactly the regression to catch.
  version="$(GUI_CP_ORACLE_VERSION= eval_derived "${CP_RECIPE}" CP_ORACLE_VERSION)"
  [ "$version" = "19c" ]
  pdb="$(CP_ORACLE_VERSION="$version" GUI_CP_ORACLE_DB_NAME= eval_derived "${CP_RECIPE}" CP_ORACLE_DB_NAME)"
  [ "$pdb" = "ORCLPDB1" ]

  version="$(GUI_CP_ORACLE_VERSION=23ai eval_derived "${CP_RECIPE}" CP_ORACLE_VERSION)"
  [ "$version" = "23ai" ]
  pdb="$(CP_ORACLE_VERSION="$version" GUI_CP_ORACLE_DB_NAME= eval_derived "${CP_RECIPE}" CP_ORACLE_DB_NAME)"
  [ "$pdb" = "FREEPDB1" ]

  # Explicit-wins: the provisioner recipe can still be pointed at an external PDB.
  pdb="$(CP_ORACLE_VERSION=19c GUI_CP_ORACLE_DB_NAME=MYPDB eval_derived "${CP_RECIPE}" CP_ORACLE_DB_NAME)"
  [ "$pdb" = "MYPDB" ]
}

@test "base recipes: the derived Oracle names are the COHERENT set for each version" {
  local recipe key value
  for recipe in "${BASE_RECIPE}" "${BASE_HTTPS_RECIPE}"; do
    # 19c is the default, so this also pins the default.
    [ "$(GUI_TP_ORACLE_VERSION= eval_derived "${recipe}" TP_ORACLE_VERSION)" = "19c" ]
    for key in "TP_ORACLE_SID ORCLCDB" \
               "TP_ORACLE_PDB ORCLPDB1"; do
      value="$(TP_ORACLE_VERSION=19c eval_derived "${recipe}" "${key% *}")"
      [ "$value" = "${key#* }" ]
    done
    for key in "TP_ORACLE_SID FREE" \
               "TP_ORACLE_PDB FREEPDB1"; do
      value="$(TP_ORACLE_VERSION=23ai eval_derived "${recipe}" "${key% *}")"
      [ "$value" = "${key#* }" ]
    done
  done
}

@test "CP guard: 'postgresql' is REFUSED, the engine name is postgres" {
  run run_cp_guard CP_DB_ENGINE=postgresql CP_MANAGE_DB_SCHEMA=false
  [ "$status" -eq 1 ]
  [[ "$output" == *"ERROR"* ]]
}

@test "CP guard: an empty engine is refused by the guard body itself" {
  # NOTE: unreachable through the recipe -- CP_DB_ENGINE: ${GUI_CP_DB_ENGINE:-"postgres"}
  # turns an empty GUI value into postgres before the guard runs. This pins the guard body
  # in isolation, so the guard stays safe if that upstream default is ever removed.
  run run_cp_guard CP_MANAGE_DB_SCHEMA=false
  [ "$status" -eq 1 ]
  [[ "$output" == *"ERROR"* ]]
}

@test "CP guard: oracle with tibco-cp-base and NO JDBC driver is REFUSED" {
  # Identity management ships no Oracle driver and the chart has no default one, so it
  # refuses to render. Refuse here, before anything has been installed. The tokens are the
  # stable part of the message: ERROR, and both ways out (an image, or a PVC).
  run run_cp_guard CP_DB_ENGINE=oracle CP_MANAGE_DB_SCHEMA=false CP_INSTALL_TIBCO_CP_BASE=true \
    CP_JDBC_DRIVER_SOURCE=image
  [ "$status" -eq 1 ]
  [[ "$output" == *"ERROR"* ]]
  [[ "$output" == *"JDBC"* ]]
  [[ "$output" == *"PVC"* ]]
}

@test "CP guard: oracle with a JDBC image name but no tag is REFUSED" {
  run run_cp_guard CP_DB_ENGINE=oracle CP_MANAGE_DB_SCHEMA=false \
    CP_JDBC_DRIVER_SOURCE=image CP_JDBC_DRIVER_IMAGE_NAME=tp-idm-oracle-jdbc
  [ "$status" -eq 1 ]
  [[ "$output" == *"ERROR"* ]]
  [[ "$output" == *"JDBC"* ]]
}

@test "CP guard: oracle with a JDBC image tag but no name is REFUSED" {
  run run_cp_guard CP_DB_ENGINE=oracle CP_MANAGE_DB_SCHEMA=false \
    CP_JDBC_DRIVER_SOURCE=image CP_JDBC_DRIVER_IMAGE_TAG=23.5.0.24.07
  [ "$status" -eq 1 ]
  [[ "$output" == *"ERROR"* ]]
  [[ "$output" == *"JDBC"* ]]
}

@test "CP guard: oracle with a JDBC image name AND tag passes, naming the image" {
  run run_cp_guard "${JDBC_IMAGE[@]}" CP_DB_ENGINE=oracle CP_MANAGE_DB_SCHEMA=false
  [ "$status" -eq 0 ]
  [[ "$output" == *"tp-idm-oracle-jdbc:23.5.0.24.07"* ]]
}

@test "CP guard: oracle with only a JDBC PVC claim passes" {
  run run_cp_guard "${JDBC_PVC[@]}" CP_DB_ENGINE=oracle CP_MANAGE_DB_SCHEMA=false
  [ "$status" -eq 0 ]
  [[ "$output" == *"oracle-jdbc"* ]]
}

@test "CP guard: oracle WITHOUT tibco-cp-base needs no JDBC driver" {
  # The driver is only consumed by tibco-cp-base. A run that does not install it (an
  # upgrade of the other releases, a capability-only run) must not be refused over it.
  run run_cp_guard CP_DB_ENGINE=oracle CP_MANAGE_DB_SCHEMA=false CP_INSTALL_TIBCO_CP_BASE=false
  [ "$status" -eq 0 ]
}

@test "CP guard: postgres with every JDBC input empty passes silently and never mentions JDBC" {
  run run_cp_guard CP_DB_ENGINE=postgres CP_MANAGE_DB_SCHEMA=true CP_INSTALL_TIBCO_CP_BASE=true
  [ "$status" -eq 0 ]
  [ -z "$output" ]
  [[ "$output" != *"JDBC"* ]]
}

# The MCP Hub on an oracle CP gets the CP DB SSL mode. On verify-full the Hub's runners and
# application connect over TCPS, which needs a Hub chart with Oracle TLS support and the CA
# Secret; the recipe cannot tell which chart it gets, so the guard notes both and proceeds.
# The former testing opt-in (GUI_CP_MCP_HUB_ALLOW_ORACLE_TLS) is gone.

@test "CP guard: oracle + verify-full + MCP Hub PASSES with a NOTE naming the Hub version key and the CA Secret" {
  run run_cp_guard "${JDBC_IMAGE[@]}" CP_DB_ENGINE=oracle CP_MANAGE_DB_SCHEMA=false \
    CP_DB_SSL_MODE=verify-full CP_INSTALL_PLATFORM_MCP_HUB=true
  [ "$status" -eq 0 ]
  [[ "$output" == *"NOTE: MCP Hub on oracle with CP DB SSL mode verify-full"* ]]
  [[ "$output" == *"GUI_CP_PLATFORM_MCP_HUB_VERSION"* ]]
  [[ "$output" == *"db-ssl-root-cert"* ]]
  [[ "$output" != *"ERROR"* ]]
  [[ "$output" != *"WARNING: MCP Hub"* ]]
  [[ "$output" != *"exit 5"* ]]
}

@test "CP guard: the MCP Hub checks apply only on exactly true, as the hub chart's condition" {
  # The runner installs a chart only when its condition is exactly "true", so with True or
  # TRUE the Hub is not installed and nothing about it may refuse the run.
  local hub
  for hub in True TRUE " true"; do
    run run_cp_guard "${JDBC_IMAGE[@]}" CP_DB_ENGINE=oracle CP_MANAGE_DB_SCHEMA=false \
      CP_DB_SSL_MODE=verify-full CP_INSTALL_PLATFORM_MCP_HUB="${hub}"
    [ "$status" -eq 0 ]
    [[ "$output" != *"MCP Hub"* ]]
  done
}

@test "CP guard: the former TLS opt-in key exists nowhere, and an ambient value changes nothing" {
  run grep -c 'ALLOW_ORACLE_TLS' "${CP_RECIPE}" "${CP_BODY}"
  [ "$status" -eq 1 ]
  # a value left in the environment by an old recipe neither widens the mode check ...
  run run_cp_guard "${JDBC_IMAGE[@]}" CP_DB_ENGINE=oracle CP_MANAGE_DB_SCHEMA=false \
    CP_DB_SSL_MODE=require CP_INSTALL_PLATFORM_MCP_HUB=true CP_MCP_HUB_ALLOW_ORACLE_TLS=true
  [ "$status" -eq 1 ]
  # ... nor refuses verify-full
  run run_cp_guard "${JDBC_IMAGE[@]}" CP_DB_ENGINE=oracle CP_MANAGE_DB_SCHEMA=false \
    CP_DB_SSL_MODE=verify-full CP_INSTALL_PLATFORM_MCP_HUB=true CP_MCP_HUB_ALLOW_ORACLE_TLS=false
  [ "$status" -eq 0 ]
}

@test "CP guard: oracle + verify-full with the MCP Hub OFF is not refused" {
  run run_cp_guard "${JDBC_IMAGE[@]}" CP_DB_ENGINE=oracle CP_MANAGE_DB_SCHEMA=false \
    CP_DB_SSL_MODE=verify-full CP_INSTALL_PLATFORM_MCP_HUB=false
  [ "$status" -eq 0 ]
  [[ "$output" != *"MCP Hub"* ]]
}

@test "CP guard: postgres + verify-full + MCP Hub is not refused and stays silent" {
  # The postgres Hub keeps disable whatever the CP mode is, so nothing about it changes.
  run run_cp_guard CP_DB_ENGINE=postgres CP_DB_SSL_MODE=verify-full CP_INSTALL_PLATFORM_MCP_HUB=true
  [ "$status" -eq 0 ]
  [ -z "$output" ]
}

# ============================================================================
# (d) Behavioural — the on-prem base verdict
# ============================================================================

@test "base guard: postgres passes and echoes the engine" {
  run run_base_guard TP_DB_ENGINE=postgres
  [ "$status" -eq 0 ]
  [[ "$output" == *"postgres"* ]]
}

@test "base guard: oracle passes when the oracle chart resolves" {
  HELM_RC=0 run run_base_guard TP_DB_ENGINE=oracle
  [ "$status" -eq 0 ]
  [[ "$output" == *"oracle"* ]]
}

@test "base guard: oracle is REFUSED when the chart declares no oracledb subchart" {
  # The public repo DOES publish on-premises-third-party - it just omits the oracledb
  # dependency. An exit-code-only check passes there and the Oracle pod never appears,
  # so the guard inspects the declared dependencies instead.
  HELM_RC=1 run run_base_guard TP_DB_ENGINE=oracle
  [ "$status" -eq 1 ]
  [[ "$output" == *"ERROR"* ]]
  [[ "$output" == *"on-premises-third-party"* ]]
}

@test "base guard: 23ai passes on its own coherent set" {
  HELM_RC=0 run run_base_guard TP_DB_ENGINE=oracle TP_ORACLE_VERSION=23ai \
    TP_ORACLE_SID=FREE TP_ORACLE_PDB=FREEPDB1
  [ "$status" -eq 0 ]
  [[ "$output" == *"23ai"* ]]
  [[ "$output" == *"FREEPDB1"* ]]
}

@test "base guard: an unknown Oracle version is REFUSED" {
  HELM_RC=0 run run_base_guard TP_DB_ENGINE=oracle TP_ORACLE_VERSION=21c
  [ "$status" -eq 1 ]
  [[ "$output" == *"ERROR"* ]]
  [[ "$output" == *"21c"* ]]
}

@test "base guard: a version mixed with the OTHER version's pdb is REFUSED" {
  # The half-and-half case is the one the ticket exists for: the pod comes up healthy and
  # every Control Plane connection fails, because the pdb was never created under that name.
  HELM_RC=0 run run_base_guard TP_DB_ENGINE=oracle TP_ORACLE_VERSION=19c TP_ORACLE_PDB=FREEPDB1
  [ "$status" -eq 1 ]
  [[ "$output" == *"ERROR"* ]]
  [[ "$output" == *"ORCLPDB1"* ]]
}

@test "base guard: a chart that does not understand the version selector is REFUSED" {
  # The chart pin is user-overridable, so pointing it back at a chart that predates the
  # version selector has to fail fast: that chart takes database.version as an unknown key
  # and drops it, starting the selected image against the other version's probe and sizes.
  HELM_PRESET=0 run run_base_guard TP_DB_ENGINE=oracle
  [ "$status" -eq 1 ]
  [[ "$output" == *"ERROR"* ]]
  [[ "$output" == *"does not understand the Oracle version selector"* ]]

  HELM_PRESET=0 run run_https_guard TP_DB_ENGINE=oracle
  [ "$status" -eq 1 ]
  [[ "$output" == *"does not understand the Oracle version selector"* ]]
}

@test "base guard: a chart that DOES understand the version selector is accepted" {
  # The counterpart of the row above, and the one that would have caught the cross-repo
  # break: the probe reads the selector, which survives the preset table living only in
  # the subchart, where `helm show values` on the parent cannot see it.
  run run_base_guard TP_DB_ENGINE=oracle
  [ "$status" -eq 0 ]

  run run_https_guard TP_DB_ENGINE=oracle
  [ "$status" -eq 0 ]
}

@test "base recipes: the Oracle chart pin is a chart that carries the version presets" {
  # The presets are not settable from the recipe, so the pin and the version default move
  # together. A pin left on an older chart renders a 19c image with 23ai sizing.
  local recipe
  for recipe in "${BASE_RECIPE}" "${BASE_HTTPS_RECIPE}"; do
    run yq e '.meta.guiEnv.GUI_TP_ORACLE_CHART_VERSION' "${recipe}"
    [ "$output" = "1.21.0-alpha.004-PCP-25899" ]
    run yq e '.meta.globalEnvVariable.TP_ORACLE_CHART_VERSION' "${recipe}"
    [ "$output" = '${GUI_TP_ORACLE_CHART_VERSION:-"1.21.0-alpha.004-PCP-25899"}' ]
  done
}

@test "base recipes: the Oracle release gets a longer helm timeout than the pod budget" {
  # The 19c startup probe budget is 3600s and helm's clock starts before the image pull,
  # so a 1h helm timeout aborts a database that is still legitimately initialising. Every
  # other release stays at 1h.
  local recipe
  for recipe in "${BASE_RECIPE}" "${BASE_HTTPS_RECIPE}"; do
    run yq e '.helmCharts[] | select(.releaseName == "oracle") | .flags.timeout' "${recipe}"
    [ "$output" = "2h" ]
    run yq e '[.helmCharts[] | select(.releaseName != "oracle") | .flags.timeout | select(. == "2h")] | length' "${recipe}"
    [ "$output" = "0" ]
  done
}

@test "base guard: the Oracle version is only checked on the oracle arm" {
  # postgres must not be refused for a version it never reads.
  run run_base_guard TP_DB_ENGINE=postgres TP_ORACLE_VERSION=21c
  [ "$status" -eq 0 ]
}

@test "base guard: an unknown engine is REFUSED" {
  run run_base_guard TP_DB_ENGINE=mysql
  [ "$status" -eq 1 ]
  [[ "$output" == *"ERROR"* ]]
  [[ "$output" == *"mysql"* ]]
}

@test "base guard: an empty engine is refused by the guard body itself" {
  # NOTE: unreachable through the recipe -- TP_DB_ENGINE: ${GUI_TP_DB_ENGINE:-"postgres"}
  # defaults an empty GUI value to postgres upstream. Pins the guard body in isolation.
  run run_base_guard
  [ "$status" -eq 1 ]
  [[ "$output" == *"ERROR"* ]]
}

@test "base cert guard: same verdicts as the http base recipe" {
  # The two base recipes are maintained side by side; the cert one drifting is the
  # failure mode this row exists for.
  run run_https_guard TP_DB_ENGINE=postgres
  [ "$status" -eq 0 ]
  HELM_RC=0 run run_https_guard TP_DB_ENGINE=oracle
  [ "$status" -eq 0 ]
  HELM_RC=1 run run_https_guard TP_DB_ENGINE=oracle
  [ "$status" -eq 1 ]
  run run_https_guard TP_DB_ENGINE=mysql
  [ "$status" -eq 1 ]
  [[ "$output" == *"ERROR"* ]]
  HELM_RC=0 run run_https_guard TP_DB_ENGINE=oracle TP_ORACLE_VERSION=21c
  [ "$status" -eq 1 ]
  HELM_RC=0 run run_https_guard TP_DB_ENGINE=oracle TP_ORACLE_VERSION=19c TP_ORACLE_PDB=FREEPDB1
  [ "$status" -eq 1 ]
  HELM_RC=0 run run_https_guard TP_DB_ENGINE=oracle TP_ORACLE_VERSION=23ai \
    TP_ORACLE_SID=FREE TP_ORACLE_PDB=FREEPDB1
  [ "$status" -eq 0 ]
}

# ============================================================================
# (e) Real envsubst round-trip — what the pipeline actually executes. The body
#     reaches bash with the engine already substituted in as a literal.
# ============================================================================

@test "envsubst round-trip: the rendered CP guard still reaches the right arm" {
  if ! command -v envsubst >/dev/null 2>&1; then
    skip "envsubst (gettext) not available"
  fi
  [ -s "${CP_BODY}" ]
  local rendered="${BATS_TEST_TMPDIR}/cp-guard.rendered.sh"

  # schema management OFF: the substituted body must reach the oracle arm and continue
  env "${JDBC_IMAGE[@]}" CP_INSTALL_TIBCO_CP_BASE=true \
    CP_DB_ENGINE=oracle CP_MANAGE_DB_SCHEMA=false CP_ORACLE_VERSION=19c CP_ORACLE_DB_NAME=ORCLPDB1 \
    envsubst "$(envsubst_keys "${CP_RECIPE}")" < "${CP_BODY}" > "${rendered}"
  run grep -nE '\$\{CP_DB_ENGINE\}|\$\{CP_MANAGE_DB_SCHEMA\}|\$\{CP_ORACLE_VERSION\}|\$\{CP_ORACLE_DB_NAME\}' "${rendered}"
  [ "$status" -eq 1 ]
  # The JDBC driver inputs are declared too, so none of them survives as a literal either.
  run grep -nE '\$\{CP_JDBC_DRIVER_[A-Z_]+\}|\$\{CP_INSTALL_TIBCO_CP_BASE\}' "${rendered}"
  [ "$status" -eq 1 ]
  run bash "${rendered}"
  [ "$status" -eq 0 ]
  [[ "$output" == *"WARNING"* ]]
  [[ "$output" == *"ORCLPDB1"* ]]
  [[ "$output" == *"tp-idm-oracle-jdbc:23.5.0.24.07"* ]]

  # schema management ON: proceeds, and still names the requirement
  env "${JDBC_IMAGE[@]}" CP_INSTALL_TIBCO_CP_BASE=true \
    CP_DB_ENGINE=oracle CP_MANAGE_DB_SCHEMA=true CP_ORACLE_VERSION=19c CP_ORACLE_DB_NAME=ORCLPDB1 \
    envsubst "$(envsubst_keys "${CP_RECIPE}")" < "${CP_BODY}" > "${rendered}"
  run bash "${rendered}"
  [ "$status" -eq 0 ]
  [[ "$output" == *"CP Manage DB Schema is on"* ]]

  # A PVC claim alone is a complete driver after substitution too.
  env "${JDBC_PVC[@]}" CP_INSTALL_TIBCO_CP_BASE=true \
    CP_DB_ENGINE=oracle CP_MANAGE_DB_SCHEMA=false CP_ORACLE_VERSION=19c CP_ORACLE_DB_NAME=ORCLPDB1 \
    envsubst "$(envsubst_keys "${CP_RECIPE}")" < "${CP_BODY}" > "${rendered}"
  run bash "${rendered}"
  [ "$status" -eq 0 ]

  # No driver at all: the empty values reach bash as empty literals and still fail the run.
  env CP_JDBC_DRIVER_SOURCE=image CP_JDBC_DRIVER_IMAGE_NAME= CP_JDBC_DRIVER_IMAGE_TAG= CP_JDBC_DRIVER_PVC_CLAIM= \
    CP_INSTALL_TIBCO_CP_BASE=true \
    CP_DB_ENGINE=oracle CP_MANAGE_DB_SCHEMA=false CP_ORACLE_VERSION=19c CP_ORACLE_DB_NAME=ORCLPDB1 \
    envsubst "$(envsubst_keys "${CP_RECIPE}")" < "${CP_BODY}" > "${rendered}"
  run bash "${rendered}"
  [ "$status" -eq 1 ]
  [[ "$output" == *"ERROR"* ]]
  [[ "$output" == *"JDBC"* ]]

  # ...unless tibco-cp-base is not being installed, which is the only consumer of the driver.
  env CP_JDBC_DRIVER_SOURCE=image CP_JDBC_DRIVER_IMAGE_NAME= CP_JDBC_DRIVER_IMAGE_TAG= CP_JDBC_DRIVER_PVC_CLAIM= \
    CP_INSTALL_TIBCO_CP_BASE=false \
    CP_DB_ENGINE=oracle CP_MANAGE_DB_SCHEMA=false CP_ORACLE_VERSION=19c CP_ORACLE_DB_NAME=ORCLPDB1 \
    envsubst "$(envsubst_keys "${CP_RECIPE}")" < "${CP_BODY}" > "${rendered}"
  run bash "${rendered}"
  [ "$status" -eq 0 ]

  # An unknown version reaches bash as a literal too, and still fails the run.
  env "${JDBC_IMAGE[@]}" CP_INSTALL_TIBCO_CP_BASE=true \
    CP_DB_ENGINE=oracle CP_MANAGE_DB_SCHEMA=false CP_ORACLE_VERSION=21c CP_ORACLE_DB_NAME=ORCLPDB1 \
    envsubst "$(envsubst_keys "${CP_RECIPE}")" < "${CP_BODY}" > "${rendered}"
  run bash "${rendered}"
  [ "$status" -eq 1 ]
  [[ "$output" == *"21c"* ]]

  CP_DB_ENGINE=mysql CP_MANAGE_DB_SCHEMA=false CP_ORACLE_VERSION=19c CP_ORACLE_DB_NAME=ORCLPDB1 \
    envsubst "$(envsubst_keys "${CP_RECIPE}")" < "${CP_BODY}" > "${rendered}"
  run bash "${rendered}"
  [ "$status" -eq 1 ]
  [[ "$output" == *"mysql"* ]]
}

@test "envsubst round-trip: the rendered base guard still reaches the right arm" {
  if ! command -v envsubst >/dev/null 2>&1; then
    skip "envsubst (gettext) not available"
  fi
  [ -s "${BASE_BODY}" ]
  local rendered="${BATS_TEST_TMPDIR}/base-guard.rendered.sh"

  TP_DB_ENGINE=oracle TP_ORACLE_VERSION=19c TP_ORACLE_SID=ORCLCDB TP_ORACLE_PDB=ORCLPDB1 \
    envsubst "$(envsubst_keys "${BASE_RECIPE}")" < "${BASE_BODY}" > "${rendered}"
  # Every TP_ORACLE_* the body reads is declared, so none survives as a literal.
  run grep -nE '\$\{TP_DB_ENGINE\}|\$\{TP_ORACLE_[A-Z_]+\}' "${rendered}"
  [ "$status" -eq 1 ]
  stub_helm 0
  PATH="${BATS_TEST_TMPDIR}/bin:${PATH}" run bash "${rendered}"
  [ "$status" -eq 0 ]
  [[ "$output" == *"oracle"* ]]
  [[ "$output" == *"ORCLPDB1"* ]]

  # The half-and-half set survives substitution and is still refused.
  TP_DB_ENGINE=oracle TP_ORACLE_VERSION=19c TP_ORACLE_SID=ORCLCDB TP_ORACLE_PDB=FREEPDB1 \
    envsubst "$(envsubst_keys "${BASE_RECIPE}")" < "${BASE_BODY}" > "${rendered}"
  stub_helm 0
  PATH="${BATS_TEST_TMPDIR}/bin:${PATH}" run bash "${rendered}"
  [ "$status" -eq 1 ]
  [[ "$output" == *"ERROR"* ]]

  TP_DB_ENGINE=mysql envsubst "$(envsubst_keys "${BASE_RECIPE}")" < "${BASE_BODY}" > "${rendered}"
  run bash "${rendered}"
  [ "$status" -eq 1 ]
  [[ "$output" == *"ERROR"* ]]
}

# ============================================================================
# (f) The automation scripts gate the version check on the engine
#
# The recipe guards above already only check the version on the oracle arm.
# adjust-recipe.sh and its headless twin repeat that validation, and they must
# gate it the same way: the GUI_TP_ORACLE_VERSION default is unconditional
# because yq env() aborts on an unset variable, but only an oracle run consumes
# the value, so only an oracle run may reject it. Validating it on a postgres
# run would fail an install over a setting that install never reads.
# ============================================================================

ADJUST_RECIPE="${PROJECT_ROOT}/docs/recipes/automation/on-prem/adjust-recipe.sh"
HEADLESS_INSTALL="${PROJECT_ROOT}/docs/recipes/k8s/on-prem/scripts/headless/tp-install-on-prem.sh"

# Lift the version default + its validation out of a script so it can be run in
# isolation, without the yq writes the surrounding function performs.
version_check_snippet() {
  sed -n '/export GUI_TP_ORACLE_VERSION=/,/^  fi$/p' "$1"
}

@test "automation scripts: both still parse" {
  run bash -n "${ADJUST_RECIPE}"
  [ "$status" -eq 0 ]
  run bash -n "${HEADLESS_INSTALL}"
  [ "$status" -eq 0 ]
}

@test "automation scripts: a postgres run is NOT refused for an Oracle version it never reads" {
  for script in "${ADJUST_RECIPE}" "${HEADLESS_INSTALL}"; do
    snippet="${BATS_TEST_TMPDIR}/vc.sh"
    version_check_snippet "${script}" > "${snippet}"
    run env GUI_TP_DB_ENGINE=postgres GUI_TP_ORACLE_VERSION=21c bash "${snippet}"
    [ "$status" -eq 0 ]
  done
}

@test "automation scripts: an oracle run IS refused for an unknown Oracle version" {
  for script in "${ADJUST_RECIPE}" "${HEADLESS_INSTALL}"; do
    snippet="${BATS_TEST_TMPDIR}/vc.sh"
    version_check_snippet "${script}" > "${snippet}"
    run env GUI_TP_DB_ENGINE=oracle GUI_TP_ORACLE_VERSION=21c bash "${snippet}"
    [ "$status" -eq 1 ]
    [[ "$output" == *"ERROR"* ]]
    [[ "$output" == *"21c"* ]]
  done
}

@test "automation scripts: an oracle run accepts both supported versions, and defaults to 19c" {
  for script in "${ADJUST_RECIPE}" "${HEADLESS_INSTALL}"; do
    snippet="${BATS_TEST_TMPDIR}/vc.sh"
    version_check_snippet "${script}" > "${snippet}"
    run env GUI_TP_DB_ENGINE=oracle GUI_TP_ORACLE_VERSION=19c bash "${snippet}"
    [ "$status" -eq 0 ]
    run env GUI_TP_DB_ENGINE=oracle GUI_TP_ORACLE_VERSION=23ai bash "${snippet}"
    [ "$status" -eq 0 ]
    # Unset: the default must apply and must itself be valid.
    run env -u GUI_TP_ORACLE_VERSION GUI_TP_DB_ENGINE=oracle bash -c "source ${snippet}; echo \"RESOLVED=\${GUI_TP_ORACLE_VERSION}\""
    [ "$status" -eq 0 ]
    [[ "$output" == *"RESOLVED=19c"* ]]
  done
}

# ============================================================================
# (g) The automation scripts hand the JDBC driver to the CP recipe
#
# Like the engine, the driver has to be WRITTEN into 02-tp-cp-on-prem.yaml:
# common::export_variables exports the recipe's own guiEnv unconditionally, so
# an exported GUI_CP_JDBC_DRIVER_* alone is a silent no-op. Both scripts carry
# the same helper; it writes only the inputs that are set and non-empty, so a
# run that names no driver leaves the recipe exactly as generated.
# ============================================================================

# Lift the helper out of a script, so it can be run without the rest of the script.
jdbc_driver_helper() {
  sed -n '/^function _set_cp_jdbc_driver/,/^}/p' "$1"
}

# The CP recipe, reduced to the keys the helper touches. The pre-set values are NOT the
# generated empty defaults, so "left untouched" is distinguishable from "cleared".
write_cp_fixture() {
  mkdir -p "${BATS_TEST_TMPDIR}/fx"
  cat > "${BATS_TEST_TMPDIR}/fx/02-tp-cp-on-prem.yaml" <<'EOF'
meta:
  guiEnv:
    GUI_CP_DB_ENGINE: "postgres"
    GUI_CP_JDBC_DRIVER_IMAGE_NAME: "keep-name"
    GUI_CP_JDBC_DRIVER_IMAGE_TAG: "keep-tag"
    GUI_CP_JDBC_DRIVER_PVC_CLAIM: "keep-claim"
EOF
}

fixture_value() {
  KEY="$1" yq e '.meta.guiEnv[strenv(KEY)]' "${BATS_TEST_TMPDIR}/fx/02-tp-cp-on-prem.yaml"
}

fixture_tag() {
  KEY="$1" yq e '.meta.guiEnv[strenv(KEY)] | tag' "${BATS_TEST_TMPDIR}/fx/02-tp-cp-on-prem.yaml"
}

# Run the helper lifted from $1 against the fixture, from inside the fixture directory the
# way both scripts run it. Every driver input starts UNSET, so an ambient value cannot leak
# in; the remaining arguments are env assignments. The recipe is both passed and left in
# _recipe_file_name, so the call does not depend on which of the two the helper reads.
run_jdbc_driver_helper() {
  local script="$1" helper="${BATS_TEST_TMPDIR}/jdbc-helper.sh"
  shift
  jdbc_driver_helper "${script}" > "${helper}"
  [ -s "${helper}" ] || return 99
  (
    cd "${BATS_TEST_TMPDIR}/fx" && \
    env -u GUI_TP_JDBC_DRIVER_IMAGE_NAME -u GUI_TP_JDBC_DRIVER_IMAGE_TAG -u GUI_TP_JDBC_DRIVER_PVC_CLAIM \
      GUI_TP_DB_ENGINE=oracle "$@" \
      bash -c 'source "$1"; _recipe_file_name="02-tp-cp-on-prem.yaml"; _set_cp_jdbc_driver "${_recipe_file_name}"' \
      _ "${helper}"
  )
}

@test "automation scripts: both carry the SAME JDBC driver helper" {
  # Two copies of one rule drift; byte-identical is the only check that cannot.
  local adjust headless
  adjust="$(jdbc_driver_helper "${ADJUST_RECIPE}")"
  headless="$(jdbc_driver_helper "${HEADLESS_INSTALL}")"
  [ -n "${adjust}" ]
  [ -n "${headless}" ]
  [ "${adjust}" = "${headless}" ]
  run bash -n <<< "${adjust}"
  [ "$status" -eq 0 ]
}

@test "automation scripts: a set JDBC driver input is written to the CP recipe as a STRING" {
  local script
  for script in "${ADJUST_RECIPE}" "${HEADLESS_INSTALL}"; do
    write_cp_fixture
    # 23.5 is the case that matters: env() would write it as a float, strenv() as a string.
    run run_jdbc_driver_helper "${script}" \
      GUI_TP_JDBC_DRIVER_IMAGE_NAME=tp-idm-oracle-jdbc GUI_TP_JDBC_DRIVER_IMAGE_TAG=23.5 \
      GUI_TP_JDBC_DRIVER_PVC_CLAIM=oracle-jdbc
    [ "$status" -eq 0 ]
    [ "$(fixture_value GUI_CP_JDBC_DRIVER_IMAGE_NAME)" = "tp-idm-oracle-jdbc" ]
    [ "$(fixture_value GUI_CP_JDBC_DRIVER_IMAGE_TAG)" = "23.5" ]
    [ "$(fixture_value GUI_CP_JDBC_DRIVER_PVC_CLAIM)" = "oracle-jdbc" ]
    [ "$(fixture_tag GUI_CP_JDBC_DRIVER_IMAGE_NAME)" = "!!str" ]
    [ "$(fixture_tag GUI_CP_JDBC_DRIVER_IMAGE_TAG)" = "!!str" ]
    [ "$(fixture_tag GUI_CP_JDBC_DRIVER_PVC_CLAIM)" = "!!str" ]

    write_cp_fixture
    run run_jdbc_driver_helper "${script}" GUI_TP_JDBC_DRIVER_IMAGE_TAG=23.5.0.24.07
    [ "$status" -eq 0 ]
    [ "$(fixture_value GUI_CP_JDBC_DRIVER_IMAGE_TAG)" = "23.5.0.24.07" ]
    [ "$(fixture_tag GUI_CP_JDBC_DRIVER_IMAGE_TAG)" = "!!str" ]
  done
}

@test "automation scripts: an UNSET JDBC driver input leaves the CP recipe untouched" {
  # yq env() aborts on an unset variable, so the helper must not reach yq for one.
  local script
  for script in "${ADJUST_RECIPE}" "${HEADLESS_INSTALL}"; do
    write_cp_fixture
    run run_jdbc_driver_helper "${script}"
    [ "$status" -eq 0 ]
    [ "$(fixture_value GUI_CP_JDBC_DRIVER_IMAGE_NAME)" = "keep-name" ]
    [ "$(fixture_value GUI_CP_JDBC_DRIVER_IMAGE_TAG)" = "keep-tag" ]
    [ "$(fixture_value GUI_CP_JDBC_DRIVER_PVC_CLAIM)" = "keep-claim" ]
  done
}

@test "automation scripts: an EMPTY JDBC driver input leaves the CP recipe untouched and does not abort" {
  local script
  for script in "${ADJUST_RECIPE}" "${HEADLESS_INSTALL}"; do
    write_cp_fixture
    run run_jdbc_driver_helper "${script}" \
      GUI_TP_JDBC_DRIVER_IMAGE_NAME= GUI_TP_JDBC_DRIVER_IMAGE_TAG= GUI_TP_JDBC_DRIVER_PVC_CLAIM=
    [ "$status" -eq 0 ]
    [ "$(fixture_value GUI_CP_JDBC_DRIVER_IMAGE_NAME)" = "keep-name" ]
    [ "$(fixture_value GUI_CP_JDBC_DRIVER_IMAGE_TAG)" = "keep-tag" ]
    [ "$(fixture_value GUI_CP_JDBC_DRIVER_PVC_CLAIM)" = "keep-claim" ]

    # Mixed: only the set one is written.
    write_cp_fixture
    run run_jdbc_driver_helper "${script}" \
      GUI_TP_JDBC_DRIVER_IMAGE_NAME= GUI_TP_JDBC_DRIVER_PVC_CLAIM=oracle-jdbc
    [ "$status" -eq 0 ]
    [ "$(fixture_value GUI_CP_JDBC_DRIVER_IMAGE_NAME)" = "keep-name" ]
    [ "$(fixture_value GUI_CP_JDBC_DRIVER_IMAGE_TAG)" = "keep-tag" ]
    [ "$(fixture_value GUI_CP_JDBC_DRIVER_PVC_CLAIM)" = "oracle-jdbc" ]
  done
}

@test "automation scripts: the adjust helper then the headless helper is idempotent" {
  # The headless installer runs adjust-recipe.sh and then customises the same recipe, so
  # both write the driver. The second write must change nothing.
  local snapshot="${BATS_TEST_TMPDIR}/after-adjust.yaml"
  write_cp_fixture
  run run_jdbc_driver_helper "${ADJUST_RECIPE}" \
    GUI_TP_JDBC_DRIVER_IMAGE_NAME=tp-idm-oracle-jdbc GUI_TP_JDBC_DRIVER_IMAGE_TAG=23.5.0.24.07 \
    GUI_TP_JDBC_DRIVER_PVC_CLAIM=oracle-jdbc
  [ "$status" -eq 0 ]
  cp "${BATS_TEST_TMPDIR}/fx/02-tp-cp-on-prem.yaml" "${snapshot}"
  run run_jdbc_driver_helper "${HEADLESS_INSTALL}" \
    GUI_TP_JDBC_DRIVER_IMAGE_NAME=tp-idm-oracle-jdbc GUI_TP_JDBC_DRIVER_IMAGE_TAG=23.5.0.24.07 \
    GUI_TP_JDBC_DRIVER_PVC_CLAIM=oracle-jdbc
  [ "$status" -eq 0 ]
  cmp "${snapshot}" "${BATS_TEST_TMPDIR}/fx/02-tp-cp-on-prem.yaml"
}

@test "adjust-recipe.sh: every environment choice writes the JDBC driver into the CP recipe" {
  # Run the REAL script, not the lifted helper: a choice arm that forgets to call it is the
  # failure this row exists for. Only 02 is present, so every other recipe write is skipped.
  local choice
  for choice in 1 2 3 4 5; do
    write_cp_fixture
    run bash -c 'cd "$1" && env -u GUI_TP_INSTALL_ORACLE GUI_TP_DB_ENGINE=oracle GUI_TP_ORACLE_VERSION=19c \
        GUI_TP_JDBC_DRIVER_IMAGE_NAME=tp-idm-oracle-jdbc GUI_TP_JDBC_DRIVER_IMAGE_TAG=23.5 \
        GUI_TP_JDBC_DRIVER_PVC_CLAIM=oracle-jdbc bash "$2" "$3"' \
      _ "${BATS_TEST_TMPDIR}/fx" "${ADJUST_RECIPE}" "${choice}"
    [ "$status" -eq 0 ]
    [ "$(fixture_value GUI_CP_JDBC_DRIVER_IMAGE_NAME)" = "tp-idm-oracle-jdbc" ]
    [ "$(fixture_value GUI_CP_JDBC_DRIVER_IMAGE_TAG)" = "23.5" ]
    [ "$(fixture_tag GUI_CP_JDBC_DRIVER_IMAGE_TAG)" = "!!str" ]
    [ "$(fixture_value GUI_CP_JDBC_DRIVER_PVC_CLAIM)" = "oracle-jdbc" ]
  done
}
