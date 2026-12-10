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
# PCP-29359: deploy-mcp-hub failed on GCP k3s because a page load was aborted with
# net::ERR_NETWORK_CHANGED (Chromium on the k3s host network sees each new pod's veth link and
# aborts in-flight requests). Page.goto threw straight into the case's "Unhandled error", and a
# white page left by a lost MFE chunk ended in "dp-detail-root did not load".
#
# What these tests pin:
#   - a goto / reload aborted by ERR_NETWORK_CHANGED is retried and succeeds on the retry
#   - any OTHER navigation error still raises at once (no retry that masks real failures)
#   - a network change that keeps happening still fails after the bounded attempts
#   - a page whose root element never shows is reloaded ONCE, then the caller's error still fires
#   - the login and gateway-detail navigations go through the retrying helpers

from unittest.mock import MagicMock

import pytest
from playwright.sync_api import Error as PlaywrightError

from page_object.po_auth import PageObjectAuth
from page_object.po_mcp_hub import PageObjectMcpHub
from utils.util import Util

NETWORK_CHANGED = PlaywrightError(
    "Page.goto: net::ERR_NETWORK_CHANGED at https://cp-sub1.cp1-my.localhost.dataplanes.pro/cp/login")
CONNECTION_REFUSED = PlaywrightError(
    "Page.goto: net::ERR_CONNECTION_REFUSED at https://cp-sub1.cp1-my.localhost.dataplanes.pro/cp/login")
URL = "https://cp-sub1.example.com/cp/mcphub/gateways/gw-1"


class ExitError(Exception):
    pass


@pytest.fixture
def exit_error(monkeypatch):
    def _raise(message, page=None, filename=""):
        raise ExitError(message)

    monkeypatch.setattr(Util, "exit_error", staticmethod(_raise))


def _visibility_sequence(monkeypatch, results):
    """Make Util.check_dom_visibility answer `results` in order; returns the recorded locators."""
    answers = iter(results)
    seen = []

    def fake(page, locator, interval=10, max_wait=180, is_refresh=False):
        seen.append(locator)
        return next(answers)

    monkeypatch.setattr(Util, "check_dom_visibility", staticmethod(fake))
    return seen


# --------------------------------------------------------------------------- goto / reload


def test_goto_retries_network_changed_and_succeeds():
    page = MagicMock()
    response = object()
    page.goto.side_effect = [NETWORK_CHANGED, response]

    assert Util.goto_with_retry(page, URL, wait_until="domcontentloaded") is response
    assert page.goto.call_count == 2
    page.goto.assert_called_with(URL, wait_until="domcontentloaded")
    page.wait_for_timeout.assert_called_once_with(2000)


def test_goto_does_not_retry_other_errors():
    page = MagicMock()
    page.goto.side_effect = CONNECTION_REFUSED

    with pytest.raises(PlaywrightError, match="ERR_CONNECTION_REFUSED"):
        Util.goto_with_retry(page, URL)
    assert page.goto.call_count == 1
    page.wait_for_timeout.assert_not_called()


def test_goto_gives_up_after_bounded_attempts():
    page = MagicMock()
    page.goto.side_effect = NETWORK_CHANGED

    with pytest.raises(PlaywrightError, match="ERR_NETWORK_CHANGED"):
        Util.goto_with_retry(page, URL, max_attempts=3, backoff_ms=100)
    assert page.goto.call_count == 3
    # back-off grows per attempt; no sleep after the last one
    assert [c.args[0] for c in page.wait_for_timeout.call_args_list] == [100, 200]


def test_reload_retries_network_changed_and_succeeds():
    page = MagicMock()
    page.reload.side_effect = [PlaywrightError("Page.reload: net::ERR_NETWORK_CHANGED"), None]

    Util.reload_with_retry(page, wait_until="domcontentloaded")
    assert page.reload.call_count == 2
    page.reload.assert_called_with(wait_until="domcontentloaded")


# --------------------------------------------------------------------------- reload once


def test_visible_element_needs_no_reload(monkeypatch):
    page = MagicMock()
    _visibility_sequence(monkeypatch, [True])

    assert Util.check_dom_visibility_or_reload(page, lambda: "root", 3, 30) is True
    page.reload.assert_not_called()


def test_missing_element_reloads_once_and_requeries(monkeypatch):
    page = MagicMock()
    seen = _visibility_sequence(monkeypatch, [False, True])
    factory = MagicMock(side_effect=["root-before", "root-after"])

    assert Util.check_dom_visibility_or_reload(page, factory, 3, 30) is True
    page.reload.assert_called_once_with(wait_until="domcontentloaded")
    # the locator is re-queried after the reload, never reused
    assert seen == ["root-before", "root-after"]


def test_missing_element_after_reload_is_still_false(monkeypatch):
    page = MagicMock()
    _visibility_sequence(monkeypatch, [False, False])

    assert Util.check_dom_visibility_or_reload(page, lambda: "root", 3, 30) is False
    page.reload.assert_called_once()


# --------------------------------------------------------------------------- call sites


def _mcp_po():
    po = PageObjectMcpHub.__new__(PageObjectMcpHub)
    po.page = MagicMock()
    po.gateway_id = "gw-1"
    po._gateways_api_url = None
    return po


def test_goto_gateway_survives_network_change_and_white_page(monkeypatch, exit_error):
    """The ins-owen-mcp-289 sequence: the goto is aborted, then the page renders white once."""
    po = _mcp_po()
    po.page.goto.side_effect = [NETWORK_CHANGED, None]
    _visibility_sequence(monkeypatch, [False, True])

    po.goto_gateway("gw-1", tab="servers")

    assert po.page.goto.call_count == 2
    assert po.page.goto.call_args.args[0].endswith("/cp/mcphub/gateways/gw-1/servers")
    po.page.reload.assert_called_once()
    po.page.get_by_test_id.assert_any_call("dp-detail-root")


def test_goto_gateway_still_fails_when_page_never_renders(monkeypatch, exit_error):
    po = _mcp_po()
    _visibility_sequence(monkeypatch, [False, False])

    with pytest.raises(ExitError, match="dp-detail-root"):
        po.goto_gateway("gw-1")
    po.page.reload.assert_called_once()


def test_goto_mcp_hub_reloads_once_before_failing(monkeypatch, exit_error):
    po = _mcp_po()
    _visibility_sequence(monkeypatch, [False, True])

    po.goto_mcp_hub()

    po.page.reload.assert_called_once()
    po.page.get_by_test_id.assert_any_call("dashboard-root")


def test_login_retries_network_changed_goto(monkeypatch):
    po = PageObjectAuth.__new__(PageObjectAuth)
    po.page = MagicMock()
    po.page.goto.side_effect = [NETWORK_CHANGED, None]
    # stop right after the navigation: login page "not visible" -> login returns False
    _visibility_sequence(monkeypatch, [False])

    assert po.login() is False
    assert po.page.goto.call_count == 2
