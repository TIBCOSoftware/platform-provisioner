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
# The data plane configuration helpers first wait for the data plane page to render, and they
# must accept every landing markup that goto_dataplane() supports. StubPage cannot evaluate a
# selector list against a DOM, so these tests load each markup into a real Chromium page.
#
# The markup is the rendered DOM, trimmed, of tp-cp-web-server ct-dp-header.component.html
# (a pre-Fresco header with div.domain-data-title up to CP 1.14, a tibco-header from 1.15),
# left-submenu.component.html, and the refreshed data-plane-shell.

import pytest

from page_object.po_bmdp_config import PageObjectBMDPConfiguration
from page_object.po_dp_config import PageObjectDataPlaneConfiguration
from page_object.po_global import PageObjectGlobal
from utils.util import Util

DP = "k8s-auto-dp1"

LEGACY_CONFIG_BUTTON = ('<button type="button" class="pl-tooltip__trigger" onclick="log(\'config\')">'
                        '<div class="header-links_text" id="ct-dp-config-link">Data Plane configuration</div></button>')

LEGACY_LANDING = f"""
<ct-dp-header><div class="header"><div class="domain-data"><div class="domain-data__title-status">
  <div class="domain-data-title">{DP}</div></div></div>
  <div class="left-header-content">{LEGACY_CONFIG_BUTTON}</div></div></ct-dp-header>
"""

LEGACY_CONFIG = f"""
<ct-dp-header><div class="breadcrumb pl-24"><div class="breadcrumb__link">{DP}</div>
  <div class="breadcrumb__link-grey">Data plane Configuration</div></div></ct-dp-header>
<left-submenu><div class="left-sub-menu" id="left-sub-menu"><ul class="menu-items">
  <li class="menu-item-list" id="resources-menu-item"><div><span class="menu-item-text">Resources</span></div></li>
</ul></div></left-submenu>
"""

FRESCO_LANDING = f"""
<ct-dp-header><tibco-header><div class="header-title-readonly-text">{DP}</div>
  {LEGACY_CONFIG_BUTTON}</tibco-header></ct-dp-header>
"""

SHELL_LANDING = f"""
<data-plane-shell><div class="data-plane-shell">
  <ct-dp-header><tibco-header><div class="header-title-readonly-text">{DP}</div></tibco-header></ct-dp-header>
</div></data-plane-shell>
"""

# log is a function declaration: set_content keeps the window, so a top-level const would throw
# on a second load.
EVENTS = """
<div id="events"></div>
<script>
  function log(e) { document.getElementById('events').insertAdjacentHTML('beforeend', `<span class="event">${e}</span>`); }
</script>
"""


@pytest.fixture()
def page(browser):
    context = browser.new_context()
    pg = context.new_page()
    pg.wait_for_timeout = lambda _ms: None
    try:
        yield pg
    finally:
        context.close()


@pytest.fixture(autouse=True)
def quiet_util(monkeypatch):
    def die(message, page=None, filename=""):
        raise SystemExit(message)

    monkeypatch.setattr(Util, "exit_error", staticmethod(die))


def events(page):
    return page.locator("#events .event").all_inner_texts()


@pytest.mark.parametrize("markup, is_shell", [
    (LEGACY_LANDING, False),
    (LEGACY_CONFIG, False),
    (FRESCO_LANDING, False),
    (SHELL_LANDING, True),
], ids=["legacy-landing", "legacy-config", "fresco-landing", "shell"])
def test_detect_accepts_every_supported_data_plane_markup(page, markup, is_shell):
    page.set_content(markup)
    assert PageObjectGlobal(page).detect_dp_shell_ui() is is_shell


def test_detect_still_fails_when_no_data_plane_markup_renders(page):
    page.set_content('<div class="data-plane-container"></div>')
    with pytest.raises(SystemExit, match="did not render"):
        PageObjectGlobal(page).detect_dp_shell_ui()


@pytest.mark.parametrize("po_class", [PageObjectDataPlaneConfiguration, PageObjectBMDPConfiguration],
                         ids=["k8s", "control-tower"])
def test_config_on_the_legacy_landing_clicks_the_header_button(page, po_class):
    page.set_content(LEGACY_LANDING + EVENTS)
    po_class(page).goto_dataplane_config()
    assert events(page) == ["config"]
