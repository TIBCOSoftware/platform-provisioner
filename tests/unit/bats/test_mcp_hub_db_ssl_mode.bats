#!/usr/bin/env bats
#
# The MCP Hub's DB SSL mode, as the Control Plane recipes hand it to tibco-cp-mcp-hub.
#
# Helm shares no `global` between releases, so the CP DB SSL mode that tibco-cp-base gets
# never reaches the Hub release by itself. On an oracle CP with verify-full the Hub's schema
# runners then connect in plaintext to a TCPS-only listener.
#
# On-prem install (recipes/pp-deploy-cp-core-on-prem.yaml): the Hub gets
# global.external.db_ssl_mode from CP_MCP_HUB_DB_SSL_MODE, and the CA names from
# CP_MCP_HUB_DB_SSL_ROOT_CERT_SECRET_NAME / _FILENAME. On oracle those are the CP's values; on
# postgres they are "disable" and the Hub chart's own CA defaults, which is exactly what a
# postgres Hub rendered with before: the Hub chart already honours db_ssl_mode on its postgres
# arm, so passing the CP value through would switch every postgres verify-full Hub to TLS,
# which is a separate change. validate-db-engine lets oracle + verify-full + Hub proceed with
# a NOTE (the Hub needs a chart with Oracle TLS support and the CA Secret), and refuses any
# other oracle mode with the Hub on; the main guard rows live with the rest of the guard in
# test_db_engine_guard.bats.
#
# Upgrade (config/pp-deploy-cp-core-upgrade.yaml): the Hub entry is keepPrevious, and helm
# applies the recipe content AFTER the inherited values, so any key the recipe sets replaces
# the installed one. The mode is therefore only sent when GUI_CP_MCP_HUB_DB_SSL_MODE is exactly
# disable or verify-full, and each CA name only when it is set explicitly; anything else keeps
# the installed value. It is sent as a --set-string in flags.extra, never as YAML built inside
# an env var: a globalEnvVariable value is a YAML plain scalar, and one holding ': ' breaks the
# parse of the WHOLE upgrade recipe, every chart in it. The runner evals the helm command line,
# so the flags themselves carry only an exact mode and CA names in [A-Za-z0-9._-]; the
# validate-mcp-hub-db-ssl preTask turns any other value into a clear error before anything
# runs. It reads its inputs with printenv, never as ${...} text, which the pipeline would
# paste into the script.
#
# Interpreter-free like the other recipe guards: the BATS job has bats-core + yq (and gettext)
# but no python; helm is used only where present, and those rows skip without it.
#

bats_require_minimum_version 1.5.0

export PROJECT_ROOT="$(cd "$(dirname "${BATS_TEST_DIRNAME}")/../.." && pwd)"
CP_RECIPE="${PROJECT_ROOT}/charts/provisioner-config-local/recipes/pp-deploy-cp-core-on-prem.yaml"
# The upgrade recipe is embedded as a string under .recipe of this GUI config.
UPGRADE_CONFIG="${PROJECT_ROOT}/charts/provisioner-config-local/config/pp-deploy-cp-core-upgrade.yaml"
HUB_CHART="tibco-cp-mcp-hub"
UPGRADE_TASK="validate-mcp-hub-db-ssl"
# The Hub chart's own CA defaults (mcp-hub-webserver values.yaml), which a postgres Hub keeps.
HUB_DEFAULT_CA_SECRET="db-ssl-root-cert"
HUB_DEFAULT_CA_FILE="db_ssl_root.cert"

# Everything extracted from the recipes once per file, not once per test: yq is slow on
# Git Bash, and the sources do not change while the file runs.
setup_file() {
  local dir="${BATS_FILE_TMPDIR}"
  export UPGRADE_RECIPE="${dir}/pp-deploy-cp-core-upgrade.recipe.yaml"
  yq e '.recipe' "${UPGRADE_CONFIG}" > "${UPGRADE_RECIPE}"
  export CP_BODY="${dir}/cp-guard.sh"
  yq e '.preTasks[0].script.content' "${CP_RECIPE}" > "${CP_BODY}"
  export UP_BODY="${dir}/upgrade-guard.sh"
  UPGRADE_TASK="${UPGRADE_TASK}" yq e '.preTasks[] | select(.name == strenv(UPGRADE_TASK)) | .script.content' \
    "${UPGRADE_RECIPE}" > "${UP_BODY}"
  export HUB_CONTENT="${dir}/hub-content.yaml"
  yq e '.helmCharts[] | select(.name == "tibco-cp-mcp-hub") | .values.content' "${CP_RECIPE}" > "${HUB_CONTENT}"
  export BASE_CONTENT="${dir}/base-content.yaml"
  yq e '.helmCharts[] | select(.name == "tibco-cp-base") | .values.content' "${CP_RECIPE}" > "${BASE_CONTENT}"
  export CP_KEYS="${dir}/cp-keys.txt"
  yq e '.meta.globalEnvVariable | keys | .[] | " $" + .' "${CP_RECIPE}" | tr '\n' ' ' > "${CP_KEYS}"
  export UP_KEYS="${dir}/upgrade-keys.txt"
  yq e '.meta.globalEnvVariable | keys | .[] | " $" + .' "${UPGRADE_RECIPE}" | tr '\n' ' ' > "${UP_KEYS}"
}

# bats' `run` without its bookkeeping: sets $status and $output (stdout and stderr) the same
# way, at a fraction of the cost on Git Bash, where `run` alone takes seconds per call.
quick() {
  output="$("$@" 2>&1)" && status=0 || status=$?
}

# A fresh temp file under the test's own dir. mktemp, not $RANDOM: no collisions and no
# reuse of a file left by an earlier call in the same test.
tmp_file() { # $1: name prefix, $2: suffix
  mktemp "${BATS_TEST_TMPDIR}/${1}.XXXXXX${2}"
}

# Position of a key inside .meta.globalEnvVariable, in declaration order.
env_index() {
  KEY="$2" yq e '.meta.globalEnvVariable | keys | to_entries | .[] | select(.value == strenv(KEY)) | .key' "$1"
}

# Mirror of common::replace_env_variables: envsubst is SCOPED to the declared keys.
envsubst_keys() {
  case "$1" in
    "${CP_RECIPE}") cat "${CP_KEYS}" ;;
    "${UPGRADE_RECIPE}") cat "${UP_KEYS}" ;;
    *) yq e '.meta.globalEnvVariable | keys | .[] | " $" + .' "$1" | tr '\n' ' ' ;;
  esac
}

# Evaluate ONE .meta.globalEnvVariable derivation the way common::export_variables does
# (`eval export KEY=<value>`). Call inside $( ) so the assignment cannot leak.
eval_derived() {
  local recipe="$1" key="$2" expr
  expr="$(KEY="${key}" yq e '.meta.globalEnvVariable[strenv(KEY)]' "${recipe}")"
  [ -n "${expr}" ] && [ "${expr}" != "null" ] || return 1
  eval "export ${key}=${expr}"
  printf '%s\n' "${!key}"   # not echo: a value of -n / -e would be read as an option
}

# eval_derived with the given KEY=VALUE pairs in an otherwise clean environment, in a child
# bash, so values with spaces, quotes or ';' arrive intact. $1: recipe, $2: key, rest: KEY=VALUE.
derived_with() {
  local recipe="$1" key="$2"
  shift 2
  env -i PATH="${PATH}" "$@" bash -c "$(declare -f eval_derived); eval_derived '${recipe}' '${key}'"
}

# The values the hub / base releases are handed in the on-prem recipe, re-parsed as YAML.
hub_values() {
  yq e "$1" "${HUB_CONTENT}"
}

base_values() {
  yq e "$1" "${BASE_CONTENT}"
}

# The on-prem hub content after envsubst, for the given variables, re-parsed with the yq
# expression $1. Every other variable is left unset (env -i).
rendered_hub() {
  local expr="$1"
  shift
  env -i PATH="${PATH}" "$@" envsubst "$(cat "${CP_KEYS}")" < "${HUB_CONTENT}" | yq e "${expr}" -
}

# Run the extracted CP guard body. Everything it reads is pre-seeded so an ambient CP_* in
# the developer's shell cannot decide the verdict; "$@" overrides (env applies left to right).
run_cp_guard() {
  env CP_DB_ENGINE= CP_MANAGE_DB_SCHEMA=false CP_ORACLE_VERSION=19c CP_ORACLE_DB_NAME=ORCLPDB1 \
    CP_INSTALL_TIBCO_CP_BASE=false CP_DB_SSL_MODE=disable CP_INSTALL_PLATFORM_MCP_HUB=false \
    CP_JDBC_DRIVER_SOURCE= CP_JDBC_DRIVER_IMAGE_NAME= CP_JDBC_DRIVER_IMAGE_TAG= CP_JDBC_DRIVER_PVC_CLAIM= \
    "$@" bash "${CP_BODY}"
}

# Run the extracted upgrade preTask body, every input pre-seeded empty / off.
run_up_guard() {
  env CP_MCP_HUB_DB_SSL_MODE= CP_MCP_HUB_DB_SSL_ROOT_CERT_SECRET_NAME= CP_MCP_HUB_DB_SSL_ROOT_CERT_FILENAME= \
    CP_UPGRADE_PLATFORM_MCP_HUB=true "$@" bash "${UP_BODY}"
}

# The upgrade preTask body as the pipeline runs it: envsubst-rendered with the given values,
# then executed with the same values exported (the runner exports every globalEnvVariable
# before it runs a task). env -i, so nothing ambient leaks in. Runs in the cwd, so a test can
# look for files a command smuggled into the script would create there.
run_up_guard_rendered() {
  local rendered
  rendered="$(tmp_file upgrade-guard.rendered .sh)"
  env -i PATH="${PATH}" CP_UPGRADE_PLATFORM_MCP_HUB=true "$@" \
    bash -c 'envsubst "$1" < "$2" > "$3" && bash "$3"' _ "$(cat "${UP_KEYS}")" "${UP_BODY}" "${rendered}"
}

# Mirror of common::export_variables applied to a whole recipe, the order the pipeline uses:
# every .meta.guiEnv entry and then every .meta.globalEnvVariable entry, each as
# `eval export "${_key}"="${_value}"`. The recipe file is read by yq exactly as the pipeline
# reads it, so a value that is not a valid YAML scalar fails here, not in the cluster.
# Prints the named variables, one per line. Runs in a subshell: nothing leaks.
# One yq call per section (key<TAB>value lines) rather than two per entry, to stay fast.
pipeline_env() { # $1: recipe file, rest: variable names to print
  local recipe="$1"
  shift
  (
    local _section _key _value _lines
    for _section in .meta.guiEnv .meta.globalEnvVariable; do
      _lines="$(_yq_key="${_section}" yq e 'eval(env(_yq_key)) | to_entries | .[] | .key + "	" + (.value | tostring)' "${recipe}")" || exit 1
      while IFS=$'\t' read -r _key _value; do
        [ -n "${_key}" ] || continue
        eval export "${_key}"="${_value}"
      done <<< "${_lines}"
    done
    local _name
    for _name in "$@"; do
      printf '%s\n' "${!_name}"
    done
  )
}

# A recipe with further guiEnv KEY=VALUE pairs set (that is where the GUI writes a value).
# Prints the new file's path.
recipe_with() { # $1: recipe, rest: KEY=VALUE
  local out kv
  out="$(tmp_file recipe .yaml)"
  cp "$1" "${out}"
  shift
  for kv in "$@"; do
    K="${kv%%=*}" V="${kv#*=}" yq e -i '.meta.guiEnv[strenv(K)] = strenv(V)' "${out}"
  done
  echo "${out}"
}

# The upgrade recipe with GUI_CP_MCP_HUB_DB_SSL_MODE (and further guiEnv pairs) set.
upgrade_recipe_with() { # $1: mode, rest: KEY=VALUE
  local mode="$1"
  shift
  recipe_with "${UPGRADE_RECIPE}" GUI_CP_MCP_HUB_DB_SSL_MODE="${mode}" "$@"
}

# The derived upgrade helm flags for the given GUI values, through the full export mirror.
upgrade_flags() { # $1: mode, rest: KEY=VALUE
  pipeline_env "$(upgrade_recipe_with "$@")" CP_MCP_HUB_UPGRADE_HELM_FLAGS
}

# A recipe rendered the way the pipeline renders it: variables exported by the
# export_variables mirror, then envsubst scoped to the declared globalEnvVariable keys.
render_recipe() { # $1: recipe file
  local recipe="$1" keys
  keys="$(envsubst_keys "${recipe}")"
  (
    local _section _key _value _lines
    for _section in .meta.guiEnv .meta.globalEnvVariable; do
      _lines="$(_yq_key="${_section}" yq e 'eval(env(_yq_key)) | to_entries | .[] | .key + "	" + (.value | tostring)' "${recipe}")" || exit 1
      while IFS=$'\t' read -r _key _value; do
        [ -n "${_key}" ] || continue
        eval export "${_key}"="${_value}"
      done <<< "${_lines}"
    done
    envsubst "${keys}" < "${recipe}"
  )
}

# The on-prem hub values after the FULL pipeline render (every guiEnv default, the given GUI
# overrides, every derivation), re-parsed with the yq expression $1.
onprem_hub_rendered() { # $1: yq expression, rest: KEY=VALUE guiEnv overrides
  local expr="$1" recipe
  shift
  recipe="$(recipe_with "${CP_RECIPE}" "$@")"
  render_recipe "${recipe}" | yq e '.helmCharts[] | select(.name == "tibco-cp-mcp-hub") | .values.content' - \
    | yq e "${expr}" -
}

# ============================================================================
# (a) On-prem install: the hub release receives the DB SSL mode and the CA names
# ============================================================================

@test "on-prem: the MCP Hub release receives db_ssl_mode from CP_MCP_HUB_DB_SSL_MODE, quoted" {
  # Quoted: unquoted, an empty value is YAML null, which helm treats as a deleted key and so
  # a silent disable, whereas "" reaches the chart and is refused there.
  quick hub_values '.global.external.db_ssl_mode'
  [ "$status" -eq 0 ]
  [ "$output" = '${CP_MCP_HUB_DB_SSL_MODE}' ]
  quick hub_values '.global.external.db_ssl_mode | tag'
  [ "$output" = "!!str" ]
  grep -qF 'db_ssl_mode: "${CP_MCP_HUB_DB_SSL_MODE}"' "${CP_RECIPE}"
}

@test "on-prem: the MCP Hub release gets its CA names from the hub-specific derived keys, as strings" {
  quick hub_values '.global.tibco.db_ssl_root_cert_secretname'
  [ "$output" = '${CP_MCP_HUB_DB_SSL_ROOT_CERT_SECRET_NAME}' ]
  quick hub_values '.global.tibco.db_ssl_root_cert_filename'
  [ "$output" = '${CP_MCP_HUB_DB_SSL_ROOT_CERT_FILENAME}' ]
  local key
  for key in db_ssl_root_cert_secretname db_ssl_root_cert_filename; do
    quick hub_values ".global.tibco.${key} | tag"
    [ "$output" = "!!str" ]
  done
  # tibco-cp-base keeps the CP's own names
  quick base_values '.global.tibco.db_ssl_root_cert_secretname'
  [ "$output" = '${CP_DB_SSL_ROOT_CERT_SECRET_NAME}' ]
}

@test "on-prem: every hub-derived key is declared after the CP keys it reads" {
  # Declared above one it reads, it reads "" there: an oracle verify-full CP would hand its
  # Hub an empty mode or CA name, and postgres would still get the literals, so only oracle
  # would break.
  local engine mode secret file hub hub_secret hub_file
  engine="$(env_index "${CP_RECIPE}" CP_DB_ENGINE)"
  mode="$(env_index "${CP_RECIPE}" CP_DB_SSL_MODE)"
  secret="$(env_index "${CP_RECIPE}" CP_DB_SSL_ROOT_CERT_SECRET_NAME)"
  file="$(env_index "${CP_RECIPE}" CP_DB_SSL_ROOT_CERT_FILENAME)"
  hub="$(env_index "${CP_RECIPE}" CP_MCP_HUB_DB_SSL_MODE)"
  hub_secret="$(env_index "${CP_RECIPE}" CP_MCP_HUB_DB_SSL_ROOT_CERT_SECRET_NAME)"
  hub_file="$(env_index "${CP_RECIPE}" CP_MCP_HUB_DB_SSL_ROOT_CERT_FILENAME)"
  local v
  for v in "$engine" "$mode" "$secret" "$file" "$hub" "$hub_secret" "$hub_file"; do
    [ -n "$v" ]
  done
  [ "$engine" -lt "$hub" ]
  [ "$mode" -lt "$hub" ]
  [ "$engine" -lt "$hub_secret" ]
  [ "$secret" -lt "$hub_secret" ]
  [ "$engine" -lt "$hub_file" ]
  [ "$file" -lt "$hub_file" ]
}

@test "on-prem: every variable the hub SSL keys and the guard use is in the envsubst scope" {
  local keys key
  keys="$(envsubst_keys "${CP_RECIPE}")"
  for key in CP_MCP_HUB_DB_SSL_MODE CP_MCP_HUB_DB_SSL_ROOT_CERT_SECRET_NAME \
    CP_MCP_HUB_DB_SSL_ROOT_CERT_FILENAME; do
    [[ " ${keys} " == *" \$${key} "* ]]
  done
}

@test "on-prem: the hub mode is the CP mode on oracle and disable on postgres" {
  [ "$(CP_DB_ENGINE=oracle CP_DB_SSL_MODE=verify-full eval_derived "${CP_RECIPE}" CP_MCP_HUB_DB_SSL_MODE)" = "verify-full" ]
  [ "$(CP_DB_ENGINE=oracle CP_DB_SSL_MODE=disable eval_derived "${CP_RECIPE}" CP_MCP_HUB_DB_SSL_MODE)" = "disable" ]
  # postgres keeps today's render, whatever the CP mode
  [ "$(CP_DB_ENGINE=postgres CP_DB_SSL_MODE=verify-full eval_derived "${CP_RECIPE}" CP_MCP_HUB_DB_SSL_MODE)" = "disable" ]
  [ "$(CP_DB_ENGINE=postgres CP_DB_SSL_MODE= eval_derived "${CP_RECIPE}" CP_MCP_HUB_DB_SSL_MODE)" = "disable" ]
  [ "$(CP_DB_ENGINE=postgres CP_DB_SSL_MODE=disable eval_derived "${CP_RECIPE}" CP_MCP_HUB_DB_SSL_MODE)" = "disable" ]
}

@test "on-prem: the hub CA names are the CP's on oracle and the chart defaults on postgres" {
  local ca=(CP_DB_SSL_ROOT_CERT_SECRET_NAME=my-ca CP_DB_SSL_ROOT_CERT_FILENAME=ca.pem)
  [ "$(derived_with "${CP_RECIPE}" CP_MCP_HUB_DB_SSL_ROOT_CERT_SECRET_NAME "${ca[@]}" CP_DB_ENGINE=oracle)" = "my-ca" ]
  [ "$(derived_with "${CP_RECIPE}" CP_MCP_HUB_DB_SSL_ROOT_CERT_FILENAME "${ca[@]}" CP_DB_ENGINE=oracle)" = "ca.pem" ]
  [ "$(derived_with "${CP_RECIPE}" CP_MCP_HUB_DB_SSL_ROOT_CERT_SECRET_NAME "${ca[@]}" CP_DB_ENGINE=postgres)" = "${HUB_DEFAULT_CA_SECRET}" ]
  [ "$(derived_with "${CP_RECIPE}" CP_MCP_HUB_DB_SSL_ROOT_CERT_FILENAME "${ca[@]}" CP_DB_ENGINE=postgres)" = "${HUB_DEFAULT_CA_FILE}" ]
  # and with the recipe's own CA defaults on oracle
  [ "$(derived_with "${CP_RECIPE}" CP_MCP_HUB_DB_SSL_ROOT_CERT_SECRET_NAME CP_DB_ENGINE=oracle \
    CP_DB_SSL_ROOT_CERT_SECRET_NAME=db-ssl-root-cert)" = "db-ssl-root-cert" ]
}

@test "on-prem: CP values that look like echo options (-n, -e) reach the hub unchanged" {
  local v
  for v in -n -e -E; do
    [ "$(derived_with "${CP_RECIPE}" CP_MCP_HUB_DB_SSL_ROOT_CERT_FILENAME CP_DB_ENGINE=oracle CP_DB_SSL_ROOT_CERT_FILENAME="${v}")" = "${v}" ]
    [ "$(derived_with "${CP_RECIPE}" CP_MCP_HUB_DB_SSL_ROOT_CERT_SECRET_NAME CP_DB_ENGINE=oracle CP_DB_SSL_ROOT_CERT_SECRET_NAME="${v}")" = "${v}" ]
    [ "$(derived_with "${CP_RECIPE}" CP_MCP_HUB_DB_SSL_MODE CP_DB_ENGINE=oracle CP_DB_SSL_MODE="${v}")" = "${v}" ]
  done
}

@test "on-prem: the former TLS opt-in key exists nowhere" {
  # GUI_CP_MCP_HUB_ALLOW_ORACLE_TLS and its derivation are gone: oracle + verify-full + Hub
  # is no longer refused, so there is nothing to opt into.
  local f
  for f in "${CP_RECIPE}" "${UPGRADE_CONFIG}" \
    "${PROJECT_ROOT}/charts/provisioner-config-local/config/pp-deploy-cp-core-on-prem.yaml" \
    "${CP_BODY}"; do
    quick grep -c 'ALLOW_ORACLE_TLS' "${f}"
    [ "$output" = "0" ]
  done
  quick yq e '.meta.guiEnv | has("GUI_CP_MCP_HUB_ALLOW_ORACLE_TLS")' "${CP_RECIPE}"
  [ "$output" = "false" ]
  quick yq e '.meta.globalEnvVariable | has("CP_MCP_HUB_ALLOW_ORACLE_TLS")' "${CP_RECIPE}"
  [ "$output" = "false" ]
}

@test "on-prem: an empty GUI SSL mode reaches the hub as disable on both engines" {
  # The CP mode itself defaults an empty GUI value to disable, so oracle never hands the Hub
  # an empty mode through the recipe.
  local mode
  mode="$(GUI_CP_DB_SSL_MODE= eval_derived "${CP_RECIPE}" CP_DB_SSL_MODE)"
  [ "$mode" = "disable" ]
  [ "$(CP_DB_ENGINE=oracle CP_DB_SSL_MODE="$mode" eval_derived "${CP_RECIPE}" CP_MCP_HUB_DB_SSL_MODE)" = "disable" ]
  [ "$(CP_DB_ENGINE=postgres CP_DB_SSL_MODE="$mode" eval_derived "${CP_RECIPE}" CP_MCP_HUB_DB_SSL_MODE)" = "disable" ]
}

@test "on-prem envsubst: the rendered hub values parse and every SSL value stays a STRING" {
  if ! command -v envsubst >/dev/null 2>&1; then
    skip "envsubst (gettext) not available"
  fi
  local mode
  for mode in verify-full disable; do
    quick rendered_hub '.global.external.db_ssl_mode' CP_MCP_HUB_DB_SSL_MODE="${mode}" \
      CP_MCP_HUB_DB_SSL_ROOT_CERT_SECRET_NAME=db-ssl-root-cert CP_MCP_HUB_DB_SSL_ROOT_CERT_FILENAME=db_ssl_root.cert
    [ "$status" -eq 0 ]
    [ "$output" = "${mode}" ]
    quick rendered_hub '[.global.external.db_ssl_mode, .global.tibco.db_ssl_root_cert_secretname, .global.tibco.db_ssl_root_cert_filename] | .[] | tag' \
      CP_MCP_HUB_DB_SSL_MODE="${mode}" \
      CP_MCP_HUB_DB_SSL_ROOT_CERT_SECRET_NAME=db-ssl-root-cert CP_MCP_HUB_DB_SSL_ROOT_CERT_FILENAME=db_ssl_root.cert
    [ "$status" -eq 0 ]
    [ "$output" = $'!!str\n!!str\n!!str' ]
  done
  quick rendered_hub '.global.tibco.db_ssl_root_cert_filename' CP_MCP_HUB_DB_SSL_MODE=verify-full \
    CP_MCP_HUB_DB_SSL_ROOT_CERT_SECRET_NAME=my-ca CP_MCP_HUB_DB_SSL_ROOT_CERT_FILENAME=ca.pem
  [ "$output" = "ca.pem" ]
  # An empty mode stays the empty STRING, which the chart refuses, never null (a silent disable).
  quick rendered_hub '.global.external.db_ssl_mode | tag' CP_MCP_HUB_DB_SSL_MODE=
  [ "$status" -eq 0 ]
  [ "$output" = "!!str" ]
}

@test "on-prem full render: a postgres Hub gets disable and the CHART DEFAULT CA names, even with custom CP CA names" {
  if ! command -v envsubst >/dev/null 2>&1; then
    skip "envsubst (gettext) not available"
  fi
  local want="disable ${HUB_DEFAULT_CA_SECRET} ${HUB_DEFAULT_CA_FILE}"
  local q='[.global.external.db_ssl_mode, .global.tibco.db_ssl_root_cert_secretname, .global.tibco.db_ssl_root_cert_filename] | join(" ")'
  # recipe defaults
  quick onprem_hub_rendered "$q"
  [ "$status" -eq 0 ]
  [ "$output" = "$want" ]
  # a postgres verify-full CP with its own CA: the Hub still renders exactly as before
  quick onprem_hub_rendered "$q" GUI_CP_DB_ENGINE=postgres GUI_CP_DB_SSL_MODE=verify-full \
    GUI_CP_DB_SSL_ROOT_CERT_SECRET_NAME=my-ca GUI_CP_DB_SSL_ROOT_CERT_FILENAME=ca.pem
  [ "$status" -eq 0 ]
  [ "$output" = "$want" ]
  # oracle verify-full: the CP's mode and CA
  quick onprem_hub_rendered "$q" GUI_CP_DB_ENGINE=oracle GUI_CP_DB_SSL_MODE=verify-full \
    GUI_CP_DB_SSL_ROOT_CERT_SECRET_NAME=my-ca GUI_CP_DB_SSL_ROOT_CERT_FILENAME=ca.pem
  [ "$status" -eq 0 ]
  [ "$output" = "verify-full my-ca ca.pem" ]
}

@test "on-prem: the hub block still carries no manageDbSchema, and ai-agent keeps its fixed disable" {
  quick hub_values '.global.tibco | has("manageDbSchema")'
  [ "$output" = "false" ]
  quick yq e '.helmCharts[] | select(.name == "tibco-cp-ai-agent") | .values.content' "${CP_RECIPE}"
  [ "$status" -eq 0 ]
  quick yq e '.global.external.db_ssl_mode' - <<< "$output"
  [ "$output" = "disable" ]
}

# ============================================================================
# (b) On-prem preTask: the MCP Hub SSL rows not covered by test_db_engine_guard.bats
# ============================================================================

@test "CP guard: an oracle CP SSL mode other than disable / verify-full is REFUSED with the Hub on" {
  local mode
  for mode in require verify-ca Verify-Full ""; do
    quick run_cp_guard CP_DB_ENGINE=oracle CP_DB_SSL_MODE="${mode}" CP_INSTALL_PLATFORM_MCP_HUB=true
    [ "$status" -eq 1 ]
    [[ "$output" == *"ERROR: MCP Hub on oracle needs CP DB SSL mode disable or verify-full"* ]]
  done
  # with the Hub off this check does not apply (tibco-cp-base refuses it at render time)
  quick run_cp_guard CP_DB_ENGINE=oracle CP_DB_SSL_MODE=require CP_INSTALL_PLATFORM_MCP_HUB=false
  [ "$status" -eq 0 ]
}

@test "CP guard: oracle + disable + MCP Hub passes without a Hub message" {
  quick run_cp_guard CP_DB_ENGINE=oracle CP_DB_SSL_MODE=disable CP_INSTALL_PLATFORM_MCP_HUB=true
  [ "$status" -eq 0 ]
  [[ "$output" != *"MCP Hub"* ]]
}

@test "CP guard envsubst: the rendered body PASSES oracle + verify-full + Hub with the NOTE" {
  if ! command -v envsubst >/dev/null 2>&1; then
    skip "envsubst (gettext) not available"
  fi
  local rendered
  rendered="$(tmp_file cp-guard.rendered .sh)"
  env -i PATH="${PATH}" CP_DB_ENGINE=oracle CP_MANAGE_DB_SCHEMA=false CP_ORACLE_VERSION=19c \
    CP_ORACLE_DB_NAME=ORCLPDB1 CP_INSTALL_TIBCO_CP_BASE=false \
    CP_DB_SSL_MODE=verify-full CP_INSTALL_PLATFORM_MCP_HUB=true \
    envsubst "$(envsubst_keys "${CP_RECIPE}")" < "${CP_BODY}" > "${rendered}"
  quick grep -nE '\$\{CP_DB_SSL_MODE\}|\$\{CP_INSTALL_PLATFORM_MCP_HUB\}' "${rendered}"
  [ "$status" -eq 1 ]
  quick bash "${rendered}"
  [ "$status" -eq 0 ]
  [[ "$output" == *"NOTE: MCP Hub on oracle with CP DB SSL mode verify-full"* ]]
  [[ "$output" == *"GUI_CP_PLATFORM_MCP_HUB_VERSION"* ]]
  [[ "$output" == *"db-ssl-root-cert"* ]]
  [[ "$output" != *"ERROR"* ]]
  # and a mode the Hub's Oracle arm does not take is still refused, rendered
  rendered="$(tmp_file cp-guard.rendered .sh)"
  env -i PATH="${PATH}" CP_DB_ENGINE=oracle CP_MANAGE_DB_SCHEMA=false CP_ORACLE_VERSION=19c \
    CP_ORACLE_DB_NAME=ORCLPDB1 CP_INSTALL_TIBCO_CP_BASE=false \
    CP_DB_SSL_MODE=require CP_INSTALL_PLATFORM_MCP_HUB=true \
    envsubst "$(envsubst_keys "${CP_RECIPE}")" < "${CP_BODY}" > "${rendered}"
  quick bash "${rendered}"
  [ "$status" -eq 1 ]
  [[ "$output" == *"ERROR: MCP Hub on oracle needs CP DB SSL mode disable or verify-full"* ]]
}

# ============================================================================
# (c) Upgrade: the hub's DB SSL mode changes only on an explicit, valid request
# ============================================================================

@test "upgrade: the whole recipe parses with yq the way common::export_variables reads it" {
  quick yq e '.' "${UPGRADE_RECIPE}"
  [ "$status" -eq 0 ]
  # export_variables: yq4 -o=j -I=0 'eval(env(_yq_key)) | to_entries | .[]'
  local section
  for section in .meta.guiEnv .meta.globalEnvVariable; do
    quick env _yq_key="${section}" yq -o=j -I=0 'eval(env(_yq_key)) | to_entries | .[]' "${UPGRADE_RECIPE}"
    [ "$status" -eq 0 ]
    [ -n "$output" ]
  done
  # and the full export runs, including the new derivation
  quick pipeline_env "${UPGRADE_RECIPE}" CP_MCP_HUB_UPGRADE_HELM_FLAGS
  [ "$status" -eq 0 ]
}

@test "upgrade: the three hub SSL inputs are hidden guiEnv keys that default to EMPTY" {
  # Empty means keep the Hub's installed value. Any non-empty default would be pushed onto
  # every upgraded Hub, over the value its install set.
  local key
  for key in GUI_CP_MCP_HUB_DB_SSL_MODE GUI_CP_DB_SSL_ROOT_CERT_SECRET_NAME GUI_CP_DB_SSL_ROOT_CERT_FILENAME; do
    quick env KEY="${key}" yq e '.meta.guiEnv[strenv(KEY)]' "${UPGRADE_RECIPE}"
    [ "$status" -eq 0 ]
    [ "$output" = "" ]
    quick env KEY="${key}" yq e '.meta.guiEnv[strenv(KEY)] | tag' "${UPGRADE_RECIPE}"
    [ "$output" = "!!str" ]
    # hidden: no GUI option references it
    quick env REF="meta.guiEnv.${key}" yq e '[.options[] | select(.reference == strenv(REF))] | length' "${UPGRADE_CONFIG}"
    [ "$output" = "0" ]
  done
}

@test "upgrade: there is ONE hub entry, keepPrevious, with today's dummy content and the opt-in flags" {
  quick yq e "[.helmCharts[] | select(.name == \"${HUB_CHART}\")] | length" "${UPGRADE_RECIPE}"
  [ "$output" = "1" ]
  quick yq e ".helmCharts[] | select(.name == \"${HUB_CHART}\") | .values.keepPrevious" "${UPGRADE_RECIPE}"
  [ "$output" = "true" ]
  quick yq e ".helmCharts[] | select(.name == \"${HUB_CHART}\") | .values.content" "${UPGRADE_RECIPE}"
  [ "$output" = 'dummy: "dummy"' ]
  quick yq e ".helmCharts[] | select(.name == \"${HUB_CHART}\") | .condition" "${UPGRADE_RECIPE}"
  [ "$output" = '${CP_UPGRADE_PLATFORM_MCP_HUB}' ]
  quick yq e ".helmCharts[] | select(.name == \"${HUB_CHART}\") | .flags.extra" "${UPGRADE_RECIPE}"
  [ "$output" = '${CP_MCP_HUB_UPGRADE_HELM_FLAGS}' ]
  quick yq e ".helmCharts[] | select(.name == \"${HUB_CHART}\") | .flags.extra | tag" "${UPGRADE_RECIPE}"
  [ "$output" = "!!str" ]
  quick grep -n 'manageDbSchema' "${UPGRADE_RECIPE}"
  [ "$status" -eq 1 ]
}

@test "upgrade: the derived keys are in the envsubst scope, and the flags follow the inputs they read" {
  local keys key
  keys="$(envsubst_keys "${UPGRADE_RECIPE}")"
  for key in CP_MCP_HUB_UPGRADE_HELM_FLAGS CP_MCP_HUB_DB_SSL_MODE CP_MCP_HUB_DB_SSL_ROOT_CERT_SECRET_NAME \
    CP_MCP_HUB_DB_SSL_ROOT_CERT_FILENAME CP_UPGRADE_PLATFORM_MCP_HUB; do
    [[ " ${keys} " == *" \$${key} "* ]]
  done
  local flags
  flags="$(env_index "${UPGRADE_RECIPE}" CP_MCP_HUB_UPGRADE_HELM_FLAGS)"
  for key in CP_MCP_HUB_DB_SSL_MODE CP_MCP_HUB_DB_SSL_ROOT_CERT_SECRET_NAME CP_MCP_HUB_DB_SSL_ROOT_CERT_FILENAME; do
    [ "$(env_index "${UPGRADE_RECIPE}" "${key}")" -lt "${flags}" ]
  done
}

@test "upgrade flags: unset emits NOTHING" {
  quick pipeline_env "${UPGRADE_RECIPE}" CP_MCP_HUB_UPGRADE_HELM_FLAGS
  [ "$status" -eq 0 ]
  [ "$output" = "" ]
}

@test "upgrade flags: disable / verify-full send the mode ALONE, so the installed CA names are kept" {
  quick upgrade_flags disable
  [ "$status" -eq 0 ]
  [ "$output" = "--set-string global.external.db_ssl_mode=disable" ]
  quick upgrade_flags verify-full
  [ "$output" = "--set-string global.external.db_ssl_mode=verify-full" ]
}

@test "upgrade flags: explicit CA names are sent with the mode, each on its own" {
  quick upgrade_flags verify-full GUI_CP_DB_SSL_ROOT_CERT_SECRET_NAME=my-ca GUI_CP_DB_SSL_ROOT_CERT_FILENAME=ca.pem
  [ "$output" = "--set-string global.external.db_ssl_mode=verify-full,global.tibco.db_ssl_root_cert_secretname=my-ca,global.tibco.db_ssl_root_cert_filename=ca.pem" ]
  quick upgrade_flags verify-full GUI_CP_DB_SSL_ROOT_CERT_SECRET_NAME=my-ca
  [ "$output" = "--set-string global.external.db_ssl_mode=verify-full,global.tibco.db_ssl_root_cert_secretname=my-ca" ]
  quick upgrade_flags disable GUI_CP_DB_SSL_ROOT_CERT_FILENAME=ca.pem
  [ "$output" = "--set-string global.external.db_ssl_mode=disable,global.tibco.db_ssl_root_cert_filename=ca.pem" ]
  # CA names without a mode change nothing
  quick upgrade_flags "" GUI_CP_DB_SSL_ROOT_CERT_SECRET_NAME=my-ca GUI_CP_DB_SSL_ROOT_CERT_FILENAME=ca.pem
  [ "$output" = "" ]
}

@test "upgrade flags: an invalid mode emits NOTHING" {
  # Through the full export mirror, for values the guiEnv export passes through intact.
  local mode
  for mode in require verify-ca Verify-Full VERIFY-FULL "verify-full,global.x=y"; do
    quick upgrade_flags "${mode}"
    [ "$status" -eq 0 ]
    [ "$output" = "" ]
  done
  # Straight on the derivation for values the guiEnv export itself would mangle (spaces,
  # ';'): the worst case is one that survived the export intact.
  for mode in " verify-full" "verify-full " "disable --post-renderer=x" "verify-full;id" 'verify-full$(id)'; do
    quick derived_with "${UPGRADE_RECIPE}" CP_MCP_HUB_UPGRADE_HELM_FLAGS CP_MCP_HUB_DB_SSL_MODE="${mode}" \
      CP_MCP_HUB_DB_SSL_ROOT_CERT_SECRET_NAME=my-ca
    [ "$status" -eq 0 ]
    [ "$output" = "" ]
  done
}

@test "upgrade flags: a CA name outside [A-Za-z0-9._-] never reaches the flags" {
  # Straight on the derivation, with the values already in the environment: that is the
  # worst case, a value that survived the guiEnv export intact.
  local name
  for name in 'a,b' 'a;b' 'a b' 'a"b' "a'b" 'a$(id)b' 'a`id`b' 'a=b' 'a/b'; do
    quick derived_with "${UPGRADE_RECIPE}" CP_MCP_HUB_UPGRADE_HELM_FLAGS CP_MCP_HUB_DB_SSL_MODE=verify-full \
      CP_MCP_HUB_DB_SSL_ROOT_CERT_SECRET_NAME="${name}" CP_MCP_HUB_DB_SSL_ROOT_CERT_FILENAME="${name}"
    [ "$status" -eq 0 ]
    [ "$output" = "--set-string global.external.db_ssl_mode=verify-full" ]
  done
}

@test "upgrade preTask: validate-mcp-hub-db-ssl is the first preTask, unconditional, fails the run" {
  quick yq e '.preTasks[0].name' "${UPGRADE_RECIPE}"
  [ "$output" = "${UPGRADE_TASK}" ]
  quick yq e '.preTasks[0].condition' "${UPGRADE_RECIPE}"
  [ "$output" = "null" ]
  quick yq e '.preTasks[0].script.ignoreErrors' "${UPGRADE_RECIPE}"
  [ "$output" = "false" ]
  quick yq e '.preTasks[0].script.fileName' "${UPGRADE_RECIPE}"
  [ "$output" = "script.sh" ]
  [ -s "${UP_BODY}" ]
  quick bash -n "${UP_BODY}"
  [ "$status" -eq 0 ]
  # an invalid mode, an invalid CA Secret name, an invalid CA file name
  quick grep -c 'exit 1' "${UP_BODY}"
  [ "$output" = "3" ]
}

@test "upgrade preTask: the body holds NO reference envsubst substitutes, its inputs come from printenv" {
  # A ${KEY} or $KEY of a declared key would be replaced by the raw value before the script
  # runs, so a quote or $( ) in it would become script text.
  local keys key alt
  keys="$(envsubst_keys "${UPGRADE_RECIPE}")"
  alt="$(echo ${keys} | tr -d '$' | tr ' ' '|')"
  [ -n "${alt}" ]
  quick grep -nE "[\$][{]?(${alt})([^A-Za-z0-9_]|\$)" "${UP_BODY}"
  [ "$status" -eq 1 ] || { echo "substitutable reference: ${output}" >&2; return 1; }
  # The four inputs are globalEnvVariable keys, so the runner exports them to the task, and
  # the body reads each with printenv.
  for key in CP_MCP_HUB_DB_SSL_MODE CP_MCP_HUB_DB_SSL_ROOT_CERT_SECRET_NAME \
    CP_MCP_HUB_DB_SSL_ROOT_CERT_FILENAME CP_UPGRADE_PLATFORM_MCP_HUB; do
    [[ " ${keys} " == *" \$${key} "* ]]
    grep -qF "\"\$(printenv ${key})\"" "${UP_BODY}"
  done
}

@test "upgrade preTask: empty, disable and verify-full pass; verify-full notes what an Oracle Hub needs" {
  quick run_up_guard
  [ "$status" -eq 0 ]
  [ -z "$output" ]
  # A set mode notes that it overrides the installed one, on postgres too (TLS on or off).
  quick run_up_guard CP_MCP_HUB_DB_SSL_MODE=disable
  [ "$status" -eq 0 ]
  [[ "$output" == *"NOTE: GUI_CP_MCP_HUB_DB_SSL_MODE=disable overrides the MCP Hub's installed DB SSL"* ]]
  [[ "$output" == *"On a postgres Hub it switches TLS too: disable"* ]]
  [[ "$output" == *"downgrades a verify-full Hub to a plaintext connection"* ]]
  [[ "$output" != *"WARNING"* ]]
  [[ "$output" != *"ERROR"* ]]
  quick run_up_guard CP_MCP_HUB_DB_SSL_MODE=verify-full CP_MCP_HUB_DB_SSL_ROOT_CERT_SECRET_NAME=my-ca \
    CP_MCP_HUB_DB_SSL_ROOT_CERT_FILENAME=ca.pem
  [ "$status" -eq 0 ]
  [[ "$output" == *"NOTE: GUI_CP_MCP_HUB_DB_SSL_MODE=verify-full overrides"* ]]
  [[ "$output" == *"NOTE: MCP Hub DB SSL mode verify-full. If the Hub runs on Oracle"* ]]
  [[ "$output" == *"GUI_CP_PLATFORM_MCP_HUB_VERSION"* ]]
  [[ "$output" == *"db-ssl-root-cert"* ]]
  [[ "$output" == *"On a postgres Hub verify-full is a valid TLS setting"* ]]
  # a note, not a failure prediction
  [[ "$output" != *"WARNING"* ]]
  [[ "$output" != *"ERROR"* ]]
  [[ "$output" != *"exit 5"* ]]
  # the Oracle requirements are stated only after the Oracle qualifier
  local before_oracle="${output%%If the Hub runs on Oracle*}"
  [[ "$before_oracle" != *"GUI_CP_PLATFORM_MCP_HUB_VERSION"* ]]
  # disable says nothing about Oracle TLS
  quick run_up_guard CP_MCP_HUB_DB_SSL_MODE=disable
  [[ "$output" != *"If the Hub runs on Oracle"* ]]
}

@test "upgrade preTask: an invalid mode is REFUSED" {
  local mode
  for mode in require verify-ca Verify-Full " " "verify-full,global.x=y"; do
    quick run_up_guard CP_MCP_HUB_DB_SSL_MODE="${mode}"
    [ "$status" -eq 1 ]
    [[ "$output" == *"ERROR: GUI_CP_MCP_HUB_DB_SSL_MODE must be empty, disable or verify-full"* ]]
  done
}

@test "upgrade preTask: a CA name with a comma, space, quote or shell metacharacter is REFUSED" {
  local name
  for name in 'a,b' 'a;b' 'a b' 'a"b' "a'b" 'a$(id)b' 'a`id`b' 'a=b' 'a/b'; do
    quick run_up_guard CP_MCP_HUB_DB_SSL_MODE=verify-full CP_MCP_HUB_DB_SSL_ROOT_CERT_SECRET_NAME="${name}"
    [ "$status" -eq 1 ]
    [[ "$output" == *"ERROR: GUI_CP_DB_SSL_ROOT_CERT_SECRET_NAME"* ]]
    quick run_up_guard CP_MCP_HUB_DB_SSL_MODE=disable CP_MCP_HUB_DB_SSL_ROOT_CERT_FILENAME="${name}"
    [ "$status" -eq 1 ]
    [[ "$output" == *"ERROR: GUI_CP_DB_SSL_ROOT_CERT_FILENAME"* ]]
  done
  # also when the mode is empty: a bad value is refused, not just ignored
  quick run_up_guard CP_MCP_HUB_DB_SSL_ROOT_CERT_SECRET_NAME='a,b'
  [ "$status" -eq 1 ]
}

@test "upgrade preTask envsubst: the rendered body refuses 'a,b' and 'a;b' as the pipeline runs it" {
  if ! command -v envsubst >/dev/null 2>&1; then
    skip "envsubst (gettext) not available"
  fi
  local name
  for name in 'a,b' 'a;b'; do
    quick run_up_guard_rendered CP_MCP_HUB_DB_SSL_MODE=verify-full CP_MCP_HUB_DB_SSL_ROOT_CERT_SECRET_NAME="${name}"
    [ "$status" -eq 1 ]
    [[ "$output" == *"ERROR: GUI_CP_DB_SSL_ROOT_CERT_SECRET_NAME"* ]]
  done
  quick run_up_guard_rendered CP_MCP_HUB_DB_SSL_MODE=verify-full CP_MCP_HUB_DB_SSL_ROOT_CERT_SECRET_NAME=my-ca
  [ "$status" -eq 0 ]
  quick run_up_guard_rendered CP_MCP_HUB_DB_SSL_MODE=Verify-Full
  [ "$status" -eq 1 ]
}

@test "upgrade preTask envsubst: quotes and \$( ) in the inputs never run, the rendered body refuses them" {
  # The pipeline envsubst's the body before running it. Read with printenv, no input value is
  # pasted into the script, so none of these can execute; each is refused as a bad value.
  if ! command -v envsubst >/dev/null 2>&1; then
    skip "envsubst (gettext) not available"
  fi
  local work="${BATS_TEST_TMPDIR}/work" name mode
  mkdir -p "${work}"
  in_work() { (cd "${work}" && "$@"); }
  for name in 'a$(touch MARKER)b' 'a"b' 'a`touch MARKER`b' "a'b"; do
    quick in_work run_up_guard_rendered \
      CP_MCP_HUB_DB_SSL_MODE=verify-full CP_MCP_HUB_DB_SSL_ROOT_CERT_SECRET_NAME="${name}"
    [ "$status" -eq 1 ]
    [[ "$output" == *"ERROR: GUI_CP_DB_SSL_ROOT_CERT_SECRET_NAME"* ]]
    [[ "$output" == *"got: ${name}"* ]]
    quick in_work run_up_guard_rendered \
      CP_MCP_HUB_DB_SSL_MODE=disable CP_MCP_HUB_DB_SSL_ROOT_CERT_FILENAME="${name}"
    [ "$status" -eq 1 ]
    [[ "$output" == *"ERROR: GUI_CP_DB_SSL_ROOT_CERT_FILENAME"* ]]
    [[ "$output" == *"got: ${name}"* ]]
  done
  for mode in 'x"; touch MARKER; "' 'x$(touch MARKER)' 'verify-full"; touch MARKER; "'; do
    quick in_work run_up_guard_rendered CP_MCP_HUB_DB_SSL_MODE="${mode}"
    [ "$status" -eq 1 ]
    [[ "$output" == *"ERROR: GUI_CP_MCP_HUB_DB_SSL_MODE must be empty, disable or verify-full"* ]]
    [[ "$output" == *"got: ${mode}"* ]]
  done
  [ ! -e "${work}/MARKER" ]
  quick find "${BATS_TEST_TMPDIR}" -name MARKER
  [ -z "$output" ]
}

@test "upgrade preTask: notes a mode with the hub upgrade off, and CA names without a mode" {
  # Off is anything but exactly "true": the hub entry's condition, which the runner compares
  # with == "true", skips the Hub on True or TRUE too.
  local hub
  for hub in false True TRUE ""; do
    quick run_up_guard CP_MCP_HUB_DB_SSL_MODE=disable CP_UPGRADE_PLATFORM_MCP_HUB="${hub}"
    [ "$status" -eq 0 ]
    [[ "$output" == *"NOTE: GUI_CP_MCP_HUB_DB_SSL_MODE is set, but tibco-cp-mcp-hub is not upgraded"* ]]
  done
  quick run_up_guard CP_MCP_HUB_DB_SSL_MODE=disable CP_UPGRADE_PLATFORM_MCP_HUB=true
  [ "$status" -eq 0 ]
  [[ "$output" != *"is not upgraded"* ]]
  quick run_up_guard CP_MCP_HUB_DB_SSL_ROOT_CERT_SECRET_NAME=my-ca
  [ "$status" -eq 0 ]
  [[ "$output" == *"NOTE: the MCP Hub CA names are applied only together with"* ]]
}

@test "upgrade envsubst: the rendered recipe parses, and the hub entry carries exactly the requested flags" {
  if ! command -v envsubst >/dev/null 2>&1; then
    skip "envsubst (gettext) not available"
  fi
  local rendered
  rendered="$(tmp_file upgrade.rendered .yaml)"

  # Unset, hub upgrade selected: the entry runs with an EMPTY extra, which the runner skips
  # (common::yq4-get returns "" and process_chart_flags only appends a non-empty value).
  render_recipe "$(upgrade_recipe_with "" GUI_CP_UPGRADE_PLATFORM_MCP_HUB=true)" > "${rendered}"
  quick yq e ".helmCharts[] | select(.name == \"${HUB_CHART}\") | .condition" "${rendered}"
  [ "$status" -eq 0 ]
  [ "$output" = "true" ]
  quick yq e ".helmCharts[] | select(.name == \"${HUB_CHART}\") | .flags.extra | tag" "${rendered}"
  [ "$output" = "!!str" ]
  quick yq e ".helmCharts[] | select(.name == \"${HUB_CHART}\") | .flags.extra" "${rendered}"
  [ "$output" = "" ]
  quick yq e ".helmCharts[] | select(.name == \"${HUB_CHART}\") | .values.content" "${rendered}"
  [ "$output" = 'dummy: "dummy"' ]

  # Set: the flags survive envsubst intact.
  render_recipe "$(upgrade_recipe_with verify-full GUI_CP_UPGRADE_PLATFORM_MCP_HUB=true \
    GUI_CP_DB_SSL_ROOT_CERT_SECRET_NAME=my-ca)" > "${rendered}"
  quick yq e ".helmCharts[] | select(.name == \"${HUB_CHART}\") | .flags.extra" "${rendered}"
  [ "$status" -eq 0 ]
  [ "$output" = "--set-string global.external.db_ssl_mode=verify-full,global.tibco.db_ssl_root_cert_secretname=my-ca" ]
  # No placeholder is left behind anywhere in the hub entry or the preTask.
  quick yq e ".helmCharts[] | select(.name == \"${HUB_CHART}\")" "${rendered}"
  [[ "$output" != *'${'* ]]
  # The preTask body comes through envsubst unchanged: it holds no input value, only printenv.
  quick yq e '.preTasks[0].script.content' "${rendered}"
  [ "$output" = "$(cat "${UP_BODY}")" ]
  [[ "$output" == *'_mode="$(printenv CP_MCP_HUB_DB_SSL_MODE)"'* ]]
  [[ "$output" != *'my-ca'* ]]
}

@test "upgrade helm: unset keeps everything installed, a mode alone keeps the CA names, explicit names override" {
  # What helm actually does with the runner's command line: the inherited values file
  # (keepPrevious), then the recipe content, then flags.extra last.
  if ! command -v helm >/dev/null 2>&1; then
    skip "helm not available"
  fi
  local chart="${BATS_TEST_TMPDIR}/hubchart" flags
  mkdir -p "${chart}/templates"
  printf 'apiVersion: v2\nname: hubchart\nversion: 0.1.0\n' > "${chart}/Chart.yaml"
  cat > "${chart}/templates/cm.yaml" <<'EOF'
apiVersion: v1
kind: ConfigMap
metadata:
  name: probe
data:
  mode: {{ .Values.global.external.db_ssl_mode | quote }}
  modeKind: {{ kindOf .Values.global.external.db_ssl_mode | quote }}
  secret: {{ .Values.global.tibco.db_ssl_root_cert_secretname | quote }}
  file: {{ .Values.global.tibco.db_ssl_root_cert_filename | quote }}
  engine: {{ .Values.global.external.db_type | quote }}
EOF
  cat > "${BATS_TEST_TMPDIR}/values-current.yaml" <<'EOF'
global:
  external:
    db_type: oracle
    db_ssl_mode: verify-full
  tibco:
    db_ssl_root_cert_secretname: installed-ca
    db_ssl_root_cert_filename: installed.cert
EOF
  printf 'dummy: "dummy"\n' > "${BATS_TEST_TMPDIR}/values-recipe.yaml"
  probe() {
    bash -c "cd '${BATS_TEST_TMPDIR}' && eval \"helm template x '${chart}' --values values-current.yaml --values values-recipe.yaml $1\" | yq e '.data | to_entries | .[] | .key + \"=\" + .value' -"
  }

  # Unset: the inherited values win.
  flags="$(pipeline_env "${UPGRADE_RECIPE}" CP_MCP_HUB_UPGRADE_HELM_FLAGS)"
  quick probe "${flags}"
  [ "$status" -eq 0 ]
  [[ "$output" == *'mode=verify-full'* ]]
  [[ "$output" == *'secret=installed-ca'* ]]
  [[ "$output" == *'file=installed.cert'* ]]
  [[ "$output" == *'engine=oracle'* ]]

  # Mode alone: overrides the inherited verify-full, as a string; the installed CA is kept.
  flags="$(upgrade_flags disable)"
  quick probe "${flags}"
  [ "$status" -eq 0 ]
  [[ "$output" == *'mode=disable'* ]]
  [[ "$output" == *'modeKind=string'* ]]
  [[ "$output" == *'secret=installed-ca'* ]]
  [[ "$output" == *'file=installed.cert'* ]]
  [[ "$output" == *'engine=oracle'* ]]

  # Explicit CA names override the installed ones.
  flags="$(upgrade_flags verify-full GUI_CP_DB_SSL_ROOT_CERT_SECRET_NAME=my-ca GUI_CP_DB_SSL_ROOT_CERT_FILENAME=ca.pem)"
  quick probe "${flags}"
  [ "$status" -eq 0 ]
  [[ "$output" == *'mode=verify-full'* ]]
  [[ "$output" == *'secret=my-ca'* ]]
  [[ "$output" == *'file=ca.pem'* ]]
}
