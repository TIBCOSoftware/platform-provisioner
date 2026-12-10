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
PCP-28817: GUI Automation cases that a CLI Commands case does 100% the same carry
"· CLI ✓"; picking one shows "Recommended: use CLI Commands", whose button switches to the
CLI tab, selects the matching case (and capability), carries the Data Plane name over and
runs it. Driven in a real browser against the in-process Flask app; runCliScript is stubbed
so nothing reaches tibcop.
"""

import json
import os
import threading

import pytest
from werkzeug.serving import make_server

import server as hub_server

MARKED = {
    "case.k8s_create_dp": ("tplatform:register-k8s-dataplane", "", "TP_AUTO_K8S_DP_NAME"),
    "provision_bwce": ("provision-capability", "BWCE", "TP_AUTO_K8S_DP_NAME"),
    "provision_bw5ce": ("provision-capability", "BW5CE", "TP_AUTO_K8S_DP_NAME"),
    "provision_flogo": ("provision-capability", "FLOGO", "TP_AUTO_K8S_DP_NAME"),
    "provision_as": ("provision-capability", "ACTIVESPACES", "TP_AUTO_K8S_DP_NAME"),
    "provision_ems": ("provision-capability", "EMS", "TP_AUTO_K8S_DP_NAME"),
    "provision_tibcohub": ("provision-capability", "TIBCOHUB", "TP_AUTO_K8S_DP_NAME"),
    "provision_springboot": ("provision-capability", "SPRINGBOOT", "TP_AUTO_K8S_DP_NAME"),
    "case.k8s_create_and_start_bwce_app": ("bwce-build-and-deploy", "", "TP_AUTO_K8S_DP_NAME"),
    "case.k8s_create_and_start_bw5ce_app": ("bw5ce-build-and-deploy", "", "TP_AUTO_K8S_DP_NAME"),
    "case.k8s_create_and_start_flogo_app": ("flogo-build-and-deploy", "", "TP_AUTO_K8S_DP_NAME"),
    "case.k8s_create_and_start_springboot_app": ("springboot-build-and-deploy", "", "TP_AUTO_K8S_DP_NAME"),
    "delete_springboot_app": ("springboot-delete-app", "", "TP_AUTO_K8S_DP_NAME"),
    "case.k8s_delete_dp": ("tplatform:unregister-dataplane", "", "TP_AUTO_K8S_DP_NAME"),
    "case.bmdp_delete_dp": ("tplatform:unregister-dataplane", "", "TP_AUTO_K8S_BMDP_NAME"),
    "case.bmdp_config_dp_o11y": ("create-o11y-resources", "", "TP_AUTO_K8S_BMDP_NAME"),
}
SUFFIX = " · CLI ✓"


@pytest.fixture(scope="module")
def hub_port():
    srv = make_server("127.0.0.1", 0, hub_server.app, threaded=True)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        yield srv.server_port
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=5)


@pytest.fixture()
def page(playwright, hub_port, monkeypatch):
    monkeypatch.setattr(hub_server.Helper, "get_command_output", staticmethod(lambda *_a, **_k: ""))
    browser = playwright.chromium.launch(headless=os.getenv("HEADLESS", "true").lower() != "false")
    context = browser.new_context()
    pg = context.new_page()
    try:
        pg.goto(f"http://127.0.0.1:{hub_port}/")
        pg.wait_for_selector(".is_loading", state="hidden")
        # Record CLI runs instead of streaming tibcop (realRunCliScript keeps the original
        # for the tests that drive it against intercepted network calls).
        pg.evaluate("() => { window.realRunCliScript = runCliScript; window.cliRuns = []; "
                    "window.runCliScript = (btn) => window.cliRuns.push({"
                    "case: document.getElementById('cliAutoCase').value,"
                    "capability: document.getElementById('TIBCOP_CLI_CAPABILITY_ID').value,"
                    "dp: document.getElementById('TIBCOP_CLI_DP_NAME').value,"
                    "inCliTab: btn.closest('#tab2') !== null}); }")
        yield pg
    finally:
        context.close()
        browser.close()


def _choose_gui(page, case):
    page.select_option("#guiAutoCase", case)


def _fill(page, **fields):
    for field_id, value in fields.items():
        page.evaluate("([i, v]) => { document.getElementById(i).value = v; }", [field_id, value])


def test_suffix_marks_exactly_the_cli_equivalent_cases(page):
    texts = page.evaluate("() => [...document.querySelectorAll('#guiAutoCase option')]"
                          ".map(o => [o.value, o.textContent.trim()])")
    marked = {value for value, text in texts if text.endswith(SUFFIX)}
    assert marked == set(MARKED)


def test_every_mapping_points_at_an_existing_cli_case_and_capability(page):
    for cli_case, capability, _ in MARKED.values():
        assert page.locator(f'#cliAutoCase option[value="{cli_case}"]').count() >= 1, cli_case
        if capability:
            assert page.locator(f'#TIBCOP_CLI_CAPABILITY_ID option[value="{capability}"]').count() == 1


def test_hint_shows_only_for_a_marked_case(page):
    _choose_gui(page, "provision_ems")
    hint = page.locator("#cli-recommend-hint")
    assert hint.is_visible()
    command = page.locator("#cli-recommend-command").inner_text()
    assert "(provision-capability)" in command and command.endswith("→ EMS")
    _choose_gui(page, "case.k8s_config_dp_o11y")  # the CLI needs two commands: not marked
    assert not hint.is_visible()


@pytest.mark.parametrize("gui_case", list(MARKED))
def test_run_switches_to_cli_and_runs_the_matching_case(page, gui_case):
    cli_case, capability, dp_field = MARKED[gui_case]
    _fill(page, TIBCOP_CLI_CPURL="https://cp.example", TIBCOP_CLI_OAUTH_TOKEN="tok",
          TIBCOP_CLI_DP_NAME="", **{dp_field: "dp-from-gui"})
    _choose_gui(page, gui_case)
    page.locator("#cli-recommend-run").click()
    page.wait_for_function("() => window.cliRuns.length === 1")
    assert page.locator("#tab2").is_visible()
    run = page.evaluate("() => window.cliRuns[0]")
    assert (run["case"], run["dp"], run["inCliTab"]) == (cli_case, "dp-from-gui", True)
    if capability:
        assert run["capability"] == capability


def test_empty_gui_dp_name_does_not_reuse_a_stale_cli_one(page):
    # Destructive case: an old CLI Data Plane name must never be unregistered by mistake.
    messages = []
    page.on("dialog", lambda d: (messages.append(d.message), d.accept()))
    _fill(page, TIBCOP_CLI_CPURL="https://cp.example", TIBCOP_CLI_OAUTH_TOKEN="tok",
          TIBCOP_CLI_DP_NAME="some-other-dp", TP_AUTO_K8S_BMDP_NAME="")
    _choose_gui(page, "case.bmdp_delete_dp")
    page.locator("#cli-recommend-run").click()
    page.wait_for_function("() => !document.getElementById('cli-recommend-run').disabled")
    assert page.locator("#TIBCOP_CLI_DP_NAME").input_value() == ""
    assert page.evaluate("() => window.cliRuns") == []
    assert messages and "Data Plane Name" in messages[0]


def test_a_second_click_while_running_is_refused(page):
    messages = []
    page.on("dialog", lambda d: (messages.append(d.message), d.accept()))
    _fill(page, TIBCOP_CLI_CPURL="https://cp.example", TIBCOP_CLI_OAUTH_TOKEN="tok", TP_AUTO_K8S_DP_NAME="dp1")
    page.evaluate("() => { document.querySelector('#tab2 .runBtn').disabled = true; }")  # a CLI run streams
    _choose_gui(page, "provision_ems")
    page.locator("#cli-recommend-run").click()
    page.wait_for_function("() => !document.getElementById('cli-recommend-run').disabled")
    assert page.evaluate("() => window.cliRuns") == []
    assert messages and "already running" in messages[0]


@pytest.mark.parametrize("gui_case, cli_case, save_path, app_field", [
    ("case.k8s_create_and_start_flogo_app", "flogo-build-and-deploy", "/save-flogo-payload", "FLOGO_APP_NAME"),
    ("case.k8s_create_and_start_bw5ce_app", "bw5ce-build-and-deploy", "/save-bw5ce-payload", "BW5CE_APP_NAME"),
])
def test_the_saved_payload_is_this_cases_with_the_gui_app_name(page, gui_case, cli_case, save_path, app_field):
    # The real runCliScript, network intercepted: before the fix the textarea still held the
    # page-load BWCE payload when it was saved as the Flogo / BW5 payload.
    saved, runs = [], []
    page.route(f"**{save_path}", lambda route: (saved.append(json.loads(route.request.post_data)["config"]),
                                                route.fulfill(status=200, content_type="application/json",
                                                              body='{"success": true}')))
    page.route("**/run-cli-script?*", lambda route: (runs.append(route.request.url),
                                                     route.fulfill(status=200, body="done")))
    page.evaluate("() => { window.runCliScript = window.realRunCliScript; }")
    # Pick the case first: picking it resets the app name to the default (cleanAppFileInput).
    _choose_gui(page, gui_case)
    _fill(page, TIBCOP_CLI_CPURL="https://cp.example", TIBCOP_CLI_OAUTH_TOKEN="tok",
          TP_AUTO_K8S_DP_NAME="dp1", **{app_field: "app-from-gui"})
    page.locator("#cli-recommend-run").click()
    _wait_for_intercepted(page, runs)
    assert len(saved) == 1 and len(runs) == 1
    sample = {"/save-flogo-payload": "flogo-payload.json", "/save-bw5ce-payload": "bw5ce-payload.json"}[save_path]
    expected = json.loads(open(os.path.join(hub_server.Util.get_upload_folder(), sample)).read())
    expected["appName"] = "app-from-gui"
    assert json.loads(saved[0]) == expected
    assert f"case={cli_case.replace(':', '%3A')}" in runs[0]


def test_missing_token_stops_on_the_cli_tab_without_running(page):
    _fill(page, TIBCOP_CLI_CPURL="https://cp.example", TIBCOP_CLI_OAUTH_TOKEN="",
          TP_AUTO_K8S_DP_NAME="dp-from-gui")
    messages = []
    page.on("dialog", lambda d: (messages.append(d.message), d.accept()))
    _choose_gui(page, "provision_springboot")
    page.locator("#cli-recommend-run").click()
    assert page.locator("#tab2").is_visible()
    assert page.locator("#cliAutoCase").input_value() == "provision-capability"
    assert page.locator("#TIBCOP_CLI_CAPABILITY_ID").input_value() == "SPRINGBOOT"
    assert page.evaluate("() => window.cliRuns") == []
    assert messages and "OAuth Token" in messages[0]


def _wait_for_intercepted(page, requests, timeout_ms=5000):
    """runCliScript does not await the /run-cli-script request, so the hint button can come
    back before the request is sent: wait for the interception itself (it records into
    `requests` in Python, which page.wait_for_function cannot see)."""
    waited = 0
    while not requests and waited < timeout_ms:
        page.wait_for_timeout(100)
        waited += 100


def _run_real(page, saved, runs, save_path="/save-bwce-payload"):
    page.route(f"**{save_path}", lambda route: (saved.append(json.loads(route.request.post_data)["config"]),
                                                route.fulfill(status=200, content_type="application/json",
                                                              body='{"success": true}')))
    page.route("**/run-cli-script?*", lambda route: (runs.append(route.request.url),
                                                     route.fulfill(status=200, body="done")))
    page.evaluate("() => { window.runCliScript = window.realRunCliScript; }")


def test_stale_overrides_are_cleared_and_the_app_is_started(page):
    # Resource ids / Other Args from an earlier CLI run must not reach another Data Plane, and
    # "Create And Start" starts the app even if the saved payload says replicas 0.
    saved, runs = [], []
    _run_real(page, saved, runs)
    page.route("**/upload/bwce-payload.json",
               lambda route: route.fulfill(status=200, content_type="application/json",
                                           body='{"appName": "rest-bwce-1", "replicas": 0}'))
    _choose_gui(page, "case.k8s_create_and_start_bwce_app")
    _fill(page, TIBCOP_CLI_CPURL="https://cp.example", TIBCOP_CLI_OAUTH_TOKEN="tok", TP_AUTO_K8S_DP_NAME="dp-b",
          TIBCOP_CLI_STORAGE_RESOURCE_ID="dp-a-storage", TIBCOP_CLI_INGRESS_RESOURCE_ID="dp-a-ingress",
          TIBCOP_CLI_OTHER_ARGS="--from-dp-a")
    page.locator("#cli-recommend-run").click()
    _wait_for_intercepted(page, runs)
    assert len(runs) == 1
    for stale in ("dp-a-storage", "dp-a-ingress", "from-dp-a"):
        assert stale not in runs[0]
    assert json.loads(saved[0])["replicas"] == 1


def test_stale_ems_overrides_are_cleared(page):
    # Copilot (PR #536): a CLI EMS name / sizing / use left from a manual run would win over
    # the defaults GUI "Provision EMS" uses; empty lets the server apply those.
    saved, runs = [], []
    _run_real(page, saved, runs)
    _choose_gui(page, "provision_ems")
    _fill(page, TIBCOP_CLI_CPURL="https://cp.example", TIBCOP_CLI_OAUTH_TOKEN="tok", TP_AUTO_K8S_DP_NAME="dp-b",
          TIBCOP_CLI_EMS_NAME="custom-ems", TIBCOP_CLI_EMS_SIZING="large", TIBCOP_CLI_EMS_USE="prod")
    page.locator("#cli-recommend-run").click()
    _wait_for_intercepted(page, runs)
    assert len(runs) == 1
    for param in ("TIBCOP_CLI_EMS_NAME=&", "TIBCOP_CLI_EMS_SIZING=&", "TIBCOP_CLI_EMS_USE=&"):
        assert param in runs[0]
    assert "custom-ems" not in runs[0] and "large" not in runs[0]


def test_a_failed_payload_load_runs_nothing(page):
    saved, runs, messages = [], [], []
    page.on("dialog", lambda d: (messages.append(d.message), d.accept()))
    _run_real(page, saved, runs, "/save-flogo-payload")
    page.route("**/upload/flogo-payload.json", lambda route: route.fulfill(status=500, body="boom"))
    _choose_gui(page, "case.k8s_create_and_start_flogo_app")
    _fill(page, TIBCOP_CLI_CPURL="https://cp.example", TIBCOP_CLI_OAUTH_TOKEN="tok", TP_AUTO_K8S_DP_NAME="dp1")
    page.locator("#cli-recommend-run").click()
    page.wait_for_function("() => !document.getElementById('cli-recommend-run').disabled")
    assert saved == [] and runs == []
    assert messages and "Could not load the flogo deploy payload" in messages[0]


def test_spring_boot_with_a_gui_upload_stays_on_the_gui(page, tmp_path):
    jar = tmp_path / "my-app.jar"
    jar.write_bytes(b"PK")
    messages = []
    page.on("dialog", lambda d: (messages.append(d.message), d.accept()))
    _choose_gui(page, "case.k8s_create_and_start_springboot_app")
    page.set_input_files("#app_file", str(jar))
    _fill(page, TIBCOP_CLI_CPURL="https://cp.example", TIBCOP_CLI_OAUTH_TOKEN="tok", TP_AUTO_K8S_DP_NAME="dp1")
    page.locator("#cli-recommend-run").click()
    page.wait_for_function("() => !document.getElementById('cli-recommend-run').disabled")
    assert page.evaluate("() => window.cliRuns") == []
    assert messages and "bundled Spring Boot sample app" in messages[0]


def test_spring_boot_delete_carries_the_gui_app_name(page):
    _fill(page, TIBCOP_CLI_CPURL="https://cp.example", TIBCOP_CLI_OAUTH_TOKEN="tok", TP_AUTO_K8S_DP_NAME="dp1",
          TIBCOP_CLI_APP_NAME="stale-app")
    _choose_gui(page, "delete_springboot_app")
    _fill(page, SPRINGBOOT_APP_NAME="sb-from-gui")
    page.locator("#cli-recommend-run").click()
    page.wait_for_function("() => window.cliRuns.length === 1")
    assert page.locator("#TIBCOP_CLI_APP_NAME").input_value() == "sb-from-gui"
    assert page.locator("#TIBCOP_CLI_APP_NAME").is_visible()


def test_spring_boot_delete_without_an_app_name_runs_nothing(page):
    messages = []
    page.on("dialog", lambda d: (messages.append(d.message), d.accept()))
    _fill(page, TIBCOP_CLI_CPURL="https://cp.example", TIBCOP_CLI_OAUTH_TOKEN="tok", TP_AUTO_K8S_DP_NAME="dp1",
          TIBCOP_CLI_APP_NAME="stale-app")
    _choose_gui(page, "delete_springboot_app")
    _fill(page, SPRINGBOOT_APP_NAME="")
    page.locator("#cli-recommend-run").click()
    page.wait_for_function("() => !document.getElementById('cli-recommend-run').disabled")
    assert page.evaluate("() => window.cliRuns") == []
    assert messages and "App Name" in messages[0]


def test_spring_boot_delete_request_sends_the_app_name(page):
    runs = []
    page.route("**/run-cli-script?*", lambda route: (runs.append(route.request.url),
                                                     route.fulfill(status=200, body="done")))
    page.evaluate("() => { window.runCliScript = window.realRunCliScript; }")
    _fill(page, TIBCOP_CLI_CPURL="https://cp.example", TIBCOP_CLI_OAUTH_TOKEN="tok", TP_AUTO_K8S_DP_NAME="dp1")
    _choose_gui(page, "delete_springboot_app")
    _fill(page, SPRINGBOOT_APP_NAME="sb-from-gui")
    page.locator("#cli-recommend-run").click()
    _wait_for_intercepted(page, runs)
    assert len(runs) == 1
    assert "case=springboot-delete-app" in runs[0] and "TIBCOP_CLI_APP_NAME=sb-from-gui" in runs[0]


def test_cli_controls_are_frozen_while_the_hand_off_prepares(page):
    # Hold the payload response: during that window Run Command and the case selector must
    # not be usable (a manual run or a switch to unregister would run with these inputs).
    held = []
    page.route("**/upload/flogo-payload.json", lambda route: held.append(route))
    _choose_gui(page, "case.k8s_create_and_start_flogo_app")
    _fill(page, TIBCOP_CLI_CPURL="https://cp.example", TIBCOP_CLI_OAUTH_TOKEN="tok", TP_AUTO_K8S_DP_NAME="dp1")
    page.locator("#cli-recommend-run").click()
    page.wait_for_function("() => document.getElementById('cliAutoCase').disabled")
    assert page.evaluate("() => document.querySelector('#tab2 .runBtn').disabled")
    page.wait_for_function("() => true")
    for route in held:
        route.fulfill(status=200, content_type="application/json", body='{"appName": "rest-flogo-1", "replicas": 1}')
    page.wait_for_function("() => window.cliRuns.length === 1")
    page.wait_for_function("() => !document.getElementById('cliAutoCase').disabled")
    assert page.evaluate("() => window.cliRuns[0].case") == "flogo-build-and-deploy"
