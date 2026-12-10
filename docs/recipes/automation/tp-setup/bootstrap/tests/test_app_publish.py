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
# PCP-28817: the Hub CLI tab's *-build-and-deploy cases make the endpoint public after
# deploying, like GUI Automation's "Create And Start App", for the app the payload names only
# (no first-app fallback). The bundled sample apps are then requested on a path they really
# serve (verified on ins-owen-mcp-280: rest-bwce-1.ear has POST /resource and no /swagger/);
# a user-uploaded file is made public without a guessed request.

import json
import types

import pytest

from api_object.test_app_endpoint import AppEndpointApi
from cli_object import app_publish
from cli_object.app_publish import SAMPLE_APP_REQUESTS, build_deploy_and_test, is_sample_app
from utils.env import ENV

DP = "k8s-auto-dp1"
SAMPLE_FILES = {"BWCE": ENV.BWCE_APP_FILE_NAME, "BW5CE": ENV.BW5CE_APP_FILE_NAME, "FLOGO": ENV.FLOGO_APP_FILE_NAME}
ENV_T = type(ENV)


@pytest.fixture(autouse=True)
def dp_on_hub_cluster(monkeypatch):
    # The pod wait runs only when the Data Plane namespace is on the Hub's cluster; most tests
    # pin that path.
    monkeypatch.setattr(ENV_T, "IS_CLUSTER_ACCESSIBLE", True)
    _namespace_labels(monkeypatch, {app_publish.DP_ID_LABEL: DP_ID})


DP_ID = "dp-abc123"


def _namespace_labels(monkeypatch, labels):
    """The Hub's cluster has the namespace, with these labels (None: no such namespace)."""
    output = "" if labels is None else json.dumps({"metadata": {"name": "ns1", "labels": labels}})
    monkeypatch.setattr(app_publish.Helper, "get_command_output",
                        staticmethod(lambda command, *a, **k: output if "get namespace" in command else ""))


class FakeCli:
    def __init__(self, deploy_ok=True, pods_ok=True, endpoint_ok=True, cp_answers=None):
        self.calls = []
        # (path -> list of answers, the last repeats) for the CP-side instances wait.
        cp_answers = cp_answers or {"public/v1/dp/apps": [[{"id": "a1", "name": "rest-bwce-cli1"}]],
                                    "public/v1/dp/apps/a1/instances": [[{"name": "pod-1"}]]}
        queues = {k: list(v) for k, v in cp_answers.items()}

        def cp_call(capability, dp_name, path):
            self.calls.append(("cp", path))
            queue = queues[path]
            return queue.pop(0) if len(queue) > 1 else queue[0]

        def deploy(*args):
            self.calls.append(("deploy",) + args)
            return deploy_ok

        def pods(namespace, app_name, timeout):
            self.calls.append(("pods", namespace, app_name))
            return pods_ok

        def endpoint(dp_name, capability, app_name, path, method, allow_fallback, request_endpoint):
            self.calls.append(("endpoint", capability, app_name, method, path, allow_fallback, request_endpoint))
            return endpoint_ok

        module = types.SimpleNamespace(build_and_deploy_app=deploy)
        self.bwce = self.bw5ce = self.flogo = module
        self.kubectl = types.SimpleNamespace(wait_for_app_pods=pods)
        self.endpoint_api = types.SimpleNamespace(test_app_endpoint=endpoint)
        self.dataplane = types.SimpleNamespace(get_dataplane_id=lambda dp_name: DP_ID)
        self.cp_rest = types.SimpleNamespace(call_cp_rest_api=cp_call)

    def kinds(self):
        return [c[0] for c in self.calls]


def _payload(tmp_path, **fields):
    path = tmp_path / "payload.json"
    path.write_text(json.dumps({"appName": "rest-bwce-cli1", "replicas": 1, **fields}))
    return str(path)


def test_sample_app_requests_are_the_ones_the_samples_serve():
    assert SAMPLE_APP_REQUESTS == {"BWCE": ("POST", "/resource"), "BW5CE": ("GET", "/"), "FLOGO": ("GET", "/")}


@pytest.mark.parametrize("capability", ["BWCE", "BW5CE", "FLOGO"])
def test_sample_app_is_published_and_requested(tmp_path, capability):
    cli = FakeCli()
    app_file = f"upload/{SAMPLE_FILES[capability]}"
    assert build_deploy_and_test(cli, capability, DP, None, app_file, _payload(tmp_path)) is True
    method, path = SAMPLE_APP_REQUESTS[capability]
    assert cli.calls[1:] == [
        ("pods", f"{DP}ns", "rest-bwce-cli1"),
        ("endpoint", capability, "rest-bwce-cli1", method, path, False, True),
    ]


@pytest.mark.parametrize("capability", ["BWCE", "BW5CE", "FLOGO"])
def test_uploaded_app_is_published_without_a_guessed_request(tmp_path, capability):
    cli = FakeCli()
    assert build_deploy_and_test(cli, capability, DP, "ns1", "upload/my-own-app.ear", _payload(tmp_path)) is True
    assert cli.calls[-1][-1] is False  # request_endpoint


@pytest.mark.parametrize("path, expected", [
    ("upload/rest-bwce-1.ear", True), ("upload/REST-BWCE-1.EAR", True), ("upload/other.ear", False),
    ("", False), (None, False)])
def test_is_sample_app(path, expected, monkeypatch):
    monkeypatch.setattr(app_publish, "ENV", types.SimpleNamespace(
        BWCE_APP_FILE_NAME="rest-bwce-1.ear", BW5CE_APP_FILE_NAME="x", FLOGO_APP_FILE_NAME="y"))
    assert is_sample_app("BWCE", path) is expected


def test_failed_deploy_stops_before_publishing(tmp_path):
    cli = FakeCli(deploy_ok=False)
    assert build_deploy_and_test(cli, "BWCE", DP, "ns1", "upload/app", _payload(tmp_path)) is False
    assert cli.kinds() == ["deploy"]


def test_replicas_zero_deploys_without_publishing(tmp_path):
    cli = FakeCli()
    assert build_deploy_and_test(cli, "BWCE", DP, "ns1", "upload/app", _payload(tmp_path, replicas=0)) is True
    assert cli.kinds() == ["deploy"]


@pytest.mark.parametrize("cli_kwargs, steps", [
    ({"pods_ok": False}, ["deploy", "pods"]),
    ({"endpoint_ok": False}, ["deploy", "pods", "endpoint"]),
])
def test_unready_pods_or_failed_endpoint_fail_the_case(tmp_path, cli_kwargs, steps):
    cli = FakeCli(**cli_kwargs)
    assert build_deploy_and_test(cli, "FLOGO", DP, "ns1", "upload/app", _payload(tmp_path)) is False
    assert cli.kinds() == steps


def test_no_cluster_skips_the_pod_wait_and_relies_on_the_cp(tmp_path, monkeypatch):
    monkeypatch.setattr(ENV_T, "IS_CLUSTER_ACCESSIBLE", False)
    cli = FakeCli()
    assert build_deploy_and_test(cli, "BWCE", DP, "ns1", "upload/app", _payload(tmp_path)) is True
    assert cli.kinds() == ["deploy", "cp", "cp", "endpoint"]


def test_dp_on_another_cluster_skips_the_pod_wait(tmp_path, monkeypatch):
    # The Hub reaches a cluster, but not the one the Data Plane runs on.
    _namespace_labels(monkeypatch, None)
    cli = FakeCli()
    assert build_deploy_and_test(cli, "BWCE", DP, "ns1", "upload/app", _payload(tmp_path)) is True
    assert cli.kinds() == ["deploy", "cp", "cp", "endpoint"]


@pytest.mark.parametrize("labels", [{app_publish.DP_ID_LABEL: "another-dp"}, {}])
def test_same_named_namespace_of_another_data_plane_is_not_the_hub_cluster(tmp_path, monkeypatch, labels):
    # Copilot (PR #536): two clusters can both have 'k8s-auto-dp1ns'; the label decides.
    _namespace_labels(monkeypatch, labels)
    cli = FakeCli()
    assert build_deploy_and_test(cli, "BWCE", DP, "ns1", "upload/app", _payload(tmp_path)) is True
    assert "pods" not in cli.kinds()


def test_remote_dp_waits_for_the_cp_instances_before_publishing(tmp_path, monkeypatch):
    # Copilot (PR #536): test_app_endpoint checks the instances once; a starting app must
    # not fail it. Read-only polling, the publish call is made once.
    clock = FakeClock()
    monkeypatch.setattr(app_publish, "time", types.SimpleNamespace(monotonic=clock.monotonic, sleep=clock.sleep))
    _namespace_labels(monkeypatch, None)
    app = {"id": "a1", "name": "rest-bwce-cli1"}
    cli = FakeCli(cp_answers={"public/v1/dp/apps": [[], [app]],
                              "public/v1/dp/apps/a1/instances": [[], [{"name": "pod-1"}]]})
    assert build_deploy_and_test(cli, "BWCE", DP, "ns1", "upload/app", _payload(tmp_path)) is True
    assert cli.kinds().count("endpoint") == 1 and cli.kinds()[-1] == "endpoint"
    assert clock.sleeps == [10, 10]


def test_remote_dp_without_instances_fails_before_publishing(tmp_path, monkeypatch):
    clock = FakeClock()
    monkeypatch.setattr(app_publish, "time", types.SimpleNamespace(monotonic=clock.monotonic, sleep=clock.sleep))
    _namespace_labels(monkeypatch, None)
    cli = FakeCli(cp_answers={"public/v1/dp/apps": [[{"id": "a1", "name": "rest-bwce-cli1"}]],
                              "public/v1/dp/apps/a1/instances": [[]]})
    assert build_deploy_and_test(cli, "BWCE", DP, "ns1", "upload/app", _payload(tmp_path), pod_timeout=30) is False
    assert "endpoint" not in cli.kinds()


class FakeClock:
    def __init__(self):
        self.now = 0.0
        self.sleeps = []

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


def test_pipeline_tests_the_bwce_sample_on_post_resource(monkeypatch):
    # orchestrator.py's BWCE cap_task: GET /swagger/ was always a 404 on rest-bwce-1.ear.
    import cli_object.orchestrator as orch_mod
    from cli_object.orchestrator import TibcopOrchestrator

    for flag in ("TP_AUTO_IS_PROVISION_FLOGO", "TP_AUTO_IS_PROVISION_BW5CE", "TP_AUTO_IS_PROVISION_TIBCOHUB",
                 "TP_AUTO_IS_PROVISION_EMS", "TP_AUTO_IS_PROVISION_SPRINGBOOT", "TP_AUTO_IS_PROVISION_AS"):
        monkeypatch.setattr(ENV_T, flag, False)
    monkeypatch.setattr(ENV_T, "TP_AUTO_IS_PROVISION_BWCE", True)

    class Stop(Exception):
        pass

    tasks = []

    def capture_thread(*args, **kwargs):
        tasks.append(kwargs["args"][1])
        raise Stop

    monkeypatch.setattr(orch_mod.threading, "Thread", capture_thread)
    stub = types.SimpleNamespace(build_and_deploy_app=None, provision=None, deploy=None)
    cli = types.SimpleNamespace(bwce=stub, flogo=stub, bw5ce=stub, springboot=stub, activespaces=stub)
    with pytest.raises(Stop):
        TibcopOrchestrator(cli)._provision_and_deploy(DP, "ns1", "storage-1", {"BWCE": "route-1"})
    assert (tasks[0]["key"], tasks[0]["endpoint_method"], tasks[0]["endpoint_path"]) == ("BWCE", "POST", "/resource")


def test_payload_without_app_name_fails(tmp_path):
    path = tmp_path / "payload.json"
    path.write_text(json.dumps({"replicas": 1}))
    cli = FakeCli()
    assert build_deploy_and_test(cli, "BWCE", DP, "ns1", "upload/app", str(path)) is False
    assert cli.kinds() == ["deploy"]


class FakeRest:
    """CpRestApi stand-in for AppEndpointApi: canned answers per path, every call recorded."""

    def __init__(self, apps, endpoints=None, public_result=None, publish_takes_effect=True):
        self.apps = apps
        self.endpoints = endpoints
        self.public_result = public_result
        self.publish_takes_effect = publish_takes_effect
        self.published = False
        self.paths = []

    def call_cp_rest_api(self, capability, dp_name, path, *args, **kwargs):
        self.paths.append(path)
        if path == "public/v1/dp/apps":
            return self.apps
        if path.endswith("/instances"):
            return [{"id": "i1"}]
        if path.endswith("/endpoints"):
            if self.published:
                return {"isPublicEndpointenabled": True,
                        "endpointsInfo": [{"publicEndpoint": "https://bwce.example/"}]}
            return self.endpoints
        if path.endswith("/endpoints/public"):
            self.published = self.publish_takes_effect
            return self.public_result
        return None


APP = {"name": "rest-bwce-cli1", "id": "app-1"}


@pytest.fixture()
def no_report(monkeypatch):
    import api_object.test_app_endpoint as module
    monkeypatch.setattr(module.ReportYaml, "set_capability_app_info", staticmethod(lambda *a, **k: None))


def test_no_fallback_does_not_touch_another_app():
    rest = FakeRest([{"name": "someone-elses-app", "id": "other-id"}])
    assert AppEndpointApi(rest).test_app_endpoint(DP, "BWCE", "rest-bwce-cli1", "/resource", "POST",
                                                  allow_fallback=False) is False
    assert rest.paths == ["public/v1/dp/apps"]


def test_default_still_falls_back_to_the_first_app():
    # The pipeline's long-standing behaviour is unchanged.
    rest = FakeRest([{"name": "someone-elses-app", "id": "other-id"}])
    AppEndpointApi(rest).test_app_endpoint(DP, "BWCE", "rest-bwce-cli1", "/resource", "POST")
    assert "public/v1/dp/apps/other-id/instances" in rest.paths


def test_publish_only_makes_it_public_and_sends_no_request(no_report):
    rest = FakeRest([APP], public_result={"message": "ok"})
    rest.base = types.SimpleNamespace(run_command=lambda cmd: pytest.fail(f"no request expected: {cmd}"))
    assert AppEndpointApi(rest).test_app_endpoint(DP, "BWCE", "rest-bwce-cli1", "/", "GET",
                                                  allow_fallback=False, request_endpoint=False) is True
    assert "public/v1/dp/apps/app-1/endpoints/public" in rest.paths


def test_publish_only_fails_when_make_public_returns_nothing(no_report):
    # The request path "continues anyway" here; publish-only has nothing else to prove it.
    rest = FakeRest([APP], public_result=None)
    assert AppEndpointApi(rest).test_app_endpoint(DP, "BWCE", "rest-bwce-cli1", "/", "GET",
                                                  allow_fallback=False, request_endpoint=False) is False


def test_publish_only_fails_when_the_cp_answers_an_error_body(no_report):
    # call_cp_rest_api hands a 4xx/5xx JSON body back as a dict: the re-read decides.
    rest = FakeRest([APP], public_result={"status": 400, "message": "bad request"}, publish_takes_effect=False)
    assert AppEndpointApi(rest).test_app_endpoint(DP, "BWCE", "rest-bwce-cli1", "/", "GET",
                                                  allow_fallback=False, request_endpoint=False) is False


def test_publish_only_accepts_an_already_public_endpoint(no_report):
    rest = FakeRest([APP], endpoints={"isPublicEndpointenabled": True, "endpointsInfo": []})
    assert AppEndpointApi(rest).test_app_endpoint(DP, "BWCE", "rest-bwce-cli1", "/", "GET",
                                                  allow_fallback=False, request_endpoint=False) is True
    assert not any(p.endswith("/endpoints/public") for p in rest.paths)


@pytest.mark.parametrize("namespace", ["x; touch /tmp/pwned", "ns1 && id", "$(id)", "NS1", "-n", "a" * 64])
def test_a_namespace_that_is_not_a_k8s_name_is_refused_before_anything_runs(tmp_path, monkeypatch, namespace):
    # Review (dgidwani, PR #536): the namespace comes from the request and reaches kubectl
    # through a shell (Helper.get_command_output, shell=True).
    commands = []
    monkeypatch.setattr(app_publish.Helper, "get_command_output",
                        staticmethod(lambda command, *a, **k: commands.append(command) or ""))
    cli = FakeCli()
    assert build_deploy_and_test(cli, "BWCE", DP, namespace, "upload/app", _payload(tmp_path)) is False
    assert cli.calls == [] and commands == []


def test_the_namespace_lookup_quotes_its_argument(monkeypatch):
    commands = []
    monkeypatch.setattr(app_publish.Helper, "get_command_output",
                        staticmethod(lambda command, *a, **k: commands.append(command) or ""))
    assert app_publish._namespace_on_hub_cluster("x; id", DP_ID) is False
    assert commands == ["kubectl get namespace 'x; id' --ignore-not-found -o json"]
