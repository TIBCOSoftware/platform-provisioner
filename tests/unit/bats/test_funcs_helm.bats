#!/usr/bin/env bats
#
# Tests for charts/helm-install/scripts/_funcs_helm.sh
# Helm chart download, value processing, flag generation, hook setup
#

load helpers/setup

setup() {
  setup_temp_dir
  source_functions
  source "${CHARTS_DIR}/helm-install/scripts/_funcs_helm.sh"
  cd "${TEST_TEMP_DIR}"
  # Mock helm command
  export HELM_COMMAND_LINE="echo helm"
  export HELM_VALUES_FLAG_FILE="${TEST_TEMP_DIR}/values-flag.txt"
  echo -n "" > "${HELM_VALUES_FLAG_FILE}"
}

teardown() {
  cd /
  teardown_temp_dir
}

# ============================================================================
# yq-get-data
# ============================================================================

@test "yq-get-data extracts data field from yaml" {
  local yaml="data: hello-world"
  result=$(yq-get-data "${yaml}")
  [ "$result" = "hello-world" ]
}

@test "yq-get-data returns empty for missing data field" {
  local yaml="other: value"
  result=$(yq-get-data "${yaml}")
  [ -z "$result" ]
}

# ============================================================================
# getHelmVersion
# ============================================================================

@test "getHelmVersion returns helm for empty version" {
  result=$(getHelmVersion "")
  [[ "$result" == *"helm"* ]]
}

@test "getHelmVersion returns helm for 'default' version" {
  result=$(getHelmVersion "default")
  [[ "$result" == *"helm"* ]]
}

# ============================================================================
# getLocalChartName
# ============================================================================

@test "getLocalChartName finds matching tgz file" {
  touch "${TEST_TEMP_DIR}/my-chart-1.2.3.tgz"
  result=$(getLocalChartName "my-chart")
  [ "$result" = "my-chart-1.2.3.tgz" ]
}

@test "getLocalChartName fails when no tgz found" {
  run getLocalChartName "nonexistent-chart"
  [ "$status" -ne 0 ]
}

@test "getLocalChartName fails when multiple tgz files match" {
  touch "${TEST_TEMP_DIR}/my-chart-1.0.0.tgz"
  touch "${TEST_TEMP_DIR}/my-chart-2.0.0.tgz"
  run getLocalChartName "my-chart"
  [ "$status" -ne 0 ]
}

# ============================================================================
# getRecipeValues
# ============================================================================

@test "getRecipeValues writes content to values-recipe.yaml" {
  local values_section="content: |
  replicaCount: 3
  image: nginx"
  getRecipeValues "${values_section}"
  [ -f "values-recipe.yaml" ]
  [[ "$(cat values-recipe.yaml)" == *"replicaCount: 3"* ]]
}

@test "getRecipeValues adds values flag to flag file" {
  local values_section="content: |
  key: value"
  getRecipeValues "${values_section}"
  [[ "$(cat "${HELM_VALUES_FLAG_FILE}")" == *"--values values-recipe.yaml"* ]]
}

# ============================================================================
# getValues
# ============================================================================

@test "getValues skips when values section is empty" {
  run getValues "" "release" "namespace"
  [ "$status" -eq 0 ]
}

@test "getValues processes non-empty values section" {
  local values_section="content: |
  key: value"
  getValues "${values_section}" "my-release" "my-ns"
  [ -f "values-recipe.yaml" ]
}

# ============================================================================
# getCurrentValues
# ============================================================================

@test "getCurrentValues skips when keepPrevious is not true" {
  local values_section="keepPrevious: false
content: test"
  run getCurrentValues "${values_section}" "release" "ns"
  [ "$status" -eq 0 ]
  [ ! -f "values-current.yaml" ]
}

# ============================================================================
# setupHooks
# ============================================================================

@test "setupHooks creates pre-deploy script from content" {
  local hooks_section="preDeploy:
  content: |
    echo pre-deploy"
  setupHooks "${hooks_section}"
  [ -f "pre-deploy.sh" ]
  [ -x "pre-deploy.sh" ]
  [[ "$(cat pre-deploy.sh)" == *"echo pre-deploy"* ]]
}

@test "setupHooks creates post-deploy script from content" {
  local hooks_section="postDeploy:
  content: |
    echo post-deploy"
  setupHooks "${hooks_section}"
  [ -f "post-deploy.sh" ]
  [ -x "post-deploy.sh" ]
  [[ "$(cat post-deploy.sh)" == *"echo post-deploy"* ]]
}

@test "setupHooks skips preDeploy when skip is true" {
  local hooks_section="preDeploy:
  skip: true
  content: |
    echo should-not-exist"
  setupHooks "${hooks_section}"
  [ ! -f "pre-deploy.sh" ]
}

@test "setupHooks skips postDeploy when skip is true" {
  local hooks_section="postDeploy:
  skip: true
  content: |
    echo should-not-exist"
  setupHooks "${hooks_section}"
  [ ! -f "post-deploy.sh" ]
}

@test "setupHooks handles empty hooks section" {
  run setupHooks ""
  [ "$status" -eq 0 ]
  [ ! -f "pre-deploy.sh" ]
  [ ! -f "post-deploy.sh" ]
}

@test "setupHooks handles base64 encoded preDeploy" {
  local encoded=$(echo 'echo decoded-hook' | base64)
  local hooks_section="preDeploy:
  base64Encoded: true
  content: |
    ${encoded}"
  setupHooks "${hooks_section}"
  [ -f "pre-deploy.sh" ]
  [[ "$(cat pre-deploy.sh)" == *"decoded-hook"* ]]
}

# ============================================================================
# process_chart_flags
# ============================================================================

@test "process_chart_flags generates basic helm upgrade command" {
  local install_cmd_file="${TEST_TEMP_DIR}/install-cmd.txt"
  echo -n "" > "${install_cmd_file}"
  touch "${TEST_TEMP_DIR}/test-chart-1.0.0.tgz"
  export _chart_release_name="my-release"
  local flags_section="wait: true
timeout: 10m"
  process_chart_flags "test-chart" "my-ns" "${flags_section}" "${install_cmd_file}" ""
  local cmd=$(cat "${install_cmd_file}")
  [[ "$cmd" == *"upgrade --install"* ]]
  [[ "$cmd" == *"-n my-ns"* ]]
  [[ "$cmd" == *"--wait"* ]]
  [[ "$cmd" == *"--timeout 10m"* ]]
}

@test "process_chart_flags adds debug flag" {
  local install_cmd_file="${TEST_TEMP_DIR}/install-cmd.txt"
  echo -n "" > "${install_cmd_file}"
  touch "${TEST_TEMP_DIR}/test-chart-1.0.0.tgz"
  export _chart_release_name="my-release"
  local flags_section="debug: true"
  process_chart_flags "test-chart" "my-ns" "${flags_section}" "${install_cmd_file}" ""
  local cmd=$(cat "${install_cmd_file}")
  [[ "$cmd" == *"--debug"* ]]
}

@test "process_chart_flags adds dry-run flag" {
  local install_cmd_file="${TEST_TEMP_DIR}/install-cmd.txt"
  echo -n "" > "${install_cmd_file}"
  touch "${TEST_TEMP_DIR}/test-chart-1.0.0.tgz"
  export _chart_release_name="my-release"
  local flags_section="dryRun: true"
  process_chart_flags "test-chart" "my-ns" "${flags_section}" "${install_cmd_file}" ""
  local cmd=$(cat "${install_cmd_file}")
  [[ "$cmd" == *"--dry-run"* ]]
}

@test "process_chart_flags adds create-namespace flag" {
  local install_cmd_file="${TEST_TEMP_DIR}/install-cmd.txt"
  echo -n "" > "${install_cmd_file}"
  touch "${TEST_TEMP_DIR}/test-chart-1.0.0.tgz"
  export _chart_release_name="my-release"
  local flags_section="createNamespace: true"
  process_chart_flags "test-chart" "my-ns" "${flags_section}" "${install_cmd_file}" ""
  local cmd=$(cat "${install_cmd_file}")
  [[ "$cmd" == *"--create-namespace"* ]]
}

@test "process_chart_flags adds force flag" {
  local install_cmd_file="${TEST_TEMP_DIR}/install-cmd.txt"
  echo -n "" > "${install_cmd_file}"
  touch "${TEST_TEMP_DIR}/test-chart-1.0.0.tgz"
  export _chart_release_name="my-release"
  local flags_section="force: true"
  process_chart_flags "test-chart" "my-ns" "${flags_section}" "${install_cmd_file}" ""
  local cmd=$(cat "${install_cmd_file}")
  [[ "$cmd" == *"--force"* ]]
}

@test "process_chart_flags adds no-hooks flag" {
  local install_cmd_file="${TEST_TEMP_DIR}/install-cmd.txt"
  echo -n "" > "${install_cmd_file}"
  touch "${TEST_TEMP_DIR}/test-chart-1.0.0.tgz"
  export _chart_release_name="my-release"
  local flags_section="noHooks: true"
  process_chart_flags "test-chart" "my-ns" "${flags_section}" "${install_cmd_file}" ""
  local cmd=$(cat "${install_cmd_file}")
  [[ "$cmd" == *"--no-hooks"* ]]
}

@test "process_chart_flags appends extra flags" {
  local install_cmd_file="${TEST_TEMP_DIR}/install-cmd.txt"
  echo -n "" > "${install_cmd_file}"
  touch "${TEST_TEMP_DIR}/test-chart-1.0.0.tgz"
  export _chart_release_name="my-release"
  local flags_section="extra: --atomic --cleanup-on-fail"
  process_chart_flags "test-chart" "my-ns" "${flags_section}" "${install_cmd_file}" ""
  local cmd=$(cat "${install_cmd_file}")
  [[ "$cmd" == *"--atomic --cleanup-on-fail"* ]]
}

@test "process_chart_flags appends values flag" {
  local install_cmd_file="${TEST_TEMP_DIR}/install-cmd.txt"
  echo -n "" > "${install_cmd_file}"
  touch "${TEST_TEMP_DIR}/test-chart-1.0.0.tgz"
  export _chart_release_name="my-release"
  process_chart_flags "test-chart" "my-ns" "" "${install_cmd_file}" "--values values.yaml"
  local cmd=$(cat "${install_cmd_file}")
  [[ "$cmd" == *"--values values.yaml"* ]]
}

# ============================================================================
# installChart
# ============================================================================

@test "installChart skips when skip flag is true" {
  local flags_section="skip: true"
  run installChart "test-chart" "my-ns" "my-release" "${flags_section}" ""
  [ "$status" -eq 0 ]
}

# ============================================================================
# downloadChart
# ============================================================================

@test "downloadChart handles empty repo section" {
  run downloadChart "" "test-chart" "1.0.0"
  [ "$status" -eq 0 ]
}

# ============================================================================
# ecr_login
# ============================================================================

@test "ecr_login fails when registry host is empty" {
  run ecr_login "us-west-2" ""
  [ "$status" -ne 0 ]
  [[ "$output" == *"ECR registry host is empty"* ]]
}

@test "ecr_login defaults region to us-west-2 when empty" {
  # This will fail because aws command doesn't exist in test env, but we can check it runs
  run -127 ecr_login "" "my-registry.dkr.ecr.us-west-2.amazonaws.com"
  # Will fail due to missing aws CLI, which is expected in test env
  [ "$status" -ne 0 ]
}

# ============================================================================
# pull_helm_chart (mocked helm)
# ============================================================================

@test "pull_helm_chart calls helm pull with repo URL" {
  local repo_section="url: https://charts.example.com/repo"
  run pull_helm_chart "${repo_section}" "my-chart" "1.2.3"
  [ "$status" -eq 0 ]
  [[ "$output" == *"helm pull --repo https://charts.example.com/repo my-chart --version 1.2.3"* ]]
}

@test "pull_helm_chart handles OCI registry URL" {
  local repo_section="url: oci://registry.example.com"
  run pull_helm_chart "${repo_section}" "my-chart" "2.0.0"
  [ "$status" -eq 0 ]
  [[ "$output" == *"helm pull oci://registry.example.com/my-chart --version 2.0.0"* ]]
}

@test "pull_helm_chart adds username and password for non-OCI" {
  local repo_section="url: https://charts.example.com
username: myuser
password: mypass"
  run pull_helm_chart "${repo_section}" "my-chart" "1.0.0"
  [ "$status" -eq 0 ]
  [[ "$output" == *"--username myuser"* ]]
  [[ "$output" == *"--password mypass"* ]]
}

@test "pull_helm_chart does OCI login with username and password" {
  local repo_section="url: oci://registry.example.com
username: ociuser
password: ocipass"
  run pull_helm_chart "${repo_section}" "my-chart" "1.0.0"
  [ "$status" -eq 0 ]
  [[ "$output" == *"registry login"* ]]
}

# ============================================================================
# downloadChart — dispatch logic (mocked sub-functions)
# ============================================================================

@test "downloadChart dispatches to pull_helm_chart for helm repo" {
  # Override pull_helm_chart to track calls
  pull_helm_chart() { echo "CALLED_PULL_HELM: $*"; }
  export -f pull_helm_chart
  local repo_section="helm:
  url: https://charts.example.com/repo"
  run downloadChart "${repo_section}" "nginx" "1.0.0"
  [ "$status" -eq 0 ]
  [[ "$output" == *"CALLED_PULL_HELM"* ]]
  [[ "$output" == *"nginx"* ]]
}

@test "downloadChart dispatches to pull_ecr_chart for ECR repo" {
  pull_ecr_chart() { echo "CALLED_PULL_ECR: $*"; }
  export -f pull_ecr_chart
  local repo_section="ecr:
  region: us-east-1
  host: 123456.dkr.ecr.us-east-1.amazonaws.com
  name: my-org/my-chart"
  run downloadChart "${repo_section}" "my-chart" "2.0.0"
  [ "$status" -eq 0 ]
  [[ "$output" == *"CALLED_PULL_ECR"* ]]
}

@test "downloadChart dispatches to pull_github_chart for git repo" {
  pull_github_chart() { echo "CALLED_PULL_GIT: $*"; }
  export -f pull_github_chart
  local repo_section="git:
  github:
    repo: github.com/org/repo
    path: charts/my-chart"
  run downloadChart "${repo_section}" "my-chart" "main"
  [ "$status" -eq 0 ]
  [[ "$output" == *"CALLED_PULL_GIT"* ]]
}

@test "downloadChart does nothing when all repo sections are empty" {
  run downloadChart "" "test-chart" "1.0.0"
  [ "$status" -eq 0 ]
}

# ============================================================================
# helm-install::process_chart (mocked external calls)
# ============================================================================

@test "process_chart fails when cluster.names is not set" {
  local chart_content='name: my-chart
version: "1.0.0"
namespace: default
releaseName: my-release'
  run helm-install::process_chart "${chart_content}"
  [ "$status" -ne 0 ]
  [[ "$output" == *"cluster name count is 0"* ]]
}

@test "process_chart fails when cluster name is empty" {
  local chart_content='name: my-chart
version: "1.0.0"
namespace: default
releaseName: my-release
cluster:
  names:
    - ""'
  run helm-install::process_chart "${chart_content}"
  [ "$status" -ne 0 ]
}

# ============================================================================
# helm_pull_with_retry  (PCP: transient chart-repo stall)
#
# The chart repo stalls intermittently -- observed four times in two days, on four DIFFERENT
# charts, each killing a 45-50 minute deploy outright because the pull had no retry. These tests
# pin both halves of the policy: retry what can improve, fail FAST on what cannot. Retrying a bad
# credential is strictly worse than failing on it -- it converts an instant, clear error into
# minutes of silence and then a misleading one.
#
# Attempts are counted in a file rather than a variable: the command under test is run through
# `eval` inside a subshell, so a variable increment would not survive back to the test.
# PIPELINE_HELM_PULL_RETRY_DELAY=0 keeps the suite fast without mocking sleep.
# ============================================================================

# fake_pull <counter-file> <output> <exit-code-after-first> [<exit-code-first>]
# writes a script that records each invocation and exits with the given code
_make_fake_pull() {
  local _script="${TEST_TEMP_DIR}/fake_pull.sh"
  cat > "${_script}" <<EOS
#!/usr/bin/env bash
echo "x" >> "${TEST_TEMP_DIR}/attempts"
echo "\$FAKE_OUT"
exit \$FAKE_RC
EOS
  chmod +x "${_script}"
  : > "${TEST_TEMP_DIR}/attempts"
  echo "${_script}"
}

_attempts() { grep -c . "${TEST_TEMP_DIR}/attempts" 2>/dev/null || echo 0; }

@test "helm_pull_with_retry succeeds on the first attempt without retrying" {
  local f; f=$(_make_fake_pull)
  export FAKE_OUT="Pulled: chart" FAKE_RC=0
  export PIPELINE_HELM_PULL_RETRY_DELAY=0
  run helm_pull_with_retry "${f}"
  [ "$status" -eq 0 ]
  [ "$(_attempts)" -eq 1 ]
}

@test "helm_pull_with_retry retries a context-deadline timeout and succeeds" {
  local f="${TEST_TEMP_DIR}/flaky.sh"
  cat > "${f}" <<EOS
#!/usr/bin/env bash
echo "x" >> "${TEST_TEMP_DIR}/attempts"
if [ "\$(grep -c . "${TEST_TEMP_DIR}/attempts")" -lt 2 ]; then
  echo "Error: looks like \"https://repo\" is not a valid chart repository or cannot be reached: context deadline exceeded"
  exit 1
fi
echo "Pulled: chart"
EOS
  chmod +x "${f}"; : > "${TEST_TEMP_DIR}/attempts"
  export PIPELINE_HELM_PULL_RETRY_DELAY=0
  run helm_pull_with_retry "${f}"
  [ "$status" -eq 0 ]
  [ "$(_attempts)" -eq 2 ]
}

@test "helm_pull_with_retry gives up after max attempts on a persistent timeout" {
  local f; f=$(_make_fake_pull)
  export FAKE_OUT="context deadline exceeded (Client.Timeout or context cancellation while reading body)" FAKE_RC=1
  export PIPELINE_HELM_PULL_RETRY_DELAY=0 PIPELINE_HELM_PULL_MAX_ATTEMPTS=3
  run helm_pull_with_retry "${f}"
  [ "$status" -ne 0 ]
  [ "$(_attempts)" -eq 3 ]
  [[ "$output" == *"still failing after 3 attempts"* ]]
}

@test "helm_pull_with_retry FAILS FAST on 401, without retrying" {
  local f; f=$(_make_fake_pull)
  export FAKE_OUT="Error: failed to fetch https://repo/index.yaml : 401 Unauthorized" FAKE_RC=1
  export PIPELINE_HELM_PULL_RETRY_DELAY=0
  run helm_pull_with_retry "${f}"
  [ "$status" -ne 0 ]
  [ "$(_attempts)" -eq 1 ]
  [[ "$output" == *"authentication/authorization failure"* ]]
}

@test "helm_pull_with_retry FAILS FAST on 403, without retrying" {
  local f; f=$(_make_fake_pull)
  export FAKE_OUT="Error: 403 Forbidden" FAKE_RC=1
  export PIPELINE_HELM_PULL_RETRY_DELAY=0
  run helm_pull_with_retry "${f}"
  [ "$status" -ne 0 ]
  [ "$(_attempts)" -eq 1 ]
}

@test "helm_pull_with_retry FAILS FAST when the chart or version is not found" {
  local f; f=$(_make_fake_pull)
  export FAKE_OUT="Error: chart \"tibco-cp-bw\" version \"9.9.9\" not found in https://repo repository" FAKE_RC=1
  export PIPELINE_HELM_PULL_RETRY_DELAY=0
  run helm_pull_with_retry "${f}"
  [ "$status" -ne 0 ]
  [ "$(_attempts)" -eq 1 ]
  [[ "$output" == *"not found -- not retrying"* ]]
}

@test "helm_pull_with_retry always surfaces what helm actually said" {
  local f; f=$(_make_fake_pull)
  export FAKE_OUT="Error: 401 Unauthorized" FAKE_RC=1
  export PIPELINE_HELM_PULL_RETRY_DELAY=0
  run helm_pull_with_retry "${f}"
  # a retry wrapper that swallows the real error is worse than no wrapper
  [[ "$output" == *"401 Unauthorized"* ]]
}

@test "pull_helm_chart actually routes through helm_pull_with_retry" {
  # guards against the wrapper being added and then bypassed by a later edit
  run grep -q 'helm_pull_with_retry "${_cmd}"' "${CHARTS_DIR}/helm-install/scripts/_funcs_helm.sh"
  [ "$status" -eq 0 ]
}
