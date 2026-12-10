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
Spring Boot in CLI mode, over REST (PCP-25475).

tibcop cannot provision or deploy SB, so the orchestrator's SB cap_task points its generic
`provision_func` / `deploy_func` hooks at this class, which drives the public CP API
(api_object/cp_capability.py) and the SB capability API (api_object/springboot.py).
Transitional: once tibcop supports SB, swap the hooks back and delete this file and the
two api_object modules.

Recovery is deliberately narrow (CLAUDE.md: no retries that mask platform bugs):
  * an existing SB instance is reused (still waited on until green);
  * a 4xx on the provision POST is a definite rejection: raised, never re-sent;
  * a timeout / connection error / 5xx leaves the outcome unknown: the instance list is
    read ONCE more and a found instance is reused, otherwise it is raised;
  * the POST is never re-sent and an instance is never deleted and re-provisioned here —
    re-running the pipeline is the retry.
"""

import os
import threading

from api_object.client import ConsoleApiClient
from api_object.cp_capability import CpCapabilityApi, RedactedApiError
from api_object.springboot import SpringBootApi
from utils.color_logger import ColorLogger
from utils.env import ENV
from utils.helper import Helper


CAPABILITY_ID = "SB"


def _verify_tls():
    """TLS verification for every SB call: on unless the CP is flagged self-signed (TPSEC-166)."""
    return not ENV.TP_IS_CERT_SELF_SIGNED


def _default_cp_client():
    return ConsoleApiClient.from_auto_token(verify=_verify_tls())


def _default_sb_client(dp_id):
    return ConsoleApiClient.from_auto_token(
        base_url=f"https://{ENV.TP_AUTO_FQDN_SPRINGBOOT}/tibco/sb/{dp_id}/public", verify=_verify_tls())


class SpringBootRestCapability:
    """provision_func / deploy_func implementations for the orchestrator's SB cap_task.

    Clients are built lazily on first use, so constructing this (TibcopCLI does, for every
    CLI run) costs nothing when SB is off. All collaborators are injectable for tests.
    """

    def __init__(self, cp_client_factory=None, sb_client_factory=None, jar_resolver=None,
                 cp_api_cls=CpCapabilityApi, sb_api_cls=SpringBootApi,
                 green_timeout=600, ready_timeout=300, running_timeout=300, ping_timeout=300):
        self._cp_client_factory = cp_client_factory or _default_cp_client
        self._sb_client_factory = sb_client_factory or _default_sb_client
        self._jar_resolver = jar_resolver or Helper.get_app_file_fullpath
        self._cp_api_cls = cp_api_cls
        self._sb_api_cls = sb_api_cls
        self.green_timeout = green_timeout
        self.ready_timeout = ready_timeout
        self.running_timeout = running_timeout
        self.ping_timeout = ping_timeout
        # The hooks run on the orchestrator's worker threads; one lock keeps the lazy
        # caches from building the same client twice. Held across the resolve call on
        # purpose: it is one GET, and a second thread wants the same answer anyway.
        self._lock = threading.Lock()
        self._cp_client = None
        self._dp_ids = {}
        self._sb_apis = {}

    # ------------------------------------------------------------------
    # Lazy collaborators
    # ------------------------------------------------------------------

    def _cp_locked(self):
        # Caller holds self._lock (threading.Lock is not re-entrant).
        if self._cp_client is None:
            self._cp_client = self._cp_client_factory()
        return self._cp_client

    def _cp(self):
        with self._lock:
            return self._cp_locked()

    def _dp_id(self, dp_name):
        with self._lock:
            if dp_name not in self._dp_ids:
                # Not ConsoleApiClient.resolve_dataplane_id: its ConsoleApiError carries the
                # response body. The CpCapabilityApi lookup goes through redacted_call.
                self._dp_ids[dp_name] = self._cp_api_cls(self._cp_locked()).resolve_dataplane_id(dp_name)
            return self._dp_ids[dp_name]

    def _sb(self, dp_id):
        with self._lock:
            if dp_id not in self._sb_apis:
                self._sb_apis[dp_id] = self._sb_api_cls(self._sb_client_factory(dp_id))
            return self._sb_apis[dp_id]

    # ------------------------------------------------------------------
    # Task inputs
    # ------------------------------------------------------------------

    @staticmethod
    def _use_gateway(task):
        return task.get('route_kind') == 'gateway'

    def _provision_schema(self, dp_id, task):
        """Build the provision-schema, or raise naming the missing input."""
        storage_id = task.get('storage_resource_id')
        route_key = 'gateway_resource_id' if self._use_gateway(task) else 'ingress_resource_id'
        route_id = task.get(route_key)
        missing = []
        if not storage_id:
            missing.append("storage resource id (the DP's '<dp>-storage' resource)")
        if not route_id:
            missing.append(f"{task.get('route_kind') or 'ingress'} resource id "
                           f"('{task.get('route_resource_name')}')")
        if missing:
            raise RuntimeError(f"Cannot provision Spring Boot, missing {' and '.join(missing)}")

        schema = {
            "path-prefix": f"/tibco/sb/{dp_id}",
            "storage-class-resource-instance-id": storage_id,
            "fluentbit-sidecar-enabled": True,
        }
        if self._use_gateway(task):
            # Verified on a traefik gateway DP (CP 1.22.0-alpha): CP accepts the gateway id alone
            # although its spec marks ingress-controller-resource-instance-id as required.
            # Sent the way tibcop sends gateway-mode capabilities.
            schema["gateway-resource-instance-id"] = route_id
        else:
            schema["ingress-controller-resource-instance-id"] = route_id
        return schema

    def _route(self, task):
        """Route-resource details make_public needs, or raise when the resource name is missing."""
        name = task.get('route_resource_name')
        if not name:
            raise RuntimeError("Cannot make the Spring Boot endpoint public, missing route resource name")
        if self._use_gateway(task):
            return {
                "kind": "gateway",
                "resource_name": name,
                "controller_name": ENV.TP_AUTO_GATEWAY_CONTROLLER,
                "gateway_name": ENV.TP_AUTO_GATEWAY_NAME,
                "gateway_namespace": ENV.TP_AUTO_GATEWAY_NAMESPACE,
                "section_name": ENV.TP_AUTO_GATEWAY_SECTION_NAME,
                "host": ENV.TP_AUTO_FQDN_SPRINGBOOT,
            }
        return {
            "kind": "ingress",
            "resource_name": name,
            "controller_name": ENV.TP_AUTO_INGRESS_CONTROLLER,
            "class_name": ENV.TP_AUTO_INGRESS_CONTROLLER_CLASS_NAME,
            "host": ENV.TP_AUTO_FQDN_SPRINGBOOT,
        }

    def _resolve_jar(self):
        """Local upload/ copy or the GitHub release asset, exactly as the GUI path resolves it.

        Helper exits the process (sys.exit, code 0) when the download fails, and SystemExit
        is not an Exception — it would sail past the worker's handler and end the whole CLI
        run looking successful. Turn it into an ordinary failure of this one task.
        """
        name = ENV.SPRINGBOOT_APP_FILE_NAME
        try:
            path = self._jar_resolver(name, ENV.TP_AUTO_APP_RELEASE_REPO, ENV.TP_AUTO_APP_RELEASE_TAG)
        except SystemExit:
            raise RuntimeError(f"Could not get Spring Boot app file '{name}' (local upload/ copy missing "
                               f"and the GitHub release download failed)") from None
        if not path or not os.path.isfile(path):
            raise RuntimeError(f"Spring Boot app file '{name}' not found at '{path}'")
        return path

    # ------------------------------------------------------------------
    # Hooks
    # ------------------------------------------------------------------

    def provision(self, dp_name, task):
        """provision_func hook: ensure a green SB instance whose API answers. Returns True or raises.

        Called even when the report already records 'sb' — the live CP state decides.
        """
        dp_id = self._dp_id(dp_name)
        schema = self._provision_schema(dp_id, task)
        cp = self._cp_api_cls(self._cp())

        ci = cp.find_instance(dp_id, CAPABILITY_ID)
        if ci:
            ColorLogger.success(f"[SB] Capability instance '{ci}' already exists, reusing it")
        else:
            ColorLogger.info(f"[SB] Provisioning Spring Boot capability on DataPlane '{dp_name}'...")
            try:
                ci = cp.provision(dp_id, CAPABILITY_ID, schema)
            except RedactedApiError as e:
                if not e.is_uncertain:
                    raise
                ColorLogger.warning(f"[SB] Provision request outcome unknown ({e}); "
                                    f"checking once whether the CP created the instance anyway")
                ci = cp.find_instance(dp_id, CAPABILITY_ID)
                if not ci:
                    raise RuntimeError(f"Spring Boot provision outcome unknown ({e}) and no SB instance "
                                       f"exists; not re-sending the request — re-run the pipeline") from None
                ColorLogger.info(f"[SB] Found instance '{ci}' after the uncertain failure, reusing it")
            else:
                ColorLogger.success(f"[SB] Capability instance '{ci}' created")

        cp.wait_green(dp_id, ci, timeout=self.green_timeout)
        self._sb(dp_id).wait_ready(timeout=self.ready_timeout)
        return True

    def deploy(self, dp_name, dp_namespace, task):
        """deploy_func hook (custom_deploy): buildpack -> build -> app -> public -> run + ping | stop.

        Called on every run (the worker does not use the report to skip custom_deploy tasks),
        so every step is idempotent against live state. Returns the report fields to write.
        Raises on any failure, so the worker can never record a half-finished chain as
        deploySucceeded.
        """
        app_name = task['app_name']
        start_enabled = task.get('start_enabled', True)
        route = self._route(task)
        dp_id = self._dp_id(dp_name)
        sb = self._sb(dp_id)

        base_version, base_image_tag = sb.ensure_buildpack()
        # The jar is resolved (possibly downloaded) only if the build has to be created.
        build_id = sb.ensure_build(app_name, self._resolve_jar, base_version, base_image_tag)
        app_id = sb.ensure_app(build_id, app_name, dp_namespace)
        public_url = sb.make_public(app_id, dp_namespace, route)

        if not start_enabled:
            # An app a previous run started (toggle was on) must not stay running behind a
            # "Deployed" record; testedEndpoint is written false to overwrite a stale true.
            ColorLogger.info(f"[SB] Start app is disabled, app '{app_name}' is deployed and must not run")
            sb.ensure_stopped(app_id, dp_namespace, timeout=self.running_timeout)
            return {"status": "Deployed", "endpointPublic": True, "publicEndpointUrl": public_url,
                    "testedEndpoint": False}

        sb.ensure_running(app_id, dp_namespace, timeout=self.running_timeout)
        sb.ping(public_url, timeout=self.ping_timeout, verify=_verify_tls())
        return {"status": "Running", "endpointPublic": True, "publicEndpointUrl": public_url,
                "testedEndpoint": True}

    def delete_app(self, dp_name, app_name):
        """Delete the Spring Boot app called `app_name` on `dp_name` (PCP-28817).

        Returns the deleted appId, or None when no app has that name. Raises on failure.
        """
        return self._sb(self._dp_id(dp_name)).delete_app(app_name, timeout=self.running_timeout)
