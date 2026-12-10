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
# PCP-25475: Spring Boot in CLI mode — orchestrator wiring (generic provision_func /
# custom_deploy hooks) and cli_object/springboot.py (the SB implementation of those hooks).
#
# What these pin, in design terms:
#   * the SB task provisions itself EVEN IF the report already has 'sb' (live CP state
#     decides), and never touches tibcop's provision_capability;
#   * a custom_deploy task never looks in upload/ and never prepares a JSON config;
#   * deploySucceeded: true is written only after the WHOLE chain succeeded, and an
#     exception from deploy_func is recorded as Failure (the tibcop path only logs it);
#   * missing storage / route inputs fail SB with a clear reason;
#   * provision recovery: 4xx raised and never re-sent; uncertain failure -> one more
#     find, reuse a found instance, otherwise raise; never re-POST, never delete.

import inspect

import pytest

import cli_object.orchestrator as orch_mod
import cli_object.springboot as sbcap_mod
from api_object.cp_capability import RedactedApiError
from cli_object.orchestrator import TibcopOrchestrator
from cli_object.springboot import SpringBootRestCapability
from tests.sb_fakes import (
    APP_ID, APP_NAME, BUILD_ID, CI, DP_ID, DP_NAME, DP_NS, IAT_BODY, IAT_SECRET, INGRESS_ID, PUBLIC_URL,
    STORAGE_ID, FakeReport, http_error,
)
from utils.env import ENV

ENV_T = type(ENV)


@pytest.fixture
def sb_only(monkeypatch):
    """Only SB enabled, ingress mode, start ON. Keeps the run to one thread per phase, so
    _start_staggered_threads never sleeps."""
    for flag in ("TP_AUTO_IS_PROVISION_FLOGO", "TP_AUTO_IS_PROVISION_BWCE", "TP_AUTO_IS_PROVISION_BW5CE",
                 "TP_AUTO_IS_PROVISION_TIBCOHUB", "TP_AUTO_IS_PROVISION_EMS"):
        monkeypatch.setattr(ENV_T, flag, False)
    monkeypatch.setattr(ENV_T, "TP_AUTO_IS_PROVISION_SPRINGBOOT", True)
    monkeypatch.setattr(ENV_T, "TP_AUTO_START_SPRINGBOOT_APP", True)
    monkeypatch.setattr(ENV_T, "TP_AUTO_INGRESS_OBJECT", "ingress")
    monkeypatch.setattr(ENV_T, "TP_AUTO_INGRESS_CONTROLLER_SPRINGBOOT", "traefik-springboot")
    monkeypatch.setattr(ENV_T, "TP_AUTO_GATEWAY_CONTROLLER_SPRINGBOOT", "nginx-springboot")
    monkeypatch.setattr(ENV_T, "TP_AUTO_FQDN_SPRINGBOOT", "springboot.localhost.dataplanes.pro")
    monkeypatch.setattr(ENV_T, "SPRINGBOOT_APP_NAME", APP_NAME)
    # A custom_deploy task must never resolve upload/ files.
    monkeypatch.setattr(orch_mod.Helper, "get_file_fullpath_in_upload_folder",
                        staticmethod(lambda name: pytest.fail(f"upload/ lookup for {name!r}")))


# --------------------------------------------------------------------------
# Fakes
# --------------------------------------------------------------------------

class FakeSpringBootHooks:
    """Stands in for SpringBootRestCapability at the hook boundary."""

    def __init__(self, provision=True, deploy=None):
        self._provision = provision
        self._deploy = deploy if deploy is not None else {
            "status": "Running", "endpointPublic": True, "publicEndpointUrl": PUBLIC_URL,
            "testedEndpoint": True}
        self.provision_calls = []
        self.deploy_calls = []

    def provision(self, dp_name, task):
        self.provision_calls.append((dp_name, dict(task)))
        if isinstance(self._provision, BaseException):
            raise self._provision
        return self._provision

    def deploy(self, dp_name, dp_namespace, task):
        self.deploy_calls.append((dp_name, dp_namespace, dict(task)))
        if isinstance(self._deploy, BaseException):
            raise self._deploy
        return self._deploy


class FakeKubectl:
    def __init__(self):
        self.app_pod_waits = []

    def wait_for_provisioner_pods(self, namespace):
        return True

    def wait_for_app_pods(self, namespace, app_name):
        self.app_pod_waits.append(app_name)
        return True


class FakeTibcopCapability:
    def __init__(self):
        self.calls = []

    def provision_capability(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        return "OK"


class FakeCLI:
    def __init__(self, springboot=None):
        self.springboot = springboot or FakeSpringBootHooks()
        self.kubectl = FakeKubectl()
        self.capability = FakeTibcopCapability()


def run_phases(monkeypatch, cli, report, **kwargs):
    report.install(monkeypatch, orch_mod)
    orch = TibcopOrchestrator(cli)
    orch._provision_and_deploy(DP_NAME, DP_NS, storage_resource_id=STORAGE_ID,
                               route_ids={"SB": INGRESS_ID}, **kwargs)
    return orch


# --------------------------------------------------------------------------
# Orchestrator wiring
# --------------------------------------------------------------------------

def test_sb_task_runs_provision_then_custom_deploy_and_writes_the_report(sb_only, monkeypatch):
    cli = FakeCLI()
    report = FakeReport(dataplane_info={"activation": "true"})

    run_phases(monkeypatch, cli, report)

    (dp, task), = cli.springboot.provision_calls
    assert dp == DP_NAME
    assert task["key"] == "SB" and task["report_name"] == "sb" and task["app_name"] == APP_NAME
    assert task["storage_resource_id"] == STORAGE_ID
    assert task["ingress_resource_id"] == INGRESS_ID
    assert task["route_kind"] == "ingress" and task["route_resource_name"] == "traefik-springboot"
    assert task["custom_deploy"] is True and task["endpoint_path"] is None
    assert cli.capability.calls == []  # tibcop cannot provision SB; never asked

    (dp, ns, _task), = cli.springboot.deploy_calls
    assert (dp, ns) == (DP_NAME, DP_NS)

    assert ("capability", "sb") in report.writes
    assert report.app_info == {
        "status": "Running", "endpointPublic": True, "publicEndpointUrl": PUBLIC_URL,
        "testedEndpoint": True, "deploySucceeded": True, "startEnabled": True,
    }
    # Phase 3 is not for SB: it pings its own endpoint inside deploy_func.
    assert cli.kubectl.app_pod_waits == []


def test_gateway_mode_hands_the_gateway_resource_to_the_sb_task(sb_only, monkeypatch):
    monkeypatch.setattr(ENV_T, "TP_AUTO_INGRESS_OBJECT", "gateway")
    cli = FakeCLI()

    run_phases(monkeypatch, cli, FakeReport(), use_gateway=True)

    _, task = cli.springboot.provision_calls[0]
    assert task["gateway_resource_id"] == INGRESS_ID
    assert "ingress_resource_id" not in task
    assert task["route_kind"] == "gateway" and task["route_resource_name"] == "nginx-springboot"


def test_provision_func_runs_even_when_the_report_already_has_sb(sb_only, monkeypatch):
    """The report says nothing about whether the instance is still there and green; the
    deploy step depends on both, so the live CP state decides."""
    cli = FakeCLI()
    report = FakeReport(capabilities={"sb"})

    run_phases(monkeypatch, cli, report)

    assert len(cli.springboot.provision_calls) == 1
    assert len(cli.springboot.deploy_calls) == 1


def test_a_failed_provision_writes_nothing_and_skips_the_deploy(sb_only, monkeypatch):
    """Nothing written -> the recipe's deploy-sb task falls back to the browser path."""
    cli = FakeCLI(FakeSpringBootHooks(provision=RuntimeError("wait_green timed out")))
    report = FakeReport()

    run_phases(monkeypatch, cli, report)

    assert report.writes == []
    assert cli.springboot.deploy_calls == []


def test_tasks_without_provision_func_keep_the_report_skip(sb_only, monkeypatch):
    """The tibcop path is unchanged: a recorded capability is still skipped."""
    cli = FakeCLI()
    report = FakeReport(capabilities={"flogo"}).install(monkeypatch, orch_mod)
    results = {}

    TibcopOrchestrator(cli)._provision_worker(DP_NAME, {"key": "FLOGO", "report_name": "flogo"}, results)

    assert results == {"FLOGO": True}
    assert cli.capability.calls == []
    assert report.writes == []


def test_sb_disabled_never_touches_the_sb_hooks(sb_only, monkeypatch):
    monkeypatch.setattr(ENV_T, "TP_AUTO_IS_PROVISION_SPRINGBOOT", False)

    class NoSpringBootCLI(FakeCLI):
        @property
        def springboot(self):
            raise AssertionError("cli.springboot accessed with SB disabled")

        @springboot.setter
        def springboot(self, value):
            pass

    run_phases(monkeypatch, NoSpringBootCLI(), FakeReport())


def test_the_workers_stay_generic():
    """No capability-key branch in the workers: SB plugs in through task fields only."""
    for method in (TibcopOrchestrator._provision_worker, TibcopOrchestrator._deploy_worker,
                   TibcopOrchestrator._custom_deploy):
        src = inspect.getsource(method)
        assert "'SB'" not in src and '"SB"' not in src, method.__name__


# --------------------------------------------------------------------------
# custom_deploy in _deploy_worker
# --------------------------------------------------------------------------

def sb_task(deploy_func, start_enabled=True):
    return {"key": "SB", "report_name": "sb", "app_name": APP_NAME, "custom_deploy": True,
            "deploy_func": deploy_func, "start_enabled": start_enabled, "endpoint_path": None,
            "storage_resource_id": STORAGE_ID, "ingress_resource_id": INGRESS_ID,
            "route_kind": "ingress", "route_resource_name": "traefik-springboot"}


def test_an_exception_from_deploy_func_is_recorded_as_failure(sb_only, monkeypatch):
    report = FakeReport().install(monkeypatch, orch_mod)
    results = {}

    def boom(dp_name, dp_namespace, task):
        raise RuntimeError("make_public read-back not public")

    TibcopOrchestrator(FakeCLI())._deploy_worker(DP_NAME, DP_NS, sb_task(boom, False), results)

    assert results == {"SB": False}
    assert report.app_info == {"status": "Failure", "deploySucceeded": False, "startEnabled": False,
                               "endpointPublic": False, "testedEndpoint": False, "publicEndpointUrl": ""}


@pytest.mark.parametrize("returned", [None, False, {}, {"endpointPublic": True}, "Running"])
def test_a_deploy_func_without_report_fields_is_a_failure(sb_only, monkeypatch, returned):
    report = FakeReport().install(monkeypatch, orch_mod)
    results = {}

    TibcopOrchestrator(FakeCLI())._deploy_worker(DP_NAME, DP_NS, sb_task(lambda *a: returned), results)

    assert results == {"SB": False}
    assert report.app_info["deploySucceeded"] is False
    assert ("deploySucceeded", True) not in report.writes


def test_a_custom_deploy_task_ignores_the_report_skip(sb_only, monkeypatch, capsys):
    """A report saying success with the same toggle must NOT skip a custom_deploy task: the
    capability instance may have been replaced since, and only live state can tell."""
    FakeReport(app_info={"status": "Running", "deploySucceeded": True, "startEnabled": True}).install(
        monkeypatch, orch_mod)
    calls = []
    results = {}

    TibcopOrchestrator(FakeCLI())._deploy_worker(
        DP_NAME, DP_NS, sb_task(lambda *a: calls.append(a) or {"status": "Running"}), results)

    assert len(calls) == 1 and results == {"SB": True}
    assert "Re-validating app" in capsys.readouterr().out


def test_non_custom_tasks_keep_the_report_skip(sb_only, monkeypatch):
    FakeReport(app_info={"status": "Running", "deploySucceeded": True, "startEnabled": True}).install(
        monkeypatch, orch_mod)
    calls = []
    results = {}
    task = {"key": "BWCE", "report_name": "bwce", "app_name": "rest-bwce-1", "app_file": "x.ear",
            "deploy_config": "bwce-payload.json", "start_enabled": True,
            "deploy_func": lambda *a: calls.append(a) or True}

    TibcopOrchestrator(FakeCLI())._deploy_worker(DP_NAME, DP_NS, task, results)

    assert calls == [] and results == {"BWCE": True}


def test_a_replaced_instance_gets_its_app_redeployed_despite_a_success_report(sb_only, monkeypatch, jar):
    """The scenario behind the rule: the report says SB deployed fine, but the SB instance
    was deleted; provision_func creates a new one, and the deploy chain must run on it."""
    report = FakeReport(capabilities={"sb"}, app_info={
        "status": "Running", "deploySucceeded": True, "startEnabled": True, "testedEndpoint": True})
    cap, cp, sb = make_cap(cp_api=FakeCpApi(find=(None,), provision="new-ci"), jar_path=jar)
    cli = FakeCLI(springboot=cap)
    monkeypatch.setattr(sbcap_mod, "ENV", ENV)

    run_phases(monkeypatch, cli, report)

    assert cp.count("provision") == 1
    assert ("wait_green", DP_ID, "new-ci") in cp.calls
    assert sb.steps == ["wait_ready", "ensure_buildpack", "ensure_build", "ensure_app", "make_public",
                        "ensure_running", "ping"]
    assert report.app_info["deploySucceeded"] is True


def test_a_previous_failure_is_redeployed_and_every_field_rewritten(sb_only, monkeypatch):
    report = FakeReport(app_info={"status": "Failure", "deploySucceeded": False,
                                  "startEnabled": True}).install(monkeypatch, orch_mod)
    results = {}
    fields = {"status": "Running", "endpointPublic": True, "publicEndpointUrl": PUBLIC_URL,
              "testedEndpoint": True}

    TibcopOrchestrator(FakeCLI())._deploy_worker(DP_NAME, DP_NS, sb_task(lambda *a: fields), results)

    assert results == {"SB": True}
    assert report.app_info == dict(fields, deploySucceeded=True, startEnabled=True)


def test_a_toggle_change_redeploys_a_custom_deploy_task(sb_only, monkeypatch):
    FakeReport(app_info={"status": "Deployed", "deploySucceeded": True, "startEnabled": False}).install(
        monkeypatch, orch_mod)
    calls = []

    TibcopOrchestrator(FakeCLI())._deploy_worker(
        DP_NAME, DP_NS, sb_task(lambda *a: calls.append(a) or {"status": "Running"}, True), {})

    assert len(calls) == 1


# --------------------------------------------------------------------------
# SpringBootRestCapability (the real hooks) with fake API classes
# --------------------------------------------------------------------------

class FakeCpClient:
    def __init__(self):
        self.resolved = []

    def resolve_dataplane_id(self, name):
        self.resolved.append(name)
        return DP_ID


class FakeCpApi:
    def __init__(self, find=(None,), provision=CI, green=None):
        self.find_answers = list(find)
        self.provision_effect = provision
        self.green_effect = green
        self.calls = []

    def resolve_dataplane_id(self, dp_name):
        self.calls.append(("resolve", dp_name))
        return DP_ID

    def find_instance(self, dp_id, capability_id):
        self.calls.append(("find", dp_id, capability_id))
        return self.find_answers.pop(0) if len(self.find_answers) > 1 else self.find_answers[0]

    def provision(self, dp_id, capability_id, schema, capability_version=None):
        self.calls.append(("provision", dp_id, capability_id, schema, capability_version))
        if isinstance(self.provision_effect, BaseException):
            raise self.provision_effect
        return self.provision_effect

    def wait_green(self, dp_id, ci, timeout=600, interval=10):
        self.calls.append(("wait_green", dp_id, ci))
        if isinstance(self.green_effect, BaseException):
            raise self.green_effect

    def delete_instance(self, *args, **kwargs):
        raise AssertionError("SB production code must never delete an instance")

    def count(self, name):
        return sum(1 for c in self.calls if c[0] == name)


class FakeSbApi:
    def __init__(self, fail_at=None):
        self.fail_at = fail_at
        self.steps = []
        self.route = None

    def _step(self, name, result):
        self.steps.append(name)
        if name == self.fail_at:
            raise RuntimeError(f"{name} broke")
        return result

    def wait_ready(self, timeout=300):
        return self._step("wait_ready", None)

    def ensure_buildpack(self):
        return self._step("ensure_buildpack", ("preview-0.1", "25-temurin17-jre-alpine"))

    build_exists = False

    def ensure_build(self, name, jar, base_version, base_image_tag):
        # Like the real one: the jar callable is only resolved when a build must be created.
        jar_path = None if self.build_exists else (jar() if callable(jar) else jar)
        self.build_args = (name, jar_path, base_version, base_image_tag)
        return self._step("ensure_build", BUILD_ID)

    def ensure_app(self, build_id, app_name, namespace):
        self.app_args = (build_id, app_name, namespace)
        return self._step("ensure_app", APP_ID)

    def make_public(self, app_id, namespace, route):
        self.route = route
        return self._step("make_public", PUBLIC_URL)

    def ensure_running(self, app_id, namespace, timeout=300):
        return self._step("ensure_running", None)

    def ensure_stopped(self, app_id, namespace, timeout=300):
        return self._step("ensure_stopped", None)

    def ping(self, public_endpoint, timeout=300, verify=True):
        self.ping_timeout = timeout
        self.ping_verify = verify
        return self._step("ping", True)


@pytest.fixture
def jar(tmp_path):
    path = tmp_path / "sb-observability-metrics-app-1.0.0.jar"
    path.write_bytes(b"PK")
    return str(path)


def make_cap(cp_api=None, sb_api=None, jar_path=None, jar_resolver=None):
    cp_api = cp_api or FakeCpApi()
    sb_api = sb_api or FakeSbApi()
    cap = SpringBootRestCapability(
        cp_client_factory=FakeCpClient,
        sb_client_factory=lambda dp_id: ("sb-client", dp_id),
        jar_resolver=jar_resolver or (lambda name, repo, tag: jar_path),
        cp_api_cls=lambda client: cp_api,
        sb_api_cls=lambda client: sb_api,
    )
    return cap, cp_api, sb_api


def test_the_ping_wait_uses_the_configured_timeout(sb_only, jar):
    cap, _, sb = make_cap(jar_path=jar)
    cap.ping_timeout = 420

    cap.deploy(DP_NAME, DP_NS, sb_task(None, start_enabled=True))

    assert sb.ping_timeout == 420


def test_lazy_caches_build_each_client_once_across_threads(sb_only):
    """The hooks run on worker threads; the caches are lock-guarded."""
    import threading
    import time as real_time

    built = {"cp": 0, "sb": 0, "resolve": 0}

    class SlowCpClient:
        def _request(self, method, path, timeout=None, **kwargs):
            built["resolve"] += 1
            real_time.sleep(0.01)  # widen the race window
            return {"response": [{"id": DP_ID, "name": DP_NAME}]}

    def cp_factory():
        built["cp"] += 1
        real_time.sleep(0.01)
        return SlowCpClient()

    def sb_factory(dp_id):
        built["sb"] += 1
        real_time.sleep(0.01)
        return "sb-client"

    cap = SpringBootRestCapability(cp_client_factory=cp_factory, sb_client_factory=sb_factory,
                                   sb_api_cls=lambda client: object())
    results = []
    barrier = threading.Barrier(8)

    def worker():
        barrier.wait()
        results.append(cap._sb(cap._dp_id(DP_NAME)))

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert built == {"cp": 1, "sb": 1, "resolve": 1}
    assert len({id(r) for r in results}) == 1


def test_a_dataplane_lookup_failure_is_redacted(sb_only, monkeypatch, capsys):
    """resolve_dataplane_id runs on the raw ConsoleApiClient, whose error carries the body."""
    import traceback

    class LeakyCpClient:
        def resolve_dataplane_id(self, name):
            raise AssertionError("the raw client lookup must not be used")

        def _request(self, method, path, timeout=None, **kwargs):
            raise http_error("GET", path, 500, IAT_BODY)

    cap = SpringBootRestCapability(cp_client_factory=LeakyCpClient)
    with pytest.raises(RedactedApiError) as exc:
        cap.provision(DP_NAME, sb_task(None))
    assert IAT_SECRET not in str(exc.value)
    assert exc.value.__cause__ is None and exc.value.__context__ is None

    # Through the worker, which prints the traceback.
    FakeReport().install(monkeypatch, orch_mod)
    TibcopOrchestrator(FakeCLI())._provision_worker(DP_NAME, dict(sb_task(None), provision_func=cap.provision), {})
    out = capsys.readouterr()
    assert IAT_SECRET not in out.out + out.err
    assert "GET /cp/api/v1/data-planes -> HTTP 500" in out.out + out.err
    with pytest.raises(RedactedApiError):
        cap._dp_id(DP_NAME)
    assert IAT_SECRET not in "".join(traceback.format_exception(exc.value))


def test_a_missing_dataplane_still_raises_its_own_message(sb_only):
    class NoDpClient:
        def _request(self, method, path, timeout=None, **kwargs):
            return {"response": [{"id": "other", "name": "k8s-auto-bmdp1"}]}

    with pytest.raises(RuntimeError, match="not found"):
        SpringBootRestCapability(cp_client_factory=NoDpClient).provision(DP_NAME, sb_task(None))


def test_constructing_the_hooks_makes_no_call(sb_only):
    """TibcopCLI builds this on every CLI run, SB enabled or not."""
    def explode(*a):
        raise AssertionError("client built eagerly")

    SpringBootRestCapability(cp_client_factory=explode, sb_client_factory=explode)


def test_the_default_sb_client_targets_the_dp_scoped_public_base(sb_only, monkeypatch):
    seen = []
    monkeypatch.setattr(sbcap_mod.ConsoleApiClient, "from_auto_token",
                        classmethod(lambda cls, base_url=None, **kw: seen.append((base_url, kw)) or "client"))

    sbcap_mod._default_sb_client(DP_ID)
    sbcap_mod._default_cp_client()

    assert seen == [(f"https://springboot.localhost.dataplanes.pro/tibco/sb/{DP_ID}/public", {"verify": True}),
                    (None, {"verify": True})]


@pytest.mark.parametrize("self_signed,verify", [(False, True), (True, False)])
def test_tls_verification_follows_the_self_signed_flag(sb_only, monkeypatch, jar, self_signed, verify):
    """TPSEC-166: verification stays on unless TP_IS_CERT_SELF_SIGNED, for both clients and the ping."""
    monkeypatch.setattr(ENV_T, "TP_IS_CERT_SELF_SIGNED", self_signed)
    seen = []
    monkeypatch.setattr(sbcap_mod.ConsoleApiClient, "from_auto_token",
                        classmethod(lambda cls, base_url=None, **kw: seen.append(kw["verify"]) or "client"))

    sbcap_mod._default_sb_client(DP_ID)
    sbcap_mod._default_cp_client()
    cap, cp, sb = make_cap(jar_path=jar)
    cap.deploy(DP_NAME, DP_NS, sb_task(None))

    assert seen == [verify, verify]
    assert sb.ping_verify is verify


def test_provision_body_ingress_mode(sb_only):
    cap, cp, sb = make_cap()

    assert cap.provision(DP_NAME, sb_task(None)) is True

    provision = [c for c in cp.calls if c[0] == "provision"][0]
    _, dp_id, cap_id, schema, version = provision
    assert (dp_id, cap_id, version) == (DP_ID, "SB", None)
    assert schema == {
        "path-prefix": f"/tibco/sb/{DP_ID}",
        "storage-class-resource-instance-id": STORAGE_ID,
        "ingress-controller-resource-instance-id": INGRESS_ID,
        "fluentbit-sidecar-enabled": True,
    }
    assert ("wait_green", DP_ID, CI) in cp.calls
    assert sb.steps == ["wait_ready"]


def test_provision_body_gateway_mode(sb_only):
    cap, cp, _ = make_cap()
    task = dict(sb_task(None), route_kind="gateway", route_resource_name="nginx-springboot",
                gateway_resource_id="gw-1")
    del task["ingress_resource_id"]

    cap.provision(DP_NAME, task)

    schema = [c for c in cp.calls if c[0] == "provision"][0][3]
    assert schema["gateway-resource-instance-id"] == "gw-1"


def test_an_existing_instance_is_reused_and_still_waited_on(sb_only):
    cap, cp, sb = make_cap(cp_api=FakeCpApi(find=(CI,)))

    assert cap.provision(DP_NAME, sb_task(None)) is True

    assert cp.count("provision") == 0
    assert ("wait_green", DP_ID, CI) in cp.calls
    assert sb.steps == ["wait_ready"]


@pytest.mark.parametrize("missing,message", [
    ("storage_resource_id", "missing storage resource id"),
    ("ingress_resource_id", "missing ingress resource id ('traefik-springboot')"),
])
def test_missing_inputs_fail_sb_with_a_clear_reason(sb_only, missing, message):
    cap, cp, _ = make_cap()
    task = dict(sb_task(None), **{missing: None})

    with pytest.raises(RuntimeError) as exc:
        cap.provision(DP_NAME, task)

    assert message in str(exc.value)
    # Nothing looked up or provisioned on half the inputs (only the dpId was resolved).
    assert [c[0] for c in cp.calls] == ["resolve"]


def test_missing_route_name_fails_the_deploy_clearly(sb_only, jar):
    cap, _, sb = make_cap(jar_path=jar)

    with pytest.raises(RuntimeError, match="missing route resource name"):
        cap.deploy(DP_NAME, DP_NS, dict(sb_task(None), route_resource_name=None))
    assert sb.steps == []


def test_missing_route_through_the_worker_records_nothing(sb_only, monkeypatch):
    report = FakeReport().install(monkeypatch, orch_mod)
    cap, _, _ = make_cap()
    results = {}

    TibcopOrchestrator(FakeCLI())._provision_worker(
        DP_NAME, dict(sb_task(None), ingress_resource_id=None, provision_func=cap.provision), results)

    assert results == {"SB": False}
    assert report.writes == []


@pytest.mark.parametrize("status", [400, 409, 422])
def test_a_4xx_provision_is_raised_and_never_resent(sb_only, status):
    cp = FakeCpApi(provision=RedactedApiError("POST", "/cp/api/v1/.../SB", status, "errorCode=X"))
    cap, cp, _ = make_cap(cp_api=cp)

    with pytest.raises(RedactedApiError):
        cap.provision(DP_NAME, sb_task(None))

    assert cp.count("provision") == 1
    assert cp.count("find") == 1  # only the initial lookup; a 4xx is not "uncertain"
    assert cp.count("wait_green") == 0


@pytest.mark.parametrize("status", [None, 500, 504])
def test_an_uncertain_failure_reuses_an_instance_found_afterwards(sb_only, status):
    cp = FakeCpApi(find=(None, CI), provision=RedactedApiError("POST", "/x", status, "timed out"))
    cap, cp, sb = make_cap(cp_api=cp)

    assert cap.provision(DP_NAME, sb_task(None)) is True

    assert cp.count("provision") == 1  # never re-POSTed
    assert cp.count("find") == 2
    assert ("wait_green", DP_ID, CI) in cp.calls
    assert sb.steps == ["wait_ready"]


def test_an_uncertain_failure_with_no_instance_found_is_raised_not_retried(sb_only):
    cp = FakeCpApi(find=(None, None), provision=RedactedApiError("POST", "/x", None, "timed out"))
    cap, cp, _ = make_cap(cp_api=cp)

    with pytest.raises(RuntimeError, match="not re-sending"):
        cap.provision(DP_NAME, sb_task(None))

    assert cp.count("provision") == 1
    assert cp.count("find") == 2


def test_a_release_failure_after_creation_is_raised(sb_only):
    cp = FakeCpApi(provision=RuntimeError("SB instance 'x' was created but not all releases deployed"))
    cap, cp, _ = make_cap(cp_api=cp)

    with pytest.raises(RuntimeError, match="not all releases deployed"):
        cap.provision(DP_NAME, sb_task(None))
    assert cp.count("find") == 1 and cp.count("wait_green") == 0


def test_a_green_timeout_fails_the_provision(sb_only):
    cap, _, sb = make_cap(cp_api=FakeCpApi(find=(CI,), green=TimeoutError("not green after 600s")))

    with pytest.raises(TimeoutError):
        cap.provision(DP_NAME, sb_task(None))
    assert sb.steps == []


def test_deploy_chain_with_start_enabled(sb_only, jar):
    cap, _, sb = make_cap(jar_path=jar)

    fields = cap.deploy(DP_NAME, DP_NS, sb_task(None, start_enabled=True))

    assert sb.steps == ["ensure_buildpack", "ensure_build", "ensure_app", "make_public",
                        "ensure_running", "ping"]
    assert sb.build_args == (APP_NAME, jar, "preview-0.1", "25-temurin17-jre-alpine")
    assert sb.app_args == (BUILD_ID, APP_NAME, DP_NS)
    assert sb.route["kind"] == "ingress" and sb.route["resource_name"] == "traefik-springboot"
    assert sb.route["host"] == "springboot.localhost.dataplanes.pro"
    assert fields == {"status": "Running", "endpointPublic": True, "publicEndpointUrl": PUBLIC_URL,
                      "testedEndpoint": True}


def test_deploy_chain_with_start_disabled_stops_the_app(sb_only, jar):
    """Toggle off must not leave an app a previous run started running behind 'Deployed',
    and testedEndpoint is written false so a stale true is overwritten."""
    cap, _, sb = make_cap(jar_path=jar)

    fields = cap.deploy(DP_NAME, DP_NS, sb_task(None, start_enabled=False))

    assert sb.steps == ["ensure_buildpack", "ensure_build", "ensure_app", "make_public", "ensure_stopped"]
    assert fields == {"status": "Deployed", "endpointPublic": True, "publicEndpointUrl": PUBLIC_URL,
                      "testedEndpoint": False}


def test_the_jar_is_resolved_like_the_gui_path(sb_only, monkeypatch, jar):
    monkeypatch.setattr(ENV_T, "SPRINGBOOT_APP_FILE_NAME", "sb-observability-metrics-app-1.0.0.jar")
    monkeypatch.setattr(ENV_T, "TP_AUTO_APP_RELEASE_REPO", "tibco/platform-provisioner")
    monkeypatch.setattr(ENV_T, "TP_AUTO_APP_RELEASE_TAG", "test-apps-v1.0.0")
    seen = []
    cap, _, _ = make_cap(jar_resolver=lambda *args: seen.append(args) or jar)

    cap.deploy(DP_NAME, DP_NS, sb_task(None))

    assert seen == [("sb-observability-metrics-app-1.0.0.jar", "tibco/platform-provisioner", "test-apps-v1.0.0")]


def test_the_default_jar_resolver_is_the_gui_helper():
    assert SpringBootRestCapability()._jar_resolver is sbcap_mod.Helper.get_app_file_fullpath


@pytest.mark.parametrize("fail_at,start", [("ensure_buildpack", True), ("ensure_build", True),
                                           ("ensure_app", True), ("make_public", True),
                                           ("ensure_running", True), ("ping", True),
                                           ("ensure_stopped", False)])
def test_a_partial_chain_never_records_deploy_succeeded(sb_only, monkeypatch, jar, fail_at, start):
    """Any step failing -> Failure / deploySucceeded false, and the steps after it never run.
    A half-written success would make the next run skip public/ping."""
    report = FakeReport().install(monkeypatch, orch_mod)
    cap, _, sb = make_cap(sb_api=FakeSbApi(fail_at=fail_at), jar_path=jar)
    results = {}

    TibcopOrchestrator(FakeCLI())._deploy_worker(DP_NAME, DP_NS, sb_task(cap.deploy, start), results)

    assert results == {"SB": False}
    assert sb.steps[-1] == fail_at
    assert ("deploySucceeded", True) not in report.writes
    assert report.app_info == {"status": "Failure", "deploySucceeded": False, "startEnabled": start,
                               "endpointPublic": False, "testedEndpoint": False, "publicEndpointUrl": ""}


def test_a_failed_jar_download_is_a_task_failure_not_a_process_exit(sb_only, monkeypatch):
    """Helper.get_app_file_fullpath sys.exit()s (code 0) on a failed download; SystemExit
    would sail past every `except Exception` and end the CLI run looking green."""
    report = FakeReport().install(monkeypatch, orch_mod)

    def exiting_resolver(*args):
        raise SystemExit()

    cap, _, sb = make_cap(jar_resolver=exiting_resolver)
    results = {}

    TibcopOrchestrator(FakeCLI())._deploy_worker(DP_NAME, DP_NS, sb_task(cap.deploy), results)

    assert results == {"SB": False}
    assert report.app_info["status"] == "Failure"
    assert sb.steps == ["ensure_buildpack"]  # failed inside ensure_build, before anything else


def test_an_existing_build_never_resolves_the_jar(sb_only):
    """A re-run in a fresh container must not need the release download when the build exists."""
    calls = []
    sb = FakeSbApi()
    sb.build_exists = True
    cap, _, _ = make_cap(sb_api=sb, jar_resolver=lambda *a: calls.append(a) or pytest.fail("resolved"))

    fields = cap.deploy(DP_NAME, DP_NS, sb_task(None))

    assert calls == []
    assert fields["status"] == "Running"


def test_a_failing_download_does_not_matter_when_the_build_exists(sb_only):
    """Including the Start on -> off case: the stop must still happen."""
    def exiting_resolver(*args):
        raise SystemExit()

    sb = FakeSbApi()
    sb.build_exists = True
    cap, _, _ = make_cap(sb_api=sb, jar_resolver=exiting_resolver)

    fields = cap.deploy(DP_NAME, DP_NS, sb_task(None, start_enabled=False))

    assert sb.steps[-1] == "ensure_stopped"
    assert fields["status"] == "Deployed"


def test_a_missing_build_resolves_the_jar_exactly_once(sb_only, jar):
    calls = []
    cap, _, sb = make_cap(jar_resolver=lambda *a: calls.append(a) or jar)

    cap.deploy(DP_NAME, DP_NS, sb_task(None))

    assert len(calls) == 1
    assert sb.build_args[1] == jar


def test_a_failure_clears_the_previous_runs_success_fields(sb_only, monkeypatch):
    """A failed chain proves none of an earlier run's endpointPublic/URL/testedEndpoint."""
    report = FakeReport(app_info={"status": "Running", "deploySucceeded": True, "startEnabled": True,
                                  "endpointPublic": True, "publicEndpointUrl": PUBLIC_URL,
                                  "testedEndpoint": True}).install(monkeypatch, orch_mod)

    def boom(*args):
        raise RuntimeError("ping: HTTP 500")

    TibcopOrchestrator(FakeCLI())._deploy_worker(DP_NAME, DP_NS, sb_task(boom, True), {})

    assert report.app_info == {"status": "Failure", "deploySucceeded": False, "startEnabled": True,
                               "endpointPublic": False, "testedEndpoint": False, "publicEndpointUrl": ""}


# --------------------------------------------------------------------------
# Step 5: the SB route resource is created with the others
# --------------------------------------------------------------------------

class FakeResource:
    def __init__(self):
        self.ids = {f"{DP_NAME}-storage": STORAGE_ID}
        self.created = []

    def get_resource_id_by_name(self, dp_name, name):
        return self.ids.get(name)

    def create_ingress_resource(self, dp_name, name, fqdn):
        self.created.append(("ingress", name, fqdn))
        self.ids[name] = INGRESS_ID

    def create_gateway_api_resource(self, dp_name, resource_name, gateway_name, gateway_namespace, fqdn,
                                    gateway_section_name):
        self.created.append(("gateway", resource_name, fqdn))
        self.ids[resource_name] = "gw-1"


class FakeDataPlane:
    def register_k8s_dataplane(self, *args):
        return "ok"


@pytest.mark.parametrize("ingress_object,kind,name,route_id", [
    ("ingress", "ingress", "traefik-springboot", INGRESS_ID),
    ("gateway", "gateway", "nginx-springboot", "gw-1"),
])
def test_dataplane_setup_creates_the_springboot_route_resource(sb_only, monkeypatch, ingress_object, kind,
                                                               name, route_id):
    monkeypatch.setattr(ENV_T, "TP_AUTO_IS_CREATE_DP", True)
    monkeypatch.setattr(ENV_T, "TP_AUTO_INGRESS_OBJECT", ingress_object)
    FakeReport(dataplane_info={"healthStatus": "green"}).install(monkeypatch, orch_mod)
    cli = FakeCLI()
    cli.dataplane = FakeDataPlane()
    cli.resource = FakeResource()
    orch = TibcopOrchestrator(cli)
    captured = {}
    monkeypatch.setattr(orch, "_provision_and_deploy",
                        lambda *args, **kwargs: captured.update(args=args, kwargs=kwargs))

    orch.run_dataplane_setup(DP_NAME, DP_NS)

    assert cli.resource.created == [(kind, name, "springboot.localhost.dataplanes.pro")]
    dp, ns, storage_id, route_ids, use_gateway, _ems = captured["args"]
    assert (storage_id, route_ids, use_gateway) == (STORAGE_ID, {"SB": route_id}, ingress_object == "gateway")
