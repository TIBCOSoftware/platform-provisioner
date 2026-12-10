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
# PCP-24380 — /run-cli-script's `provision-capability` case must map each request
# parameter onto its OWN tibcop flag.
#
# It did not. The case called provision_capability() with EIGHT positional values:
#
#     dp_name, capability_id, storage_resource_id, ingress_resource_id,
#     None, devhub_name, k8s_secret, other_args
#
# into a NINE-parameter signature (..., gateway_resource_id, path_prefix, devhub_name,
# k8s_secret, other_args, ...). From the fifth value on, everything landed one slot
# early: path_prefix=devhub_name, devhub_name=k8s_secret, k8s_secret=other_args, and
# other_args was dropped. TIBCOHUB provisioning from the Web UI had been mis-wired ever
# since gateway_resource_id was inserted into the middle of that signature — silently,
# because every value is a string and tibcop accepts all of them.
#
# The call is keyword-based now, and these tests are what stops the next signature edit
# from re-opening it. They are ROUTE-LEVEL on purpose: the EMS unit tests in
# test_capability_ems_provision.py call provision_capability() directly and therefore
# cannot see a wiring bug that lives in server.py. Here the real Flask route runs, builds
# the real TibcopCLI, and the command is asserted on the captured ARGV — what the child
# process actually receives — with subprocess.run monkeypatched so nothing executes. Same
# shape as tests/test_run_cli_script_injection.py, which owns the shell-safety contract of
# this endpoint; argument mapping is a separate concern and lives here.

import types

import pytest

import server
from cli_object.base import TibcopBase
from cli_object.capability import TibcopCapability
from cli_object.dataplane import TibcopDataPlane
from utils.env import ENV

DP = "k8s-auto-dp1"
BANNER = "@tibco/tp-cli/1.21.0 linux-x64 node-v20.11.1"


@pytest.fixture
def client():
    server.app.config.update(TESTING=True)
    return server.app.test_client()


@pytest.fixture
def argv_calls(monkeypatch):
    """Capture every tibcop argv the route issues; execute nothing."""
    calls = []

    def fake_run(cmd, *_args, **_kwargs):
        cmd = list(cmd)
        calls.append(cmd)
        # TibcopCLI.__init__ asserts the CLI version before anything else (PCP-24379).
        if "--version" in cmd:
            return types.SimpleNamespace(stdout=BANNER, stderr="", returncode=0)
        return types.SimpleNamespace(stdout="✔ done", stderr="", returncode=0)

    monkeypatch.setattr("cli_object.base.subprocess.run", fake_run)
    # get_version caches per cli_path on the class, so a value left by another module
    # would decide whether the route 503s here. Clear on both sides.
    TibcopBase._versions.clear()
    # Stub the two reads provision_capability makes BEFORE building its command (the
    # idempotency check and the DP id lookup) so the provision command is the only
    # tibcop invocation that reaches the sink.
    monkeypatch.setattr(TibcopCapability, "list_capabilities", lambda *_a, **_kw: "[]")
    monkeypatch.setattr(TibcopDataPlane, "get_dataplane_id", lambda _self, _dp: "dp-abc123")
    # The runtime step after a BWCE / BW5CE / Flogo provision (PCP-28817) has its own tests
    # (test_gui_parity.py); here it would only add version lookups to the argv under test.
    monkeypatch.setattr("cli_object.gui_parity.provision_runtime", lambda *_a, **_kw: True)
    yield calls
    TibcopBase._versions.clear()


def _get(client, **params):
    """Drive the real HTTP route and drain the stream (which joins the worker thread)."""
    query = {"case": "provision-capability", "TIBCOP_CLI_DP_NAME": DP}
    query.update(params)
    response = client.get("/run-cli-script", query_string=query)
    body = response.get_data(as_text=True)
    assert response.status_code == 200, f"{response.status_code}: {body}"
    assert "[ERROR]" not in body, f"the worker thread raised: {body}"
    return body


def _provision_argv(calls):
    provisions = [c for c in calls if "tplatform:provision-capability" in c]
    assert len(provisions) == 1, f"expected exactly one provision command, got {provisions!r}"
    return provisions[0]


def _flag(argv, name):
    """The value of `--name` in an argv list, or None if the flag is absent."""
    return argv[argv.index(name) + 1] if name in argv else None


def test_each_tibcohub_request_value_reaches_its_own_flag(client, argv_calls):
    """The regression itself: four distinct request values, four distinct flags.

    Under the positional call the devhub flag carried the K8S_SECRET value and the
    secret flag carried OTHER_ARGS, so three of these assertions fail at once.
    """
    _get(client,
         TIBCOP_CLI_CAPABILITY_ID="TIBCOHUB",
         TIBCOP_CLI_STORAGE_RESOURCE_ID="storage-res-1",
         TIBCOP_CLI_INGRESS_RESOURCE_ID="ingress-res-1",
         TIBCOP_CLI_DEVHUB_NAME="my-devhub",
         TIBCOP_CLI_K8S_SECRET="my-k8s-secret",
         TIBCOP_CLI_OTHER_ARGS="--json --verbose")

    argv = _provision_argv(argv_calls)
    assert _flag(argv, "--dataplane-name") == DP
    assert _flag(argv, "--capability") == "TIBCOHUB"
    assert _flag(argv, "--storage-resource-instance-id") == "storage-res-1"
    assert _flag(argv, "--ingress-resource-instance-id") == "ingress-res-1"
    assert _flag(argv, "--developer-hub-name") == "my-devhub", (
        f"TIBCOP_CLI_DEVHUB_NAME must reach --developer-hub-name: {argv!r}")
    assert _flag(argv, "--kubernetes-secret-object") == "my-k8s-secret", (
        f"TIBCOP_CLI_K8S_SECRET must reach --kubernetes-secret-object: {argv!r}")
    # other_args is appended verbatim and tokenized into argv of its own. TWO tokens, so
    # the assertion also fails when other_args is swallowed as the VALUE of a preceding
    # flag (the positional form passed it as k8s_secret -> a single '--json --verbose'
    # token), not only when it is dropped.
    assert argv[-2:] == ["--json", "--verbose"], (
        f"TIBCOP_CLI_OTHER_ARGS must survive as trailing argv tokens: {argv!r}")
    # path_prefix has no request parameter at all; the positional form nonetheless set it
    # to the devhub name. Inert for TIBCOHUB only because this capability skips the
    # path-prefix arm — pin that the value never leaks into the command.
    assert "--path-prefix" not in argv, f"TIBCOHUB takes no path prefix: {argv!r}"
    assert argv.count("my-devhub") == 1, (
        f"the devhub name must appear once, as the devhub flag's value: {argv!r}")


def test_each_ems_request_value_reaches_its_own_flag(client, argv_calls):
    """The EMS parameters are the reason the signature grew, so guard the same mapping
    for them: they are keyword-only in practice and a future positional caller would
    shift them exactly as it shifted the TIBCOHUB ones."""
    ems_name = "ems-from-the-request"
    assert ems_name != ENV.TP_AUTO_EMS_CAPABILITY_SERVER_NAME, (
        "the request value must differ from the ENV default, or the assertion below "
        "passes even when the request value never arrives")

    _get(client,
         TIBCOP_CLI_CAPABILITY_ID="EMS",
         TIBCOP_CLI_EMS_NAME=ems_name,
         TIBCOP_CLI_EMS_SIZING="large",
         TIBCOP_CLI_EMS_USE="prod",
         TIBCOP_CLI_MSG_DATA_RESOURCE_ID="msg-res-1",
         TIBCOP_CLI_LOG_DATA_RESOURCE_ID="log-res-1")

    argv = _provision_argv(argv_calls)
    assert _flag(argv, "--capability") == "EMS"
    assert _flag(argv, "--ems-name") == ems_name, (
        f"TIBCOP_CLI_EMS_NAME must reach --ems-name: {argv!r}")
    assert _flag(argv, "--ems-sizing") == "large"
    assert _flag(argv, "--ems-use") == "prod"
    assert _flag(argv, "--msg-data-resource-instance-id") == "msg-res-1"
    assert _flag(argv, "--log-data-resource-instance-id") == "log-res-1"


# PCP-28817: ActiveSpaces / Spring Boot go to the REST implementations, never to tibcop,
# and they get the tab's CP URL + token. The tibcop five are unaffected.
@pytest.mark.parametrize("capability", ["ACTIVESPACES", "SPRINGBOOT"])
def test_rest_only_capability_bypasses_tibcop(client, argv_calls, monkeypatch, capability):
    seen = []

    def fake_rest(cli, dp_name, cap, cp_url, token, storage_resource_id=None, route_resource_id=None):
        seen.append((dp_name, cap, cp_url, token, storage_resource_id, route_resource_id))
        return "ci-1"

    monkeypatch.setattr(server, "provision_rest_capability", fake_rest)
    _get(client,
         TIBCOP_CLI_CAPABILITY_ID=capability,
         TIBCOP_CLI_CPURL="https://cp.example",
         TIBCOP_CLI_OAUTH_TOKEN="tok",
         TIBCOP_CLI_STORAGE_RESOURCE_ID="storage-res-1",
         TIBCOP_CLI_INGRESS_RESOURCE_ID="ingress-res-1")
    assert seen == [(DP, capability, "https://cp.example", "tok", "storage-res-1", "ingress-res-1")]
    assert not [c for c in argv_calls if "tplatform:provision-capability" in c]


def test_rest_path_never_uses_a_token_from_the_server_environment(client, argv_calls, monkeypatch):
    # A request naming any host must not be paired with an ambient credential.
    monkeypatch.setenv("TIBCOP_CLI_OAUTH_TOKEN", "server-secret")
    seen = []
    monkeypatch.setattr(server, "provision_rest_capability",
                        lambda cli, dp, cap, url, token, **kw: seen.append((url, token)))
    _get(client, TIBCOP_CLI_CAPABILITY_ID="SPRINGBOOT", TIBCOP_CLI_CPURL="https://elsewhere.example")
    assert seen == [("https://elsewhere.example", None)]


def test_tibcop_capability_does_not_take_the_rest_path(client, argv_calls, monkeypatch):
    monkeypatch.setattr(server, "provision_rest_capability",
                        lambda *a, **kw: pytest.fail("BWCE must stay on tibcop"))
    _get(client, TIBCOP_CLI_CAPABILITY_ID="BWCE",
         TIBCOP_CLI_STORAGE_RESOURCE_ID="storage-res-1",
         TIBCOP_CLI_INGRESS_RESOURCE_ID="ingress-res-1")
    assert _flag(_provision_argv(argv_calls), "--capability") == "BWCE"


# PCP-28817: the three tibcop build-and-deploy cases go through build_deploy_and_test (deploy,
# then publish + test), and Spring Boot through the REST deploy with the tab's URL + token.
@pytest.mark.parametrize("case, capability", [
    ("bwce-build-and-deploy", "BWCE"), ("flogo-build-and-deploy", "FLOGO"), ("bw5ce-build-and-deploy", "BW5CE")])
def test_build_and_deploy_cases_also_publish_and_test(client, argv_calls, monkeypatch, case, capability):
    seen = []
    monkeypatch.setattr(server, "build_deploy_and_test",
                        lambda cli, cap, dp, ns, app_file, config, other: seen.append((cap, dp, app_file, config)))
    _get(client, case=case, TIBCOP_CLI_EAR_FILE_PATH="upload/app.file",
         TIBCOP_CLI_DEPLOY_CONFIG_FILE="upload/payload.json")
    assert seen == [(capability, DP, "upload/app.file", "upload/payload.json")]


def test_springboot_build_and_deploy_uses_the_rest_deploy_with_the_sample_app(client, argv_calls, monkeypatch):
    # Sample app only: an EAR/JAR path in the request is not passed on.
    seen = []

    def fake_deploy(cli, dp_name, dp_namespace, cp_url, token):
        seen.append((dp_name, dp_namespace, cp_url, token))

    monkeypatch.setattr(server, "deploy_springboot_app", fake_deploy)
    _get(client, case="springboot-build-and-deploy", TIBCOP_CLI_CPURL="https://cp.example",
         TIBCOP_CLI_OAUTH_TOKEN="tok", TIBCOP_CLI_EAR_FILE_PATH="upload/my.jar")
    assert seen == [(DP, f"{DP}ns", "https://cp.example", "tok")]


def test_springboot_delete_app_deletes_by_the_tab_app_name_with_the_tab_url_and_token(client, argv_calls, monkeypatch):
    # PCP-28817: tibcop has no Spring Boot commands; the case goes to the SB public API.
    seen = []

    def fake_delete(dp_name, app_name, cp_url, token):
        seen.append((dp_name, app_name, cp_url, token))

    monkeypatch.setattr(server, "delete_springboot_app", fake_delete)
    _get(client, case="springboot-delete-app", TIBCOP_CLI_APP_NAME="my-sb-app",
         TIBCOP_CLI_CPURL="https://cp.example", TIBCOP_CLI_OAUTH_TOKEN="tok")
    assert seen == [(DP, "my-sb-app", "https://cp.example", "tok")]
    assert not [c for c in argv_calls if "--version" not in c]  # no tibcop command


@pytest.mark.parametrize("capability, runtime", [("BWCE", True), ("FLOGO", True), ("BW5CE", True), ("TIBCOHUB", False)])
def test_bw_and_flogo_provision_also_provisions_the_runtime(client, argv_calls, monkeypatch, capability, runtime):
    # PCP-28817: as GUI Automation's Provision case (version / Flogo connector).
    seen = []
    monkeypatch.setattr("cli_object.gui_parity.provision_runtime",
                        lambda cli, dp_name, cap: seen.append((dp_name, cap)) or True)
    _get(client, TIBCOP_CLI_CAPABILITY_ID=capability, TIBCOP_CLI_STORAGE_RESOURCE_ID="storage-res-1",
         TIBCOP_CLI_INGRESS_RESOURCE_ID="ingress-res-1", TIBCOP_CLI_DEVHUB_NAME="hub", TIBCOP_CLI_K8S_SECRET="s")
    assert _flag(_provision_argv(argv_calls), "--capability") == capability
    assert seen == ([(DP, capability)] if runtime else [])


def test_register_k8s_dataplane_waits_for_green(client, argv_calls, monkeypatch):
    seen = []
    monkeypatch.setattr(server, "register_k8s_dataplane_and_wait",
                        lambda cli, dp_name, register: seen.append(dp_name))
    _get(client, case="tplatform:register-k8s-dataplane")
    assert seen == [DP]
