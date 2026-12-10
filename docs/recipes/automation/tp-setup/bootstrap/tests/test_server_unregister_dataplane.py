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
# PCP-28817 (Copilot, PR #536): the CLI tab's Unregister DataPlane - the case GUI Delete
# DataPlane hands off to - must drop the report record like the GUI case does, or a later
# "Create DataPlane" is skipped because the report still says the Data Plane exists.

import types

import server


class FakeReport:
    def __init__(self):
        self.removed = []

    def remove_dataplane(self, dp_name):
        self.removed.append(dp_name)


def _cli(absent):
    calls = []

    def unregister(dp_name, other_args=None):
        calls.append(("unregister", dp_name, other_args))
        return "done"

    def is_absent(dp_name):
        calls.append(("is_absent", dp_name))
        return absent

    return types.SimpleNamespace(dataplane=types.SimpleNamespace(
        unregister_dataplane=unregister, is_dataplane_absent=is_absent)), calls


def test_report_record_is_removed_once_the_data_plane_is_gone():
    cli, calls = _cli(absent=True)
    report = FakeReport()

    assert server.unregister_dataplane(cli, "dp1", other_args="--x", report=report) == "done"
    assert calls == [("unregister", "dp1", "--x"), ("is_absent", "dp1")]
    assert report.removed == ["dp1"]


def test_report_record_is_kept_unless_the_cp_confirms_the_data_plane_is_gone():
    # Covers both "still registered" and "lookup failed" (adhanshe-tibco, PR #536):
    # is_dataplane_absent() is False for both, and neither may drop the record.
    cli, _ = _cli(absent=False)
    report = FakeReport()

    server.unregister_dataplane(cli, "dp1", report=report)
    assert report.removed == []


def test_the_cli_case_goes_through_the_report_aware_unregister(monkeypatch):
    seen = []
    monkeypatch.setattr(server, "unregister_dataplane", lambda cli, dp_name, other_args=None: seen.append(dp_name))
    monkeypatch.setattr(server, "TibcopCLI", lambda *_a, **_kw: types.SimpleNamespace())
    server.app.config.update(TESTING=True)
    response = server.app.test_client().get("/run-cli-script", query_string={
        "case": "tplatform:unregister-dataplane", "TIBCOP_CLI_DP_NAME": "dp1"})
    response.get_data(as_text=True)
    assert seen == ["dp1"]


# --- TibcopDataPlane.is_dataplane_absent: a failed lookup is never "absent" ---

import json

import pytest

from cli_object.base import TibcopBase
from cli_object.dataplane import TibcopDataPlane


class FakeBase:
    TIBCOP_CLI_PATH = "tibcop"
    is_cli_error = staticmethod(TibcopBase.is_cli_error)
    is_empty_warning = staticmethod(TibcopBase.is_empty_warning)

    def __init__(self, output):
        self.output = output

    def run_command(self, command, verbose=True):
        assert command == "tibcop tplatform:list-dataplanes --json"
        return self.output


@pytest.mark.parametrize("output, absent", [
    (json.dumps({"response": [{"name": "other"}]}), True),
    (json.dumps([{"name": "other"}]), True),
    (json.dumps({"response": []}), True),
    ("Warning: No dataplanes found", True),
    (json.dumps({"response": [{"name": "dp1"}]}), False),
    (None, False),                                    # command failed
    ("", False),                                      # no output
    ("✖ Request failed with status code 401", False),  # expired token
    ("Error: connect ECONNREFUSED", False),           # network
    (json.dumps({"message": "Unauthorized"}), False),  # JSON error body
    ("not json", False),
])
def test_is_dataplane_absent_only_on_a_confirmed_answer(output, absent):
    assert TibcopDataPlane(FakeBase(output)).is_dataplane_absent("dp1") is absent
