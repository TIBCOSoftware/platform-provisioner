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
# PCP-25543 (deferred PR #480 / PCP-25525 review item): TibcopBase.run_command() gains an
# optional timeout. A timed-out command is killed and reported like any failed command
# (None), never raised; the default (None) leaves every existing caller unchanged.

import subprocess
import sys
import time

import pytest

import cli_object.base as base_module
from cli_object.base import TibcopBase
from utils.helper import Helper


@pytest.fixture
def base(monkeypatch):
    monkeypatch.setattr(Helper, "get_env_vars", staticmethod(lambda: {}))
    return TibcopBase()


def _record_subprocess_run(monkeypatch, outcome):
    calls = []

    def fake_run(argv, **kwargs):
        calls.append(kwargs)
        if isinstance(outcome, BaseException):
            raise outcome
        return subprocess.CompletedProcess(argv, 0, stdout=outcome, stderr="")

    monkeypatch.setattr(base_module.subprocess, "run", fake_run)
    return calls


def test_default_has_no_timeout(base, monkeypatch):
    calls = _record_subprocess_run(monkeypatch, "ok\n")
    assert base.run_command("echo ok", verbose=False) == "ok"
    assert calls[0]["timeout"] is None


def test_timeout_not_hit_returns_output(base, monkeypatch):
    calls = _record_subprocess_run(monkeypatch, "ok\n")
    assert base.run_command("echo ok", verbose=False, timeout=30) == "ok"
    assert calls[0]["timeout"] == 30


def test_timeout_hit_returns_none_and_logs(base, monkeypatch, capsys):
    _record_subprocess_run(monkeypatch, subprocess.TimeoutExpired(cmd=["tibcop"], timeout=5))
    command = 'tibcop flogo:list-flogo-versions --dataplane-name "dp1" --json'
    assert base.run_command(command, verbose=False, timeout=5) is None
    out = capsys.readouterr().out
    # Names the command, but not its arguments (they may carry tokens).
    assert "Command 'tibcop flogo:list-flogo-versions' timed out after 5.0s" in out
    assert "dp1" not in out


def test_timeout_really_kills_a_hung_command(base, capsys):
    """End-to-end with a real child process: the call returns near the 1s bound, well
    before the child's 30s, and through the timeout path - not a quick failure."""
    command = f'"{sys.executable}" -c "import time; time.sleep(30)"'
    started = time.monotonic()
    assert base.run_command(command, verbose=False, timeout=1) is None
    elapsed = time.monotonic() - started
    assert 0.9 <= elapsed < 10, f"returned after {elapsed:.1f}s"
    assert "timed out after 1.0s" in capsys.readouterr().out
