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
# PCP-26940: on OpenShift the Data Plane's capabilities must render Routes the OpenShift router serves. The CP takes
# that from the `route-resources` of the registration (it stores them as the DP's system INGRESS resource instance and
# generates the register commands from it), and tibcop 1.21 has no flag for them. So when
# TP_AUTO_DP_ROUTE_INGRESS_CONTROLLER is set, register_k8s_dataplane registers through
# POST /cp/api/v1/data-planes/k8s instead of tibcop.
#
# What these tests pin (intent, not just output):
#   - unset (the default) = the tibcop path, untouched, no API call
#   - set = ONE POST with the documented body; the commands the CP returns are what gets run, in order
#   - a configuration that cannot work RAISES before anything is created (a silent fallback to built-in routing would
#     build a DP whose capabilities render Ingresses the router does not serve); a FAILED registration RAISES as well:
#     the orchestrator reads None as "stop quietly", so returning it would end the run green with no Data Plane
#   - the register script runs fail-fast: a failed command followed by a succeeding one must not read as a registered DP
#   - the register commands carry credentials: no error, log line or exception chain may contain any part of them
#   - route resources need CLI mode: the GUI path refuses them before it launches a browser
#   - only the Kubernetes Data Plane takes route resources; the Control Tower (BMDP) registration is left alone

import json
import sys
import traceback
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import requests

import cli_object.dataplane as dp_mod
from api_object import ConsoleApiError, RedactedApiError
from api_object import dp_register
from cli_object.base import TibcopBase
from cli_object.dataplane import TibcopDataPlane
from page_object import po_dataplane
from page_object.po_dataplane import PageObjectDataPlane
from utils.env import EnvConfig

ROUTER_DNS = "router-internal-default.openshift-ingress.svc.cluster.local"
SECRET_REPO_PASSWORD = "repo-FAKE-pass-0f3a9c71"
SECRET_ACCESS_KEY = "tt-FAKE-access-key-5b2d8e44"
SECRETS = (SECRET_REPO_PASSWORD, SECRET_ACCESS_KEY)

COMMANDS = [
    f"helm repo add tibco-platform-public https://charts.example.invalid --username u --password {SECRET_REPO_PASSWORD}",
    "echo -e 'kubectl create namespace dp1ns' | bash",
    "helm upgrade --install -n dp1ns dp-configure-namespace tibco-platform-public/dp-configure-namespace --version 1.22.2",
    "helm upgrade --install -n dp1ns dp-core-infrastructure tibco-platform-public/dp-core-infrastructure --version 1.22.3 "
    f"--set global.tibco.routeResources.controllerServiceDNS={ROUTER_DNS} --set tp-tibtunnel.configure.accessKey={SECRET_ACCESS_KEY}",
]


def _response(commands=COMMANDS, dp_id="dp1abc"):
    return {
        "status": "success",
        "response": {"id": dp_id, "commands": [{"cmd": c, "id": f"CMD_{i}", "description": f"step {i}"} for i, c in enumerate(commands)]},
        "context": ["2026-10-23T00:00:00.000Z"],
    }


class FakeClient:
    """ConsoleApiClient stand-in: records requests, answers with a canned response or raises."""

    def __init__(self, response=None, error=None):
        self.response = _response() if response is None else response
        self.error = error
        self.requests = []

    def _request(self, method, path, timeout=None, **kwargs):
        self.requests.append({"method": method, "path": path, "timeout": timeout, "body": json.loads(kwargs["data"])})
        if self.error is not None:
            raise self.error
        return self.response


def _assert_no_secret(text):
    for secret in SECRETS:
        assert secret not in text


# ---------------------------------------------------------------- build_route_resources

def test_route_resources_for_the_openshift_router():
    assert dp_register.build_route_resources("k8s-auto-dp1", "openshiftRouter", ROUTER_DNS) == {
        "path-prefix": "/tibco/agent",
        "controller-service-DNS": ROUTER_DNS,
        "ingress": {
            "name": "k8s-auto-dp1-route",
            "ingress-controller": "openshiftRouter",
            "ingress-class-name": "openshift-default",
            "fqdn": "dp-k8s-auto-dp1.platform.local",
        },
    }


def test_the_ingress_class_name_is_never_empty():
    # Measured on 1.22: the web server accepts an empty ingress-class-name for openshiftRouter, then compute-services
    # rejects the registration ("ingressClassName is required when a custom ingressController is specified", HTTP 500).
    block = dp_register.build_route_resources("dp1", "openshiftRouter", ROUTER_DNS)
    assert block["ingress"]["ingress-class-name"] == "openshift-default"


@pytest.mark.parametrize("controller", ["openshiftRouter", "OpenshiftRouter", "openshiftrouter", "OPENSHIFTROUTER"])
def test_the_controller_is_accepted_in_any_case_and_sent_in_the_cps_spelling(controller):
    block = dp_register.build_route_resources("dp1", controller, ROUTER_DNS)
    assert block["ingress"]["ingress-controller"] == "openshiftRouter"


def test_an_explicit_fqdn_replaces_the_default():
    block = dp_register.build_route_resources("dp1", "openshiftRouter", ROUTER_DNS, "dp1.apps-crc.testing")
    assert block["ingress"]["fqdn"] == "dp1.apps-crc.testing"


@pytest.mark.parametrize("controller", ["traefik", "nginx", "kong", "haProxy", "open shift", ""])
def test_only_the_openshift_router_is_supported(controller):
    with pytest.raises(ValueError, match="TP_AUTO_DP_ROUTE_INGRESS_CONTROLLER"):
        dp_register.build_route_resources("dp1", controller, ROUTER_DNS)


@pytest.mark.parametrize("dns, message", [
    ("", "required"),
    (ROUTER_DNS + ":80", "WITHOUT a port"),
    (ROUTER_DNS + ":8443", "WITHOUT a port"),
    ("Router-Internal.openshift-ingress.svc", "lowercase DNS name"),
    ("-router.svc", "lowercase DNS name"),
    ("router.svc-", "lowercase DNS name"),
    ("router..svc", "lowercase DNS name"),
    ("router.svc.", "lowercase DNS name"),
    ("router svc", "lowercase DNS name"),
    ("router_svc", "lowercase DNS name"),
    ("router.svc; id", "lowercase DNS name"),
    (ROUTER_DNS + "\n", "lowercase DNS name"),  # '$' would accept a trailing newline
    ("a" * 254, "lowercase DNS name"),
    ("a" * 64 + ".svc", "lowercase DNS name"),  # a label is 63 characters at most
    ("router.svc." + "a" * 64, "lowercase DNS name"),
    (".".join(["a" * 63] * 4), "lowercase DNS name"),  # 255 characters: over the 253 limit, every label valid
])
def test_the_service_dns_must_be_a_lowercase_dns_name_without_a_port(dns, message):
    with pytest.raises(ValueError, match=message):
        dp_register.build_route_resources("dp1", "openshiftRouter", dns)


def test_a_single_label_service_dns_is_valid():
    # the built-in default of the DP chart is the single label "cpdpproxy"
    assert dp_register.build_route_resources("dp1", "openshiftRouter", "cpdpproxy")["controller-service-DNS"] == "cpdpproxy"


def test_a_label_of_63_characters_is_valid():
    longest = "a" * 63
    block = dp_register.build_route_resources("dp1", "openshiftRouter", f"{longest}.svc", f"{longest}.apps-crc.testing")
    assert block["controller-service-DNS"] == f"{longest}.svc"
    assert block["ingress"]["fqdn"] == f"{longest}.apps-crc.testing"


@pytest.mark.parametrize("fqdn", ["DP-X.platform.local", "dp_x.platform.local", "dp x.platform.local", "dp.local:443",
                                  "dp.local\n", "-dp.local", "dp.local-", "a" * 256,
                                  # DNS labels: no empty label, none longer than 63 characters
                                  "dp..local", ".dp.local", "dp.local.", "a" * 64 + ".local", "dp." + "a" * 64,
                                  ".".join(["a" * 63] * 4)])  # 255 characters: over the 253 limit
def test_an_explicit_fqdn_must_be_a_lowercase_dns_name(fqdn):
    with pytest.raises(ValueError, match="fqdn"):
        dp_register.build_route_resources("dp1", "openshiftRouter", ROUTER_DNS, fqdn)


@pytest.mark.parametrize("dp_name", ["My_DP", "DP1", "dp 1"])
def test_a_data_plane_name_that_cannot_make_a_valid_default_fqdn_must_come_with_an_explicit_one(dp_name):
    with pytest.raises(ValueError, match="fqdn"):
        dp_register.build_route_resources(dp_name, "openshiftRouter", ROUTER_DNS)
    assert dp_register.build_route_resources(dp_name, "openshiftRouter", ROUTER_DNS, "dp1.apps-crc.testing")


# ---------------------------------------------------------------- build_register_k8s_payload

def test_the_payload_carries_what_tibcop_sends_plus_the_route_resources():
    block = dp_register.build_route_resources("dp1", "openshiftRouter", ROUTER_DNS)
    assert dp_register.build_register_k8s_payload("dp1", "dp1ns", "dp1sa", block) == {
        "name": "dp1",
        "namespace": "dp1ns",
        "service-account-name": "dp1sa",
        "route-resources": block,
    }


def test_the_custom_certificate_secret_name_is_sent_only_when_given():
    block = dp_register.build_route_resources("dp1", "openshiftRouter", ROUTER_DNS)
    payload = dp_register.build_register_k8s_payload("dp1", "dp1ns", "dp1sa", block, "self-signed-cert")
    assert payload["custom-certificate-secret-name"] == "self-signed-cert"
    assert "custom-certificate-secret-name" not in dp_register.build_register_k8s_payload("dp1", "dp1ns", "dp1sa", block)


# ---------------------------------------------------------------- register_k8s_dataplane (the API call)

def test_the_registration_is_one_post_to_the_documented_path_and_returns_the_commands_in_order():
    client = FakeClient()
    payload = {"name": "dp1", "namespace": "dp1ns", "service-account-name": "dp1sa"}

    registered = dp_register.register_k8s_dataplane(client, payload)

    assert client.requests == [{"method": "POST", "path": "/cp/api/v1/data-planes/k8s", "timeout": 60, "body": payload}]
    assert registered.dp_id == "dp1abc"
    assert registered.commands == COMMANDS


@pytest.mark.parametrize("case, response", [
    ("not a dict", ["nope"]),
    ("no response key", {"status": "success"}),
    ("response is not a dict", {"response": "x"}),
    ("no id", {"response": {"commands": [{"cmd": "echo hi"}]}}),
    ("empty id", {"response": {"id": "", "commands": [{"cmd": "echo hi"}]}}),
    ("no commands", {"response": {"id": "dp1abc"}}),
    ("empty commands", {"response": {"id": "dp1abc", "commands": []}}),
    ("commands not a list", {"response": {"id": "dp1abc", "commands": "echo hi"}}),
    ("a command without cmd", {"response": {"id": "dp1abc", "commands": [{"id": "X"}]}}),
    ("a blank cmd", {"response": {"id": "dp1abc", "commands": [{"cmd": "  "}]}}),
    ("a non-dict command", {"response": {"id": "dp1abc", "commands": ["helm repo add x --password " + SECRET_REPO_PASSWORD]}}),
    # the response is secret-bearing in the cases below: whichever check rejects it must not echo any of it
    ("secret-bearing commands but no id", {"response": {"commands": [{"cmd": "helm repo add x --password " + SECRET_REPO_PASSWORD}]}}),
    ("secret-bearing commands, id is not a string", {"response": {"id": 5, "commands": [{"cmd": "helm upgrade --set accessKey=" + SECRET_ACCESS_KEY}]}}),
    ("secret-bearing entry without cmd", {"response": {"id": "dp1abc", "commands": [{"command": "helm upgrade --set accessKey=" + SECRET_ACCESS_KEY}]}}),
])
def test_a_response_without_the_documented_shape_raises_without_echoing_it(case, response):
    with pytest.raises(RuntimeError) as excinfo:
        dp_register.register_k8s_dataplane(FakeClient(response=response), {})
    assert not isinstance(excinfo.value, RedactedApiError)
    _assert_no_secret(str(excinfo.value))


def test_an_http_error_is_redacted_to_method_path_status_and_a_whitelisted_summary():
    body = json.dumps({"errorCode": "CP-1000", "errorMsg": "bad namespace", "errorDetail": SECRET_ACCESS_KEY})
    client = FakeClient(error=ConsoleApiError("POST", "https://cp/cp/api/v1/data-planes/k8s", 400, body))

    with pytest.raises(RedactedApiError) as excinfo:
        dp_register.register_k8s_dataplane(client, {"name": "dp1"})

    assert excinfo.value.status == 400
    assert "POST /cp/api/v1/data-planes/k8s -> HTTP 400" in str(excinfo.value)
    assert "errorCode=CP-1000" in str(excinfo.value)
    _assert_no_secret(str(excinfo.value))
    # the original exception holds the raw response body: it must not even be chained
    assert excinfo.value.__cause__ is None and excinfo.value.__context__ is None


def test_a_connection_failure_is_a_redacted_error_without_a_status():
    client = FakeClient(error=requests.ConnectionError("https://user:" + SECRET_REPO_PASSWORD + "@cp"))
    with pytest.raises(RedactedApiError) as excinfo:
        dp_register.register_k8s_dataplane(client, {"name": "dp1"})
    assert excinfo.value.status is None
    _assert_no_secret(str(excinfo.value))


def test_the_commands_become_a_fail_fast_script_one_command_per_line_in_order():
    assert dp_register.commands_to_script(["a", "b c", "d"]) == "set -eo pipefail\na\nb c\nd\n"


# ---------------------------------------------------------------- through register_k8s_dataplane

class _FakeBase:
    """TibcopBase stand-in: tibcop 'prints' TIBCOP_SCRIPT; the real format_command wraps it as the pipeline does."""

    TIBCOP_CLI_PATH = "tibcop"
    TIBCOP_SCRIPT = "helm upgrade --install -n dp1ns dp-core-infrastructure x/dp-core-infrastructure --version 1\n"
    format_command = staticmethod(TibcopBase.format_command)

    def __init__(self):
        self.commands = []
        self.CUSTOM_ENV = {"TIBCOP_CLI_CPURL": "https://cp.example.com/", "TIBCOP_CLI_OAUTH_TOKEN": "token-FAKE"}

    def run_command(self, command):
        self.commands.append(command)
        return self.TIBCOP_SCRIPT

    def is_cli_error(self, text):
        return False


def _env(tmp_path, controller="openshiftRouter", dns=ROUTER_DNS, fqdn="", self_signed=False, hybrid=True):
    return type("FakeEnv", (), {
        "TP_IS_CERT_SELF_SIGNED": self_signed,
        "TP_AUTO_REPORT_PATH": str(tmp_path),
        "TP_AUTO_ENABLE_HYBRID_CONNECTIVITY": hybrid,
        "TP_AUTO_DP_ROUTE_INGRESS_CONTROLLER": controller,
        "TP_AUTO_DP_ROUTE_CONTROLLER_SERVICE_DNS": dns,
        "TP_AUTO_DP_ROUTE_INGRESS_FQDN": fqdn,
        # only read by register_control_tower_dataplane
        "TP_AUTO_STORAGE_CLASS": "hostpath",
        "TP_AUTO_FQDN_BMDP": "bmdp.example.com",
        "TP_AUTO_INGRESS_OBJECT": "ingress",
        "TP_AUTO_INGRESS_CONTROLLER": "traefik",
        "TP_AUTO_INGRESS_CONTROLLER_CLASS_NAME": "traefik",
    })


class _Harness:
    """Wires TibcopDataPlane to fakes: no network, no kubectl, no script execution (unless real_runner=True: the real
    Helper.run_shell_file runs the saved script with bash, to pin what a failing command does)."""

    def __init__(self, monkeypatch, tmp_path, env, client=None, base=None, real_runner=False):
        self.tmp_path = tmp_path
        self.client = client or FakeClient()
        self.base = base or _FakeBase()
        self.client_args = []
        self.executed = []
        self.run_kwargs = []
        monkeypatch.setattr(dp_mod, "ENV", env)
        monkeypatch.setattr(dp_mod, "ConsoleApiClient", self._make_client)
        monkeypatch.setattr(dp_mod.Helper, "get_auto_token", staticmethod(lambda: ""))
        if not real_runner:
            monkeypatch.setattr(dp_mod.Helper, "run_shell_file", staticmethod(self._fake_run_shell_file))
        self.dp = TibcopDataPlane(self.base)
        self.dp.is_dataplane_created = lambda name: False

    def _fake_run_shell_file(self, path, **kwargs):
        self.executed.append(path)
        self.run_kwargs.append(kwargs)
        return "ok"

    def _make_client(self, cp_url, token):
        self.client_args.append((cp_url, token))
        return self.client

    def script(self, name="register_k8s_dataplane.sh"):
        path = self.tmp_path / name
        return path.read_text(encoding="utf-8") if path.exists() else None


def test_with_route_env_set_the_dp_is_registered_through_the_cp_api_and_not_through_tibcop(monkeypatch, tmp_path, capsys):
    harness = _Harness(monkeypatch, tmp_path, _env(tmp_path))

    result = harness.dp.register_k8s_dataplane("dp1")

    assert result == "ok"
    # same credentials tibcop uses (CUSTOM_ENV), CP URL without the trailing slash
    assert harness.client_args == [("https://cp.example.com", "token-FAKE")]
    assert harness.client.requests == [{
        "method": "POST", "path": "/cp/api/v1/data-planes/k8s", "timeout": 60,
        "body": {
            "name": "dp1", "namespace": "dp1ns", "service-account-name": "dp1sa",
            "route-resources": dp_register.build_route_resources("dp1", "openshiftRouter", ROUTER_DNS),
        },
    }]
    assert harness.base.commands == []  # tibcop was not run
    # the script is what the CP generated: shebang from format_command, then the commands in order
    assert harness.script() == TibcopBase.format_command(dp_register.commands_to_script(COMMANDS))
    assert harness.executed == [str(tmp_path / "register_k8s_dataplane.sh")]
    # a failure of the script is raised, not swallowed (the long-standing runner default prints it and returns "")
    assert harness.run_kwargs == [{"raise_on_failure": True}]
    captured = capsys.readouterr()
    _assert_no_secret(captured.out + captured.err)
    assert "token-FAKE" not in captured.out + captured.err


def test_an_explicit_namespace_service_account_and_fqdn_are_used(monkeypatch, tmp_path):
    harness = _Harness(monkeypatch, tmp_path, _env(tmp_path, fqdn="dp1.apps-crc.testing"))
    harness.dp.register_k8s_dataplane("dp1", "my-ns", "my-sa")
    body = harness.client.requests[0]["body"]
    assert (body["namespace"], body["service-account-name"]) == ("my-ns", "my-sa")
    assert body["route-resources"]["ingress"]["fqdn"] == "dp1.apps-crc.testing"


def test_a_self_signed_cp_sends_the_certificate_secret_name_and_keeps_the_secret_creation(monkeypatch, tmp_path):
    harness = _Harness(monkeypatch, tmp_path, _env(tmp_path, self_signed=True))
    harness.dp.register_k8s_dataplane("dp1")

    assert harness.client.requests[0]["body"]["custom-certificate-secret-name"] == "self-signed-cert"
    script = harness.script()
    assert 'self-signed-cert -n "dp1ns"' in script
    # created before the first helm upgrade (dp-configure-namespace), after the repo is added
    assert script.index("helm repo add") < script.index("self-signed-cert") < script.index("helm upgrade")


def test_without_route_env_the_tibcop_registration_is_unchanged_and_the_api_is_not_touched(monkeypatch, tmp_path):
    harness = _Harness(monkeypatch, tmp_path, _env(tmp_path, controller="", dns="", fqdn=""))

    result = harness.dp.register_k8s_dataplane("dp1")

    assert result == "ok"
    assert harness.client_args == [] and harness.client.requests == []
    assert len(harness.base.commands) == 1
    assert harness.base.commands[0].startswith("tibcop tplatform:register-k8s-dataplane --onlyPrintScripts")
    assert harness.script() == TibcopBase.format_command(_FakeBase.TIBCOP_SCRIPT)
    # the shared runner call is the one it always was: no fail-fast, no extra argument
    assert harness.run_kwargs == [{}]


def test_the_tibcop_path_keeps_swallowing_a_failing_script(monkeypatch, tmp_path, capsys):
    # unchanged on purpose: tibcop registrations are judged by the wait for the Data Plane to turn green that follows
    base = _FakeBase()
    base.TIBCOP_SCRIPT = "exit 3\n"
    monkeypatch.chdir(tmp_path)
    harness = _Harness(monkeypatch, tmp_path, _env(tmp_path, controller="", dns="", fqdn=""), base=base, real_runner=True)

    assert harness.dp.register_k8s_dataplane("dp1") == ""


@pytest.mark.parametrize("env_kwargs, message", [
    ({"controller": "traefik"}, "TP_AUTO_DP_ROUTE_INGRESS_CONTROLLER"),
    ({"dns": ""}, "TP_AUTO_DP_ROUTE_CONTROLLER_SERVICE_DNS"),
    ({"dns": ROUTER_DNS + ":80"}, "WITHOUT a port"),
    ({"fqdn": "DP.local"}, "fqdn"),
    ({"hybrid": False}, "hybrid connectivity"),
])
def test_a_configuration_that_cannot_work_raises_before_anything_is_created(monkeypatch, tmp_path, env_kwargs, message):
    harness = _Harness(monkeypatch, tmp_path, _env(tmp_path, **env_kwargs))

    with pytest.raises(ValueError, match=message):
        harness.dp.register_k8s_dataplane("dp1")

    assert harness.client_args == [] and harness.client.requests == []
    assert harness.base.commands == []  # no silent fallback to tibcop
    assert harness.script() is None and harness.executed == []


def test_extra_tibcop_arguments_cannot_be_combined_with_route_env(monkeypatch, tmp_path):
    harness = _Harness(monkeypatch, tmp_path, _env(tmp_path))
    with pytest.raises(ValueError, match="extra tibcop arguments"):
        harness.dp.register_k8s_dataplane("dp1", other_args="--foo bar")
    assert harness.client.requests == [] and harness.base.commands == []


def test_missing_credentials_raise_without_a_call(monkeypatch, tmp_path):
    base = _FakeBase()
    base.CUSTOM_ENV = {}
    monkeypatch.delenv("TIBCOP_CLI_CPURL", raising=False)
    monkeypatch.delenv("TIBCOP_CLI_OAUTH_TOKEN", raising=False)
    harness = _Harness(monkeypatch, tmp_path, _env(tmp_path), base=base)

    with pytest.raises(RuntimeError, match="missing"):
        harness.dp.register_k8s_dataplane("dp1")

    assert harness.client_args == [] and harness.executed == [] and harness.script() is None


def test_credentials_fall_back_to_the_process_environment(monkeypatch, tmp_path):
    base = _FakeBase()
    base.CUSTOM_ENV = {}
    monkeypatch.setenv("TIBCOP_CLI_CPURL", "https://cp.env.example.com")
    monkeypatch.setenv("TIBCOP_CLI_OAUTH_TOKEN", "token-from-env")
    harness = _Harness(monkeypatch, tmp_path, _env(tmp_path), base=base)

    harness.dp.register_k8s_dataplane("dp1")

    assert harness.client_args == [("https://cp.env.example.com", "token-from-env")]


def test_a_failed_registration_raises_runs_nothing_and_leaks_nothing(monkeypatch, tmp_path, capsys):
    # Returning None here would read as "stop quietly" to the orchestrator: the run would end green with no Data Plane.
    body = json.dumps({"errorCode": "CP-1000", "errorMsg": "bad namespace", "errorDetail": SECRET_ACCESS_KEY})
    client = FakeClient(error=ConsoleApiError("POST", "https://cp/x", 400, body))
    harness = _Harness(monkeypatch, tmp_path, _env(tmp_path), client=client)

    with pytest.raises(RuntimeError) as excinfo:
        harness.dp.register_k8s_dataplane("dp1")

    assert harness.script() is None and harness.executed == []
    message = str(excinfo.value)
    assert "HTTP 400" in message and "CP-1000" in message and "dp1" in message
    # a 4xx is a definite refusal: nothing was registered, so no "may be registered" hint
    assert "may or may not" not in message
    # what the orchestrator prints on a failure is the traceback: no secret in it, and the raw HTTP exception is not part of it
    rendered = "".join(traceback.format_exception(type(excinfo.value), excinfo.value, excinfo.value.__traceback__))
    captured = capsys.readouterr()
    _assert_no_secret(message + rendered + captured.out + captured.err)
    assert "ConsoleApiError" not in rendered
    # not even kept as the exception's context: raised outside the except block, so nothing that inspects it finds the original
    assert excinfo.value.__context__ is None and excinfo.value.__cause__ is None


@pytest.mark.parametrize("error", [
    ConsoleApiError("POST", "https://cp/x", 502, "{}"),
    ConsoleApiError("POST", "https://cp/x", 503, "{}"),
    requests.ConnectTimeout("https://user:" + SECRET_REPO_PASSWORD + "@cp"),
    requests.ConnectionError("https://user:" + SECRET_REPO_PASSWORD + "@cp"),
])
def test_an_uncertain_failure_says_the_data_plane_may_be_registered(monkeypatch, tmp_path, error):
    # A timeout or a 5xx is not an answer: the CP may have registered the Data Plane, and a re-run would then skip it.
    harness = _Harness(monkeypatch, tmp_path, _env(tmp_path), client=FakeClient(error=error))

    with pytest.raises(RuntimeError) as excinfo:
        harness.dp.register_k8s_dataplane("dp1")

    assert "may or may not have registered it" in str(excinfo.value)
    _assert_no_secret(str(excinfo.value))
    assert excinfo.value.__context__ is None and excinfo.value.__cause__ is None
    assert harness.script() is None and harness.executed == []


@pytest.mark.parametrize("response", [
    {"response": {"id": "dp1abc", "commands": []}},
    {"response": {"id": "dp1abc", "commands": [{"id": "CMD_0"}]}},
])
def test_a_2xx_with_unusable_commands_says_the_data_plane_may_be_registered(monkeypatch, tmp_path, response):
    harness = _Harness(monkeypatch, tmp_path, _env(tmp_path), client=FakeClient(response=response))
    with pytest.raises(RuntimeError, match="may be registered"):
        harness.dp.register_k8s_dataplane("dp1")
    assert harness.script() is None and harness.executed == []


def test_a_failing_register_command_fails_the_registration_and_stops_the_script(monkeypatch, tmp_path):
    # Intent: "a command failed, a later one succeeded" must not read as a registered Data Plane. Real bash, real runner.
    # `false` (not `exit 7`): `exit` ends a script with or without `set -e`, `false` only stops it under `set -e`.
    monkeypatch.chdir(tmp_path)
    commands = ["echo one > one.txt", "false", "echo three > three.txt"]
    harness = _Harness(monkeypatch, tmp_path, _env(tmp_path), client=FakeClient(response=_response(commands)), real_runner=True)

    with pytest.raises(RuntimeError) as excinfo:
        harness.dp.register_k8s_dataplane("dp1")

    assert (tmp_path / "one.txt").exists()
    assert not (tmp_path / "three.txt").exists()  # the script stopped at the failing command
    assert "exit code 1" in str(excinfo.value)
    assert "IS registered" in str(excinfo.value)  # the state a retry has to know about
    assert "dp1ns" in str(excinfo.value)  # and which namespace may be left behind
    assert excinfo.value.__context__ is None and excinfo.value.__cause__ is None


def test_a_failing_stage_of_a_pipeline_fails_the_registration_too(monkeypatch, tmp_path):
    # `set -o pipefail`: the CP's commands pipe (echo ... | bash), and a failing first stage must not read as success.
    monkeypatch.chdir(tmp_path)
    commands = ["echo one > one.txt", "false | true", "echo three > three.txt"]
    harness = _Harness(monkeypatch, tmp_path, _env(tmp_path), client=FakeClient(response=_response(commands)), real_runner=True)

    with pytest.raises(RuntimeError, match="exit code 1"):
        harness.dp.register_k8s_dataplane("dp1")

    assert (tmp_path / "one.txt").exists() and not (tmp_path / "three.txt").exists()


def test_a_register_script_that_succeeds_runs_every_command_in_order(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    commands = ["echo one >> trace.txt", "echo two >> trace.txt", "echo three >> trace.txt"]
    harness = _Harness(monkeypatch, tmp_path, _env(tmp_path), client=FakeClient(response=_response(commands)), real_runner=True)

    harness.dp.register_k8s_dataplane("dp1")

    assert (tmp_path / "trace.txt").read_text().split() == ["one", "two", "three"]


def test_a_response_without_commands_is_a_loud_error_not_an_empty_script(monkeypatch, tmp_path):
    harness = _Harness(monkeypatch, tmp_path, _env(tmp_path), client=FakeClient(response={"response": {"id": "dp1abc", "commands": []}}))
    with pytest.raises(RuntimeError, match="no register commands"):
        harness.dp.register_k8s_dataplane("dp1")
    assert harness.script() is None and harness.executed == []


def test_an_existing_dataplane_is_skipped_without_any_call_and_says_the_route_env_was_not_applied(monkeypatch, tmp_path, capsys):
    harness = _Harness(monkeypatch, tmp_path, _env(tmp_path))
    harness.dp.is_dataplane_created = lambda name: True
    assert harness.dp.register_k8s_dataplane("dp1") == ""
    assert harness.client_args == [] and harness.base.commands == []
    # routing is set at registration: a run must not read as if an existing DP had been switched. It does not claim the DP is on
    # the built-in routing either: an earlier run of the same recipe registers it WITH the route resources.
    out = capsys.readouterr().out
    assert "was not applied by this run" in out and "keeps the routing it was registered with" in out


def test_an_existing_dataplane_without_route_env_is_skipped_silently(monkeypatch, tmp_path, capsys):
    harness = _Harness(monkeypatch, tmp_path, _env(tmp_path, controller="", dns="", fqdn=""))
    harness.dp.is_dataplane_created = lambda name: True
    assert harness.dp.register_k8s_dataplane("dp1") == ""
    assert "not applied" not in capsys.readouterr().out


# ---------------------------------------------------------------- route resources need CLI mode

def _flags(**overrides):
    values = {"TP_AUTO_DP_ROUTE_INGRESS_CONTROLLER": "openshiftRouter", "TP_AUTO_IS_CREATE_DP": True, "TP_AUTO_USE_CLI": False}
    values.update(overrides)
    return SimpleNamespace(**values)


def test_route_resources_with_the_gui_path_are_refused_with_the_variable_to_change():
    message = EnvConfig.check_dp_route_resources_need_cli(_flags())
    assert message is not None
    assert "TP_AUTO_DP_ROUTE_INGRESS_CONTROLLER" in message and "GUI_TP_AUTO_USE_CLI=true" in message


@pytest.mark.parametrize("overrides", [
    {"TP_AUTO_USE_CLI": True},  # the CLI path sends them
    {"TP_AUTO_DP_ROUTE_INGRESS_CONTROLLER": ""},  # nothing requested
    {"TP_AUTO_IS_CREATE_DP": False},  # this run registers no Data Plane
])
def test_no_conflict_means_no_message(overrides):
    assert EnvConfig.check_dp_route_resources_need_cli(_flags(**overrides)) is None


def test_the_gui_entry_point_stops_before_it_launches_a_browser(monkeypatch):
    # Runs the real page_dp.py as __main__ against a stub ENV: with the GUI path and route resources it must end the run with the
    # message and never reach Util.browser_launch. The page objects it imports are loaded first, so they keep the real ENV.
    import runpy
    import page_object.po_user_management, page_object.po_auth, page_object.po_dp_config  # noqa: E401,F401
    import page_object.po_dp_activespace, page_object.po_dp_bwce, page_object.po_dp_ems  # noqa: E401,F401
    import page_object.po_dp_flogo, page_object.po_dp_pulsar, page_object.po_dp_tibcohub  # noqa: E401,F401
    import page_object.po_dp_springboot  # noqa: F401
    import utils.env as env_module
    from utils.util import Util

    stub_env = SimpleNamespace(
        pre_check=lambda: None,
        check_capabilities_require_dataplane=lambda: [],
        check_dp_route_resources_need_cli=lambda: EnvConfig.check_dp_route_resources_need_cli(_flags()),
    )
    launched, exits = [], []

    def _exit(message, *args, **kwargs):
        exits.append(message)
        raise SystemExit(message)

    monkeypatch.setattr(env_module, "ENV", stub_env)
    monkeypatch.setattr(Util, "browser_launch", staticmethod(lambda *args, **kwargs: launched.append(True)))
    monkeypatch.setattr(Util, "exit_error", staticmethod(_exit))

    with pytest.raises(SystemExit):
        runpy.run_path(str(Path(__file__).resolve().parent.parent / "page_dp.py"), run_name="__main__")

    assert launched == []
    assert len(exits) == 1 and "TP_AUTO_DP_ROUTE_INGRESS_CONTROLLER" in exits[0]


# The wizard is the one place a Data Plane is registered through the GUI. The check above is the early, cheap one (it reads
# TP_AUTO_USE_CLI, which Python parses case-insensitively while the runner starts the CLI task only on the exact string "true");
# this one does not trust any flag: whatever entry point got here, a wizard registration cannot carry route resources.

def _wizard(monkeypatch, controller, in_report=False, visible_in_list=False):
    po = PageObjectDataPlane.__new__(PageObjectDataPlane)
    po.page = MagicMock(name="page")
    po.page.locator.return_value.count.return_value = 0
    po.page.locator.return_value.is_visible.return_value = visible_in_list
    monkeypatch.setattr(po_dataplane, "ENV", SimpleNamespace(
        TP_AUTO_DP_ROUTE_INGRESS_CONTROLLER=controller, TP_AUTO_MAX_DATA_PLANE=10, TP_AUTO_REPORT_YAML_FILE="report.yaml"))
    monkeypatch.setattr(po_dataplane.ReportYaml, "is_dataplane_created", staticmethod(lambda name: in_report))
    monkeypatch.setattr(po_dataplane.ReportYaml, "set_dataplane", staticmethod(lambda name: None))
    monkeypatch.setattr(po_dataplane.Util, "check_dom_visibility", staticmethod(lambda *args, **kwargs: False))
    exits = []

    def _exit(message, *args, **kwargs):
        exits.append(message)
        raise SystemExit(message)

    monkeypatch.setattr(po_dataplane.Util, "exit_error", staticmethod(_exit))
    try:
        po.k8s_create_dataplane("dp1")
    except SystemExit:
        pass
    return po, exits


def _register_clicked(po):
    return any(call.args == ("#register-dp-button",) for call in po.page.click.call_args_list)


def test_the_wizard_refuses_to_register_a_dataplane_when_route_resources_are_requested(monkeypatch):
    po, exits = _wizard(monkeypatch, "openshiftRouter")

    assert len(exits) == 1
    assert "TP_AUTO_DP_ROUTE_INGRESS_CONTROLLER" in exits[0] and "cannot send route resources" in exits[0]
    assert not _register_clicked(po)  # refused before anything was clicked: no Data Plane was started


@pytest.mark.parametrize("kwargs", [{"in_report": True}, {"visible_in_list": True}])
def test_a_dataplane_the_cli_already_registered_passes_the_wizard_untouched(monkeypatch, kwargs):
    # CLI mode runs page_dp.py after cli-full-automation registered the Data Plane: it must find it and carry on
    po, exits = _wizard(monkeypatch, "openshiftRouter", **kwargs)

    assert exits == []
    assert not _register_clicked(po)


def test_without_route_resources_the_wizard_registers_as_before(monkeypatch):
    po, exits = _wizard(monkeypatch, "")

    assert _register_clicked(po)  # the register wizard was opened
    assert len(exits) == 1 and "DP registration modal did not load" in exits[0]  # ...and the stub page never showed it


def test_the_control_tower_registration_is_left_alone(monkeypatch, tmp_path):
    harness = _Harness(monkeypatch, tmp_path, _env(tmp_path))

    harness.dp.register_control_tower_dataplane("bmdp1")

    assert harness.client_args == [] and harness.client.requests == []
    assert len(harness.base.commands) == 1
    assert harness.base.commands[0].startswith("tibcop tplatform:register-control-tower-dataplane --onlyPrintScripts")
    assert harness.script("register_control_tower_dataplane.sh") == TibcopBase.format_command(_FakeBase.TIBCOP_SCRIPT)
