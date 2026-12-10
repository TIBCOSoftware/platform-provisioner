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
# This task will deploy a BW5 domains to the cluster.
import sys
from utils.color_logger import ColorLogger
from utils.helper import Helper
from utils.util import Util

def delete_bw5dm_command():
    # Create the helm command for uninstalling BW5 domains. A leftover namespace may have no
    # release, so a failed uninstall is not an error; the namespace delete decides the result
    # (the script's exit status is that of its last command).
    helm_command_str = ("helm uninstall -n bw5dm bw5dm || true\n"
        "kubectl delete namespace bw5dm --ignore-not-found")
    return helm_command_str

def check_bw5dm_status():
    # Check if BW5 domain is deployed (PCP-28817). get_command_output returns "" for an empty
    # listing and None only when the command itself fails (e.g. the cluster is unreachable), so
    # the two must not be confused: a failed query is an error, not "nothing to delete".
    # `helm ls -a` also lists pending / failed releases, and a leftover namespace without any
    # release still needs the cleanup script.
    releases = Helper.get_command_output("helm ls -a -n bw5dm --no-headers")
    namespace = Helper.get_command_output("kubectl get namespace bw5dm --ignore-not-found --no-headers")
    if releases is None or namespace is None:
        ColorLogger.error("Could not query helm / kubectl for the BW5 domain; nothing was deleted.")
        sys.exit(1)
    if not releases and not namespace:
        ColorLogger.info("BW5 domain is not deployed.")
        sys.exit(0)

def main():
    check_bw5dm_status()
    print("BW5 domain is deployed. Uninstalling...")

    helm_command = delete_bw5dm_command()
    script_path = Util.save_command_to_file(helm_command, "bmdp_delete_bw5dm.sh")
    ColorLogger.info(f"Script generated at: {script_path}")
    # raise_on_failure: a failed namespace delete must fail the case, not print success.
    try:
        Helper.run_shell_file(script_path, raise_on_failure=True)
    except Exception as e:  # noqa: BLE001 - any failure of the cleanup script fails the case
        ColorLogger.error(f"BW5 domain uninstallation failed: {e}")
        sys.exit(1)
    ColorLogger.success("BW5 domain uninstallation script executed successfully.")


if __name__ == "__main__":
    main()
