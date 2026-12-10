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
# PCP-25534 — a box built through the CLI/API path left the CP admin in CP's forced
# first-login password reset, because nothing on that path ever logged in to the admin UI.
# Every later admin-UI consumer landed on "Reset Password / Time for a fresh start"
# (reproduced on ins-owen-mcp-292, 2026-11-30). The active-user task now completes the
# admin's first login between the admin bootstrap (/init) and the subscription:
#   * not before /init — an admin UI login first makes /init answer 403 ATMOSPHERE-11006;
#   * not after the subscription — a retry would stop at "host_prefix has been used in
#     another account" (seen re-running active-user on ins-owen-mcp-292) and never log in.

from unittest.mock import MagicMock

import pytest

import page_auth
from api_object import api_auth
import page_object.po_auth as po_auth_module


@pytest.fixture
def calls(monkeypatch):
    """Run the REAL ApiAuth.init_cp_user with its two network steps stubbed, and record the
    order of admin bootstrap, browser, admin login and subscription."""
    log = []
    monkeypatch.setattr(api_auth.ReportYaml, "set", staticmethod(lambda *_a: None))
    monkeypatch.setattr(api_auth.ApiAuth, "ensure_admin_token", lambda self: log.append("admin-bootstrap") or "tok")
    monkeypatch.setattr(api_auth.ApiAuth, "provision_cp_subscription",
                        lambda self, *_a: log.append("subscription") or {})
    monkeypatch.setattr(page_auth.Util, "browser_launch", staticmethod(lambda: log.append("browser") or MagicMock()))
    monkeypatch.setattr(page_auth.Util, "browser_close", staticmethod(lambda: log.append("close")))

    def _exit_error(message, page=None, filename=""):
        log.append("exit-error")
        raise SystemExit(1)

    monkeypatch.setattr(page_auth.Util, "exit_error", staticmethod(_exit_error))
    return log


def _admin_login(monkeypatch, calls, result):
    def _login(self, _retry_after_reset=False):
        calls.append("admin-login")
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(po_auth_module.PageObjectAuth, "login_admin_user", _login)


def test_admin_first_login_runs_between_admin_bootstrap_and_subscription(monkeypatch, calls):
    _admin_login(monkeypatch, calls, True)

    page_auth._run_api_path()

    assert calls == ["admin-bootstrap", "browser", "admin-login", "close", "subscription"]


def test_admin_login_failure_fails_the_task_before_the_subscription(monkeypatch, calls):
    """A silent pass is the bug. The task must exit non-zero, and must do so before the
    subscription exists, so that its retry reaches the admin login again."""
    _admin_login(monkeypatch, calls, False)

    with pytest.raises(SystemExit) as exc:
        page_auth._run_api_path()

    assert exc.value.code == 1
    assert calls == ["admin-bootstrap", "browser", "admin-login", "exit-error"]


def test_admin_login_exception_fails_the_task_before_the_subscription(monkeypatch, calls):
    _admin_login(monkeypatch, calls, RuntimeError("reset form never became visible"))

    with pytest.raises(SystemExit):
        page_auth._run_api_path()

    assert calls[-1] == "exit-error"
    assert "subscription" not in calls


def test_no_admin_ui_login_when_admin_bootstrap_fails(monkeypatch, calls):
    """No admin UI login when /init did not succeed: a UI login before /init makes the
    retried /init answer 403 ATMOSPHERE-11006."""
    _admin_login(monkeypatch, calls, True)

    def _failing_bootstrap(self):
        calls.append("admin-bootstrap")
        raise api_auth.ApiAuthError("init failed")

    monkeypatch.setattr(api_auth.ApiAuth, "ensure_admin_token", _failing_bootstrap)

    with pytest.raises(api_auth.ApiAuthError):
        page_auth._run_api_path()

    assert calls == ["admin-bootstrap"]


def test_init_cp_user_without_hook_is_unchanged(monkeypatch, calls):
    """Other callers of init_cp_user pass no hook and get the old two-step behaviour."""
    api_auth.ApiAuth.__new__(api_auth.ApiAuth).init_cp_user("e", "p", "pw")

    assert calls == ["admin-bootstrap", "subscription"]
