#!/usr/bin/env bats
#
# Regression tests for the MCP Hub test tooling in the on-prem base recipes (PCP-25073):
# the test console (release test-console) and the Agent Orchestrator (release
# agent-orchestrator), both installed by generic-chart entries behind opt-in flags. Since
# PCP-28389 each has its own flag; the AO flag falls back to the test tools flag when unset.
#
# What these guard, each of which fails silently at runtime rather than at install time:
#   - the flags default to off, so a default install is unchanged, and an unset AO flag keeps
#     the old "test tools on => AO on" behaviour;
#   - both base recipes carry the SAME two entries (they are maintained as copies);
#   - every ${TP_*} token the entries use is declared under .meta.globalEnvVariable — the
#     runner's envsubst is scoped to those keys, so an undeclared token ships as a literal;
#   - Ingress / HTTPRoute backends name the Service generic-chart actually creates
#     (<release>-generic-chart) — a wrong name renders fine and 502s on first use;
#   - the PVC keeps storageClassName: null — "" disables dynamic provisioning (Pending forever);
#   - the preDeploy hooks label the namespace, create the pull secret for the image's own
#     registry, and switch an existing Deployment to strategy Recreate before helm upgrades it
#     (generic-chart renders no strategy, and RollingUpdate would run two writers on one volume).
#
# Interpreter-free like test_db_engine_guard.bats: bats + yq + envsubst, no helm.
#

bats_require_minimum_version 1.5.0

export PROJECT_ROOT="$(cd "$(dirname "${BATS_TEST_DIRNAME}")/../.." && pwd)"
RECIPES="${PROJECT_ROOT}/charts/provisioner-config-local/recipes"
CONFIG_DIR="${PROJECT_ROOT}/charts/provisioner-config-local/config"
BASE_RECIPE="${RECIPES}/tp-base-on-prem.yaml"
BASE_HTTPS_RECIPE="${RECIPES}/tp-base-on-prem-https.yaml"
FLAG='${TP_MCP_TEST_TOOLS_INSTALL}'
AO_FLAG='${TP_AGENT_ORCHESTRATOR_INSTALL}'

# The two test tooling entries of one recipe, as a JSON array (console first, then AO).
entries() {
  yq -o=json -I=0 '[.helmCharts[] | select(.releaseName == "test-console" or .releaseName == "agent-orchestrator")]' "$1"
}

# Expand the AO flag's globalEnvVariable mapping the way common::export_variables does
# (eval export KEY=VALUE), in a clean env holding only the given GUI_* assignments.
ao_flag_value() {
  local recipe="$1"; shift
  local mapping
  mapping="$(yq '.meta.globalEnvVariable.TP_AGENT_ORCHESTRATOR_INSTALL' "${recipe}")"
  env -i PATH="${PATH}" "$@" bash -c 'eval export TP_AGENT_ORCHESTRATOR_INSTALL="$1"; printf "%s" "${TP_AGENT_ORCHESTRATOR_INSTALL}"' _ "${mapping}"
}

# One entry by release name.
entry() {
  REL="$2" yq -o=json -I=0 '.helmCharts[] | select(.releaseName == strenv(REL))' "$1"
}

# The parsed values.content of one entry.
values_of() {
  REL="$2" yq '.helmCharts[] | select(.releaseName == strenv(REL)) | .values.content' "$1"
}

hook_of() {
  REL="$2" yq '.helmCharts[] | select(.releaseName == strenv(REL)) | .hooks.preDeploy.content' "$1"
}

# Mirror of common::replace_env_variables: envsubst SCOPED to the declared globalEnv keys.
envsubst_keys() {
  yq e '.meta.globalEnvVariable | keys | .[] | " $" + .' "$1" | tr '\n' ' '
}

# Render a hook the way the runner does, then run it against a logging kubectl stub.
# KUBECTL_HAS_DEPLOY=1 makes `kubectl get deployment` succeed (an incumbent exists).
run_hook() {
  local recipe="$1" rel="$2"
  mkdir -p "${BATS_TEST_TMPDIR}/bin"
  cat > "${BATS_TEST_TMPDIR}/bin/kubectl" <<'STUB'
#!/usr/bin/env bash
echo "kubectl $*" >> "${KUBECTL_LOG}"
# One <arg> per argument, so a test can tell a value that stayed one argument from one that was split.
printf '<%s>' "$@" >> "${KUBECTL_ARGV_LOG}"; echo >> "${KUBECTL_ARGV_LOG}"
# A --patch-file is recorded with its content (PCP-28985), so a test can see what reached the cluster.
_prev=""
for _a in "$@"; do
  # ...and its mode, so a test can tell the token never sat in a world-readable file.
  [ "${_prev}" = "--patch-file" ] && { echo "${_a}" >> "${KUBECTL_PATCH_FILES}"; cat "${_a}" >> "${KUBECTL_PATCH_LOG}"; stat -c %a "${_a}" >> "${KUBECTL_PATCH_MODES}"; }
  _prev="${_a}"
done
[ "$1 $2 $3" = "patch secret tp-cp-web-tests-credentials" ] && exit "${KUBECTL_QA_PATCH_RC:-0}"
case "$1 $2" in
  "get ns") exit 1 ;;
  # --ignore-not-found: absent prints nothing and exits 0; an API error exits non-zero.
  "get deployment")
    [ -n "${KUBECTL_GET_DEPLOY_RC:-}" ] && exit "${KUBECTL_GET_DEPLOY_RC}"
    [ "${KUBECTL_HAS_DEPLOY:-0}" = "1" ] && echo "deployment.apps/$3"
    exit 0 ;;
  # The console's tag-mode label and image (PCP-25483): "<label> <image>".
  "get deployment.apps/"*) echo "${KUBECTL_DEPLOY_STATE:-}" ;;
  "label namespace") exit "${KUBECTL_LABEL_RC:-0}" ;;
  "get secret")
    case "$3" in
      tp-mcp-hub-e2e-credentials)
        [ "${KUBECTL_HAS_CREDS:-0}" = "1" ] || exit 0
        # The OpenAI key lookup (PCP-26865) answers with the Secret's base64 value, empty when it has none.
        case "$*" in
          *"{.data.OPENAI_API_KEY}"*) printf '%s' "${KUBECTL_CREDS_OPENAI_B64:-}" ;;
          # The retained CP login the o11y Secret reuses: base64, empty when none was set.
          *"{.data.CP_EMAIL}"*) printf '%s' "${KUBECTL_CREDS_EMAIL_B64:-}" ;;
          *"{.data.CP_PASSWORD}"*) printf '%s' "${KUBECTL_CREDS_PASSWORD_B64:-}" ;;
          *) echo "secret/$3" ;;
        esac ;;
      # The o11y test package Secret (PCP-26865): its .data map as JSON, or "absent".
      o11y-service-e2e-credentials)
        [ "${KUBECTL_HAS_O11Y:-0}" = "1" ] || exit 0
        case "$*" in
          *"{.data}"*) printf '%s' "${KUBECTL_O11Y_DATA:-}" ;;
          *) echo "secret/$3" ;;
        esac ;;
      # The DP Elasticsearch password: base64, empty while the DP has no Elasticsearch.
      dp-config-es-es-elastic-user) printf '%s' "${KUBECTL_ES_B64:-}" ;;
      test-console-auth) [ "${KUBECTL_HAS_AUTH:-0}" = "1" ] && echo "secret/$3" ;;
      # The console's own LLM Secret (PCP-27453): absent, set (a key), cleared (empty values), or error.
      # A {.data...} query answers like the real Secret: a key when set, empty when cleared, so a hook
      # that tested the stored key instead of the Secret's existence would refill a cleared marker here.
      test-console-llm)
        case "${KUBECTL_LLM_STATE:-absent}" in
          absent) ;;
          error) exit 1 ;;
          set) case "$*" in *"{.data"*) printf '%s' "$(printf '%s' sk-by-hand | base64)" ;; *) echo "secret/$3" ;; esac ;;
          cleared) case "$*" in *"{.data"*) ;; *) echo "secret/$3" ;; esac ;;
        esac ;;
      # The QA package Secret (PCP-28985): absent, present (GITHUB_RELEASE_TOKEN = ${KUBECTL_QA_GH_B64},
      # empty when it has none), or error. After an absent one is created, its token read answers empty.
      tp-cp-web-tests-credentials)
        case "${KUBECTL_QA_STATE:-absent}" in
          error) exit 1 ;;
          absent) ;;
          present) case "$*" in *"{.data"*) printf '%s' "${KUBECTL_QA_GH_B64:-}" ;; *) echo "secret/$3" ;; esac ;;
          # It exists, but reading its token fails (an API error on the second read only).
          data-error) case "$*" in *"{.data"*) exit 1 ;; *) echo "secret/$3" ;; esac ;;
        esac ;;
    esac
    exit 0 ;;
esac
cat >/dev/null 2>&1 || true
exit 0
STUB
  chmod +x "${BATS_TEST_TMPDIR}/bin/kubectl"
  # The registry (PCP-25483): the Artifactory storage listing answers with ${CURL_STORAGE_JSON},
  # a manifest check exits ${CURL_MANIFEST_RC:-0}. curl's stdin (the -K config) is logged apart
  # from its argv so a test can tell where the credentials went.
  cat > "${BATS_TEST_TMPDIR}/bin/curl" <<'STUB'
#!/usr/bin/env bash
echo "curl $*" >> "${CURL_LOG}"
cat >> "${CURL_STDIN_LOG}"
case "${@: -1}" in
  */artifactory/api/storage/*)
    [ "${CURL_STORAGE_RC:-0}" = "0" ] || exit "${CURL_STORAGE_RC}"
    cat "${CURL_STORAGE_JSON}" ;;
  */v2/*/manifests/*) exit "${CURL_MANIFEST_RC:-0}" ;;
esac
exit 0
STUB
  chmod +x "${BATS_TEST_TMPDIR}/bin/curl"
  hook_of "${recipe}" "${rel}" > "${BATS_TEST_TMPDIR}/hook.tpl"
  export TP_MCP_TEST_CONSOLE_NAMESPACE=test-console TP_AO_NAMESPACE=agent-orchestrator
  export TP_MCP_TEST_CONSOLE_IMAGE_REPO=csgprdusw2reposaas.jfrog.io/tibco-platform-docker-dev/tp-test-console
  export TP_MCP_TEST_CONSOLE_IMAGE_TAG="${CONSOLE_TAG-main-1234567}"
  export TP_AO_IMAGE_REPO=csgprdusw2reposaas.jfrog.io/tibco-platform-docker-dev/tp-agent-orchestrator
  export TP_CONTAINER_REGISTRY_USER="${REG_USER-reg-user}" TP_CONTAINER_REGISTRY_PASSWORD="${REG_PASSWORD-p@ss\$word}"
  export TP_MCP_TEST_CP_EMAIL=cp-sub1@tibco.com TP_MCP_TEST_CP_PASSWORD="${CP_PASSWORD-Tibco@123}"
  export TP_MCP_TEST_CONSOLE_AUTH="${CONSOLE_AUTH-none}"
  export TP_MCP_TEST_OPENAI_API_KEY="${OPENAI_KEY-}"
  export TP_MCP_TEST_GITHUB_TOKEN="${INSTALLER_GH_TOKEN-}"
  envsubst "$(envsubst_keys "${recipe}")" < "${BATS_TEST_TMPDIR}/hook.tpl" > "${BATS_TEST_TMPDIR}/hook.sh"
  export KUBECTL_LOG="${BATS_TEST_TMPDIR}/kubectl.log" CURL_LOG="${BATS_TEST_TMPDIR}/curl.log"
  export KUBECTL_ARGV_LOG="${BATS_TEST_TMPDIR}/kubectl-argv.log"
  export CURL_STDIN_LOG="${BATS_TEST_TMPDIR}/curl-stdin.log"
  export KUBECTL_PATCH_LOG="${BATS_TEST_TMPDIR}/kubectl-patch.log" KUBECTL_PATCH_FILES="${BATS_TEST_TMPDIR}/kubectl-patch-files.log"
  export KUBECTL_PATCH_MODES="${BATS_TEST_TMPDIR}/kubectl-patch-modes.log"
  : > "${KUBECTL_PATCH_LOG}"
  : > "${KUBECTL_PATCH_FILES}"
  : > "${KUBECTL_PATCH_MODES}"
  export CURL_STORAGE_JSON="${CURL_STORAGE_JSON:-${BATS_TEST_TMPDIR}/storage.json}"
  : > "${KUBECTL_LOG}"
  : > "${KUBECTL_ARGV_LOG}"
  : > "${CURL_LOG}"
  : > "${CURL_STDIN_LOG}"
  # The hook writes values-console-image.yaml into its working directory (helm-install's chart dir).
  mkdir -p "${BATS_TEST_TMPDIR}/work"
  rm -f "${BATS_TEST_TMPDIR}/work/values-console-image.yaml"
  cd "${BATS_TEST_TMPDIR}/work"
  run env PATH="${BATS_TEST_TMPDIR}/bin:${PATH}" bash "${BATS_TEST_TMPDIR}/hook.sh"
}

# The Artifactory folder listing of the console image: main-* tags out of time order, a newer
# non-main tag, and a newer main-* entry that is a file rather than a tag folder.
write_storage_json() {
  cat > "${BATS_TEST_TMPDIR}/storage.json" <<'JSON'
{"repo":"tibco-platform-docker-dev","path":"/tp-test-console","files":[
 {"uri":"/main-aaaaaaa","folder":true,"lastModified":"2026-10-07T10:00:00.000Z"},
 {"uri":"/main-bbbbbbb","folder":true,"lastModified":"2026-10-08T23:27:10.506Z"},
 {"uri":"/wip-PCP-25237-ccccccc","folder":true,"lastModified":"2026-10-09T01:00:00.000Z"},
 {"uri":"/main-ddddddd","folder":false,"lastModified":"2026-10-09T02:00:00.000Z"},
 {"uri":"/main-eeeeeee","folder":true,"lastModified":"2026-10-08T09:00:00.000Z"},
 {"uri":"/main-1234567-extra","folder":true,"lastModified":"2026-10-09T03:00:00.000Z"}
]}
JSON
}

console_values() {
  cat "${BATS_TEST_TMPDIR}/work/values-console-image.yaml"
}

# ============================================================================
# (a) Shape and the opt-in flag
# ============================================================================

@test "both base recipes parse; the console sits behind the tools flag and the AO behind its own (PCP-28389)" {
  for f in "${BASE_RECIPE}" "${BASE_HTTPS_RECIPE}"; do
    # Not `run`: capturing a whole recipe into $output is needlessly slow under bats.
    yq e '.' "$f" >/dev/null
    run bash -c "FLAG='${FLAG}' yq '[.helmCharts[] | select(.condition == strenv(FLAG)) | .releaseName] | join(\",\")' '$f'"
    [ "$output" = "test-console" ]
    run bash -c "FLAG='${AO_FLAG}' yq '[.helmCharts[] | select(.condition == strenv(FLAG)) | .releaseName] | join(\",\")' '$f'"
    [ "$output" = "agent-orchestrator" ]
  done
}

@test "the flag defaults to off in guiEnv and globalEnvVariable" {
  for f in "${BASE_RECIPE}" "${BASE_HTTPS_RECIPE}"; do
    run yq '.meta.guiEnv.GUI_TP_MCP_TEST_TOOLS_INSTALL' "$f"
    [ "$output" = "false" ]
    run yq '.meta.globalEnvVariable.TP_MCP_TEST_TOOLS_INSTALL' "$f"
    [ "$output" = '${GUI_TP_MCP_TEST_TOOLS_INSTALL:-false}' ]
  done
}

@test "the AO flag falls back to the tools flag and is not in guiEnv (PCP-28389)" {
  for f in "${BASE_RECIPE}" "${BASE_HTTPS_RECIPE}"; do
    run yq '.meta.globalEnvVariable.TP_AGENT_ORCHESTRATOR_INSTALL' "$f"
    [ "$output" = '${GUI_TP_AGENT_ORCHESTRATOR_INSTALL:-${GUI_TP_MCP_TEST_TOOLS_INSTALL:-false}}' ]
    # A guiEnv default would always be exported and break the fallback for menus and saved configs.
    run yq '.meta.guiEnv | has("GUI_TP_AGENT_ORCHESTRATOR_INSTALL")' "$f"
    [ "$output" = "false" ]
  done
}

@test "the AO flag expands like the runner: unset follows the tools flag, set wins either way (PCP-28389)" {
  for f in "${BASE_RECIPE}" "${BASE_HTTPS_RECIPE}"; do
    # Nothing set: off.
    [ "$(ao_flag_value "$f")" = "false" ]
    # Old saved configs / local menus: only the tools flag, so the AO follows it.
    [ "$(ao_flag_value "$f" GUI_TP_MCP_TEST_TOOLS_INSTALL=true)" = "true" ]
    [ "$(ao_flag_value "$f" GUI_TP_MCP_TEST_TOOLS_INSTALL=false)" = "false" ]
    # Separately installable: the console without the AO, and the AO without the console.
    [ "$(ao_flag_value "$f" GUI_TP_MCP_TEST_TOOLS_INSTALL=true GUI_TP_AGENT_ORCHESTRATOR_INSTALL=false)" = "false" ]
    [ "$(ao_flag_value "$f" GUI_TP_MCP_TEST_TOOLS_INSTALL=false GUI_TP_AGENT_ORCHESTRATOR_INSTALL=true)" = "true" ]
  done
}

@test "the two base recipes carry the identical AO flag mapping and entry conditions" {
  for q in '.meta.globalEnvVariable.TP_AGENT_ORCHESTRATOR_INSTALL' '.meta.globalEnvVariable.TP_MCP_TEST_TOOLS_INSTALL' \
           '.helmCharts[] | select(.releaseName == "test-console") | .condition' \
           '.helmCharts[] | select(.releaseName == "agent-orchestrator") | .condition'; do
    [ "$(yq "$q" "${BASE_RECIPE}")" = "$(yq "$q" "${BASE_HTTPS_RECIPE}")" ] || { echo "differs: $q"; return 1; }
  done
}

@test "the two base recipes carry identical entries" {
  [ "$(entries "${BASE_RECIPE}")" = "$(entries "${BASE_HTTPS_RECIPE}")" ]
}

@test "the entries sit right after the Automation Hub entry" {
  for f in "${BASE_RECIPE}" "${BASE_HTTPS_RECIPE}"; do
    run yq '[.helmCharts[].releaseName] | join(",")' "$f"
    [[ "$output" == *"automation,test-console,agent-orchestrator"* ]]
  done
}

# ============================================================================
# (b) Fixed image tags and the auto-run option
# ============================================================================

@test "image tags are literals (console: auto by default); only the console tag can be overridden from guiEnv" {
  for f in "${BASE_RECIPE}" "${BASE_HTTPS_RECIPE}"; do
    gui="$(yq '.meta.guiEnv.GUI_TP_MCP_TEST_CONSOLE_IMAGE_TAG' "$f")"
    # One check per line: inside an && list only the LAST command can fail a bats test.
    [ -n "$gui" ]
    [ "$gui" != "null" ]
    [ "$gui" != "latest" ]
    run yq '.meta.globalEnvVariable.TP_MCP_TEST_CONSOLE_IMAGE_TAG' "$f"
    [ "$output" = "\${GUI_TP_MCP_TEST_CONSOLE_IMAGE_TAG:-\"${gui}\"}" ]
    # The rest are fixed in the recipe, not GUI-overridable.
    for key in TP_MCP_TEST_CONSOLE_IMAGE_REPO TP_AO_IMAGE_REPO TP_AO_IMAGE_TAG; do
      v="$(yq ".meta.globalEnvVariable.${key}" "$f")"
      [ -n "$v" ]
      [ "$v" != "null" ]
      [ "$v" != "latest" ]
      [[ "$v" != *'${'* ]]
    done
    # Tags must not look like the Automation Hub's, or the image-tag sync guard would claim them.
    run yq '.meta.guiEnv.GUI_TP_MCP_TEST_CONSOLE_IMAGE_TAG + " " + .meta.globalEnvVariable.TP_AO_IMAGE_TAG' "$f"
    [[ "$output" != *auto-on-prem* ]]
  done
}

@test "both base recipes default the console tag to auto: it follows the installed MCP Hub (PCP-25483)" {
  for f in "${BASE_RECIPE}" "${BASE_HTTPS_RECIPE}"; do
    [ "$(yq '.meta.guiEnv.GUI_TP_MCP_TEST_CONSOLE_IMAGE_TAG' "$f")" = "auto" ]
    [ "$(yq '.meta.globalEnvVariable.TP_MCP_TEST_CONSOLE_IMAGE_TAG' "$f")" = '${GUI_TP_MCP_TEST_CONSOLE_IMAGE_TAG:-"auto"}' ]
  done
}

@test "the console tag is not a wip branch build (PCP-25483)" {
  for f in "${BASE_RECIPE}" "${BASE_HTTPS_RECIPE}"; do
    tag="$(yq '.meta.guiEnv.GUI_TP_MCP_TEST_CONSOLE_IMAGE_TAG' "$f")"
    # PCP-25237 merged to tp-mcp-hub main, so a wip-PCP-* branch build is never the default again.
    [ -n "$tag" ]
    [[ "$tag" != wip-* ]]
  done
}

@test "guiEnv keys: install, auto-run, OpenAI key, and the recipe-only console tag, login and auto-run packages (no AO tag / CP user)" {
  for f in "${BASE_RECIPE}" "${BASE_HTTPS_RECIPE}"; do
    run yq '[.meta.guiEnv | keys | .[] | select(test("^GUI_TP_(MCP_TEST|AO)_"))] | sort | join(",")' "$f"
    [ "$output" = "GUI_TP_MCP_TEST_AUTORUN,GUI_TP_MCP_TEST_AUTORUN_PACKAGES,GUI_TP_MCP_TEST_CONSOLE_AUTH,GUI_TP_MCP_TEST_CONSOLE_IMAGE_TAG,GUI_TP_MCP_TEST_OPENAI_API_KEY,GUI_TP_MCP_TEST_TOOLS_INSTALL" ]
  done
}

@test "the menus show the install switch, auto-run and the OpenAI key, and auto-run greys out with the switch" {
  for m in "${CONFIG_DIR}/pp-deploy-tp-base-on-prem.yaml" "${CONFIG_DIR}/pp-deploy-tp-base-on-prem-cert.yaml"; do
    # The menu ends in a Helm `{{ .Files.Get … }}` line that is not YAML; drop it to parse the options.
    grep -v '^{{' "$m" > "${BATS_TEST_TMPDIR}/menu.yaml"
    run yq '[.options[] | select(.reference | test("GUI_TP_(MCP_TEST|AO)_")) | .reference] | join(",")' "${BATS_TEST_TMPDIR}/menu.yaml"
    [ "$output" = "meta.guiEnv.GUI_TP_MCP_TEST_TOOLS_INSTALL,meta.guiEnv.GUI_TP_MCP_TEST_AUTORUN,meta.guiEnv.GUI_TP_MCP_TEST_OPENAI_API_KEY" ]
    run yq '.options[] | select(.reference == "meta.guiEnv.GUI_TP_MCP_TEST_TOOLS_INSTALL") | .enableOtherFieldsWhenSet | join(",")' "${BATS_TEST_TMPDIR}/menu.yaml"
    [ "$output" = "meta.guiEnv.GUI_TP_MCP_TEST_AUTORUN" ]
    # PCP-26865: the key is a masked, optional input.
    run yq '.options[] | select(.reference == "meta.guiEnv.GUI_TP_MCP_TEST_OPENAI_API_KEY") | .type + "," + .guiType + "," + (.required // false | tostring)' "${BATS_TEST_TMPDIR}/menu.yaml"
    [ "$output" = "password,input,false" ]
    # The UI renders descriptions as HTML, so a <placeholder> silently disappears (seen in the demo).
    run yq '[.options[] | select(.reference | test("GUI_TP_MCP_TEST_")) | .description] | join("")' "${BATS_TEST_TMPDIR}/menu.yaml"
    [[ "$output" != *"<"* ]]
  done
}

@test "the images are referenced through the tag variables, never a literal tag" {
  v="$(values_of "${BASE_HTTPS_RECIPE}" test-console)"
  [ "$(echo "$v" | yq '.deployment.image.tag')" = '${TP_MCP_TEST_CONSOLE_IMAGE_TAG}' ]
  [ "$(echo "$v" | yq '.deployment.image.repository')" = '${TP_MCP_TEST_CONSOLE_IMAGE_REPO}' ]
  v="$(values_of "${BASE_HTTPS_RECIPE}" agent-orchestrator)"
  [ "$(echo "$v" | yq '.deployment.image.tag')" = '${TP_AO_IMAGE_TAG}' ]
  [ "$(echo "$v" | yq '.deployment.image.repository')" = '${TP_AO_IMAGE_REPO}' ]
}

@test "auto-run defaults to full and reaches the console as CONSOLE_AUTORUN; login defaults to none" {
  for f in "${BASE_RECIPE}" "${BASE_HTTPS_RECIPE}"; do
    run yq '.meta.guiEnv.GUI_TP_MCP_TEST_AUTORUN' "$f"
    [ "$output" = "full" ]
    run yq '.meta.globalEnvVariable.TP_MCP_TEST_AUTORUN' "$f"
    [ "$output" = '${GUI_TP_MCP_TEST_AUTORUN:-"full"}' ]
    v="$(values_of "$f" test-console)"
    [ "$(echo "$v" | yq '.deployment.env[] | select(.name == "CONSOLE_AUTORUN") | .value')" = '${TP_MCP_TEST_AUTORUN}' ]
    # PCP-27086: which test packages the auto-run starts. Recipe-only (the GCP k3s pipeline sets it),
    # and empty by default, which the console reads as the MCP Hub only.
    [ "$(yq '.meta.guiEnv.GUI_TP_MCP_TEST_AUTORUN_PACKAGES' "$f")" = "" ]
    [ "$(yq '.meta.globalEnvVariable.TP_MCP_TEST_AUTORUN_PACKAGES' "$f")" = '${GUI_TP_MCP_TEST_AUTORUN_PACKAGES:-""}' ]
    [ "$(echo "$v" | yq '.deployment.env[] | select(.name == "CONSOLE_AUTORUN_PACKAGES") | .value')" = '${TP_MCP_TEST_AUTORUN_PACKAGES}' ]
    # Review finding (syan-tibco, #471): the console is reachable from the corporate ranges allowed on
    # :443, not only through a tunnel, so an operator must be able to require a bearer. Recipe-only:
    # the menu does not show it, and the default stays none (the Automation Hub's posture).
    [ "$(yq '.meta.guiEnv.GUI_TP_MCP_TEST_CONSOLE_AUTH' "$f")" = "none" ]
    [ "$(yq '.meta.globalEnvVariable.TP_MCP_TEST_CONSOLE_AUTH' "$f")" = '${GUI_TP_MCP_TEST_CONSOLE_AUTH:-"none"}' ]
    [ "$(echo "$v" | yq '.deployment.env[] | select(.name == "CONSOLE_AUTH") | .value')" = '${TP_MCP_TEST_CONSOLE_AUTH}' ]
    [ "$(echo "$v" | yq '.deployment.env[] | select(.name == "CONSOLE_AUTH_TOKEN") | .valueFrom.secretKeyRef.name')" = "test-console-auth" ]
    [ "$(echo "$v" | yq '.deployment.env[] | select(.name == "CONSOLE_AUTH_TOKEN") | .valueFrom.secretKeyRef.optional')" = "true" ]
    # The console is installed before CP/DP/Hub exist; its 30-min default wait would always give up
    # before the Hub is up at the end of a GCP deploy. Must cover the whole install (>= 1h).
    wait_ms="$(echo "$v" | yq '.deployment.env[] | select(.name == "CONSOLE_AUTORUN_WAIT_MS") | .value')"
    [ -n "$wait_ms" ]
    [ "$wait_ms" -ge 3600000 ]
    # A full regression with every sample app up outran 8h (ins-owen-mcp-98: stopped with 113 tests
    # never run, PCP-25483), so the cap must be at least 14h.
    max_ms="$(echo "$v" | yq '.deployment.env[] | select(.name == "CONSOLE_MAX_RUN_MS") | .value')"
    [ -n "$max_ms" ]
    [ "$max_ms" -ge 50400000 ]
    # The auto-run is capped by CONSOLE_MAX_AUTORUN_MS, not CONSOLE_MAX_RUN_MS (console runs.mjs).
    auto_ms="$(echo "$v" | yq '.deployment.env[] | select(.name == "CONSOLE_MAX_AUTORUN_MS") | .value')"
    [ -n "$auto_ms" ]
    [ "$auto_ms" -ge 50400000 ]
  done
}

@test "the console gets the Hub's CP prefixes, literal and in both recipes (PCP-26871)" {
  # Without them the 1.22 console's in-browser Hub API calls lose /cp/mcp-hub and get 401 from the CP front
  # door (Build A, 2026-10-22). Literal values: they are the Hub's fixed CP mounts, not per-install inputs.
  for f in "${BASE_RECIPE}" "${BASE_HTTPS_RECIPE}"; do
    v="$(values_of "$f" test-console)"
    [ "$(echo "$v" | yq '.deployment.env[] | select(.name == "MCP_HUB_API_PATH") | .value')" = "/cp/mcp-hub" ]
    [ "$(echo "$v" | yq '.deployment.env[] | select(.name == "MCP_HUB_UI_PATH") | .value')" = "/cp/mcphub" ]
    [ "$(echo "$v" | yq '[.deployment.env[] | select(.name == "MCP_HUB_API_PATH" or .name == "MCP_HUB_UI_PATH")] | length')" = "2" ]
  done
  # Not on the AO: only the console drives the Hub UI/API from a browser.
  [ "$(values_of "${BASE_RECIPE}" agent-orchestrator | yq '[.deployment.env[]? | select(.name == "MCP_HUB_API_PATH")] | length')" = "0" ]
}

@test "the console holds no test package's credentials and keeps its runs in CONSOLE_RUN_DIR (PCP-27245)" {
  # tp-mcp-hub PCP-27245: a run's credentials are the test package's, in the Secret its registry entry
  # names (the MCP Hub's is tp-mcp-hub-e2e-credentials), read through the Kubernetes API for every step.
  # Injecting them into the console's environment again would hand them to every package's tests.
  for f in "${BASE_RECIPE}" "${BASE_HTTPS_RECIPE}"; do
    v="$(values_of "$f" test-console)"
    # The only Secret the console's environment reads is its own login bearer.
    [ "$(echo "$v" | yq '[.deployment.env[] | select(.valueFrom.secretKeyRef) | .name + "=" + .valueFrom.secretKeyRef.name] | join(",")')" = "CONSOLE_AUTH_TOKEN=test-console-auth" ]
    for name in CP_EMAIL CP_PASSWORD KC_ADMIN_PASS MCPHUB_API_KEY OPENAI_API_KEY LLM_API_KEY MCPHUB_RUN_DIR MCPHUB_CONSOLE_RUN; do
      [ "$(echo "$v" | NAME="$name" yq '[.deployment.env[] | select(.name == strenv(NAME))] | length')" = "0" ] || { echo "$name still set in $f"; return 1; }
    done
    # The run state lives on the PVC: CONSOLE_RUN_DIR is under the runs volume's mount.
    mount="$(echo "$v" | yq '.deployment.volumeMounts[] | select(.name == "runs") | .mountPath')"
    [ "$mount" = "/var/lib/test-console" ]
    [ "$(echo "$v" | yq '.deployment.env[] | select(.name == "CONSOLE_RUN_DIR") | .value')" = "${mount}/runs" ]
  done
}

# ============================================================================
# (c) Rendering contract: declared tokens, Service names, PVC
# ============================================================================

@test "every \${TP_*} token in the entries is declared in globalEnvVariable" {
  for f in "${BASE_RECIPE}" "${BASE_HTTPS_RECIPE}"; do
    tokens="$(entries "$f" | grep -oE '\$\{TP_[A-Z0-9_]+\}' | sort -u | tr -d '${}')"
    [ -n "$tokens" ]
    for t in $tokens; do
      run yq ".meta.globalEnvVariable | has(\"$t\")" "$f"
      [ "$output" = "true" ] || { echo "undeclared: $t in $f"; return 1; }
    done
  done
}

@test "values.content parses and Ingress/HTTPRoute backends name <release>-generic-chart" {
  for rel in test-console agent-orchestrator; do
    v="$(values_of "${BASE_HTTPS_RECIPE}" "$rel")"
    run bash -c 'echo "$1" | yq "." >/dev/null' _ "$v"
    [ "$status" -eq 0 ]
    [ "$(echo "$v" | yq '[.ingress.spec.rules[].http.paths[].backend.service.name] | unique | join(",")')" = "${rel}-generic-chart" ]
    [ "$(echo "$v" | yq '[.httpRoutes[].spec.rules[].backendRefs[].name] | unique | join(",")')" = "${rel}-generic-chart" ]
    # Backend port is the Service port the chart exposes.
    svc_port="$(echo "$v" | yq '.service.ports.http.servicePort')"
    [ "$(echo "$v" | yq '.ingress.spec.rules[0].http.paths[0].backend.service.port.number')" = "$svc_port" ]
  done
}

@test "hosts are test-console.<domain> and agent-orchestrator.<domain>" {
  v="$(values_of "${BASE_HTTPS_RECIPE}" test-console)"
  [ "$(echo "$v" | yq '.ingress.spec.rules[0].host')" = 'test-console.${TP_DNS_DOMAIN}' ]
  [ "$(echo "$v" | yq '.httpRoutes.ui.spec.hostnames[0]')" = 'test-console.${TP_DNS_DOMAIN}' ]
  v="$(values_of "${BASE_HTTPS_RECIPE}" agent-orchestrator)"
  [ "$(echo "$v" | yq '.ingress.spec.rules[0].host')" = 'agent-orchestrator.${TP_DNS_DOMAIN}' ]
  [ "$(echo "$v" | yq '.httpRoutes.ui.spec.hostnames[0]')" = 'agent-orchestrator.${TP_DNS_DOMAIN}' ]
}

@test "each PVC keeps storageClassName: null and is the one the pod mounts" {
  for rel in test-console agent-orchestrator; do
    v="$(values_of "${BASE_HTTPS_RECIPE}" "$rel")"
    [ "$(echo "$v" | yq '.pvc.spec | has("storageClassName")')" = "true" ]
    [ "$(echo "$v" | yq '.pvc.spec.storageClassName')" = "null" ]
    pvc="$(echo "$v" | yq '.pvc.name')"
    [ "$(echo "$v" | yq '.deployment.volumes[] | select(.persistentVolumeClaim) | .persistentVolumeClaim.claimName')" = "$pvc" ]
    [ "$(echo "$v" | yq '.deployment.replicas')" = "1" ]
  done
}

# ============================================================================
# (d) preDeploy hooks
# ============================================================================

@test "hooks are valid bash, fail the run on error, and avoid constructs envsubst cannot render" {
  for rel in test-console agent-orchestrator; do
    hook_of "${BASE_HTTPS_RECIPE}" "$rel" > "${BATS_TEST_TMPDIR}/h.sh"
    [ -s "${BATS_TEST_TMPDIR}/h.sh" ]
    run bash -n "${BATS_TEST_TMPDIR}/h.sh"
    [ "$status" -eq 0 ]
    run grep -nE '\$\{[A-Za-z_][A-Za-z0-9_]*:-' "${BATS_TEST_TMPDIR}/h.sh"
    [ "$status" -eq 1 ]
    run bash -c "REL='$rel' yq '.helmCharts[] | select(.releaseName == strenv(REL)) | .hooks.preDeploy.ignoreErrors' '${BASE_HTTPS_RECIPE}'"
    [ "$output" = "false" ]
  done
}

@test "first install: hook creates + labels the ns and the pull secret for the image registry, no patch" {
  for rel in test-console agent-orchestrator; do
    KUBECTL_HAS_DEPLOY=0 run_hook "${BASE_HTTPS_RECIPE}" "$rel"
    [ "$status" -eq 0 ]
    log="$(cat "${KUBECTL_LOG}")"
    [[ "$log" == *"create ns "* ]]
    [[ "$log" == *"networking.platform.tibco.com/non-cp-ns=enable"* ]]
    [[ "$log" == *"create secret docker-registry tibco-container-registry-credentials"* ]]
    [[ "$log" == *"--docker-server=csgprdusw2reposaas.jfrog.io "* ]]
    # The password survives envsubst + quoting byte for byte.
    [[ "$log" == *'--docker-password=p@ss$word'* ]]
    [[ "$log" != *"patch "* ]]
    [[ "$log" != *"scale "* ]]
  done
}

@test "upgrade: hook switches the existing Deployment to Recreate before helm runs, without scaling it" {
  # generic-chart renders no strategy; RollingUpdate would run the new pod beside the old one on the
  # same volume. Real-machine finding (ins-owen-mcp-19): a scale-to-0 workaround also restarted the
  # pod on every pipeline re-run, killing an in-flight test run, so the hook patches the strategy instead.
  for rel in test-console agent-orchestrator; do
    KUBECTL_HAS_DEPLOY=1 run_hook "${BASE_HTTPS_RECIPE}" "$rel"
    [ "$status" -eq 0 ]
    run grep -c "patch deployment.apps/${rel}-generic-chart .*--type=merge -p {\"spec\":{\"strategy\":{\"type\":\"Recreate\",\"rollingUpdate\":null}}}" "${KUBECTL_LOG}"
    [ "$output" = "1" ]
    run grep -c "scale " "${KUBECTL_LOG}"
    [ "$output" = "0" ]
  done
}

@test "an API error looking up the Deployment fails the hook instead of upgrading RollingUpdate" {
  # --ignore-not-found makes "absent" an empty success, so a non-zero exit is a real error and
  # must not be read as "first install".
  KUBECTL_HAS_DEPLOY=1 KUBECTL_GET_DEPLOY_RC=1 run_hook "${BASE_HTTPS_RECIPE}" test-console
  [ "$status" -ne 0 ]
  run grep -c "patch " "${KUBECTL_LOG}"
  [ "$output" = "0" ]
}

@test "empty registry credentials fail the hook with a readable message before touching the cluster" {
  for rel in test-console agent-orchestrator; do
    REG_USER= run_hook "${BASE_HTTPS_RECIPE}" "$rel"
    [ "$status" -ne 0 ]
    [[ "$output" == *"Container Registry Username/Password are empty"* ]]
    [ ! -s "${KUBECTL_LOG}" ]
    REG_PASSWORD= run_hook "${BASE_HTTPS_RECIPE}" "$rel"
    [ "$status" -ne 0 ]
    [ ! -s "${KUBECTL_LOG}" ]
  done
}

@test "a failing kubectl step fails the hook (and so the run)" {
  KUBECTL_LABEL_RC=1 run_hook "${BASE_HTTPS_RECIPE}" test-console
  [ "$status" -ne 0 ]
}

@test "test tooling fails fast: helm waits at most 15m, not the 1h of the platform charts" {
  for rel in test-console agent-orchestrator; do
    run bash -c "REL='$rel' yq '.helmCharts[] | select(.releaseName == strenv(REL)) | .flags.timeout' '${BASE_HTTPS_RECIPE}'"
    [ "$output" = "15m" ]
  done
}

@test "test tooling never aborts the base install: a failed helm install only warns, a failed hook still fails" {
  # PCP-27245: on ins-owen-mcp-76 (2026-10-26) a console image pull failure aborted the whole base
  # install. helm-install reads the chart-level ignoreErrors after installChart (_funcs_helm.sh). The
  # preDeploy hooks write the credential Secrets, so a failure there is a config error and stays fatal.
  for f in "${BASE_RECIPE}" "${BASE_HTTPS_RECIPE}"; do
    for rel in test-console agent-orchestrator; do
      [ "$(REL="$rel" yq '.helmCharts[] | select(.releaseName == strenv(REL)) | .ignoreErrors' "$f")" = "true" ] || { echo "$rel in $f"; return 1; }
      [ "$(REL="$rel" yq '.helmCharts[] | select(.releaseName == strenv(REL)) | .hooks.preDeploy.ignoreErrors' "$f")" = "false" ] || { echo "$rel hook in $f"; return 1; }
    done
  done
}

@test "console hook creates the CP-user credentials Secret when absent, AO hook does not" {
  # Real-machine regression (ins-owen-mcp-20): nothing created tp-mcp-hub-e2e-credentials, so every
  # real-env test of the unattended run failed on missing CP_EMAIL / CP_PASSWORD.
  KUBECTL_HAS_CREDS=0 run_hook "${BASE_HTTPS_RECIPE}" test-console
  [ "$status" -eq 0 ]
  run grep -c "create secret generic tp-mcp-hub-e2e-credentials -n test-console --from-literal=CP_EMAIL=cp-sub1@tibco.com --from-literal=CP_PASSWORD=Tibco@123" "${KUBECTL_LOG}"
  [ "$output" = "1" ]
  KUBECTL_HAS_CREDS=0 run_hook "${BASE_HTTPS_RECIPE}" agent-orchestrator
  [ "$status" -eq 0 ]
  run grep -c "tp-mcp-hub-e2e-credentials" "${KUBECTL_LOG}"
  [ "$output" = "0" ]
}

@test "an existing credentials Secret is kept, never overwritten" {
  KUBECTL_HAS_CREDS=1 run_hook "${BASE_HTTPS_RECIPE}" test-console
  [ "$status" -eq 0 ]
  run grep -c "create secret generic tp-mcp-hub-e2e-credentials" "${KUBECTL_LOG}"
  [ "$output" = "0" ]
}

@test "the CP-user defaults match the Automation Hub's (bootstrap utils/env.py)" {
  env_py="${PROJECT_ROOT}/docs/recipes/automation/tp-setup/bootstrap/utils/env.py"
  for f in "${BASE_RECIPE}" "${BASE_HTTPS_RECIPE}"; do
    email="$(yq '.meta.globalEnvVariable.TP_MCP_TEST_CP_EMAIL' "$f")"
    password="$(yq '.meta.globalEnvVariable.TP_MCP_TEST_CP_PASSWORD' "$f")"
    grep -qF "DP_USER_EMAIL = os.environ.get(\"DP_USER_EMAIL\") or \"${email}\"" "${env_py}"
    grep -qF "DP_USER_PASSWORD = os.environ.get(\"DP_USER_PASSWORD\") or \"${password}\"" "${env_py}"
  done
}

@test "credentials with quotes, \$( ) and backticks are passed literally and never run as shell" {
  # Review finding (adhanshe-tibco, #471): a password typed into the menu used to be pasted between
  # single quotes, so a ' broke the hook or let the value run as shell. The hook now reads every
  # credential through a quoted heredoc.
  pwned="${BATS_TEST_TMPDIR}/pwned"
  evil="it's\$(touch ${pwned})\`touch ${pwned}\`"
  for rel in test-console agent-orchestrator; do
    rm -f "${pwned}"
    REG_PASSWORD="${evil}" CP_PASSWORD="${evil}" KUBECTL_HAS_CREDS=0 run_hook "${BASE_HTTPS_RECIPE}" "$rel"
    [ "$status" -eq 0 ]
    [ ! -e "${pwned}" ]
    grep -qF -- "--docker-password=${evil}" "${KUBECTL_LOG}"
  done
  # The console hook also writes the CP password into its Secret, byte for byte.
  REG_PASSWORD="${evil}" CP_PASSWORD="${evil}" KUBECTL_HAS_CREDS=0 run_hook "${BASE_HTTPS_RECIPE}" test-console
  [ "$status" -eq 0 ]
  [ ! -e "${pwned}" ]
  grep -qF -- "--from-literal=CP_PASSWORD=${evil}" "${KUBECTL_LOG}"
}

@test "login none: no console token Secret is created" {
  CONSOLE_AUTH=none KUBECTL_HAS_AUTH=0 run_hook "${BASE_HTTPS_RECIPE}" test-console
  [ "$status" -eq 0 ]
  run grep -c "test-console-auth" "${KUBECTL_LOG}"
  [ "$output" = "0" ]
}

@test "login token: a 48-hex-char bearer is minted once into test-console-auth and labelled for the release" {
  CONSOLE_AUTH=token KUBECTL_HAS_AUTH=0 run_hook "${BASE_HTTPS_RECIPE}" test-console
  [ "$status" -eq 0 ]
  grep -qE "create secret generic test-console-auth -n test-console --from-literal=CONSOLE_AUTH_TOKEN=[0-9a-f]{48}( |$)" "${KUBECTL_LOG}"
  grep -qF "label secret test-console-auth -n test-console app.kubernetes.io/instance=test-console" "${KUBECTL_LOG}"
}

@test "login token: an existing token is kept, so a re-run does not rotate it" {
  CONSOLE_AUTH=token KUBECTL_HAS_AUTH=1 run_hook "${BASE_HTTPS_RECIPE}" test-console
  [ "$status" -eq 0 ]
  run grep -c "create secret generic test-console-auth" "${KUBECTL_LOG}"
  [ "$output" = "0" ]
}

@test "an unknown login mode fails the hook with a readable message" {
  CONSOLE_AUTH=password run_hook "${BASE_HTTPS_RECIPE}" test-console
  [ "$status" -ne 0 ]
  [[ "$output" == *"must be none or token"* ]]
}

# ============================================================================
# (e) Console image tag: explicit or auto (PCP-25483)
# ============================================================================

@test "the resolved tag reaches helm last: flags.extra loads the file the hook writes" {
  for f in "${BASE_RECIPE}" "${BASE_HTTPS_RECIPE}"; do
    [ "$(yq '.helmCharts[] | select(.releaseName == "test-console") | .flags.extra' "$f")" = "--values values-console-image.yaml" ]
    hook_of "$f" test-console | grep -qF "cat > values-console-image.yaml"
    # The AO is not re-pinned and keeps its plain values.
    [ "$(yq '.helmCharts[] | select(.releaseName == "agent-orchestrator") | .flags.extra' "$f")" = "null" ]
  done
}

@test "explicit tag: used as-is, marked pinned, and the registry is never asked" {
  CONSOLE_TAG=wip-PCP-25237-0a2ba5d run_hook "${BASE_HTTPS_RECIPE}" test-console
  [ "$status" -eq 0 ]
  [ "$(console_values | yq '.deployment.image.tag')" = "wip-PCP-25237-0a2ba5d" ]
  [ "$(console_values | yq '.deployment.podLabels["platform.tibco.com/console-image-tag"]')" = "pinned" ]
  [ ! -s "${CURL_LOG}" ]
}

@test "auto: the newest main-<sha> tag folder is installed, confirmed by its manifest, and marked auto" {
  write_storage_json
  CONSOLE_TAG=auto run_hook "${BASE_HTTPS_RECIPE}" test-console
  [ "$status" -eq 0 ]
  # Not the newer wip-* tag, the main-* file, or the main-<sha>-extra folder.
  [ "$(console_values | yq '.deployment.image.tag')" = "main-bbbbbbb" ]
  [ "$(console_values | yq '.deployment.podLabels["platform.tibco.com/console-image-tag"]')" = "auto" ]
  grep -qF "https://csgprdusw2reposaas.jfrog.io/artifactory/api/storage/tibco-platform-docker-dev/tp-test-console?list&deep=0&listFolders=1&mdTimestamps=1" "${CURL_LOG}"
  grep -qF "https://csgprdusw2reposaas.jfrog.io/v2/tibco-platform-docker-dev/tp-test-console/manifests/main-bbbbbbb" "${CURL_LOG}"
  [[ "$output" == *"MCP Hub test console tag auto: main-bbbbbbb"* ]]
}

@test "auto: a tag whose manifest is missing is never installed" {
  write_storage_json
  CONSOLE_TAG=auto CURL_MANIFEST_RC=22 run_hook "${BASE_HTTPS_RECIPE}" test-console
  [ "$status" -ne 0 ]
  [[ "$output" == *"Cannot find the newest main-* build"* ]]
  [ ! -e "${BATS_TEST_TMPDIR}/work/values-console-image.yaml" ]
}

@test "auto: an unreachable registry or a listing with no main-* tag fails the hook" {
  write_storage_json
  CONSOLE_TAG=auto CURL_STORAGE_RC=7 run_hook "${BASE_HTTPS_RECIPE}" test-console
  [ "$status" -ne 0 ]
  [[ "$output" == *"Cannot find the newest main-* build"* ]]
  echo '{"files":[{"uri":"/wip-x-1234567","folder":true,"lastModified":"2026-10-08T00:00:00.000Z"}]}' > "${BATS_TEST_TMPDIR}/empty.json"
  CONSOLE_TAG=auto CURL_STORAGE_JSON="${BATS_TEST_TMPDIR}/empty.json" run_hook "${BASE_HTTPS_RECIPE}" test-console
  [ "$status" -ne 0 ]
  run grep -c "/manifests/" "${CURL_LOG}"
  [ "$output" = "0" ]
}

@test "auto: registry credentials reach curl on stdin only, never on its command line" {
  write_storage_json
  pwned="${BATS_TEST_TMPDIR}/pwned"
  evil="it's\$(touch ${pwned})\`touch ${pwned}\`"
  CONSOLE_TAG=auto REG_PASSWORD="${evil}" run_hook "${BASE_HTTPS_RECIPE}" test-console
  [ "$status" -eq 0 ]
  [ ! -e "${pwned}" ]
  basic="$(printf '%s:%s' reg-user "${evil}" | base64 | tr -d '\n')"
  grep -qF "header = \"Authorization: Basic ${basic}\"" "${CURL_STDIN_LOG}"
  run grep -cF -e "${basic}" -e "reg-user" "${CURL_LOG}"
  [ "$output" = "0" ]
}

@test "a tag that is not a valid image tag fails the hook instead of reaching the values file" {
  CONSOLE_TAG='main-1234567 evil:yes' run_hook "${BASE_HTTPS_RECIPE}" test-console
  [ "$status" -ne 0 ]
  [[ "$output" == *"not a valid tag"* ]]
  [ ! -e "${BATS_TEST_TMPDIR}/work/values-console-image.yaml" ]
}

@test "a tag with quotes, \$( ), backticks or a heredoc terminator is never run as shell, then refused" {
  # Review findings (GPT + Opus, then Copilot on #486): envsubst pastes a value into the hook before
  # bash parses it, and a quoted heredoc still ends at a pasted terminator line. The hook reads the
  # tag from its environment instead, so the value never becomes shell source.
  hook_of "${BASE_HTTPS_RECIPE}" test-console | grep -qF '_tag="$(printenv TP_MCP_TEST_CONSOLE_IMAGE_TAG)"'
  run bash -c "hook_of() { REL=\"\$2\" yq '.helmCharts[] | select(.releaseName == strenv(REL)) | .hooks.preDeploy.content' \"\$1\"; }; hook_of '${BASE_HTTPS_RECIPE}' test-console | grep -c 'TP_MCP_TEST_CONSOLE_IMAGE_TAG}'"
  [ "$output" = "0" ]
  pwned="${BATS_TEST_TMPDIR}/pwned"
  for tag in "x\"\$(touch ${pwned})\`touch ${pwned}\`" \
             "x
__PCP25073_VALUE__
touch ${pwned}"; do
    CONSOLE_TAG="${tag}" run_hook "${BASE_HTTPS_RECIPE}" test-console
    [ "$status" -ne 0 ]
    [ ! -e "${pwned}" ]
    [[ "$output" == *"not a valid tag"* ]]
    [ ! -e "${BATS_TEST_TMPDIR}/work/values-console-image.yaml" ]
  done
}

@test "auto: a main-<sha> longer than 7 characters is picked (git rev-parse --short is adaptive)" {
  write_storage_json
  echo '{"files":[{"uri":"/main-bbbbbbb","folder":true,"lastModified":"2026-10-08T00:00:00.000Z"},{"uri":"/main-abcdef12","folder":true,"lastModified":"2026-10-09T00:00:00.000Z"}]}' > "${BATS_TEST_TMPDIR}/long.json"
  CONSOLE_TAG=auto CURL_STORAGE_JSON="${BATS_TEST_TMPDIR}/long.json" run_hook "${BASE_HTTPS_RECIPE}" test-console
  [ "$status" -eq 0 ]
  [ "$(console_values | yq '.deployment.image.tag')" = "main-abcdef12" ]
}

@test "auto re-run: the build deploy-mcp-hub re-pinned is kept, and the registry is not asked" {
  # Review finding (Opus): resolving again on every base re-run moved the console off the Hub's build
  # and restarted it, killing a run in progress.
  write_storage_json
  CONSOLE_TAG=auto KUBECTL_HAS_DEPLOY=1 \
    KUBECTL_DEPLOY_STATE="auto csgprdusw2reposaas.jfrog.io/tibco-platform-docker-dev/tp-test-console:main-547fc10" \
    run_hook "${BASE_HTTPS_RECIPE}" test-console
  [ "$status" -eq 0 ]
  [ "$(console_values | yq '.deployment.image.tag')" = "main-547fc10" ]
  [ "$(console_values | yq '.deployment.podLabels["platform.tibco.com/console-image-tag"]')" = "auto" ]
  [ ! -s "${CURL_LOG}" ]
  [[ "$output" == *"keeping main-547fc10"* ]]
}

@test "auto over an explicitly tagged or pre-PCP-25483 console resolves the newest main build" {
  write_storage_json
  for state in "pinned ${TP_MCP_TEST_CONSOLE_IMAGE_REPO:-x}:wip-PCP-25237-0a2ba5d" \
               " csgprdusw2reposaas.jfrog.io/tibco-platform-docker-dev/tp-test-console:wip-PCP-25237-0a2ba5d"; do
    CONSOLE_TAG=auto KUBECTL_HAS_DEPLOY=1 KUBECTL_DEPLOY_STATE="${state}" run_hook "${BASE_HTTPS_RECIPE}" test-console
    [ "$status" -eq 0 ]
    [ "$(console_values | yq '.deployment.image.tag')" = "main-bbbbbbb" ]
  done
}

# ============================================================================
# (f) OpenAI key for the console's LLM cases (PCP-26865)
# ============================================================================

@test "the OpenAI key is empty by default and reaches the hook through its environment only" {
  for f in "${BASE_RECIPE}" "${BASE_HTTPS_RECIPE}"; do
    [ "$(yq '.meta.guiEnv.GUI_TP_MCP_TEST_OPENAI_API_KEY' "$f")" = "" ]
    [ "$(yq '.meta.globalEnvVariable.TP_MCP_TEST_OPENAI_API_KEY' "$f")" = '${GUI_TP_MCP_TEST_OPENAI_API_KEY:-""}' ]
    hook_of "$f" test-console | grep -qF '_openai_key="$(printenv TP_MCP_TEST_OPENAI_API_KEY)"'
    # Never an envsubst token ($VAR or ${VAR}): a pasted value would be shell source.
    run bash -c "hook_of() { REL=\"\$2\" yq '.helmCharts[] | select(.releaseName == strenv(REL)) | .hooks.preDeploy.content' \"\$1\"; }; hook_of '$f' test-console | grep -cE '\\$\\{?TP_MCP_TEST_OPENAI_API_KEY'"
    [ "$output" = "0" ]
  done
}

@test "key given, no Secret: the Secret is created with OPENAI_API_KEY, and the value is never printed" {
  OPENAI_KEY=sk-test-26865 KUBECTL_HAS_CREDS=0 run_hook "${BASE_HTTPS_RECIPE}" test-console
  [ "$status" -eq 0 ]
  [[ "$output" != *sk-test-26865* ]]
  run grep -c "create secret generic tp-mcp-hub-e2e-credentials -n test-console --from-literal=CP_EMAIL=cp-sub1@tibco.com --from-literal=CP_PASSWORD=Tibco@123 --from-literal=OPENAI_API_KEY=sk-test-26865" "${KUBECTL_LOG}"
  [ "$output" = "1" ]
  # The AO hook never touches the console's Secret.
  OPENAI_KEY=sk-test-26865 KUBECTL_HAS_CREDS=0 run_hook "${BASE_HTTPS_RECIPE}" agent-orchestrator
  [ "$status" -eq 0 ]
  run grep -c "tp-mcp-hub-e2e-credentials" "${KUBECTL_LOG}"
  [ "$output" = "0" ]
}

@test "no key, no Secret: the Secret is created without OPENAI_API_KEY, as before" {
  OPENAI_KEY= KUBECTL_HAS_CREDS=0 run_hook "${BASE_HTTPS_RECIPE}" test-console
  [ "$status" -eq 0 ]
  run grep -c "create secret generic tp-mcp-hub-e2e-credentials" "${KUBECTL_LOG}"
  [ "$output" = "1" ]
  run grep -c "OPENAI_API_KEY" "${KUBECTL_LOG}"
  [ "$output" = "0" ]
}

@test "key given, Secret already holds one: it is left unchanged" {
  OPENAI_KEY=sk-test-26865 KUBECTL_HAS_CREDS=1 KUBECTL_CREDS_OPENAI_B64="$(printf '%s' sk-by-hand | base64)" \
    run_hook "${BASE_HTTPS_RECIPE}" test-console
  [ "$status" -eq 0 ]
  run grep -cE "create secret generic tp-mcp-hub-e2e-credentials|patch secret" "${KUBECTL_LOG}"
  [ "$output" = "0" ]
}

@test "key given, Secret present without one: the key is added, and the value is never printed" {
  OPENAI_KEY=sk-test-26865 KUBECTL_HAS_CREDS=1 KUBECTL_CREDS_OPENAI_B64= run_hook "${BASE_HTTPS_RECIPE}" test-console
  [ "$status" -eq 0 ]
  b64="$(printf '%s' sk-test-26865 | base64 | tr -d '\n')"
  [[ "$output" == *"Added OPENAI_API_KEY to tp-mcp-hub-e2e-credentials"* ]]
  [[ "$output" != *sk-test-26865* ]]
  [[ "$output" != *"${b64}"* ]]
  grep -qF "patch secret tp-mcp-hub-e2e-credentials -n test-console --type=merge -p {\"data\":{\"OPENAI_API_KEY\":\"${b64}\"}}" "${KUBECTL_LOG}"
  run grep -c "create secret generic tp-mcp-hub-e2e-credentials" "${KUBECTL_LOG}"
  [ "$output" = "0" ]
}

@test "no key, Secret present: the Secret is not even read for a key" {
  OPENAI_KEY= KUBECTL_HAS_CREDS=1 run_hook "${BASE_HTTPS_RECIPE}" test-console
  [ "$status" -eq 0 ]
  run grep -c "OPENAI_API_KEY" "${KUBECTL_LOG}"
  [ "$output" = "0" ]
}

@test "in the hook, a key with spaces stays one argument" {
  # Review finding (Opus): KUBECTL_LOG joins argv with spaces, so it cannot show word splitting.
  OPENAI_KEY='sk two  words' KUBECTL_HAS_CREDS=0 run_hook "${BASE_HTTPS_RECIPE}" test-console
  [ "$status" -eq 0 ]
  grep -qF "<--from-literal=CP_PASSWORD=Tibco@123><--from-literal=OPENAI_API_KEY=sk two  words>" "${KUBECTL_ARGV_LOG}"
  # No key: no extra (even empty) argument after the password.
  OPENAI_KEY= KUBECTL_HAS_CREDS=0 run_hook "${BASE_HTTPS_RECIPE}" test-console
  grep -qE "<--from-literal=CP_PASSWORD=Tibco@123>$" "${KUBECTL_ARGV_LOG}"
}

# The pipeline's own guiEnv export (common::export_variables) is outside this test; it treats every
# guiEnv credential the same way.
@test "in the hook, a key with quotes, \$( ), backticks or a heredoc terminator is stored literally and never run as shell" {
  pwned="${BATS_TEST_TMPDIR}/pwned"
  evil="it's\"\$(touch ${pwned})\`touch ${pwned}\`
__PCP25073_VALUE__
touch ${pwned}"
  OPENAI_KEY="${evil}" KUBECTL_HAS_CREDS=0 run_hook "${BASE_HTTPS_RECIPE}" test-console
  [ "$status" -eq 0 ]
  [ ! -e "${pwned}" ]
  grep -qF -- "--from-literal=OPENAI_API_KEY=it's\"\$(touch ${pwned})" "${KUBECTL_LOG}"
  # The patch path carries it base64-encoded, so it cannot break the JSON either.
  OPENAI_KEY="${evil}" KUBECTL_HAS_CREDS=1 KUBECTL_CREDS_OPENAI_B64= run_hook "${BASE_HTTPS_RECIPE}" test-console
  [ "$status" -eq 0 ]
  [ ! -e "${pwned}" ]
  b64="$(printf '%s' "${evil}" | base64 | tr -d '\n')"
  grep -qF "{\"data\":{\"OPENAI_API_KEY\":\"${b64}\"}}" "${KUBECTL_LOG}"
}

# ============================================================================
# (f2) The console's own LLM key, test-console-llm (PCP-27453)
# ============================================================================

@test "key given, no test-console-llm: it is created with the key, not shared with the tests, and the value is never printed" {
  for f in "${BASE_RECIPE}" "${BASE_HTTPS_RECIPE}"; do
    OPENAI_KEY=sk-test-27453 KUBECTL_LLM_STATE=absent run_hook "$f" test-console
    [ "$status" -eq 0 ]
    [[ "$output" != *sk-test-27453* ]]
    [[ "$output" == *"Created test-console-llm with the install's OpenAI key"* ]]
    grep -qE "<create><secret><generic><test-console-llm><-n><test-console><--from-literal=CONSOLE_LLM_API_KEY=sk-test-27453><--from-literal=SHARE_WITH_TESTS=0><--from-literal=UPDATED_AT=[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z>$" "${KUBECTL_ARGV_LOG}"
    # Endpoint and model are left to the console's defaults.
    run grep -cE "CONSOLE_LLM_BASE_URL|CONSOLE_LLM_MODEL" "${KUBECTL_LOG}"
    [ "$output" = "0" ]
    grep -qF "kubectl label secret test-console-llm -n test-console app.kubernetes.io/managed-by=test-console --overwrite" "${KUBECTL_LOG}"
  done
  # The AO hook never touches the console's Secret.
  OPENAI_KEY=sk-test-27453 run_hook "${BASE_HTTPS_RECIPE}" agent-orchestrator
  [ "$status" -eq 0 ]
  run grep -c "test-console-llm" "${KUBECTL_LOG}"
  [ "$output" = "0" ]
}

@test "no key, no test-console-llm: it is not created, nor even looked up" {
  OPENAI_KEY= KUBECTL_LLM_STATE=absent run_hook "${BASE_HTTPS_RECIPE}" test-console
  [ "$status" -eq 0 ]
  run grep -c "test-console-llm" "${KUBECTL_LOG}"
  [ "$output" = "0" ]
}

@test "key given, test-console-llm holds a key: it is left unchanged" {
  OPENAI_KEY=sk-test-27453 KUBECTL_LLM_STATE=set run_hook "${BASE_HTTPS_RECIPE}" test-console
  [ "$status" -eq 0 ]
  [[ "$output" == *"test-console-llm already exists; left unchanged"* ]]
  run grep -cE "(create|patch|apply|label|delete) .*test-console-llm" "${KUBECTL_LOG}"
  [ "$output" = "0" ]
}

@test "key given, test-console-llm cleared on the page: the marker is kept, not refilled" {
  OPENAI_KEY=sk-test-27453 KUBECTL_LLM_STATE=cleared run_hook "${BASE_HTTPS_RECIPE}" test-console
  [ "$status" -eq 0 ]
  [[ "$output" == *"test-console-llm already exists; left unchanged"* ]]
  run grep -cE "(create|patch|apply|label|delete) .*test-console-llm" "${KUBECTL_LOG}"
  [ "$output" = "0" ]
}

@test "test-console-llm cannot be read (API error): the hook fails rather than overwrite it" {
  OPENAI_KEY=sk-test-27453 KUBECTL_LLM_STATE=error run_hook "${BASE_HTTPS_RECIPE}" test-console
  [ "$status" -ne 0 ]
  run grep -c "create secret generic test-console-llm" "${KUBECTL_LOG}"
  [ "$output" = "0" ]
}

@test "a key with quotes, \$( ), backticks or a heredoc terminator lands in test-console-llm literally and is never run" {
  pwned="${BATS_TEST_TMPDIR}/pwned"
  evil="it's\"\$(touch ${pwned})\`touch ${pwned}\`
__PCP25073_VALUE__
touch ${pwned}"
  OPENAI_KEY="${evil}" KUBECTL_LLM_STATE=absent run_hook "${BASE_HTTPS_RECIPE}" test-console
  [ "$status" -eq 0 ]
  [ ! -e "${pwned}" ]
  grep -qF -- "--from-literal=CONSOLE_LLM_API_KEY=it's\"\$(touch ${pwned})" "${KUBECTL_LOG}"
}

# ============================================================================
# (f3) The QA automation package's Secret, tp-cp-web-tests-credentials (PCP-28985)
# ============================================================================
# Only `make test-console-install-gcp` (tp-mcp-hub scripts/test-console-install-remote.sh section 3b)
# created this Secret; a pipeline-installed console had none, so the QA package said "no GitHub token".

QA_TOKEN=ghp_installer28985token

@test "qa: the installer's GitHub token is empty by default and reaches the hook through its environment only" {
  for f in "${BASE_RECIPE}" "${BASE_HTTPS_RECIPE}"; do
    [ "$(yq '.meta.guiEnv.GUI_GITHUB_TOKEN' "$f")" = "" ]
    [ "$(yq '.meta.globalEnvVariable.TP_MCP_TEST_GITHUB_TOKEN' "$f")" = '${GUI_GITHUB_TOKEN:-""}' ]
    hook_of "$f" test-console | grep -qF '_github_token="$(printenv TP_MCP_TEST_GITHUB_TOKEN)"'
    # Never an envsubst token ($VAR or ${VAR}): a pasted value would be shell source.
    hook_of "$f" test-console > "${BATS_TEST_TMPDIR}/h.sh"
    run grep -cE '\$\{?(TP_MCP_TEST_GITHUB_TOKEN|GUI_GITHUB_TOKEN)' "${BATS_TEST_TMPDIR}/h.sh"
    [ "$output" = "0" ]
    # Copilot (#538): a signal must END the hook, not just delete the patch file and carry on to
    # write it again under the default umask; the EXIT trap alone removes the file.
    grep -qF "trap 'rm -f \"\${_gh_patch}\"' EXIT" "${BATS_TEST_TMPDIR}/h.sh"
    grep -qE "^[[:space:]]*trap 'exit 1' INT TERM$" "${BATS_TEST_TMPDIR}/h.sh"
    run grep -cE "trap '[^']*rm[^']*' [A-Z ]*(INT|TERM)" "${BATS_TEST_TMPDIR}/h.sh"
    [ "$output" = "0" ]
  done
}

@test "qa: absent, token given: created with the QA runner's on-prem defaults, then the token added from a patch file" {
  for f in "${BASE_RECIPE}" "${BASE_HTTPS_RECIPE}"; do
    INSTALLER_GH_TOKEN="${QA_TOKEN}" KUBECTL_QA_STATE=absent run_hook "$f" test-console
    [ "$status" -eq 0 ]
    grep -qxF "<create><secret><generic><tp-cp-web-tests-credentials><-n><test-console><--from-literal=ADMIN_USER_EMAIL=cp-test@tibco.com><--from-literal=ADMIN_USER_PWD=VGliY29AMTIz><--from-literal=USER_PWD=VGliY29AMjAyNA==>" "${KUBECTL_ARGV_LOG}"
    [[ "$output" == *"Created tp-cp-web-tests-credentials with the QA runner's on-prem defaults"* ]]
    [[ "$output" == *"Added GITHUB_RELEASE_TOKEN to tp-cp-web-tests-credentials"* ]]
    grep -qxF "{\"data\":{\"GITHUB_RELEASE_TOKEN\":\"$(b64of "${QA_TOKEN}")\"}}" "${KUBECTL_PATCH_LOG}"
    grep -qF "<patch><secret><tp-cp-web-tests-credentials><-n><test-console><--type=merge><--patch-file>" "${KUBECTL_ARGV_LOG}"
    # Never in the hook's output (saved before `run grep` replaces $output), never on argv, in
    # neither form; the patch file was owner-only and is gone afterwards.
    hook_out="$output"
    [[ "${hook_out}" != *"${QA_TOKEN}"* ]]
    [[ "${hook_out}" != *"$(b64of "${QA_TOKEN}")"* ]]
    run grep -cF -e "${QA_TOKEN}" -e "$(b64of "${QA_TOKEN}")" "${KUBECTL_ARGV_LOG}"
    [ "$output" = "0" ]
    # POSIX modes only mean something on Linux (CI); a Windows checkout reports every file as 644.
    if [ "$(uname -s)" = Linux ]; then [ "$(cat "${KUBECTL_PATCH_MODES}")" = "600" ]; fi
    [ ! -e "$(cat "${KUBECTL_PATCH_FILES}")" ]
  done
}

@test "qa: the seeded defaults are the QA runner's on-prem accounts (base64 of Tibco@123 / Tibco@2024)" {
  [ "$(printf '%s' VGliY29AMTIz | base64 -d)" = "Tibco@123" ]
  [ "$(printf '%s' VGliY29AMjAyNA== | base64 -d)" = "Tibco@2024" ]
}

@test "qa: absent, no token: created with the defaults only; the token is not even looked up" {
  INSTALLER_GH_TOKEN= KUBECTL_QA_STATE=absent run_hook "${BASE_HTTPS_RECIPE}" test-console
  [ "$status" -eq 0 ]
  run grep -c "create secret generic tp-cp-web-tests-credentials" "${KUBECTL_LOG}"
  [ "$output" = "1" ]
  run grep -cE "GITHUB_RELEASE_TOKEN|patch secret tp-cp-web-tests-credentials" "${KUBECTL_LOG}"
  [ "$output" = "0" ]
}

@test "qa: present with a token set by hand: nothing is created or patched" {
  INSTALLER_GH_TOKEN="${QA_TOKEN}" KUBECTL_QA_STATE=present KUBECTL_QA_GH_B64="$(b64of ghp_byhand)" run_hook "${BASE_HTTPS_RECIPE}" test-console
  [ "$status" -eq 0 ]
  [[ "$output" == *"tp-cp-web-tests-credentials already has GITHUB_RELEASE_TOKEN; kept"* ]]
  run grep -cE "(create|patch|apply|replace|delete) .*tp-cp-web-tests-credentials" "${KUBECTL_LOG}"
  [ "$output" = "0" ]
}

@test "qa: present without a token: only the token is added, the Secret is never recreated" {
  INSTALLER_GH_TOKEN="${QA_TOKEN}" KUBECTL_QA_STATE=present KUBECTL_QA_GH_B64= run_hook "${BASE_HTTPS_RECIPE}" test-console
  [ "$status" -eq 0 ]
  run grep -c "create secret generic tp-cp-web-tests-credentials" "${KUBECTL_LOG}"
  [ "$output" = "0" ]
  grep -qxF "{\"data\":{\"GITHUB_RELEASE_TOKEN\":\"$(b64of "${QA_TOKEN}")\"}}" "${KUBECTL_PATCH_LOG}"
}

@test "qa: the Secret cannot be read (API error) or the patch fails: the hook fails" {
  INSTALLER_GH_TOKEN="${QA_TOKEN}" KUBECTL_QA_STATE=error run_hook "${BASE_HTTPS_RECIPE}" test-console
  [ "$status" -ne 0 ]
  run grep -c "create secret generic tp-cp-web-tests-credentials" "${KUBECTL_LOG}"
  [ "$output" = "0" ]
  INSTALLER_GH_TOKEN="${QA_TOKEN}" KUBECTL_QA_STATE=present KUBECTL_QA_GH_B64= KUBECTL_QA_PATCH_RC=1 run_hook "${BASE_HTTPS_RECIPE}" test-console
  [ "$status" -ne 0 ]
  [[ "$output" != *"Added GITHUB_RELEASE_TOKEN"* ]]
  [[ "$output" != *"${QA_TOKEN}"* ]]
  [ ! -e "$(cat "${KUBECTL_PATCH_FILES}")" ]
  # The Secret exists but its token cannot be read: fail, rather than write over a token set by hand.
  INSTALLER_GH_TOKEN="${QA_TOKEN}" KUBECTL_QA_STATE=data-error run_hook "${BASE_HTTPS_RECIPE}" test-console
  [ "$status" -ne 0 ]
  run grep -cE "(create|patch) .*tp-cp-web-tests-credentials" "${KUBECTL_LOG}"
  [ "$output" = "0" ]
}

@test "qa: a token with quotes, \$( ), backticks or a heredoc terminator is stored literally and never run" {
  pwned="${BATS_TEST_TMPDIR}/pwned"
  evil="it's\"\$(touch ${pwned})\`touch ${pwned}\`
__PCP25073_VALUE__
touch ${pwned}"
  INSTALLER_GH_TOKEN="${evil}" KUBECTL_QA_STATE=absent run_hook "${BASE_HTTPS_RECIPE}" test-console
  [ "$status" -eq 0 ]
  [ ! -e "${pwned}" ]
  grep -qxF "{\"data\":{\"GITHUB_RELEASE_TOKEN\":\"$(b64of "${evil}")\"}}" "${KUBECTL_PATCH_LOG}"
  [[ "$output" != *"$(b64of "${evil}")"* ]]
}

@test "qa: the AO hook never touches the QA package's Secret" {
  INSTALLER_GH_TOKEN="${QA_TOKEN}" KUBECTL_QA_STATE=absent run_hook "${BASE_HTTPS_RECIPE}" agent-orchestrator
  [ "$status" -eq 0 ]
  run grep -c "tp-cp-web-tests-credentials" "${KUBECTL_LOG}"
  [ "$output" = "0" ]
}

# ============================================================================
# (g) tp-o11y-service test package credentials (PCP-26865)
# ============================================================================

b64of() { printf '%s' "$1" | base64 | tr -d '\n'; }

@test "o11y: absent, no DP Elasticsearch yet: created with the CP user only" {
  KUBECTL_HAS_O11Y=0 KUBECTL_ES_B64= run_hook "${BASE_HTTPS_RECIPE}" test-console
  [ "$status" -eq 0 ]
  grep -qxF "<create><secret><generic><o11y-service-e2e-credentials><-n><test-console><--from-literal=E2E_EMAIL=cp-sub1@tibco.com><--from-literal=E2E_PASSWORD=Tibco@123>" "${KUBECTL_ARGV_LOG}"
  # The ES password is read from the cluster, never from the recipe.
  grep -qF "<get><secret><dp-config-es-es-elastic-user><-n><elastic-system>" "${KUBECTL_ARGV_LOG}"
}

@test "o11y: absent, DP Elasticsearch present: its password is added as one argument and never printed" {
  KUBECTL_HAS_O11Y=0 KUBECTL_ES_B64="$(b64of 'es pass$w')" run_hook "${BASE_HTTPS_RECIPE}" test-console
  [ "$status" -eq 0 ]
  grep -qxF "<create><secret><generic><o11y-service-e2e-credentials><-n><test-console><--from-literal=E2E_EMAIL=cp-sub1@tibco.com><--from-literal=E2E_PASSWORD=Tibco@123><--from-literal=E2E_ES_PASSWORD=es pass\$w>" "${KUBECTL_ARGV_LOG}"
  [[ "$output" != *'es pass$w'* ]]
}

@test "o11y: present with every key: left unchanged" {
  KUBECTL_HAS_O11Y=1 KUBECTL_ES_B64="$(b64of es-new)" \
    KUBECTL_O11Y_DATA='{"E2E_EMAIL":"aGFuZA==","E2E_PASSWORD":"aGFuZA==","E2E_ES_PASSWORD":"aGFuZA=="}' \
    run_hook "${BASE_HTTPS_RECIPE}" test-console
  [ "$status" -eq 0 ]
  run grep -cE "(create|patch) secret (generic )?o11y-service-e2e-credentials" "${KUBECTL_LOG}"
  [ "$output" = "0" ]
}

@test "o11y: present without the ES password, which now exists: only that key is added, never printed" {
  KUBECTL_HAS_O11Y=1 KUBECTL_ES_B64="$(b64of es-secret-1)" \
    KUBECTL_O11Y_DATA='{"E2E_EMAIL":"aGFuZA==","E2E_PASSWORD":"aGFuZA=="}' \
    run_hook "${BASE_HTTPS_RECIPE}" test-console
  [ "$status" -eq 0 ]
  grep -qF "patch secret o11y-service-e2e-credentials -n test-console --type=merge -p {\"data\":{\"E2E_ES_PASSWORD\":\"$(b64of es-secret-1)\"}}" "${KUBECTL_LOG}"
  [[ "$output" == *"Added missing keys to o11y-service-e2e-credentials"* ]]
  [[ "$output" != *es-secret-1* ]]
}

@test "o11y: present with a hand-set E2E_EMAIL only, no ES yet: the password is added, the email kept" {
  KUBECTL_HAS_O11Y=1 KUBECTL_ES_B64= KUBECTL_O11Y_DATA='{"E2E_EMAIL":"aGFuZA=="}' \
    run_hook "${BASE_HTTPS_RECIPE}" test-console
  [ "$status" -eq 0 ]
  grep -qF "patch secret o11y-service-e2e-credentials -n test-console --type=merge -p {\"data\":{\"E2E_PASSWORD\":\"$(b64of Tibco@123)\"}}" "${KUBECTL_LOG}"
}

@test "o11y: present, only the ES password missing and no ES yet: nothing to patch" {
  KUBECTL_HAS_O11Y=1 KUBECTL_ES_B64= KUBECTL_O11Y_DATA='{"E2E_EMAIL":"aGFuZA==","E2E_PASSWORD":"aGFuZA=="}' \
    run_hook "${BASE_HTTPS_RECIPE}" test-console
  [ "$status" -eq 0 ]
  [[ "$output" != *"Added missing keys"* ]]
  run grep -c "patch secret o11y-service-e2e-credentials" "${KUBECTL_LOG}"
  [ "$output" = "0" ]
}

@test "o11y: absent, console Secret holds a hand-set CP login: the o11y Secret uses that login" {
  # Review finding (Copilot, syan-tibco): the o11y Secret used the recipe defaults even when
  # tp-mcp-hub-e2e-credentials kept a hand-set login, so the two disagreed and o11y failed to log in.
  KUBECTL_HAS_CREDS=1 KUBECTL_CREDS_EMAIL_B64="$(b64of me@x.com)" KUBECTL_CREDS_PASSWORD_B64="$(b64of 'Hand p@ss')" \
    KUBECTL_HAS_O11Y=0 KUBECTL_ES_B64= run_hook "${BASE_HTTPS_RECIPE}" test-console
  [ "$status" -eq 0 ]
  grep -qxF "<create><secret><generic><o11y-service-e2e-credentials><-n><test-console><--from-literal=E2E_EMAIL=me@x.com><--from-literal=E2E_PASSWORD=Hand p@ss>" "${KUBECTL_ARGV_LOG}"
  [[ "$output" != *'Hand p@ss'* ]]
}

@test "o11y: missing password, console Secret holds a hand-set CP login: the hand-set password is added" {
  KUBECTL_HAS_CREDS=1 KUBECTL_CREDS_EMAIL_B64="$(b64of me@x.com)" KUBECTL_CREDS_PASSWORD_B64="$(b64of 'Hand p@ss')" \
    KUBECTL_HAS_O11Y=1 KUBECTL_ES_B64= KUBECTL_O11Y_DATA='{"E2E_EMAIL":"aGFuZA=="}' \
    run_hook "${BASE_HTTPS_RECIPE}" test-console
  [ "$status" -eq 0 ]
  grep -qF "patch secret o11y-service-e2e-credentials -n test-console --type=merge -p {\"data\":{\"E2E_PASSWORD\":\"$(b64of 'Hand p@ss')\"}}" "${KUBECTL_LOG}"
}

@test "o11y: the AO hook never touches the o11y Secret or the DP Elasticsearch" {
  KUBECTL_HAS_O11Y=0 KUBECTL_ES_B64="$(b64of x)" run_hook "${BASE_HTTPS_RECIPE}" agent-orchestrator
  [ "$status" -eq 0 ]
  run grep -cE "o11y-service-e2e-credentials|dp-config-es" "${KUBECTL_LOG}"
  [ "$output" = "0" ]
}

@test "o11y: a CP password with quotes, \$( ) and backticks reaches both Secrets literally" {
  pwned="${BATS_TEST_TMPDIR}/pwned"
  evil="it's\$(touch ${pwned})\`touch ${pwned}\`"
  CP_PASSWORD="${evil}" KUBECTL_HAS_CREDS=0 KUBECTL_HAS_O11Y=0 run_hook "${BASE_HTTPS_RECIPE}" test-console
  [ "$status" -eq 0 ]
  [ ! -e "${pwned}" ]
  grep -qF "<--from-literal=E2E_PASSWORD=${evil}>" "${KUBECTL_ARGV_LOG}"
  # The patch path carries it base64-encoded.
  CP_PASSWORD="${evil}" KUBECTL_HAS_O11Y=1 KUBECTL_O11Y_DATA='{"E2E_EMAIL":"aGFuZA=="}' run_hook "${BASE_HTTPS_RECIPE}" test-console
  [ "$status" -eq 0 ]
  [ ! -e "${pwned}" ]
  grep -qF "\"E2E_PASSWORD\":\"$(b64of "${evil}")\"" "${KUBECTL_LOG}"
}

# ============================================================================
# (h) The ES password reaches the o11y Secret on a fresh install (PCP-26865)
# ============================================================================
# The console hook (tp-base-on-prem.yaml) runs before the o11y stack installs Elasticsearch
# (run.sh option 1: base -> o11y stack -> CP), so on a fresh install it cannot read the ES
# password. The ES release's postDeploy hook in pp-o11y-full.yaml adds it afterwards.

O11Y_RECIPE="${RECIPES}/pp-o11y-full.yaml"

# Render the dp-config-es postDeploy hook the way the runner does, then run it against stubs.
# HAS_O11Y=1: the console's o11y Secret exists; O11Y_ES_B64: its E2E_ES_PASSWORD (empty = none).
# ES_B64: the elastic user's password (base64); ES_READY_AFTER=N: the Secret appears on the Nth read.
run_es_post_hook() {
  mkdir -p "${BATS_TEST_TMPDIR}/esbin" "${BATS_TEST_TMPDIR}/eswork"
  cat > "${BATS_TEST_TMPDIR}/esbin/kubectl" <<'STUB'
#!/usr/bin/env bash
echo "kubectl $*" >> "${KUBECTL_LOG}"
case "$1 $2 $3" in
  "get secret o11y-service-e2e-credentials")
    [ "${HAS_O11Y:-0}" = "1" ] || exit 0
    case "$*" in
      *"{.data.E2E_ES_PASSWORD}"*) printf '%s' "${O11Y_ES_B64:-}" ;;
      *) echo "secret/$3" ;;
    esac ;;
  "get secret dp-config-es-es-elastic-user")
    n=$(( $(cat "${ES_READS}" 2>/dev/null || echo 0) + 1 )); echo "$n" > "${ES_READS}"
    # ES_FAIL_READS=N: the first N reads fail like an API timeout (non-zero, no output).
    [ "$n" -le "${ES_FAIL_READS:-0}" ] && exit 1
    [ "$n" -ge "${ES_READY_AFTER:-1}" ] && printf '%s' "${ES_B64:-}" ;;
  "patch secret o11y-service-e2e-credentials") exit "${PATCH_RC:-0}" ;;
esac
exit 0
STUB
  printf '#!/usr/bin/env bash\necho sleep >> "${SLEEP_LOG}"\n' > "${BATS_TEST_TMPDIR}/esbin/sleep"
  chmod +x "${BATS_TEST_TMPDIR}/esbin/kubectl" "${BATS_TEST_TMPDIR}/esbin/sleep"
  yq '.helmCharts[] | select(.name == "dp-config-es") | .hooks.postDeploy.content' "${O11Y_RECIPE}" > "${BATS_TEST_TMPDIR}/es-hook.tpl"
  export TP_ES_RELEASE_NAME=dp-config-es TP_CONFIG_ES_NAMESPACE=elastic-system
  envsubst "$(envsubst_keys "${O11Y_RECIPE}")" < "${BATS_TEST_TMPDIR}/es-hook.tpl" > "${BATS_TEST_TMPDIR}/es-hook.sh"
  export KUBECTL_LOG="${BATS_TEST_TMPDIR}/es-kubectl.log" SLEEP_LOG="${BATS_TEST_TMPDIR}/es-sleep.log"
  export ES_READS="${BATS_TEST_TMPDIR}/es-reads"
  : > "${KUBECTL_LOG}"; : > "${SLEEP_LOG}"; rm -f "${ES_READS}"
  cd "${BATS_TEST_TMPDIR}/eswork"
  run env PATH="${BATS_TEST_TMPDIR}/esbin:${PATH}" bash "${BATS_TEST_TMPDIR}/es-hook.sh"
}

@test "o11y stack: the console namespace in the ES hook matches the base recipe's" {
  for f in "${BASE_RECIPE}" "${BASE_HTTPS_RECIPE}"; do
    ns="$(yq '.meta.globalEnvVariable.TP_MCP_TEST_CONSOLE_NAMESPACE' "$f")"
    yq '.helmCharts[] | select(.name == "dp-config-es") | .hooks.postDeploy.content' "${O11Y_RECIPE}" | grep -qF "_o11y_ns=\"${ns}\""
  done
}

@test "o11y stack: o11y Secret without the ES password gets it from the elastic user, never printed" {
  HAS_O11Y=1 O11Y_ES_B64= ES_B64="$(b64of 'es-pass-1')" run_es_post_hook
  [ "$status" -eq 0 ]
  grep -qF "patch secret o11y-service-e2e-credentials -n test-console --type=merge -p {\"data\":{\"E2E_ES_PASSWORD\":\"$(b64of 'es-pass-1')\"}}" "${KUBECTL_LOG}"
  grep -qF "get secret dp-config-es-es-elastic-user -n elastic-system" "${KUBECTL_LOG}"
  [[ "$output" == *"Added E2E_ES_PASSWORD to o11y-service-e2e-credentials"* ]]
  [[ "$output" != *es-pass-1* ]]
  # The existing CA ConfigMap steps still run after it.
  grep -qF "get configmap apm-ca-cert" "${KUBECTL_LOG}"
}

@test "o11y stack: ES Secret appears after a few polls: the password is still added" {
  HAS_O11Y=1 O11Y_ES_B64= ES_B64="$(b64of 'es-pass-2')" ES_READY_AFTER=3 run_es_post_hook
  [ "$status" -eq 0 ]
  [ "$(wc -l < "${SLEEP_LOG}")" -eq 2 ]
  grep -qF "\"E2E_ES_PASSWORD\":\"$(b64of 'es-pass-2')\"" "${KUBECTL_LOG}"
}

@test "o11y stack: an ES password already in the o11y Secret is kept" {
  HAS_O11Y=1 O11Y_ES_B64="$(b64of hand)" ES_B64="$(b64of 'es-new')" run_es_post_hook
  [ "$status" -eq 0 ]
  run grep -cE "patch secret|es-elastic-user" "${KUBECTL_LOG}"
  [ "$output" = "0" ]
}

@test "o11y stack: no o11y Secret (test tools not installed): nothing is read or written" {
  HAS_O11Y=0 ES_B64="$(b64of x)" run_es_post_hook
  [ "$status" -eq 0 ]
  run grep -cE "patch secret|es-elastic-user" "${KUBECTL_LOG}"
  [ "$output" = "0" ]
}

@test "o11y stack: no elastic user Secret after 2 minutes: WARN, no patch, the hook still succeeds" {
  HAS_O11Y=1 O11Y_ES_B64= ES_B64= run_es_post_hook
  [ "$status" -eq 0 ]
  [[ "$output" == *"WARN: no dp-config-es-es-elastic-user Secret"* ]]
  [ "$(wc -l < "${SLEEP_LOG}")" -eq 24 ]
  run grep -c "patch secret" "${KUBECTL_LOG}"
  [ "$output" = "0" ]
  grep -qF "get configmap apm-ca-cert" "${KUBECTL_LOG}"
}

@test "o11y stack: a failed patch does not fail the ES release" {
  HAS_O11Y=1 O11Y_ES_B64= ES_B64="$(b64of x)" PATCH_RC=1 run_es_post_hook
  [ "$status" -eq 0 ]
  [[ "$output" != *"Added E2E_ES_PASSWORD"* ]]
  grep -qF "get configmap apm-ca-cert" "${KUBECTL_LOG}"
  # Review finding (Opus): the subshell ends in `exit 0`, so this holds even if the hook later runs
  # under errexit, not only because the runner happens to run it without.
  : > "${KUBECTL_LOG}"
  HAS_O11Y=1 O11Y_ES_B64= ES_B64="$(b64of x)" PATCH_RC=1 \
    run env PATH="${BATS_TEST_TMPDIR}/esbin:${PATH}" bash -e "${BATS_TEST_TMPDIR}/es-hook.sh"
  [ "$status" -eq 0 ]
  grep -qF "get configmap apm-ca-cert" "${KUBECTL_LOG}"
}

@test "o11y stack: a failing ES Secret read is retried and never aborts the hook, even under errexit" {
  # Review finding (Copilot, #505): under bash -e a non-zero read (e.g. an API timeout) ended the
  # subshell before its `exit 0` and skipped the CA ConfigMap steps.
  HAS_O11Y=1 O11Y_ES_B64= ES_B64="$(b64of es-pass-3)" ES_FAIL_READS=2 ES_READY_AFTER=3 run_es_post_hook
  : > "${KUBECTL_LOG}"; : > "${SLEEP_LOG}"; rm -f "${ES_READS}"
  HAS_O11Y=1 O11Y_ES_B64= ES_B64="$(b64of es-pass-3)" ES_FAIL_READS=2 ES_READY_AFTER=3 \
    run env PATH="${BATS_TEST_TMPDIR}/esbin:${PATH}" bash -e "${BATS_TEST_TMPDIR}/es-hook.sh"
  [ "$status" -eq 0 ]
  [ "$(wc -l < "${SLEEP_LOG}")" -eq 2 ]
  grep -qF "\"E2E_ES_PASSWORD\":\"$(b64of es-pass-3)\"" "${KUBECTL_LOG}"
  grep -qF "get configmap apm-ca-cert" "${KUBECTL_LOG}"
  # Every read failing: WARN after the 2-minute wait, and the hook still succeeds.
  : > "${KUBECTL_LOG}"; : > "${SLEEP_LOG}"; rm -f "${ES_READS}"
  HAS_O11Y=1 O11Y_ES_B64= ES_FAIL_READS=99 \
    run env PATH="${BATS_TEST_TMPDIR}/esbin:${PATH}" bash -e "${BATS_TEST_TMPDIR}/es-hook.sh"
  [ "$status" -eq 0 ]
  [[ "$output" == *"WARN: no dp-config-es-es-elastic-user Secret"* ]]
  grep -qF "get configmap apm-ca-cert" "${KUBECTL_LOG}"
}

# ============================================================================
# (i) The CP admin login reaches the o11y Secret (PCP-27739)
# ============================================================================
# tp-o11y-service runs its admin cases (o11y.admin-setup, o11y.admin-apm-catalog) only when
# o11y-service-e2e-credentials holds E2E_ADMIN_PASSWORD. The console hook in the base recipe
# runs before the CP recipe and cannot know the admin login, so the platform-base release's
# postDeploy hook in pp-deploy-cp-core-on-prem.yaml adds it once the admin is bootstrapped.

CP_RECIPE="${RECIPES}/pp-deploy-cp-core-on-prem.yaml"

admin_hook_of() {
  yq '.helmCharts[] | select(.releaseName == "platform-base") | .hooks.postDeploy.content' "${CP_RECIPE}"
}

# Render the platform-base postDeploy hook the way the runner does, then run it against a stub.
# HAS_O11Y=1: the console's o11y Secret exists; O11Y_DATA: its .data map as JSON.
# GET_RC / DATA_RC / PATCH_RC: exit codes of the existence read, the .data read and the patch.
# HOOK_SHELL_OPTS=-e runs the hook under errexit.
run_admin_post_hook() {
  mkdir -p "${BATS_TEST_TMPDIR}/adminbin" "${BATS_TEST_TMPDIR}/adminwork"
  cat > "${BATS_TEST_TMPDIR}/adminbin/kubectl" <<'STUB'
#!/usr/bin/env bash
echo "kubectl $*" >> "${KUBECTL_LOG}"
case "$1 $2 $3" in
  "get secret o11y-service-e2e-credentials")
    case "$*" in
      *"{.data}"*) [ "${DATA_RC:-0}" = "0" ] || exit "${DATA_RC}"; printf '%s' "${O11Y_DATA:-}" ;;
      *) [ "${GET_RC:-0}" = "0" ] || exit "${GET_RC}"; [ "${HAS_O11Y:-0}" = "1" ] && echo "secret/$3" ;;
    esac ;;
  "patch secret o11y-service-e2e-credentials") exit "${PATCH_RC:-0}" ;;
esac
exit 0
STUB
  chmod +x "${BATS_TEST_TMPDIR}/adminbin/kubectl"
  admin_hook_of > "${BATS_TEST_TMPDIR}/admin-hook.tpl"
  envsubst "$(envsubst_keys "${CP_RECIPE}")" < "${BATS_TEST_TMPDIR}/admin-hook.tpl" > "${BATS_TEST_TMPDIR}/admin-hook.sh"
  export KUBECTL_LOG="${BATS_TEST_TMPDIR}/admin-kubectl.log"
  : > "${KUBECTL_LOG}"
  cd "${BATS_TEST_TMPDIR}/adminwork"
  run env PATH="${BATS_TEST_TMPDIR}/adminbin:${PATH}" \
    CP_ADMIN_EMAIL="${ADMIN_EMAIL-cp-test@tibco.com}" CP_ADMIN_PASSWORD="${ADMIN_PASSWORD-Admin p@ss}" \
    bash ${HOOK_SHELL_OPTS:-} "${BATS_TEST_TMPDIR}/admin-hook.sh"
}

@test "cp admin: the hook sits on platform-base, is valid bash, and the preDeploy hook is kept" {
  admin_hook_of | grep -qF "o11y-service-e2e-credentials"
  admin_hook_of | bash -n
  yq -e '.helmCharts[] | select(.releaseName == "platform-base") | .hooks.preDeploy.content | test("session-keys")' "${CP_RECIPE}"
}

@test "cp admin: the console namespace in the hook matches the base recipes'" {
  for f in "${BASE_RECIPE}" "${BASE_HTTPS_RECIPE}"; do
    ns="$(yq '.meta.globalEnvVariable.TP_MCP_TEST_CONSOLE_NAMESPACE' "$f")"
    admin_hook_of | grep -qF "_o11y_ns=\"${ns}\""
  done
}

@test "cp admin: the values come from the declared globalEnv keys, read with printenv, never pasted" {
  yq -e '.meta.globalEnvVariable | has("CP_ADMIN_EMAIL")' "${CP_RECIPE}"
  yq -e '.meta.globalEnvVariable | has("CP_ADMIN_PASSWORD")' "${CP_RECIPE}"
  admin_hook_of | grep -qF 'printenv CP_ADMIN_EMAIL'
  admin_hook_of | grep -qF 'printenv CP_ADMIN_PASSWORD'
  # Rendering changes nothing: no recipe token is substituted into the script. The runner also
  # substitutes guiEnv keys, so the hook must not reference any GUI_ / CP_ / TP_ variable at all.
  admin_hook_of > "${BATS_TEST_TMPDIR}/tpl"
  run grep -cE '\$\{?(GUI|CP|TP)_' "${BATS_TEST_TMPDIR}/tpl"
  [ "$output" = "0" ]
  # tr -d '\r': MinGW's envsubst writes CRLF (and BSD diff has no --strip-trailing-cr).
  envsubst "$(envsubst_keys "${CP_RECIPE}")" < "${BATS_TEST_TMPDIR}/tpl" | tr -d '\r' > "${BATS_TEST_TMPDIR}/rendered"
  diff "${BATS_TEST_TMPDIR}/rendered" "${BATS_TEST_TMPDIR}/tpl"
}

@test "cp admin: o11y Secret without the admin keys gets both, never printed" {
  HAS_O11Y=1 O11Y_DATA='{"E2E_EMAIL":"aGFuZA==","E2E_PASSWORD":"aGFuZA=="}' run_admin_post_hook
  [ "$status" -eq 0 ]
  grep -qF "patch secret o11y-service-e2e-credentials -n test-console --type=merge -p {\"data\":{\"E2E_ADMIN_EMAIL\":\"$(b64of cp-test@tibco.com)\",\"E2E_ADMIN_PASSWORD\":\"$(b64of 'Admin p@ss')\"}}" "${KUBECTL_LOG}"
  [[ "$output" == *"Added the CP admin login to o11y-service-e2e-credentials"* ]]
  [[ "$output" != *"Admin p@ss"* ]]
}

@test "cp admin: an admin password set by hand is kept; only the missing email is added" {
  HAS_O11Y=1 O11Y_DATA='{"E2E_ADMIN_PASSWORD":"aGFuZA=="}' run_admin_post_hook
  [ "$status" -eq 0 ]
  grep -qF -- "-p {\"data\":{\"E2E_ADMIN_EMAIL\":\"$(b64of cp-test@tibco.com)\"}}" "${KUBECTL_LOG}"
  run grep -c "E2E_ADMIN_PASSWORD" "${KUBECTL_LOG}"
  [ "$output" = "0" ]
}

@test "cp admin: both admin keys already there: nothing is patched" {
  HAS_O11Y=1 O11Y_DATA='{"E2E_ADMIN_EMAIL":"aGFuZA==","E2E_ADMIN_PASSWORD":"aGFuZA=="}' run_admin_post_hook
  [ "$status" -eq 0 ]
  run grep -c "patch secret" "${KUBECTL_LOG}"
  [ "$output" = "0" ]
}

@test "cp admin: no o11y Secret (test tools not installed): nothing is read or written" {
  HAS_O11Y=0 run_admin_post_hook
  [ "$status" -eq 0 ]
  run grep -cE "patch secret|\{\.data\}" "${KUBECTL_LOG}"
  [ "$output" = "0" ]
}

@test "cp admin: an empty admin login is never written" {
  ADMIN_EMAIL= ADMIN_PASSWORD= HAS_O11Y=1 O11Y_DATA='{}' run_admin_post_hook
  [ "$status" -eq 0 ]
  run grep -c "patch secret" "${KUBECTL_LOG}"
  [ "$output" = "0" ]
}

@test "cp admin: a password with quotes, \$( ) and backticks is stored literally and never run" {
  pwned="${BATS_TEST_TMPDIR}/pwned"
  evil="it's\$(touch ${pwned})\`touch ${pwned}\`\"}"
  ADMIN_PASSWORD="${evil}" HAS_O11Y=1 O11Y_DATA='{}' run_admin_post_hook
  [ "$status" -eq 0 ]
  [ ! -e "${pwned}" ]
  grep -qF "\"E2E_ADMIN_PASSWORD\":\"$(b64of "${evil}")\"" "${KUBECTL_LOG}"
}

@test "cp admin: API errors and a failed patch never fail the CP release, even under errexit" {
  for opts in "" "-e"; do
    HOOK_SHELL_OPTS="${opts}" GET_RC=1 run_admin_post_hook
    [ "$status" -eq 0 ]
    HOOK_SHELL_OPTS="${opts}" HAS_O11Y=1 DATA_RC=1 run_admin_post_hook
    [ "$status" -eq 0 ]
    run grep -c "patch secret" "${KUBECTL_LOG}"
    [ "$output" = "0" ]
    HOOK_SHELL_OPTS="${opts}" HAS_O11Y=1 O11Y_DATA='{}' PATCH_RC=1 run_admin_post_hook
    [ "$status" -eq 0 ]
    [[ "$output" != *"Added the CP admin login"* ]]
  done
}
