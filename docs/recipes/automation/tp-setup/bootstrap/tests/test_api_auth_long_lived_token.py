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
# PCP-28572 (addendum) — the CLI path's automation/auto-token expired after 8 hours.
#
# ApiAuth.bootstrap_tenant_token() stored the client_credentials access token itself, whose
# lifetime is the IdM default (8 h) and which nothing refreshes; the post-install autorun
# outlived it and its o11y steps failed with 401. It now uses that token only to call the
# OAuth Access Token API the Settings page uses (/cp/v1/oauth2/tokens/generate) with
# TP_AUTO_TOKEN_DURATION / TP_AUTO_TOKEN_DURATION_UNIT, and stores the generated token.
#
# The client side runs against a real local HTTP server that mimics the CP endpoints,
# including IdM's rejection of a duplicate token name.

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs

import pytest
import requests

import page_cli
from api_object.api_auth import ApiAuth
from api_object.client import ConsoleApiClient
from utils.env import ENV

BOOTSTRAP = "cc-token-8h"
GENERATED = "generated-long-lived-token"


class _FakeCp:
    """/cp/v1/oauth2/tokens{,/generate,/revoke} and /cp/v1/whoami, Bearer-checked."""

    def __init__(self, tokens=(), whoami_status=200):
        self.tokens = [dict(t) for t in tokens]
        self.whoami_status = whoami_status
        self.requests = []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _reply(self, status, body):
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _record(self):
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length).decode() if length else ""
                fake.requests.append({
                    "method": self.command, "path": self.path, "body": raw,
                    "auth": self.headers.get("Authorization"),
                    "content_type": self.headers.get("Content-Type"),
                })
                return {k: v[0] for k, v in parse_qs(raw).items()}

            def do_GET(self):
                self._record()
                if self.path == "/cp/v1/whoami":
                    if fake.whoami_status == 200:
                        return self._reply(200, {"email": "cp-sub1@tibco.com", "gsbc": "sub"})
                    return self._reply(fake.whoami_status, {"error": "Invalid or expired access-token"})
                if self.headers.get("Authorization") != f"Bearer {BOOTSTRAP}":
                    return self._reply(401, {"error": "unauthorized"})
                if self.path == "/cp/v1/oauth2/tokens":
                    return self._reply(200, fake.tokens)
                return self._reply(404, {})

            def do_POST(self):
                form = self._record()
                if self.headers.get("Authorization") != f"Bearer {BOOTSTRAP}":
                    return self._reply(401, {"error": "unauthorized"})
                if self.path == "/cp/v1/oauth2/tokens/revoke":
                    fake.tokens = [t for t in fake.tokens if t["name"] != form.get("name")]
                    return self._reply(200, {"message": "Access token(s), if existing, were revoked successfully."})
                if self.path == "/cp/v1/oauth2/tokens/generate":
                    if any(t["name"] == form.get("name") for t in fake.tokens):
                        return self._reply(400, {"error_description": "Invalid request: Duplicate AccessToken name."})
                    fake.tokens.append({"name": form["name"], "validity": int(form["maximum_validity"])})
                    return self._reply(200, {"access_token": GENERATED, "scope": form.get("scope"),
                                             "token_type": "Bearer", "expires_in": int(form["maximum_validity"])})
                return self._reply(404, {})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def fake_cp():
    servers = []

    def make(**kwargs):
        server = _FakeCp(**kwargs)
        servers.append(server)
        return server

    yield make
    for server in servers:
        server.close()


# --- validity -----------------------------------------------------------------------------

@pytest.mark.parametrize("duration,unit,seconds", [
    ("12", "Months", 31536000),  # the default: exactly the Settings page's 365-day cap
    ("3", "Months", 7884000),
    ("8", "Hours", 28800),
    (30, "Days", 2592000),
    ("90", "Minutes", 5400),
])
def test_validity_matches_the_settings_page(duration, unit, seconds):
    assert ConsoleApiClient.oauth_token_validity_seconds(duration, unit) == seconds


@pytest.mark.parametrize("duration,unit", [("13", "Months"), ("0", "Days"), ("1", "Weeks"), ("1", "months")])
def test_validity_rejects_what_the_settings_page_rejects(duration, unit):
    with pytest.raises(ValueError):
        ConsoleApiClient.oauth_token_validity_seconds(duration, unit)


# --- client -------------------------------------------------------------------------------

def test_generate_sends_the_settings_page_form(fake_cp):
    cp = fake_cp()
    token = ConsoleApiClient(cp.url, BOOTSTRAP).generate_oauth_token("auto-token", 31536000)
    assert token == GENERATED
    req = cp.requests[-1]
    assert req["path"] == "/cp/v1/oauth2/tokens/generate"
    assert req["content_type"] == "application/x-www-form-urlencoded"
    assert parse_qs(req["body"]) == {"name": ["auto-token"], "scope": ["TSC"], "maximum_validity": ["31536000"]}


def test_generate_without_access_token_raises(fake_cp):
    cp = fake_cp()
    client = ConsoleApiClient(cp.url, BOOTSTRAP)
    with patch.object(client, "_request", return_value={"message": "ok"}):
        with pytest.raises(RuntimeError, match="no access_token"):
            client.generate_oauth_token("auto-token", 60)


# --- ApiAuth._generate_auto_token ---------------------------------------------------------

ENV_T = type(ENV)


def _generate(cp, monkeypatch, duration="12", unit="Months"):
    monkeypatch.setattr(ENV_T, "TP_AUTO_TOKEN_DURATION", duration)
    monkeypatch.setattr(ENV_T, "TP_AUTO_TOKEN_DURATION_UNIT", unit)
    return ApiAuth._generate_auto_token(cp.url, BOOTSTRAP)


def test_generated_token_honours_the_configured_duration(fake_cp, monkeypatch):
    cp = fake_cp()
    assert _generate(cp, monkeypatch, "12", "Months") == GENERATED
    assert [t for t in cp.tokens if t["name"] == ENV.TP_AUTO_TOKEN_NAME][0]["validity"] == 31536000


def test_an_existing_token_of_the_same_name_is_revoked_first(fake_cp, monkeypatch):
    """Re-running the bootstrap (e.g. the cached token was rejected) must not hit IdM's
    duplicate-name rejection."""
    cp = fake_cp(tokens=[{"name": ENV.TP_AUTO_TOKEN_NAME, "validity": 28800},
                         {"name": "someone-else", "validity": 60}])
    assert _generate(cp, monkeypatch) == GENERATED
    paths = [r["path"] for r in cp.requests]
    assert paths.index("/cp/v1/oauth2/tokens/revoke") < paths.index("/cp/v1/oauth2/tokens/generate")
    assert {t["name"] for t in cp.tokens} == {ENV.TP_AUTO_TOKEN_NAME, "someone-else"}


def test_no_revoke_when_no_token_of_that_name(fake_cp, monkeypatch):
    cp = fake_cp(tokens=[{"name": "someone-else", "validity": 60}])
    _generate(cp, monkeypatch)
    assert "/cp/v1/oauth2/tokens/revoke" not in [r["path"] for r in cp.requests]


def test_every_call_authenticates_with_the_client_credentials_token(fake_cp, monkeypatch):
    cp = fake_cp()
    _generate(cp, monkeypatch)
    assert cp.requests and all(r["auth"] == f"Bearer {BOOTSTRAP}" for r in cp.requests)


# --- ApiAuth.bootstrap_tenant_token -------------------------------------------------------

def test_bootstrap_stores_the_generated_token_not_the_client_credentials_token(fake_cp):
    """THE PCP-28572 regression: the auto-token secret held the 8 h client_credentials token."""
    cp = fake_cp()
    commands = []

    def kubectl(command, *args, **kwargs):
        commands.append(command)
        if "jsonpath" in command and "subscription-url" in command:
            return cp.url
        if "jsonpath" in command and ("client-id" in command or "client-secret" in command):
            return "cached"
        return ""

    with patch("api_object.api_auth.Helper.get_command_output", side_effect=kubectl), \
         patch("api_object.api_auth.ReportYaml.set"), \
         patch.object(ConsoleApiClient, "exchange_client_credentials", return_value=BOOTSTRAP):
        token, sub_url = ApiAuth.bootstrap_tenant_token()

    assert token == GENERATED
    create = [c for c in commands if "create secret generic" in c and "auto-token=" in c]
    assert create, commands
    assert GENERATED in create[0]
    assert BOOTSTRAP not in create[0]


# --- page_cli Step 1: a cached token rejected by CP is replaced --------------------------

@pytest.fixture
def no_env_token(monkeypatch):
    monkeypatch.delenv("TIBCOP_CLI_OAUTH_TOKEN", raising=False)
    monkeypatch.delenv("TIBCOP_CLI_CPURL", raising=False)


@pytest.mark.parametrize("status,rejected", [(200, False), (401, True), (500, False), (403, False)])
def test_cached_token_is_rejected_only_on_401(fake_cp, no_env_token, status, rejected):
    cp = fake_cp(whoami_status=status)
    with patch.object(ApiAuth, "get_subscription_url", return_value=cp.url):
        assert page_cli._is_cached_token_rejected("old-token") is rejected


def test_transport_error_keeps_the_cached_token(no_env_token):
    with patch.object(ApiAuth, "get_subscription_url", return_value="https://cp.example"),          patch.object(ConsoleApiClient, "get", side_effect=requests.ConnectionError("refused")):
        assert page_cli._is_cached_token_rejected("old-token") is False


def test_probe_uses_tibcop_cli_cpurl_first(fake_cp, monkeypatch):
    """Same URL resolution as the cp_url Step 3 uses, so the probe never asks another host."""
    cp = fake_cp(whoami_status=401)
    monkeypatch.delenv("TIBCOP_CLI_OAUTH_TOKEN", raising=False)
    monkeypatch.setenv("TIBCOP_CLI_CPURL", cp.url + "/")
    with patch.object(ApiAuth, "get_subscription_url", return_value="http://127.0.0.1:9"):
        assert page_cli._is_cached_token_rejected("old-token") is True
    assert [r["path"] for r in cp.requests] == ["/cp/v1/whoami"]


def _ensure(monkeypatch, cached, rejected, after_bootstrap="new-token"):
    tokens = iter([cached, after_bootstrap])
    monkeypatch.setattr(page_cli.Helper, "get_auto_token", lambda: next(tokens))
    probe = MagicMock(return_value=rejected)
    bootstrap = MagicMock()
    monkeypatch.setattr(page_cli, "_is_cached_token_rejected", probe)
    monkeypatch.setattr(page_cli, "_bootstrap_oauth_token_via_iat", bootstrap)
    return page_cli._ensure_oauth_token(), probe, bootstrap


def test_step1_replaces_a_cached_token_the_cp_rejects(monkeypatch, no_env_token):
    """THE PCP-28572 self-heal: a box deployed with the old 8 h token gets a new one."""
    token, probe, bootstrap = _ensure(monkeypatch, cached="dead-8h-token", rejected=True)
    assert token == "new-token"
    probe.assert_called_once_with("dead-8h-token")
    bootstrap.assert_called_once_with()


def test_step1_keeps_a_cached_token_the_cp_accepts(monkeypatch, no_env_token):
    token, probe, bootstrap = _ensure(monkeypatch, cached="good-token", rejected=False)
    assert token == "good-token"
    bootstrap.assert_not_called()


def test_step1_bootstraps_when_nothing_is_cached(monkeypatch, no_env_token):
    token, probe, bootstrap = _ensure(monkeypatch, cached="", rejected=False)
    assert token == "new-token"
    probe.assert_not_called()
    bootstrap.assert_called_once_with()


def test_step1_uses_the_env_token_without_probing(monkeypatch, no_env_token):
    monkeypatch.setenv("TIBCOP_CLI_OAUTH_TOKEN", "user-token")
    token, probe, bootstrap = _ensure(monkeypatch, cached="cached", rejected=True)
    assert token == "user-token"
    probe.assert_not_called()
    bootstrap.assert_not_called()
