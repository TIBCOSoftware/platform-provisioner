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
# PCP-25475: ConsoleApiClient.post_multipart.
#
# The session pins `Content-Type: application/json`. Sent as-is, a multipart body would
# go out under a JSON header with no boundary and the SB API could not parse the parts.
# These tests assert on the PreparedRequest that actually reaches the transport (a
# capturing adapter mounted on the real session), not on call arguments.

import json

import requests
from requests.adapters import BaseAdapter

from api_object.client import ConsoleApiClient


class CaptureAdapter(BaseAdapter):
    """Transport that records the PreparedRequest and answers 200 JSON."""

    def __init__(self, body=b'{"buildId": "b1"}'):
        super().__init__()
        self.sent = []
        self.body = body

    def send(self, request, **kwargs):
        self.sent.append((request, kwargs))
        resp = requests.Response()
        resp.status_code = 200
        resp._content = self.body
        resp.headers["Content-Type"] = "application/json"
        resp.request = request
        resp.url = request.url
        return resp

    def close(self):
        pass


def make_client():
    client = ConsoleApiClient("https://springboot.example/tibco/sb/dp1/public", "tok-123")
    adapter = CaptureAdapter()
    client.session.mount("https://", adapter)
    return client, adapter


def test_multipart_request_gets_a_boundary_not_the_session_json_header():
    client, adapter = make_client()

    result = client.post_multipart(
        "/v1/dp/builds",
        {"request": (None, json.dumps({"buildName": "sb-app"}), "application/json"),
         "jar": ("app.jar", b"PK\x03\x04jar-bytes", "application/java-archive")},
        params={"baseversion": "preview-0.1", "baseimagetag": "25-temurin17-jre-alpine"},
        timeout=300,
    )

    assert result == {"buildId": "b1"}
    prepared, kwargs = adapter.sent[0]
    content_type = prepared.headers["Content-Type"]
    assert content_type.startswith("multipart/form-data; boundary=")
    boundary = content_type.split("boundary=", 1)[1]
    body = prepared.body
    assert boundary.encode() in body
    assert b'name="request"' in body
    assert b'name="jar"; filename="app.jar"' in body
    assert b'{"buildName": "sb-app"}' in body
    assert b"PK\x03\x04jar-bytes" in body
    # The rest of the session survives the per-request override.
    assert prepared.headers["Authorization"] == "Bearer tok-123"
    assert prepared.headers["Accept"] == "application/json"
    assert prepared.method == "POST"
    assert prepared.url == ("https://springboot.example/tibco/sb/dp1/public/v1/dp/builds"
                            "?baseversion=preview-0.1&baseimagetag=25-temurin17-jre-alpine")
    assert kwargs["timeout"] == 300


def test_values_yaml_part_name_is_sent_verbatim():
    """The deploy API's single multipart field is literally named `values.yaml`."""
    client, adapter = make_client()

    client.post_multipart("/v2/dp/deploy/release",
                          {"values.yaml": ("values.yaml", b"fullnameOverride: sb-app\n",
                                           "application/octet-stream")},
                          params={"eula": "true", "namespace": "ns1", "buildId": "b1"})

    prepared, _ = adapter.sent[0]
    assert prepared.headers["Content-Type"].startswith("multipart/form-data; boundary=")
    assert b'name="values.yaml"; filename="values.yaml"' in prepared.body
    assert b"fullnameOverride: sb-app" in prepared.body


def test_the_override_does_not_leak_into_later_json_calls():
    """`Content-Type: None` is per request; the session default must stay JSON."""
    client, adapter = make_client()

    client.post_multipart("/v1/dp/builds", {"jar": ("a.jar", b"x", "application/java-archive")})
    client.post("/v2/dp/apps/a1/endpoints/public", {"k": "v"})

    json_request, _ = adapter.sent[1]
    assert json_request.headers["Content-Type"] == "application/json"
    assert json_request.body == '{"k": "v"}'
    assert client.session.headers["Content-Type"] == "application/json"
