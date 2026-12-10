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
# Regression test for PCP-25435 — case/k8s_deploy_mcp_hub.py must refuse to install MCP
# servers onto an unresolved (empty) gateway id.
#
# Root cause this guards: before the PCP-25435 fix to _register_review_and_deploy, a deploy
# whose async provisioning failed server-side (observed root cause: a DP Role RBAC gap,
# PCP-25469) could still return an empty gateway_id while logging success. This guard is
# defense-in-depth at the case script's own point of use: even if some OTHER path ever hands
# back an empty id, the script must refuse to proceed into add_mcp_server() rather than hang
# for ~56 minutes with no named cause (the PCP-25435 live proof on ins-syan-a73-mustck).
#
# The script body was refactored from a bare `if __name__ == "__main__":` block into a
# `main()` function so it is importable/callable here — no behavior change when run directly.

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

import case.k8s_deploy_mcp_hub as mod


def _run(gateway_id_after_deploy, wait_for_deployed_return):
    fake_env = SimpleNamespace(TP_AI_ENABLE_MCP_HUB=True, TP_AUTO_K8S_DP_NAME="k8s-auto-dp1")
    po_mcp = MagicMock()
    po_mcp.deploy_mcp_gateway.return_value = gateway_id_after_deploy
    po_mcp.wait_for_gateway_deployed.return_value = wait_for_deployed_return
    po_mcp.verify_tools.return_value = 3
    with patch.object(mod, "ENV", fake_env), \
         patch.object(mod.Helper, "get_auto_token", return_value="tok"), \
         patch.object(mod.Util, "browser_launch", return_value=MagicMock()), \
         patch.object(mod.Util, "browser_close"), \
         patch.object(mod.Util, "exit_error", side_effect=SystemExit(1)) as exit_error, \
         patch.object(mod, "PageObjectAuth", return_value=MagicMock()), \
         patch.object(mod, "PageObjectMcpHub", return_value=po_mcp), \
         patch.object(mod.Helper, "get_command_output", return_value="") as get_command_output:
        mod.main()
    return po_mcp, exit_error, get_command_output


def test_main_refuses_empty_gateway_id_before_installing_servers():
    """Both deploy_mcp_gateway and wait_for_gateway_deployed hand back nothing -> exit_error,
    and add_mcp_server/push_to_gateway/verify_tools must never run."""
    fake_env = SimpleNamespace(TP_AI_ENABLE_MCP_HUB=True, TP_AUTO_K8S_DP_NAME="k8s-auto-dp1")
    po_mcp = MagicMock()
    po_mcp.deploy_mcp_gateway.return_value = ""
    po_mcp.wait_for_gateway_deployed.return_value = None
    with patch.object(mod, "ENV", fake_env), \
         patch.object(mod.Helper, "get_auto_token", return_value="tok"), \
         patch.object(mod.Util, "browser_launch", return_value=MagicMock()), \
         patch.object(mod.Util, "browser_close") as browser_close, \
         patch.object(mod.Util, "exit_error", side_effect=SystemExit(1)) as exit_error, \
         patch.object(mod, "PageObjectAuth", return_value=MagicMock()), \
         patch.object(mod, "PageObjectMcpHub", return_value=po_mcp):
        with pytest.raises(SystemExit):
            mod.main()
    assert exit_error.called
    po_mcp.add_mcp_server.assert_not_called()
    po_mcp.push_to_gateway.assert_not_called()
    po_mcp.verify_tools.assert_not_called()
    # the guard raises before the unconditional post-try Util.browser_close() line is reached
    browser_close.assert_not_called()


def test_main_proceeds_when_gateway_id_resolves():
    """Control: a real gateway id flows through to add_mcp_server for every catalog entry,
    then push_to_gateway/verify_tools — the PCP-25435 guard must not disturb this path."""
    po_mcp, exit_error, _ = _run(gateway_id_after_deploy="gw-real", wait_for_deployed_return="gw-real")
    assert not exit_error.called
    assert po_mcp.add_mcp_server.call_count == len(mod.MCP_SERVERS_TO_INSTALL)
    for call in po_mcp.add_mcp_server.call_args_list:
        assert call.kwargs["gateway_id"] == "gw-real"
    po_mcp.push_to_gateway.assert_called_once_with(gateway_id="gw-real", min_tools=1, dp_name="k8s-auto-dp1")
    po_mcp.verify_tools.assert_called_once_with(gateway_id="gw-real", min_tools=1)


def test_main_proceeds_when_wait_for_deployed_resupersedes_the_id():
    """wait_for_gateway_deployed's re-keyed id (PCP-19765 supersede) is what reaches
    add_mcp_server, not deploy_mcp_gateway's original (possibly placeholder) id."""
    po_mcp, exit_error, _ = _run(gateway_id_after_deploy="placeholder", wait_for_deployed_return="superseded-id")
    assert not exit_error.called
    for call in po_mcp.add_mcp_server.call_args_list:
        assert call.kwargs["gateway_id"] == "superseded-id"


def test_main_leaves_the_test_console_alone():
    """tp-mcp-hub PCP-26599: the console finds the installed Hub's test image itself, so this step
    no longer re-pins (restarts) the console Deployment it used to move to the Hub's build."""
    _, exit_error, get_command_output = _run(gateway_id_after_deploy="gw-real", wait_for_deployed_return="gw-real")
    assert not exit_error.called
    assert not hasattr(mod, "repin_console_to_hub")
    for call in get_command_output.call_args_list:
        assert "test-console" not in str(call)


def test_main_exits_cleanly_when_mcp_hub_is_off():
    with patch.object(mod, "ENV", SimpleNamespace(TP_AI_ENABLE_MCP_HUB=False)), \
         patch.object(mod.Util, "browser_launch") as browser_launch:
        with pytest.raises(SystemExit) as exc:
            mod.main()
    assert exc.value.code == 0
    browser_launch.assert_not_called()
