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
# PCP-28572 — the create-oauth-token task of tp-automation-o11y.yaml.
#
# page_setting.py enables Settings -> MCP Servers AND creates the OAuth token. Two defects
# let a failed first run leave MCP Servers disabled for good:
#   1. the skip guard only checked .ENV.REPORT_OAUTH_TOKEN, which cli-full-automation also
#      writes (API token), so the re-run printed "OAuth Token exists" and never enabled them;
#   2. the task always ended with `exit 0`, so retryCount never retried a failed run.
#
# The task body is extracted from the recipe and run with bash, with `uv` / `python`
# replaced by a stub that records the call and returns a chosen code.

import os
import shutil
import subprocess

import pytest
import yaml

from tests.test_recipe_infra_mcp_wiring import BASH, RECIPE_PATH

pytestmark = pytest.mark.skipif(
    BASH is None or shutil.which("yq") is None,
    reason="needs a POSIX bash and yq on PATH",
)

STUB = '#!/bin/sh\necho "$*" >> "$STUB_CALLS"\nexit "${STUB_RC:-0}"\n'


def _task_content():
    with open(RECIPE_PATH, encoding="utf-8") as f:
        tasks = yaml.safe_load(f)["tasks"]
    for task in tasks:
        if task.get("name") == "create-oauth-token":
            return task["script"]["content"]
    raise AssertionError("create-oauth-token task not found in recipe")


def _write(path, text):
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def _run(tmp_path, report=None, rc=0):
    venv = tmp_path / "venv" / "bin"
    venv.mkdir(parents=True)
    _write(venv / "activate", "")
    work = tmp_path / "work"
    work.mkdir()
    reports = tmp_path / "report"
    reports.mkdir()
    if report is not None:
        _write(reports / "report.yaml", report)
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    for name in ("uv", "python"):
        _write(stubs / name, STUB)
        os.chmod(stubs / name, 0o755)
    script = tmp_path / "script.sh"
    _write(script, _task_content())
    calls = tmp_path / "calls.txt"

    env = dict(os.environ)
    env.update({
        "PATH": str(stubs) + os.pathsep + env.get("PATH", ""),
        "TP_AUTO_SCRIPT_PY_ENV_FOLDER": (tmp_path / "venv").as_posix(),
        "TP_AUTO_SCRIPT_FOLDER": work.as_posix(),
        "TP_AUTO_REPORT_PATH": reports.as_posix(),
        "TP_AUTO_REPORT_YAML_FILE": "report.yaml",
        "PYTHON_FILE_ENTRY_POINT_SETTING": "page_setting.py",
        "STUB_CALLS": calls.as_posix(),
        "STUB_RC": str(rc),
    })
    proc = subprocess.run([BASH, script.as_posix()], env=env, capture_output=True, text=True, timeout=60)
    ran = calls.exists() and "page_setting.py" in calls.read_text()
    return proc, ran


def test_token_from_cli_path_without_mcp_servers_does_not_skip(tmp_path):
    """THE PCP-28572 regression: the token exists (written by cli-full-automation) but MCP
    Servers were never enabled, so the task must still run page_setting.py."""
    proc, ran = _run(tmp_path, report="ENV:\n  REPORT_OAUTH_TOKEN: true\n")
    assert ran, proc.stdout + proc.stderr
    assert "Exiting..." not in proc.stdout


def test_token_with_mcp_servers_disabled_does_not_skip(tmp_path):
    proc, ran = _run(tmp_path, report="ENV:\n  REPORT_OAUTH_TOKEN: true\n  ENABLE_MCP_SERVER: false\n")
    assert ran, proc.stdout + proc.stderr


def test_token_and_mcp_servers_done_skips(tmp_path):
    proc, ran = _run(tmp_path, report="ENV:\n  REPORT_OAUTH_TOKEN: true\n  ENABLE_MCP_SERVER: true\n")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert not ran
    assert "OAuth Token exists and MCP Servers are enabled. Exiting..." in proc.stdout


def test_mcp_servers_enabled_without_token_does_not_skip(tmp_path):
    proc, ran = _run(tmp_path, report="ENV:\n  ENABLE_MCP_SERVER: true\n")
    assert ran, proc.stdout + proc.stderr


def test_no_report_runs_page_setting(tmp_path):
    proc, ran = _run(tmp_path)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert ran


def test_failed_page_setting_fails_the_task(tmp_path):
    """THE PCP-28572 regression: a failed page_setting.py (e.g. the login missed the
    first-login password reset) must fail the task so that retryCount retries it."""
    proc, ran = _run(tmp_path, rc=1)
    assert ran
    assert "python return code: 1" in proc.stdout
    assert proc.returncode == 1
