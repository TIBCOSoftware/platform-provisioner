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
# PCP-25476: ActiveSpaces in CLI mode over REST — cli_object/activespaces.py and its serial
# block in TibcopOrchestrator._provision_and_deploy.
#
# What these pin, in design terms:
#   * an existing AS instance is reused (no POST) and still waited on: green AND healthy;
#   * a fresh provision sends exactly the body verified on a live CP, with the version
#     read from capabilities-metadata — never omitted;
#   * provision recovery: 4xx raised and never re-sent; uncertain failure -> one more
#     find, reuse a found instance, otherwise raise; never re-POST, never delete;
#   * the DataPlane id comes from the shared CpCapabilityApi.resolve_dataplane_id (redacted,
#     no body), never ConsoleApiClient's own lookup, and is cached per DataPlane name;
#   * the default CP client verifies TLS unless TP_IS_CERT_SELF_SIGNED (TPSEC-166);
#   * readiness is the estate-list grid health (== 2), because green + Ready pods can
#     coexist with no grid; only the timeout fails, and its message carries a redacted
#     summary, never the raw body;
#   * the estate entry is this instance's (instanceId) or this DP's (dataplaneId) — another
#     DP's healthy grid in the subscription-wide list never counts;
#   * the orchestrator runs AS serially after 7a and before 7b (so 7b's early return cannot
#     skip it) and before EMS, writes 'as' to the report only on success, and lets a
#     failure propagate (no silent green), which also skips app deployment.

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

import cli_object.activespaces as as_mod
import cli_object.orchestrator as orch_mod
from api_object.client import ConsoleApiError
from api_object.cp_capability import RedactedApiError
from cli_object.activespaces import (
    ActiveSpacesRestCapability, ESTATE_LIST_PATH, METADATA_PATH,
    _extract_latest_version, _select_estate_entry,
)
from cli_object.orchestrator import TibcopOrchestrator
from utils.env import ENV

ENV_T = type(ENV)

DP_NAME = "k8s-auto-dp1"
DP_NS = "k8s-auto-dp1ns"
DP_ID = "damosb3c4mqc73aif260"
CI = "db3as0bc4mqc73ek0n10"
STORAGE_ID = "damou93c4mqc73aif2g0"
SECRET = "raw-body-must-never-be-printed-0123456789"

METADATA = {"data": [{"capabilityId": "AS", "latestVersion": {"capabilityVersion": "1.21.0"},
                      "versions": [{"capabilityVersion": "1.20.0"}, {"capabilityVersion": "1.21.0"}]}]}


def estate(health, error=None, **entry_keys):
    """One estate-list entry, shaped like the live response (this DP's instance by default)."""
    details = {"error": error} if error else {}
    entry = {"dataplaneName": DP_NAME, "dataplaneId": DP_ID, "hostCloudType": "k8s",
             "instanceName": "tp-as", "instanceId": CI, "health": health, "token": SECRET,
             "instanceInfo": {"capability_id": "AS", "capability_instance_id": CI,
                              "namespace": DP_NS, "status": "ok", "version": "1.21.0"},
             "healthInfo": {"name": "tp-as", "type": "as", "health": health, "leader": "node-0",
                            "components": [{"name": "realm", "health": health},
                                           {"name": "proxy", "health": health}],
                            "details": details}}
    entry.update(entry_keys)
    return entry


def estate_resp(*entries):
    return {"status": "success", "data": list(entries)}


# --------------------------------------------------------------------------
# Fakes
# --------------------------------------------------------------------------

class FakeHttp:
    """ConsoleApiClient stand-in at the entry point redacted_call uses (`_request`).

    `routes` maps (METHOD, path) -> a list of responses consumed in order (the last one
    repeats). An Exception is raised. Every call is recorded.
    """

    def __init__(self, routes=None):
        self.routes = {k: list(v) for k, v in (routes or {}).items()}
        self.calls = []

    def _request(self, method, path, timeout=None, **kwargs):
        self.calls.append((method, path, kwargs))
        queue = self.routes.get((method, path))
        if queue is None:
            raise AssertionError(f"unexpected call {method} {path}")
        resp = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(resp, BaseException):
            raise resp
        return resp

    def resolve_dataplane_id(self, name):
        # ConsoleApiClient's own lookup leaks up to 500 chars of the body in ConsoleApiError;
        # the AS path must use CpCapabilityApi.resolve_dataplane_id instead.
        raise AssertionError("ConsoleApiClient.resolve_dataplane_id must not be called")


class FakeCapApi:
    """CpCapabilityApi stand-in. `find` is a list of find_instance answers in order."""

    def __init__(self, find=(None,), provision=CI):
        self._find = list(find)
        self._provision = provision
        self.resolve_calls = []
        self.find_calls = 0
        self.provision_calls = []
        self.green_calls = []
        self.delete_calls = []

    def bind(self):
        test_api = self

        class Bound:
            def __init__(self, client):
                test_api.client = client

            def __getattr__(self, name):
                return getattr(test_api, name)

        return Bound

    def resolve_dataplane_id(self, dp_name):
        self.resolve_calls.append((dp_name, self.client))
        return {DP_NAME: DP_ID}.get(dp_name, f"id-of-{dp_name}")

    def find_instance(self, dp_id, capability_id):
        assert (dp_id, capability_id) == (DP_ID, "AS")
        self.find_calls += 1
        return self._find.pop(0) if len(self._find) > 1 else self._find[0]

    def provision(self, dp_id, capability_id, provision_schema, capability_version=None):
        self.provision_calls.append((dp_id, capability_id, provision_schema, capability_version))
        if isinstance(self._provision, BaseException):
            raise self._provision
        return self._provision

    def wait_green(self, dp_id, ci, timeout=600, interval=10):
        self.green_calls.append((dp_id, ci, timeout))

    def delete_instance(self, *args, **kwargs):
        self.delete_calls.append(args)


class FakeClock:
    def __init__(self):
        self.now = 0.0
        self.sleeps = []

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


@pytest.fixture
def clock(monkeypatch):
    c = FakeClock()
    monkeypatch.setattr(as_mod, "time", SimpleNamespace(monotonic=c.monotonic, sleep=c.sleep))
    return c


def make(api, http, **kwargs):
    return ActiveSpacesRestCapability(cp_client_factory=lambda: http, cp_api_cls=api.bind(), **kwargs)


def healthy_http(extra=None):
    routes = {("GET", ESTATE_LIST_PATH): [estate_resp(estate(2))],
              ("GET", METADATA_PATH): [METADATA]}
    routes.update(extra or {})
    return FakeHttp(routes)


# --------------------------------------------------------------------------
# provision()
# --------------------------------------------------------------------------

def test_existing_instance_is_reused_without_a_post_and_both_waits_run(clock):
    api, http = FakeCapApi(find=[CI]), healthy_http()

    assert make(api, http).provision(DP_NAME, STORAGE_ID) == CI

    assert api.provision_calls == []
    assert not [c for c in http.calls if c[1] == METADATA_PATH]
    assert api.green_calls == [(DP_ID, CI, 600)]
    assert [c[1] for c in http.calls] == [ESTATE_LIST_PATH]
    assert api.delete_calls == []


def test_existing_instance_is_reused_even_without_a_storage_id(clock):
    api, http = FakeCapApi(find=[CI]), healthy_http()
    assert make(api, http).provision(DP_NAME, None) == CI


def test_fresh_provision_sends_the_verified_body_with_the_metadata_version(clock):
    api, http = FakeCapApi(find=[None]), healthy_http()

    assert make(api, http).provision(DP_NAME, STORAGE_ID) == CI

    (dp_id, cap, schema, version), = api.provision_calls
    assert (dp_id, cap, version) == (DP_ID, "AS", "1.21.0")
    assert schema == {"msg-data-resource-instance-id": STORAGE_ID,
                      "log-data-resource-instance-id": STORAGE_ID,
                      "as": {"numCopysets": 1, "numProxies": 2}}
    meta, = [c for c in http.calls if c[1] == METADATA_PATH]
    assert meta[2]["params"] == {"capability-type": "PLATFORM", "capability-ids": "AS"}
    assert api.green_calls == [(DP_ID, CI, 600)]


def test_metadata_without_an_as_version_raises_and_never_posts(clock):
    api = FakeCapApi(find=[None])
    http = healthy_http({("GET", METADATA_PATH): [{"data": []}]})

    with pytest.raises(RuntimeError, match="latestVersion"):
        make(api, http).provision(DP_NAME, STORAGE_ID)
    assert api.provision_calls == []


def test_missing_storage_id_raises_before_any_post(clock):
    api, http = FakeCapApi(find=[None]), healthy_http()

    with pytest.raises(RuntimeError, match="storage resource id"):
        make(api, http).provision(DP_NAME, "")
    assert api.provision_calls == []


def test_a_4xx_is_raised_without_a_second_find(clock):
    api = FakeCapApi(find=[None], provision=RedactedApiError("POST", "/x", 400, "errorCode=TP_400"))

    with pytest.raises(RedactedApiError):
        make(api, healthy_http()).provision(DP_NAME, STORAGE_ID)
    assert api.find_calls == 1
    assert len(api.provision_calls) == 1
    assert api.green_calls == []


def test_an_uncertain_failure_reuses_an_instance_found_on_the_one_recheck(clock):
    api = FakeCapApi(find=[None, CI], provision=RedactedApiError("POST", "/x", None, "timed out"))

    assert make(api, healthy_http()).provision(DP_NAME, STORAGE_ID) == CI
    assert api.find_calls == 2
    assert len(api.provision_calls) == 1  # never re-sent
    assert api.green_calls == [(DP_ID, CI, 600)]


def test_an_uncertain_failure_with_no_instance_raises_and_never_reposts(clock):
    api = FakeCapApi(find=[None, None], provision=RedactedApiError("POST", "/x", 502, "errorCode=TP_502"))

    with pytest.raises(RuntimeError, match="not re-sending"):
        make(api, healthy_http()).provision(DP_NAME, STORAGE_ID)
    assert api.find_calls == 2
    assert len(api.provision_calls) == 1
    assert api.delete_calls == []


# --------------------------------------------------------------------------
# _dp_id(): the shared redacted CpCapabilityApi lookup, cached per DataPlane name
# --------------------------------------------------------------------------

def test_dp_id_goes_through_the_cp_capability_helper_and_is_cached_per_dp_name(clock):
    api, http = FakeCapApi(), FakeHttp()
    cap = make(api, http)

    assert cap._dp_id(DP_NAME) == DP_ID
    assert cap._dp_id(DP_NAME) == DP_ID
    assert cap._dp_id("other-dp") == "id-of-other-dp"

    # One lookup per name, each on a CpCapabilityApi bound to the shared CP client (FakeHttp's
    # own resolve_dataplane_id raises, so the ConsoleApiClient method was never used).
    assert api.resolve_calls == [(DP_NAME, http), ("other-dp", http)]
    assert http.calls == []


def test_dp_id_lookup_failure_is_redacted_and_not_cached(clock, capsys):
    # The real CpCapabilityApi over a client whose GET fails with the raw body in the error.
    http = FakeHttp({("GET", "/cp/api/v1/data-planes"): [
        ConsoleApiError("GET", "https://h/cp/api/v1/data-planes", 500, SECRET),
        {"response": [{"name": DP_NAME, "id": DP_ID}]},
    ]})
    cap = ActiveSpacesRestCapability(cp_client_factory=lambda: http)

    with pytest.raises(RedactedApiError) as exc:
        cap._dp_id(DP_NAME)
    assert exc.value.status == 500
    assert SECRET not in str(exc.value)
    assert exc.value.__cause__ is None and exc.value.__context__ is None
    assert SECRET not in capsys.readouterr().out

    assert cap._dp_id(DP_NAME) == DP_ID  # the failure was not cached
    assert len(http.calls) == 2


# --------------------------------------------------------------------------
# TLS verification (TPSEC-166)
# --------------------------------------------------------------------------

@pytest.mark.parametrize("self_signed,verify", [(False, True), (True, False)])
def test_default_cp_client_verifies_tls_unless_the_cp_is_self_signed(monkeypatch, self_signed, verify):
    monkeypatch.setattr(ENV_T, "TP_IS_CERT_SELF_SIGNED", self_signed)
    seen = []
    monkeypatch.setattr(as_mod.ConsoleApiClient, "from_auto_token",
                        classmethod(lambda cls, base_url=None, **kw: seen.append((base_url, kw)) or "client"))

    assert as_mod._default_cp_client() == "client"
    assert seen == [(None, {"verify": verify})]


# --------------------------------------------------------------------------
# wait_healthy()
# --------------------------------------------------------------------------

def test_wait_healthy_rides_out_transient_errors_and_unhealthy_reads(clock):
    http = FakeHttp({("GET", ESTATE_LIST_PATH): [
        ConsoleApiError("GET", "https://h" + ESTATE_LIST_PATH, 503, SECRET),
        estate_resp(),          # no entry yet
        estate_resp(estate(-1)),
        estate_resp(estate(0)),
        estate_resp(estate(2)),
    ]})

    make(FakeCapApi(), http).wait_healthy(DP_ID, CI, timeout=300, interval=10)

    assert len(http.calls) == 5
    assert clock.sleeps == [10, 10, 10, 10]


def test_wait_healthy_times_out_with_a_redacted_summary(clock, capsys):
    http = FakeHttp({("GET", ESTATE_LIST_PATH): [estate_resp(estate(0, error="exit status 1"))]})

    with pytest.raises(TimeoutError) as exc:
        make(FakeCapApi(), http).wait_healthy(DP_ID, CI, timeout=60, interval=10)

    msg = str(exc.value)
    assert "health=0" in msg
    assert "details.error=exit status 1" in msg
    assert "leader=node-0" in msg and "realm=0" in msg
    assert SECRET not in msg
    assert SECRET not in capsys.readouterr().out


def test_wait_healthy_raises_at_once_on_a_response_that_is_not_an_estate_list(clock):
    http = FakeHttp({("GET", ESTATE_LIST_PATH): [{"unexpected": True}]})

    with pytest.raises(RuntimeError, match="'data' list"):
        make(FakeCapApi(), http).wait_healthy(DP_ID, CI, timeout=300)
    assert clock.sleeps == []


def test_wait_healthy_never_counts_another_dataplanes_healthy_grid(clock):
    other = estate(2, dataplaneId="other-dp", instanceId="other-ci")
    http = FakeHttp({("GET", ESTATE_LIST_PATH): [estate_resp(other)]})

    with pytest.raises(TimeoutError, match="no AS entry listed yet"):
        make(FakeCapApi(), http).wait_healthy(DP_ID, CI, timeout=30, interval=10)


def test_a_grid_that_never_gets_healthy_fails_provision_without_a_delete(clock):
    api = FakeCapApi(find=[CI])
    http = FakeHttp({("GET", ESTATE_LIST_PATH): [estate_resp(estate(0, error="exit status 1"))]})

    with pytest.raises(TimeoutError):
        make(api, http, healthy_timeout=30).provision(DP_NAME, STORAGE_ID)
    assert api.delete_calls == []
    assert api.provision_calls == []


# --------------------------------------------------------------------------
# Estate entry selection / metadata extraction
# --------------------------------------------------------------------------

def test_estate_entry_is_selected_by_instance_id():
    mine = estate(2)
    other = estate(0, dataplaneId="other-dp", instanceId="other-ci")
    assert _select_estate_entry([other, mine], DP_ID, CI) is mine


def test_estate_entry_instance_id_wins_over_a_dataplane_id_match():
    mine, stale = estate(2), estate(0, instanceId="old-ci")
    assert _select_estate_entry([stale, mine], DP_ID, CI) is mine


def test_estate_entry_falls_back_to_dataplane_id_when_instance_id_does_not_match():
    mine = estate(2, instanceId="different-ci")
    no_ci = estate(2)
    del no_ci["instanceId"]
    other = estate(0, dataplaneId="other-dp", instanceId="other-ci")
    assert _select_estate_entry([other, mine], DP_ID, CI) is mine
    assert _select_estate_entry([other, no_ci], DP_ID, CI) is no_ci


def test_another_dataplanes_entry_alone_means_not_listed_yet():
    other = estate(2, dataplaneId="other-dp", instanceId="other-ci")
    assert _select_estate_entry([other], DP_ID, CI) is None


def test_no_as_entry_means_not_listed_yet():
    assert _select_estate_entry([], DP_ID, CI) is None


def test_several_entries_for_the_same_dataplane_raise():
    with pytest.raises(RuntimeError, match="expected one"):
        _select_estate_entry([estate(2, instanceId="ci-a"), estate(0, instanceId="ci-b")], DP_ID, CI)


def test_metadata_extractor_prefers_the_as_entry_wherever_it_is_nested():
    resp = {"data": [{"id": "EMS", "latestVersion": {"capabilityVersion": "9.9.9"}},
                     {"capability": {"capabilityId": "AS",
                                     "package": {"latestVersion": {"capabilityVersion": "1.21.0"}}}}]}
    assert _extract_latest_version(resp) == "1.21.0"


def test_metadata_extractor_takes_a_single_unlabelled_candidate():
    assert _extract_latest_version({"latestVersion": {"capabilityVersion": "1.21.0"}}) == "1.21.0"


def test_metadata_extractor_raises_on_several_unlabelled_candidates():
    resp = {"data": [{"latestVersion": {"capabilityVersion": "1.20.0"}},
                     {"latestVersion": {"capabilityVersion": "1.21.0"}}]}
    with pytest.raises(RuntimeError, match="cannot determine"):
        _extract_latest_version(resp)


# --------------------------------------------------------------------------
# Orchestrator wiring
# --------------------------------------------------------------------------

@pytest.fixture
def as_and_ems_only(monkeypatch):
    for flag in ("TP_AUTO_IS_PROVISION_FLOGO", "TP_AUTO_IS_PROVISION_BWCE", "TP_AUTO_IS_PROVISION_BW5CE",
                 "TP_AUTO_IS_PROVISION_TIBCOHUB", "TP_AUTO_IS_PROVISION_SPRINGBOOT"):
        monkeypatch.setattr(ENV_T, flag, False)
    monkeypatch.setattr(ENV_T, "TP_AUTO_IS_PROVISION_AS", True)
    monkeypatch.setattr(ENV_T, "TP_AUTO_IS_PROVISION_EMS", True)


def run_orchestrator(monkeypatch, provision_side_effect=None, events=None):
    events = [] if events is None else events
    cli = MagicMock()
    cli.activespaces.provision.side_effect = provision_side_effect or (
        lambda dp, sid: events.append(("as", dp, sid)) or CI)
    report = MagicMock()
    report.is_capability_for_dataplane_created.return_value = False
    report.set_capability.side_effect = lambda dp, cap: events.append(("report", cap))
    monkeypatch.setattr(orch_mod, "ReportYaml", report)

    orch = TibcopOrchestrator(cli)
    orch._provision_and_deploy(DP_NAME, DP_NS, storage_resource_id=STORAGE_ID,
                               on_ems_needed=lambda dp: events.append(("ems", dp)))
    return cli, report, events


def test_orchestrator_provisions_as_before_ems_and_records_it(as_and_ems_only, monkeypatch):
    cli, report, events = run_orchestrator(monkeypatch)

    assert events == [("as", DP_NAME, STORAGE_ID), ("report", "as"), ("ems", DP_NAME)]


def test_orchestrator_calls_as_even_when_the_report_already_has_it(as_and_ems_only, monkeypatch):
    events = []
    cli = MagicMock()
    report = MagicMock()
    report.is_capability_for_dataplane_created.return_value = True
    monkeypatch.setattr(orch_mod, "ReportYaml", report)

    TibcopOrchestrator(cli)._provision_and_deploy(DP_NAME, DP_NS, storage_resource_id=STORAGE_ID,
                                                  on_ems_needed=events.append)
    cli.activespaces.provision.assert_called_once_with(DP_NAME, STORAGE_ID)


def test_orchestrator_propagates_an_as_failure_without_reporting_or_running_ems(as_and_ems_only, monkeypatch):
    events = []
    with pytest.raises(TimeoutError):
        run_orchestrator(monkeypatch, provision_side_effect=TimeoutError("grid not healthy"), events=events)

    # run_orchestrator never returned, so inspect the patched report directly.
    orch_mod.ReportYaml.set_capability.assert_not_called()
    assert events == []  # EMS after it was skipped


def run_with_a_deploy_task(monkeypatch, events, pods_ready, provision_side_effect=None):
    """FLOGO enabled (provisioned OK by a stubbed worker) next to AS; logs calls into `events`."""
    monkeypatch.setattr(ENV_T, "TP_AUTO_IS_PROVISION_FLOGO", True)
    cli = MagicMock()
    cli.activespaces.provision.side_effect = provision_side_effect or (
        lambda dp, sid: events.append(("as", dp, sid)) or CI)
    cli.kubectl.wait_for_provisioner_pods.side_effect = lambda ns: events.append(("pods", ns)) or pods_ready
    report = MagicMock()
    report.is_capability_for_dataplane_created.return_value = False
    report.get_dataplane_info.return_value = None
    report.set_capability.side_effect = lambda dp, cap: events.append(("report", cap))
    monkeypatch.setattr(orch_mod, "ReportYaml", report)

    orch = TibcopOrchestrator(cli)
    monkeypatch.setattr(orch, "_provision_worker",
                        lambda dp, task, results: events.append(("7a", task['key'])) or
                        results.__setitem__(task['key'], True))
    monkeypatch.setattr(orch, "_deploy_worker",
                        lambda dp, ns, task, results: events.append(("7b", task['key'])))
    orch._provision_and_deploy(DP_NAME, DP_NS, storage_resource_id=STORAGE_ID,
                               on_ems_needed=lambda dp: events.append(("ems", dp)))


def test_orchestrator_runs_as_after_7a_and_before_7b(as_and_ems_only, monkeypatch):
    events = []
    run_with_a_deploy_task(monkeypatch, events, pods_ready=True)

    assert events == [("7a", "FLOGO"), ("as", DP_NAME, STORAGE_ID), ("report", "as"),
                      ("pods", DP_NS), ("7b", "FLOGO"), ("ems", DP_NAME)]


def test_orchestrator_runs_as_even_when_7b_returns_early(as_and_ems_only, monkeypatch):
    events = []
    run_with_a_deploy_task(monkeypatch, events, pods_ready=False)

    # Provisioner pods not ready: 7b returns early, but AS already ran and was recorded.
    assert events == [("7a", "FLOGO"), ("as", DP_NAME, STORAGE_ID), ("report", "as"), ("pods", DP_NS)]


def test_orchestrator_as_failure_skips_app_deployment(as_and_ems_only, monkeypatch):
    events = []
    with pytest.raises(TimeoutError):
        run_with_a_deploy_task(monkeypatch, events, pods_ready=True,
                               provision_side_effect=TimeoutError("grid not healthy"))

    assert events == [("7a", "FLOGO")]  # no report, pods wait, 7b or EMS
    orch_mod.ReportYaml.set_capability.assert_not_called()


def test_orchestrator_skips_as_when_the_flag_is_off(as_and_ems_only, monkeypatch):
    monkeypatch.setattr(ENV_T, "TP_AUTO_IS_PROVISION_AS", False)

    cli, report, events = run_orchestrator(monkeypatch)

    cli.activespaces.provision.assert_not_called()
    assert events == [("ems", DP_NAME)]
