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
# PCP-26940: on OpenShift the MCP Hub gateway's PUBLIC side must be an OpenShift Route, while the CP and the other
# capabilities keep the global ingress controller (traefik). The gateway's ingress is the INGRESS resource the Hub's
# Register-Gateway wizard creates (PageObjectMcpHub._fill_ingress_resource_fields), so it gets its own settings:
#   TP_AUTO_MCP_HUB_INGRESS_CONTROLLER / _CLASS_NAME / TP_AUTO_MCP_HUB_FQDN_DOMAIN
# which default to what the wizard always used (the global controller / class and the CP DNS domain), so every other flow is
# unchanged. And when the dialog has no option for a controller that was requested EXPLICITLY (the Hub setting) the run must
# stop: before, it logged "Selected" and left the dialog on its default option, silently giving the gateway the wrong
# ingress. With the global controller (the default) the old behaviour is kept, minus the false "Selected" line: another
# recipe's controller may not be in the dialog's list, and this change must not break those flows.

import importlib
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from page_object import po_mcp_hub
from page_object.po_mcp_hub import PageObjectMcpHub

HUB_ENV = ("TP_AUTO_MCP_HUB_INGRESS_CONTROLLER", "TP_AUTO_MCP_HUB_INGRESS_CLASS_NAME", "TP_AUTO_MCP_HUB_FQDN_DOMAIN")
GLOBAL_ENV = ("TP_AUTO_INGRESS_CONTROLLER", "TP_AUTO_INGRESS_CONTROLLER_CLASS_NAME", "TP_AUTO_CP_DNS_DOMAIN")


# ---------------------------------------------------------------- utils.env

def _reload_env(monkeypatch, **values):
    import utils.env as env_module
    for name in HUB_ENV + GLOBAL_ENV:
        monkeypatch.delenv(name, raising=False)
    for name, value in values.items():
        monkeypatch.setenv(name, value)
    return importlib.reload(env_module).ENV


@pytest.fixture(autouse=True)
def _restore_env_module(monkeypatch):
    yield
    import utils.env as env_module
    for name in HUB_ENV + GLOBAL_ENV:
        monkeypatch.delenv(name, raising=False)
    importlib.reload(env_module)


def test_the_hub_settings_default_to_the_global_ingress_and_the_cp_domain(monkeypatch):
    env = _reload_env(monkeypatch)
    assert env.TP_AUTO_MCP_HUB_INGRESS_CONTROLLER == env.TP_AUTO_INGRESS_CONTROLLER == "traefik"
    assert env.TP_AUTO_MCP_HUB_INGRESS_CLASS_NAME == env.TP_AUTO_INGRESS_CONTROLLER_CLASS_NAME == "traefik"
    assert env.TP_AUTO_MCP_HUB_FQDN_DOMAIN == env.TP_AUTO_CP_DNS_DOMAIN


def test_the_hub_settings_follow_a_changed_global_ingress(monkeypatch):
    env = _reload_env(monkeypatch, TP_AUTO_INGRESS_CONTROLLER="nginx", TP_AUTO_INGRESS_CONTROLLER_CLASS_NAME="nginx",
                      TP_AUTO_CP_DNS_DOMAIN="cp.example.com")
    assert env.TP_AUTO_MCP_HUB_INGRESS_CONTROLLER == "nginx"
    assert env.TP_AUTO_MCP_HUB_INGRESS_CLASS_NAME == "nginx"
    assert env.TP_AUTO_MCP_HUB_FQDN_DOMAIN == "cp.example.com"


def test_the_hub_settings_override_only_the_hub_not_the_global_ingress(monkeypatch):
    env = _reload_env(monkeypatch, TP_AUTO_MCP_HUB_INGRESS_CONTROLLER="openshiftRouter",
                      TP_AUTO_MCP_HUB_INGRESS_CLASS_NAME="openshift-default", TP_AUTO_MCP_HUB_FQDN_DOMAIN="apps-crc.testing")
    assert env.TP_AUTO_MCP_HUB_INGRESS_CONTROLLER == "openshiftRouter"
    assert env.TP_AUTO_MCP_HUB_INGRESS_CLASS_NAME == "openshift-default"
    assert env.TP_AUTO_MCP_HUB_FQDN_DOMAIN == "apps-crc.testing"
    # Flogo/BW/SB routes and their endpoint checks stay on the global controller
    assert env.TP_AUTO_INGRESS_CONTROLLER == "traefik"
    assert env.TP_AUTO_INGRESS_CONTROLLER_FLOGO == "traefik-flogo"


def test_empty_hub_settings_mean_unset(monkeypatch):
    # the 05 recipe maps unset GUI values to "" (${GUI_X:-""}), which must not blank the controller
    env = _reload_env(monkeypatch, TP_AUTO_MCP_HUB_INGRESS_CONTROLLER="", TP_AUTO_MCP_HUB_INGRESS_CLASS_NAME="",
                      TP_AUTO_MCP_HUB_FQDN_DOMAIN="")
    assert env.TP_AUTO_MCP_HUB_INGRESS_CONTROLLER == "traefik"
    assert env.TP_AUTO_MCP_HUB_INGRESS_CLASS_NAME == "traefik"
    assert env.TP_AUTO_MCP_HUB_FQDN_DOMAIN == env.TP_AUTO_CP_DNS_DOMAIN
    assert env.TP_AUTO_MCP_HUB_INGRESS_CONTROLLER_EXPLICIT is False


def test_the_hub_controller_counts_as_explicit_only_when_it_is_set_on_its_own(monkeypatch):
    assert _reload_env(monkeypatch).TP_AUTO_MCP_HUB_INGRESS_CONTROLLER_EXPLICIT is False
    # the global controller alone is not an explicit Hub request
    assert _reload_env(monkeypatch, TP_AUTO_INGRESS_CONTROLLER="Istio").TP_AUTO_MCP_HUB_INGRESS_CONTROLLER_EXPLICIT is False
    assert _reload_env(monkeypatch, TP_AUTO_MCP_HUB_INGRESS_CONTROLLER="openshiftRouter").TP_AUTO_MCP_HUB_INGRESS_CONTROLLER_EXPLICIT is True


# ---------------------------------------------------------------- PageObjectMcpHub._fill_ingress_resource_fields

class _Dialog:
    """The Add-Resource dialog: a dropdown for the controller (or not), an option for each controller, three inputs."""

    def __init__(self, options=("openshiftRouter", "traefik"), has_dropdown=True, has_controller_field=True):
        self.has_dropdown = has_dropdown
        self.has_controller_field = has_controller_field
        self.options = options
        self.dropdown = MagicMock(name="dropdown")
        self.option = MagicMock(name="option")
        self.class_input = MagicMock(name="class_input")
        self.fqdn_input = MagicMock(name="fqdn_input")
        self.controller_input = MagicMock(name="controller_input")
        self.option_requests = []
        self.page = MagicMock(name="page")
        dialog = MagicMock(name="dialog")
        dialog.locator.return_value = self.dropdown
        self.page.get_by_test_id.return_value = dialog
        self.page.locator.side_effect = self._locator

    def _locator(self, selector, **kwargs):
        if selector == ".p-dropdown-item":
            self.option_requests.append(kwargs.get("has_text"))
            self.option.matches = any(kwargs.get("has_text", "").lower() in o.lower() for o in self.options)
            return self.option
        return {"#field-ingressClassName": self.class_input, "#field-fqdn": self.fqdn_input,
                "#field-ingressController": self.controller_input}[selector]

    def visible(self, _page, locator, *_args, **_kwargs):
        if locator is self.dropdown.first:
            return self.has_dropdown
        if locator is self.option.first:
            return getattr(self.option, "matches", False)
        if locator is self.controller_input:
            return self.has_controller_field
        return True


def _fill(monkeypatch, dialog, dp_name="dp1", **env):
    po = PageObjectMcpHub.__new__(PageObjectMcpHub)
    po.page = dialog.page
    # ENV is a frozen dataclass: replace it (as the other tests do) with the values this method reads. The controller counts as
    # explicit when the test passes one, as the real ENV does when TP_AUTO_MCP_HUB_INGRESS_CONTROLLER is set.
    monkeypatch.setattr(po_mcp_hub, "ENV", SimpleNamespace(**{
        "TP_AUTO_MCP_HUB_INGRESS_CONTROLLER": "traefik", "TP_AUTO_MCP_HUB_INGRESS_CLASS_NAME": "traefik",
        "TP_AUTO_MCP_HUB_FQDN_DOMAIN": "localhost.dataplanes.pro",
        "TP_AUTO_MCP_HUB_INGRESS_CONTROLLER_EXPLICIT": "TP_AUTO_MCP_HUB_INGRESS_CONTROLLER" in env, **env}))
    monkeypatch.setattr(po_mcp_hub.Util, "check_dom_visibility", dialog.visible)
    exits = []

    def _exit(message, *args, **kwargs):
        exits.append(message)
        raise SystemExit(message)

    monkeypatch.setattr(po_mcp_hub.Util, "exit_error", _exit)
    try:
        po._fill_ingress_resource_fields(dp_name)
    except SystemExit:
        pass
    return exits


def test_the_wizard_gets_the_openshift_router_class_and_a_host_under_the_apps_domain(monkeypatch):
    dialog = _Dialog()
    exits = _fill(monkeypatch, dialog, TP_AUTO_MCP_HUB_INGRESS_CONTROLLER="openshiftRouter",
                  TP_AUTO_MCP_HUB_INGRESS_CLASS_NAME="openshift-default", TP_AUTO_MCP_HUB_FQDN_DOMAIN="apps-crc.testing")

    assert exits == []
    assert dialog.option_requests == ["openshiftRouter"]
    dialog.option.first.click.assert_called_once()
    dialog.class_input.fill.assert_called_once_with("openshift-default")
    dialog.fqdn_input.fill.assert_called_once_with("mcp-hub-dp1.apps-crc.testing")


def test_without_hub_settings_the_wizard_gets_what_it_always_got(monkeypatch):
    dialog = _Dialog()
    exits = _fill(monkeypatch, dialog)  # the defaults: global traefik, CP domain

    assert exits == []
    assert dialog.option_requests == ["traefik"]
    dialog.class_input.fill.assert_called_once_with("traefik")
    dialog.fqdn_input.fill.assert_called_once_with("mcp-hub-dp1.localhost.dataplanes.pro")


def test_no_dropdown_option_for_an_explicit_controller_stops_the_run_instead_of_keeping_the_default(monkeypatch):
    dialog = _Dialog(options=("nginx", "traefik"))
    exits = _fill(monkeypatch, dialog, TP_AUTO_MCP_HUB_INGRESS_CONTROLLER="openshiftRouter")

    assert len(exits) == 1
    assert "openshiftRouter" in exits[0] and "not an option" in exits[0]
    dialog.option.first.click.assert_not_called()
    dialog.class_input.fill.assert_not_called()
    dialog.fqdn_input.fill.assert_not_called()


def test_a_global_controller_missing_from_the_dialog_keeps_the_old_behaviour_without_the_false_selected_line(monkeypatch, capsys):
    # another recipe's controller (netscaler, Istio, ...) may not be in the dialog's list: no new failure there
    dialog = _Dialog(options=("nginx", "traefik"))
    exits = _fill(monkeypatch, dialog, TP_AUTO_MCP_HUB_INGRESS_CONTROLLER="netscaler", TP_AUTO_MCP_HUB_INGRESS_CONTROLLER_EXPLICIT=False)

    assert exits == []
    dialog.option.first.click.assert_not_called()  # the dialog keeps its default option
    dialog.class_input.fill.assert_called_once_with("traefik")  # the rest of the form is filled as before
    dialog.fqdn_input.fill.assert_called_once_with("mcp-hub-dp1.localhost.dataplanes.pro")
    out = capsys.readouterr().out
    assert "Selected ingress controller" not in out  # the old log line claimed a selection that never happened
    assert "not an option" in out and "keeps its default" in out


def test_selecting_an_available_option_still_logs_the_selection(monkeypatch, capsys):
    dialog = _Dialog()
    _fill(monkeypatch, dialog, TP_AUTO_MCP_HUB_INGRESS_CONTROLLER="openshiftRouter")
    assert "Selected ingress controller (dropdown): openshiftRouter" in capsys.readouterr().out


def test_a_plain_text_controller_field_is_filled_when_there_is_no_dropdown(monkeypatch):
    dialog = _Dialog(has_dropdown=False)
    exits = _fill(monkeypatch, dialog, TP_AUTO_MCP_HUB_INGRESS_CONTROLLER="openshiftRouter")

    assert exits == []
    dialog.controller_input.fill.assert_called_once_with("openshiftRouter")
    dialog.option.first.click.assert_not_called()


def test_an_explicit_controller_with_no_control_to_set_it_on_stops_the_run(monkeypatch):
    # neither a dropdown nor a text field renders (a renamed field): the dialog would silently keep its default controller
    dialog = _Dialog(has_dropdown=False, has_controller_field=False)
    exits = _fill(monkeypatch, dialog, TP_AUTO_MCP_HUB_INGRESS_CONTROLLER="openshiftRouter")

    assert len(exits) == 1
    assert "openshiftRouter" in exits[0] and "no ingress controller control" in exits[0]
    dialog.controller_input.fill.assert_not_called()
    dialog.class_input.fill.assert_not_called()


def test_a_global_controller_with_no_control_to_set_it_on_keeps_the_old_behaviour(monkeypatch):
    dialog = _Dialog(has_dropdown=False, has_controller_field=False)
    exits = _fill(monkeypatch, dialog)  # the defaults: not explicit

    assert exits == []
    dialog.controller_input.fill.assert_not_called()
    dialog.class_input.fill.assert_called_once_with("traefik")  # the rest of the form is filled as before
