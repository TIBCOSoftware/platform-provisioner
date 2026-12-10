#!/usr/bin/env bats
#
# Regression tests for the Oracle arm of the EKS cloud recipe
# (docs/recipes/k8s/cloud/deploy-tp-eks.yaml).
#
# The on-prem base recipes already ship a DB engine selector (postgres | oracle) with a
# validate-db-engine preTask in front of it; this file is the EKS port of that contract.
# Everything the engine implies is DERIVED inside .meta.globalEnvVariable: TP_INSTALL_ORACLE
# becomes the literal "true"/"false" a helmCharts condition can be compared against, and the
# sid/pdb follow TP_ORACLE_VERSION. Those derivations are plain `$(if ...)` command
# substitutions evaluated in DECLARATION ORDER, so a key that reads ${TP_DB_ENGINE} before
# TP_DB_ENGINE is declared silently resolves to the empty string: no error, no failed task,
# just an EKS cluster quietly wired to the wrong database.
#
# Coverage is deliberately interpreter-free: the BATS job has bats-core + yq (and gettext)
# but NO helm and NO cue, so the recipe is asserted against its SOURCE file rather than a
# helm-rendered artifact. That also makes this file the only CI-runnable enforcement of
# charts/helm-install/scripts/check.cue's `condition?: "true" | "false" | true | false`
# union, because test_cue_contract.bats silently SKIPs wherever cue is absent.
#
# The helpers below are a deliberate COPY of the ones in test_db_engine_guard.bats rather
# than a shared library: that suite is 866 lines / 55 tests and the whole directory is
# auto-globbed in a randomised order by .github/workflows/test.yaml, so refactoring it into
# a shared helper is its own change with its own blast radius. ~60 lines of duplication is
# the cheaper half of that trade.
#

bats_require_minimum_version 1.5.0

export PROJECT_ROOT="$(cd "$(dirname "${BATS_TEST_DIRNAME}")/../.." && pwd)"
EKS_RECIPE="${PROJECT_ROOT}/docs/recipes/k8s/cloud/deploy-tp-eks.yaml"
# The guard's single source of truth. The EKS copy is compared against this one byte for
# byte, so the port cannot drift once it lands.
BASE_RECIPE="${PROJECT_ROOT}/charts/provisioner-config-local/recipes/tp-base-on-prem.yaml"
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
run_eks_guard() {
  stub_helm "${HELM_RC:-0}"
  env PATH="${BATS_TEST_TMPDIR}/bin:${PATH}" TP_DB_ENGINE= \
    TP_ORACLE_VERSION=19c TP_ORACLE_SID=ORCLCDB TP_ORACLE_PDB=ORCLPDB1 \
    "$@" bash "${EKS_BODY}"
}

setup() {
  EKS_BODY="${BATS_TEST_TMPDIR}/eks-guard.sh"
  guard_body "${EKS_RECIPE}" > "${EKS_BODY}"
}

# ============================================================================
# (a) Source-recipe structure — asserted against the source YAML, not a render
# ============================================================================

@test "EKS recipe is parseable YAML" {
  run yq e '.' "${EKS_RECIPE}"
  [ "$status" -eq 0 ]
}

@test "EKS recipe: the engine guard is the FIRST preTask" {
  # First, so it refuses a bad engine before create-eks.sh builds a cluster the run is
  # going to abort on anyway.
  run guard_field "${EKS_RECIPE}" name
  [ "$output" = "${GUARD_TASK}" ]
}

@test "EKS recipe: the engine guard fails the run — ignoreErrors is false" {
  # ignoreErrors: true turns the whole task into an expensive echo.
  run guard_field "${EKS_RECIPE}" script.ignoreErrors
  [ "$output" = "false" ]
}

@test "EKS recipe: the engine guard is unconditional" {
  # A condition on a validation task is a way to skip validation.
  run guard_field "${EKS_RECIPE}" condition
  [ "$output" = "null" ]
}

@test "EKS recipe: the engine guard pins fileName: script.sh" {
  # run_task resolves what it EXECUTES from .fileName, else ${PIPELINE_RUNNER_SCRIPT_NAME_SH},
  # else script.sh. This recipe sets TP_SCRIPT_NAME_SH_EKS/_EFS on its other preTasks, so an
  # unset fileName here is a live risk of executing create-eks.sh in the guard's place —
  # fail-open is the worst outcome for a task whose only job is to fail the run.
  run guard_field "${EKS_RECIPE}" script.fileName
  [ "$output" = "script.sh" ]
}

@test "EKS recipe: the guard runs BEFORE create-eks, which moves to index 1" {
  # Inserting the guard at index 0 pushes the existing cluster-creation task down one.
  # Asserting the shift (rather than only the guard) catches a guard appended at the end.
  run yq e '.preTasks | length' "${EKS_RECIPE}"
  [ "$output" = "3" ]
  run yq e '.preTasks[1].script.fileName' "${EKS_RECIPE}"
  [ "$output" = '${TP_SCRIPT_NAME_SH_EKS}' ]
  run yq e '.preTasks[1].condition' "${EKS_RECIPE}"
  [ "$output" = '${TP_INSTALL_K8S}' ]
  run yq e '.preTasks[2].script.fileName' "${EKS_RECIPE}"
  [ "$output" = '${TP_SCRIPT_NAME_SH_EFS}' ]
}

@test "EKS recipe: the extracted guard body is NON-EMPTY" {
  # Everything behavioural below — and the preflight that lifts this same body out of the
  # recipe — depends on this one yq expression. Renaming the key or re-nesting the task
  # turns every extraction into the string "null", which bash runs as a command-not-found
  # and nothing notices. Pin the extraction itself.
  local body
  body="$(yq e '.preTasks[0].script.content' "${EKS_RECIPE}")"
  [ -n "${body}" ]
  [ "${body}" != "null" ]
  [ -s "${EKS_BODY}" ]
}

@test "EKS guard body is valid bash with every refusal path intact" {
  [ "$(cat "${EKS_BODY}")" != "null" ]
  run bash -n "${EKS_BODY}"
  [ "$status" -eq 0 ]
  # Five refusal paths, same as the on-prem base guard: an unresolvable oracle chart, an
  # unknown Oracle version, an incoherent version/sid/pdb set, a chart carrying no preset
  # for that version, and an unknown engine.
  run grep -c 'exit 1' "${EKS_BODY}"
  [ "$output" = "5" ]
}

@test "EKS guard body uses no construct envsubst cannot render" {
  # envsubst has no :- default support; ${VAR:-x} renders as the empty string, which here
  # would turn a valid engine into the unknown-engine arm. grep exits 2 on a missing file
  # (which also satisfies "-ne 0"), so require a real body and grep to exit exactly 1 --
  # an absent guard extracts as the literal "null", which would pass this vacuously.
  [ -s "${EKS_BODY}" ]
  [ "$(cat "${EKS_BODY}")" != "null" ]
  run grep -nE '\$\{[A-Za-z_][A-Za-z0-9_]*:-' "${EKS_BODY}"
  [ "$status" -eq 1 ]
}

# ============================================================================
# (b) The guard is a PORT, not a rewrite — byte-identical to the on-prem one
# ============================================================================

@test "EKS guard body is BYTE-IDENTICAL to the on-prem base guard" {
  # The two copies refuse the same five things and quote the same jfrog URL in their
  # remediation text. Diverging them is how one arm learns about a new refusal and the
  # other does not, so compare the extracted strings rather than spot-checking phrases.
  local eks base
  eks="$(guard_body "${EKS_RECIPE}")"
  base="$(guard_body "${BASE_RECIPE}")"
  [ -n "${base}" ]
  [ "${base}" != "null" ]
  [ -n "${eks}" ]
  [ "${eks}" != "null" ]
  # Name the first differing line when they drift, so the failure is readable.
  if [ "${eks}" != "${base}" ]; then
    diff <(printf '%s\n' "${base}") <(printf '%s\n' "${eks}") || true
  fi
  [ "${eks}" = "${base}" ]
}

# ============================================================================
# (c) The CUE contract — a helm-install `condition` is a LITERAL true/false
#
# charts/helm-install/scripts/check.cue declares
#   condition?: "true" | "false" | true | false | *true
# so the value that survives envsubst has to be one of those four. An inline
# comparison left in `condition:` is a hard CUE failure, and an empty
# derivation is a silently skipped release. cue is not installed in the BATS
# job (test_cue_contract.bats SKIPs), so this is the only CI enforcement.
# ============================================================================

@test "EKS recipe: TP_INSTALL_ORACLE derives the BARE literal true/false" {
  local value
  value="$(TP_DB_ENGINE=oracle eval_derived "${EKS_RECIPE}" TP_INSTALL_ORACLE)"
  [ "$value" = "true" ]
  value="$(TP_DB_ENGINE=postgres eval_derived "${EKS_RECIPE}" TP_INSTALL_ORACLE)"
  [ "$value" = "false" ]
}

@test "EKS recipe: the oracle release condition is a bare variable, not an inline test" {
  # ${TP_INSTALL_ORACLE} renders to true/false. A `$([[ ... ]] && ...)` left here instead
  # reaches CUE as a string that is in neither arm of the union.
  run yq e '.helmCharts[] | select(.releaseName == "oracle") | .condition' "${EKS_RECIPE}"
  [ "$output" = '${TP_INSTALL_ORACLE}' ]
  run yq e '.helmCharts[] | select(.releaseName == "oracle") | .condition | test("^\\$\\{[A-Z_]+\\}$")' "${EKS_RECIPE}"
  [ "$output" = "true" ]
}

# ============================================================================
# (d) Declaration ORDER inside .meta.globalEnvVariable — the silent-breakage
#     guard. The derived keys are `$(if ...)` substitutions that read an
#     EARLIER key; move the engine below a consumer and the consumer sees "".
# ============================================================================

@test "EKS recipe: TP_DB_ENGINE is declared before the TP_INSTALL_ORACLE it derives" {
  local engine oracle
  engine="$(env_index "${EKS_RECIPE}" TP_DB_ENGINE)"
  oracle="$(env_index "${EKS_RECIPE}" TP_INSTALL_ORACLE)"
  # One assertion per name: a renamed key must red here, not later as an "integer
  # expression expected" from a -lt on an empty string.
  [ -n "$engine" ]
  [ -n "$oracle" ]
  [ "$engine" -lt "$oracle" ]
}

@test "EKS recipe: TP_ORACLE_VERSION is declared before every TP_ORACLE_* derived from it" {
  # Same trap as TP_INSTALL_ORACLE: declared below either of them and that one resolves to
  # "", which here means an empty sid or an empty pdb -- a database that boots under a name
  # nothing connects to.
  local version key index
  version="$(env_index "${EKS_RECIPE}" TP_ORACLE_VERSION)"
  [ -n "$version" ]
  for key in TP_ORACLE_SID TP_ORACLE_PDB; do
    index="$(env_index "${EKS_RECIPE}" "${key}")"
    [ -n "$index" ]
    [ "$version" -lt "$index" ]
  done
}

@test "EKS recipe: every TP_ORACLE_* referenced is also DECLARED" {
  # envsubst is scoped to the declared keys, so an undeclared one is left in the rendered
  # recipe as the LITERAL string ${TP_ORACLE_X} -- silently, with no error, and helm then
  # installs a chart version whose value is that literal.
  local declared ref
  declared="$(yq e '.meta.globalEnvVariable | keys | .[]' "${EKS_RECIPE}")"
  for ref in $(grep -oE '\$\{TP_ORACLE_[A-Z_]+\}' "${EKS_RECIPE}" | tr -d '${}' | sort -u); do
    echo "${declared}" | grep -qx "${ref}"
  done
}

@test "EKS recipe: the derived Oracle names are the COHERENT set for each version" {
  local key value
  # 19c is the default, so this also pins the default.
  [ "$(GUI_TP_ORACLE_VERSION= eval_derived "${EKS_RECIPE}" TP_ORACLE_VERSION)" = "19c" ]
  for key in "TP_ORACLE_SID ORCLCDB" \
             "TP_ORACLE_PDB ORCLPDB1"; do
    value="$(TP_ORACLE_VERSION=19c eval_derived "${EKS_RECIPE}" "${key% *}")"
    [ "$value" = "${key#* }" ]
  done
  for key in "TP_ORACLE_SID FREE" \
             "TP_ORACLE_PDB FREEPDB1"; do
    value="$(TP_ORACLE_VERSION=23ai eval_derived "${EKS_RECIPE}" "${key% *}")"
    [ "$value" = "${key#* }" ]
  done
}

# ============================================================================
# (e) The chart pin — the oracle release cannot ride a caret range
# ============================================================================

@test "EKS recipe: the oracle release is pinned to TP_ORACLE_CHART_VERSION, never a range" {
  # The version presets ship in a prerelease (1.21.0-alpha.004-PCP-25899) and a caret range
  # does not resolve a prerelease at all, so ^1.0.0 on this release silently installs the
  # last stable chart -- the one that drops database.version as an unknown key.
  local version
  version="$(yq e '.helmCharts[] | select(.releaseName == "oracle") | .version' "${EKS_RECIPE}")"
  [ "${version}" = '${TP_ORACLE_CHART_VERSION}' ]
  [[ "${version}" != \^* ]]
  run yq e '.meta.globalEnvVariable.TP_ORACLE_CHART_VERSION' "${EKS_RECIPE}"
  [ "$output" = '${GUI_TP_ORACLE_CHART_VERSION:-"1.21.0-alpha.004-PCP-25899"}' ]
}

@test "EKS recipe: the EXISTING postgresql release keeps its ^1.0.0 range" {
  # The Oracle arm is additive. Repinning postgresql to the Oracle prerelease would drag
  # every EKS install onto an alpha chart to ship a release most of them never enable.
  run yq e '.helmCharts[] | select(.releaseName == "postgresql") | .version' "${EKS_RECIPE}"
  [ "$output" = "^1.0.0" ]
}

# ============================================================================
# (f) The two releases are the SAME chart, side by side, with disjoint subcharts
# ============================================================================

@test "EKS recipe: oracle and postgresql are separate releases of on-premises-third-party in tibco-ext" {
  run yq e '.helmCharts[] | select(.releaseName == "oracle") | .name' "${EKS_RECIPE}"
  [ "$output" = "on-premises-third-party" ]
  run yq e '.helmCharts[] | select(.releaseName == "oracle") | .namespace' "${EKS_RECIPE}"
  [ "$output" = "tibco-ext" ]
  run yq e '.helmCharts[] | select(.releaseName == "postgresql") | .name' "${EKS_RECIPE}"
  [ "$output" = "on-premises-third-party" ]
  run yq e '.helmCharts[] | select(.releaseName == "postgresql") | .namespace' "${EKS_RECIPE}"
  [ "$output" = "tibco-ext" ]
  # Exactly one of each: a duplicated release name makes the second helm upgrade overwrite
  # the first in the same namespace.
  run yq e '[.helmCharts[] | select(.releaseName == "oracle")] | length' "${EKS_RECIPE}"
  [ "$output" = "1" ]
}

@test "EKS recipe: the oracle release enables ONLY the oracledb subchart" {
  # One chart, two releases: without these the oracle release brings up a second PostgreSQL
  # and a Redis in the same namespace as the real ones.
  local values
  values="$(yq e '.helmCharts[] | select(.releaseName == "oracle") | .values.content' "${EKS_RECIPE}")"
  [ -n "${values}" ]
  [ "${values}" != "null" ]
  run yq e '.postgresql.enabled' <<< "${values}"
  [ "$output" = "false" ]
  run yq e '.redis.enabled' <<< "${values}"
  [ "$output" = "false" ]
  run yq e '.oracledb.enabled' <<< "${values}"
  [ "$output" = "true" ]
}

# ============================================================================
# (g) The image comes from the chart preset and from nowhere else
# ============================================================================

@test "EKS recipe: the oracledb values block sends NO image at all, only the version" {
  # The image belongs to the chart preset and to nothing else. A repository sent from here
  # is composed ONTO the preset's own registry, so a repository that carries a registry host
  # renders "docker.io/docker.io/..." -- a reference that lints, templates and then cannot
  # be pulled. The only safe number of recipe-side copies of the image is zero.
  local values
  values="$(yq e '.helmCharts[] | select(.releaseName == "oracle") | .values.content' "${EKS_RECIPE}")"
  [ -n "${values}" ]
  [ "${values}" != "null" ]
  run grep -nE 'gvenzl/oracle-free|pgcalixto|23-slim|19\.3\.0-ee|FREEPDB1|ORCLPDB1|ORCLCDB' <<< "${values}"
  [ "$status" -eq 1 ]
  # No image key, and no derived image variable reaching it.
  run yq e '.oracledb.image' <<< "${values}"
  [ "$output" = "null" ]
  run grep -nE 'TP_ORACLE_IMAGE_' <<< "${values}"
  [ "$status" -eq 1 ]
  grep -q 'version: ${TP_ORACLE_VERSION}' <<< "${values}"
}

@test "EKS recipe: any sid/pdb in the oracledb block is the DERIVED variable, never a literal" {
  # sid and pdb are optional here -- the chart re-checks them against its own preset -- but
  # a hardcoded one is a second source of truth that the version selector cannot move.
  local values sid pdb
  values="$(yq e '.helmCharts[] | select(.releaseName == "oracle") | .values.content' "${EKS_RECIPE}")"
  [ -n "${values}" ]
  [ "${values}" != "null" ]
  sid="$(yq e '.oracledb.database.sid // ""' <<< "${values}")"
  pdb="$(yq e '.oracledb.database.pdb // ""' <<< "${values}")"
  [ -z "${sid}" ] || [ "${sid}" = '${TP_ORACLE_SID}' ]
  [ -z "${pdb}" ] || [ "${pdb}" = '${TP_ORACLE_PDB}' ]
}

@test "EKS recipe: the oracledb values block leaves memory and shm sizes to the preset" {
  # The preset sizes the container memory limit together with the SGA/PGA caps the database
  # is created with. A resources or shm override from here moves the limit without the caps.
  local values
  values="$(yq e '.helmCharts[] | select(.releaseName == "oracle") | .values.content' "${EKS_RECIPE}")"
  [ -n "${values}" ]
  [ "${values}" != "null" ]
  run yq e '.oracledb.enabled' <<< "${values}"
  [ "$output" = "true" ]
  run yq e '.oracledb.resources' <<< "${values}"
  [ "$output" = "null" ]
  run yq e '.oracledb.shm' <<< "${values}"
  [ "$output" = "null" ]
}

@test "EKS recipe: no TP_ORACLE_IMAGE_* derivation survives anywhere in the recipe" {
  run grep -nE 'TP_ORACLE_IMAGE_[A-Z_]+' "${EKS_RECIPE}"
  [ "$status" -eq 1 ]
}

# ============================================================================
# (h) + (i) Release wiring: the helm clock and the EKS storage class
# ============================================================================

@test "EKS recipe: the Oracle release gets a longer helm timeout than the pod budget" {
  # The 19c startup probe budget is 3600s and helm's clock starts before the image pull,
  # so a 1h helm timeout aborts a database that is still legitimately initialising. Every
  # other release stays at 1h.
  run yq e '.helmCharts[] | select(.releaseName == "oracle") | .flags.timeout' "${EKS_RECIPE}"
  [ "$output" = "2h" ]
  run yq e '[.helmCharts[] | select(.releaseName != "oracle") | .flags.timeout | select(. == "2h")] | length' "${EKS_RECIPE}"
  [ "$output" = "0" ]
}

@test "EKS recipe: the oracle release takes its storage class from the EKS recipe's own variable" {
  # This is an EBS cluster, not an on-prem one: the PVC has to land on ebs-gp3 via
  # TP_STORAGE_CLASS, the same variable the existing postgresql release already uses.
  # A hardcoded on-prem class here leaves the Oracle PVC Pending forever.
  local values
  values="$(yq e '.helmCharts[] | select(.releaseName == "oracle") | .values.content' "${EKS_RECIPE}")"
  [ -n "${values}" ]
  [ "${values}" != "null" ]
  run yq e '.global.storageClass' <<< "${values}"
  [ "$output" = '${TP_STORAGE_CLASS}' ]
  # The variable is really declared in this recipe, and is the EBS class.
  run yq e '.meta.globalEnvVariable.TP_STORAGE_CLASS' "${EKS_RECIPE}"
  [ "$output" = "ebs-gp3" ]
  # Same key the shipped postgresql release reads, so the two cannot drift apart.
  run yq e '.helmCharts[] | select(.releaseName == "postgresql") | .values.content' "${EKS_RECIPE}"
  [[ "$output" == *'storageClass: ${TP_STORAGE_CLASS}'* ]]
}

# ============================================================================
# (j) Behavioural — the EKS verdict, driven by the real preTask body
# ============================================================================

@test "EKS guard: postgres passes and echoes the engine" {
  run run_eks_guard TP_DB_ENGINE=postgres
  [ "$status" -eq 0 ]
  [[ "$output" == *"postgres"* ]]
}

@test "EKS guard: oracle passes when the oracle chart resolves" {
  HELM_RC=0 run run_eks_guard TP_DB_ENGINE=oracle
  [ "$status" -eq 0 ]
  [[ "$output" == *"oracle"* ]]
}

@test "EKS guard: oracle is REFUSED when the chart declares no oracledb subchart" {
  # The public repo DOES publish on-premises-third-party - it just omits the oracledb
  # dependency. An exit-code-only check passes there and the Oracle pod never appears,
  # so the guard inspects the declared dependencies instead.
  HELM_RC=1 run run_eks_guard TP_DB_ENGINE=oracle
  [ "$status" -eq 1 ]
  [[ "$output" == *"ERROR"* ]]
  [[ "$output" == *"on-premises-third-party"* ]]
}

@test "EKS guard: a chart that does not understand the version selector is REFUSED" {
  # The chart pin is user-overridable, so pointing it back at a chart that predates the
  # version selector has to fail fast: that chart takes database.version as an unknown key
  # and drops it, starting the selected image against the other version's probe and sizes.
  HELM_PRESET=0 run run_eks_guard TP_DB_ENGINE=oracle
  [ "$status" -eq 1 ]
  [[ "$output" == *"ERROR"* ]]
  [[ "$output" == *"does not understand the Oracle version selector"* ]]
}

@test "EKS guard: an unknown Oracle version is REFUSED" {
  HELM_RC=0 run run_eks_guard TP_DB_ENGINE=oracle TP_ORACLE_VERSION=21c
  [ "$status" -eq 1 ]
  [[ "$output" == *"ERROR"* ]]
  [[ "$output" == *"21c"* ]]
}

@test "EKS guard: a version mixed with the OTHER version's pdb is REFUSED" {
  # The half-and-half case is the one the ticket exists for: the pod comes up healthy and
  # every Control Plane connection fails, because the pdb was never created under that name.
  HELM_RC=0 run run_eks_guard TP_DB_ENGINE=oracle TP_ORACLE_VERSION=19c TP_ORACLE_PDB=FREEPDB1
  [ "$status" -eq 1 ]
  [[ "$output" == *"ERROR"* ]]
  [[ "$output" == *"ORCLPDB1"* ]]
}

@test "EKS guard: 23ai passes on its own coherent set" {
  HELM_RC=0 run run_eks_guard TP_DB_ENGINE=oracle TP_ORACLE_VERSION=23ai \
    TP_ORACLE_SID=FREE TP_ORACLE_PDB=FREEPDB1
  [ "$status" -eq 0 ]
  [[ "$output" == *"23ai"* ]]
  [[ "$output" == *"FREEPDB1"* ]]
}

@test "EKS guard: the Oracle version is only checked on the oracle arm" {
  # postgres must not be refused for a version it never reads.
  run run_eks_guard TP_DB_ENGINE=postgres TP_ORACLE_VERSION=21c
  [ "$status" -eq 0 ]
}

@test "EKS guard: an unknown engine is REFUSED" {
  run run_eks_guard TP_DB_ENGINE=mysql
  [ "$status" -eq 1 ]
  [[ "$output" == *"ERROR"* ]]
  [[ "$output" == *"mysql"* ]]
}

@test "EKS guard: an empty engine is refused by the guard body itself" {
  # NOTE: unreachable through the recipe -- TP_DB_ENGINE: ${GUI_TP_DB_ENGINE:-"postgres"}
  # defaults an empty GUI value to postgres upstream. Pins the guard body in isolation.
  run run_eks_guard
  [ "$status" -eq 1 ]
  [[ "$output" == *"ERROR"* ]]
}

@test "envsubst round-trip: the rendered EKS guard still reaches the right arm" {
  # What the pipeline actually executes: the body reaches bash with the engine already
  # substituted in as a literal, scoped to the keys this recipe declares.
  if ! command -v envsubst >/dev/null 2>&1; then
    skip "envsubst (gettext) not available"
  fi
  [ -s "${EKS_BODY}" ]
  [ "$(cat "${EKS_BODY}")" != "null" ]
  local rendered="${BATS_TEST_TMPDIR}/eks-guard.rendered.sh"

  TP_DB_ENGINE=oracle TP_ORACLE_VERSION=19c TP_ORACLE_SID=ORCLCDB TP_ORACLE_PDB=ORCLPDB1 \
    envsubst "$(envsubst_keys "${EKS_RECIPE}")" < "${EKS_BODY}" > "${rendered}"
  # Every TP_ORACLE_* the body reads is declared, so none survives as a literal.
  run grep -nE '\$\{TP_DB_ENGINE\}|\$\{TP_ORACLE_[A-Z_]+\}' "${rendered}"
  [ "$status" -eq 1 ]
  stub_helm 0
  PATH="${BATS_TEST_TMPDIR}/bin:${PATH}" run bash "${rendered}"
  [ "$status" -eq 0 ]
  [[ "$output" == *"oracle"* ]]
  [[ "$output" == *"ORCLPDB1"* ]]

  TP_DB_ENGINE=mysql envsubst "$(envsubst_keys "${EKS_RECIPE}")" < "${EKS_BODY}" > "${rendered}"
  run bash "${rendered}"
  [ "$status" -eq 1 ]
  [[ "$output" == *"ERROR"* ]]
}

# ============================================================================
# (k) Divergence ledger — visible, never red
#
# EKS is the first cloud recipe to get the Oracle arm. The sibling cloud
# recipes carry the same single postgresql release and have NOT been ported.
# This row exists so that fact is printed on every run instead of living in a
# commit message: it is a note, not an assertion, so porting them later is a
# choice rather than something this suite forces.
# ============================================================================

@test "note: the un-ported sibling cloud recipes" {
  local sibling line want
  for sibling in "deploy-tp-gke.yaml 401" "deploy-tp-aks.yaml 802" "deploy-tp-aro.yaml 446"; do
    want="${sibling% *}"
    line="${sibling#* }"
    echo "# NOTE: postgres-only, Oracle arm NOT ported: docs/recipes/k8s/cloud/${want} (~${line})" >&3
  done
  # The line numbers above are a reading aid only, so a drifted one must not fail the run.
  # The ledger itself is what has to stay true: each sibling still has no oracle release.
  for sibling in deploy-tp-gke.yaml deploy-tp-aks.yaml deploy-tp-aro.yaml; do
    if [ -f "${PROJECT_ROOT}/docs/recipes/k8s/cloud/${sibling}" ] &&
       grep -q 'releaseName: oracle' "${PROJECT_ROOT}/docs/recipes/k8s/cloud/${sibling}"; then
      echo "# NOTE: ${sibling} has GAINED an oracle release -- drop it from this ledger" >&3
    fi
  done
}
