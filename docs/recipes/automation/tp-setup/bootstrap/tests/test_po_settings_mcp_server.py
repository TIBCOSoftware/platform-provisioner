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
# PCP-28572 — Settings -> MCP Servers enablement.
#
# Without it every CP-hosted MCP tools/call is rejected ("MCP access not allowed"), yet a
# failed enablement only logged a warning and page_setting.py still exited 0. set_mcp_server()
# now reports True (enabled) / None (no MCP Servers page on this CP) / False (failed),
# set_oauth_token() reports True / False, and page_setting.py fails the run on a failure of
# either so that the pipeline task retries it.

import runpy
from unittest.mock import MagicMock, patch

import pytest

from page_object.po_auth import PageObjectAuth
from page_object.po_settings import PageObjectSettings
from utils.env import ENV
from utils.util import Util


def _po():
    po = PageObjectSettings.__new__(PageObjectSettings)
    po.page = MagicMock()
    return po


def _set_mcp_server(po, submenu=True, save_disabled=False, dialog=True, updated=True):
    po.page.locator.return_value.is_disabled.return_value = save_disabled
    po.page.locator.return_value.is_visible.return_value = dialog
    with patch("page_object.po_settings.Util.check_dom_visibility", side_effect=[submenu, updated]), \
         patch("page_object.po_settings.ReportYaml.set") as report:
        result = po.set_mcp_server()
    return result, report


def test_returns_none_when_this_cp_has_no_mcp_servers_page():
    result, report = _set_mcp_server(_po(), submenu=False)
    assert result is None
    report.assert_not_called()


def test_returns_true_when_already_enabled():
    result, report = _set_mcp_server(_po(), save_disabled=True)
    assert result is True
    report.assert_called_once_with(".ENV.ENABLE_MCP_SERVER", True)


def test_returns_true_when_update_succeeds():
    result, report = _set_mcp_server(_po())
    assert result is True
    report.assert_called_once_with(".ENV.ENABLE_MCP_SERVER", True)


def test_returns_false_when_update_is_not_confirmed():
    result, report = _set_mcp_server(_po(), updated=False)
    assert result is False
    report.assert_not_called()


def test_returns_false_when_confirmation_dialog_is_missing():
    result, report = _set_mcp_server(_po(), dialog=False)
    assert result is False
    report.assert_not_called()


def _run_page_setting(mcp_result, token_result=True):
    with patch.object(Util, "browser_launch", return_value=MagicMock()), \
         patch.object(Util, "browser_close"), \
         patch.object(Util, "set_cp_env"), \
         patch.object(Util, "print_env_info"), \
         patch.object(Util, "exit_error", side_effect=SystemExit(1)) as exit_error, \
         patch.object(type(ENV), "pre_check"), \
         patch.object(PageObjectAuth, "login"), \
         patch.object(PageObjectAuth, "login_check"), \
         patch.object(PageObjectSettings, "set_mcp_server", return_value=mcp_result), \
         patch.object(PageObjectSettings, "set_oauth_token", return_value=token_result) as set_oauth_token:
        try:
            runpy.run_module("page_setting", run_name="__main__")
            exited = False
        except SystemExit:
            exited = True
    return exited, exit_error, set_oauth_token


def test_page_setting_fails_when_mcp_servers_could_not_be_enabled():
    """THE PCP-28572 regression: a failed enablement fails the run (before: exit 0)."""
    exited, exit_error, set_oauth_token = _run_page_setting(False)
    assert exited
    assert "MCP Servers" in exit_error.call_args.args[0]
    # The token is still created before the run fails.
    set_oauth_token.assert_called_once()


@pytest.mark.parametrize("mcp_result", [True, None])
def test_page_setting_succeeds_when_enabled_or_not_available(mcp_result):
    exited, exit_error, set_oauth_token = _run_page_setting(mcp_result)
    assert not exited
    exit_error.assert_not_called()
    set_oauth_token.assert_called_once()


def test_page_setting_fails_when_the_oauth_token_could_not_be_set():
    exited, exit_error, _ = _run_page_setting(True, token_result=False)
    assert exited
    assert "OAuth token" in exit_error.call_args.args[0]
