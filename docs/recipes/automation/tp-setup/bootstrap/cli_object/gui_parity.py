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
"""
The steps GUI Automation does after a tibcop command, so the Hub CLI tab ends in the same
state (PCP-28817).

- Provision BW6(BWCE) / BW5(BW5CE) / Flogo: the GUI case also provisions the runtime
  (case/k8s_provision_capability.py -> bwce_provision_connector / flogo_provision_connector):
  the "BW6 (Containers)" / "BW5 (Containers)" plugin, i.e. the latest BWCE / BW5CE version,
  and for Flogo the 'General' connector plus the latest Flogo version. tibcop's
  provision-capability does not, so a capability provisioned from the tab had no runtime
  until the first build-and-deploy provisioned it.
- Create K8s DataPlane: the GUI case waits for the new Data Plane to come up; tibcop's
  register-k8s-dataplane only runs the helm commands.
"""

from utils.color_logger import ColorLogger

RUNTIME_CAPABILITIES = ("BWCE", "BW5CE", "FLOGO")


def provision_runtime(cli, dp_name, capability):
    """Provision the latest runtime of a BWCE / BW5CE / FLOGO capability, as GUI Automation's
    Provision case does. Returns True on success; logs and returns False on failure. Safe to
    repeat: build-and-deploy provisions the same versions on every run.
    """
    capability = capability.upper()
    module = {"BWCE": cli.bwce, "BW5CE": cli.bw5ce, "FLOGO": cli.flogo}[capability]
    if capability == "FLOGO" and not module.wait_for_capability_ready(dp_name):
        ColorLogger.error("FLOGO capability is not serving requests, cannot provision the connector and version")
        return False
    version = module.version_api.get_capability_version(capability, dp_name, select_last=True) \
        if module.version_api else None
    if not version:
        ColorLogger.error(f"Could not get the {capability} version to provision from the CP")
        return False
    if capability == "FLOGO":
        # Connector 'General' first, then the version; readiness was checked above.
        result = module.provision_version(dp_name, version, wait_ready=False)
    else:
        result = module.provision_version(dp_name, version)
    if cli.base.is_cli_error(result):
        ColorLogger.error(f"Failed to provision {capability} version '{version}'")
        return False
    ColorLogger.success(f"{capability} version '{version}' is provisioned" +
                        (" (with the 'General' connector)" if capability == "FLOGO" else ""))
    return True


def provision_capability_with_runtime(cli, dp_name, capability, provision):
    """Run provision() (tibcop provision-capability) and then, for BWCE / BW5CE / FLOGO, the
    runtime. Returns provision()'s result, or None when either step failed.
    """
    result = provision()
    if result is None or (result != "ALREADY_PROVISIONED" and cli.base.is_cli_error(result)):
        return result
    if (capability or "").upper() in RUNTIME_CAPABILITIES and not provision_runtime(cli, dp_name, capability):
        return None
    return result


def register_k8s_dataplane_and_wait(cli, dp_name, register, timeout=480):
    """Run register() (tibcop register-k8s-dataplane) and wait until the Data Plane is green,
    as GUI Automation's Create K8s DataPlane does. Returns register()'s result, or None when
    the registration failed or the Data Plane did not become green within `timeout`.
    """
    result = register()
    if result is None:
        return None
    if not cli.dataplane.wait_for_dataplane_green(dp_name, timeout=timeout):
        return None
    return result
