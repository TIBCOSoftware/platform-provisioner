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
# k8s_create_bmdp aborts when the Control Tower 'Start' button is disabled and must say WHY, using
# the tooltip next to the button (PCP-28817). On CP 1.23 the tooltip's id is rendered as the literal
# "control-tower+'-dp-register-button-tooltip'" (a template concatenation typo), and the tooltip is
# hidden until hover, so the old lookup - by the intended id, behind is_visible() - always reported
# "unknown prerequisite". CP_1_23 below is the rendered DOM captured from ins-owen-mcp-280
# (platform-base 1.23.0-alpha.107), with the Angular _ngcontent attributes trimmed.

import pytest

from page_object import po_dataplane
from page_object.po_dataplane import PageObjectDataPlane

HAWK = "HAWK chart is required for control tower data plane registration."
# Hidden like the real pl-tooltip until hover.
STYLE = "<style>.pl-tooltip__content { display: none; }</style>"


def card(tooltip_id):
    return f"""{STYLE}
<div class="pl-tooltip pl-tooltip--hover"><div class="pl-tooltip__trigger" aria-label="tooltip icon"
  aria-describedby="control-tower-dp-register-button-tooltip"><button class="pl-button pl-button--primary pcp-disabled"
  id="select-control-tower-dp-button"> Start </button></div><div role="tooltip" class="pl-tooltip__content"
  id="{tooltip_id}" aria-hidden="false"><span>{HAWK}</span></div><!----></div>
"""


CP_1_23 = card("control-tower+'-dp-register-button-tooltip'")
# The id the trigger's aria-describedby names, as a Control Plane without the typo renders it.
INTENDED_ID = card("control-tower-dp-register-button-tooltip")
NO_TOOLTIP = f"{STYLE}<button class='pl-button pcp-disabled' id='select-control-tower-dp-button'>Start</button>"


@pytest.fixture()
def page(browser):
    context = browser.new_context()
    pg = context.new_page()
    pg.set_default_timeout(3000)
    try:
        yield pg
    finally:
        context.close()


@pytest.mark.parametrize("markup", [CP_1_23, INTENDED_ID], ids=["cp-1.23-literal-id", "intended-id"])
def test_hint_is_the_hidden_tooltip_text(page, markup):
    page.set_content(markup)
    # Precondition the fix depends on: the reason is in the DOM but not visible without hover.
    assert not page.locator('[role="tooltip"]').is_visible()
    assert PageObjectDataPlane(page)._bmdp_start_disabled_hint() == HAWK


def test_create_bmdp_aborts_with_the_tooltip_reason(page, monkeypatch):
    # The whole disabled-Start branch of k8s_create_bmdp on the CP 1.23 register page: no data
    # plane card yet, "Register a Data Plane" reveals the Control Tower card with Start disabled.
    def die(message, page=None, filename=""):
        raise SystemExit(message)

    monkeypatch.setattr(po_dataplane.Util, "exit_error", staticmethod(die))
    monkeypatch.setattr(po_dataplane.ReportYaml, "is_dataplane_created", staticmethod(lambda dp_name: False))
    page.wait_for_timeout = lambda _ms: None
    page.set_content(
        "<button id='register-dp-button' onclick=\"document.getElementById('register').innerHTML = "
        "document.getElementById('ct-card').innerHTML\">Register a Data Plane</button>"
        f"<div id='register'></div><template id='ct-card'>{CP_1_23}</template>")

    with pytest.raises(SystemExit) as exited:
        PageObjectDataPlane(page).k8s_create_bmdp("k8s-auto-bmdp1")
    # Before the fix this read "Control Tower DP 'Start' button is disabled: unknown prerequisite".
    assert str(exited.value) == f"Control Tower DP 'Start' button is disabled: {HAWK}"


def test_hint_without_tooltip_is_unknown(page):
    page.set_content(NO_TOOLTIP)
    assert PageObjectDataPlane(page)._bmdp_start_disabled_hint() == "unknown prerequisite"
