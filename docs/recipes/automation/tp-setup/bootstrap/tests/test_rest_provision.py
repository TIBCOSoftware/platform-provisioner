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
# PCP-28817: the Hub CLI tab provisions ActiveSpaces and Spring Boot through the REST
# implementations CLI-mode pipelines use. These tests pin what this glue decides: which
# storage / route resource is bound, that the tab's CP URL + token build the clients (not
# the cluster auto-token), and the orchestrator's resource names when it has to create one.

import types

import pytest

from cli_object import rest_provision
from cli_object.rest_provision import is_rest_only_capability, provision_rest_capability
from utils.env import ENV

DP = "k8s-auto-dp1"
URL = "https://cp-sub1.cp1-my.localhost.dataplanes.pro/"
TOKEN = "tab-token"


class FakeResource:
    def __init__(self, existing=None):
        self.existing = dict(existing or {})
        self.created = []

    def get_resource_id_by_name(self, dp_name, name):
        return self.existing.get(name)

    def create_ingress_resource(self, dp_name, name, fqdn):
        self.created.append(("ingress", name, fqdn))
        self.existing[name] = f"id-{name}"

    def create_gateway_api_resource(self, **kw):
        self.created.append(("gateway", kw["resource_name"], kw["fqdn"]))
        self.existing[kw["resource_name"]] = f"id-{kw['resource_name']}"


def fake_cli(storage_id="storage-1", resource=None):
    resolved = []

    def resolve(dp_name):
        resolved.append(dp_name)
        return storage_id

    cli = types.SimpleNamespace(
        capability=types.SimpleNamespace(resolve_storage_resource_id=resolve),
        resource=resource or FakeResource())
    return cli, resolved


class Recorder:
    """Stands in for ActiveSpacesRestCapability / SpringBootRestCapability."""
    instances = []

    def __init__(self, **factories):
        self.factories = factories
        self.calls = []
        Recorder.instances.append(self)

    def provision(self, dp_name, arg):
        self.calls.append((dp_name, arg))
        return "ci-1"


@pytest.fixture(autouse=True)
def reset():
    Recorder.instances.clear()


def _route_mode(monkeypatch, mode):
    """ENV is a frozen dataclass (not replace()-able): swap the module's ENV for a namespace."""
    names = ("TP_AUTO_INGRESS_CONTROLLER_SPRINGBOOT", "TP_AUTO_GATEWAY_CONTROLLER_SPRINGBOOT",
             "TP_AUTO_FQDN_SPRINGBOOT", "TP_AUTO_GATEWAY_NAME", "TP_AUTO_GATEWAY_NAMESPACE",
             "TP_AUTO_GATEWAY_SECTION_NAME", "TP_IS_CERT_SELF_SIGNED")
    env = types.SimpleNamespace(TP_AUTO_INGRESS_OBJECT=mode, SPRINGBOOT_APP_NAME="sb-app",
                                **{n: getattr(ENV, n) for n in names})
    monkeypatch.setattr(rest_provision, "ENV", env)


class DeployRecorder(Recorder):
    def deploy(self, dp_name, dp_namespace, task):
        self.calls.append((dp_name, dp_namespace, task))
        return {"status": "Running", "publicEndpointUrl": "https://sb.example/app"}


def _deploy(cli, ns=None, **kw):
    return rest_provision.deploy_springboot_app(cli, DP, ns, URL, TOKEN, springboot_cls=DeployRecorder, **kw)


def test_springboot_deploy_uses_the_pipeline_task_and_creates_the_route(monkeypatch):
    _route_mode(monkeypatch, "ingress")
    resource = FakeResource()
    cli, _ = fake_cli(resource=resource)
    assert _deploy(cli)["status"] == "Running"
    name = rest_provision.ENV.TP_AUTO_INGRESS_CONTROLLER_SPRINGBOOT
    assert resource.created == [("ingress", name, rest_provision.ENV.TP_AUTO_FQDN_SPRINGBOOT)]
    recorder = Recorder.instances[0]
    assert recorder.calls == [(DP, f"{DP}ns", {
        "app_name": "sb-app", "start_enabled": True,
        "route_kind": "ingress", "route_resource_name": name})]
    # Sample app only: the pipeline's own jar resolver is kept (no uploaded-jar override,
    # since the hook reuses builds by name and pings the sample's API).
    assert set(recorder.factories) == {"cp_client_factory", "sb_client_factory"}


def test_springboot_deploy_takes_no_jar_argument():
    import inspect
    assert "jar_path" not in inspect.signature(rest_provision.deploy_springboot_app).parameters


def test_springboot_deploy_uses_the_given_namespace(monkeypatch):
    _route_mode(monkeypatch, "ingress")
    cli, _ = fake_cli(resource=FakeResource({rest_provision.ENV.TP_AUTO_INGRESS_CONTROLLER_SPRINGBOOT: "r1"}))
    _deploy(cli, ns="custom-ns")
    assert Recorder.instances[0].calls[0][1] == "custom-ns"


def test_springboot_deploy_without_a_route_resource_fails(monkeypatch):
    _route_mode(monkeypatch, "ingress")

    class NoCreate(FakeResource):
        def create_ingress_resource(self, dp_name, name, fqdn):
            self.created.append(("ingress", name, fqdn))

    cli, _ = fake_cli(resource=NoCreate())
    with pytest.raises(RuntimeError, match="route resource"):
        _deploy(cli)
    assert Recorder.instances == []


def _run(capability, cli, **kw):
    return provision_rest_capability(cli, DP, capability, URL, TOKEN,
                                     activespaces_cls=Recorder, springboot_cls=Recorder, **kw)


@pytest.mark.parametrize("value, expected", [
    ("ACTIVESPACES", True), ("springboot", True), ("BWCE", False), ("EMS", False), ("", False), (None, False)])
def test_is_rest_only_capability(value, expected):
    assert is_rest_only_capability(value) is expected


def test_activespaces_binds_the_resolved_dp_storage_resource():
    cli, resolved = fake_cli("storage-dp")
    assert _run("ACTIVESPACES", cli) == "ci-1"
    assert resolved == [DP]
    assert Recorder.instances[0].calls == [(DP, "storage-dp")]


def test_explicit_storage_resource_wins():
    cli, resolved = fake_cli("storage-dp")
    _run("activespaces", cli, storage_resource_id="storage-from-tab")
    assert resolved == []
    assert Recorder.instances[0].calls == [(DP, "storage-from-tab")]


def test_clients_use_the_tab_url_and_token(monkeypatch):
    built = []

    class FakeClient:
        def __init__(self, base_url, bearer_token, verify):
            built.append((base_url, bearer_token))

    monkeypatch.setattr(rest_provision, "ConsoleApiClient", FakeClient)
    cli, _ = fake_cli()
    _run("SPRINGBOOT", cli, route_resource_id="route-1")
    factories = Recorder.instances[0].factories
    factories["cp_client_factory"]()
    factories["sb_client_factory"]("dp-id-1")
    assert built == [
        ("https://cp-sub1.cp1-my.localhost.dataplanes.pro", TOKEN),
        (f"https://{ENV.TP_AUTO_FQDN_SPRINGBOOT}/tibco/sb/dp-id-1/public", TOKEN),
    ]


def test_springboot_reuses_an_existing_ingress_resource(monkeypatch):
    _route_mode(monkeypatch, "ingress")
    name = ENV.TP_AUTO_INGRESS_CONTROLLER_SPRINGBOOT
    resource = FakeResource({name: "route-existing"})
    cli, _ = fake_cli("storage-dp", resource)
    _run("SPRINGBOOT", cli)
    assert resource.created == []
    assert Recorder.instances[0].calls == [(DP, {
        "storage_resource_id": "storage-dp",
        "ingress_resource_id": "route-existing",
        "route_kind": "ingress",
        "route_resource_name": name,
    })]


def test_springboot_creates_the_ingress_resource_under_the_orchestrator_name(monkeypatch):
    _route_mode(monkeypatch, "ingress")
    resource = FakeResource()
    cli, _ = fake_cli("storage-dp", resource)
    _run("SPRINGBOOT", cli)
    name = ENV.TP_AUTO_INGRESS_CONTROLLER_SPRINGBOOT
    assert resource.created == [("ingress", name, ENV.TP_AUTO_FQDN_SPRINGBOOT)]
    assert Recorder.instances[0].calls[0][1]["ingress_resource_id"] == f"id-{name}"


def test_springboot_gateway_mode(monkeypatch):
    _route_mode(monkeypatch, "gateway")
    resource = FakeResource()
    cli, _ = fake_cli("storage-dp", resource)
    _run("SPRINGBOOT", cli)
    name = ENV.TP_AUTO_GATEWAY_CONTROLLER_SPRINGBOOT
    assert resource.created == [("gateway", name, ENV.TP_AUTO_FQDN_SPRINGBOOT)]
    task = Recorder.instances[0].calls[0][1]
    assert task["gateway_resource_id"] == f"id-{name}"
    assert task["route_kind"] == "gateway"
    assert "ingress_resource_id" not in task


def test_springboot_explicit_route_resource_is_used_as_is(monkeypatch):
    _route_mode(monkeypatch, "ingress")
    resource = FakeResource()
    cli, _ = fake_cli("storage-dp", resource)
    _run("SPRINGBOOT", cli, route_resource_id="route-from-tab")
    assert resource.created == []
    task = Recorder.instances[0].calls[0][1]
    assert task["ingress_resource_id"] == "route-from-tab"
    assert task["route_resource_name"] == ENV.TP_AUTO_INGRESS_CONTROLLER_SPRINGBOOT


@pytest.mark.parametrize("url, token", [("", TOKEN), (URL, ""), (None, None)])
def test_missing_url_or_token_is_an_error(url, token):
    cli, _ = fake_cli()
    with pytest.raises(RuntimeError, match="CP URL and OAuth token are required"):
        provision_rest_capability(cli, DP, "ACTIVESPACES", url, token,
                                  activespaces_cls=Recorder, springboot_cls=Recorder)
    assert Recorder.instances == []


def test_unresolved_storage_is_an_error():
    cli, _ = fake_cli(storage_id=None)
    with pytest.raises(RuntimeError, match="Could not resolve a storage resource"):
        _run("ACTIVESPACES", cli)
    assert Recorder.instances == []


def test_a_tibcop_capability_is_rejected():
    cli, _ = fake_cli()
    with pytest.raises(ValueError):
        _run("BWCE", cli)
