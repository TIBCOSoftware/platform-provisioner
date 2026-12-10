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
PCP-25543: the Automation Hub "Test Tools" tab, driven in a real browser.

The Flask app is served in-process (no cluster); helm detection is monkeypatched. Chromium
maps automation.test.example to the local server, so the page runs under a realistic
"automation.<domain>" hostname and the sibling-host URL derivation is exercised for real.
"""

import json
import os
import threading

import pytest
from werkzeug.serving import make_server

import server as hub_server

HUB_HOST = "automation.test.example"
MCP_URL = "https://test-console.test.example/"
AO_URL = "https://agent-orchestrator.test.example/"


@pytest.fixture(scope="module")
def hub_port():
    # threaded=True: see test_local_secret_prefill.py — keep-alive would block /get_env.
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
def page(playwright):
    headless = os.getenv("HEADLESS", "true").lower() != "false"
    browser = playwright.chromium.launch(
        headless=headless,
        args=[f"--host-resolver-rules=MAP {HUB_HOST} 127.0.0.1"],
    )
    context = browser.new_context()
    pg = context.new_page()
    try:
        yield pg
    finally:
        context.close()
        browser.close()


def _installed(monkeypatch, *keys):
    # Stub only the shell-out, so the real helper parses real `helm list -A -o json` output.
    listed = json.dumps([{"name": release, "namespace": namespace, "status": "deployed"}
                         for key, (release, namespace) in hub_server.TEST_TOOLS.items() if key in keys])
    monkeypatch.setattr(hub_server.Helper, "get_command_output",
                        staticmethod(lambda command, *_a, **_k: listed if "helm list" in command else ""))


def _open(page, url):
    # Test Tools render only after both /get_env and /get_test_tools resolve; the loading
    # overlay clears on /get_env, then wait for the network to go quiet for the second fetch.
    page.goto(url)
    page.wait_for_selector(".is_loading", state="hidden")
    page.wait_for_load_state("networkidle")


def test_both_installed_shows_two_cards_with_sibling_urls(monkeypatch, hub_port, page):
    _installed(monkeypatch, "mcp_hub_console", "agent_orchestrator")
    _open(page, f"http://{HUB_HOST}:{hub_port}/")

    tab = page.locator("#tab-tools-button")
    assert tab.is_visible()
    tab.click()
    assert page.locator("#tab-tools").is_visible()
    # Sits between "CLI Commands" and "About".
    labels = [t.strip() for t in page.locator(".tabs .tab-button").all_inner_texts()]
    assert labels == ["GUI Automation", "CLI Commands", "Test Tools", "About"]

    cards = page.locator("#tools-grid .tool-card")
    assert cards.count() == 2
    mcp = page.locator('.tool-card[data-tool="mcp_hub_console"]')
    assert mcp.locator(".tool-url").inner_text() == MCP_URL
    assert mcp.locator("a.primary").get_attribute("href") == MCP_URL
    assert mcp.locator("a.primary").get_attribute("target") == "_blank"
    assert "helm release test-console · ns test-console" in mcp.locator(".tool-meta").inner_text()
    ao = page.locator('.tool-card[data-tool="agent_orchestrator"]')
    assert ao.locator(".tool-url").inner_text() == AO_URL
    assert page.locator(".tools-warning").is_visible()

    # Plain http on a non-localhost host is not a secure origin: no Clipboard API, so the
    # button must say so instead of claiming a copy that never happened.
    mcp.locator("button.copy").click()
    page.wait_for_function(
        "document.querySelector('.tool-card[data-tool=\"mcp_hub_console\"] button.copy').innerText.includes('Copy failed')")


def test_cards_are_wide_enough_for_the_url_on_one_line(monkeypatch, hub_port, page):
    # PCP-28817: at 340px the URL wrapped onto two lines in a narrow card.
    _installed(monkeypatch, "mcp_hub_console", "agent_orchestrator")
    page.set_viewport_size({"width": 1400, "height": 900})
    _open(page, f"http://{HUB_HOST}:{hub_port}/#tab-tools")

    for key in ("mcp_hub_console", "agent_orchestrator"):
        card = page.locator(f'.tool-card[data-tool="{key}"]')
        assert card.bounding_box()["width"] >= 480, key
        url = card.locator(".tool-url")
        line_height = url.evaluate("e => parseFloat(getComputedStyle(e).lineHeight) || 20")
        padding = url.evaluate("e => parseFloat(getComputedStyle(e).paddingTop) + parseFloat(getComputedStyle(e).paddingBottom)")
        assert url.bounding_box()["height"] - padding < 2 * line_height, key


def test_one_installed_shows_only_that_card(monkeypatch, hub_port, page):
    _installed(monkeypatch, "agent_orchestrator")
    _open(page, f"http://{HUB_HOST}:{hub_port}/#tab-tools")

    assert page.locator("#tab-tools-button").is_visible()
    assert page.locator("#tools-grid .tool-card").count() == 1
    assert page.locator('.tool-card[data-tool="agent_orchestrator"] .tool-url').inner_text() == AO_URL


def test_none_installed_hides_the_tab_and_deep_link_falls_back(monkeypatch, hub_port, page):
    _installed(monkeypatch)
    _open(page, f"http://{HUB_HOST}:{hub_port}/#tab-tools")

    assert not page.locator("#tab-tools-button").is_visible()
    assert page.locator("#tools-grid .tool-card").count() == 0
    # A stale #tab-tools link must not leave the user on an empty, unreachable tab.
    assert not page.locator("#tab-tools").is_visible()
    assert page.locator("#tab1").is_visible()

    # Nor may typing the hash afterwards (hashchange) open it.
    page.evaluate("window.location.hash = '#tab-tools'")
    page.wait_for_timeout(200)
    assert not page.locator("#tab-tools").is_visible()
    assert page.locator("#tab1").is_visible()


def test_helm_error_hides_the_tab_without_breaking_the_page(monkeypatch, hub_port, page):
    # Through the real Helper: helm's error text is what the merged-stderr command returns.
    monkeypatch.setattr(hub_server.Helper, "get_command_output",
                        staticmethod(lambda *_a, **_k: "Error: Kubernetes cluster unreachable"))
    # The server must answer 200 itself — a 500 would hide the tab too (the client treats any
    # failure as nothing installed), so the tab state alone cannot prove the server coped.
    with page.expect_response(lambda r: r.url.endswith("/get_test_tools")) as tools_response:
        _open(page, f"http://{HUB_HOST}:{hub_port}/")
    assert tools_response.value.status == 200

    assert not page.locator("#tab-tools-button").is_visible()
    assert page.locator("#tab1").is_visible()


def test_non_automation_host_falls_back_to_cp_dns_domain(monkeypatch, hub_port, page):
    """Local dev server (127.0.0.1): no "automation." prefix, so /get_env's domain is used."""
    _installed(monkeypatch, "mcp_hub_console")
    domain = page.context.request.get(f"http://127.0.0.1:{hub_port}/get_env").json()["TP_AUTO_CP_DNS_DOMAIN"]
    _open(page, f"http://127.0.0.1:{hub_port}/")

    card = page.locator('.tool-card[data-tool="mcp_hub_console"]')
    url = card.locator(".tool-url").inner_text()
    assert url == f"https://test-console.{domain}/"

    # 127.0.0.1 is a secure origin, so here the copy really happens.
    page.context.grant_permissions(["clipboard-read", "clipboard-write"])
    page.locator("#tab-tools-button").click()
    card.locator("button.copy").click()
    page.wait_for_function(
        "document.querySelector('.tool-card[data-tool=\"mcp_hub_console\"] button.copy').innerText.includes('Copied')")
    assert page.evaluate("navigator.clipboard.readText()") == url
