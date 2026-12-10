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
# Tests for Util.click_button_until_enabled — PCP-25435.
#
# The prior implementation called page.wait_for_function("(button) => !button.disabled",
# arg=button_selector.element_handle()), which compiles and runs a STRING as JavaScript
# in the page context. On a CP whose CSP has no 'unsafe-eval', Chromium raises
# EvalError: Refused to evaluate a string as JavaScript because 'unsafe-eval' is not an
# allowed source of script — unconditionally, regardless of the predicate's outcome or
# how many retries are attempted. No CP with that CSP could ever get past this call
# (observed: ins-syan-a73-mustck, MCP Hub 1.22.0-alpha.73, 4 identical failures).
#
# RED-FIRST: every test below FAILS against the unmodified implementation — it calls
# page.wait_for_function, which is wired here to raise the simulated CSP EvalError,
# exactly as the real CP does. They PASS once click_button_until_enabled is rewritten
# to poll is_enabled() instead, exactly as this fix does.

import inspect
from unittest.mock import MagicMock

from utils.util import Util


class _CspEvalError(Exception):
    """Stands in for Chromium's real EvalError under a CSP without 'unsafe-eval'."""


def _page_and_button(is_enabled_results=True):
    """A page whose wait_for_function behaves like a real CSP-strict CP (it can never
    succeed), plus a button whose is_enabled() is driven by `is_enabled_results` (a
    value or a side_effect list/exception)."""
    page = MagicMock()
    page.wait_for_function.side_effect = _CspEvalError(
        "Refused to evaluate a string as JavaScript because 'unsafe-eval' is not an "
        "allowed source of script in the following Content Security Policy directive"
    )
    button = MagicMock()
    if isinstance(is_enabled_results, (list, tuple)) or callable(is_enabled_results) or isinstance(is_enabled_results, BaseException):
        button.is_enabled.side_effect = is_enabled_results
    else:
        button.is_enabled.return_value = is_enabled_results
    return page, button


class TestSignature:
    def test_is_a_staticmethod_with_the_agreed_defaults(self):
        assert isinstance(inspect.getattr_static(Util, "click_button_until_enabled"), staticmethod)
        params = inspect.signature(Util.click_button_until_enabled).parameters
        assert list(params) == ["page", "button_selector", "interval", "max_wait"]
        assert params["interval"].default == 1
        assert params["max_wait"].default == 30


class TestCspSafety:
    def test_never_calls_wait_for_function(self):
        """The core regression test: fails against the unmodified code (it calls
        wait_for_function, which raises the simulated CSP EvalError here); passes once
        the predicate is rewritten to poll is_enabled() instead."""
        page, button = _page_and_button(is_enabled_results=True)

        Util.click_button_until_enabled(page, button)

        page.wait_for_function.assert_not_called()
        button.click.assert_called_once()

    def test_never_calls_element_handle(self):
        """The old arg=button_selector.element_handle() is also gone — that call
        returned None whenever the locator resolved to nothing (PCP-21143/PCP-22575),
        burning the full timeout on a null arg. The replacement needs no element handle."""
        page, button = _page_and_button(is_enabled_results=True)

        Util.click_button_until_enabled(page, button)

        button.element_handle.assert_not_called()


class TestImmediateFirstRead:
    def test_clicks_without_sleeping_when_already_enabled(self):
        # Most buttons this is called on are already enabled (e.g. the Fresco wizard's
        # forward button is never disabled — it validates on click instead), so unlike
        # check_dom_enabled's async-field caller, no leading blind wait should be paid.
        page, button = _page_and_button(is_enabled_results=True)

        Util.click_button_until_enabled(page, button)

        button.is_enabled.assert_called_once()
        page.wait_for_timeout.assert_not_called()
        button.click.assert_called_once()

    def test_waits_for_visible_before_checking_enabled(self):
        page, button = _page_and_button(is_enabled_results=True)

        Util.click_button_until_enabled(page, button)

        button.wait_for.assert_called_once_with(state="visible")


class TestPolling:
    def test_clicks_once_the_button_becomes_enabled(self):
        page, button = _page_and_button(is_enabled_results=[False, False, True])

        Util.click_button_until_enabled(page, button, interval=1, max_wait=6)

        assert button.is_enabled.call_count == 3
        assert page.wait_for_timeout.call_count == 2  # one sleep between each retry
        button.click.assert_called_once()

    def test_falls_through_to_click_after_exhausting_the_poll(self):
        """If the button never reports enabled, the poll gives up but still calls
        click() — Playwright's own actionability wait on click() is the final,
        authoritative check and raises its native TimeoutError exactly as a bare
        click() would, so this helper introduces no new exception type."""
        page, button = _page_and_button(is_enabled_results=False)

        Util.click_button_until_enabled(page, button, interval=1, max_wait=3)

        assert button.is_enabled.call_count == 3         # max_wait // interval
        assert page.wait_for_timeout.call_count == 2      # no sleep after the final read
        button.click.assert_called_once()

    def test_swallows_is_enabled_errors_and_keeps_polling(self):
        # A locator that resolves to no element (transient re-render) makes is_enabled()
        # raise; polling must continue instead of propagating, matching check_dom_enabled's
        # sibling contract for the same underlying Playwright failure mode.
        page, button = _page_and_button(is_enabled_results=[Exception("not resolvable yet"), True])

        Util.click_button_until_enabled(page, button, interval=1, max_wait=6)

        assert button.is_enabled.call_count == 2
        button.click.assert_called_once()


class TestBoundedPerTickTimeout:
    """RED-FIRST, follow-up fix — PCP-25435.

    is_enabled() was being called with no `timeout=`, so it falls back to
    Playwright's own default actionability timeout (30000ms). When the locator
    doesn't resolve on a given attempt, Playwright itself blocks for the full
    default before raising — turning a nominal interval=1s tick into ~31s.

    Observed live on ins-syan-a73-mustck: the install-next button never became
    enabled, and the real Playwright error was literally
    `Locator.is_enabled: Timeout 30000ms exceeded` — i.e. is_enabled() was
    blocking on ITS OWN unbounded default, independent of this helper's
    `interval`/`max_wait` bookkeeping. 108 attempts over ~56 minutes matches
    attempts * (~30s default + 1s sleep), not attempts * (interval + sleep).

    These tests fail against the unmodified implementation (is_enabled() called
    with no timeout kwarg) and pass once every call carries an explicit timeout
    bounded by the poll interval.
    """

    def test_passes_an_explicit_short_timeout_to_is_enabled(self):
        page, button = _page_and_button(is_enabled_results=[False, False, True])

        Util.click_button_until_enabled(page, button, interval=1, max_wait=6)

        assert button.is_enabled.call_count == 3
        for call in button.is_enabled.call_args_list:
            assert "timeout" in call.kwargs, (
                "is_enabled() must be called with an explicit timeout= — without it, "
                "Playwright falls back to its own 30s default actionability wait on any "
                "attempt that fails to resolve, independent of this helper's interval"
            )
            timeout_ms = call.kwargs["timeout"]
            assert 0 < timeout_ms <= 1000, (
                f"is_enabled(timeout={timeout_ms}) exceeds the interval=1s poll tick; "
                "a long/implicit timeout lets a single unresolved attempt dominate the "
                "whole max_wait budget"
            )

    def test_bounds_the_cost_of_an_unresolvable_locator(self):
        # Every attempt raises (the real a73-mustck symptom: the button's locator
        # never resolves to an enabled element). Each is_enabled() call must still
        # carry the same short explicit timeout, not Playwright's unbounded default.
        page, button = _page_and_button(is_enabled_results=Exception("not resolvable yet"))

        Util.click_button_until_enabled(page, button, interval=1, max_wait=3)

        assert button.is_enabled.call_count == 3
        for call in button.is_enabled.call_args_list:
            assert call.kwargs.get("timeout") == 1000

    def test_timeout_scales_with_a_longer_interval(self):
        # A caller-chosen interval of 5s should bound is_enabled() at 5000ms, not
        # silently reuse a hardcoded 1000ms default.
        page, button = _page_and_button(is_enabled_results=[False, True])

        Util.click_button_until_enabled(page, button, interval=5, max_wait=10)

        for call in button.is_enabled.call_args_list:
            assert call.kwargs.get("timeout") == 5000
