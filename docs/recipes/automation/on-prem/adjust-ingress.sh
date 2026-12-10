#!/bin/bash

#
# Copyright 2025 Cloud Software Group, Inc.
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

#######################################
# adjust-ingress.sh: this script will adjust the recipe for the ingress/gateway implementation
# Globals:
#   OPENSHIFT_APPS_DOMAIN: (option 8 only) the OpenShift router's apps domain, default
#          apps-crc.testing. The MCP Hub gateway's public host is mcp-hub-<dp>.<apps domain>.
# Arguments:
#   0 - 8: the choice of the ingress implementation (1=nginx, 2=traefik, 3=nginx gateway
#          fabric, 4=haproxy, 5=istio gateway, 6=traefik gateway, 7=netscaler cpx gateway
#          controller, 8=openshift router, 0=exit). Any other non-empty value is rejected with
#          exit 1; no argument at all (or an empty one) opens the interactive menu.
#          8 does everything 2 does (the CP, infra and the Flogo/BW/SB routes stay on traefik)
#          and in addition registers the Data Plane with OpenShift-router route resources and
#          gives the MCP Hub gateway an OpenShift Route (PCP-26940). Use it on OpenShift only.
#          It needs the automation in CLI mode (GUI_TP_AUTO_USE_CLI=true): only the CLI path can
#          send route resources, and the GUI path stops before it launches a browser.
# Returns:
#   None
# Notes:
#   Run ./generate-recipe.sh first to generate the recipes this adjusts.
# Samples:
#   ./adjust-ingress.sh 2
#######################################

function adjust_ingress() {
  local choice="${1:-""}"
  while true; do
    if [[ -z $choice ]]; then
      echo "Please select an option:"
      echo "1. Adjust for nginx"
      echo "2. Adjust for traefik"
      echo "3. Adjust for nginx gateway fabric"
      echo "4. Adjust for haproxy"
      echo "5. Adjust for istio gateway"
      echo "6. Adjust for traefik gateway"
      echo "7. Adjust for netscaler cpx gateway controller"
      echo "8. Adjust for openshift router (CP on traefik; Data Plane routes and MCP Hub gateway on the OpenShift router; needs CLI mode)"
      echo "0. Exit"
      read -rp "Enter your choice (0-8): " choice
    fi

    case $choice in
      1)
        echo "Adjusting ingress for nginx..."
        _recipe_file_name="01-tp-on-prem.yaml"
        export TP_INGRESS_CLASS_NAME="nginx"
        if [[ -f "${_recipe_file_name}" ]]; then
          yq eval -i '(.meta.guiEnv.GUI_TP_INSTALL_NGINX_INGRESS = true)' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_INSTALL_TRAEFIK_INGRESS = false)' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_INSTALL_NGINX_GATEWAY = false)' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_INSTALL_HAPROXY_INGRESS = false)' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_INSTALL_ISTIO_GATEWAY = false)' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_INSTALL_TRAEFIK_GATEWAY = false)' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_PROVISIONER_UI_INGRESS_CLASSNAME = env(TP_INGRESS_CLASS_NAME))' "$_recipe_file_name"
        fi

        _recipe_file_name="02-tp-cp-on-prem.yaml"
        if [[ -f "${_recipe_file_name}" ]]; then
          yq eval -i '(.meta.guiEnv.GUI_CP_INGRESS_CLASSNAME = env(TP_INGRESS_CLASS_NAME))' "$_recipe_file_name"
        fi

        _recipe_file_name="03-tp-adjust-dns.yaml"
        export TP_INGRESS_SERVICE_NAME="ingress-nginx-controller.ingress-system.svc.cluster.local"
        if [[ -f "${_recipe_file_name}" ]]; then
          yq eval -i '(.meta.guiEnv.GUI_TARGET_SERVICE = env(TP_INGRESS_SERVICE_NAME))' "$_recipe_file_name"
        fi

        _recipe_file_name="05-tp-auto-deploy-dp.yaml"
        export TP_INGRESS_CONTROLLER_SERVICE_NAME="ingress-nginx-controller"
        export TP_INGRESS_CONTROLLER_SERVICE_NAMESPACE="ingress-system"
        export TP_INGRESS_CONTROLLER_SERVICE_PORT="443:https"
        if [[ -f "${_recipe_file_name}" ]]; then
          yq eval -i '(.meta.guiEnv.GUI_TP_AUTO_INGRESS_CONTROLLER = env(TP_INGRESS_CLASS_NAME))' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_AUTO_INGRESS_CONTROLLER_CLASS_NAME = env(TP_INGRESS_CLASS_NAME))' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_INGRESS_CONTROLLER_SERVICE_NAME = env(TP_INGRESS_CONTROLLER_SERVICE_NAME))' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_INGRESS_CONTROLLER_SERVICE_NAMESPACE = env(TP_INGRESS_CONTROLLER_SERVICE_NAMESPACE))' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_INGRESS_CONTROLLER_SERVICE_PORT = env(TP_INGRESS_CONTROLLER_SERVICE_PORT))' "$_recipe_file_name"
        fi

        _recipe_file_name="06-tp-o11y-stack.yaml"
        if [[ -f "${_recipe_file_name}" ]]; then
          yq eval -i '(.meta.guiEnv.GUI_TP_INGRESS_CLASS = env(TP_INGRESS_CLASS_NAME))' "$_recipe_file_name"
        fi

        _recipe_file_name="07-tp-bw5-stack.yaml"
        if [[ -f "${_recipe_file_name}" ]]; then
          yq eval -i '(.meta.guiEnv.GUI_TP_INGRESS_CLASS = env(TP_INGRESS_CLASS_NAME))' "$_recipe_file_name"
        fi

        break
        ;;
      2)
        echo "Adjusting ingress for traefik..."
        _recipe_file_name="01-tp-on-prem.yaml"
        export TP_INGRESS_CLASS_NAME="traefik"
        if [[ -f "${_recipe_file_name}" ]]; then
          yq eval -i '(.meta.guiEnv.GUI_TP_INSTALL_NGINX_INGRESS = false)' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_INSTALL_TRAEFIK_INGRESS = true)' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_INSTALL_NGINX_GATEWAY = false)' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_INSTALL_HAPROXY_INGRESS = false)' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_INSTALL_ISTIO_GATEWAY = false)' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_INSTALL_TRAEFIK_GATEWAY = false)' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_PROVISIONER_UI_INGRESS_CLASSNAME = env(TP_INGRESS_CLASS_NAME))' "$_recipe_file_name"
        fi

        _recipe_file_name="02-tp-cp-on-prem.yaml"
        if [[ -f "${_recipe_file_name}" ]]; then
          yq eval -i '(.meta.guiEnv.GUI_CP_INGRESS_CLASSNAME = env(TP_INGRESS_CLASS_NAME))' "$_recipe_file_name"
        fi

        _recipe_file_name="03-tp-adjust-dns.yaml"
        export TP_INGRESS_SERVICE_NAME="traefik.ingress-system.svc.cluster.local"
        if [[ -f "${_recipe_file_name}" ]]; then
          yq eval -i '(.meta.guiEnv.GUI_TARGET_SERVICE = env(TP_INGRESS_SERVICE_NAME))' "$_recipe_file_name"
        fi

        _recipe_file_name="05-tp-auto-deploy-dp.yaml"
        export TP_INGRESS_CONTROLLER_SERVICE_NAME="traefik"
        export TP_INGRESS_CONTROLLER_SERVICE_NAMESPACE="ingress-system"
        export TP_INGRESS_CONTROLLER_SERVICE_PORT="443:websecure"
        if [[ -f "${_recipe_file_name}" ]]; then
          yq eval -i '(.meta.guiEnv.GUI_TP_AUTO_INGRESS_CONTROLLER = env(TP_INGRESS_CLASS_NAME))' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_AUTO_INGRESS_CONTROLLER_CLASS_NAME = env(TP_INGRESS_CLASS_NAME))' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_INGRESS_CONTROLLER_SERVICE_NAME = env(TP_INGRESS_CONTROLLER_SERVICE_NAME))' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_INGRESS_CONTROLLER_SERVICE_NAMESPACE = env(TP_INGRESS_CONTROLLER_SERVICE_NAMESPACE))' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_INGRESS_CONTROLLER_SERVICE_PORT = env(TP_INGRESS_CONTROLLER_SERVICE_PORT))' "$_recipe_file_name"
        fi

        _recipe_file_name="06-tp-o11y-stack.yaml"
        if [[ -f "${_recipe_file_name}" ]]; then
          yq eval -i '(.meta.guiEnv.GUI_TP_INGRESS_CLASS = env(TP_INGRESS_CLASS_NAME))' "$_recipe_file_name"
        fi

        _recipe_file_name="07-tp-bw5-stack.yaml"
        if [[ -f "${_recipe_file_name}" ]]; then
          yq eval -i '(.meta.guiEnv.GUI_TP_INGRESS_CLASS = env(TP_INGRESS_CLASS_NAME))' "$_recipe_file_name"
        fi

        break
        ;;
      3)
        echo "Adjusting ingress for nginx gateway fabric..."
        _recipe_file_name="01-tp-on-prem.yaml"
        export TP_GATEWAY_NAME="nginx-gateway"
        export TP_AUTO_INGRESS_CONTROLLER="nginx"
        if [[ -f "${_recipe_file_name}" ]]; then
          yq eval -i '(.meta.guiEnv.GUI_TP_INSTALL_NGINX_INGRESS = false)' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_INSTALL_TRAEFIK_INGRESS = false)' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_INSTALL_NGINX_GATEWAY = true)' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_INSTALL_TRAEFIK_GATEWAY = false)' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_INGRESS_OBJECT = "gateway")' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_GATEWAY_NAME = env(TP_GATEWAY_NAME))' "$_recipe_file_name"
        fi

        _recipe_file_name="02-tp-cp-on-prem.yaml"
        if [[ -f "${_recipe_file_name}" ]]; then
          yq eval -i '(.meta.guiEnv.GUI_TP_GATEWAY_NAME = env(TP_GATEWAY_NAME))' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_INGRESS_OBJECT = "gateway")' "$_recipe_file_name"
        fi

        _recipe_file_name="03-tp-adjust-dns.yaml"
        export TP_INGRESS_SERVICE_NAME="nginx-gateway-nginx.ingress-system.svc.cluster.local"
        if [[ -f "${_recipe_file_name}" ]]; then
          yq eval -i '(.meta.guiEnv.GUI_TARGET_SERVICE = env(TP_INGRESS_SERVICE_NAME))' "$_recipe_file_name"
        fi

        _recipe_file_name="05-tp-auto-deploy-dp.yaml"
        export TP_INGRESS_CONTROLLER_SERVICE_NAME="nginx-gateway-nginx"
        export TP_INGRESS_CONTROLLER_SERVICE_NAMESPACE="ingress-system"
        export TP_INGRESS_CONTROLLER_SERVICE_PORT="443:https"
        if [[ -f "${_recipe_file_name}" ]]; then
          yq eval -i '(.meta.guiEnv.GUI_TP_INGRESS_CONTROLLER_SERVICE_NAME = env(TP_INGRESS_CONTROLLER_SERVICE_NAME))' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_INGRESS_CONTROLLER_SERVICE_NAMESPACE = env(TP_INGRESS_CONTROLLER_SERVICE_NAMESPACE))' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_INGRESS_CONTROLLER_SERVICE_PORT = env(TP_INGRESS_CONTROLLER_SERVICE_PORT))' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_AUTO_INGRESS_OBJECT = "gateway")' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_AUTO_INGRESS_CONTROLLER = env(TP_AUTO_INGRESS_CONTROLLER))' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_AUTO_GATEWAY_NAME = env(TP_GATEWAY_NAME))' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_AUTO_GATEWAY_NAMESPACE = env(TP_INGRESS_CONTROLLER_SERVICE_NAMESPACE))' "$_recipe_file_name"
        fi

        _recipe_file_name="06-tp-o11y-stack.yaml"
        export TP_O11Y_INGRESS_GATEWAY_SELECTION="gateway"
        if [[ -f "${_recipe_file_name}" ]]; then
          yq eval -i '(.meta.guiEnv.GUI_TP_GATEWAY_NAME = env(TP_GATEWAY_NAME))' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_O11Y_INGRESS_GATEWAY_SELECTION = env(TP_O11Y_INGRESS_GATEWAY_SELECTION))' "$_recipe_file_name"
        fi

        _recipe_file_name="07-tp-bw5-stack.yaml"
        if [[ -f "${_recipe_file_name}" ]]; then
          yq eval -i '(.meta.guiEnv.GUI_TP_INGRESS_OBJECT = "gateway")' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_GATEWAY_NAME = env(TP_GATEWAY_NAME))' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_INGRESS_GATEWAY_NAMESPACE = env(TP_INGRESS_CONTROLLER_SERVICE_NAMESPACE))' "$_recipe_file_name"
        fi

        break
        ;;
      4)
        echo "Adjusting ingress for haproxy..."
        _recipe_file_name="01-tp-on-prem.yaml"
        export TP_INGRESS_CLASS_NAME="haproxy"
        if [[ -f "${_recipe_file_name}" ]]; then
          yq eval -i '(.meta.guiEnv.GUI_TP_INSTALL_NGINX_INGRESS = false)' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_INSTALL_TRAEFIK_INGRESS = false)' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_INSTALL_NGINX_GATEWAY = false)' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_INSTALL_HAPROXY_INGRESS = true)' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_INSTALL_ISTIO_GATEWAY = false)' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_INSTALL_TRAEFIK_GATEWAY = false)' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_PROVISIONER_UI_INGRESS_CLASSNAME = env(TP_INGRESS_CLASS_NAME))' "$_recipe_file_name"
        fi

        _recipe_file_name="02-tp-cp-on-prem.yaml"
        if [[ -f "${_recipe_file_name}" ]]; then
          yq eval -i '(.meta.guiEnv.GUI_CP_INGRESS_CLASSNAME = env(TP_INGRESS_CLASS_NAME))' "$_recipe_file_name"
        fi

        _recipe_file_name="03-tp-adjust-dns.yaml"
        export TP_INGRESS_SERVICE_NAME="haproxy-ingress-kubernetes-ingress.ingress-system.svc.cluster.local"
        if [[ -f "${_recipe_file_name}" ]]; then
          yq eval -i '(.meta.guiEnv.GUI_TARGET_SERVICE = env(TP_INGRESS_SERVICE_NAME))' "$_recipe_file_name"
        fi

        _recipe_file_name="05-tp-auto-deploy-dp.yaml"
        export TP_INGRESS_CONTROLLER_SERVICE_NAME="haproxy-ingress-kubernetes-ingress"
        export TP_INGRESS_CONTROLLER_SERVICE_NAMESPACE="ingress-system"
        export TP_INGRESS_CONTROLLER_SERVICE_PORT="443:https"
        if [[ -f "${_recipe_file_name}" ]]; then
          yq eval -i '(.meta.guiEnv.GUI_TP_AUTO_INGRESS_CONTROLLER = env(TP_INGRESS_CLASS_NAME))' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_AUTO_INGRESS_CONTROLLER_CLASS_NAME = env(TP_INGRESS_CLASS_NAME))' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_INGRESS_CONTROLLER_SERVICE_NAME = env(TP_INGRESS_CONTROLLER_SERVICE_NAME))' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_INGRESS_CONTROLLER_SERVICE_NAMESPACE = env(TP_INGRESS_CONTROLLER_SERVICE_NAMESPACE))' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_INGRESS_CONTROLLER_SERVICE_PORT = env(TP_INGRESS_CONTROLLER_SERVICE_PORT))' "$_recipe_file_name"
        fi

        _recipe_file_name="06-tp-o11y-stack.yaml"
        if [[ -f "${_recipe_file_name}" ]]; then
          yq eval -i '(.meta.guiEnv.GUI_TP_INGRESS_CLASS = env(TP_INGRESS_CLASS_NAME))' "$_recipe_file_name"
        fi

        _recipe_file_name="07-tp-bw5-stack.yaml"
        if [[ -f "${_recipe_file_name}" ]]; then
          yq eval -i '(.meta.guiEnv.GUI_TP_INGRESS_CLASS = env(TP_INGRESS_CLASS_NAME))' "$_recipe_file_name"
        fi

        break
        ;;
      5) 
        echo "Adjusting ingress for istio gateway..."
        _recipe_file_name="01-tp-on-prem.yaml"
        export TP_GATEWAY_NAME="istio-gateway"
        export TP_AUTO_INGRESS_CONTROLLER="Istio"
        if [[ -f "${_recipe_file_name}" ]]; then
          yq eval -i '(.meta.guiEnv.GUI_TP_INSTALL_NGINX_INGRESS = false)' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_INSTALL_TRAEFIK_INGRESS = false)' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_INSTALL_NGINX_GATEWAY = false)' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_INSTALL_HAPROXY_INGRESS = false)' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_INSTALL_ISTIO_GATEWAY = true)' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_INSTALL_TRAEFIK_GATEWAY = false)' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_INGRESS_OBJECT = "gateway")' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_GATEWAY_NAME = env(TP_GATEWAY_NAME))' "$_recipe_file_name"
        fi

        _recipe_file_name="02-tp-cp-on-prem.yaml"
        if [[ -f "${_recipe_file_name}" ]]; then
          yq eval -i '(.meta.guiEnv.GUI_TP_GATEWAY_NAME = env(TP_GATEWAY_NAME))' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_INGRESS_OBJECT = "gateway")' "$_recipe_file_name"
        fi

        _recipe_file_name="03-tp-adjust-dns.yaml"
        export TP_INGRESS_SERVICE_NAME="istio-gateway-istio.ingress-system.svc.cluster.local"
        if [[ -f "${_recipe_file_name}" ]]; then
          yq eval -i '(.meta.guiEnv.GUI_TARGET_SERVICE = env(TP_INGRESS_SERVICE_NAME))' "$_recipe_file_name"
        fi

        _recipe_file_name="05-tp-auto-deploy-dp.yaml"
        export TP_INGRESS_CONTROLLER_SERVICE_NAME="istio-gateway-istio"
        export TP_INGRESS_CONTROLLER_SERVICE_NAMESPACE="ingress-system"
        export TP_INGRESS_CONTROLLER_SERVICE_PORT="443:https"
        if [[ -f "${_recipe_file_name}" ]]; then
          yq eval -i '(.meta.guiEnv.GUI_TP_INGRESS_CONTROLLER_SERVICE_NAME = env(TP_INGRESS_CONTROLLER_SERVICE_NAME))' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_INGRESS_CONTROLLER_SERVICE_NAMESPACE = env(TP_INGRESS_CONTROLLER_SERVICE_NAMESPACE))' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_INGRESS_CONTROLLER_SERVICE_PORT = env(TP_INGRESS_CONTROLLER_SERVICE_PORT))' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_AUTO_INGRESS_OBJECT = "gateway")' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_AUTO_INGRESS_CONTROLLER = env(TP_AUTO_INGRESS_CONTROLLER))' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_AUTO_GATEWAY_NAME = env(TP_GATEWAY_NAME))' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_AUTO_GATEWAY_NAMESPACE = env(TP_INGRESS_CONTROLLER_SERVICE_NAMESPACE))' "$_recipe_file_name"
        fi

        _recipe_file_name="06-tp-o11y-stack.yaml"
        export TP_O11Y_INGRESS_GATEWAY_SELECTION="gateway"
        if [[ -f "${_recipe_file_name}" ]]; then
          yq eval -i '(.meta.guiEnv.GUI_TP_GATEWAY_NAME = env(TP_GATEWAY_NAME))' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_O11Y_INGRESS_GATEWAY_SELECTION = env(TP_O11Y_INGRESS_GATEWAY_SELECTION))' "$_recipe_file_name"
        fi

        _recipe_file_name="07-tp-bw5-stack.yaml"
        if [[ -f "${_recipe_file_name}" ]]; then
          yq eval -i '(.meta.guiEnv.GUI_TP_INGRESS_OBJECT = "gateway")' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_GATEWAY_NAME = env(TP_GATEWAY_NAME))' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_INGRESS_GATEWAY_NAMESPACE = env(TP_INGRESS_CONTROLLER_SERVICE_NAMESPACE))' "$_recipe_file_name"
        fi

        break
        ;;
      6)
        echo "Adjusting ingress for traefik gateway..."
        _recipe_file_name="01-tp-on-prem.yaml"
        export TP_GATEWAY_NAME="traefik-gateway"
        export TP_AUTO_INGRESS_CONTROLLER="traefik"
        if [[ -f "${_recipe_file_name}" ]]; then
          yq eval -i '(.meta.guiEnv.GUI_TP_INSTALL_NGINX_INGRESS = false)' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_INSTALL_TRAEFIK_INGRESS = false)' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_INSTALL_NGINX_GATEWAY = false)' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_INSTALL_HAPROXY_INGRESS = false)' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_INSTALL_ISTIO_GATEWAY = false)' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_INSTALL_TRAEFIK_GATEWAY = true)' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_INGRESS_OBJECT = "gateway")' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_GATEWAY_NAME = env(TP_GATEWAY_NAME))' "$_recipe_file_name"
        fi

        _recipe_file_name="02-tp-cp-on-prem.yaml"
        if [[ -f "${_recipe_file_name}" ]]; then
          yq eval -i '(.meta.guiEnv.GUI_TP_GATEWAY_NAME = env(TP_GATEWAY_NAME))' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_INGRESS_OBJECT = "gateway")' "$_recipe_file_name"
        fi

        _recipe_file_name="03-tp-adjust-dns.yaml"
        export TP_INGRESS_SERVICE_NAME="traefik-gateway.ingress-system.svc.cluster.local"
        if [[ -f "${_recipe_file_name}" ]]; then
          yq eval -i '(.meta.guiEnv.GUI_TARGET_SERVICE = env(TP_INGRESS_SERVICE_NAME))' "$_recipe_file_name"
        fi

        _recipe_file_name="05-tp-auto-deploy-dp.yaml"
        export TP_INGRESS_CONTROLLER_SERVICE_NAME="traefik-gateway"
        export TP_INGRESS_CONTROLLER_SERVICE_NAMESPACE="ingress-system"
        export TP_INGRESS_CONTROLLER_SERVICE_PORT="8443:websecure"
        if [[ -f "${_recipe_file_name}" ]]; then
          yq eval -i '(.meta.guiEnv.GUI_TP_INGRESS_CONTROLLER_SERVICE_NAME = env(TP_INGRESS_CONTROLLER_SERVICE_NAME))' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_INGRESS_CONTROLLER_SERVICE_NAMESPACE = env(TP_INGRESS_CONTROLLER_SERVICE_NAMESPACE))' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_INGRESS_CONTROLLER_SERVICE_PORT = env(TP_INGRESS_CONTROLLER_SERVICE_PORT))' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_AUTO_INGRESS_OBJECT = "gateway")' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_AUTO_INGRESS_CONTROLLER = env(TP_AUTO_INGRESS_CONTROLLER))' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_AUTO_GATEWAY_NAME = env(TP_GATEWAY_NAME))' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_AUTO_GATEWAY_NAMESPACE = env(TP_INGRESS_CONTROLLER_SERVICE_NAMESPACE))' "$_recipe_file_name"
        fi

        _recipe_file_name="06-tp-o11y-stack.yaml"
        export TP_O11Y_INGRESS_GATEWAY_SELECTION="gateway"
        if [[ -f "${_recipe_file_name}" ]]; then
          yq eval -i '(.meta.guiEnv.GUI_TP_GATEWAY_NAME = env(TP_GATEWAY_NAME))' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_O11Y_INGRESS_GATEWAY_SELECTION = env(TP_O11Y_INGRESS_GATEWAY_SELECTION))' "$_recipe_file_name"
        fi

        _recipe_file_name="07-tp-bw5-stack.yaml"
        if [[ -f "${_recipe_file_name}" ]]; then
          yq eval -i '(.meta.guiEnv.GUI_TP_INGRESS_OBJECT = "gateway")' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_GATEWAY_NAME = env(TP_GATEWAY_NAME))' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_INGRESS_GATEWAY_NAMESPACE = env(TP_INGRESS_CONTROLLER_SERVICE_NAMESPACE))' "$_recipe_file_name"
        fi

        break
        ;;
      7)
        echo "Adjusting ingress for netscaler cpx gateway controller..."
        # NOTE: NetScaler CPX gateway controller chart is NOT yet wired into tp-base-on-prem.yaml
        # (PCP-18628 only added it to deploy-tp-eks.yaml for EKS). For on-prem usage you must
        # install netscaler-cpx-with-gateway-controller manually before selecting this option.
        _recipe_file_name="01-tp-on-prem.yaml"
        export TP_GATEWAY_NAME="netscalercpx-gateway"
        export TP_AUTO_INGRESS_CONTROLLER="netscaler"
        if [[ -f "${_recipe_file_name}" ]]; then
          yq eval -i '(.meta.guiEnv.GUI_TP_INSTALL_NGINX_INGRESS = false)' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_INSTALL_TRAEFIK_INGRESS = false)' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_INSTALL_NGINX_GATEWAY = false)' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_INSTALL_HAPROXY_INGRESS = false)' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_INSTALL_ISTIO_GATEWAY = false)' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_INSTALL_TRAEFIK_GATEWAY = false)' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_INGRESS_OBJECT = "gateway")' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_GATEWAY_NAME = env(TP_GATEWAY_NAME))' "$_recipe_file_name"
        fi

        _recipe_file_name="02-tp-cp-on-prem.yaml"
        if [[ -f "${_recipe_file_name}" ]]; then
          yq eval -i '(.meta.guiEnv.GUI_TP_GATEWAY_NAME = env(TP_GATEWAY_NAME))' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_INGRESS_OBJECT = "gateway")' "$_recipe_file_name"
        fi

        _recipe_file_name="03-tp-adjust-dns.yaml"
        export TP_INGRESS_SERVICE_NAME="cpx-gateway-controller-cpx-service.ingress-system.svc.cluster.local"
        if [[ -f "${_recipe_file_name}" ]]; then
          yq eval -i '(.meta.guiEnv.GUI_TARGET_SERVICE = env(TP_INGRESS_SERVICE_NAME))' "$_recipe_file_name"
        fi

        _recipe_file_name="05-tp-auto-deploy-dp.yaml"
        export TP_INGRESS_CONTROLLER_SERVICE_NAME="cpx-gateway-controller-cpx-service"
        export TP_INGRESS_CONTROLLER_SERVICE_NAMESPACE="ingress-system"
        export TP_INGRESS_CONTROLLER_SERVICE_PORT="443:https"
        if [[ -f "${_recipe_file_name}" ]]; then
          yq eval -i '(.meta.guiEnv.GUI_TP_INGRESS_CONTROLLER_SERVICE_NAME = env(TP_INGRESS_CONTROLLER_SERVICE_NAME))' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_INGRESS_CONTROLLER_SERVICE_NAMESPACE = env(TP_INGRESS_CONTROLLER_SERVICE_NAMESPACE))' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_INGRESS_CONTROLLER_SERVICE_PORT = env(TP_INGRESS_CONTROLLER_SERVICE_PORT))' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_AUTO_INGRESS_OBJECT = "gateway")' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_AUTO_INGRESS_CONTROLLER = env(TP_AUTO_INGRESS_CONTROLLER))' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_AUTO_GATEWAY_NAME = env(TP_GATEWAY_NAME))' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_AUTO_GATEWAY_NAMESPACE = env(TP_INGRESS_CONTROLLER_SERVICE_NAMESPACE))' "$_recipe_file_name"
        fi

        _recipe_file_name="06-tp-o11y-stack.yaml"
        export TP_O11Y_INGRESS_GATEWAY_SELECTION="gateway"
        if [[ -f "${_recipe_file_name}" ]]; then
          yq eval -i '(.meta.guiEnv.GUI_TP_GATEWAY_NAME = env(TP_GATEWAY_NAME))' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_O11Y_INGRESS_GATEWAY_SELECTION = env(TP_O11Y_INGRESS_GATEWAY_SELECTION))' "$_recipe_file_name"
        fi

        _recipe_file_name="07-tp-bw5-stack.yaml"
        if [[ -f "${_recipe_file_name}" ]]; then
          yq eval -i '(.meta.guiEnv.GUI_TP_INGRESS_OBJECT = "gateway")' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_GATEWAY_NAME = env(TP_GATEWAY_NAME))' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_INGRESS_GATEWAY_NAMESPACE = env(TP_INGRESS_CONTROLLER_SERVICE_NAMESPACE))' "$_recipe_file_name"
        fi

        break
        ;;
      8)
        # PCP-26940: OpenShift. Everything option 2 does (the CP, infra, o11y, the CoreDNS target and the Flogo/BW/SB routes
        # stay on traefik), plus: the Data Plane is registered through the CP API with OpenShift-router route resources, so
        # its capabilities render Routes, and the MCP Hub gateway's ingress is an OpenShift Route. The global
        # TP_AUTO_INGRESS_CONTROLLER stays traefik on purpose: it also names the Flogo/BW/SB routes and their endpoint checks.
        adjust_ingress 2
        echo "Adjusting for the openshift router (Data Plane routes and the MCP Hub gateway)..."
        _recipe_file_name="05-tp-auto-deploy-dp.yaml"
        export TP_OPENSHIFT_INGRESS_CONTROLLER="openshiftRouter"
        export TP_OPENSHIFT_INGRESS_CLASS_NAME="openshift-default"
        # no port: the DP chart appends :80 and the CP API rejects a port
        export TP_OPENSHIFT_ROUTER_SERVICE_DNS="router-internal-default.openshift-ingress.svc.cluster.local"
        export TP_OPENSHIFT_APPS_DOMAIN="${OPENSHIFT_APPS_DOMAIN:-apps-crc.testing}"
        if [[ -f "${_recipe_file_name}" ]]; then
          yq eval -i '(.meta.guiEnv.GUI_TP_AUTO_DP_ROUTE_INGRESS_CONTROLLER = env(TP_OPENSHIFT_INGRESS_CONTROLLER))' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_AUTO_DP_ROUTE_CONTROLLER_SERVICE_DNS = env(TP_OPENSHIFT_ROUTER_SERVICE_DNS))' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_AUTO_MCP_HUB_INGRESS_CONTROLLER = env(TP_OPENSHIFT_INGRESS_CONTROLLER))' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_AUTO_MCP_HUB_INGRESS_CLASS_NAME = env(TP_OPENSHIFT_INGRESS_CLASS_NAME))' "$_recipe_file_name"
          yq eval -i '(.meta.guiEnv.GUI_TP_AUTO_MCP_HUB_FQDN_DOMAIN = env(TP_OPENSHIFT_APPS_DOMAIN))' "$_recipe_file_name"
        fi

        break
        ;;
      0)
        echo "Exiting..."
        break
        ;;
      *)
        # PCP-24040: exit rather than loop; exit, not break (see run.sh).
        echo "Invalid or missing option: '${choice}' - aborting." >&2
        exit 1
        ;;
    esac
  done
}

# main function
function main() {
  adjust_ingress "$@"
}

main "$@"

