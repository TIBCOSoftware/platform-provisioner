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
PCP-28817: the CLI Commands tab offers ActiveSpaces and Spring Boot under Provision
Capability (REST, not tibcop), and only there - the delete cases go through tibcop, which
does not know them. Driven in a real browser against the in-process Flask app.
"""

import os
import threading

import pytest
from werkzeug.serving import make_server

import server as hub_server

REST_ONLY = ("ACTIVESPACES", "SPRINGBOOT")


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
        pg.locator('.tab-button[data-target="#tab2"]').click()
        yield pg
    finally:
        context.close()
        browser.close()


def _choose_case(page, case):
    page.evaluate("""(c) => { const s = document.getElementById('cliAutoCase');
        s.value = c; s.dispatchEvent(new Event('change', {bubbles: true})); }""", case)


def _enabled(page, value):
    return page.evaluate(
        "(v) => !document.querySelector(`#TIBCOP_CLI_CAPABILITY_ID option[value='${v}']`).disabled", value)


def test_provision_offers_all_seven_capabilities(page):
    _choose_case(page, "provision-capability")
    for value in ("BWCE", "BW5CE", "FLOGO", "TIBCOHUB", "EMS") + REST_ONLY:
        assert _enabled(page, value), value


@pytest.mark.parametrize("case", ["delete-capability-instance", "delete-app"])
def test_delete_cases_do_not_offer_rest_only_capabilities(page, case):
    _choose_case(page, "provision-capability")
    page.select_option("#TIBCOP_CLI_CAPABILITY_ID", "SPRINGBOOT")
    _choose_case(page, case)
    for value in REST_ONLY:
        assert not _enabled(page, value), value
    # A REST-only value left selected from the provision case is cleared, not sent to tibcop.
    assert page.locator("#TIBCOP_CLI_CAPABILITY_ID").input_value() == ""
    assert _enabled(page, "BWCE")


@pytest.mark.parametrize("capability, storage, ingress", [
    ("ACTIVESPACES", True, False),
    ("SPRINGBOOT", True, True),
])
def test_capability_shows_its_resource_fields(page, capability, storage, ingress):
    _choose_case(page, "provision-capability")
    page.select_option("#TIBCOP_CLI_CAPABILITY_ID", capability)
    assert page.locator(".TIBCOP_CLI_STORAGE_RESOURCE_ID").is_visible() is storage
    assert page.locator(".TIBCOP_CLI_INGRESS_RESOURCE_ID").is_visible() is ingress
    assert not page.locator(".TIBCOP_CLI_EMS_NAME").is_visible()
