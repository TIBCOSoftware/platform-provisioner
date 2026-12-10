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
from pathlib import Path

from utils.util import Util
from utils.env import ENV
from page_object.po_auth import PageObjectAuth
from page_object.po_settings import PageObjectSettings

if __name__ == "__main__":
    ENV.pre_check()

    page = Util.browser_launch()
    try:
        po_auth = PageObjectAuth(page)

        po_auth.login()
        po_auth.login_check()

        po_settings = PageObjectSettings(page)
        is_mcp_server_enabled = po_settings.set_mcp_server()
        is_oauth_token_set = po_settings.set_oauth_token()
        # PCP-28572: a failure of either step fails the run, so that the pipeline task retries
        # it instead of finishing as OK. Without the MCP Servers enablement every CP-hosted MCP
        # tools/call is rejected ("MCP access not allowed"). None means this Control Plane has
        # no MCP Servers page.
        if is_mcp_server_enabled is False:
            Util.exit_error("MCP Servers could not be enabled in Settings -> MCP Servers.",
                            page, "set_mcp_server.png")
        if not is_oauth_token_set:
            Util.exit_error("The OAuth token could not be created and stored.",
                            page, "set_oauth_token.png")
    except Exception as e:
        current_filename = Path(__file__).stem
        Util.exit_error(f"Unhandled error: {e}", page, f"unhandled_error_{current_filename}.png")

    Util.browser_close()

    Util.set_cp_env()
    Util.print_env_info(True, False)
