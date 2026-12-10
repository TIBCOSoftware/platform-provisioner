#!/usr/bin/env bats
#
# PCP-26940: adjust-ingress.sh option 8 = OpenShift router.
#
# Option 8 must do everything option 2 does (CP, infra, o11y, the CoreDNS target and the Flogo/BW/SB routes stay on
# traefik) and in addition set the Data Plane route resources and the MCP Hub gateway's ingress in the automation
# recipe (05-tp-auto-deploy-dp.yaml). The GLOBAL ingress controller of the automation must stay traefik: it also names the
# Flogo/BW/SB routes and their endpoint checks (:443 on traefik). The other options must not set any of the new keys.
#
# These run the real script with the real yq against minimal stand-ins of the generated recipes.

bats_require_minimum_version 1.5.0

export PROJECT_ROOT="$(cd "$(dirname "${BATS_TEST_DIRNAME}")/../.." && pwd)"
ONPREM_DIR="${PROJECT_ROOT}/docs/recipes/automation/on-prem"
RECIPES="01-tp-on-prem 02-tp-cp-on-prem 03-tp-adjust-dns 05-tp-auto-deploy-dp 06-tp-o11y-stack 07-tp-bw5-stack"
NEW_KEYS="GUI_TP_AUTO_DP_ROUTE_INGRESS_CONTROLLER GUI_TP_AUTO_DP_ROUTE_CONTROLLER_SERVICE_DNS GUI_TP_AUTO_MCP_HUB_INGRESS_CONTROLLER GUI_TP_AUTO_MCP_HUB_INGRESS_CLASS_NAME GUI_TP_AUTO_MCP_HUB_FQDN_DOMAIN"

setup() {
  command -v yq >/dev/null 2>&1 || skip "yq is needed to run adjust-ingress.sh"
  WORK="$(mktemp -d)"
  for dir in opt2 opt8; do
    mkdir -p "${WORK}/${dir}"
    for r in ${RECIPES}; do
      printf 'meta:\n  guiEnv: {}\n' > "${WORK}/${dir}/${r}.yaml"
    done
  done
}

teardown() {
  [ -n "${WORK:-}" ] && rm -rf "${WORK}"
}

key() {  # key <dir> <recipe> <name>: the guiEnv value, "null" when unset
  yq eval ".meta.guiEnv.$3" "${WORK}/$1/$2.yaml"
}

@test "option 8: the Data Plane route resources and the MCP Hub gateway go to the OpenShift router" {
  cd "${WORK}/opt8"
  run "${ONPREM_DIR}/adjust-ingress.sh" 8
  [ "$status" -eq 0 ]
  # no port: the DP chart appends :80 and the CP API rejects a port
  [ "$(key opt8 05-tp-auto-deploy-dp GUI_TP_AUTO_DP_ROUTE_INGRESS_CONTROLLER)" = "openshiftRouter" ]
  [ "$(key opt8 05-tp-auto-deploy-dp GUI_TP_AUTO_DP_ROUTE_CONTROLLER_SERVICE_DNS)" = "router-internal-default.openshift-ingress.svc.cluster.local" ]
  [ "$(key opt8 05-tp-auto-deploy-dp GUI_TP_AUTO_MCP_HUB_INGRESS_CONTROLLER)" = "openshiftRouter" ]
  [ "$(key opt8 05-tp-auto-deploy-dp GUI_TP_AUTO_MCP_HUB_INGRESS_CLASS_NAME)" = "openshift-default" ]
  [ "$(key opt8 05-tp-auto-deploy-dp GUI_TP_AUTO_MCP_HUB_FQDN_DOMAIN)" = "apps-crc.testing" ]
}

@test "option 8: the global ingress controller of the automation stays traefik (Flogo/BW/SB routes and checks)" {
  cd "${WORK}/opt8"
  run "${ONPREM_DIR}/adjust-ingress.sh" 8
  [ "$status" -eq 0 ]
  [ "$(key opt8 05-tp-auto-deploy-dp GUI_TP_AUTO_INGRESS_CONTROLLER)" = "traefik" ]
  [ "$(key opt8 05-tp-auto-deploy-dp GUI_TP_AUTO_INGRESS_CONTROLLER_CLASS_NAME)" = "traefik" ]
  [ "$(key opt8 05-tp-auto-deploy-dp GUI_TP_INGRESS_CONTROLLER_SERVICE_NAME)" = "traefik" ]
  [ "$(key opt8 05-tp-auto-deploy-dp GUI_TP_INGRESS_CONTROLLER_SERVICE_PORT)" = "443:websecure" ]
}

@test "option 8: the apps domain follows OPENSHIFT_APPS_DOMAIN" {
  cd "${WORK}/opt8"
  OPENSHIFT_APPS_DOMAIN="apps.example.org" run "${ONPREM_DIR}/adjust-ingress.sh" 8
  [ "$status" -eq 0 ]
  [ "$(key opt8 05-tp-auto-deploy-dp GUI_TP_AUTO_MCP_HUB_FQDN_DOMAIN)" = "apps.example.org" ]
}

@test "option 8: CP and infra recipes are exactly what option 2 produces; 05 differs only by the new keys" {
  ( cd "${WORK}/opt2" && "${ONPREM_DIR}/adjust-ingress.sh" 2 >/dev/null )
  ( cd "${WORK}/opt8" && "${ONPREM_DIR}/adjust-ingress.sh" 8 >/dev/null )
  for r in 01-tp-on-prem 02-tp-cp-on-prem 03-tp-adjust-dns 06-tp-o11y-stack 07-tp-bw5-stack; do
    run diff "${WORK}/opt2/${r}.yaml" "${WORK}/opt8/${r}.yaml"
    [ "$status" -eq 0 ]
  done
  # 05: delete the new keys from the option-8 result and what is left is the option-2 result
  cp "${WORK}/opt8/05-tp-auto-deploy-dp.yaml" "${WORK}/05-without-new-keys.yaml"
  for k in ${NEW_KEYS}; do
    yq eval -i "del(.meta.guiEnv.${k})" "${WORK}/05-without-new-keys.yaml"
  done
  run diff "${WORK}/opt2/05-tp-auto-deploy-dp.yaml" "${WORK}/05-without-new-keys.yaml"
  [ "$status" -eq 0 ]
}

@test "option 2 (and 1) leave every new key unset" {
  cd "${WORK}/opt2"
  run "${ONPREM_DIR}/adjust-ingress.sh" 2
  [ "$status" -eq 0 ]
  for k in ${NEW_KEYS}; do
    [ "$(key opt2 05-tp-auto-deploy-dp "${k}")" = "null" ]
  done
  run "${ONPREM_DIR}/adjust-ingress.sh" 1
  [ "$status" -eq 0 ]
  for k in ${NEW_KEYS}; do
    [ "$(key opt2 05-tp-auto-deploy-dp "${k}")" = "null" ]
  done
}

@test "option 8 without the generated recipes is a no-op, not an error" {
  mkdir -p "${WORK}/empty"
  cd "${WORK}/empty"
  run "${ONPREM_DIR}/adjust-ingress.sh" 8
  [ "$status" -eq 0 ]
}

@test "9 is still rejected" {
  cd "${WORK}/opt8"
  run "${ONPREM_DIR}/adjust-ingress.sh" 9
  [ "$status" -eq 1 ]
  [[ "$output" == *"Invalid or missing option"* ]]
}
