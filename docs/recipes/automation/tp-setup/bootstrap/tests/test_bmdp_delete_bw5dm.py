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
# case.bmdp_delete_bw5dm decides whether there is a BW5 domain to delete (PCP-28817).
# Helper.get_command_output returns "" for an empty listing and None only when the command
# fails. The old `helm ls ... is None` test read "no release" as "deployed" (it ran the cleanup
# against nothing and reported success) and read a failed query as "not deployed" (exit 0
# although nothing was checked).

import os
import shutil
import subprocess

import pytest

from case import bmdp_delete_bw5dm

RELEASE = "bw5dm\tbw5dm\t1\t2026-11-17 17:00:00 +0000 UTC\tdeployed\tbw5dm-0.1.0\t1.0"
NAMESPACE = "bw5dm   Active   3d"


def _cluster(monkeypatch, releases, namespace):
    def fake(command, *args, **kwargs):
        assert command.startswith(("helm ls -a -n bw5dm", "kubectl get namespace bw5dm")), command
        return releases if command.startswith("helm") else namespace

    monkeypatch.setattr(bmdp_delete_bw5dm.Helper, "get_command_output", staticmethod(fake))


def _exit_code(monkeypatch, releases, namespace):
    _cluster(monkeypatch, releases, namespace)
    try:
        bmdp_delete_bw5dm.check_bw5dm_status()
    except SystemExit as exited:
        return exited.code
    return None  # continue to the cleanup


def test_stops_cleanly_when_nothing_is_deployed(monkeypatch):
    assert _exit_code(monkeypatch, "", "") == 0


@pytest.mark.parametrize("releases, namespace", [(None, ""), ("", None)], ids=["helm-failed", "kubectl-failed"])
def test_failed_query_is_an_error_not_nothing_to_delete(monkeypatch, releases, namespace):
    assert _exit_code(monkeypatch, releases, namespace) == 1


@pytest.mark.parametrize("releases, namespace", [(RELEASE, NAMESPACE), ("", NAMESPACE), (RELEASE, "")],
                         ids=["release-and-namespace", "leftover-namespace-only", "release-only"])
def test_continues_to_cleanup_when_anything_is_left(monkeypatch, releases, namespace):
    assert _exit_code(monkeypatch, releases, namespace) is None


def _bash():
    bash = shutil.which("bash")
    if not bash:
        pytest.skip("bash not available")
    return bash


@pytest.mark.parametrize("helm_rc, kubectl_rc, expected", [(1, 0, 0), (0, 0, 0), (0, 1, 1)],
                         ids=["no-release-namespace-deleted", "release-and-namespace-deleted", "namespace-delete-failed"])
def test_cleanup_script_result_is_the_namespace_delete(tmp_path, helm_rc, kubectl_rc, expected):
    # A leftover namespace has no release, so `helm uninstall` failing must not fail the script;
    # a failed namespace delete must.
    for tool, rc in (("helm", helm_rc), ("kubectl", kubectl_rc)):
        fake = tmp_path / tool
        fake.write_text(f"#!/bin/sh\nexit {rc}\n")
        fake.chmod(0o755)
    script = tmp_path / "cleanup.sh"
    script.write_text(bmdp_delete_bw5dm.delete_bw5dm_command() + "\n")
    env = {**os.environ, "PATH": f"{tmp_path.as_posix()}{os.pathsep}{os.environ.get('PATH', '')}"}
    result = subprocess.run([_bash(), "-c", f'PATH="{tmp_path.as_posix()}:$PATH"; . "{script.as_posix()}"'],
                            env=env, capture_output=True)
    assert result.returncode == expected, result.stderr


def _run_main(monkeypatch, tmp_path, script_fails):
    _cluster(monkeypatch, RELEASE, NAMESPACE)
    monkeypatch.setattr(bmdp_delete_bw5dm.Util, "save_command_to_file",
                        staticmethod(lambda command, filename: str(tmp_path / filename)))
    calls = []

    def run_shell_file(script_path, custom_env_dict=None, raise_on_failure=False):
        calls.append(raise_on_failure)
        if script_fails and raise_on_failure:
            raise subprocess.CalledProcessError(1, script_path)
        return ""

    monkeypatch.setattr(bmdp_delete_bw5dm.Helper, "run_shell_file", staticmethod(run_shell_file))
    try:
        bmdp_delete_bw5dm.main()
    except SystemExit as exited:
        return exited.code, calls
    return None, calls


def test_failed_cleanup_fails_the_case(monkeypatch, tmp_path):
    # Before: run_shell_file swallowed the failure and the case printed success with exit 0.
    assert _run_main(monkeypatch, tmp_path, script_fails=True) == (1, [True])


def test_successful_cleanup_completes(monkeypatch, tmp_path):
    assert _run_main(monkeypatch, tmp_path, script_fails=False) == (None, [True])
