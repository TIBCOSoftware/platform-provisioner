#
# Copyright 2026 Cloud Software Group, Inc.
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

"""PCP-27736: the passwords in the "Show Current Environment" log follow
TP_AUTO_GET_ENV_EXPOSE_SECRETS, the pod switch that already decides whether /get_env
pre-fills them. Off (the default) they stay "***" (PCP-25634); on, the log shows them.
"""

import pytest

import utils.util as util_mod
from utils.env import ENV
from utils.helper import Helper
from utils.report import ReportYaml
from utils.util import Util

PASSWORDS = {
    "CP_ADMIN_PASSWORD": "admin-pw-27736",
    "DP_USER_PASSWORD": "user-pw-27736",
    "TP_AUTO_ELASTIC_PASSWORD": "elastic-pw-27736",
    "TP_AUTO_PROMETHEUS_PASSWORD": "prom-pw-27736",
}


class _Env:
    """ENV with known passwords; every other attribute is the real ENV's."""

    def __init__(self, **overrides):
        self.__dict__.update(overrides)

    def __getattr__(self, name):
        return getattr(ENV, name)


@pytest.fixture
def env_info(monkeypatch, capsys):
    """Runs print_env_info offline with known passwords and returns what it printed."""
    # ENV is frozen: swap util's reference for one holding known passwords.
    monkeypatch.setattr(util_mod, "ENV", _Env(TP_AUTO_PROMETHEUS_USER="prom", **PASSWORDS))
    monkeypatch.setattr(Helper, "get_auto_token", staticmethod(lambda: ""))
    monkeypatch.setattr(Util, "is_url_accessible", staticmethod(lambda *_a, **_k: False))
    # The Data Plane part reads report.yaml with yq: not needed for the password rows.
    monkeypatch.setattr(ReportYaml, "get_dataplanes", staticmethod(lambda *_a, **_k: []))

    def run(is_print_auth=True):
        Util.print_env_info(is_print_auth=is_print_auth, is_print_dp=True)
        return capsys.readouterr().out

    return run


@pytest.mark.parametrize("value", [None, "", "false", "FALSE", "yes", "1"])
def test_passwords_stay_masked_unless_the_switch_is_true(env_info, monkeypatch, value):
    if value is None:
        monkeypatch.delenv("TP_AUTO_GET_ENV_EXPOSE_SECRETS", raising=False)
    else:
        monkeypatch.setenv("TP_AUTO_GET_ENV_EXPOSE_SECRETS", value)
    out = env_info()
    for secret in PASSWORDS.values():
        assert secret not in out, f"{secret} was printed: {out!r}"
    # positive control: the four password rows were printed, masked
    assert out.count("***") == 4, out
    assert out.count("Password:") == 4, out
    assert "Admin Password:" in out


@pytest.mark.parametrize("value", ["true", "TRUE", " true "])
def test_passwords_are_shown_when_the_switch_is_true(env_info, monkeypatch, value):
    monkeypatch.setenv("TP_AUTO_GET_ENV_EXPOSE_SECRETS", value)
    out = env_info()
    for secret in PASSWORDS.values():
        assert secret in out, f"{secret} missing: {out!r}"
    assert "***" not in out


@pytest.mark.parametrize("value, shown", [("true", True), ("false", False)])
def test_data_plane_only_shape_follows_the_switch(env_info, monkeypatch, value, shown):
    # print_env_info(False): the Data Plane block alone, as ~15 cases print it. The Elastic and
    # Prometheus passwords follow the switch there too, although /get_env never serves them.
    monkeypatch.setenv("TP_AUTO_GET_ENV_EXPOSE_SECRETS", value)
    out = env_info(is_print_auth=False)
    assert "Admin Password:" not in out
    assert out.count("Password:") == 2, out
    for name in ("TP_AUTO_ELASTIC_PASSWORD", "TP_AUTO_PROMETHEUS_PASSWORD"):
        assert (PASSWORDS[name] in out) is shown, out
    for name in ("CP_ADMIN_PASSWORD", "DP_USER_PASSWORD"):
        assert PASSWORDS[name] not in out
    assert ("***" in out) is not shown


def test_a_missing_value_prints_empty_not_none(monkeypatch):
    monkeypatch.setenv("TP_AUTO_GET_ENV_EXPOSE_SECRETS", "true")
    assert Util.secret_for_log(None) == ""


def test_switch_is_read_at_call_time(monkeypatch):
    monkeypatch.setenv("TP_AUTO_GET_ENV_EXPOSE_SECRETS", "true")
    assert Util.secret_for_log("pw") == "pw"
    monkeypatch.setenv("TP_AUTO_GET_ENV_EXPOSE_SECRETS", "false")
    assert Util.secret_for_log("pw") == "***"
