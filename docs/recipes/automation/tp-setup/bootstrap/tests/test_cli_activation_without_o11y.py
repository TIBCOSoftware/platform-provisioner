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
# PCP-27810 — the activation (license) upload must not depend on TP_AUTO_IS_CONFIG_O11Y.
#
# In CLI mode three early exits in page_cli.py were keyed on the o11y flag and took the
# license upload down with them:
#
#   Global  _run_api_steps      `return` before "Step 3" (SUBSCRIPTION-scope upload)
#   DP      _run_dp_o11y        `return` before _run_dp_activation_upload
#   BMDP    _run_api_bmdp_config  upload nested inside `if ENV.TP_AUTO_IS_CONFIG_O11Y:`
#
# With the flag false (the ENV default) no data plane ever got an activation file, so every
# Flogo app CrashLooped on TIBCO_FLOGO_CCS while the pipeline stayed green. PCP-23558
# decoupled o11y *failure* from the upload; this decouples the o11y *flag* from it.
#
# Contract asserted here:
#   * flag false + license file present -> Global, DP and BMDP uploads still happen and the
#     `activation` report key is recorded; no o11y call is made
#   * flag true                          -> unchanged (o11y first, then upload)
#   * license file missing / upload fails -> never fatal
#   * license missing AND an app capability (Flogo/BWCE) enabled -> a warning is emitted
#   * source-level guard: no page_cli.py branch on the flag may enclose or early-exit past
#     a license-upload call (the shape of this bug)

import ast
import threading
from pathlib import Path
from unittest.mock import MagicMock

import pytest

import page_cli
from utils.env import ENV

PAGE_CLI_PATH = Path(page_cli.__file__).resolve()

DP_NAME = "k8s-auto-dp1"
BMDP_NAME = "k8s-auto-bmdp1"
GLOBAL_NAME = "Global"


# ---------------------------------------------------------------------------
# Helpers (copied from tests/test_po_cli_o11y.py, adapted for a configurable flag)
# ---------------------------------------------------------------------------

def _make_cli():
    cli = MagicMock()
    cli.orchestrator.report_lock = None      # take the no-lock branch
    cli.resource.create_o11y_resources.return_value = "ok"
    return cli


def _patch_bmdp_api(monkeypatch):
    """Neutralize everything _run_api_bmdp_config does besides o11y + activation."""
    for name in ("ConsoleApiClient", "BmdpBw5Api", "BmdpBw6Api", "BmdpEmsApi",
                 "ApiUserPermission", "LicenseApi", "ReportYaml", "Helper"):
        monkeypatch.setattr(page_cli, name, MagicMock())
    for flag in ("TP_AUTO_IS_ENABLE_RVDM", "TP_AUTO_IS_ENABLE_EMSDM", "TP_AUTO_IS_ENABLE_BW6DM"):
        monkeypatch.setattr(type(ENV), flag, False)


def _report(monkeypatch, confirmed_key=None):
    """ReportYaml mock: nothing recorded yet, except `confirmed_key` which reads back 'true'."""
    report = MagicMock()
    report.get_dataplane_info.side_effect = (
        lambda _dp, key: "true" if key == confirmed_key else "")
    monkeypatch.setattr(page_cli, "ReportYaml", report)
    return report


def _set_o11y_flag(monkeypatch, value):
    monkeypatch.setattr(type(ENV), "TP_AUTO_IS_CONFIG_O11Y", value)


def _disable_app_capabilities(monkeypatch):
    for flag in ("TP_AUTO_IS_PROVISION_FLOGO", "TP_AUTO_IS_PROVISION_BWCE"):
        monkeypatch.setattr(type(ENV), flag, False)


def _license_file(monkeypatch, tmp_path):
    f = tmp_path / "license-file.bin"
    f.write_bytes(b"license")
    monkeypatch.setattr(type(ENV), "TP_AUTO_LICENSE_FILE_PATH", str(f))
    return str(f)


def _no_license_file(monkeypatch, tmp_path):
    missing = str(tmp_path / "does-not-exist.bin")
    monkeypatch.setattr(type(ENV), "TP_AUTO_LICENSE_FILE_PATH", missing)
    return missing


def _license_api(monkeypatch, upload_result=True):
    api = MagicMock()
    api.return_value.upload_license_file.return_value = upload_result
    monkeypatch.setattr(page_cli, "LicenseApi", api)
    return api


def _patch_global(monkeypatch, flag, upload_result=True):
    """Everything _run_api_steps needs: token + cp_url from env, mocked report/api/o11y."""
    _set_o11y_flag(monkeypatch, flag)
    monkeypatch.setattr(type(ENV), "TP_AUTO_DP_NAME_GLOBAL", GLOBAL_NAME)
    monkeypatch.setenv("TIBCOP_CLI_OAUTH_TOKEN", "tok")
    monkeypatch.setenv("TIBCOP_CLI_CPURL", "https://cp.example.com")
    report = MagicMock()
    monkeypatch.setattr(page_cli, "ReportYaml", report)
    configure = MagicMock(return_value=True)
    monkeypatch.setattr(page_cli, "_configure_o11y", configure)
    api = _license_api(monkeypatch, upload_result)
    return report, configure, api


def _patch_dp(monkeypatch, flag, activation_recorded=""):
    """A DP whose id / CP url / token all resolve; o11y step mocked."""
    _set_o11y_flag(monkeypatch, flag)
    report = MagicMock()
    report.get_dataplane_info.side_effect = (
        lambda _dp, key: activation_recorded if key == "activation" else "")
    monkeypatch.setattr(page_cli, "ReportYaml", report)
    configure = MagicMock(return_value=True)
    monkeypatch.setattr(page_cli, "_configure_o11y", configure)
    api = _license_api(monkeypatch)
    cli = _make_cli()
    cli.dataplane.get_dataplane_id.return_value = "dp-abc123"
    cli.base.CUSTOM_ENV = {"TIBCOP_CLI_CPURL": "https://cp.example.com",
                           "TIBCOP_CLI_OAUTH_TOKEN": "tok"}
    return cli, report, configure, api


def _patch_bmdp(monkeypatch, flag, upload_result=True):
    _patch_bmdp_api(monkeypatch)
    _set_o11y_flag(monkeypatch, flag)
    report = page_cli.ReportYaml
    configure = MagicMock(return_value=True)
    monkeypatch.setattr(page_cli, "_configure_o11y", configure)
    api = _license_api(monkeypatch, upload_result)
    return report, configure, api


def _activation_recorded(report, subject):
    return any(c.args[:3] == (subject, "activation", "uploaded")
               for c in report.set_dataplane_info.call_args_list)


def _license_warnings(logger):
    return [c for c in logger.warning.call_args_list
            if "licen" in " ".join(str(a) for a in c.args).lower()]


# ---------------------------------------------------------------------------
# Global (_run_api_steps)
# ---------------------------------------------------------------------------

def test_global_upload_happens_with_o11y_disabled(monkeypatch, tmp_path):
    """1. The Global SUBSCRIPTION-scope upload no longer sits behind the o11y flag."""
    path = _license_file(monkeypatch, tmp_path)
    report, configure, api = _patch_global(monkeypatch, flag=False)

    page_cli._run_api_steps()

    configure.assert_not_called()                      # o11y really is skipped
    api.assert_called_once_with("https://cp.example.com", "tok")
    api.return_value.upload_license_file.assert_called_once_with(path, dp_id=None)
    report.set_dataplane_info.assert_any_call(GLOBAL_NAME, "activation", "uploaded")


def test_global_o11y_enabled_still_configures_then_uploads(monkeypatch, tmp_path):
    """2. flag=true is unchanged: o11y first, then the upload, both exactly once."""
    path = _license_file(monkeypatch, tmp_path)
    report, configure, api = _patch_global(monkeypatch, flag=True)
    order = []
    configure.side_effect = lambda *a, **k: order.append("o11y") or True
    api.return_value.upload_license_file.side_effect = lambda *a, **k: order.append("upload") or True

    page_cli._run_api_steps()

    assert order == ["o11y", "upload"]
    configure.assert_called_once_with(GLOBAL_NAME)
    api.return_value.upload_license_file.assert_called_once_with(path, dp_id=None)
    report.set_dataplane_info.assert_any_call(GLOBAL_NAME, "activation", "uploaded")


def test_global_o11y_failure_still_aborts_when_enabled(monkeypatch, tmp_path):
    """3. A failed Global o11y with the flag on is still fatal (PCP-23553)."""
    _license_file(monkeypatch, tmp_path)
    _, configure, api = _patch_global(monkeypatch, flag=True)
    configure.return_value = False

    with pytest.raises(RuntimeError, match="Global o11y"):
        page_cli._run_api_steps()


@pytest.mark.parametrize("flag", [False, True])
def test_global_missing_license_is_not_fatal(monkeypatch, tmp_path, flag):
    """4. No license file: no raise, no upload, no activation key."""
    _no_license_file(monkeypatch, tmp_path)
    report, _, api = _patch_global(monkeypatch, flag=flag)

    page_cli._run_api_steps()                          # must not raise

    api.return_value.upload_license_file.assert_not_called()
    assert not _activation_recorded(report, GLOBAL_NAME)


@pytest.mark.parametrize("flag", [False, True])
def test_global_upload_failure_is_not_fatal_and_records_nothing(monkeypatch, tmp_path, flag):
    """6. upload_license_file() returning False: warn, no raise, no activation key."""
    _license_file(monkeypatch, tmp_path)
    report, _, api = _patch_global(monkeypatch, flag=flag, upload_result=False)

    page_cli._run_api_steps()

    api.return_value.upload_license_file.assert_called_once()
    assert not _activation_recorded(report, GLOBAL_NAME)


# ---------------------------------------------------------------------------
# DP (_run_dp_o11y)
# ---------------------------------------------------------------------------

def test_dp_upload_happens_at_dp_scope_with_o11y_disabled(monkeypatch, tmp_path):
    """7. THE reported symptom: a DP with no activation because o11y was off."""
    path = _license_file(monkeypatch, tmp_path)
    cli, report, configure, api = _patch_dp(monkeypatch, flag=False)

    page_cli._run_dp_o11y(cli, DP_NAME)

    configure.assert_not_called()
    api.return_value.upload_license_file.assert_called_once_with(path, "dp-abc123")
    report.set_dataplane_info.assert_any_call(DP_NAME, "activation", "uploaded")
    # no lying o11y report either
    for call in report.set_dataplane_info.call_args_list:
        assert call.args[:2] != (DP_NAME, "o11yResources")


def test_dp_o11y_enabled_unchanged(monkeypatch, tmp_path):
    """flag=true: switch to Global and upload, as before."""
    path = _license_file(monkeypatch, tmp_path)
    cli, report, configure, api = _patch_dp(monkeypatch, flag=True)

    page_cli._run_dp_o11y(cli, DP_NAME)

    configure.assert_called_once_with(DP_NAME)
    api.return_value.upload_license_file.assert_called_once_with(path, "dp-abc123")
    report.set_dataplane_info.assert_any_call(DP_NAME, "o11yResources", True)
    report.set_dataplane_info.assert_any_call(DP_NAME, "activation", "uploaded")


def test_dp_activation_already_recorded_is_not_reuploaded_with_o11y_disabled(monkeypatch, tmp_path):
    """8. Re-run idempotency: `activation` already in the report -> no second PUT."""
    _license_file(monkeypatch, tmp_path)
    cli, report, configure, api = _patch_dp(monkeypatch, flag=False, activation_recorded="uploaded")

    page_cli._run_dp_o11y(cli, DP_NAME)

    api.return_value.upload_license_file.assert_not_called()
    configure.assert_not_called()


@pytest.mark.parametrize("flag", [False, True])
def test_dp_missing_license_is_a_silent_non_fatal_skip(monkeypatch, tmp_path, flag):
    """9. No license file: no raise, no upload, no activation key."""
    _no_license_file(monkeypatch, tmp_path)
    _disable_app_capabilities(monkeypatch)
    cli, report, _, api = _patch_dp(monkeypatch, flag=flag)

    page_cli._run_dp_o11y(cli, DP_NAME)

    api.return_value.upload_license_file.assert_not_called()
    assert not _activation_recorded(report, DP_NAME)


# ---------------------------------------------------------------------------
# BMDP (_run_api_bmdp_config)
# ---------------------------------------------------------------------------

def test_bmdp_upload_happens_with_o11y_disabled(monkeypatch, tmp_path):
    """10. The BMDP upload was nested inside `if ENV.TP_AUTO_IS_CONFIG_O11Y:`."""
    path = _license_file(monkeypatch, tmp_path)
    report, configure, api = _patch_bmdp(monkeypatch, flag=False)

    page_cli._run_api_bmdp_config(BMDP_NAME, threading.Lock())

    configure.assert_not_called()
    api.return_value.upload_license_file.assert_called_once()
    assert api.return_value.upload_license_file.call_args.args[0] == path
    report.set_dataplane_info.assert_any_call(BMDP_NAME, "activation", "uploaded")
    for call in report.set_dataplane_info.call_args_list:
        assert call.args[:2] != (BMDP_NAME, "o11yResources")


def test_bmdp_o11y_enabled_unchanged(monkeypatch, tmp_path):
    """11. flag=true: switch + upload, once each (no double upload from the new path)."""
    path = _license_file(monkeypatch, tmp_path)
    report, configure, api = _patch_bmdp(monkeypatch, flag=True)

    page_cli._run_api_bmdp_config(BMDP_NAME, threading.Lock())

    configure.assert_called_once_with(BMDP_NAME, is_bmdp=True)
    api.return_value.upload_license_file.assert_called_once()
    assert api.return_value.upload_license_file.call_args.args[0] == path
    report.set_dataplane_info.assert_any_call(BMDP_NAME, "o11yResources", True)
    report.set_dataplane_info.assert_any_call(BMDP_NAME, "activation", "uploaded")


@pytest.mark.parametrize("flag", [False, True])
def test_bmdp_missing_license_is_non_fatal(monkeypatch, tmp_path, flag):
    _no_license_file(monkeypatch, tmp_path)
    report, _, api = _patch_bmdp(monkeypatch, flag=flag)

    page_cli._run_api_bmdp_config(BMDP_NAME, threading.Lock())      # must not raise

    api.return_value.upload_license_file.assert_not_called()
    assert not _activation_recorded(report, BMDP_NAME)


# ---------------------------------------------------------------------------
# run(): the CLI activation-server fallback after a Global upload
# ---------------------------------------------------------------------------

def test_run_skips_activation_server_creation_after_global_upload_with_o11y_disabled(monkeypatch, tmp_path):
    """12. Real _run_api_steps feeds run(): once Global.activation=uploaded is recorded
    (now also with the flag off), the CLI activation-server fallback must not fire."""
    _license_file(monkeypatch, tmp_path)
    store = {}
    report = MagicMock()
    report.set_dataplane_info.side_effect = lambda dp, key, val: store.__setitem__((dp, key), val)
    report.get_dataplane_info.side_effect = lambda dp, key: store.get((dp, key), "")
    _, configure, api = _patch_global(monkeypatch, flag=False)
    monkeypatch.setattr(page_cli, "ReportYaml", report)           # stateful, replaces _patch_global's

    monkeypatch.setattr(type(ENV), "TP_ACTIVATION_URL", "https://act.example.com:7070/?fp=abc")
    monkeypatch.setattr(type(ENV), "TP_AUTO_IS_CREATE_DP", False)
    monkeypatch.setattr(type(ENV), "TP_AUTO_IS_CREATE_BMDP", False)
    monkeypatch.setattr(type(ENV), "pre_check", lambda self: None)
    monkeypatch.setattr(page_cli, "Util", MagicMock())
    cli = _make_cli()
    monkeypatch.setattr(page_cli, "TibcopCLI", MagicMock(from_env=MagicMock(return_value=cli)))

    page_cli.run()

    assert store.get((GLOBAL_NAME, "activation")) == "uploaded"
    cli.resource.create_activation_server.assert_not_called()


# ---------------------------------------------------------------------------
# Missing license + an app capability that needs it -> warn (still non-fatal)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("capability_flag", ["TP_AUTO_IS_PROVISION_FLOGO", "TP_AUTO_IS_PROVISION_BWCE"])
@pytest.mark.parametrize("o11y_flag", [False, True])
def test_global_warns_when_license_missing_and_app_capability_enabled(monkeypatch, tmp_path, capability_flag, o11y_flag):
    """14. Flogo/BWCE need the entitlement; a missing license file would otherwise only
    surface later as a CrashLoop. The warning is asserted on ColorLogger.warning, not on
    whichever helper emits it."""
    _no_license_file(monkeypatch, tmp_path)
    _disable_app_capabilities(monkeypatch)
    monkeypatch.setattr(type(ENV), capability_flag, True)
    _patch_global(monkeypatch, flag=o11y_flag)
    logger = MagicMock()
    monkeypatch.setattr(page_cli, "ColorLogger", logger)

    page_cli._run_api_steps()                          # still non-fatal

    assert _license_warnings(logger), (
        "license file missing with an app capability enabled must emit a warning; "
        f"saw warnings: {logger.warning.call_args_list}")


@pytest.mark.parametrize("capability_flag", ["TP_AUTO_IS_PROVISION_FLOGO", "TP_AUTO_IS_PROVISION_BWCE"])
def test_dp_warns_when_license_missing_and_app_capability_enabled(monkeypatch, tmp_path, capability_flag):
    _no_license_file(monkeypatch, tmp_path)
    _disable_app_capabilities(monkeypatch)
    monkeypatch.setattr(type(ENV), capability_flag, True)
    cli, _, _, api = _patch_dp(monkeypatch, flag=False)
    logger = MagicMock()
    monkeypatch.setattr(page_cli, "ColorLogger", logger)

    page_cli._run_dp_o11y(cli, DP_NAME)                # still non-fatal

    api.return_value.upload_license_file.assert_not_called()
    assert _license_warnings(logger), (
        f"saw warnings: {logger.warning.call_args_list}")


def test_no_license_warning_when_no_app_capability_is_enabled(monkeypatch, tmp_path):
    """The warning is about apps that need the entitlement; infra-only runs stay quiet."""
    _no_license_file(monkeypatch, tmp_path)
    _disable_app_capabilities(monkeypatch)
    _patch_global(monkeypatch, flag=False)
    logger = MagicMock()
    monkeypatch.setattr(page_cli, "ColorLogger", logger)

    page_cli._run_api_steps()

    assert not _license_warnings(logger), (
        f"unexpected license warning: {_license_warnings(logger)}")


def test_no_license_warning_when_license_present(monkeypatch, tmp_path):
    _license_file(monkeypatch, tmp_path)
    monkeypatch.setattr(type(ENV), "TP_AUTO_IS_PROVISION_FLOGO", True)
    _patch_global(monkeypatch, flag=False)
    logger = MagicMock()
    monkeypatch.setattr(page_cli, "ColorLogger", logger)

    page_cli._run_api_steps()

    assert not _license_warnings(logger)


# ---------------------------------------------------------------------------
# 13. Source-level guard: the flag must never gate a license upload
# ---------------------------------------------------------------------------

_UPLOAD_NAMES = {"LicenseApi", "upload_license_file",
                 "_run_dp_activation_upload", "_run_bmdp_activation_upload"}
_FLAG = "TP_AUTO_IS_CONFIG_O11Y"


def _call_name(node):
    f = node.func
    return f.id if isinstance(f, ast.Name) else getattr(f, "attr", None)


def _upload_calls(nodes):
    """(lineno, name) of every license-upload call under `nodes`."""
    found = []
    for n in nodes:
        for sub in ast.walk(n):
            if isinstance(sub, ast.Call) and _call_name(sub) in _UPLOAD_NAMES:
                found.append((sub.lineno, _call_name(sub)))
    return found


def _tests_flag(test):
    return any(isinstance(n, ast.Attribute) and n.attr == _FLAG for n in ast.walk(test))


def _has_return(stmts):
    return any(isinstance(s, ast.Return) for st in stmts for s in ast.walk(st))


def test_o11y_flag_never_gates_a_license_upload():
    """Parsed, not regexed (a line pattern misses wrapped calls). For every branch on the
    flag, an upload must be reachable when the flag is FALSE. The two shapes of the bug:

      nested:  `if ENV.TP_AUTO_IS_CONFIG_O11Y: ... upload ...`          (BMDP, before)
      early:   `if not ENV.TP_AUTO_IS_CONFIG_O11Y: return` ... upload   (Global/DP, before)

    A disabled arm that performs the upload itself before returning is fine.
    """
    tree = ast.parse(PAGE_CLI_PATH.read_text(encoding="utf-8"))

    # Non-vacuity: the guard is meaningless if it sees neither side of the relationship.
    all_uploads = _upload_calls([tree])
    flag_refs = [n for n in ast.walk(tree) if isinstance(n, ast.Attribute) and n.attr == _FLAG]
    assert len(all_uploads) >= 3, f"expected >=3 license-upload call sites in page_cli.py, saw {all_uploads}"
    assert flag_refs, f"expected page_cli.py to still reference {_FLAG}"

    offenders = []
    for fn in (n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))):
        for stmt in ast.walk(fn):
            if not (isinstance(stmt, ast.If) and _tests_flag(stmt.test)):
                continue
            negated = isinstance(stmt.test, ast.UnaryOp) and isinstance(stmt.test.op, ast.Not)
            enabled, disabled = (stmt.orelse, stmt.body) if negated else (stmt.body, stmt.orelse)
            enabled_uploads = _upload_calls(enabled)
            disabled_uploads = _upload_calls(disabled)
            after = [u for u in _upload_calls(fn.body) if u[0] > stmt.end_lineno]
            falls_through = not _has_return(disabled)
            if not (enabled_uploads or after):
                continue                                  # this branch is unrelated to uploads
            if disabled_uploads or (falls_through and after):
                continue                                  # an upload is reachable with the flag off
            offenders.append(
                f"{fn.name}: {_FLAG} branch at line {stmt.lineno} leaves no license upload "
                f"reachable when the flag is false (enabled-arm uploads={enabled_uploads}, "
                f"uploads after={after}, disabled arm returns={not falls_through})")
    assert not offenders, (
        "the license upload must not depend on TP_AUTO_IS_CONFIG_O11Y (PCP-27810):\n  "
        + "\n  ".join(sorted(set(offenders))))
