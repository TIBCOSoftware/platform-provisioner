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
# PCP-25525: on a fresh DataPlane the CLI automation called flogo:provision-connector
# as soon as the provisioner pods were Running. The flogoprovisioner was not serving
# yet (its chart has no readinessProbe), so the call got a 503 "No server is available
# to handle this request". provision_version dropped that result on the floor and went
# on to create-build, which then failed with a misleading:
#
#   Failed to get build.json from artifactmanager, error: stat
#   /data/<dp-id>/tibco/flogo/connectors/catalog.json: no such file or directory
#
# These tests pin the fix: wait until the FLOGO capability serves requests before the
# connector call, and stop - no build - when the connector cannot be provisioned.
#
# All CLI I/O is stubbed and time is virtual, so the suite is hermetic and instant.

import time

import pytest

from cli_object.base import TibcopBase
from cli_object.flogo import TibcopFlogo


PROBE = "flogo:list-flogo-versions"
SERVICE_UNAVAILABLE = (
    "Fetching FLOGO capability info...\n"
    "✖ Request failed with status code 503: No server is available to handle this request."
)
EMPTY_CATALOG = '{"buildtypeCatalog": []}'
HANG = object()  # probe output sentinel: the tibcop call hangs until its timeout kills it

# Verbatim (minus the Node TLS warning) from ins-owen-mcp-79, tibcop 1.21: a SERVING
# flogoprovisioner with no Flogo version provisioned yet - every cold start. tibcop exits
# 0 with EMPTY stdout, so run_command returns this stderr. There is no JSON at all.
SERVING_NO_VERSIONS_YET = (
    "- Finding dataplane k8s-auto-dp1\n"
    "✔ Finding dataplane k8s-auto-dp1\n"
    "- Get capabilities on the dataplane...\n"
    "✔ Get capabilities on the dataplane...\n"
    "- Fetching FLOGO capability info...\n"
    "- Fetching provisioned flogo versions from the dataplane...\n"
    "✔ Fetching provisioned flogo versions from the dataplane..."
)


class FakeBase:
    """TibcopBase stand-in: scripts the readiness probe and records every command.

    is_cli_error / is_empty_warning are the REAL implementations, so the tests exercise
    the same text semantics production does - including the substring traps that make
    the probe parse JSON instead of trusting is_cli_error.
    """

    TIBCOP_CLI_PATH = "tibcop"
    is_cli_error = staticmethod(TibcopBase.is_cli_error)
    is_empty_warning = staticmethod(TibcopBase.is_empty_warning)

    def __init__(self, probe_outputs=None):
        # One entry consumed per probe; the last one repeats forever
        self.probe_outputs = list(probe_outputs if probe_outputs is not None else [EMPTY_CATALOG])
        self.commands = []
        self.probe_timeouts = []

    def run_command(self, command, custom_env_dict=None, verbose=True, timeout=None):
        self.commands.append(command)
        if PROBE in command:
            self.probe_timeouts.append(timeout)
            output = self.probe_outputs.pop(0) if len(self.probe_outputs) > 1 else self.probe_outputs[0]
            if output is HANG:
                # A hung tibcop call: it uses the whole timeout, then run_command kills it
                # and reports failure (None). time.sleep is the virtual clock here.
                assert timeout is not None, "a probe without a timeout would hang forever"
                time.sleep(timeout)
                return None
            return output
        return ""

    def probe_count(self):
        return len([c for c in self.commands if PROBE in c])


class RecordingCapability:
    """Records provision_version calls; the connector result is scripted."""

    def __init__(self, connector_result="✔ Connector provisioned", flogo_result="✔ Flogo version provisioned"):
        self.connector_result = connector_result
        self.flogo_result = flogo_result
        self.calls = []

    def is_capability_provisioned(self, dp_name, capability):
        return True

    def provision_version(self, capability, dp_name, version, other_args=None):
        self.calls.append(capability)
        return self.connector_result if capability == "CONNECTOR" else self.flogo_result


class StubVersionApi:
    def __init__(self, connector_version="1.6.15-b04"):
        self.connector_version = connector_version

    def get_capability_version(self, capability, dp_name, select_last=False):
        return "2.26.6-b584"

    def get_connector_version(self, dp_name, connector_id='General'):
        return self.connector_version


@pytest.fixture(autouse=True)
def fake_clock(monkeypatch):
    """Virtual clock: sleep() advances monotonic() instead of waiting for real."""
    now = {"t": 1000.0}
    monkeypatch.setattr(time, "monotonic", lambda: now["t"])
    monkeypatch.setattr(time, "sleep", lambda seconds: now.__setitem__("t", now["t"] + seconds))
    return now


# --------------------------------------------------------------------------
# wait_for_capability_ready
# --------------------------------------------------------------------------

def test_ready_returns_at_once_when_the_capability_serves():
    base = FakeBase([EMPTY_CATALOG])

    assert TibcopFlogo(base).wait_for_capability_ready("dp1", timeout=60, interval=10) is True
    assert base.probe_count() == 1

    command = base.commands[0]
    assert '--dataplane-name "dp1"' in command
    assert "--json" in command


def test_ready_waits_out_the_503_window():
    """The PCP-25525 scenario: 503s (and a non-zero exit) until the provisioner serves."""
    base = FakeBase([SERVICE_UNAVAILABLE, None, SERVICE_UNAVAILABLE, EMPTY_CATALOG])

    assert TibcopFlogo(base).wait_for_capability_ready("dp1", timeout=600, interval=10) is True
    assert base.probe_count() == 4


def test_ready_retries_after_a_hung_probe(fake_clock):
    """PCP-25543 (deferred #480 review item): a probe hung against the restarting
    provisioner is killed after CAPABILITY_PROBE_TIMEOUT and the loop retries, instead
    of the one call eating the whole 600s window."""
    base = FakeBase([HANG, EMPTY_CATALOG])
    started = fake_clock["t"]

    assert TibcopFlogo(base).wait_for_capability_ready("dp1", timeout=600, interval=10) is True
    assert base.probe_timeouts == [TibcopFlogo.CAPABILITY_PROBE_TIMEOUT] * 2
    assert fake_clock["t"] - started == TibcopFlogo.CAPABILITY_PROBE_TIMEOUT + 10


def test_ready_never_probes_past_the_deadline(fake_clock):
    """Every probe hangs: each is capped by the time left, and the wait ends exactly on
    the deadline - no probe overruns it."""
    base = FakeBase([HANG])
    started = fake_clock["t"]

    assert TibcopFlogo(base).wait_for_capability_ready("dp1", timeout=150, interval=10) is False
    assert base.probe_timeouts == [60, 60, 10]  # 0-60, 70-130, 140-150
    assert fake_clock["t"] - started == 150


def test_ready_bounds_quick_failures_by_the_time_left():
    """Probes that fail fast still get min(cap, time left) as their timeout."""
    base = FakeBase([None, None, EMPTY_CATALOG])

    assert TibcopFlogo(base).wait_for_capability_ready("dp1", timeout=30, interval=10) is True
    assert base.probe_timeouts == [30, 20, 10]


def test_ready_treats_an_empty_catalog_warning_as_serving():
    """'No versions found' is an answer from the server, not an outage."""
    base = FakeBase(["Warning: No Flogo versions found"])
    assert TibcopFlogo(base).wait_for_capability_ready("dp1", timeout=60, interval=10) is True


def test_ready_on_a_cold_start_with_no_versions_provisioned_yet():
    """Regression from the live run: the parse-only check waited the full 600s on a
    healthy provisioner because a cold start prints no JSON at all."""
    base = FakeBase([None, SERVING_NO_VERSIONS_YET])
    assert TibcopFlogo(base).wait_for_capability_ready("dp1", timeout=60, interval=10) is True
    assert base.probe_count() == 2


def test_ready_requires_the_versions_fetched_line_not_just_any_checkmark():
    """Earlier steps tick (finding the dataplane, listing capabilities) before the call
    that actually reaches the provisioner; their checkmarks prove nothing."""
    cut_short = SERVING_NO_VERSIONS_YET.rsplit("\n", 2)[0]  # stops at "Fetching FLOGO capability info..."
    assert "✔" in cut_short

    base = FakeBase([cut_short, EMPTY_CATALOG])
    assert TibcopFlogo(base).wait_for_capability_ready("dp1", timeout=60, interval=10) is True
    assert base.probe_count() == 2


def test_ready_tolerates_debug_output_before_the_json():
    base = FakeBase(["Fetching FLOGO capability info...\n" + EMPTY_CATALOG])
    assert TibcopFlogo(base).wait_for_capability_ready("dp1", timeout=60, interval=10) is True


def test_ready_is_not_fooled_by_error_words_inside_a_healthy_catalog():
    """is_cli_error() would read this healthy answer as an error ('failed' substring) and
    wait out the full timeout on a working DataPlane - the probe must parse instead."""
    catalog = '{"buildtypeCatalog": [{"buildtypeTag": "2.26.6", "notes": "fixes failed builds"}]}'
    assert TibcopBase.is_cli_error(catalog) is True  # the trap parsing avoids

    base = FakeBase([catalog])
    assert TibcopFlogo(base).wait_for_capability_ready("dp1", timeout=60, interval=10) is True
    assert base.probe_count() == 1


@pytest.mark.parametrize("not_an_answer", [
    "",                                                  # exit 0, nothing printed
    "No server is available to handle this request.",    # plain-text 503 page, exit 0
    "<html><body>503 Service Unavailable</body></html>",
    '{"message": "no healthy upstream"}',                # JSON, but not a catalog
])
def test_ready_keeps_waiting_on_output_that_is_not_a_catalog(not_an_answer):
    """is_cli_error() passes every one of these; none is a sign the provisioner serves."""
    assert TibcopBase.is_cli_error(not_an_answer) is False  # why is_cli_error is not enough

    base = FakeBase([not_an_answer, EMPTY_CATALOG])
    assert TibcopFlogo(base).wait_for_capability_ready("dp1", timeout=60, interval=10) is True
    assert base.probe_count() == 2


def test_ready_times_out_when_the_capability_never_serves(fake_clock):
    started = fake_clock["t"]
    base = FakeBase([SERVICE_UNAVAILABLE])

    assert TibcopFlogo(base).wait_for_capability_ready("dp1", timeout=30, interval=10) is False
    assert base.probe_count() == 3
    # Bounded on the real deadline, never sleeping past it
    assert fake_clock["t"] - started == 30


def test_ready_clamps_a_degenerate_interval():
    """interval=0 must not become a tight loop that spams the CLI."""
    base = FakeBase([SERVICE_UNAVAILABLE])
    assert TibcopFlogo(base).wait_for_capability_ready("dp1", timeout=3, interval=0) is False
    assert base.probe_count() == 3


def test_ready_logs_progress_on_every_probe(capsys):
    """Poll and report, never wait silently (bootstrap CLAUDE.md rule #5)."""
    base = FakeBase([SERVICE_UNAVAILABLE, SERVICE_UNAVAILABLE, EMPTY_CATALOG])
    assert TibcopFlogo(base).wait_for_capability_ready("dp1", timeout=600, interval=10) is True

    out = capsys.readouterr().out
    assert "not serving yet (attempt 1" in out
    assert "not serving yet (attempt 2" in out
    assert "503" in out  # the reason is visible in the log
    assert "is serving requests" in out


# --------------------------------------------------------------------------
# provision_version - readiness gate and stop-on-failure
# --------------------------------------------------------------------------

def test_provision_waits_for_readiness_before_the_connector():
    base = FakeBase([SERVICE_UNAVAILABLE, EMPTY_CATALOG])
    capability = RecordingCapability()
    flogo = TibcopFlogo(base, version_api=StubVersionApi(), capability=capability)

    result = flogo.provision_version("dp1", "2.26.6-b584")

    assert result == "✔ Flogo version provisioned"
    assert base.probe_count() == 2
    assert capability.calls == ["CONNECTOR", "FLOGO"]


def test_provision_stops_when_the_capability_never_serves(fake_clock):
    started = fake_clock["t"]
    base = FakeBase([SERVICE_UNAVAILABLE])
    capability = RecordingCapability()
    flogo = TibcopFlogo(base, version_api=StubVersionApi(), capability=capability)

    assert flogo.provision_version("dp1", "2.26.6-b584") is None
    assert capability.calls == []  # neither the connector nor the Flogo version
    # Gave up on the default bound, not earlier and not never
    assert fake_clock["t"] - started == TibcopFlogo.CAPABILITY_READY_TIMEOUT


@pytest.mark.parametrize("connector_result", [
    None,  # non-zero exit
    SERVICE_UNAVAILABLE,
    "Error: request failed with status 500",
])
def test_provision_stops_when_the_connector_fails(connector_result):
    capability = RecordingCapability(connector_result=connector_result)
    flogo = TibcopFlogo(FakeBase(), version_api=StubVersionApi(), capability=capability)

    assert flogo.provision_version("dp1", "2.26.6-b584") is None
    # Pre-fix the Flogo version was provisioned anyway and the build went ahead
    assert capability.calls == ["CONNECTOR"]


def test_provision_stops_when_the_connector_version_is_unknown():
    """No connector version means no connector - and the same misleading catalog.json
    build failure. This used to be a soft skip; it must stop the step too."""
    capability = RecordingCapability()
    flogo = TibcopFlogo(FakeBase(), version_api=StubVersionApi(connector_version=None),
                        capability=capability)

    assert flogo.provision_version("dp1", "2.26.6-b584") is None
    assert capability.calls == []


def test_provision_accepts_an_already_provisioned_connector():
    capability = RecordingCapability(connector_result="ALREADY_PROVISIONED")
    flogo = TibcopFlogo(FakeBase(), version_api=StubVersionApi(), capability=capability)

    assert flogo.provision_version("dp1", "2.26.6-b584") == "✔ Flogo version provisioned"
    assert capability.calls == ["CONNECTOR", "FLOGO"]


# --------------------------------------------------------------------------
# build_and_deploy_app - no build after a connector failure
# --------------------------------------------------------------------------

class RecordingVersionApi(StubVersionApi):
    """Records, per version lookup, how many readiness probes had run by then."""

    def __init__(self, base):
        super().__init__()
        self.base = base
        self.probes_before_lookup = []

    def get_capability_version(self, capability, dp_name, select_last=False):
        self.probes_before_lookup.append(self.base.probe_count())
        return super().get_capability_version(capability, dp_name, select_last)


def _app_files(tmp_path):
    app_file = tmp_path / "rest-flogo-1.json"
    app_file.write_text("{}")
    config_file = tmp_path / "flogo-payload.json"
    config_file.write_text("{}")
    return str(app_file), str(config_file)


def test_build_and_deploy_waits_for_readiness_before_the_version_lookup(monkeypatch, tmp_path):
    """Live finding on ins-owen-mcp-79: the Step 1 version lookup goes through the same
    flogoprovisioner, so with the provisioner down it failed BEFORE the connector step
    ever ran - a wait inside provision_version alone was never reached. The wait has to
    come first."""
    app_file, config_file = _app_files(tmp_path)
    base = FakeBase([SERVICE_UNAVAILABLE, SERVICE_UNAVAILABLE, EMPTY_CATALOG])
    version_api = RecordingVersionApi(base)
    flogo = TibcopFlogo(base, version_api=version_api, capability=RecordingCapability())
    monkeypatch.setattr(flogo, "create_build", lambda *a, **k: "bid1")
    monkeypatch.setattr(flogo, "wait_for_build", lambda *a, **k: True)
    monkeypatch.setattr(flogo, "deploy_app", lambda *a, **k: "deployed")

    assert flogo.build_and_deploy_app("dp1", app_file, config_file, "dp1ns") is True
    # The first lookup ran only after the third (first successful) probe
    assert version_api.probes_before_lookup[0] == 3


def test_build_and_deploy_probes_readiness_once_not_twice(monkeypatch, tmp_path):
    """build_and_deploy_app already waited before Step 1; provision_version must not
    probe (and log 'Waiting for...') a second time on the same path (PR review)."""
    app_file, config_file = _app_files(tmp_path)
    base = FakeBase([EMPTY_CATALOG])
    capability = RecordingCapability()
    flogo = TibcopFlogo(base, version_api=StubVersionApi(), capability=capability)
    monkeypatch.setattr(flogo, "create_build", lambda *a, **k: "bid1")
    monkeypatch.setattr(flogo, "wait_for_build", lambda *a, **k: True)
    monkeypatch.setattr(flogo, "deploy_app", lambda *a, **k: "deployed")
    monkeypatch.setattr(flogo, "list_versions", lambda *a, **k: "2.26.6-b584")

    assert flogo.build_and_deploy_app("dp1", app_file, config_file, "dp1ns") is True
    assert base.probe_count() == 1
    assert capability.calls == ["CONNECTOR", "FLOGO"]


def test_provision_version_still_waits_by_default_for_direct_callers():
    """The Web UI flogo:provision-version op calls provision_version directly; it keeps
    its own readiness wait."""
    base = FakeBase([SERVICE_UNAVAILABLE, EMPTY_CATALOG])
    flogo = TibcopFlogo(base, version_api=StubVersionApi(), capability=RecordingCapability())

    assert flogo.provision_version("dp1", "2.26.6-b584") == "✔ Flogo version provisioned"
    assert base.probe_count() == 2


def test_build_and_deploy_never_looks_up_versions_when_the_capability_never_serves(monkeypatch, tmp_path):
    app_file, config_file = _app_files(tmp_path)
    base = FakeBase([SERVICE_UNAVAILABLE])
    version_api = RecordingVersionApi(base)
    capability = RecordingCapability()
    flogo = TibcopFlogo(base, version_api=version_api, capability=capability)
    monkeypatch.setattr(flogo, "create_build", lambda *a, **k: pytest.fail("build must not run"))

    assert flogo.build_and_deploy_app("dp1", app_file, config_file, "dp1ns") is False
    assert version_api.probes_before_lookup == []
    assert capability.calls == []


def test_build_and_deploy_skips_the_build_when_the_connector_fails(monkeypatch, tmp_path):
    app_file = tmp_path / "rest-flogo-1.json"
    app_file.write_text("{}")
    config_file = tmp_path / "flogo-payload.json"
    config_file.write_text("{}")

    capability = RecordingCapability(connector_result=SERVICE_UNAVAILABLE)
    flogo = TibcopFlogo(FakeBase(), version_api=StubVersionApi(), capability=capability)

    build_calls = []
    monkeypatch.setattr(flogo, "create_build", lambda *a, **k: build_calls.append(a) or "bid1")
    monkeypatch.setattr(flogo, "deploy_app", lambda *a, **k: pytest.fail("deploy must not run"))

    assert flogo.build_and_deploy_app("dp1", str(app_file), str(config_file), "dp1ns") is False
    assert build_calls == []
