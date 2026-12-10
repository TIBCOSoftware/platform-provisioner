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
# PCP-25543: server-side detection behind the Automation Hub "Test Tools" tab. A tool is
# installed only when its helm release reports "deployed"; a missing release or a failed helm
# call is "not installed" and must never raise into the request.

import json
import re
from pathlib import Path

import pytest

import server
from server import app
from utils.helper import Helper

RELEASES = {
    ("test-console", "test-console"): "mcp_hub_console",
    ("agent-orchestrator", "agent-orchestrator"): "agent_orchestrator",
}


# --- Helper.get_helm_release_statuses ---------------------------------------------------------

PAIRS = list(RELEASES)
MCP = ("test-console", "test-console")
AO = ("agent-orchestrator", "agent-orchestrator")


def _helm_output(monkeypatch, output):
    calls = []

    def fake(command, *_args, **_kwargs):
        calls.append(command)
        if isinstance(output, BaseException):
            raise output
        return output

    monkeypatch.setattr(Helper, "get_command_output", staticmethod(fake))
    return calls


def _helm_list(*entries):
    """`helm list -A -o json` output: one object per release (name, namespace, status, ...)."""
    return json.dumps([{"name": name, "namespace": namespace, "revision": "1", "status": status,
                        "chart": f"{name}-1.0.0", "app_version": "1.0.0"}
                       for (name, namespace), status in entries])


def test_helm_release_statuses_is_one_bounded_call_for_all_releases(monkeypatch):
    calls = _helm_output(monkeypatch, _helm_list((MCP, "deployed"), (AO, "deployed")))
    assert Helper.get_helm_release_statuses(PAIRS) == {MCP: "deployed", AO: "deployed"}
    # One helm process per request (a hung API server costs one bounded call, not one per
    # release), exact-name filter, stderr merged and exit forced to 0 so helm's error is kept.
    assert calls == ["timeout 15 helm list -A --filter '^(agent-orchestrator|test-console)$' "
                     "-o json 2>&1 || true"]


def test_helm_release_statuses_other_state_is_returned_verbatim(monkeypatch):
    _helm_output(monkeypatch, _helm_list((AO, "failed")))
    assert Helper.get_helm_release_statuses(PAIRS) == {MCP: None, AO: "failed"}


def test_helm_release_statuses_needs_the_right_namespace(monkeypatch):
    """-A lists every namespace: the same release name elsewhere is a different release."""
    _helm_output(monkeypatch, _helm_list((("test-console", "default"), "deployed")))
    assert Helper.get_helm_release_statuses(PAIRS) == {MCP: None, AO: None}


def test_helm_release_statuses_ignores_a_different_release(monkeypatch):
    """Only an exact (name, namespace) match counts, whatever the filter let through."""
    _helm_output(monkeypatch, _helm_list((("test-console-old", "test-console"), "deployed")))
    assert Helper.get_helm_release_statuses(PAIRS) == {MCP: None, AO: None}


def test_helm_release_statuses_not_installed_is_quiet(monkeypatch, capsys):
    """A missing release is the normal case (the option defaults to off) — no log noise."""
    _helm_output(monkeypatch, "[]")
    assert Helper.get_helm_release_statuses(PAIRS) == {MCP: None, AO: None}
    assert capsys.readouterr().out == ""


def test_helm_release_statuses_no_pairs_runs_nothing(monkeypatch):
    calls = _helm_output(monkeypatch, "[]")
    assert Helper.get_helm_release_statuses([]) == {}
    assert calls == []


@pytest.mark.parametrize("output, logged", [
    ("Error: Kubernetes cluster unreachable: Get \"https://10.0.0.1:6443/version\": dial tcp: i/o timeout",
     "Kubernetes cluster unreachable"),
    ("bash: line 1: helm: command not found", "helm: command not found"),
    ("", "no output (timed out?)"),  # `timeout` killed helm before it printed anything
    (None, "no output (timed out?)"),
])
def test_helm_release_statuses_helm_failure_is_logged_with_helms_reason(monkeypatch, capsys, output, logged):
    _helm_output(monkeypatch, output)
    assert Helper.get_helm_release_statuses(PAIRS) == {MCP: None, AO: None}
    out = capsys.readouterr().out
    assert "[WARN] Cannot check helm releases agent-orchestrator|test-console" in out
    assert logged in out


@pytest.mark.parametrize("error", [OSError("bash not found"), SystemExit(1)])
def test_helm_release_statuses_never_raises(monkeypatch, capsys, error):
    """SystemExit: Helper.get_env_vars() exits on a refused kubeconfig (TPSEC-163)."""
    _helm_output(monkeypatch, error)
    assert Helper.get_helm_release_statuses(PAIRS) == {MCP: None, AO: None}
    assert "[WARN] Cannot check helm releases" in capsys.readouterr().out


# --- GET /get_test_tools ----------------------------------------------------------------------

def _statuses(monkeypatch, by_key):
    calls = []

    def fake(pairs):
        calls.append(pairs)
        return {pair: by_key.get(RELEASES[pair]) for pair in pairs}

    monkeypatch.setattr(server.Helper, "get_helm_release_statuses", staticmethod(fake))
    return calls


def test_catalogue_matches_the_recipe_releases():
    """The helm release/namespace pairs must match what tp-base-on-prem.yaml installs."""
    assert {v: k for k, v in server.TEST_TOOLS.items()} == RELEASES
    recipe_dir = Path(__file__).resolve().parents[6] / "charts" / "provisioner-config-local" / "recipes"
    if not recipe_dir.is_dir():
        pytest.skip("recipes not present (bootstrap-only copy of the sub-project)")
    for name in ("tp-base-on-prem.yaml", "tp-base-on-prem-https.yaml"):
        recipe = (recipe_dir / name).read_text(encoding="utf-8")
        assert re.search(r"^\s*releaseName: test-console$", recipe, re.M), name
        assert re.search(r"^\s*TP_MCP_TEST_CONSOLE_NAMESPACE: test-console$", recipe, re.M), name
        assert re.search(r"^\s*releaseName: agent-orchestrator$", recipe, re.M), name
        assert re.search(r"^\s*TP_AO_NAMESPACE: agent-orchestrator$", recipe, re.M), name


def test_get_test_tools_both_installed(monkeypatch):
    calls = _statuses(monkeypatch, {"mcp_hub_console": "deployed", "agent_orchestrator": "deployed"})
    data = app.test_client().get("/get_test_tools").get_json()
    assert data == {"mcp_hub_console": True, "agent_orchestrator": True}
    assert len(calls) == 1, "one helm lookup per request, not one per tool"


def test_get_test_tools_one_installed(monkeypatch):
    _statuses(monkeypatch, {"agent_orchestrator": "deployed"})
    data = app.test_client().get("/get_test_tools").get_json()
    assert data == {"mcp_hub_console": False, "agent_orchestrator": True}


def test_get_test_tools_none_installed(monkeypatch):
    _statuses(monkeypatch, {})
    data = app.test_client().get("/get_test_tools").get_json()
    assert data == {"mcp_hub_console": False, "agent_orchestrator": False}


def test_get_test_tools_non_deployed_release_is_not_installed(monkeypatch, capsys):
    """A release stuck in failed / pending-install has no working console behind its host."""
    _statuses(monkeypatch, {"mcp_hub_console": "failed", "agent_orchestrator": "pending-install"})
    resp = app.test_client().get("/get_test_tools")
    assert resp.status_code == 200
    assert resp.get_json() == {"mcp_hub_console": False, "agent_orchestrator": False}
    assert "test-console -n test-console status=failed" in capsys.readouterr().out


def test_get_test_tools_helm_error_is_not_installed_and_logged(monkeypatch, capsys):
    """End-to-end through the real Helper: helm fails -> 200 with False, plus helm's reason."""
    _helm_output(monkeypatch, "Error: Kubernetes cluster unreachable")
    resp = app.test_client().get("/get_test_tools")
    assert resp.status_code == 200
    assert resp.get_json() == {"mcp_hub_console": False, "agent_orchestrator": False}
    out = capsys.readouterr().out
    assert "Cannot check helm releases agent-orchestrator|test-console: Error: Kubernetes cluster unreachable" in out


def test_get_test_tools_survives_a_refused_kubeconfig(monkeypatch):
    """Helper.get_env_vars() calls sys.exit(1) on a refused kubeconfig; the request must still answer."""
    def refuse(*_args, **_kwargs):
        raise SystemExit(1)

    monkeypatch.setattr(Helper, "get_command_output", staticmethod(refuse))
    resp = app.test_client().get("/get_test_tools")
    assert resp.status_code == 200
    assert resp.get_json() == {"mcp_hub_console": False, "agent_orchestrator": False}


def test_get_env_does_not_run_helm(monkeypatch):
    """Detection lives on its own endpoint, so the form pre-fill (/get_env) never waits on it."""
    calls = []
    monkeypatch.setattr(server.Helper, "get_helm_release_statuses",
                        staticmethod(lambda *a: calls.append(a) or {}))
    app.test_client().get("/get_env")
    assert not calls
