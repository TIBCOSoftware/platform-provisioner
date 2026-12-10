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
Build-and-deploy for the Hub CLI tab, followed by what GUI Automation's "Create And Start
App" also does: make the endpoint public and check it answers (PCP-28817).

The tab's `*-build-and-deploy` cases used to stop after `deploy-app`. The pipeline's CLI
mode already waits for the pods and calls AppEndpointApi.test_app_endpoint (make public +
request the endpoint), so the tab reuses that.

Which request proves the app answers depends on the app. For the bundled sample apps it is
known (verified on CP 1.23, ins-owen-mcp-280): rest-bwce-1.ear serves POST /resource only
(no /swagger/), rest-flogo-1.json GET / on its REST trigger, and the BW5 sample's HTTP
Receiver accepts any path. For a file the user uploaded nobody knows the API, so the
endpoint is made public and not requested - a guessed request would fail a healthy app.
"""

import json
import os
import re
import shlex
import time

from utils.color_logger import ColorLogger
from utils.env import ENV
from utils.helper import Helper
from utils.util import Util

# capability -> (method, path) that the bundled sample app answers.
SAMPLE_APP_REQUESTS = {"BWCE": ("POST", "/resource"), "BW5CE": ("GET", "/"), "FLOGO": ("GET", "/")}


def _sample_app_file(capability):
    return {"BWCE": ENV.BWCE_APP_FILE_NAME, "BW5CE": ENV.BW5CE_APP_FILE_NAME,
            "FLOGO": ENV.FLOGO_APP_FILE_NAME}[capability]


def is_sample_app(capability, app_file_path):
    """True when the file is the bundled sample app (what the tab sends when nothing is uploaded)."""
    return bool(app_file_path) and \
        os.path.basename(app_file_path).lower() == (_sample_app_file(capability) or "").lower()


DP_ID_LABEL = "platform.tibco.com/dataplane-id"
# A Kubernetes namespace name (DNS-1123 label). The namespace comes from the request and
# reaches kubectl through a shell, so anything else is refused before it is used.
_NAMESPACE = re.compile(r"[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?")


def _namespace_on_hub_cluster(namespace, dp_id):
    """True when the Hub's kubectl context has this namespace AND it is this Data Plane's
    (its dataplane-id label). The name alone proves nothing: another cluster's Data Plane can
    use the same default '<dp>ns' namespace."""
    if not ENV.IS_CLUSTER_ACCESSIBLE or not dp_id:
        return False
    output = Helper.get_command_output(f"kubectl get namespace {shlex.quote(namespace)} --ignore-not-found -o json",
                                       is_print_error=False)
    if not output:
        return False
    try:
        labels = (json.loads(output).get("metadata") or {}).get("labels") or {}
    except (ValueError, AttributeError):
        return False
    return labels.get(DP_ID_LABEL) == dp_id


def _wait_for_cp_instances(cli, capability, dp_name, app_name, timeout, interval=10):
    """Poll the CP until the app called app_name reports instances (read-only calls only).

    For a Data Plane the Hub cannot see: test_app_endpoint checks the instances once, so a
    starting app would fail it before its endpoint is made public.
    """
    deadline = time.monotonic() + timeout
    while True:
        apps = cli.cp_rest.call_cp_rest_api(capability, dp_name, "public/v1/dp/apps")
        app_id = None
        for app in apps if isinstance(apps, list) else []:
            if isinstance(app, dict) and app_name in (app.get("name"), app.get("appName")):
                app_id = app.get("id") or app.get("appId")
                break
        if app_id:
            instances = cli.cp_rest.call_cp_rest_api(capability, dp_name, f"public/v1/dp/apps/{app_id}/instances")
            if isinstance(instances, list) and instances:
                ColorLogger.success(f"App '{app_name}' reports {len(instances)} instance(s) in the CP")
                return True
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        ColorLogger.info(f"App '{app_name}' has no instances in the CP yet, checking again in {interval}s")
        time.sleep(min(interval, remaining))


def build_deploy_and_test(cli, capability, dp_name, dp_namespace, app_file_path, deploy_config_file,
                          other_args=None, pod_timeout=300):
    """Build and deploy, then (when the payload starts the app) make it public and check it.

    Returns True on success, False on any failure (each step logs why).
    """
    capability = capability.upper()
    namespace = dp_namespace or f"{dp_name}ns"
    if not _NAMESPACE.fullmatch(namespace):
        ColorLogger.error(f"'{namespace}' is not a valid Kubernetes namespace name, nothing was deployed")
        return False
    module = {"BWCE": cli.bwce, "BW5CE": cli.bw5ce, "FLOGO": cli.flogo}[capability]
    if not module.build_and_deploy_app(dp_name, app_file_path, deploy_config_file, dp_namespace, other_args):
        return False

    try:
        # Resolved the same way build_and_deploy_app resolves it (upload/ relative).
        with open(Util.convert_to_absolute_path(deploy_config_file), "r") as f:
            config = json.load(f)
    except (OSError, ValueError) as e:
        ColorLogger.error(f"Could not read the deploy payload '{deploy_config_file}': {e}")
        return False
    app_name = config.get("appName")
    if not app_name:
        ColorLogger.error(f"The deploy payload '{deploy_config_file}' has no appName")
        return False
    # replicas 0 deploys the app without starting it: nothing to publish or test, the same
    # way the pipeline's 'Start <capability> App' toggle skips this step.
    if not config.get("replicas", 1):
        ColorLogger.info(f"App '{app_name}' is deployed with replicas 0, skipping public endpoint and test")
        return True

    # The pod wait reads the Hub's own cluster, so it only applies when this Data Plane's
    # namespace is there. Otherwise (local Hub, or a Data Plane on another cluster) wait for
    # the CP to report the app's instances instead of waiting on nothing.
    if _namespace_on_hub_cluster(namespace, cli.dataplane.get_dataplane_id(dp_name)):
        if not cli.kubectl.wait_for_app_pods(namespace, app_name, timeout=pod_timeout):
            ColorLogger.error(f"App '{app_name}' pods are not Running in '{namespace}' after {pod_timeout}s")
            return False
    else:
        ColorLogger.info(f"Namespace '{namespace}' of Data Plane '{dp_name}' is not on the Hub's cluster; "
                         f"waiting for the CP to report the app's instances")
        if not _wait_for_cp_instances(cli, capability, dp_name, app_name, pod_timeout):
            ColorLogger.error(f"App '{app_name}' has no instances in the CP after {pod_timeout}s")
            return False

    sample = is_sample_app(capability, app_file_path)
    method, path = SAMPLE_APP_REQUESTS[capability]
    if not sample:
        ColorLogger.info(f"'{app_file_path}' is not the bundled sample app, so its API is unknown: "
                         f"making the endpoint public without requesting it")
    if not cli.endpoint_api.test_app_endpoint(dp_name, capability, app_name, path, method,
                                              allow_fallback=False, request_endpoint=sample):
        ColorLogger.error(f"App '{app_name}' endpoint was not made public" +
                          (f" or {method} {path} did not answer" if sample else ""))
        return False
    ColorLogger.success(f"App '{app_name}' is running and public" +
                        (f", {method} {path} answers" if sample else ""))
    return True
