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
"""
Provision Capability for the capabilities tibcop cannot provision (PCP-28817).

The CLI Commands tab of the Automation Hub offered 5 capabilities (the ones tibcop
supports) while GUI Automation offers 8. ActiveSpaces and Spring Boot already have REST
implementations that CLI-mode pipelines use (cli_object/activespaces.py, PCP-25476, and
cli_object/springboot.py, PCP-25475); this module reuses them for the CLI tab, with the
same resource conventions as cli_object/orchestrator.py so a later pipeline run finds what
the tab created. Infra MCP Server stays GUI-only: the CP public API rejects it on purpose
(403, PCP-20465) and tibcop has no command for it.

Unlike the pipeline, the tab sends its own CP URL and OAuth token, so the REST clients are
built from those instead of the cluster auto-token.
"""

from api_object.client import ConsoleApiClient
from cli_object.activespaces import ActiveSpacesRestCapability
from cli_object.springboot import SpringBootRestCapability
from utils.color_logger import ColorLogger
from utils.env import ENV
from utils.report import ReportYaml

# Hub CLI tab capability value -> what it provisions. Kept as the tab's values (not the CP
# capability ids AS / SB) so they read like the GUI tab's options.
REST_ONLY_CAPABILITIES = ("ACTIVESPACES", "SPRINGBOOT")


def is_rest_only_capability(capability):
    return (capability or "").upper() in REST_ONLY_CAPABILITIES


def _verify_tls():
    return not ENV.TP_IS_CERT_SELF_SIGNED


def _client_factories(cp_url, token):
    """CP and Spring Boot DP client factories that use the tab's URL and token."""
    if not cp_url or not token:
        raise RuntimeError("CP URL and OAuth token are required (TIBCOP_CLI_CPURL / TIBCOP_CLI_OAUTH_TOKEN)")
    cp_url = cp_url.rstrip("/")

    def cp_client():
        return ConsoleApiClient(base_url=cp_url, bearer_token=token, verify=_verify_tls())

    def sb_client(dp_id):
        return ConsoleApiClient(base_url=f"https://{ENV.TP_AUTO_FQDN_SPRINGBOOT}/tibco/sb/{dp_id}/public",
                                bearer_token=token, verify=_verify_tls())

    return cp_client, sb_client


def _ensure_sb_route_resource(resource, dp_name):
    """The Spring Boot route resource id, created like orchestrator.py Step 5 when missing.

    Returns (resource_id, resource_name, use_gateway). resource_id is None when it could not
    be found or created; SpringBootRestCapability then raises naming the missing input.
    """
    use_gateway = ENV.TP_AUTO_INGRESS_OBJECT.lower() == "gateway"
    name = ENV.TP_AUTO_GATEWAY_CONTROLLER_SPRINGBOOT if use_gateway else ENV.TP_AUTO_INGRESS_CONTROLLER_SPRINGBOOT
    resource_id = resource.get_resource_id_by_name(dp_name, name)
    if resource_id:
        ColorLogger.success(f"Route resource '{name}' already exists (ID: {resource_id})")
        return resource_id, name, use_gateway
    if use_gateway:
        resource.create_gateway_api_resource(
            dp_name=dp_name,
            resource_name=name,
            gateway_name=ENV.TP_AUTO_GATEWAY_NAME,
            gateway_namespace=ENV.TP_AUTO_GATEWAY_NAMESPACE,
            fqdn=ENV.TP_AUTO_FQDN_SPRINGBOOT,
            gateway_section_name=ENV.TP_AUTO_GATEWAY_SECTION_NAME,
        )
    else:
        resource.create_ingress_resource(dp_name, name, ENV.TP_AUTO_FQDN_SPRINGBOOT)
    return resource.get_resource_id_by_name(dp_name, name), name, use_gateway


def provision_rest_capability(cli, dp_name, capability, cp_url, token,
                              storage_resource_id=None, route_resource_id=None,
                              activespaces_cls=ActiveSpacesRestCapability,
                              springboot_cls=SpringBootRestCapability):
    """Provision ACTIVESPACES or SPRINGBOOT on dp_name. Returns the result, raises on failure.

    Args:
        cli: TibcopCLI (its capability / resource modules resolve and create resources)
        capability: "ACTIVESPACES" or "SPRINGBOOT" (case-insensitive)
        cp_url, token: the CLI tab's CP URL and OAuth token
        storage_resource_id: the Data Plane storage resource; resolved (or created as
            '<dp>-storage') when empty, like EMS
        route_resource_id: Spring Boot only, the ingress / gateway resource; looked up or
            created under the orchestrator's name when empty
    """
    capability = (capability or "").upper()
    if capability not in REST_ONLY_CAPABILITIES:
        raise ValueError(f"Not a REST-only capability: {capability}")
    if not dp_name:
        raise RuntimeError("Data Plane name is required")

    cp_client, sb_client = _client_factories(cp_url, token)

    storage_id = storage_resource_id or cli.capability.resolve_storage_resource_id(dp_name)
    if not storage_id:
        raise RuntimeError(f"Could not resolve a storage resource on Data Plane '{dp_name}'")

    if capability == "ACTIVESPACES":
        instance_id = activespaces_cls(cp_client_factory=cp_client).provision(dp_name, storage_id)
        ColorLogger.success(f"ActiveSpaces capability '{instance_id}' is ready on Data Plane '{dp_name}'")
        return instance_id

    route_name = None
    use_gateway = ENV.TP_AUTO_INGRESS_OBJECT.lower() == "gateway"
    if route_resource_id:
        route_name = (ENV.TP_AUTO_GATEWAY_CONTROLLER_SPRINGBOOT if use_gateway
                      else ENV.TP_AUTO_INGRESS_CONTROLLER_SPRINGBOOT)
    else:
        route_resource_id, route_name, use_gateway = _ensure_sb_route_resource(cli.resource, dp_name)
    # The same task shape cli_object/orchestrator.py builds for its SB cap_task.
    task = {
        'storage_resource_id': storage_id,
        'gateway_resource_id' if use_gateway else 'ingress_resource_id': route_resource_id,
        'route_kind': 'gateway' if use_gateway else 'ingress',
        'route_resource_name': route_name,
    }
    result = springboot_cls(cp_client_factory=cp_client, sb_client_factory=sb_client).provision(dp_name, task)
    ColorLogger.success(f"Spring Boot capability is ready on Data Plane '{dp_name}'")
    return result


def deploy_springboot_app(cli, dp_name, dp_namespace, cp_url, token,
                          springboot_cls=SpringBootRestCapability):
    """Build, deploy, make public, start and ping the bundled Spring Boot sample app, as GUI
    Automation's "Create And Start Spring Boot App" does with its default file, through the
    same REST hook the pipeline uses (SpringBootRestCapability.deploy). Returns its report
    fields, raises on failure.

    Sample app only (ENV.SPRINGBOOT_APP_NAME / SPRINGBOOT_APP_FILE_NAME, resolved like the
    pipeline): the hook reuses an existing build / app by name and pings the sample's own
    /api/public/ping, so an uploaded jar would be ignored or fail a healthy app. A custom
    jar stays on GUI Automation.
    """
    if not dp_name:
        raise RuntimeError("Data Plane name is required")
    cp_client, sb_client = _client_factories(cp_url, token)
    # make_public needs the route resource by name; create it like the pipeline if missing.
    route_id, route_name, use_gateway = _ensure_sb_route_resource(cli.resource, dp_name)
    if not route_id:
        raise RuntimeError(f"Could not find or create the Spring Boot route resource '{route_name}'")
    task = {
        'app_name': ENV.SPRINGBOOT_APP_NAME,
        'start_enabled': True,
        'route_kind': 'gateway' if use_gateway else 'ingress',
        'route_resource_name': route_name,
    }
    result = springboot_cls(cp_client_factory=cp_client, sb_client_factory=sb_client).deploy(
        dp_name, dp_namespace or f"{dp_name}ns", task)
    ColorLogger.success(f"Spring Boot app '{ENV.SPRINGBOOT_APP_NAME}' is {result.get('status')} at "
                        f"{result.get('publicEndpointUrl')}")
    return result


def delete_springboot_app(dp_name, app_name, cp_url, token, springboot_cls=SpringBootRestCapability,
                          report=None):
    """Delete the Spring Boot app called `app_name` on `dp_name`, as GUI Automation's
    "Delete Spring Boot App" does, through the SB capability's public API
    (DELETE /v1/dp/apps/{appId}; tibcop has no Spring Boot commands). Returns a one-line
    result, raises on failure. No app with that name is not a failure (nothing to delete),
    as in the GUI case.
    """
    if not dp_name:
        raise RuntimeError("Data Plane name is required")
    app_name = (app_name or "").strip()
    if not app_name:
        raise RuntimeError("App name is required")
    cp_client, sb_client = _client_factories(cp_url, token)
    app_id = springboot_cls(cp_client_factory=cp_client, sb_client_factory=sb_client).delete_app(dp_name, app_name)
    report = report or ReportYaml
    # Drop the report record like the GUI case does, so a later "Create And Start" run is
    # not skipped as already done.
    report.remove_capability_app(dp_name, "sb", app_name)
    if app_id is None:
        return f"Spring Boot app '{app_name}' does not exist on Data Plane '{dp_name}'"
    return f"Deleted Spring Boot app '{app_name}' (appId {app_id}) on Data Plane '{dp_name}'"
