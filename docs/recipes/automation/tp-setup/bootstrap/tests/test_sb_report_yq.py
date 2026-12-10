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
# PCP-25475: the point of the whole change — after a CLI-mode run, the recipe's deploy-sb
# task (tp-automation-o11y.yaml) must short-circuit instead of opening a browser.
#
# deploy-sb's guard reads `.dataPlane[dp].capability[sb].app[sb-observability-metrics-app]
# .status` with yq and exits 0 when it is non-empty. This drives the REAL ReportYaml (yq on
# a tmp report.yaml) through the orchestrator workers and then runs that same yq
# expression, copied verbatim from the recipe, against the file they wrote.

import os
import re
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

import cli_object.orchestrator as orch_mod
from cli_object.orchestrator import TibcopOrchestrator
from tests.sb_fakes import APP_NAME, DP_NAME, DP_NS, INGRESS_ID, PUBLIC_URL, STORAGE_ID
from utils.report import ReportYamlHandler

pytestmark = pytest.mark.skipif(shutil.which("yq") is None, reason="yq is not installed")

# Copied from charts/provisioner-config-local/recipes/tp-automation-o11y.yaml (deploy-sb).
DEPLOY_SB_YQ = '''[.dataPlane[] | select(.name == env(dp_name)) |
                   .capability[] | select(.name == env(capability)) |
                   .app[]        | select(.name == env(app_name)) |
                   .status
                   ][0] // ""
                   '''

RECIPE = (Path(__file__).resolve().parents[1] / ".." / ".." / ".." / ".." / ".."
          / "charts" / "provisioner-config-local" / "recipes" / "tp-automation-o11y.yaml").resolve()


def deploy_sb_status(report_file):
    """Run deploy-sb's guard exactly as the recipe does; return what it would test with -n."""
    env = dict(os.environ, dp_name=DP_NAME, capability="sb", app_name="sb-observability-metrics-app")
    out = subprocess.run(["yq", "e", "-r", DEPLOY_SB_YQ, str(report_file)],
                         capture_output=True, text=True, check=True, env=env)
    return out.stdout.strip()


@pytest.fixture
def report(tmp_path, monkeypatch):
    handler = ReportYamlHandler(SimpleNamespace(TP_AUTO_REPORT_PATH=str(tmp_path),
                                                TP_AUTO_REPORT_YAML_FILE="report.yaml"))
    handler.set_dataplane(DP_NAME)
    monkeypatch.setattr(orch_mod, "ReportYaml", handler)
    return handler


class Hooks:
    def __init__(self, deploy):
        self._deploy = deploy

    def provision(self, dp_name, task):
        return True

    def deploy(self, dp_name, dp_namespace, task):
        if isinstance(self._deploy, BaseException):
            raise self._deploy
        return self._deploy


def run_sb(hooks, start_enabled=True):
    task = {"key": "SB", "report_name": "sb", "app_name": APP_NAME,
            "provision_func": hooks.provision, "custom_deploy": True, "deploy_func": hooks.deploy,
            "start_enabled": start_enabled, "endpoint_path": None,
            "storage_resource_id": STORAGE_ID, "ingress_resource_id": INGRESS_ID,
            "route_kind": "ingress", "route_resource_name": "traefik-springboot"}
    orch = TibcopOrchestrator(SimpleNamespace())
    results = {}
    orch._provision_worker(DP_NAME, task, results)
    if results.get("SB"):
        orch._deploy_worker(DP_NAME, DP_NS, task, results)
    return results


def test_the_recipe_still_carries_the_copied_expression():
    """Guards the copy above against drift in the recipe."""
    if not RECIPE.is_file():
        pytest.skip(f"recipe not found at {RECIPE}")
    squash = lambda s: re.sub(r"\s+", " ", s).strip()
    assert squash(DEPLOY_SB_YQ) in squash(RECIPE.read_text())


def test_a_successful_cli_run_short_circuits_deploy_sb(report):
    results = run_sb(Hooks({"status": "Running", "endpointPublic": True,
                            "publicEndpointUrl": PUBLIC_URL, "testedEndpoint": True}))

    assert results == {"SB": True}
    assert deploy_sb_status(report.yaml_file_path) == "Running"
    get = lambda key: report.get_capability_app_info(DP_NAME, "sb", APP_NAME, key)
    assert get("deploySucceeded") == "true"
    assert get("startEnabled") == "true"
    assert get("endpointPublic") == "true"  # a bool, as the GUI reads it (== "true")
    assert get("testedEndpoint") == "true"
    assert get("publicEndpointUrl") == PUBLIC_URL


def test_a_deployed_not_started_run_short_circuits_too(report):
    run_sb(Hooks({"status": "Deployed", "endpointPublic": True, "publicEndpointUrl": PUBLIC_URL,
                  "testedEndpoint": False}), start_enabled=False)

    assert deploy_sb_status(report.yaml_file_path) == "Deployed"
    assert report.get_capability_app_info(DP_NAME, "sb", APP_NAME, "testedEndpoint") == "false"
    assert report.get_capability_app_info(DP_NAME, "sb", APP_NAME, "startEnabled") == "false"


def test_turning_start_off_overwrites_a_stale_tested_endpoint(report):
    """Run 1 started and pinged the app; run 2 has Start off. Run 2 is not skipped (custom
    tasks re-validate live state) and its fields overwrite run 1's on the real report."""
    run_sb(Hooks({"status": "Running", "endpointPublic": True, "publicEndpointUrl": PUBLIC_URL,
                  "testedEndpoint": True}), start_enabled=True)
    run_sb(Hooks({"status": "Deployed", "endpointPublic": True, "publicEndpointUrl": PUBLIC_URL,
                  "testedEndpoint": False}), start_enabled=False)

    get = lambda key: report.get_capability_app_info(DP_NAME, "sb", APP_NAME, key)
    assert (get("status"), get("testedEndpoint"), get("startEnabled"), get("deploySucceeded")) == \
        ("Deployed", "false", "false", "true")
    assert report.get_capability_apps(DP_NAME, "sb") == [APP_NAME]  # updated in place, not duplicated


def test_a_failed_deploy_also_short_circuits_by_design(report):
    """Design §6, option A (same as BWCE/Flogo): a failure writes status Failure, so
    deploy-sb skips the browser fallback; re-running cli-full-automation retries SB because
    deploySucceeded is false."""
    run_sb(Hooks(RuntimeError("ping failed")))

    assert deploy_sb_status(report.yaml_file_path) == "Failure"
    assert report.get_capability_app_info(DP_NAME, "sb", APP_NAME, "deploySucceeded") == "false"


def test_a_failure_after_a_success_clears_the_stale_fields_on_the_real_report(report):
    run_sb(Hooks({"status": "Running", "endpointPublic": True, "publicEndpointUrl": PUBLIC_URL,
                  "testedEndpoint": True}))
    run_sb(Hooks(RuntimeError("make_public read-back not public")))

    get = lambda key: report.get_capability_app_info(DP_NAME, "sb", APP_NAME, key)
    assert (get("status"), get("deploySucceeded"), get("endpointPublic"), get("testedEndpoint")) == \
        ("Failure", "false", "false", "false")
    assert get("publicEndpointUrl") in (None, "")  # yq prints an empty string as nothing


def test_a_failed_provision_leaves_deploy_sb_to_the_browser(report):
    class FailingHooks(Hooks):
        def provision(self, dp_name, task):
            raise RuntimeError("not green")

    run_sb(FailingHooks({"status": "Running"}))

    assert deploy_sb_status(report.yaml_file_path) == ""
    assert report.get_capabilities(DP_NAME) == []
