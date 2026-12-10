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
ActiveSpaces in CLI mode, over REST (PCP-25476).

tibcop cannot provision AS yet (tp-cli #300 / plugin #112, PCP-22368), so the orchestrator
calls this class, which drives the public CP API (api_object/cp_capability.py) plus two
CP-internal reads: the capability version (`/cp/v1/capabilities-metadata`) and the AS grid
health (`/msg/api/as/estate-list`). Transitional: once tibcop supports `--capability AS`,
switch the orchestrator over and delete this file.

Why the estate-list check exists: a 201, a listed instance, a green status and Ready pods
can all coexist with NO AS grid. The chart's configure job times out at 60 s and swallows
its exit code, so a lost race leaves the capability looking healthy with nothing behind
it. Only the grid's own health (estate-list `health == 2`) says the grid is up.

Recovery is the same narrow shape as Spring Boot (CLAUDE.md: no retries that mask
platform bugs):
  * an existing AS instance is reused (still waited on until green and healthy);
  * a 4xx on the provision POST is a definite rejection: raised, never re-sent;
  * a timeout / connection error / 5xx leaves the outcome unknown: the instance list is
    read ONCE more and a found instance is reused, otherwise it is raised;
  * the POST is never re-sent and an instance is never deleted and re-provisioned here —
    a grid that never gets healthy is a platform bug to report, and re-running the
    pipeline is the retry.
"""

import threading
import time

from api_object.client import ConsoleApiClient
from api_object.cp_capability import TRANSIENT_ERRORS, CpCapabilityApi, RedactedApiError, redacted_call
from utils.color_logger import ColorLogger
from utils.env import ENV


CAPABILITY_ID = "AS"
METADATA_PATH = "/cp/v1/capabilities-metadata"
ESTATE_LIST_PATH = "/msg/api/as/estate-list"
HEALTHY = 2
# Grid sizing of the UI's Development defaults; the server sets isProduction:false itself.
GRID_SIZING = {"numCopysets": 1, "numProxies": 2}

_ID_KEYS = ("capabilityId", "capability-id", "id", "capability")
_SUMMARY_FIELD_MAX = 160


def _verify_tls():
    """TLS verification for every AS call: on unless the CP is flagged self-signed (TPSEC-166)."""
    return not ENV.TP_IS_CERT_SELF_SIGNED


def _default_cp_client():
    return ConsoleApiClient.from_auto_token(verify=_verify_tls())


def _extract_latest_version(resp, capability_id=CAPABILITY_ID):
    """Return `latestVersion.capabilityVersion` of the capability's metadata entry, or raise.

    The nesting of the entry in the metadata response is not pinned down, so the response
    is walked for every object carrying a `latestVersion.capabilityVersion`. A candidate
    that is, or sits inside, an object whose id is `capability_id` wins; otherwise a single
    candidate is taken, since the request already filtered on capability-ids. Anything
    else raises — the version is never guessed or left out.
    """
    candidates = []  # (ids of the object and its ancestors, version)

    def walk(node, ids):
        if isinstance(node, dict):
            ids = ids + tuple(node[k] for k in _ID_KEYS if isinstance(node.get(k), str))
            latest = node.get("latestVersion")
            if isinstance(latest, dict) and isinstance(latest.get("capabilityVersion"), str):
                candidates.append((ids, latest["capabilityVersion"]))
            for value in node.values():
                walk(value, ids)
        elif isinstance(node, list):
            for item in node:
                walk(item, ids)

    walk(resp, ())
    versions = {v for ids, v in candidates if capability_id in ids}
    if not versions and len(candidates) == 1:
        versions = {candidates[0][1]}
    if len(versions) != 1:
        raise RuntimeError(f"capabilities-metadata: cannot determine the {capability_id} latestVersion "
                           f"({len(candidates)} candidate(s), versions={sorted({v for _, v in candidates})})")
    return versions.pop()


def _health_info(entry):
    info = entry.get("healthInfo")
    return info if isinstance(info, dict) else {}


def _health(entry):
    """The grid health of an estate-list entry (healthInfo.health, else the entry's own)."""
    return _health_info(entry).get("health", entry.get("health"))


def _select_estate_entry(entries, dp_id, ci):
    """Pick this DataPlane's AS entry out of estate-list `data`, or None when none is listed yet.

    The list is subscription-wide (other DataPlanes' AS show up too). An entry matches on
    `instanceId` == the capability instance id; failing that, on `dataplaneId` == the
    DataPlane id (AS allows one instance per DataPlane). Anything else is never taken.
    Several matches raise: waiting will not resolve that.
    """
    # Verified on CP 1.22: one entry per AS instance, top-level `instanceId` (capability
    # instance id) and `dataplaneId` (DataPlane id).
    as_entries = [
        e for e in entries
        if isinstance(e, dict) and _health_info(e).get("type", "as") == "as"
    ]
    matches = [e for e in as_entries if e.get("instanceId") == ci]
    if not matches:
        matches = [e for e in as_entries if e.get("dataplaneId") == dp_id]
    if len(matches) > 1:
        raise RuntimeError(f"estate-list has {len(matches)} AS entries matching DataPlane '{dp_id}' / "
                           f"instance '{ci}', expected one")
    return matches[0] if matches else None


def _summarize_estate_entry(entry):
    """health, leader, component name=health and a truncated details.error. Never the raw body."""
    info = _health_info(entry)
    components = ", ".join(
        f"{c.get('name')}={c.get('health')}"
        for c in (info.get("components") or []) if isinstance(c, dict)
    ) or "none"
    details = info.get("details") if isinstance(info.get("details"), dict) else {}
    summary = f"health={_health(entry)}, leader={info.get('leader')}, components=[{components}]"
    if details.get("error"):
        summary += f", details.error={str(details['error'])[:_SUMMARY_FIELD_MAX]}"
    return summary


class ActiveSpacesRestCapability:
    """Provisions AS for the orchestrator and waits until its grid is healthy.

    The client is built lazily on first use, so constructing this (TibcopCLI does, for
    every CLI run) costs nothing when AS is off. All collaborators are injectable for tests.
    """

    def __init__(self, cp_client_factory=None, cp_api_cls=CpCapabilityApi,
                 green_timeout=600, healthy_timeout=300, healthy_interval=10):
        self._cp_client_factory = cp_client_factory or _default_cp_client
        self._cp_api_cls = cp_api_cls
        self.green_timeout = green_timeout
        self.healthy_timeout = healthy_timeout
        self.healthy_interval = healthy_interval
        self._lock = threading.Lock()
        self._cp_client = None
        self._dp_ids = {}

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

    # ------------------------------------------------------------------
    # Steps
    # ------------------------------------------------------------------

    def _latest_version(self):
        resp = redacted_call(self._cp(), "GET", METADATA_PATH,
                             params={"capability-type": "PLATFORM", "capability-ids": CAPABILITY_ID})
        return _extract_latest_version(resp)

    def wait_healthy(self, dp_id, ci, timeout=300, interval=10):
        """Poll estate-list until this DP's AS grid reports health 2.

        A failed GET, no entry yet and any other health all mean "not yet" (a good install
        goes -1 -> 0 -> 2 in about a minute). The only failure is the timeout, reported with
        a redacted summary of the last entry. A response not shaped like an estate list, or
        entries that cannot be told apart, raise at once.
        """
        deadline = time.monotonic() + timeout
        last = "no estate read yet"
        while True:
            try:
                resp = redacted_call(self._cp(), "GET", ESTATE_LIST_PATH)
            except TRANSIENT_ERRORS as e:  # transient: keep polling until the deadline
                last = f"estate-list read failed: {e}"
            else:
                entries = resp.get("data") if isinstance(resp, dict) else None
                if not isinstance(entries, list):
                    raise RuntimeError(f"GET {ESTATE_LIST_PATH} returned no 'data' list")
                entry = _select_estate_entry(entries, dp_id, ci)
                if entry is None:
                    last = "no AS entry listed yet"
                elif _health(entry) in (HEALTHY, str(HEALTHY)):
                    ColorLogger.success(f"[AS] Grid of capability instance '{ci}' is healthy")
                    return
                else:
                    last = _summarize_estate_entry(entry)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"[AS] Grid of capability instance '{ci}' not healthy after {timeout}s; "
                                   f"last: {last}")
            ColorLogger.info(f"[AS] Grid not healthy yet ({last}), checking again in {interval}s...")
            time.sleep(min(interval, remaining))

    # ------------------------------------------------------------------
    # Entry point
    # ------------------------------------------------------------------

    def provision(self, dp_name, storage_resource_id):
        """Ensure a green AS instance with a healthy grid. Returns the instance id or raises.

        Called even when the report already records 'as' — the live CP state decides.
        """
        dp_id = self._dp_id(dp_name)
        cp = self._cp_api_cls(self._cp())

        ci = cp.find_instance(dp_id, CAPABILITY_ID)
        if ci:
            ColorLogger.success(f"[AS] Capability instance '{ci}' already exists, reusing it")
        else:
            if not storage_resource_id:
                raise RuntimeError("Cannot provision ActiveSpaces, missing storage resource id "
                                   "(the DP's '<dp>-storage' resource)")
            version = self._latest_version()
            schema = {
                "msg-data-resource-instance-id": storage_resource_id,
                "log-data-resource-instance-id": storage_resource_id,
                "as": dict(GRID_SIZING),
            }
            ColorLogger.info(f"[AS] Provisioning ActiveSpaces {version} on DataPlane '{dp_name}'...")
            try:
                ci = cp.provision(dp_id, CAPABILITY_ID, schema, capability_version=version)
            except RedactedApiError as e:
                if not e.is_uncertain:
                    raise
                ColorLogger.warning(f"[AS] Provision request outcome unknown ({e}); "
                                    f"checking once whether the CP created the instance anyway")
                ci = cp.find_instance(dp_id, CAPABILITY_ID)
                if not ci:
                    raise RuntimeError(f"ActiveSpaces provision outcome unknown ({e}) and no AS instance "
                                       f"exists; not re-sending the request — re-run the pipeline") from None
                ColorLogger.info(f"[AS] Found instance '{ci}' after the uncertain failure, reusing it")
            else:
                ColorLogger.success(f"[AS] Capability instance '{ci}' created")

        cp.wait_green(dp_id, ci, timeout=self.green_timeout)
        self.wait_healthy(dp_id, ci, timeout=self.healthy_timeout, interval=self.healthy_interval)
        return ci
