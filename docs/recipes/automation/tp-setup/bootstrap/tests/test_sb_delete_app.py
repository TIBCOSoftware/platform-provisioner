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
# PCP-28817: Delete Spring Boot App through the SB capability's public API
# (DELETE /v1/dp/apps/{appId}), for the Hub CLI tab's springboot-delete-app case.
# The route was confirmed on CP 1.23 / tibco-cp-sb 1.23.0-alpha.4: an unknown id answers
# "Invalid App Id" (the route exists), an unknown route answers 404.

import pytest
import requests

import api_object.springboot as sb_mod
from api_object.springboot import SpringBootApi
from cli_object import rest_provision
from cli_object.springboot import SpringBootRestCapability
from tests.sb_fakes import APP_ID, APP_NAME, DP_ID, DP_NAME, DP_NS, FakeClient, FakeClock, Seq, http_error

APPS = "/v1/dp/apps"
DELETE = f"{APPS}/{APP_ID}"
THE_APP = {"appId": APP_ID, "appName": APP_NAME, "namespace": DP_NS}
OTHER = {"appId": "other-id", "appName": "other-app", "namespace": DP_NS}


def _deletes(client):
    return [c for c in client.calls if c[0] == "DELETE"]


def test_delete_app_deletes_the_named_app_and_waits_until_it_is_gone(monkeypatch):
    clock = FakeClock().install(monkeypatch, sb_mod)
    client = FakeClient({
        ("GET", APPS): Seq([[THE_APP, OTHER], [THE_APP, OTHER], requests.ConnectionError("x"), [OTHER]]),
        ("DELETE", DELETE): None,
    })

    assert SpringBootApi(client).delete_app(APP_NAME, timeout=120, interval=5) == APP_ID

    assert [c[1] for c in _deletes(client)] == [DELETE]
    assert clock.sleeps == [5, 5]


def test_delete_app_of_an_unknown_name_deletes_nothing():
    client = FakeClient({("GET", APPS): [OTHER]})

    assert SpringBootApi(client).delete_app(APP_NAME) is None
    assert not _deletes(client)


def test_delete_app_refuses_a_name_shared_by_two_apps():
    twin = {"appId": "twin-id", "appName": APP_NAME, "namespace": "elsewhere"}
    client = FakeClient({("GET", APPS): [THE_APP, twin]})

    with pytest.raises(RuntimeError, match="2 Spring Boot apps are called"):
        SpringBootApi(client).delete_app(APP_NAME)
    assert not _deletes(client)


def test_delete_app_fails_when_the_app_stays_listed(monkeypatch):
    FakeClock().install(monkeypatch, sb_mod)
    client = FakeClient({("GET", APPS): [THE_APP], ("DELETE", DELETE): None})

    with pytest.raises(TimeoutError, match="not deleted after 30s"):
        SpringBootApi(client).delete_app(APP_NAME, timeout=30, interval=5)


def test_delete_app_raises_when_the_delete_call_fails():
    client = FakeClient({("GET", APPS): [THE_APP], ("DELETE", DELETE): http_error("DELETE", DELETE, 500)})

    with pytest.raises(Exception):
        SpringBootApi(client).delete_app(APP_NAME)


def test_delete_app_rejects_an_app_list_that_is_not_a_list():
    client = FakeClient({("GET", APPS): "<html>login</html>"})

    with pytest.raises(RuntimeError, match="unexpected shape"):
        SpringBootApi(client).delete_app(APP_NAME)


class FakeCpApi:
    def __init__(self, _client):
        pass

    def resolve_dataplane_id(self, dp_name):
        assert dp_name == DP_NAME
        return DP_ID


def test_capability_delete_app_targets_the_dp_sb_api():
    sb_clients = []

    class FakeSbApi:
        def __init__(self, client):
            sb_clients.append(client)

        def delete_app(self, app_name, timeout):
            return f"deleted {app_name}"

    cap = SpringBootRestCapability(cp_client_factory=lambda: "cp", sb_client_factory=lambda dp_id: f"sb:{dp_id}",
                                   cp_api_cls=FakeCpApi, sb_api_cls=FakeSbApi)

    assert cap.delete_app(DP_NAME, APP_NAME) == f"deleted {APP_NAME}"
    assert sb_clients == [f"sb:{DP_ID}"]


class FakeReport:
    def __init__(self):
        self.removed = []

    def remove_capability_app(self, dp_name, capability, app_name):
        self.removed.append((dp_name, capability, app_name))


def _delete(app_id, monkeypatch, **kw):
    seen = {}

    class FakeCap:
        def __init__(self, cp_client_factory, sb_client_factory):
            seen["cp"] = cp_client_factory()
            seen["sb"] = sb_client_factory(DP_ID)

        def delete_app(self, dp_name, app_name):
            seen["args"] = (dp_name, app_name)
            return app_id

    monkeypatch.setattr(type(rest_provision.ENV), "TP_AUTO_FQDN_SPRINGBOOT", "sb.example")
    report = FakeReport()
    args = dict(dp_name=DP_NAME, app_name=f" {APP_NAME} ", cp_url="https://cp.example/", token="tok")
    args.update(kw)
    result = rest_provision.delete_springboot_app(**args, springboot_cls=FakeCap, report=report)
    return result, seen, report


def test_delete_springboot_app_uses_the_tab_url_and_token_and_drops_the_report_record(monkeypatch):
    result, seen, report = _delete(APP_ID, monkeypatch)

    assert seen["args"] == (DP_NAME, APP_NAME)
    assert seen["cp"].base_url == "https://cp.example"
    assert seen["sb"].base_url == f"https://sb.example/tibco/sb/{DP_ID}/public"
    assert report.removed == [(DP_NAME, "sb", APP_NAME)]
    assert APP_ID in result


def test_delete_springboot_app_of_a_missing_app_is_not_a_failure(monkeypatch):
    result, _, report = _delete(None, monkeypatch)

    assert "does not exist" in result
    assert report.removed == [(DP_NAME, "sb", APP_NAME)]


@pytest.mark.parametrize("kw, message", [
    ({"dp_name": ""}, "Data Plane name is required"),
    ({"app_name": "  "}, "App name is required"),
    ({"token": ""}, "OAuth token are required"),
])
def test_delete_springboot_app_requires_its_inputs(monkeypatch, kw, message):
    with pytest.raises(RuntimeError, match=message):
        _delete(APP_ID, monkeypatch, **kw)
