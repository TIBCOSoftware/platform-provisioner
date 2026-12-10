#!/usr/bin/env bats
#
# Regression tests for the CP audit-store selector (PCP-26760) shared by the o11y recipe
# (pp-o11y-full.yaml) and the Control Plane recipe (pp-deploy-cp-core-on-prem.yaml).
#
# GUI_CP_AUDIT_STORE is elasticsearch (default) | quickwit:
#   - o11y: quickwit installs the cp-config-quickwit chart into its own namespace;
#   - CP:   quickwit adds global.external.auditserver.mode=quickwit + .quickwit.endpoint
#           to tibco-cp-base through audit_values.yaml (a preDeploy-generated values file).
# The load-bearing promise is that the DEFAULT changes nothing: no new release, and an
# EMPTY audit_values.yaml, so the CP values are byte-identical to before. A typo must be
# refused, never silently treated as elasticsearch.
#
# Interpreter-free like test_db_engine_guard.bats: the recipes' own expressions and hook
# snippets are extracted and executed (never copied), with kubectl stubbed.
#

bats_require_minimum_version 1.5.0

export PROJECT_ROOT="$(cd "$(dirname "${BATS_TEST_DIRNAME}")/../.." && pwd)"
RECIPES="${PROJECT_ROOT}/charts/provisioner-config-local/recipes"
CONFIGS="${PROJECT_ROOT}/charts/provisioner-config-local/config"
CP_RECIPE="${RECIPES}/pp-deploy-cp-core-on-prem.yaml"
O11Y_RECIPE="${RECIPES}/pp-o11y-full.yaml"

env_index() {
  KEY="$2" yq e '.meta.globalEnvVariable | keys | to_entries | .[] | select(.value == strenv(KEY)) | .key' "$1"
}

# Evaluate ONE .meta.globalEnvVariable derivation the way common::export_variables does
# (`eval export KEY=<value>`). Call inside $( ) so the assignment cannot leak.
eval_derived() {
  local recipe="$1" key="$2" expr
  expr="$(KEY="${key}" yq e '.meta.globalEnvVariable[strenv(KEY)]' "${recipe}")"
  [ -n "${expr}" ] && [ "${expr}" != "null" ] || return 1
  eval "export ${key}=${expr}"
  echo "${!key}"
}

# The audit-store block of the tibco-cp-base preDeploy hook, between its markers.
cp_audit_block() {
  yq e '.helmCharts[] | select(.name == "tibco-cp-base") | .hooks.preDeploy.content' "${CP_RECIPE}" \
    | sed -n '/# >>> audit-store/,/# <<< audit-store/p'
}

quickwit_unit() {
  yq e ".helmCharts[] | select(.name == \"cp-config-quickwit\") | $1" "${O11Y_RECIPE}"
}

setup() {
  AUDIT_BODY="${BATS_TEST_TMPDIR}/audit-block.sh"
  cp_audit_block > "${AUDIT_BODY}"
  WORK="${BATS_TEST_TMPDIR}/work"
  mkdir -p "${WORK}"
}

# kubectl stub for the block's in-cluster checks: `get service quickwit` succeeds unless
# QW_SVC_MISSING=1; `get networkpolicy quickwit` prints QW_NP_CP_ID (the CP instance id its
# namespaceSelector admits), or fails like NotFound when it is empty (networkPolicy disabled).
# Git-Bash hands out C:/... temp paths, whose colon would split PATH.
stub_kubectl() {
  STUB_BIN="${BATS_TEST_TMPDIR}/bin"
  mkdir -p "${STUB_BIN}"
  cat > "${STUB_BIN}/kubectl" <<'EOF'
#!/usr/bin/env bash
[ "$1 $2 $3" = "get service quickwit" ] && [ "${QW_SVC_MISSING:-0}" = "1" ] && exit 1
if [ "$1 $2 $3" = "get networkpolicy quickwit" ]; then
  [ -n "${QW_NP_CP_ID:-}" ] || exit 1
  printf '%s' "${QW_NP_CP_ID}"
fi
exit 0
EOF
  chmod +x "${STUB_BIN}/kubectl"
  command -v cygpath >/dev/null 2>&1 && STUB_BIN="$(cygpath -u "${STUB_BIN}")"
}

# Runs the extracted block; the env is pre-seeded empty so an ambient value cannot decide it.
run_audit_block() {
  stub_kubectl
  ( cd "${WORK}" && env PATH="${STUB_BIN}:${PATH}" CP_AUDIT_STORE= CP_AUDITSERVER_QUICKWIT_ENDPOINT= \
      TP_QUICKWIT_NAMESPACE=quickwit CP_INSTANCE_ID=cp1 QW_SVC_MISSING=0 QW_NP_CP_ID=cp1 "$@" bash "${AUDIT_BODY}" )
}

# ============================================================================
# (a) Source structure
# ============================================================================

@test "both recipes are parseable YAML" {
  run yq e '.' "${CP_RECIPE}"
  [ "$status" -eq 0 ]
  run yq e '.' "${O11Y_RECIPE}"
  [ "$status" -eq 0 ]
}

@test "GUI_CP_AUDIT_STORE defaults to elasticsearch in both recipes" {
  [ "$(yq e '.meta.guiEnv.GUI_CP_AUDIT_STORE' "${CP_RECIPE}")" = "elasticsearch" ]
  [ "$(yq e '.meta.guiEnv.GUI_CP_AUDIT_STORE' "${O11Y_RECIPE}")" = "elasticsearch" ]
}

@test "both menus offer the audit store as an elasticsearch|quickwit radio" {
  for cfg in "${CONFIGS}/pp-deploy-cp-core-on-prem.yaml" "${CONFIGS}/pp-o11y-full.yaml"; do
    run grep -A10 'name: "CP audit store"' "${cfg}"
    [ "$status" -eq 0 ]
    [[ "$output" == *'guiType: radio'* ]]
    [[ "$output" == *'reference: "meta.guiEnv.GUI_CP_AUDIT_STORE"'* ]]
    [[ "$output" == *'- "quickwit"'* ]]
  done
}

@test "derivations read only keys declared before them" {
  local a b
  a="$(env_index "${O11Y_RECIPE}" CP_AUDIT_STORE)"; b="$(env_index "${O11Y_RECIPE}" TP_DEPLOY_QUICKWIT)"
  [ -n "$a" ] && [ -n "$b" ] && [ "$a" -lt "$b" ]
  a="$(env_index "${CP_RECIPE}" TP_QUICKWIT_NAMESPACE)"; b="$(env_index "${CP_RECIPE}" CP_AUDITSERVER_QUICKWIT_ENDPOINT)"
  [ -n "$a" ] && [ -n "$b" ] && [ "$a" -lt "$b" ]
}

# ============================================================================
# (b) o11y: cp-config-quickwit installs only for quickwit
# ============================================================================

# TP_DEPLOY_QUICKWIT for a GUI value ("<unset>" = not set), derived through the recipe's own
# CP_AUDIT_STORE -> TP_DEPLOY_QUICKWIT chain, in a clean subshell.
deploy_quickwit_for() {
  (
    unset GUI_CP_AUDIT_STORE CP_AUDIT_STORE
    [ "$1" = "<unset>" ] || export GUI_CP_AUDIT_STORE="$1"
    CP_AUDIT_STORE="$(eval_derived "${O11Y_RECIPE}" CP_AUDIT_STORE)"
    export CP_AUDIT_STORE
    eval_derived "${O11Y_RECIPE}" TP_DEPLOY_QUICKWIT
  )
}

@test "TP_DEPLOY_QUICKWIT follows the audit store (default and typo => false)" {
  [ "$(deploy_quickwit_for '<unset>')" = "false" ]
  [ "$(deploy_quickwit_for elasticsearch)" = "false" ]
  [ "$(deploy_quickwit_for Quickwit)" = "false" ]
  [ "$(deploy_quickwit_for quickwit)" = "true" ]
}

@test "cp-config-quickwit unit: gated, own namespace, fixed release, CP instance id" {
  [ "$(quickwit_unit '.condition')" = '${TP_DEPLOY_QUICKWIT}' ]
  [ "$(quickwit_unit '.namespace')" = '${TP_QUICKWIT_NAMESPACE}' ]
  [ "$(quickwit_unit '.releaseName')" = 'cp-config-quickwit' ]
  [ "$(quickwit_unit '.version')" = '${TP_CONFIG_QUICKWIT_CHART_VERSION}' ]
  run quickwit_unit '.values.content'
  [[ "$output" == *'controlPlaneInstanceId: "${CP_INSTANCE_ID}"'* ]]
  [[ "$output" == *'storageClass: "${TP_STORAGE_CLASS}"'* ]]
}

# Mirror of common::export_variables (charts/common-dependency/scripts/_functions.sh): yq
# strips the YAML quotes and the value is `eval export`ed RAW, so shell metacharacters in a
# default (e.g. the '>' of a ">=1.23.0-0" constraint, a redirect) silently corrupt it.
export_like_pipeline() { # <recipe> <section> <key>
  local _value
  _value="$(KEY="$3" yq e ".meta.$2[strenv(KEY)]" "$1")"
  eval export "$3"="${_value}"
  echo "${!3}"
}

@test "every new default survives the pipeline's eval unchanged (no redirects, no stray files)" {
  cd "${WORK}"
  local key raw got
  for key in GUI_CP_AUDIT_STORE GUI_CP_INSTANCE_ID GUI_TP_QUICKWIT_NAMESPACE GUI_TP_CONFIG_QUICKWIT_CHART_VERSION GUI_TP_QUICKWIT_STORAGE_SIZE; do
    raw="$(KEY="$key" yq e '.meta.guiEnv[strenv(KEY)]' "${O11Y_RECIPE}")"
    got="$(export_like_pipeline "${O11Y_RECIPE}" guiEnv "$key")"
    [ "$got" = "$raw" ] || { echo "o11y $key: eval gave '$got', recipe says '$raw'"; return 1; }
  done
  for key in GUI_CP_AUDIT_STORE GUI_TP_QUICKWIT_NAMESPACE GUI_CP_AUDITSERVER_QUICKWIT_ENDPOINT; do
    raw="$(KEY="$key" yq e '.meta.guiEnv[strenv(KEY)]' "${CP_RECIPE}")"
    got="$(export_like_pipeline "${CP_RECIPE}" guiEnv "$key")"
    [ "$got" = "$raw" ] || { echo "cp $key: eval gave '$got', recipe says '$raw'"; return 1; }
  done
  [ -z "$(ls -A "${WORK}")" ] || { echo "eval created files: $(ls -A "${WORK}")"; return 1; }
}

@test "the chart version resolves to a pre-release-inclusive caret range, with a fallback" {
  cd "${WORK}"
  # Through the real chain: guiEnv eval -> globalEnvVariable eval.
  [ "$( (export_like_pipeline "${O11Y_RECIPE}" guiEnv GUI_TP_CONFIG_QUICKWIT_CHART_VERSION >/dev/null
          export GUI_TP_CONFIG_QUICKWIT_CHART_VERSION="$(export_like_pipeline "${O11Y_RECIPE}" guiEnv GUI_TP_CONFIG_QUICKWIT_CHART_VERSION)"
          eval_derived "${O11Y_RECIPE}" TP_CONFIG_QUICKWIT_CHART_VERSION) )" = "^1.23.0-0" ]
  # An empty GUI value falls back instead of producing `helm pull --version <nothing>`.
  [ "$( (export GUI_TP_CONFIG_QUICKWIT_CHART_VERSION=; eval_derived "${O11Y_RECIPE}" TP_CONFIG_QUICKWIT_CHART_VERSION) )" = "^1.23.0-0" ]
  [ -z "$(ls -A "${WORK}")" ]
}

@test "cp-config-quickwit preDeploy is idempotent and labels the namespace for the CP" {
  mkdir -p "${BATS_TEST_TMPDIR}/bin"
  local log="${BATS_TEST_TMPDIR}/kubectl.log" state="${BATS_TEST_TMPDIR}/ns-exists"
  cat > "${BATS_TEST_TMPDIR}/bin/kubectl" <<EOF
#!/usr/bin/env bash
echo "\$*" >> "${log}"
case "\$1 \$2" in
  "get namespace") [ -e "${state}" ] ;;
  "create namespace") [ -e "${state}" ] && { echo "AlreadyExists" >&2; exit 1; }; touch "${state}" ;;
  *) exit 0 ;;
esac
EOF
  chmod +x "${BATS_TEST_TMPDIR}/bin/kubectl"
  local hook="${BATS_TEST_TMPDIR}/qw-hook.sh"
  { echo 'set -e'; quickwit_unit '.hooks.preDeploy.content'; } > "${hook}"
  # Git-Bash hands out C:/... temp paths, whose colon would split PATH; use the POSIX form.
  local bindir="${BATS_TEST_TMPDIR}/bin"
  command -v cygpath >/dev/null 2>&1 && bindir="$(cygpath -u "${bindir}")"
  # Run twice: the second run (namespace already there) must not fail.
  run env PATH="${bindir}:${PATH}" TP_QUICKWIT_NAMESPACE=quickwit bash "${hook}"
  [ "$status" -eq 0 ]
  run env PATH="${bindir}:${PATH}" TP_QUICKWIT_NAMESPACE=quickwit bash "${hook}"
  [ "$status" -eq 0 ]
  [ "$(grep -c '^create namespace quickwit' "${log}")" -eq 1 ]
  [ "$(grep -c 'label namespace quickwit networking.platform.tibco.com/non-cp-ns=enable --overwrite' "${log}")" -eq 2 ]
}

# ============================================================================
# (c) CP: audit_values.yaml
# ============================================================================

@test "the audit-store block exists in the tibco-cp-base preDeploy and is loaded by helm" {
  [ -s "${AUDIT_BODY}" ]
  run yq e '.helmCharts[] | select(.name == "tibco-cp-base") | .flags.extra' "${CP_RECIPE}"
  [[ "$output" == *"--values audit_values.yaml"* ]]
}

@test "elasticsearch (default) writes an EMPTY audit_values.yaml: CP values unchanged" {
  run run_audit_block CP_AUDIT_STORE=elasticsearch
  [ "$status" -eq 0 ]
  [ -e "${WORK}/audit_values.yaml" ]
  [ ! -s "${WORK}/audit_values.yaml" ]
}

@test "the base tibco-cp-base values carry no audit mode/quickwit keys (default stays byte-identical)" {
  run yq e '.helmCharts[] | select(.name == "tibco-cp-base") | .values.content' "${CP_RECIPE}"
  [ "$status" -eq 0 ]
  [[ "$output" != *"quickwit"* ]]
  run bash -c "yq e '.helmCharts[] | select(.name == \"tibco-cp-base\") | .values.content' '${CP_RECIPE}' | sed 's/\\\${[^}]*}/x/g' | yq e '.global.external.auditserver | has(\"mode\")' -"
  [ "$output" = "false" ]
}

@test "quickwit writes mode=quickwit + the endpoint" {
  run run_audit_block CP_AUDIT_STORE=quickwit CP_AUDITSERVER_QUICKWIT_ENDPOINT=http://quickwit.quickwit.svc.cluster.local:7280
  [ "$status" -eq 0 ]
  [ "$(yq e '.global.external.auditserver.mode' "${WORK}/audit_values.yaml")" = "quickwit" ]
  [ "$(yq e '.global.external.auditserver.quickwit.endpoint' "${WORK}/audit_values.yaml")" = "http://quickwit.quickwit.svc.cluster.local:7280" ]
  # Nothing else: the ES audit/log keys are untouched.
  [ "$(yq e '.global.external.auditserver | keys | join(",")' "${WORK}/audit_values.yaml")" = "mode,quickwit" ]
}

@test "quickwit with the default endpoint fails readably when the o11y pipeline did not install it" {
  run run_audit_block CP_AUDIT_STORE=quickwit QW_SVC_MISSING=1 \
    CP_AUDITSERVER_QUICKWIT_ENDPOINT=http://quickwit.quickwit.svc.cluster.local:7280
  [ "$status" -ne 0 ]
  [[ "$output" == *"service quickwit is not in namespace quickwit"* ]]
  # A non-default (external) endpoint is the operator's own Quickwit: no in-cluster check.
  run run_audit_block CP_AUDIT_STORE=quickwit QW_SVC_MISSING=1 CP_AUDITSERVER_QUICKWIT_ENDPOINT=https://qw.example:7280
  [ "$status" -eq 0 ]
  [ "$(yq e '.global.external.auditserver.quickwit.endpoint' "${WORK}/audit_values.yaml")" = "https://qw.example:7280" ]
}

@test "quickwit refuses a CP instance id that the Quickwit NetworkPolicy does not admit" {
  # o11y pipeline ran with GUI_CP_INSTANCE_ID=cp1, the CP pipeline with cp2: the Service exists,
  # so only the policy shows that every audit write from cp2's namespaces would be blocked.
  local qw=http://quickwit.quickwit.svc.cluster.local:7280
  run run_audit_block CP_AUDIT_STORE=quickwit CP_AUDITSERVER_QUICKWIT_ENDPOINT="${qw}" CP_INSTANCE_ID=cp2 QW_NP_CP_ID=cp1
  [ "$status" -ne 0 ]
  [[ "$output" == *"admits only CP instance 'cp1'"*"this CP is 'cp2'"* ]]
  [[ "$output" == *"GUI_CP_INSTANCE_ID=cp2"* ]]
  [ ! -s "${WORK}/audit_values.yaml" ]
  # Matching ids pass and write the values.
  run run_audit_block CP_AUDIT_STORE=quickwit CP_AUDITSERVER_QUICKWIT_ENDPOINT="${qw}" CP_INSTANCE_ID=cp2 QW_NP_CP_ID=cp2
  [ "$status" -eq 0 ]
  [ "$(yq e '.global.external.auditserver.mode' "${WORK}/audit_values.yaml")" = "quickwit" ]
  # No policy (cp-config-quickwit networkPolicy.enabled=false): nothing to cross-check.
  run run_audit_block CP_AUDIT_STORE=quickwit CP_AUDITSERVER_QUICKWIT_ENDPOINT="${qw}" CP_INSTANCE_ID=cp2 QW_NP_CP_ID=
  [ "$status" -eq 0 ]
  # An explicit (external) endpoint is the operator's own Quickwit: no in-cluster policy check.
  run run_audit_block CP_AUDIT_STORE=quickwit CP_AUDITSERVER_QUICKWIT_ENDPOINT=https://qw.example:7280 CP_INSTANCE_ID=cp2 QW_NP_CP_ID=cp1
  [ "$status" -eq 0 ]
}

@test "both recipes default GUI_CP_INSTANCE_ID to the same CP instance" {
  local cp o11y
  cp="$(yq e '.meta.guiEnv.GUI_CP_INSTANCE_ID' "${CP_RECIPE}")"
  o11y="$(yq e '.meta.guiEnv.GUI_CP_INSTANCE_ID' "${O11Y_RECIPE}")"
  [ -n "${cp}" ] && [ "${cp}" != "null" ] && [ "${cp}" = "${o11y}" ]
}

@test "an unknown or empty audit store is refused, never treated as elasticsearch" {
  run run_audit_block CP_AUDIT_STORE=opensearch
  [ "$status" -ne 0 ]
  [[ "$output" == *"must be elasticsearch or quickwit"* ]]
  run run_audit_block CP_AUDIT_STORE=
  [ "$status" -ne 0 ]
}

@test "the default Quickwit endpoint follows the namespace; an explicit endpoint wins" {
  local fns; fns="$(declare -f eval_derived)"
  run env -u GUI_CP_AUDITSERVER_QUICKWIT_ENDPOINT GUI_TP_QUICKWIT_NAMESPACE=qw-audit bash -c "${fns}; TP_QUICKWIT_NAMESPACE=\$(eval_derived '${CP_RECIPE}' TP_QUICKWIT_NAMESPACE); export TP_QUICKWIT_NAMESPACE; eval_derived '${CP_RECIPE}' CP_AUDITSERVER_QUICKWIT_ENDPOINT"
  [ "$output" = "http://quickwit.qw-audit.svc.cluster.local:7280" ]
  run env -u GUI_TP_QUICKWIT_NAMESPACE -u GUI_CP_AUDITSERVER_QUICKWIT_ENDPOINT bash -c "${fns}; TP_QUICKWIT_NAMESPACE=\$(eval_derived '${CP_RECIPE}' TP_QUICKWIT_NAMESPACE); export TP_QUICKWIT_NAMESPACE; eval_derived '${CP_RECIPE}' CP_AUDITSERVER_QUICKWIT_ENDPOINT"
  [ "$output" = "http://quickwit.quickwit.svc.cluster.local:7280" ]
  run env GUI_CP_AUDITSERVER_QUICKWIT_ENDPOINT=https://qw.example:7280 bash -c "${fns}; eval_derived '${CP_RECIPE}' CP_AUDITSERVER_QUICKWIT_ENDPOINT"
  [ "$output" = "https://qw.example:7280" ]
}
