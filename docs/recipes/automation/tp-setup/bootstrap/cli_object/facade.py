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
TibcopCLI entry point.

Assembles all CLI modules with their dependencies into a single object.
Callers access modules directly: cli.dataplane.xxx(), cli.bwce.xxx(), etc.
"""

import os
import re

from utils.color_logger import ColorLogger
from utils.env import ENV
from utils.helper import Helper

from .base import TibcopBase
from .dataplane import TibcopDataPlane
from .resource import TibcopResource
from .app import TibcopApp
from .capability import TibcopCapability
from api_object import CpRestApi, CapabilityVersionApi, AppEndpointApi
from .bwce import TibcopBWCE
from .flogo import TibcopFlogo
from .bw5ce import TibcopBW5CE
from .kubectl import TibcopKubectl
from .springboot import SpringBootRestCapability
from .activespaces import ActiveSpacesRestCapability
from .orchestrator import TibcopOrchestrator


class TibcopCLI:
    """
    Entry point for all tibcop CLI operations.

    Assembles modules with their dependencies. Access via sub-modules:
        cli = TibcopCLI(custom_env)
        cli.dataplane.register_k8s_dataplane(...)
        cli.bwce.build_and_deploy_app(...)
        cli.kubectl.list_cluster_resources(...)
        cli.orchestrator.run_dataplane_setup(...)
    """

    def __init__(self, custom_env=None):
        """
        Initialize all CLI modules.

        Args:
            custom_env: Optional custom environment variables dict
        """
        # Base (shared by all modules). Assert the CLI version here rather than in
        # each caller: this is the only place TibcopBase is constructed, so every
        # CLI path (page_cli, server, standalone cases) gets the check for free.
        self.base = TibcopBase(custom_env)
        # Probe the binary the commands will actually invoke. assert_min_version() defaults
        # cli_path to the literal "tibcop" while every command is built from
        # self.base.TIBCOP_CLI_PATH, so the two could disagree the moment that attribute is
        # overridden - and the assertion would then vouch for a binary nobody runs.
        self.tibcop_version = self.base.assert_min_version(cli_path=self.base.TIBCOP_CLI_PATH)

        # Core modules
        self.dataplane = TibcopDataPlane(self.base)
        self.resource = TibcopResource(self.base)
        self.app = TibcopApp(self.base)

        # Modules with dependencies
        self.cp_rest = CpRestApi(self.base, dataplane=self.dataplane)
        self.version_api = CapabilityVersionApi(self.cp_rest)
        self.endpoint_api = AppEndpointApi(self.cp_rest)
        self.capability = TibcopCapability(self.base,
                                          dataplane=self.dataplane,
                                          resource=self.resource)

        # Technology modules
        self.bwce = TibcopBWCE(self.base, version_api=self.version_api,
                              capability=self.capability, app=self.app)
        self.flogo = TibcopFlogo(self.base, version_api=self.version_api,
                                capability=self.capability, app=self.app)
        self.bw5ce = TibcopBW5CE(self.base, version_api=self.version_api,
                                capability=self.capability, app=self.app)

        # Kubectl
        self.kubectl = TibcopKubectl(self.base)

        # Spring Boot over REST (tibcop has no SB support yet, PCP-25475). Builds its HTTP
        # clients on first use, so this costs nothing when SB is not enabled.
        self.springboot = SpringBootRestCapability()
        # ActiveSpaces over REST, same reason (tibcop has no AS support yet, PCP-25476).
        self.activespaces = ActiveSpacesRestCapability()

        # Orchestrator
        self.orchestrator = TibcopOrchestrator(self)

    @staticmethod
    def build_env():
        """Build environment dict for TibcopCLI with token and CP URL.

        Returns:
            dict with TIBCOP_CLI_OAUTH_TOKEN and TIBCOP_CLI_CPURL, or None on failure
        """
        custom_env = {}

        # Get OAuth token: env var > k8s secret
        token = os.environ.get("TIBCOP_CLI_OAUTH_TOKEN")
        if not token:
            token = Helper.get_auto_token()
        if token:
            custom_env["TIBCOP_CLI_OAUTH_TOKEN"] = token
        else:
            ColorLogger.error("No OAuth token available. Set TIBCOP_CLI_OAUTH_TOKEN or create token via GUI first.")
            return None

        # Get CP URL: env var > derived from TP_AUTO_LOGIN_URL
        cp_url = os.environ.get("TIBCOP_CLI_CPURL")
        if not cp_url:
            login_url = ENV.TP_AUTO_LOGIN_URL
            if login_url:
                match = re.match(r'^(https?://[^/]+)', login_url)
                if match:
                    cp_url = match.group(1)
        if cp_url:
            custom_env["TIBCOP_CLI_CPURL"] = cp_url
        else:
            ColorLogger.error("No CP URL available. Set TIBCOP_CLI_CPURL or TP_AUTO_LOGIN_URL.")
            return None

        ColorLogger.success(f"CLI environment ready. CP URL: {cp_url}")
        return custom_env

    @classmethod
    def from_env(cls):
        """Create a TibcopCLI instance from environment variables.

        Builds the environment dict (token + CP URL) and returns a configured
        TibcopCLI instance, or None if environment setup fails.

        Returns:
            TibcopCLI instance or None on failure
        """
        custom_env = cls.build_env()
        if not custom_env:
            return None
        return cls(custom_env)
