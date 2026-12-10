#!/usr/bin/env bats
#
# PCP-26244: GUI_TP_DB_GENERATE_SUPERUSER_PASSWORD_IN_CLUSTER, the CP-recipe half.
#
# With the flag on (postgres engine), db_password is empty, so tibco-cp-base skips its own DB credential
# Secret; the platform-base preDeploy pre-creates it from tibco-ext/postgresql-superuser. It is created
# ONCE and an existing one is reused unchanged; a missing superuser Secret fails clearly; flag off does
# nothing. The block is taken from the real recipe and run against a stub kubectl.
#

bats_require_minimum_version 1.5.0

export PROJECT_ROOT="$(cd "$(dirname "${BATS_TEST_DIRNAME}")/../.." && pwd)"
CP_RECIPE="${PROJECT_ROOT}/charts/provisioner-config-local/recipes/pp-deploy-cp-core-on-prem.yaml"
SUPERVAL="SuperuserTestValue0123456789abcd"   # what the stub's postgresql-superuser holds

# The PCP-26244 block of the platform-base preDeploy, with the recipe variables bound.
cp_block() {
  yq e '.helmCharts[] | select(.releaseName == "platform-base") | .hooks.preDeploy.content' "${CP_RECIPE}" \
    | sed -n '/^# PCP-26244, opt-in (GUI_TP_DB_GENERATE/,/^fi$/p' \
    | sed -e "s/\${CP_DB_GENERATE_SUPERUSER_PASSWORD_IN_CLUSTER}/$1/g" \
          -e 's/\${CP_EXT_NAMESPACE}/tibco-ext/g' -e 's/\${CP_NAMESPACE}/cp1-ns/g' \
          -e 's/\${CP_DB_SECRET_NAME}/provider-cp-database-credentials/g' -e 's/\${CP_DB_USER_NAME}/postgres/g'
}

# run_block <script file> <superuser secret exists 0|1> <cp secret exists 0|1>
run_block() {
  local script="$1"
  cat > "${STUB_DIR}/kubectl" <<'STUB'
#!/usr/bin/env bash
echo "$*" >> "${STUB_DIR}/calls"
case "$*" in
  "get secret -n tibco-ext postgresql-superuser") [ "${STUB_SU}" = 1 ] ;;
  "get secret -n tibco-ext postgresql-superuser -o jsonpath={.data.postgres-password}")
    [ "${STUB_SU}" = 1 ] && printf '%s' "${SUPERVAL}" | base64 ;;
  "get namespace cp1-ns") exit 0 ;;
  "get secret -n cp1-ns provider-cp-database-credentials") [ "${STUB_CP}" = 1 ] ;;
  "create secret generic provider-cp-database-credentials -n cp1-ns --from-env-file=/dev/stdin")
    awk -F= -v sv="${SUPERVAL}" '{ v[$1]=$2 } END { printf "USERNAME=%s PASSWORD_is_superuser=%s\n", v["USERNAME"], (v["PASSWORD"]==sv ? "yes" : "no") }' \
      >> "${STUB_DIR}/created" ;;
  *) echo "UNEXPECTED kubectl $*" >> "${STUB_DIR}/created" ;;
esac
STUB
  chmod +x "${STUB_DIR}/kubectl"
  : > "${STUB_DIR}/created"; : > "${STUB_DIR}/calls"
  OUT="$(PATH="${STUB_DIR}:${PATH}" STUB_DIR="${STUB_DIR}" STUB_SU="$2" STUB_CP="$3" SUPERVAL="${SUPERVAL}" bash "${script}" 2>&1)"
  RC=$?
}

setup() { STUB_DIR="$(mktemp -d)"; export SUPERVAL; }
teardown() { rm -rf "${STUB_DIR}"; }

# The reuse case as a function, so the mutation test can run the same assertion against a broken block.
assert_reuse() {
  run_block "$1" 1 1
  [ "${RC}" -eq 0 ] && [ ! -s "${STUB_DIR}/created" ] && [[ "${OUT}" == *"reusing existing cp1-ns/provider-cp-database-credentials"* ]]
}

@test "the PCP-26244 block is found in the recipe" {
  cp_block true > "${STUB_DIR}/b.sh"
  grep -q 'postgresql-superuser' "${STUB_DIR}/b.sh"
  grep -q 'reusing existing' "${STUB_DIR}/b.sh"
}

@test "flag on, CP Secret absent: created once from the superuser Secret" {
  cp_block true > "${STUB_DIR}/b.sh"
  run_block "${STUB_DIR}/b.sh" 1 0
  [ "${RC}" -eq 0 ] || { echo "rc=${RC} ${OUT}"; false; }
  [ "$(cat "${STUB_DIR}/created")" = "USERNAME=postgres PASSWORD_is_superuser=yes" ] || { cat "${STUB_DIR}/created"; false; }
}

@test "flag on, CP Secret exists: reused unchanged, nothing created" {
  cp_block true > "${STUB_DIR}/b.sh"
  assert_reuse "${STUB_DIR}/b.sh" || { echo "rc=${RC} out=${OUT} created=$(cat "${STUB_DIR}/created")"; false; }
}

@test "flag off: no kubectl call at all" {
  cp_block false > "${STUB_DIR}/b.sh"
  run_block "${STUB_DIR}/b.sh" 1 0
  [ "${RC}" -eq 0 ] && [ ! -s "${STUB_DIR}/calls" ] || { echo "rc=${RC} calls=$(cat "${STUB_DIR}/calls")"; false; }
}

@test "flag on, superuser Secret missing: fails clearly, creates nothing" {
  cp_block true > "${STUB_DIR}/b.sh"
  run_block "${STUB_DIR}/b.sh" 0 0
  [ "${RC}" -ne 0 ] || { echo "must fail"; false; }
  [[ "${OUT}" == *"postgresql-superuser not found"* ]] || { echo "unclear: ${OUT}"; false; }
  [ ! -s "${STUB_DIR}/created" ] || { cat "${STUB_DIR}/created"; false; }
}

@test "mutation: skipping the reuse check turns the reuse test red" {
  cp_block true \
    | sed 's/if kubectl get secret -n cp1-ns provider-cp-database-credentials >\/dev\/null 2>&1; then/if false; then/' \
    > "${STUB_DIR}/mutant.sh"
  # explicit if/false, not `! cmd`: bats (like set -e) never fails a test on a negated command
  if grep -q 'if kubectl get secret -n cp1-ns provider-cp-database-credentials' "${STUB_DIR}/mutant.sh"; then
    echo "mutation was not applied"; false
  fi
  if assert_reuse "${STUB_DIR}/mutant.sh"; then
    echo "MUTANT SURVIVED: the reuse test does not notice a missing reuse check"; false
  fi
}
