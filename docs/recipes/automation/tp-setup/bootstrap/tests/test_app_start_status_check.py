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
# PCP-25468 — the app-start step reported SUCCESS without ever comparing the status it read
# to the status it was waiting for. A Stopped app was logged as a successful start.
#
# ⚠️ THE FIRST FIX FOR THIS WAS WRONG, AND THESE TESTS EXIST IN THIS SHAPE BECAUSE OF IT.
#
# The first attempt compared the status ONCE and failed if it was not "Running". Its tests
# passed, because they stubbed `get_app_status()` to return a FIXED value — so they could not
# model timing at all, and timing was the whole problem:
#
#     ins-syan-a76-lic, on a box where the app GENUINELY came up
#     (pod 2/2 Running, "Runtime started in 5.01316ms" in the app's own log):
#
#         Clicked 'Start' app button
#         Dom is now visible          <- the Stop button, INSTANTLY: it is an immediate UI
#                                        reaction to the click, not evidence of a start
#         Get app status: Stopped     <- read right then, before the app could be up
#
# "Stopped" there is CORRECT, not wrong. A strict single comparison would therefore have
# failed essentially every build — trading a false green for a false red.
#
# So the fix polls, and these tests drive a status SEQUENCE. A test that cannot express
# "Stopped, then Stopped, then Running" cannot tell a slow start from a failed one, which is
# exactly the distinction the code has to make.

from unittest.mock import MagicMock

import pytest

from page_object.po_dp_flogo import PageObjectDataPlaneFlogo
from page_object.po_dp_bwce import PageObjectDataPlaneBWCE
from page_object.po_dp_springboot import PageObjectDataPlaneSpringBoot
from utils.color_logger import ColorLogger
from utils.report import ReportYaml
from utils.util import Util

DP_NAME = "k8s-auto-dp1"
APP_NAME = "rest-flogo-1"

CAPABILITIES = [
    pytest.param(PageObjectDataPlaneFlogo, "flogo_app_start", id="flogo"),
    pytest.param(PageObjectDataPlaneBWCE, "bwce_app_start", id="bwce"),
    pytest.param(PageObjectDataPlaneSpringBoot, "springboot_app_start", id="springboot"),
]


def _wire(monkeypatch, cls, status_sequence):
    """Drive the page object through a start, with `get_app_status()` returning each value of
    `status_sequence` in turn and repeating the last one forever after.

    The app is NOT already running (instance number 0), so Start is clicked; the Stop button
    then DOES appear — the state that fooled the original code — and the status evolves.
    """
    po = object.__new__(cls)
    po.page = MagicMock()
    po.page.wait_for_timeout = MagicMock()        # polls must not actually sleep
    for attr, value in (("capability", "flogo"), ("capability_upper", "BWCE"), ("app_name", APP_NAME)):
        if not hasattr(po, attr):
            setattr(po, attr, value)

    seq = list(status_sequence)
    calls = {"n": 0}

    def _next_status():
        i = min(calls["n"], len(seq) - 1)
        calls["n"] += 1
        return seq[i]

    po.goto_app_detail = MagicMock()
    po.get_app_instance_number = MagicMock(return_value=0)
    po.get_app_status = MagicMock(side_effect=lambda: _next_status())
    po.is_app_running = MagicMock(return_value=False)
    po.selector_header_app_action_btn = MagicMock(return_value="#action-btn")
    po.selector_header_app_name = MagicMock(return_value="#app-name")

    monkeypatch.setattr(Util, "check_dom_visibility", staticmethod(lambda *a, **k: True), raising=False)

    seen = {"success": [], "warning": [], "recorded": []}
    monkeypatch.setattr(ColorLogger, "success", staticmethod(lambda m: seen["success"].append(m)), raising=False)
    monkeypatch.setattr(ColorLogger, "info", staticmethod(lambda m: None), raising=False)
    monkeypatch.setattr(ColorLogger, "warning", staticmethod(lambda m: seen["warning"].append(m)), raising=False)
    monkeypatch.setattr(Util, "warning_screenshot",
                        staticmethod(lambda m, page=None, filename="": seen["warning"].append(m)), raising=False)
    monkeypatch.setattr(ReportYaml, "get_capability_app_info", staticmethod(lambda *a, **k: ""), raising=False)
    monkeypatch.setattr(ReportYaml, "set_capability_app_info",
                        staticmethod(lambda dp, cap, app, key, val: seen["recorded"].append((key, val))),
                        raising=False)
    return po, seen, calls


@pytest.mark.parametrize("cls,method", CAPABILITIES)
def test_an_app_that_turns_Running_after_a_few_polls_SUCCEEDS(monkeypatch, cls, method):
    """THE case the single-read fix got wrong, and the reason this file drives a sequence.

    This is what a HEALTHY start looks like from the UI: Stopped at first, because the Stop
    button appears the instant Start is clicked, and Running a little later. Measured on
    a76-lic. A check that fails here fails every real build.
    """
    po, seen, calls = _wire(monkeypatch, cls, ["Stopped", "Stopped", "Running"])

    getattr(po, method)(DP_NAME, APP_NAME)

    assert seen["success"], (
        "an app that reaches Running after a few polls is a SUCCESSFUL start; "
        "failing it would fail every healthy build (polls made: %d)" % calls["n"]
    )
    assert seen["warning"] == [], "a healthy, if slow, start must not warn; got %r" % (seen["warning"],)
    assert calls["n"] >= 3, "the status must be POLLED, not read once; got %d read(s)" % calls["n"]
    status = [v for k, v in seen["recorded"] if k == "status"]
    assert status == ["Running"], "the report must record the status it ended on; got %r" % (status,)


@pytest.mark.parametrize("cls,method", CAPABILITIES)
def test_an_app_that_never_turns_Running_FAILS_at_the_bound(monkeypatch, cls, method):
    """The real defect: an app that never starts. It must fail, and say so naming both the
    status that was wanted and the one actually seen — "it is Stopped" alone does not say what
    the step was trying to achieve."""
    po, seen, _ = _wire(monkeypatch, cls, ["Stopped"])

    getattr(po, method)(DP_NAME, APP_NAME)

    assert seen["success"] == [], (
        "an app stuck at Stopped must NOT be reported as a successful start; got %r" % (seen["success"],)
    )
    assert seen["warning"], "a never-starting app must be reported, not passed over in silence"
    joined = " ".join(seen["warning"])
    assert "Stopped" in joined, "the failure must name the ACTUAL status; got %r" % (joined,)
    assert "Running" in joined, "the failure must name the WANTED status too; got %r" % (joined,)


@pytest.mark.parametrize("cls,method", CAPABILITIES)
def test_a_lowercase_running_is_still_Running(monkeypatch, cls, method):
    """Case and padding must not fail a build.

    `get_app_status()` already strips a `Status:` prefix and surrounding whitespace, but it does
    NOT casefold. This check guards against "the app did not start" — not against the UI one
    day rendering the word differently.
    """
    po, seen, _ = _wire(monkeypatch, cls, ["  running  "])

    getattr(po, method)(DP_NAME, APP_NAME)

    assert seen["success"], "a lowercase/padded 'running' must still count as Running"
    assert seen["warning"] == [], "and must not warn; got %r" % (seen["warning"],)


@pytest.mark.parametrize("cls,method", CAPABILITIES)
def test_the_report_records_the_ACTUAL_status_even_on_failure(monkeypatch, cls, method):
    """The run report must stay truthful when the step fails. Recording nothing would be its
    own problem: a later reader could not tell "the step did not run" from "the step ran and
    the app never started"."""
    po, seen, _ = _wire(monkeypatch, cls, ["Stopped"])

    getattr(po, method)(DP_NAME, APP_NAME)

    status = [v for k, v in seen["recorded"] if k == "status"]
    assert status == ["Stopped"], (
        "the report must record the observed status even when the start failed; got %r" % (status,)
    )
