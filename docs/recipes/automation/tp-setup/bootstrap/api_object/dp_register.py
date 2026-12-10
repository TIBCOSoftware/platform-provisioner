#
# Copyright 2025 Cloud Software Group, Inc.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0

"""Data Plane registration through the public CP API (`POST /cp/api/v1/data-planes/k8s`).

tibcop 1.21 registers a k8s Data Plane but has no flag for `route-resources`, the part of the registration the CP
turns into the Data Plane's SYSTEM INGRESS resource instance (PCP-26940). Two things hang off that instance:

  - every capability provisioned afterwards gets its private route from it (`global.cp.routeResources`), so on
    OpenShift the Hub gateway, Flogo, o11y, ... render Routes instead of Ingresses the router does not serve;
  - the register commands the CP returns carry the matching `global.tibco.routeResources` for the
    dp-core-infrastructure helm release.

A local `helm upgrade --set global.tibco.routeResources...` is not a substitute: the CP never reads DP-side values
back, so the record and every later capability stay on the built-in routing. Hence this module registers through the
API, with `route-resources`, and returns the commands the CP generated. Callers use tibcop (unchanged) when no route
resources are requested.

The returned commands carry credentials (helm repo password, tibtunnel access key): nothing here logs them, and
every HTTP failure is re-raised as `RedactedApiError` (method, path, status, whitelisted summary; no response body).

Request and validation rules: tp-cp-web-server `cp/web-server/routes/cli/api.js` (releases/1.22): `POST /data-planes/k8s`
and `validateRouteResourceConfig`; the public contract is `cp/web-server/api-docs/platformapi.json`.
"""

import re
from collections import namedtuple

from api_object.cp_capability import redacted_call

REGISTER_K8S_PATH = "/cp/api/v1/data-planes/k8s"
REGISTER_TIMEOUT = 60

# The CP's default path prefix (orchestrator consts) and the dp-core-infrastructure chart default.
DEFAULT_PATH_PREFIX = "/tibco/agent"

# Ingress controllers this module can build route resources for: lower case -> the CP's spelling. The CP accepts any
# case and canonicalises; sending the canonical form keeps the request identical to what the wizard sends.
ROUTE_RESOURCE_CONTROLLERS = {"openshiftrouter": "openshiftRouter"}

# An OpenShift Route has no ingress class, and the web server accepts an empty ingress-class-name for it, but the
# orchestrator's compute-services then rejects the registration (HTTP 500, "ingressClassName is required when a custom
# ingressController is specified"; measured on 1.22). So the OpenShift default class name is always sent.
OPENSHIFT_INGRESS_CLASS_NAME = "openshift-default"

# A typo fails here with the variable's name in the message instead of as a CP 400 after the run is under way. Both values
# are host names, so they are held to the DNS rules (RFC 1123: labels of 1-63 lowercase letters, digits and inner hyphens,
# joined by single dots, 253 characters at most), which is stricter than the CP's own field patterns
# (api.js ROUTE_RESOURCE_FIELD_VALIDATIONS) and never rejects a name the CP would use as a host. Used with fullmatch.
_DNS_LABEL = r"[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?"
_DNS_NAME_RE = re.compile(rf"{_DNS_LABEL}(\.{_DNS_LABEL})*")
_DNS_NAME_MAX = 253

RegisteredDataPlane = namedtuple("RegisteredDataPlane", ["dp_id", "commands"])


def build_route_resources(dp_name, controller, controller_service_dns, fqdn=""):
    """The `route-resources` request block for an ingress-type routing (OpenShift router).

    Args:
        dp_name: Data Plane name; names the routing resource and builds the default fqdn
        controller: ingress controller, case-insensitive; only openshiftRouter is supported
        controller_service_dns: the router's in-cluster service DNS name, WITHOUT a port (the DP chart appends :80
            and the CP API rejects a port)
        fqdn: optional host of the routing resource. The CP requires one, but on a hybrid-connectivity Data
            Plane it rewrites it to dp-<dataPlaneId>.platform.local (the host CP->DP requests arrive with), so
            the default only has to be a valid name: dp-<dp_name>.platform.local

    Raises:
        ValueError: an invalid or unsupported value (messages name the TP_AUTO_DP_ROUTE_* variable)
    """
    canonical = ROUTE_RESOURCE_CONTROLLERS.get((controller or "").lower())
    if canonical is None:
        raise ValueError(
            f"TP_AUTO_DP_ROUTE_INGRESS_CONTROLLER must be openshiftRouter (any case), got '{controller}'")
    if not controller_service_dns:
        raise ValueError(
            "TP_AUTO_DP_ROUTE_CONTROLLER_SERVICE_DNS is required when TP_AUTO_DP_ROUTE_INGRESS_CONTROLLER is set")
    if len(controller_service_dns) > _DNS_NAME_MAX or not _DNS_NAME_RE.fullmatch(controller_service_dns):
        raise ValueError(
            "TP_AUTO_DP_ROUTE_CONTROLLER_SERVICE_DNS must be a lowercase DNS name WITHOUT a port "
            "(the chart appends :80; the CP API rejects a port)")
    fqdn = fqdn or f"dp-{dp_name}.platform.local"
    if len(fqdn) > _DNS_NAME_MAX or not _DNS_NAME_RE.fullmatch(fqdn):
        raise ValueError(
            "the route fqdn (TP_AUTO_DP_ROUTE_INGRESS_FQDN, default dp-<data plane name>.platform.local) "
            "must be a lowercase DNS name (labels of 1-63 characters, no empty label)")
    return {
        "path-prefix": DEFAULT_PATH_PREFIX,
        "controller-service-DNS": controller_service_dns,
        "ingress": {
            "name": f"{dp_name}-route",
            "ingress-controller": canonical,
            "ingress-class-name": OPENSHIFT_INGRESS_CLASS_NAME,
            "fqdn": fqdn,
        },
    }


def build_register_k8s_payload(name, namespace, service_account_name, route_resources, custom_certificate_secret_name=""):
    """The request body of `POST /cp/api/v1/data-planes/k8s`.

    Only what `tibcop tplatform:register-k8s-dataplane --name --namespace --service-account-name
    [--custom-certificate-secret-name]` sends is set here; everything else takes the CP's defaults (the default helm
    repo, fluent-bit and cluster-scoped permissions on, hybrid connectivity as the CP is configured).
    """
    payload = {
        "name": name,
        "namespace": namespace,
        "service-account-name": service_account_name,
        "route-resources": route_resources,
    }
    if custom_certificate_secret_name:
        payload["custom-certificate-secret-name"] = custom_certificate_secret_name
    return payload


def register_k8s_dataplane(client, payload):
    """Register a k8s Data Plane and return its id and the register commands the CP generated.

    Args:
        client: ConsoleApiClient bound to the CP host (Bearer token)
        payload: the body from build_register_k8s_payload

    Returns:
        RegisteredDataPlane(dp_id, commands): `commands` is the list of shell command strings, in order

    Raises:
        RedactedApiError: the HTTP exchange failed (no response body in the message)
        RuntimeError: the response does not have the documented shape (never echoes the response)
    """
    response = redacted_call(client, "POST", REGISTER_K8S_PATH, json_body=payload, timeout=REGISTER_TIMEOUT)
    body = response.get("response") if isinstance(response, dict) else None
    dp_id = body.get("id") if isinstance(body, dict) else None
    raw_commands = body.get("commands") if isinstance(body, dict) else None
    # The CP answered 2xx, so the Data Plane may be registered although its commands are unusable: say so, a re-run skips it.
    registered_hint = " (the CP answered 2xx, so the Data Plane may be registered: look for it in the Data Planes list before a retry)"
    if not isinstance(dp_id, str) or not dp_id or not isinstance(raw_commands, list) or not raw_commands:
        raise RuntimeError(f"POST {REGISTER_K8S_PATH}: the response has no data plane id or no register commands{registered_hint}")
    commands = []
    for index, item in enumerate(raw_commands):
        cmd = item.get("cmd") if isinstance(item, dict) else None
        if not isinstance(cmd, str) or not cmd.strip():
            raise RuntimeError(f"POST {REGISTER_K8S_PATH}: register command #{index + 1} has no 'cmd' text{registered_hint}")
        commands.append(cmd)
    return RegisteredDataPlane(dp_id, commands)


def commands_to_script(commands):
    """The register commands as shell script text, one command per line, in the order the CP returned them.

    Each command depends on the one before it (repo, namespace, certificate secret, helm releases), so the script stops at
    the first failure (`set -eo pipefail`): a failed command followed by a succeeding one must not read as a registered
    Data Plane. The caller runs it with failures raised, not swallowed.
    """
    return "set -eo pipefail\n" + "\n".join(commands) + "\n"
