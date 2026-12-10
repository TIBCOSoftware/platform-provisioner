#!/usr/bin/env bash
#
# Copyright 2026 Cloud Software Group, Inc.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
#
# PCP-24947 - report which MCP Hub UI feature gates a RUNNING Hub actually has.
#
# WHY THIS EXISTS AT ALL, AND WHY IT IS NOT A DEPLOY-TIME ASSERTION.
# The chart renders each of these env vars only inside `{{- if .Values.backend.<key> }}`,
# so a flag that is off produces NO env var. Asserting the flag values on a rendered
# manifest is therefore asserting `absent == correct`: it passes on a stock deploy that
# set nothing, which is the exact failure PCP-24947 was filed about. The only check that
# can fail on a wrong configuration is one that reads the two CONSUMERS at runtime:
#
#   1. the pod's own environment      - the only place ABSENT and "false" look different
#   2. the Hub's GET /api/mcp-hub/config - what the UI actually branches on
#
# Neither alone is enough. `env` proves what was injected but not that the app read it;
# /config proves what the app resolved but reports a boolean, so it cannot tell absent
# from "false". Read both and compare them - that comparison is the whole point.
#
# The Hub reads every flag per call from process.env, so a value only takes effect in a
# process started AFTER it was set. This script prints the pod's startTime for that
# reason: a green result on a pod older than your change is a green result about the old
# configuration.
#
# Usage:
#   dev/verify-mcp-hub-ui-flags.sh [-n <namespace>] [-p <pod>] [-c <container>] [--json]
#                                  [--expect KEY=on|off|absent ...]
#
#   -n  namespace of the Hub pod            (default: cp1-ns, or $CP_NAMESPACE)
#   -p  pod name                            (default: discovered by label, newest first)
#   -c  container                           (default: tp-cp-mcp-hub-server)
#   --json      emit the findings as JSON instead of a table
#   --expect    assert one gate; repeatable. KEY is the short name (connect_gateway) or the
#               full env var (MCPHUB_ENABLE_CONNECT_GATEWAY). Value is on | off | absent.
#               `off` accepts absent-or-false; `absent` requires the var to be MISSING.
#
# Exit codes:
#   0  read both consumers; every --expect (if any) held
#   1  an --expect did not hold, or env and /config disagree
#   2  usage error
#   3  BLIND - could not read a consumer. Deliberately NOT 0: a probe that read nothing
#      must never look like a Hub with every gate off.
#
set -euo pipefail

NAMESPACE="${CP_NAMESPACE:-cp1-ns}"
POD=""
CONTAINER="tp-cp-mcp-hub-server"
# The Hub pod's app.kubernetes.io/name, as the chart renders it (mcp-hub-webserver
# _helpers.tpl "mcp-hub-webserver.consts.appName"). NOT the subchart name: an earlier
# "mcp-hub-webserver" here matched no pod, which the first real run (ins-owen-mcp-279,
# 2026-11-17) reported as BLIND.
HUB_APP_NAME="${HUB_APP_NAME:-tp-cp-mcp-hub-webserver}"
JSON=false
SELF_TEST=false
EXPECTS=()
ENV_RAW=""

# Short name -> env var. Order is the order they are reported in.
FLAG_KEYS=(
  standalone_gateway
  engine_driver_dispatch
  vs_gateway_tokens
  connect_gateway
  dialhome_enabled
  dialhome_hub_url
  dialhome_gateway_chart_repo
  dialhome_gateway_chart_version
  dialhome_agent_image_tag
)
flag_env() {
  case "$1" in
    standalone_gateway)             echo MCPHUB_ENABLE_STANDALONE_GATEWAY ;;
    engine_driver_dispatch)         echo MCPHUB_ENABLE_ENGINE_DRIVER_DISPATCH ;;
    vs_gateway_tokens)              echo MCPHUB_ENABLE_VS_GATEWAY_TOKENS ;;
    connect_gateway)                echo MCPHUB_ENABLE_CONNECT_GATEWAY ;;
    dialhome_enabled)               echo MCPHUB_DIALHOME_ENABLED ;;
    dialhome_hub_url)               echo MCPHUB_DIALHOME_HUB_URL ;;
    dialhome_gateway_chart_repo)    echo MCPHUB_DIALHOME_GATEWAY_CHART_REPO ;;
    dialhome_gateway_chart_version) echo MCPHUB_DIALHOME_GATEWAY_CHART_VERSION ;;
    dialhome_agent_image_tag)       echo MCPHUB_DIALHOME_AGENT_IMAGE_TAG ;;
    *) return 1 ;;
  esac
}
# Short name -> the jq path of the same thing in GET /config. Empty = not published there.
flag_config_path() {
  case "$1" in
    standalone_gateway)             echo '.features.enableStandaloneGateway' ;;
    # engine_driver_dispatch, vs_gateway_tokens: runtime gates, not published on /config.
    connect_gateway)                echo '.features.enableConnectGateway' ;;
    dialhome_enabled)               echo '.features.dialHome.enabled' ;;
    dialhome_hub_url)               echo '.features.dialHome.hubUrl' ;;
    dialhome_gateway_chart_repo)    echo '.features.dialHome.gatewayChartRepo' ;;
    dialhome_gateway_chart_version) echo '.features.dialHome.gatewayChartVersion' ;;
    dialhome_agent_image_tag)       echo '.features.dialHome.agentImageTag' ;;
    *) echo '' ;;
  esac
}

usage() {
  cat >&2 <<'USAGE'
Usage:
  dev/verify-mcp-hub-ui-flags.sh [-n <namespace>] [-p <pod>] [-c <container>] [--json]
                                 [--expect KEY=on|off|absent ...]

  -n  namespace of the Hub pod   (default: cp1-ns, or $CP_NAMESPACE)
  -p  pod name                   (default: discovered by label, newest first)
  -c  container                  (default: tp-cp-mcp-hub-server)
  --json    emit the findings as JSON instead of a table
  --expect  assert one gate; repeatable. KEY is the short name (connect_gateway) or the full
            env var (MCPHUB_ENABLE_CONNECT_GATEWAY). Value is on | off | absent.
            `off` accepts absent-or-false; `absent` requires the var to be MISSING.
  --self-test  exercise the absent/false/on state machine against fixtures and exit.
            No cluster, no kubectl. Run this after editing the script.

Gates: standalone_gateway engine_driver_dispatch vs_gateway_tokens connect_gateway dialhome_enabled
       dialhome_hub_url dialhome_gateway_chart_repo dialhome_gateway_chart_version
       dialhome_agent_image_tag

Exit codes: 0 ok | 1 expectation failed or env//config disagree | 2 usage | 3 BLIND
USAGE
  exit 2
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    -n) NAMESPACE="${2:?-n needs a namespace}"; shift 2 ;;
    -p) POD="${2:?-p needs a pod name}"; shift 2 ;;
    -c) CONTAINER="${2:?-c needs a container name}"; shift 2 ;;
    --json) JSON=true; shift ;;
    --expect) EXPECTS+=("${2:?--expect needs KEY=on|off|absent}"); shift 2 ;;
    --self-test) SELF_TEST=true; shift ;;
    -h|--help) usage ;;
    *) echo "Unknown option: $1" >&2; usage ;;
  esac
done

# ── the state machine ─────────────────────────────────────────────────────────────────
# ABSENT and empty are different states and are kept different all the way through.
#   absent  - the var is not in the environment at all (the chart rendered nothing)
#   ""      - the var is present and empty
#   <value> - the var is present with that value
# Getting this wrong in the quiet direction is the whole hazard: reading a present
# "false" as absent, or absent as false, both produce a report that looks fine.
env_state() {  # $1 = var name; echoes "absent" or "set"
  if grep -q "^$1=" <<<"${ENV_RAW}"; then echo set; else echo absent; fi
}
env_value() { grep -m1 "^$1=" <<<"${ENV_RAW}" | cut -d= -f2- || true; }

# An OK line is a diagnostic. With --json, stdout carries the JSON document only, so the
# line goes to stderr there; otherwise it stays on stdout next to the table it belongs to.
say_ok() { if ${JSON}; then echo "$1" >&2; else echo "$1"; fi; }

# The value of jq path $1 in CONFIG_JSON: "-" when the gate is not published on /config,
# "?" when /config could not be read, "absent-from-payload" when the key is missing.
# Only null/missing becomes the marker: jq's `//` would also replace a real `false`, and a
# false read as "absent-from-payload" skips the env-vs-/config cross-check below - so a pod
# whose env says true while the app resolves false would pass.
cfg() {
  local p="$1"
  [[ -n "${p}" ]] || { echo "-"; return; }
  ${CONFIG_OK} || { echo "?"; return; }
  command -v jq >/dev/null 2>&1 || { echo "?"; return; }
  jq -r "(${p}) as \$v | if \$v == null then \"absent-from-payload\" else \$v end" <<<"${CONFIG_JSON}" 2>/dev/null || echo "?"
}

# Exit code of a run. A run that could not read and validate /config has checked only one of
# the two consumers, so it is BLIND (3) - never 0 - unless it already found a real failure
# (1), which is the more useful answer. $1 = rc so far, $2 = CONFIG_OK.
final_rc() {
  if [[ "$1" -eq 0 && "$2" != true ]]; then echo 3; else echo "$1"; fi
}

# Evaluate one KEY=on|off|absent expectation against ENV_RAW.
# Prints one OK/FAIL line; returns 0 when it held, 1 when it did not, exits 2 on a bad key.
check_expect() {
  local exp="$1" k want var val state found var_try cand
  k="${exp%%=*}"; want="${exp#*=}"
  var=""
  if var_try="$(flag_env "${k}" 2>/dev/null)"; then
    var="${var_try}"
  else
    # also accept the full env var name
    for cand in "${FLAG_KEYS[@]}"; do
      if [[ "$(flag_env "${cand}")" == "${k}" ]]; then k="${cand}"; var="$(flag_env "${cand}")"; break; fi
    done
  fi
  if [[ -z "${var}" ]]; then
    echo "usage: --expect names an unknown gate: ${k}" >&2
    exit 2
  fi
  state="$(env_state "${var}")"
  val="$(printf '%s' "$(env_value "${var}")" | tr '[:upper:]' '[:lower:]' | tr -d '[:space:]')"
  if [[ "${state}" == "absent" ]]; then found="<ABSENT>"; else found="${var}=${val}"; fi
  case "${want}" in
    on)
      if [[ "${state}" == "set" && "${val}" == "true" ]]; then
        say_ok "OK      ${k} is ON (${found})"
      else
        echo "FAIL    ${k} expected ON, found ${found}" >&2; return 1
      fi ;;
    off)
      # off is deliberately absent-OR-false: both leave the gate closed.
      if [[ "${state}" == "absent" || "${val}" != "true" ]]; then
        say_ok "OK      ${k} is OFF (${found})"
      else
        echo "FAIL    ${k} expected OFF, found ${found}" >&2; return 1
      fi ;;
    absent)
      # absent is STRICTER than off: a present "false" must fail here, or the two states
      # collapse and this script stops being able to tell them apart.
      if [[ "${state}" == "absent" ]]; then
        say_ok "OK      ${k} is <ABSENT>"
      else
        echo "FAIL    ${k} expected <ABSENT>, found ${found}" >&2; return 1
      fi ;;
    *)
      echo "usage: --expect value must be on, off or absent (got '${want}')" >&2; exit 2 ;;
  esac
  return 0
}

# ── --self-test ───────────────────────────────────────────────────────────────────────
# Exercise the state machine against fixtures, with no cluster and no kubectl. It is here
# because the property that matters - ABSENT is not the same as the string "false" - is
# the one a reader cannot check by looking at a green run against a real Hub, where both
# states print something plausible. Every case is asserted in BOTH directions, so a check
# that has stopped being able to fail shows up as a failure of its own negative case.
self_test() {
  local fails=0
  _case() { # $1 desc, $2 expectation, $3 wanted rc
    local out rc
    out="$(check_expect "$2" 2>&1)" && rc=0 || rc=$?
    if [[ "${rc}" -eq "$3" ]]; then
      echo "  ok   $1"
    else
      echo "  FAIL $1 -- expected rc=$3 got rc=${rc}: ${out}" >&2
      fails=$((fails + 1))
    fi
  }

  echo "fixture A: no MCPHUB_* variables at all (a stock deploy that set nothing)"
  ENV_RAW=$'HOSTNAME=pod-a\nPATH=/usr/local/bin'
  _case "absent gate reads <ABSENT>"                     connect_gateway=absent      0
  _case "absent gate counts as off"                      connect_gateway=off         0
  _case "absent gate is NOT on"                          connect_gateway=on          1

  echo 'fixture B: the variable is PRESENT with the value "false"'
  ENV_RAW=$'HOSTNAME=pod-b\nMCPHUB_ENABLE_CONNECT_GATEWAY=false'
  _case "present-false counts as off"                    connect_gateway=off         0
  _case "present-false is NOT absent"                    connect_gateway=absent      1
  _case "present-false is NOT on"                        connect_gateway=on          1

  echo "fixture C: the variable is on"
  ENV_RAW=$'HOSTNAME=pod-c\nMCPHUB_ENABLE_CONNECT_GATEWAY=True\nMCPHUB_DIALHOME_HUB_URL=wss://cp/x'
  _case "on is recognised case-insensitively"            connect_gateway=on          0
  _case "on is NOT off"                                  connect_gateway=off         1
  _case "on is NOT absent"                               connect_gateway=absent      1
  _case "a sibling gate is still absent"                 engine_driver_dispatch=absent 0
  _case "the full env var name is accepted as a key"     MCPHUB_ENABLE_CONNECT_GATEWAY=on 0

  echo "fixture D: a longer variable must not satisfy a shorter one"
  ENV_RAW=$'HOSTNAME=pod-d\nMCPHUB_ENABLE_CONNECT_GATEWAY_EXTRA=true'
  _case "CONNECT_GATEWAY_EXTRA does not match CONNECT_GATEWAY"   connect_gateway=absent      0

  _eq() { # $1 desc, $2 got, $3 want
    if [[ "$2" == "$3" ]]; then echo "  ok   $1"; else echo "  FAIL $1 -- expected '$3' got '$2'" >&2; fails=$((fails + 1)); fi
  }

  echo "fixture E: /config values (needs jq)"
  if command -v jq >/dev/null 2>&1; then
    CONFIG_OK=true
    CONFIG_JSON='{"mode":"cp","features":{"enableConnectGateway":false,"enableStandaloneGateway":true}}'
    _eq "a real false stays false (not absent-from-payload)" "$(cfg '.features.enableConnectGateway')" false
    _eq "a real true stays true"                              "$(cfg '.features.enableStandaloneGateway')" true
    _eq "a missing key is absent-from-payload"               "$(cfg '.features.dialHome.enabled')" absent-from-payload
    _eq "a gate not published on /config reads -"            "$(cfg '')" -
    CONFIG_OK=false
    _eq "unreadable /config reads ?"                         "$(cfg '.features.enableConnectGateway')" '?'
  else
    echo "  skip (jq not on PATH)"
  fi

  echo "fixture H: pod discovery"
  _eq "the pod selector is the chart's app name"  "${HUB_APP_NAME}" tp-cp-mcp-hub-webserver

  echo "fixture F: exit code"
  _eq "all passed and /config validated -> 0"      "$(final_rc 0 true)"  0
  _eq "all passed but /config unread -> BLIND 3"   "$(final_rc 0 false)" 3
  _eq "a real failure stays 1 even if /config unread" "$(final_rc 1 false)" 1
  _eq "a real failure with /config read -> 1"      "$(final_rc 1 true)"  1

  echo "fixture G: --json keeps stdout to the JSON document"
  ENV_RAW=$'HOSTNAME=pod-g'
  JSON=true
  _eq "an OK line does not reach stdout with --json" "$(check_expect connect_gateway=absent 2>/dev/null)" ""
  JSON=false
  _eq "an OK line is on stdout without --json"       "$(check_expect connect_gateway=absent 2>/dev/null)" "OK      connect_gateway is <ABSENT>"

  if [[ "${fails}" -eq 0 ]]; then
    echo "self-test: all cases passed"
    return 0
  fi
  echo "self-test: ${fails} case(s) failed" >&2
  return 1
}

if ${SELF_TEST}; then
  self_test
  exit $?
fi

command -v kubectl >/dev/null 2>&1 || { echo "BLIND: kubectl not on PATH" >&2; exit 3; }

# Every kubectl call is bounded. This script is meant to run unattended at the end of a
# deploy, where a wedged exec would otherwise hang the job with no output at all - and a
# hang is the one failure mode that produces neither a result nor an error. A timeout
# turns it into an empty answer, which the positive controls below then report as BLIND.
KUBECTL_TIMEOUT="${KUBECTL_TIMEOUT:-30}"
if command -v timeout >/dev/null 2>&1; then
  kube() { timeout "${KUBECTL_TIMEOUT}" kubectl "$@"; }
else
  kube() { kubectl "$@"; }
fi

# ── the pod ───────────────────────────────────────────────────────────────────────────
if [[ -z "${POD}" ]]; then
  # Newest first: after a helm upgrade the old pod can linger for a few seconds, and
  # reading the OLD pod is precisely the mistake this script exists to prevent.
  POD="$(kube get pods -n "${NAMESPACE}" \
        -l "app.kubernetes.io/name=${HUB_APP_NAME}" \
        --sort-by=.metadata.creationTimestamp \
        -o jsonpath='{.items[-1:].metadata.name}' 2>/dev/null || true)"
fi
if [[ -z "${POD}" ]]; then
  echo "BLIND: no pod labelled app.kubernetes.io/name=${HUB_APP_NAME} in namespace ${NAMESPACE}." >&2
  echo "  Pass -p <pod> if the Hub runs under a different label." >&2
  exit 3
fi

POD_START="$(kube get pod -n "${NAMESPACE}" "${POD}" -o jsonpath='{.status.startTime}' 2>/dev/null || true)"
POD_IMAGE="$(kube get pod -n "${NAMESPACE}" "${POD}" \
             -o jsonpath="{.spec.containers[?(@.name=='${CONTAINER}')].image}" 2>/dev/null || true)"

# ── consumer 1: the pod environment ───────────────────────────────────────────────────
ENV_RAW="$(kube exec -n "${NAMESPACE}" "${POD}" -c "${CONTAINER}" -- env 2>/dev/null || true)"

# POSITIVE CONTROL. Without it, an exec that failed and an exec that found no MCPHUB_*
# vars produce the same empty result - and "no MCPHUB_ vars" is a legitimate, expected
# state here, so the failure would read as a clean answer. HOSTNAME is set by the kubelet
# in every container, so its absence means the read itself did not work.
if ! grep -q '^HOSTNAME=' <<<"${ENV_RAW}"; then
  echo "BLIND: could not read the environment of ${NAMESPACE}/${POD} (container ${CONTAINER})." >&2
  echo "  The positive control (HOSTNAME) was missing, so an empty MCPHUB_* result here" >&2
  echo "  would mean 'the probe failed', not 'every flag is off'." >&2
  exit 3
fi

# ── consumer 2: the Hub's own /config ─────────────────────────────────────────────────
# Read from INSIDE the pod, so the answer is this Hub's and not some other route's. The
# image is a Node runtime and may carry neither curl nor wget, so node is the last resort
# and the one most likely to be there.
CONFIG_JSON=""
for probe in \
  "curl -sf --max-time 10 http://127.0.0.1:3000/api/mcp-hub/config" \
  "wget -qO- --timeout=10 http://127.0.0.1:3000/api/mcp-hub/config" \
  "node -e \"fetch('http://127.0.0.1:3000/api/mcp-hub/config').then(r=>r.text()).then(t=>process.stdout.write(t)).catch(e=>{console.error(e.message);process.exit(1)})\""
do
  CONFIG_JSON="$(kube exec -n "${NAMESPACE}" "${POD}" -c "${CONTAINER}" -- sh -c "${probe}" 2>/dev/null || true)"
  if [[ -n "${CONFIG_JSON}" ]]; then
    break
  fi
done

CONFIG_OK=true
if [[ -z "${CONFIG_JSON}" ]]; then
  CONFIG_OK=false
  echo "BLIND: /config could not be read from inside ${NAMESPACE}/${POD}." >&2
elif ! command -v jq >/dev/null 2>&1; then
  # Without jq the payload cannot be validated or compared, so it is unread, not "fine".
  CONFIG_OK=false
  echo "BLIND: jq is not on PATH, so /config cannot be validated." >&2
else
  # Positive control for the second consumer: `mode` is unconditional in the payload, so a
  # response that parses but has no `mode` is not the payload we think we are reading.
  if ! jq -e 'has("mode")' >/dev/null 2>&1 <<<"${CONFIG_JSON}"; then
    CONFIG_OK=false
    echo "BLIND: /config answered, but not with the Hub's config payload (no 'mode')." >&2
  fi
fi

# ── report ────────────────────────────────────────────────────────────────────────────
RC=0
declare -a ROWS=()
for key in "${FLAG_KEYS[@]}"; do
  var="$(flag_env "${key}")"
  state="$(env_state "${var}")"
  if [[ "${state}" == "set" ]]; then
    raw="$(env_value "${var}")"
    env_disp="${raw:-<empty>}"
  else
    env_disp="<ABSENT>"
    raw=""
  fi
  cfg_disp="$(cfg "$(flag_config_path "${key}")")"
  ROWS+=("${key}|${var}|${env_disp}|${cfg_disp}")

  # env vs /config cross-check, only where both are readable and boolean.
  if ${CONFIG_OK} && [[ "${cfg_disp}" == "true" || "${cfg_disp}" == "false" ]]; then
    expected_bool=false
    if [[ "$(printf '%s' "${raw}" | tr '[:upper:]' '[:lower:]' | tr -d '[:space:]')" == "true" ]]; then
      expected_bool=true
    fi
    if [[ "${cfg_disp}" != "${expected_bool}" ]]; then
      echo "MISMATCH: ${var} is ${env_disp} in the pod env but /config resolves it to ${cfg_disp}." >&2
      echo "  The usual cause is a pod that was not restarted after the value changed." >&2
      RC=1
    fi
  fi
done

if ${JSON}; then
  printf '{\n  "namespace": "%s",\n  "pod": "%s",\n  "podStartTime": "%s",\n  "image": "%s",\n  "configReadable": %s,\n  "flags": {\n' \
    "${NAMESPACE}" "${POD}" "${POD_START}" "${POD_IMAGE}" "${CONFIG_OK}"
  sep=""
  for row in "${ROWS[@]}"; do
    IFS='|' read -r k v e c <<<"${row}"
    printf '%s    "%s": { "env": "%s", "envValue": "%s", "config": "%s" }' \
      "${sep}" "${k}" "${v}" "${e}" "${c}"
    sep=$',\n'
  done
  printf '\n  }\n}\n'
else
  echo "pod         : ${NAMESPACE}/${POD}"
  echo "startTime   : ${POD_START:-unknown}   <- a result about a pod older than your change is a result about the old config"
  echo "image       : ${POD_IMAGE:-unknown}"
  if ${CONFIG_OK}; then
    echo "/config     : read from inside the pod (GET /api/mcp-hub/config)"
  else
    echo "/config     : NOT READABLE - the column below is '?' and proves nothing"
  fi
  echo
  printf '%-32s %-42s %-28s %s\n' "GATE" "ENV VAR" "POD ENV" "/config"
  printf '%-32s %-42s %-28s %s\n' "--------------------------------" \
    "------------------------------------------" "----------------------------" "-------"
  for row in "${ROWS[@]}"; do
    IFS='|' read -r k v e c <<<"${row}"
    printf '%-32s %-42s %-28s %s\n' "${k}" "${v}" "${e}" "${c}"
  done
  echo
  echo "<ABSENT> means the chart rendered no such variable. That is NOT the same as the"
  echo "string \"false\", and only this column can tell the two apart."
fi

# ── assertions ────────────────────────────────────────────────────────────────────────
for exp in "${EXPECTS[@]:-}"; do
  [[ -n "${exp}" ]] || continue
  check_expect "${exp}" || RC=1
done

exit "$(final_rc "${RC}" "${CONFIG_OK}")"
