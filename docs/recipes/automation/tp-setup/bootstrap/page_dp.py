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

from pathlib import Path
from utils.util import Util
from utils.env import ENV
from utils.color_logger import ColorLogger
from page_object.po_user_management import PageObjectUserManagement
from page_object.po_auth import PageObjectAuth
from page_object.po_dataplane import PageObjectDataPlane
from page_object.po_dp_config import PageObjectDataPlaneConfiguration
from page_object.po_dp_activespace import PageObjectDataPlaneActiveSpaces
from page_object.po_dp_bwce import PageObjectDataPlaneBWCE
from page_object.po_dp_ems import PageObjectDataPlaneEMS
from page_object.po_dp_flogo import PageObjectDataPlaneFlogo
from page_object.po_dp_pulsar import PageObjectDataPlanePulsar
from page_object.po_dp_tibcohub import PageObjectDataPlaneTibcoHub
from page_object.po_dp_springboot import PageObjectDataPlaneSpringBoot

if __name__ == "__main__":
    ENV.pre_check()

    # Fail fast before the browser is launched: a capability can only be provisioned inside a
    # Data Plane, so enabling one while creating no Data Plane can never succeed. Running on
    # would silently skip every capability and still exit 0.
    capability_findings = ENV.check_capabilities_require_dataplane()
    if capability_findings:
        # finding["setting"] is the variable the user can actually set; for a capability with no
        # GUI variable (Pulsar) that IS the python flag, so the parenthetical is dropped rather
        # than printing the same name twice.
        capability_lines = "\n".join(
            f"  - {finding['setting']}=true" +
            ("" if finding["setting"] == finding["flag"] else f" (python flag {finding['flag']})")
            for finding in capability_findings
        )
        ColorLogger.critical(
            "Capability provisioning was requested, but this run creates no Data Plane.\n"
            f"{capability_lines}\n"
            # State only what is known here: TP_AUTO_IS_CREATE_DP evaluated false, which covers
            # unset and malformed as well as an explicit false, so do not assert a value for
            # GUI_TP_AUTO_ENABLE_DP. Naming it as the usual source still points at the right knob.
            "  - TP_AUTO_IS_CREATE_DP is false (normally set from GUI_TP_AUTO_ENABLE_DP), "
            f"so Data Plane '{ENV.TP_AUTO_K8S_DP_NAME}' will not be created.\n"
            "A capability is provisioned inside a Data Plane, so the above can never be satisfied.\n"
            "To fix this, either:\n"
            f"  (a) set GUI_TP_AUTO_ENABLE_DP=true to create Data Plane '{ENV.TP_AUTO_K8S_DP_NAME}', "
            "then deploy the capability, or\n"
            "  (b) set the above capability flag(s) to false to run without capabilities.\n"
            "No Data Plane or capability was modified."
        )
        Util.exit_error(
            # Same rule as the banner above: assert only TP_AUTO_IS_CREATE_DP, never a value for
            # GUI_TP_AUTO_ENABLE_DP, which this process cannot observe.
            "Capability flag(s) enabled while TP_AUTO_IS_CREATE_DP is false: "
            f"{', '.join(finding['setting'] for finding in capability_findings)}"
        )

    # Fail fast before the browser is launched (PCP-26940): route resources are sent by the CLI registration only.
    route_resources_finding = ENV.check_dp_route_resources_need_cli()
    if route_resources_finding:
        ColorLogger.critical(route_resources_finding)
        Util.exit_error(route_resources_finding)

    page = Util.browser_launch()
    try:
        po_auth = PageObjectAuth(page)
        po_dp = PageObjectDataPlane(page)
        po_dp_config = PageObjectDataPlaneConfiguration(page)
        po_auth.login()
        po_auth.login_check()

        po_user_management = PageObjectUserManagement(page)
        po_user_management.set_user_permission()

        # config global dataplane
        po_dp_config.o11y_config_dataplane_resource(ENV.TP_AUTO_DP_NAME_GLOBAL)
        po_dp_config.o11y_config_activation(ENV.TP_AUTO_DP_NAME_GLOBAL)

        if ENV.TP_AUTO_IS_CREATE_DP:
            # for create dataplane and config dataplane resources
            po_dp.goto_left_navbar_dataplane()
            po_dp.k8s_create_dataplane(ENV.TP_AUTO_K8S_DP_NAME)
            po_dp.goto_dataplane(ENV.TP_AUTO_K8S_DP_NAME)
            po_dp_config.goto_dataplane_config()
            po_dp_config.dp_config_resources_storage(ENV.TP_AUTO_K8S_DP_NAME)
            if ENV.TP_AUTO_INGRESS_OBJECT == "gateway":
                if ENV.TP_AUTO_IS_PROVISION_FLOGO:
                    po_dp_config.dp_config_resources_gateway(
                        ENV.TP_AUTO_K8S_DP_NAME,
                        ENV.TP_AUTO_GATEWAY_CONTROLLER, ENV.TP_AUTO_GATEWAY_CONTROLLER_FLOGO,
                        ENV.TP_AUTO_GATEWAY_NAME, ENV.TP_AUTO_GATEWAY_NAMESPACE, ENV.TP_AUTO_FQDN_FLOGO
                    )
                if ENV.TP_AUTO_IS_PROVISION_BWCE:
                    po_dp_config.dp_config_resources_gateway(
                        ENV.TP_AUTO_K8S_DP_NAME,
                        ENV.TP_AUTO_GATEWAY_CONTROLLER, ENV.TP_AUTO_GATEWAY_CONTROLLER_BWCE,
                        ENV.TP_AUTO_GATEWAY_NAME, ENV.TP_AUTO_GATEWAY_NAMESPACE, ENV.TP_AUTO_FQDN_BWCE
                    )
                if ENV.TP_AUTO_IS_PROVISION_BW5CE:
                    po_dp_config.dp_config_resources_gateway(
                        ENV.TP_AUTO_K8S_DP_NAME,
                        ENV.TP_AUTO_GATEWAY_CONTROLLER, ENV.TP_AUTO_GATEWAY_CONTROLLER_BW5CE,
                        ENV.TP_AUTO_GATEWAY_NAME, ENV.TP_AUTO_GATEWAY_NAMESPACE, ENV.TP_AUTO_FQDN_BW5CE
                    )
                if ENV.TP_AUTO_IS_PROVISION_TIBCOHUB:
                    po_dp_config.dp_config_resources_gateway(
                        ENV.TP_AUTO_K8S_DP_NAME,
                        ENV.TP_AUTO_GATEWAY_CONTROLLER, ENV.TP_AUTO_GATEWAY_CONTROLLER_TIBCOHUB,
                        ENV.TP_AUTO_GATEWAY_NAME, ENV.TP_AUTO_GATEWAY_NAMESPACE, ENV.TP_AUTO_FQDN_TIBCOHUB
                    )
                if ENV.TP_AUTO_IS_PROVISION_SPRINGBOOT:
                    po_dp_config.dp_config_resources_gateway(
                        ENV.TP_AUTO_K8S_DP_NAME,
                        ENV.TP_AUTO_GATEWAY_CONTROLLER, ENV.TP_AUTO_GATEWAY_CONTROLLER_SPRINGBOOT,
                        ENV.TP_AUTO_GATEWAY_NAME, ENV.TP_AUTO_GATEWAY_NAMESPACE, ENV.TP_AUTO_FQDN_SPRINGBOOT
                    )
            else:
                if ENV.TP_AUTO_IS_PROVISION_FLOGO:
                    po_dp_config.dp_config_resources_ingress(
                        ENV.TP_AUTO_K8S_DP_NAME,
                        ENV.TP_AUTO_INGRESS_CONTROLLER, ENV.TP_AUTO_INGRESS_CONTROLLER_FLOGO,
                        ENV.TP_AUTO_INGRESS_CONTROLLER_CLASS_NAME, ENV.TP_AUTO_FQDN_FLOGO
                    )
                if ENV.TP_AUTO_IS_PROVISION_BWCE:
                    po_dp_config.dp_config_resources_ingress(
                        ENV.TP_AUTO_K8S_DP_NAME,
                        ENV.TP_AUTO_INGRESS_CONTROLLER, ENV.TP_AUTO_INGRESS_CONTROLLER_BWCE,
                        ENV.TP_AUTO_INGRESS_CONTROLLER_CLASS_NAME, ENV.TP_AUTO_FQDN_BWCE
                    )
                if ENV.TP_AUTO_IS_PROVISION_BW5CE:
                    po_dp_config.dp_config_resources_ingress(
                        ENV.TP_AUTO_K8S_DP_NAME,
                        ENV.TP_AUTO_INGRESS_CONTROLLER, ENV.TP_AUTO_INGRESS_CONTROLLER_BW5CE,
                        ENV.TP_AUTO_INGRESS_CONTROLLER_CLASS_NAME, ENV.TP_AUTO_FQDN_BW5CE
                    )
                if ENV.TP_AUTO_IS_PROVISION_TIBCOHUB:
                    po_dp_config.dp_config_resources_ingress(
                        ENV.TP_AUTO_K8S_DP_NAME,
                        ENV.TP_AUTO_INGRESS_CONTROLLER, ENV.TP_AUTO_INGRESS_CONTROLLER_TIBCOHUB,
                        ENV.TP_AUTO_INGRESS_CONTROLLER_CLASS_NAME, ENV.TP_AUTO_FQDN_TIBCOHUB
                    )
                if ENV.TP_AUTO_IS_PROVISION_SPRINGBOOT:
                    po_dp_config.dp_config_resources_ingress(
                        ENV.TP_AUTO_K8S_DP_NAME,
                        ENV.TP_AUTO_INGRESS_CONTROLLER, ENV.TP_AUTO_INGRESS_CONTROLLER_SPRINGBOOT,
                        ENV.TP_AUTO_INGRESS_CONTROLLER_CLASS_NAME, ENV.TP_AUTO_FQDN_SPRINGBOOT
                    )
            # Note: Will switch to global dataplane configuration, remove config dataplane level o11y
            # po_dp_config.o11y_config_dataplane_resource(ENV.TP_AUTO_K8S_DP_NAME)
            po_dp_config.o11y_config_switch_to_global(ENV.TP_AUTO_K8S_DP_NAME)
            po_dp_config.o11y_config_activation(ENV.TP_AUTO_K8S_DP_NAME)

            # for provision Flogo capability, connector, app, and start app
            if ENV.TP_AUTO_IS_PROVISION_FLOGO:
                po_dp_flogo = PageObjectDataPlaneFlogo(page)
                po_dp_flogo.goto_left_navbar_dataplane()
                po_dp_flogo.goto_dataplane(ENV.TP_AUTO_K8S_DP_NAME)

                po_dp_flogo.flogo_provision_capability(ENV.TP_AUTO_K8S_DP_NAME)
                po_dp_flogo.flogo_provision_connector(ENV.TP_AUTO_K8S_DP_NAME, ENV.FLOGO_APP_NAME)
                po_dp_flogo.flogo_app_build_and_deploy(ENV.TP_AUTO_K8S_DP_NAME, ENV.FLOGO_APP_FILE_NAME, ENV.FLOGO_APP_NAME)
                po_dp_flogo.flogo_app_deploy(ENV.TP_AUTO_K8S_DP_NAME, ENV.FLOGO_APP_NAME)

                po_dp_flogo.flogo_app_config(ENV.TP_AUTO_K8S_DP_NAME, ENV.FLOGO_APP_NAME)
                if ENV.TP_AUTO_START_FLOGO_APP:
                    po_dp_flogo.flogo_app_start(ENV.TP_AUTO_K8S_DP_NAME, ENV.FLOGO_APP_NAME)
                    po_dp_flogo.flogo_app_test_endpoint(ENV.TP_AUTO_K8S_DP_NAME, ENV.FLOGO_APP_NAME)

            # for provision BWCE or BW5CE capability
            if ENV.TP_AUTO_IS_PROVISION_BWCE or ENV.TP_AUTO_IS_PROVISION_BW5CE:
                # default capability is bwce, if TP_AUTO_IS_PROVISION_BW5CE is set, then use bw5ce
                capability = "bw5ce" if ENV.TP_AUTO_IS_PROVISION_BW5CE else "bwce"

                po_dp_bwce = PageObjectDataPlaneBWCE(page, capability)
                po_dp_bwce.goto_left_navbar_dataplane()
                po_dp_bwce.goto_dataplane(ENV.TP_AUTO_K8S_DP_NAME)

                po_dp_bwce.bwce_provision_capability(ENV.TP_AUTO_K8S_DP_NAME)
                po_dp_bwce.bwce_provision_connector(ENV.TP_AUTO_K8S_DP_NAME)
                po_dp_bwce.bwce_app_build_and_deploy(ENV.TP_AUTO_K8S_DP_NAME)
                po_dp_bwce.bwce_app_deploy(ENV.TP_AUTO_K8S_DP_NAME)

                po_dp_bwce.bwce_app_config(ENV.TP_AUTO_K8S_DP_NAME)
                if ENV.TP_AUTO_START_BWCE_APP or ENV.TP_AUTO_START_BW5CE_APP:
                    po_dp_bwce.bwce_app_start(ENV.TP_AUTO_K8S_DP_NAME)
                    po_dp_bwce.bwce_app_test_endpoint(ENV.TP_AUTO_K8S_DP_NAME)

            # for provision EMS capability
            if ENV.TP_AUTO_IS_PROVISION_EMS:
                po_dp_ems = PageObjectDataPlaneEMS(page)
                po_dp_ems.goto_left_navbar_dataplane()
                po_dp_ems.goto_dataplane(ENV.TP_AUTO_K8S_DP_NAME)

                po_dp_ems.ems_provision_capability(ENV.TP_AUTO_K8S_DP_NAME, ENV.TP_AUTO_EMS_CAPABILITY_SERVER_NAME)

            # for provision ActiveSpaces capability
            if ENV.TP_AUTO_IS_PROVISION_AS:
                po_dp_as = PageObjectDataPlaneActiveSpaces(page)
                po_dp_as.goto_left_navbar_dataplane()
                po_dp_as.goto_dataplane(ENV.TP_AUTO_K8S_DP_NAME)

                po_dp_as.as_provision_capability(ENV.TP_AUTO_K8S_DP_NAME)

            # for provision Pulsar capability
            if ENV.TP_AUTO_IS_PROVISION_PULSAR:
                po_dp_pulsar = PageObjectDataPlanePulsar(page)
                po_dp_pulsar.goto_left_navbar_dataplane()
                po_dp_pulsar.goto_dataplane(ENV.TP_AUTO_K8S_DP_NAME)

                po_dp_pulsar.pulsar_provision_capability(ENV.TP_AUTO_K8S_DP_NAME, ENV.TP_AUTO_PULSAR_CAPABILITY_SERVER_NAME)

            # for provision TibcoHub capability
            if ENV.TP_AUTO_IS_PROVISION_TIBCOHUB:
                po_dp_tibcohub = PageObjectDataPlaneTibcoHub(page)
                po_dp_tibcohub.goto_left_navbar_dataplane()
                po_dp_tibcohub.goto_dataplane(ENV.TP_AUTO_K8S_DP_NAME)

                po_dp_tibcohub.tibcohub_provision_capability(ENV.TP_AUTO_K8S_DP_NAME, ENV.TP_AUTO_TIBCOHUB_CAPABILITY_HUB_NAME)

            # for provision Spring Boot capability, connector, app, and start app
            if ENV.TP_AUTO_IS_PROVISION_SPRINGBOOT:
                po_dp_springboot = PageObjectDataPlaneSpringBoot(page)
                po_dp_springboot.goto_left_navbar_dataplane()
                po_dp_springboot.goto_dataplane(ENV.TP_AUTO_K8S_DP_NAME)

                po_dp_springboot.springboot_provision_capability(ENV.TP_AUTO_K8S_DP_NAME)
                po_dp_springboot.springboot_provision_connector(ENV.TP_AUTO_K8S_DP_NAME)
                po_dp_springboot.springboot_app_build_and_deploy(ENV.TP_AUTO_K8S_DP_NAME)
                po_dp_springboot.springboot_app_deploy(ENV.TP_AUTO_K8S_DP_NAME)

                po_dp_springboot.springboot_app_config(ENV.TP_AUTO_K8S_DP_NAME)
                if ENV.TP_AUTO_START_SPRINGBOOT_APP:
                    po_dp_springboot.springboot_app_start(ENV.TP_AUTO_K8S_DP_NAME)

            po_dp.goto_left_navbar_dataplane()
            po_dp.goto_dataplane(ENV.TP_AUTO_K8S_DP_NAME)
            Util.screenshot_page(page, f"success-{ENV.TP_AUTO_K8S_DP_NAME}.png")
        else:
            ColorLogger.warning(
                "TP_AUTO_IS_CREATE_DP is false, no Data Plane work was requested, "
                f"only the Global Data Plane '{ENV.TP_AUTO_DP_NAME_GLOBAL}' observability configuration was applied."
            )

        # we logged in, so we log out even when there is no Data Plane to navigate to.
        po_auth.logout()
    except Exception as e:
        current_filename = Path(__file__).stem
        Util.exit_error(f"Unhandled error: {e}", page, f"unhandled_error_{current_filename}.png")
    Util.browser_close()

    Util.set_cp_env()
    Util.print_env_info(False)
