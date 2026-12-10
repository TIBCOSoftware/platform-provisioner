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
# The data plane pages exist in two builds that the Hub must drive with the same calls:
#
#   * the master build: a "Data Plane configuration" header button, the `left-submenu` menu
#     (`#left-sub-menu .menu-item-text`), Pulse modals and a native apps table;
#   * the refreshed build: `data-plane-shell` with a `nav.cp-sidebar#left-sub-menu` rail whose
#     groups open through a caret (`aria-expanded`), Fresco/PrimeNG modal fields and the apps
#     list in `tibco-table`.
#
# Every test states the DOM of one build and asserts which controls the page object drove.

import pytest

from page_object.po_bmdp_config import CT_RAIL_PATHS, PageObjectBMDPConfiguration
from page_object.po_dataplane import PageObjectDataPlane
from page_object.po_dp_bwce import PageObjectDataPlaneBWCE
from page_object.po_dp_config import (DP_RAIL_OBSERVABILITY_CHILDREN, DP_RAIL_PATHS,
                                      PageObjectDataPlaneConfiguration)
from page_object.po_dp_flogo import PageObjectDataPlaneFlogo
from page_object.po_dp_springboot import PageObjectDataPlaneSpringBoot
from page_object.po_global import PageObjectGlobal
from tests.stub_page import StubPage, StubTimeout
from utils.report import ReportYaml
from utils.util import Util

RAIL = "nav.cp-sidebar#left-sub-menu"
SHELL = "data-plane-shell"
DP = "k8s-auto-dp1"
APP = "rest-app"


def caret(item_id):
    return f"{RAIL} li#{item_id} > div.menu-item-row > button.menu-item-caret"


def label(item_id):
    return f"{RAIL} li#{item_id} > div.menu-item-row > button.menu-item-label"


def shell_page():
    """The refreshed build: everything renders, including the shell and its rail."""
    return StubPage()


def master_page():
    """The master build: no data-plane-shell and no cp-sidebar rail."""
    return StubPage().hide(SHELL).hide("nav.cp-sidebar")


def rail_clicks(page):
    return [c.split("|")[0] for c in page.clicks if c.startswith(RAIL)]


@pytest.fixture(autouse=True)
def quiet_util(monkeypatch):
    def die(message, page=None, filename=""):
        raise SystemExit(message)

    monkeypatch.setattr(Util, "exit_error", staticmethod(die))
    monkeypatch.setattr(Util, "screenshot_page", staticmethod(lambda *a, **k: None))
    monkeypatch.setattr(Util, "warning_screenshot", staticmethod(lambda *a, **k: None))
    monkeypatch.setattr(Util, "refresh_page", staticmethod(lambda page: page.reload()))


@pytest.fixture(autouse=True)
def no_report_yaml(monkeypatch):
    for name in ("set_capability", "set_capability_info", "set_capability_app",
                 "set_capability_app_info", "remove_capability_app", "set_dataplane_info"):
        monkeypatch.setattr(ReportYaml, name, staticmethod(lambda *a, **k: None))
    monkeypatch.setattr(ReportYaml, "get_dataplane_info", staticmethod(lambda *a, **k: "false"))
    monkeypatch.setattr(ReportYaml, "get_capability_info", staticmethod(lambda *a, **k: None))
    monkeypatch.setattr(ReportYaml, "is_app_created", staticmethod(lambda *a, **k: False))


def test_detect_reads_the_shell_on_the_refreshed_build():
    po = PageObjectGlobal(shell_page())
    assert po.is_dp_shell is False
    assert po.detect_dp_shell_ui() is True
    assert po.is_dp_shell is True


def test_detect_reads_master_when_the_shell_is_absent():
    po = PageObjectGlobal(master_page())
    assert po.detect_dp_shell_ui() is False
    assert po.is_dp_shell is False


def test_detect_fails_loudly_when_no_page_ever_renders():
    page = StubPage().hide_all_but("nothing-renders")
    with pytest.raises(SystemExit):
        PageObjectGlobal(page).detect_dp_shell_ui()


def test_rail_opens_only_the_collapsed_groups_and_clicks_the_leaf():
    page = shell_page()
    page.set_attribute(caret("configuration-menu-item"), "aria-expanded", "true")
    page.set_attribute(caret("resources-menu-item"), "aria-expanded", "false")

    PageObjectGlobal(page).goto_dp_rail_item("configuration-menu-item", "resources-menu-item",
                                             "resources-item-instances")

    assert rail_clicks(page) == [caret("resources-menu-item"), label("resources-item-instances")]
    waits = [w[0] for w in page.waits]
    assert f"{RAIL} ul#resources-menu-item-children" in waits
    assert f'{label("resources-item-instances")}[aria-current="page"]' in waits


def test_rail_reads_item_state_only_after_the_data_plane_loaded():
    page = shell_page().hide(f"{SHELL} > div.data-plane-shell > ct-dp-header")
    with pytest.raises(SystemExit, match="data plane header never loaded"):
        PageObjectGlobal(page).goto_dp_rail_item("configuration-menu-item", "activation-menu-link")
    assert page.waits == []
    assert rail_clicks(page) == []


def test_rail_names_an_item_the_menu_leaves_out():
    page = shell_page().hide(label("messaging-item"))
    with pytest.raises(SystemExit, match="'messaging-item' is not in the menu"):
        PageObjectGlobal(page).goto_dp_rail_item("products-menu-item", "messaging-item")
    assert not page.clicked(label("messaging-item"))


def test_rail_names_a_group_blocked_by_permission_without_waiting_for_its_caret():
    reason = "You do not have permission to access this data plane"
    page = shell_page().hide(caret("observability-menu-item"))
    page.set_attribute(label("observability-menu-item"), "aria-disabled", "true")
    page.texts[f"{RAIL} li#observability-menu-item > span.permission-reason#observability-menu-item-tooltip"] = reason

    with pytest.raises(SystemExit, match=f"'observability-menu-item' is blocked for this user: {reason}"):
        PageObjectGlobal(page).goto_dp_rail_item("configuration-menu-item", "observability-menu-item",
                                                 "observability-item-configuration")
    assert caret("observability-menu-item") not in [w[0] for w in page.waits]
    assert not page.clicked(caret("observability-menu-item"))


def test_rail_names_a_blocked_leaf_instead_of_clicking_it():
    page = shell_page()
    page.set_attribute(label("activation-menu-link"), "aria-disabled", "true")
    with pytest.raises(SystemExit, match="'activation-menu-link' is blocked"):
        PageObjectGlobal(page).goto_dp_rail_item("configuration-menu-item", "activation-menu-link")
    assert not page.clicked(label("activation-menu-link"))


# The trails below are copied from the product menu model, kubernetesDpConfigMenu and
# controlTowerDpConfigMenu in cp/web-ui/src/app/cp-common/models/dp-config-menu.ts of
# tp-cp-web-server. A rail id the Hub gets wrong passes every other test here, because the stub
# renders any id; only this copy of the model catches it.
K8S_MODEL_TRAILS = {
    ("Activation", ""): ("configuration-menu-item", "activation-menu-link"),
    ("Observability", ""): ("configuration-menu-item", "observability-menu-item", "observability-item-configuration"),
    ("Observability", "Logs"): ("configuration-menu-item", "observability-menu-item", "observability-item-logs"),
    ("Observability", "Metrics"): ("configuration-menu-item", "observability-menu-item", "observability-item-metrics"),
    ("Observability", "Traces"): ("configuration-menu-item", "observability-menu-item", "observability-item-traces"),
    ("Resources", ""): ("configuration-menu-item", "resources-menu-item", "resources-item-instances"),
}
CT_MODEL_TRAILS = {
    "Agents": ("products-menu-item", "tea-agents-menu-item"),
    "Domains": ("products-menu-item", "domains-menu-item"),
    "Messaging": ("products-menu-item", "messaging-item"),
    "Observability": ("configuration-menu-item", "observability-item", "observability-item-configuration"),
}


def trail_clicks(trail):
    *groups, leaf = trail
    return [caret(g) for g in groups] + [label(leaf)]


def test_every_k8s_rail_label_is_pinned_to_the_model():
    assert {k for k in K8S_MODEL_TRAILS if not k[1]} == {(k, "") for k in DP_RAIL_PATHS}
    assert {k for k in K8S_MODEL_TRAILS if k[1]} == {("Observability", c) for c in DP_RAIL_OBSERVABILITY_CHILDREN}


def test_every_ct_rail_label_is_pinned_to_the_model():
    assert set(CT_MODEL_TRAILS) == set(CT_RAIL_PATHS)


@pytest.mark.parametrize("sub_menu, child", list(K8S_MODEL_TRAILS))
def test_k8s_rail_trail_matches_the_model(sub_menu, child):
    page = shell_page()
    PageObjectDataPlaneConfiguration(page).goto_dataplane_config_sub_menu(sub_menu, child)
    assert rail_clicks(page) == trail_clicks(K8S_MODEL_TRAILS[(sub_menu, child)])


@pytest.mark.parametrize("sub_menu", list(CT_MODEL_TRAILS))
def test_ct_rail_trail_matches_the_model(sub_menu):
    page = shell_page()
    PageObjectBMDPConfiguration(page).goto_dataplane_config_sub_menu(sub_menu)
    assert rail_clicks(page) == trail_clicks(CT_MODEL_TRAILS[sub_menu])


def test_k8s_config_on_the_shell_lands_on_resource_instances():
    page = shell_page()
    PageObjectDataPlaneConfiguration(page).goto_dataplane_config()

    assert rail_clicks(page)[-1] == label("resources-item-instances")
    assert not page.clicked("Data Plane configuration")


def test_k8s_config_on_master_keeps_the_header_button():
    page = master_page()
    PageObjectDataPlaneConfiguration(page).goto_dataplane_config()

    assert "button|Data Plane configuration" in page.clicks
    assert rail_clicks(page) == []


@pytest.mark.parametrize("sub_menu, child, leaf", [
    ("Observability", "", "observability-item-configuration"),
    ("Observability", "Logs", "observability-item-logs"),
    ("Resources", "", "resources-item-instances"),
    ("Activation", "", "activation-menu-link"),
])
def test_k8s_sub_menu_labels_map_to_rail_items(sub_menu, child, leaf):
    page = shell_page()
    PageObjectDataPlaneConfiguration(page).goto_dataplane_config_sub_menu(sub_menu, child)

    assert rail_clicks(page)[-1] == label(leaf)
    assert not page.clicked("#left-sub-menu .menu-item-text")


def test_k8s_sub_menu_unknown_label_on_the_shell_raises():
    with pytest.raises(ValueError):
        PageObjectDataPlaneConfiguration(shell_page()).goto_dataplane_config_sub_menu("Nonexistent")


def test_k8s_sub_menu_on_master_keeps_the_left_submenu():
    page = master_page()
    PageObjectDataPlaneConfiguration(page).goto_dataplane_config_sub_menu("Observability", "Logs")

    assert "#left-sub-menu .menu-item-text|Observability" in page.clicks
    assert ".menu-item-list .pl-leftnav-menu__nested .pl-leftnav-menu__link|Logs" in page.clicks


class _StopFlow(Exception):
    pass


@pytest.mark.parametrize("call", [
    lambda po: po.dp_config_resources_storage(DP),
    lambda po: po.dp_config_resources_ingress(DP, "Traefik", "ingress-x", "traefik", "x.example"),
    lambda po: po.dp_config_resources_gateway(DP, "Istio", "gw-x", "gw", "ns", "x.example"),
])
def test_resource_steps_on_the_shell_open_resources_through_the_rail(call):
    page = shell_page().hide(label("resources-item-instances"))
    po = PageObjectDataPlaneConfiguration(page)

    with pytest.raises(SystemExit, match="resources-item-instances"):
        call(po)
    assert not page.clicked("#resources-menu-item .menu-item-text")


def test_resource_steps_on_master_keep_the_resources_menu_item():
    page = master_page().time_out_wait_for("#resources-menu-item .menu-item-text", "visible")
    with pytest.raises(StubTimeout):
        PageObjectDataPlaneConfiguration(page).dp_config_resources_storage(DP)


def test_activation_on_the_shell_goes_through_the_rail(monkeypatch):
    monkeypatch.setattr(ReportYaml, "get_dataplane_info", staticmethod(lambda *a, **k: "file"))
    page = shell_page()
    po = PageObjectDataPlaneConfiguration(page)
    linked = []
    po.dp_config_activation_file = lambda dp, use_global, path: linked.append(dp)

    po.dp_config_activation(DP, True)

    assert rail_clicks(page)[-1] == label("activation-menu-link")
    assert linked == [DP]


@pytest.fixture()
def warnings(monkeypatch):
    seen = []
    monkeypatch.setattr(Util, "warning_screenshot", staticmethod(lambda message, *a, **k: seen.append(message)))
    return seen


def test_activation_missing_on_the_shell_warns_and_skips_like_master(warnings):
    page = shell_page().hide(label("activation-menu-link"))
    po = PageObjectDataPlaneConfiguration(page)
    po.dp_config_activation_file = lambda *a: pytest.fail("activation ran without the menu")
    po.dp_config_activation_url = lambda *a: pytest.fail("activation ran without the menu")

    po.dp_config_activation(DP, True)

    assert warnings == ["Data plane menu item 'activation-menu-link' is not in the menu of this data plane."]
    assert not page.clicked(label("activation-menu-link"))


def test_activation_blocked_on_the_shell_warns_with_the_reason_and_skips(warnings):
    reason = "You do not have permission to manage activation"
    page = shell_page()
    page.set_attribute(label("activation-menu-link"), "aria-disabled", "true")
    page.texts[f"{RAIL} li#activation-menu-link > span.permission-reason#activation-menu-link-tooltip"] = reason
    po = PageObjectDataPlaneConfiguration(page)
    po.dp_config_activation_file = lambda *a: pytest.fail("activation ran on a blocked menu item")
    po.dp_config_activation_url = lambda *a: pytest.fail("activation ran on a blocked menu item")

    po.dp_config_activation(DP, True)

    assert warnings == [f"Data plane menu item 'activation-menu-link' is blocked for this user: {reason}"]
    assert not page.clicked(label("activation-menu-link"))


def test_activation_group_missing_on_the_shell_warns_and_skips(warnings):
    page = shell_page().hide(label("configuration-menu-item"))
    po = PageObjectDataPlaneConfiguration(page)
    po.dp_config_activation_file = lambda *a: pytest.fail("activation ran without the menu")

    po.dp_config_activation(DP, True)

    assert warnings == ["Data plane menu item 'configuration-menu-item' is not in the menu of this data plane."]
    assert rail_clicks(page) == []


def test_other_rail_items_still_end_the_run_when_missing():
    page = shell_page().hide(label("observability-item-configuration"))
    with pytest.raises(SystemExit, match="'observability-item-configuration' is not in the menu"):
        PageObjectDataPlaneConfiguration(page).goto_dataplane_config_sub_menu("Observability")


def test_activation_on_master_keeps_the_left_submenu_item(monkeypatch):
    monkeypatch.setattr(ReportYaml, "get_dataplane_info", staticmethod(lambda *a, **k: "file"))
    page = master_page()
    po = PageObjectDataPlaneConfiguration(page)
    po.dp_config_activation_file = lambda *a: None

    po.dp_config_activation(DP, True)

    assert ".menu-item-list .menu-item-text|Activation" in page.clicks


def test_ct_config_on_the_shell_lands_on_domains():
    page = shell_page()
    PageObjectBMDPConfiguration(page).goto_dataplane_config()

    assert rail_clicks(page)[-1] == label("domains-menu-item")
    assert not page.clicked("Data Plane configuration")


def test_ct_config_on_master_keeps_the_header_button():
    page = master_page()
    PageObjectBMDPConfiguration(page).goto_dataplane_config()
    assert "button|Data Plane configuration" in page.clicks


@pytest.mark.parametrize("sub_menu, leaf", [
    ("Agents", "tea-agents-menu-item"),
    ("Domains", "domains-menu-item"),
    ("Messaging", "messaging-item"),
    ("Observability", "observability-item-configuration"),
])
def test_ct_sub_menu_labels_map_to_rail_items(sub_menu, leaf):
    page = shell_page()
    PageObjectBMDPConfiguration(page).goto_dataplane_config_sub_menu(sub_menu)
    assert rail_clicks(page)[-1] == label(leaf)


def test_ct_sub_menu_unknown_label_on_the_shell_raises():
    with pytest.raises(ValueError):
        PageObjectBMDPConfiguration(shell_page()).goto_dataplane_config_sub_menu("Nonexistent")


def test_ct_sub_menu_on_master_keeps_the_left_submenu():
    page = master_page()
    PageObjectBMDPConfiguration(page).goto_dataplane_config_sub_menu("Agents")
    assert "#left-sub-menu .menu-item-text|Agents" in page.clicks


def refreshed_route_modal():
    """The refreshed Add Route Resource modal: PrimeNG select, Fresco button, no Pulse hooks."""
    return (shell_page()
            .hide("#ingress-radio-button")
            .hide("-dropdown input")
            .hide(".pl-select__dropdown li")
            .hide("button.pl-button--primary")
            .hide("#save-ingress-configuration")
            .hide("#save-route-resource-configuration"))


def test_route_modal_ingress_completes_on_the_refreshed_markup():
    page = refreshed_route_modal()
    PageObjectDataPlaneConfiguration(page).add_ingress_controller(
        "Traefik", "ingress-x", "traefik", "x.example", "route")

    assert page.clicked("span[role=combobox]#ingressController-dropdown")
    assert page.clicked("li.p-select-option")
    assert any(c.endswith("Add Route Resource") or "tibco-button button" in c for c in page.clicks)


def test_route_modal_gateway_completes_on_the_refreshed_markup():
    page = refreshed_route_modal()
    PageObjectDataPlaneConfiguration(page)._add_gateway_controller_route_resource(
        "Istio", "gw-x", "gw", "ns", "x.example")

    assert page.clicked("li.p-select-option")
    assert page.clicked("tibco-button button")


def test_route_modal_ingress_on_master_keeps_the_pulse_hooks():
    page = StubPage().hide("#ingress-radio-button").hide("li.p-select-option").hide("span[role=combobox]").hide("tibco-button")
    PageObjectDataPlaneConfiguration(page).add_ingress_controller(
        "Traefik", "ingress-x", "traefik", "x.example", "route")

    assert page.clicked("#ingressController-dropdown input")
    assert page.clicked("#ingressController-dropdown .pl-select__dropdown li")


@pytest.mark.parametrize("method, transport", [
    ("dp_config_bw5_rvdm", "RV"),
    ("dp_config_bw5_emsdm", "EMS"),
])
def test_ct_domain_modal_completes_on_the_refreshed_markup(method, transport):
    page = (shell_page()
            .hide("td.pl-table__cell")
            .hide(".pl-select__toggle")
            .hide("li.pl-select-menu__item")
            .hide(".pl-button.pl-button--primary"))
    po = PageObjectBMDPConfiguration(page)
    po.check_domain_status = lambda *a, **k: True

    getattr(po, method)("domain-x")

    assert page.clicked("#transport-select")
    assert f"li.p-select-option|{transport}" in [c.split(", ")[-1] for c in page.clicks]
    assert page.clicked("domain-config-modal .domain-config-submit button")


def refreshed_apps_list():
    """The refreshed data plane page: apps in tibco-table, whose rows carry no class, and no
    native app table."""
    return shell_page().hide("#app-list-table").hide("td.app-name").hide("tibco-table tr.")


def test_goto_app_detail_finds_the_app_in_the_refreshed_table():
    page = refreshed_apps_list()
    po = PageObjectDataPlane(page)
    po.goto_dataplane = lambda *a, **k: None

    po.goto_app_detail(DP, APP, "tibco-header .header-title-readonly-text")

    assert f"apps-list .app-name a|{PageObjectDataPlane.app_name_text(APP)}" in page.clicks


def test_is_app_created_reads_the_refreshed_table():
    po = PageObjectDataPlane(refreshed_apps_list())
    assert po.is_app_created("flogo", APP) is True


def test_is_app_running_reads_the_refreshed_table():
    po = PageObjectDataPlane(refreshed_apps_list())
    po.goto_dataplane = lambda *a, **k: None
    assert po.is_app_running(DP, "flogo", APP) is True


@pytest.mark.parametrize("capability", ["bwce", "BWCE"])
def test_is_app_running_in_the_refreshed_table_tells_capabilities_apart_by_icon_path(capability):
    # tibco-table serves each capability icon from a lowercase folder named after the
    # capability, e.g. .../bwce/...svg; that path is the only per-row capability marker there.
    page = (refreshed_apps_list()
            .hide("img.capability-image[src*='/flogo/']")
            .hide("img.capability-image[src*='/BWCE/']"))
    po = PageObjectDataPlane(page)
    po.goto_dataplane = lambda *a, **k: None

    assert po.is_app_running(DP, "flogo", APP) is False
    assert po.is_app_running(DP, capability, APP) is True


def test_k8s_delete_app_ignores_a_row_of_another_capability():
    page = refreshed_apps_list().hide("img.capability-image[src*='/bwce/']")
    po = PageObjectDataPlane(page)
    po.goto_dataplane = lambda *a, **k: None

    po.k8s_delete_app(DP, "bwce", APP)

    assert not page.clicked(".actions a:has(svg[id^='delete'])")


def test_is_app_running_still_reads_the_master_table():
    po = PageObjectDataPlane(StubPage().hide("tibco-table"))
    po.goto_dataplane = lambda *a, **k: None
    assert po.is_app_running(DP, "flogo", APP) is True


def test_k8s_delete_app_finds_the_row_in_the_refreshed_table():
    page = refreshed_apps_list()
    po = PageObjectDataPlane(page)
    po.goto_dataplane = lambda *a, **k: None

    po.k8s_delete_app(DP, "flogo", APP)

    assert page.clicked(".actions a:has(svg[id^='delete'])")


def _no_capability_page(po):
    po.goto_dataplane = lambda *a, **k: None
    po.goto_capability = lambda *a, **k: pytest.fail("a deployed app was deployed again")
    return po


@pytest.mark.parametrize("deploy", [
    lambda page: _no_capability_page(PageObjectDataPlaneBWCE(page, "bwce")).bwce_app_deploy(DP, APP),
    lambda page: _no_capability_page(PageObjectDataPlaneFlogo(page)).flogo_app_deploy(DP, APP),
    lambda page: _no_capability_page(PageObjectDataPlaneSpringBoot(page)).springboot_app_deploy(DP, APP),
])
def test_app_deploy_sees_an_app_already_in_the_refreshed_table(deploy):
    deploy(refreshed_apps_list())
