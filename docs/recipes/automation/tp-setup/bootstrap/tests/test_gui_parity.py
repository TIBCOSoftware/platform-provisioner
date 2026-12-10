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
# PCP-28817: the CLI tab's Provision Capability (BWCE / BW5CE / Flogo) also provisions the
# runtime, and Register K8s DataPlane waits for green, as the GUI cases do.

import types

import pytest

from cli_object import gui_parity
from cli_object.base import TibcopBase

DP = "k8s-auto-dp1"


class FakeModule:
    def __init__(self, calls, name, version="2.10.0", ready=True, provision_result="✔ done"):
        self.calls, self.name, self.ready, self.provision_result = calls, name, ready, provision_result
        self.version_api = types.SimpleNamespace(get_capability_version=self.get_version)
        self.version = version

    def get_version(self, capability, dp_name, select_last):
        self.calls.append(("version", capability, select_last))
        return self.version

    def wait_for_capability_ready(self, dp_name):
        self.calls.append(("ready", self.name))
        return self.ready

    def provision_version(self, dp_name, version, **kwargs):
        self.calls.append(("provision_version", self.name, version, kwargs))
        return self.provision_result


def fake_cli(**module_kwargs):
    calls = []
    cli = types.SimpleNamespace(
        base=types.SimpleNamespace(is_cli_error=TibcopBase.is_cli_error),
        bwce=FakeModule(calls, "BWCE", **module_kwargs),
        bw5ce=FakeModule(calls, "BW5CE", **module_kwargs),
        flogo=FakeModule(calls, "FLOGO", **module_kwargs),
        dataplane=types.SimpleNamespace(),
    )
    return cli, calls


@pytest.mark.parametrize("capability", ["BWCE", "BW5CE"])
def test_bw_provision_also_provisions_the_latest_version(capability):
    cli, calls = fake_cli()
    assert gui_parity.provision_capability_with_runtime(cli, DP, capability, lambda: "✔ provisioned") == "✔ provisioned"
    assert calls == [("version", capability, True), ("provision_version", capability, "2.10.0", {})]


def test_flogo_waits_for_the_capability_then_provisions_connector_and_version():
    cli, calls = fake_cli()
    assert gui_parity.provision_capability_with_runtime(cli, DP, "flogo", lambda: "✔ provisioned")
    assert calls == [("ready", "FLOGO"), ("version", "FLOGO", True),
                     ("provision_version", "FLOGO", "2.10.0", {"wait_ready": False})]


def test_an_already_provisioned_capability_still_gets_its_runtime():
    # The GUI checks the plugins even when the capability card exists.
    cli, calls = fake_cli()
    assert gui_parity.provision_capability_with_runtime(cli, DP, "BWCE", lambda: "ALREADY_PROVISIONED") == "ALREADY_PROVISIONED"
    assert ("provision_version", "BWCE", "2.10.0", {}) in calls


@pytest.mark.parametrize("result", [None, "✖ Failed to provision"])
def test_a_failed_capability_provision_skips_the_runtime(result):
    cli, calls = fake_cli()
    assert gui_parity.provision_capability_with_runtime(cli, DP, "BWCE", lambda: result) == result
    assert calls == []


@pytest.mark.parametrize("module_kwargs", [
    {"version": None},
    {"provision_result": None},
    {"provision_result": "✖ version provisioning failed"},
    {"ready": False},
])
def test_a_failed_runtime_step_fails_the_case(module_kwargs):
    cli, _ = fake_cli(**module_kwargs)
    assert gui_parity.provision_capability_with_runtime(cli, DP, "FLOGO", lambda: "✔ provisioned") is None


@pytest.mark.parametrize("capability", ["EMS", "TIBCOHUB"])
def test_other_capabilities_have_no_runtime_step(capability):
    cli, calls = fake_cli()
    assert gui_parity.provision_capability_with_runtime(cli, DP, capability, lambda: "✔ provisioned") == "✔ provisioned"
    assert calls == []


def _register(green, register_result="done"):
    calls = []
    cli = types.SimpleNamespace(dataplane=types.SimpleNamespace(
        wait_for_dataplane_green=lambda dp_name, timeout: calls.append(("green", dp_name, timeout)) or green))
    result = gui_parity.register_k8s_dataplane_and_wait(
        cli, DP, lambda: calls.append(("register",)) or register_result, timeout=60)
    return result, calls


def test_register_waits_for_green():
    result, calls = _register(green=True)
    assert result == "done"
    assert calls == [("register",), ("green", DP, 60)]


def test_register_fails_when_the_data_plane_does_not_turn_green():
    result, _ = _register(green=False)
    assert result is None


def test_an_existing_data_plane_is_still_checked_for_green():
    # register_k8s_dataplane returns "" when the Data Plane already exists.
    result, calls = _register(green=True, register_result="")
    assert result == "" and ("green", DP, 60) in calls


def test_a_failed_registration_does_not_wait():
    result, calls = _register(green=True, register_result=None)
    assert result is None and calls == [("register",)]
