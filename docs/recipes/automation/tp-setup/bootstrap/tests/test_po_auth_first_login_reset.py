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
# PCP-28572 — PageObjectAuth.reset_password_on_first_login() on the cp-sub1 first login.
#
# cp-sub1 is created through the API with an initial password, so its first browser login
# is sent to the admin host's forced "Reset Password" page. In the failing run:
#   * create-oauth-token: after "Sign in" the browser sat on chrome-error://chromewebdata/
#     (the redirect failed). The poll never left that page, returned False, and the caller
#     reported "User cp-sub1@tibco.com is not login."; only a later reload showed the reset page.
#   * deploy-mcp-hub: the reset form was in the DOM but not usable yet, and the bare
#     page.fill("#passwordInput") timed out after 30 s with no hint of why.

from unittest.mock import MagicMock, patch

import pytest

from page_object.po_auth import PageObjectAuth


class _Page:
    """Minimal page: a scripted URL sequence, and the reset form appearing after a reload."""

    def __init__(self, urls, form_after_reload=True):
        self._urls = list(urls)
        self.url = self._urls.pop(0)
        self.form_present = False
        self.form_after_reload = form_after_reload
        self.reloads = 0
        self.filled = []

    def wait_for_timeout(self, _ms):
        if self._urls and not self.url.startswith("chrome-error://"):
            self.url = self._urls.pop(0)

    def reload(self):
        self.reloads += 1
        if self._urls:
            self.url = self._urls.pop(0)
        if self.form_after_reload and "/forgot-password/reset" in self.url:
            self.form_present = True

    def wait_for_load_state(self):
        pass

    def query_selector(self, selector):
        if self.form_present and selector in ("#passwordInput", "#confirmPasswordInput"):
            return object()
        return None

    def fill(self, selector, value):
        self.filled.append((selector, value))

    def locator(self, *args, **kwargs):
        return MagicMock()

    def wait_for_selector(self, *args, **kwargs):
        pass


RESET_URL = "https://admin.cp1-my.localhost.dataplanes.pro/admin/forgot-password/reset/abc%7CY3Atc3ViMUB0aWJjby5jb20%7CQ1A"


def _po(page):
    return PageObjectAuth(page)


def test_browser_error_page_is_reloaded_and_the_reset_is_done():
    """THE PCP-28572 regression: a redirect that leaves Chromium on chrome-error:// is reloaded,
    which reaches the reset page, and the reset is performed (before: polled ~40 s, returned
    False, no reset)."""
    page = _Page(["chrome-error://chromewebdata/", RESET_URL])
    with patch("page_object.po_auth.Util.check_dom_visibility", return_value=True), \
         patch("page_object.po_auth.Util.click_button_until_enabled"):
        assert _po(page).reset_password_on_first_login(page, "Tibco@123", label="cp-sub1") is True
    assert page.reloads == 1
    assert ("#passwordInput", "Tibco@123") in page.filled
    assert ("#confirmPasswordInput", "Tibco@123") in page.filled


def test_reload_failure_on_the_error_page_does_not_raise():
    page = _Page(["chrome-error://chromewebdata/", RESET_URL])
    calls = {"n": 0}

    def flaky_reload():
        calls["n"] += 1
        if calls["n"] == 1:
            raise Exception("net::ERR_CONNECTION_REFUSED")
        _Page.reload(page)

    page.reload = flaky_reload
    with patch("page_object.po_auth.Util.check_dom_visibility", return_value=True), \
         patch("page_object.po_auth.Util.click_button_until_enabled"):
        assert _po(page).reset_password_on_first_login(page, "Tibco@123") is True
    assert calls["n"] == 2


def test_persistent_error_page_is_reloaded_a_bounded_number_of_times():
    """A host that stays unreachable must not be reloaded on every poll (each reload can take
    up to a minute); after 3 reloads the poll ends as "no reset" like before."""
    page = _Page(["chrome-error://chromewebdata/"])
    assert _po(page).reset_password_on_first_login(page, "Tibco@123") is False
    assert page.reloads == 3
    assert page.filled == []


def test_reset_form_not_visible_raises_a_named_error_instead_of_a_fill_timeout():
    """THE PCP-28572 regression (deploy-mcp-hub): the form is found but never becomes visible;
    a plain exception with a clear message + screenshot is raised and fill() is never called.
    It must not be SystemExit: probe callers (is_admin_user_exist, is_host_prefix_exist) turn
    an Exception into False, as they did with the old fill timeout."""
    page = _Page([RESET_URL])
    with patch("page_object.po_auth.Util.check_dom_visibility", return_value=False), \
         patch("page_object.po_auth.Util.warning_screenshot") as screenshot:
        with pytest.raises(Exception, match="Reset Password") as raised:
            _po(page).reset_password_on_first_login(page, "Tibco@123", label="cp-sub1")
    assert not isinstance(raised.value, SystemExit)
    screenshot.assert_called_once()
    assert page.filled == []


def test_admin_probe_still_returns_false_when_the_reset_form_never_shows():
    po = _po(MagicMock())
    with patch.object(PageObjectAuth, "login_admin_user",
                      side_effect=Exception("The first-login 'Reset Password' form for admin did not become visible.")):
        assert po.is_admin_user_exist() is False


def test_reset_form_is_waited_for_before_it_is_filled():
    page = _Page([RESET_URL])
    order = []

    def visible(_page, _locator, *args, **kwargs):
        order.append("wait")
        return True

    real_fill = page.fill
    page.fill = lambda s, v: (order.append("fill"), real_fill(s, v))
    with patch("page_object.po_auth.Util.check_dom_visibility", side_effect=visible), \
         patch("page_object.po_auth.Util.click_button_until_enabled"):
        assert _po(page).reset_password_on_first_login(page, "Tibco@123") is True
    assert order[0] == "wait" and "fill" in order


def test_already_active_account_returns_false_without_reload():
    page = _Page(["https://cp-sub1.cp1-my.localhost.dataplanes.pro/cp/app/home"])
    assert _po(page).reset_password_on_first_login(page, "Tibco@123") is False
    assert page.reloads == 0
    assert page.filled == []
