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
# Shared fakes for the PCP-25475 Spring Boot tests (tests/test_sb_*.py).
#
# Response bodies below are trimmed copies of what the AWS lab (CP 1.22.0-alpha.21,
# sbprovisioner 1.22.2) actually returned; ids are the lab's, no secrets.

from types import SimpleNamespace

from api_object.client import ConsoleApiError

DP_ID = "damosb3c4mqc73aif260"
DP_NAME = "k8s-auto-dp1"
DP_NS = "k8s-auto-dp1ns"
CI = "db2m2fbc4mqc73ek0m80"
STORAGE_ID = "damou93c4mqc73aif2g0"
INGRESS_ID = "damp4cjc4mqc73aif2qg"
BUILD_ID = "b8a29bffc72d4a50a0d15057bc056a33"
APP_ID = "db2rpuc0usls739shbu0"
APP_NAME = "sb-observability-metrics-app"
SB_HOST = "springboot.localhost.dataplanes.pro"
PUBLIC_URL = f"https://{SB_HOST}/tibco/apps/{APP_ID}/http"

# A CP body shaped like GET /cp/api/v1/capabilities/instances?capabilityId=SB, whose
# concreteRecipe carries the DP's plaintext IAT. Used to prove nothing echoes a body.
IAT_SECRET = "CIC~iat-must-never-be-printed-0123456789"
IAT_BODY = ('{"errorCode":"TP_CP_500","errorMsg":"boom","contextAttributes":[],'
            '"concreteRecipe":{"secrets":{"iat":"' + IAT_SECRET + '"}}}')


def http_error(method, path, status, body=IAT_BODY):
    """A ConsoleApiError exactly as ConsoleApiClient._request raises it (raw body inside)."""
    return ConsoleApiError(method, "https://host" + path, status, body)


class Seq(list):
    """Marks a route value as a SEQUENCE of responses (a plain list is one list response)."""


class FakeClient:
    """ConsoleApiClient stand-in at the two entry points redacted_call uses.

    `routes` maps (METHOD, path) -> a response, or Seq([...]) of responses consumed in
    order (the last one repeats). A response that is an Exception is raised; a callable is
    called with the request kwargs. Every call is recorded in `calls`.
    """

    def __init__(self, routes=None):
        self.routes = {k: list(v) if isinstance(v, Seq) else [v] for k, v in (routes or {}).items()}
        self.calls = []

    def _answer(self, method, path, kwargs):
        self.calls.append((method, path, kwargs))
        key = (method, path)
        if key not in self.routes:
            raise AssertionError(f"unexpected call {method} {path}")
        queue = self.routes[key]
        resp = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(resp, BaseException):
            raise resp
        if callable(resp):
            return resp(**kwargs)
        return resp

    def _request(self, method, path, timeout=None, **kwargs):
        return self._answer(method, path, dict(kwargs, timeout=timeout))

    def post_multipart(self, path, files, params=None, timeout=None):
        return self._answer("POST", path, {"files": files, "params": params, "timeout": timeout})

    def calls_to(self, method, path):
        return [c for c in self.calls if c[0] == method and c[1] == path]


class FakeClock:
    """Patches `time.monotonic` / `time.sleep` in a module so polling loops run instantly."""

    def __init__(self):
        self.now = 0.0
        self.sleeps = []

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds

    def install(self, monkeypatch, module):
        # Swap the module's `time` name only, not the global time module: threads and
        # pytest itself keep the real clock.
        monkeypatch.setattr(module, "time", SimpleNamespace(monotonic=self.monotonic, sleep=self.sleep))
        return self


class FakeReport:
    """In-memory stand-in for the ReportYaml calls the orchestrator workers make.

    Values are stored as given and read back the way yq returns them (lowercase strings
    for bools), so the resume short-circuit sees what it would see on disk.
    """

    def __init__(self, capabilities=(), app_info=None, dataplane_info=None):
        self.capabilities = set(capabilities)
        self.app_info = dict(app_info or {})
        self.dataplane_info = dict(dataplane_info or {})
        self.writes = []

    def set_dataplane(self, dp_name):
        pass

    def set_dataplane_info(self, dp_name, key, value):
        self.dataplane_info[key] = value

    def is_capability_for_dataplane_created(self, dp_name, capability):
        return capability in self.capabilities

    def set_capability(self, dp_name, capability):
        self.capabilities.add(capability)
        self.writes.append(("capability", capability))

    def set_capability_app(self, dp_name, capability, app_name):
        self.writes.append(("app", capability, app_name))

    def set_capability_app_info(self, dp_name, capability, app_name, key, value):
        self.app_info[key] = value
        self.writes.append((key, value))

    def get_capability_app_info(self, dp_name, capability, app_name, key):
        value = self.app_info.get(key)
        if value is None:
            return None
        return str(value).lower() if isinstance(value, bool) else str(value)

    def get_dataplane_info(self, dp_name, key):
        return self.dataplane_info.get(key)

    def install(self, monkeypatch, module):
        monkeypatch.setattr(module, "ReportYaml", self)
        return self
