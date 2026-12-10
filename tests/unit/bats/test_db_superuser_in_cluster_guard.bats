#!/usr/bin/env bats
#
# PCP-26244: GUI_TP_DB_GENERATE_SUPERUSER_PASSWORD_IN_CLUSTER, the base-recipe half.
#
# The postgres preDeploy hook generates the CP DB superuser password in-cluster ONLY when the flag is
# on AND the Secret is absent; an existing Secret is reused unchanged. bitnami applies the password
# only when it first initialises the data dir, so when the Postgres PVC already exists without the
# Secret the hook must REFUSE: a fresh value could never match the real password and the CP would break.
#
# The hook is taken from the real recipes and run against a stub kubectl that models the cluster.
#

bats_require_minimum_version 1.5.0

export PROJECT_ROOT="$(cd "$(dirname "${BATS_TEST_DIRNAME}")/../.." && pwd)"
RECIPES="${PROJECT_ROOT}/charts/provisioner-config-local/recipes"

# run_hook <recipe file> <flag true|false> <secret exists 0|1> <pvc exists 0|1>
# Leaves the hook's exit status in $HOOK_RC, its output in $HOOK_OUT, and every stub create in
# ${STUB_DIR}/created (one line per create, with the keys it received, values replaced by length).
run_hook() {
  local recipe="$1" flag="$2" secret="$3" pvc="$4"
  STUB_DIR="$(mktemp -d)"
  cat > "${STUB_DIR}/kubectl" <<'STUB'
#!/usr/bin/env bash
case "$*" in
  "get secret -n tibco-ext postgresql-superuser") [ "${STUB_SECRET}" = 1 ] ;;
  "get pvc -n tibco-ext data-postgresql-0")       [ "${STUB_PVC}" = 1 ] ;;
  "create secret generic postgresql-superuser -n tibco-ext --from-env-file=/dev/stdin")
    # record key names and value lengths only; also whether both keys carry the same value
    awk -F= '{ v[$1]=$2; printf "%s=len%d ", $1, length($2) } END { printf "same=%s\n", (v["postgres-password"]==v["password"] ? "yes" : "no") }' \
      >> "${STUB_DIR}/created" ;;
  *) exit 0 ;;   # create ns / label ns: not under test
esac
STUB
  chmod +x "${STUB_DIR}/kubectl"
  yq e '.helmCharts[] | select(.releaseName == "postgresql") | .hooks.preDeploy.content' "${recipe}" \
    | sed -e 's/\${TP_EXT_NAMESPACE}/tibco-ext/g' \
          -e "s/\${TP_DB_GENERATE_SUPERUSER_PASSWORD_IN_CLUSTER}/${flag}/g" > "${STUB_DIR}/hook.sh"
  touch "${STUB_DIR}/created"
  HOOK_OUT="$(PATH="${STUB_DIR}:${PATH}" STUB_DIR="${STUB_DIR}" STUB_SECRET="${secret}" STUB_PVC="${pvc}" \
              bash "${STUB_DIR}/hook.sh" 2>&1)"
  HOOK_RC=$?
}

teardown() { [ -n "${STUB_DIR:-}" ] && rm -rf "${STUB_DIR}"; }

for_each_base_recipe() {
  local f
  for f in tp-base-on-prem.yaml tp-base-on-prem-https.yaml; do "$@" "${RECIPES}/${f}"; done
}

assert_fresh_generates() {
  run_hook "$1" true 0 0
  [ "${HOOK_RC}" -eq 0 ] || { echo "$1: rc=${HOOK_RC} ${HOOK_OUT}"; return 1; }
  [ "$(wc -l < "${STUB_DIR}/created")" -eq 1 ] || { echo "$1: expected exactly one create"; return 1; }
  grep -qx 'postgres-password=len32 password=len32 same=yes' "${STUB_DIR}/created" \
    || { echo "$1: bad secret shape: $(cat "${STUB_DIR}/created")"; return 1; }
}

assert_existing_pvc_refuses() {
  run_hook "$1" true 0 1
  [ "${HOOK_RC}" -ne 0 ] || { echo "$1: must refuse when the PVC exists without the Secret"; return 1; }
  [[ "${HOOK_OUT}" == *"can only be enabled on a fresh box"* ]] || { echo "$1: unclear message: ${HOOK_OUT}"; return 1; }
  [ ! -s "${STUB_DIR}/created" ] || { echo "$1: must not create a Secret when refusing"; return 1; }
}

assert_existing_secret_reused() {
  run_hook "$1" true 1 1
  [ "${HOOK_RC}" -eq 0 ] || { echo "$1: rc=${HOOK_RC} ${HOOK_OUT}"; return 1; }
  [ ! -s "${STUB_DIR}/created" ] || { echo "$1: must reuse, never regenerate, an existing Secret"; return 1; }
}

assert_flag_off_untouched() {
  run_hook "$1" false 0 1
  [ "${HOOK_RC}" -eq 0 ] || { echo "$1: flag off must not fail: ${HOOK_OUT}"; return 1; }
  [ ! -s "${STUB_DIR}/created" ] || { echo "$1: flag off must not create a Secret"; return 1; }
}

@test "flag on, fresh box: generates one 32-char value into both keys" {
  for_each_base_recipe assert_fresh_generates
}

@test "flag on, PostgreSQL PVC exists but no Secret: refuses with a clear message, creates nothing" {
  for_each_base_recipe assert_existing_pvc_refuses
}

@test "flag on, Secret already exists: reused unchanged, never regenerated" {
  for_each_base_recipe assert_existing_secret_reused
}

@test "flag off: nothing generated, today's behaviour" {
  for_each_base_recipe assert_flag_off_untouched
}
