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
# PCP-25475: api_object/cp_capability.py — CpCapabilityApi and the error redaction layer.
#
# The interface (find_instance / provision / wait_green / delete_instance) is shared with
# PCP-25476 (ActiveSpaces); these tests pin the semantics both tickets agreed on.

import json
import traceback

import pytest
import requests

import api_object.cp_capability as cp_mod
from api_object.cp_capability import (
    CpCapabilityApi,
    RedactedApiError,
    redacted_call,
    request_timeout,
    summarize_error_body,
)
from tests.sb_fakes import CI, DP_ID, IAT_BODY, IAT_SECRET, FakeClient, FakeClock, Seq, http_error

INSTANCES = f"/cp/api/v1/data-planes/{DP_ID}/capabilities/instances"
PROVISION = f"/cp/api/v1/data-planes/{DP_ID}/capabilities/SB"
STATUS = f"{INSTANCES}/{CI}/status"

SCHEMA = {
    "path-prefix": f"/tibco/sb/{DP_ID}",
    "storage-class-resource-instance-id": "damou93c4mqc73aif2g0",
    "ingress-controller-resource-instance-id": "damp4cjc4mqc73aif2qg",
    "fluentbit-sidecar-enabled": True,
}


def instances(*rows):
    return {"status": "success", "response": [dict(r) for r in rows], "context": ["t"]}


def provision_ok(ci=CI, releases=None):
    if releases is None:
        releases = [{"name": "sbprovisioner", "namespace": "k8s-auto-dp1ns",
                     "releaseName": f"sbprovisioner-{ci}", "revision": 1,
                     "status": "deployed", "error": ""}]
    return {"status": "success",
            "response": {"capabilityInstanceId": ci, "releasesStatus": releases,
                         "successfulReleases": releases}}


def status(value, services=(("sbprovisioner", None),)):
    resp = {"capability": "SB", "type": "PLATFORM", "status": value, "message": ""}
    if services is not None:
        resp["services"] = [{"name": n, "status": s or value, "message": ""} for n, s in services]
    return {"status": "success", "response": resp}


# --------------------------------------------------------------------------
# find_instance
# --------------------------------------------------------------------------

def test_find_returns_none_only_when_the_cp_lists_no_instance_of_that_type():
    client = FakeClient({("GET", INSTANCES): instances(
        {"id": "a1", "name": "ActiveSpaces", "capability": "AS"},
        {"id": "f1", "name": "FLOGO", "capability": "FLOGO"})})

    assert CpCapabilityApi(client).find_instance(DP_ID, "SB") is None


def test_find_returns_the_single_matching_instance():
    client = FakeClient({("GET", INSTANCES): instances(
        {"id": "a1", "name": "ActiveSpaces", "capability": "AS"},
        {"id": CI, "name": "Springboot", "capability": "SB"})})

    assert CpCapabilityApi(client).find_instance(DP_ID, "SB") == CI


def test_find_raises_on_more_than_one_instance_of_the_type():
    client = FakeClient({("GET", INSTANCES): instances(
        {"id": "s1", "capability": "SB"}, {"id": "s2", "capability": "SB"})})

    with pytest.raises(RuntimeError, match="2 SB instances"):
        CpCapabilityApi(client).find_instance(DP_ID, "SB")


def test_find_raises_when_the_get_fails_rather_than_reporting_none():
    """None must mean 'there is none', never 'could not ask' — the caller provisions on None."""
    client = FakeClient({("GET", INSTANCES): http_error("GET", INSTANCES, 503)})

    with pytest.raises(RedactedApiError) as exc:
        CpCapabilityApi(client).find_instance(DP_ID, "SB")
    assert exc.value.status == 503


@pytest.mark.parametrize("body", [{"status": "success"}, {"response": {"id": "x"}}, "<html>", None])
def test_find_raises_on_an_unexpected_shape(body):
    client = FakeClient({("GET", INSTANCES): body})

    with pytest.raises(RuntimeError, match="unexpected shape"):
        CpCapabilityApi(client).find_instance(DP_ID, "SB")


# --------------------------------------------------------------------------
# resolve_dataplane_id
# --------------------------------------------------------------------------

DATAPLANES = "/cp/api/v1/data-planes"


def test_resolve_dataplane_id_by_name():
    client = FakeClient({("GET", DATAPLANES): {"status": "success", "response": [
        {"id": "damosb3c4mqc73aif25g", "name": "k8s-auto-bmdp1"}, {"id": DP_ID, "name": "k8s-auto-dp1"}]}})

    assert CpCapabilityApi(client).resolve_dataplane_id("k8s-auto-dp1") == DP_ID


def test_resolve_dataplane_id_unknown_name_is_a_plain_error():
    client = FakeClient({("GET", DATAPLANES): {"response": [{"id": "x", "name": "other-" + IAT_SECRET}]}})

    with pytest.raises(RuntimeError) as exc:
        CpCapabilityApi(client).resolve_dataplane_id("k8s-auto-dp1")
    assert type(exc.value) is RuntimeError
    assert str(exc.value) == "DataPlane 'k8s-auto-dp1' not found"


@pytest.mark.parametrize("body", [{"status": "success"}, "<html>" + IAT_SECRET, None])
def test_resolve_dataplane_id_shape_error_carries_no_body(body):
    client = FakeClient({("GET", DATAPLANES): body})

    with pytest.raises(RuntimeError, match="unexpected shape") as exc:
        CpCapabilityApi(client).resolve_dataplane_id("k8s-auto-dp1")
    assert IAT_SECRET not in str(exc.value)


@pytest.mark.parametrize("failure", [http_error("GET", DATAPLANES, 500, IAT_BODY),
                                     http_error("GET", DATAPLANES, 401, IAT_BODY),
                                     requests.ConnectionError("refused " + IAT_SECRET)])
def test_resolve_dataplane_id_failure_is_redacted_with_no_chain(failure):
    client = FakeClient({("GET", DATAPLANES): failure})

    with pytest.raises(RedactedApiError) as exc:
        CpCapabilityApi(client).resolve_dataplane_id("k8s-auto-dp1")

    err = exc.value
    # Not just hidden: the original exception (raw body) is not referenced at all.
    assert err.__cause__ is None and err.__context__ is None
    assert IAT_SECRET not in str(err)
    assert IAT_SECRET not in "".join(traceback.format_exception(err))


# --------------------------------------------------------------------------
# provision
# --------------------------------------------------------------------------

def test_provision_posts_the_schema_without_a_version_by_default():
    client = FakeClient({("POST", PROVISION): provision_ok()})

    ci = CpCapabilityApi(client).provision(DP_ID, "SB", SCHEMA)

    assert ci == CI
    (_, _, kwargs), = client.calls
    assert json.loads(kwargs["data"]) == {"provision-schema": SCHEMA}


def test_provision_sends_the_version_only_when_given():
    client = FakeClient({("POST", PROVISION): provision_ok()})

    CpCapabilityApi(client).provision(DP_ID, "SB", SCHEMA, capability_version="1.22.0")

    body = json.loads(client.calls[0][2]["data"])
    assert body == {"provision-schema": SCHEMA, "capability-version": "1.22.0"}


def test_provision_requires_a_capability_instance_id():
    client = FakeClient({("POST", PROVISION): {"status": "success", "response": {"releasesStatus": []}}})

    with pytest.raises(RuntimeError, match="capabilityInstanceId"):
        CpCapabilityApi(client).provision(DP_ID, "SB", SCHEMA)


@pytest.mark.parametrize("release", [
    {"name": "sbprovisioner", "status": "failed", "error": ""},
    {"name": "sbprovisioner", "status": "deployed", "error": "context deadline exceeded"},
    {"name": "sbprovisioner", "status": "pending-install"},
])
def test_provision_raises_when_any_release_is_not_cleanly_deployed(release):
    ok = {"name": "fluentbit", "status": "deployed", "error": ""}
    client = FakeClient({("POST", PROVISION): provision_ok(releases=[ok, release])})

    with pytest.raises(RuntimeError, match="not all releases deployed") as exc:
        CpCapabilityApi(client).provision(DP_ID, "SB", SCHEMA)
    assert CI in str(exc.value)  # the instance exists; say which one
    assert "sbprovisioner: status=" in str(exc.value)
    assert "fluentbit" not in str(exc.value)  # only the failed entries


def test_failed_release_message_never_echoes_the_error_text():
    """helm errors are free-form (rendered values, URLs with credentials...): report only
    that one was reported, and its length."""
    error = "Error: values: iat=" + IAT_SECRET
    client = FakeClient({("POST", PROVISION): provision_ok(releases=[
        {"name": "sbprovisioner", "status": "failed", "error": error}])})

    with pytest.raises(RuntimeError) as exc:
        CpCapabilityApi(client).provision(DP_ID, "SB", SCHEMA)

    message = str(exc.value)
    assert IAT_SECRET not in message and "iat=" not in message
    assert f"sbprovisioner: status=failed, error reported ({len(error)} chars)" in message


@pytest.mark.parametrize("entry,expected", [
    ("sbprovisioner failed: " + IAT_SECRET, "<str entry>"),
    (["x", IAT_SECRET], "<list entry>"),
    (None, "<NoneType entry>"),
    ({"releaseName": "sbprovisioner-db2m", "status": "failed"}, "sbprovisioner-db2m: status=failed, no error reported"),
    ({"name": {"secret": IAT_SECRET}, "status": ["x"], "error": {"k": IAT_SECRET}},
     "<dict>: status=<list>, error reported (<dict>)"),
    ({"status": "failed"}, "<unnamed>: status=failed"),
])
def test_failed_release_entries_are_described_from_controlled_fields_only(entry, expected):
    client = FakeClient({("POST", PROVISION): provision_ok(releases=[entry])})

    with pytest.raises(RuntimeError) as exc:
        CpCapabilityApi(client).provision(DP_ID, "SB", SCHEMA)

    assert expected in str(exc.value)
    assert IAT_SECRET not in str(exc.value)


def test_failed_release_name_is_truncated():
    client = FakeClient({("POST", PROVISION): provision_ok(releases=[{"name": "n" * 500, "status": "failed"}])})

    with pytest.raises(RuntimeError) as exc:
        CpCapabilityApi(client).provision(DP_ID, "SB", SCHEMA)
    assert "n" * 81 not in str(exc.value)


def test_provision_treats_a_missing_error_field_as_empty():
    client = FakeClient({("POST", PROVISION): provision_ok(
        releases=[{"name": "sbprovisioner", "status": "deployed"}])})

    assert CpCapabilityApi(client).provision(DP_ID, "SB", SCHEMA) == CI


def test_provision_does_not_retry_or_dedup_on_its_own():
    """Recovery is the caller's job (find once more on an uncertain failure)."""
    client = FakeClient({("POST", PROVISION): http_error("POST", PROVISION, 504)})

    with pytest.raises(RedactedApiError):
        CpCapabilityApi(client).provision(DP_ID, "SB", SCHEMA)
    assert len(client.calls) == 1


# --------------------------------------------------------------------------
# wait_green
# --------------------------------------------------------------------------

def test_wait_green_keeps_polling_through_red_amber_and_transient_errors(monkeypatch):
    clock = FakeClock().install(monkeypatch, cp_mod)
    client = FakeClient({("GET", STATUS): Seq([
        status("red", services=None),               # "Capability Not found running in DP"
        http_error("GET", STATUS, 502),
        requests.ConnectionError("reset"),
        status("amber"),
        status("yellow"),                            # any other value is "not yet" too
        status("green"),
    ])})

    CpCapabilityApi(client).wait_green(DP_ID, CI, timeout=600, interval=10)

    assert len(client.calls) == 6
    assert clock.sleeps == [10] * 5


def test_wait_green_keeps_polling_through_any_failed_get(monkeypatch):
    """Agreed semantics: a transient GET failure (any status) is 'not yet'."""
    FakeClock().install(monkeypatch, cp_mod)
    client = FakeClient({("GET", STATUS): Seq([
        http_error("GET", STATUS, 404), http_error("GET", STATUS, 401), requests.ReadTimeout("t"),
        status("green")])})

    CpCapabilityApi(client).wait_green(DP_ID, CI, timeout=600, interval=10)
    assert len(client.calls) == 4


@pytest.mark.parametrize("body", [{"status": "success"}, "<html>", ["green"]])
def test_wait_green_raises_at_once_on_a_shape_error(monkeypatch, body):
    clock = FakeClock().install(monkeypatch, cp_mod)
    client = FakeClient({("GET", STATUS): body})

    with pytest.raises(RuntimeError, match="no 'response' object"):
        CpCapabilityApi(client).wait_green(DP_ID, CI, timeout=600, interval=10)
    assert len(client.calls) == 1 and clock.sleeps == []


def test_wait_green_does_not_swallow_programming_errors(monkeypatch):
    clock = FakeClock().install(monkeypatch, cp_mod)
    client = FakeClient({("GET", STATUS): TypeError("bug")})

    with pytest.raises(TypeError):
        CpCapabilityApi(client).wait_green(DP_ID, CI, timeout=600, interval=10)
    assert clock.sleeps == []


def test_wait_green_only_fails_on_timeout_and_reports_the_last_status(monkeypatch):
    FakeClock().install(monkeypatch, cp_mod)
    client = FakeClient({("GET", STATUS): status("red", services=(("sbprovisioner", "red"),))})

    with pytest.raises(TimeoutError) as exc:
        CpCapabilityApi(client).wait_green(DP_ID, CI, timeout=60, interval=10)

    message = str(exc.value)
    assert "not green after 60s" in message
    assert "status=red" in message
    assert "sbprovisioner=red" in message
    assert len(client.calls) == 6  # t=0..50: no attempt starts at or after the deadline


def test_wait_green_timeout_after_only_errors_is_redacted(monkeypatch):
    FakeClock().install(monkeypatch, cp_mod)
    client = FakeClient({("GET", STATUS): http_error("GET", STATUS, 500)})

    with pytest.raises(TimeoutError) as exc:
        CpCapabilityApi(client).wait_green(DP_ID, CI, timeout=20, interval=10)

    assert "HTTP 500" in str(exc.value)
    assert IAT_SECRET not in str(exc.value)


def test_wait_green_caps_each_request_to_the_remaining_budget(monkeypatch):
    clock = FakeClock().install(monkeypatch, cp_mod)

    def slow_red(**kwargs):
        clock.now += 10  # each GET takes 10 s
        return status("red")

    client = FakeClient({("GET", STATUS): slow_red})

    with pytest.raises(TimeoutError):
        CpCapabilityApi(client).wait_green(DP_ID, CI, timeout=25, interval=10)

    # t=0: 25 s left -> 25; t=20 (10 s GET + 10 s sleep): 5 s left -> 5; t=30: none started.
    assert [c[2]["timeout"] for c in client.calls] == [25, 5]


def test_wait_green_does_not_accept_a_green_that_lands_after_the_deadline(monkeypatch):
    clock = FakeClock().install(monkeypatch, cp_mod)
    answers = [status("red"), status("green")]

    def slow(**kwargs):
        clock.now += 10
        return answers.pop(0)

    client = FakeClient({("GET", STATUS): slow})

    with pytest.raises(TimeoutError, match="only after the 25s deadline"):
        CpCapabilityApi(client).wait_green(DP_ID, CI, timeout=25, interval=10)


def test_wait_green_starts_no_attempt_after_the_deadline(monkeypatch):
    clock = FakeClock().install(monkeypatch, cp_mod)

    def very_slow(**kwargs):
        clock.now += 40  # the first GET alone outlives the 30 s budget
        return status("red")

    client = FakeClient({("GET", STATUS): very_slow})

    with pytest.raises(TimeoutError, match="not green after 30s"):
        CpCapabilityApi(client).wait_green(DP_ID, CI, timeout=30, interval=10)
    assert len(client.calls) == 1 and clock.sleeps == []


@pytest.mark.parametrize("remaining,expected", [(100, 30), (30, 30), (12.5, 12.5), (0.2, 0.2)])
def test_request_timeout_is_capped_to_the_remaining_budget_without_a_floor(remaining, expected):
    """No floor: a 1 s floor would let a request outlive a 0.2 s remainder."""
    assert request_timeout(remaining) == expected


def test_wait_green_last_attempt_gets_only_the_sub_second_remainder(monkeypatch):
    clock = FakeClock().install(monkeypatch, cp_mod)

    def slow_red(**kwargs):
        clock.now += 9.8
        return status("red")

    client = FakeClient({("GET", STATUS): slow_red})

    with pytest.raises(TimeoutError):
        CpCapabilityApi(client).wait_green(DP_ID, CI, timeout=10, interval=10)
    # t=0 -> 10 s; after 9.8 s the 0.2 s left is slept away, nothing more starts.
    assert [c[2]["timeout"] for c in client.calls] == [10]


# --------------------------------------------------------------------------
# delete_instance
# --------------------------------------------------------------------------

@pytest.mark.parametrize("force,params", [(False, None), (True, {"forceRemove": "true"})])
def test_delete_instance(force, params):
    client = FakeClient({("DELETE", f"{INSTANCES}/{CI}"): {"status": "success"}})

    CpCapabilityApi(client).delete_instance(DP_ID, CI, force_remove=force)

    assert client.calls[0][2].get("params") == params


def test_delete_instance_raises_on_non_2xx():
    client = FakeClient({("DELETE", f"{INSTANCES}/{CI}"): http_error("DELETE", f"{INSTANCES}/{CI}", 409)})

    with pytest.raises(RedactedApiError, match="HTTP 409"):
        CpCapabilityApi(client).delete_instance(DP_ID, CI)


# --------------------------------------------------------------------------
# Redaction
# --------------------------------------------------------------------------

def test_an_error_body_with_an_iat_never_reaches_the_message_or_the_traceback(capsys):
    """ConsoleApiError puts the raw body in its message and .body. The redacted error must
    carry neither, and must not chain the original either: the orchestrator workers call
    traceback.print_exc(), which prints a chained cause in full."""
    client = FakeClient({("GET", INSTANCES): http_error("GET", INSTANCES, 500, IAT_BODY)})

    try:
        CpCapabilityApi(client).find_instance(DP_ID, "SB")
    except RedactedApiError:
        traceback.print_exc()
        formatted = traceback.format_exc()
    else:
        pytest.fail("expected RedactedApiError")

    out = capsys.readouterr()
    for text in (formatted, out.out, out.err):
        assert IAT_SECRET not in text
        assert '"iat"' not in text
    assert f"GET {INSTANCES} -> HTTP 500" in formatted
    assert "errorCode=TP_CP_500" in formatted


def test_redacted_call_lets_non_http_errors_through():
    client = FakeClient({("GET", "/x"): KeyError("bug")})
    with pytest.raises(KeyError):
        redacted_call(client, "GET", "/x")


def test_redacted_error_keeps_no_reference_to_the_body():
    client = FakeClient({("GET", "/x"): http_error("GET", "/x", 400, IAT_BODY)})

    with pytest.raises(RedactedApiError) as exc:
        redacted_call(client, "GET", "/x")

    err = exc.value
    assert err.__cause__ is None and err.__context__ is None and err.__suppress_context__ is True
    assert IAT_SECRET not in repr(vars(err))


@pytest.mark.parametrize("body,expected", [
    ('{"errCode":"SB-PLT-1000","errMsg":"Operation failed","errDetail":"iat=SECRET"}',
     "errCode=SB-PLT-1000, errMsg=Operation failed"),
    ('{"errorCode":"TP_400","errorMsg":"path-prefix is required"}',
     "errorCode=TP_400, errorMsg=path-prefix is required"),
    ('{"concreteRecipe":{"secrets":{"iat":"SECRET"}}}', "no error code in body"),
    ("<html>SECRET</html>", "non-JSON error body"),
    ('["SECRET"]', "unexpected error body"),
    ("", "empty error body"),
])
def test_summary_keeps_only_whitelisted_keys(body, expected):
    summary = summarize_error_body(body)
    assert summary == expected
    assert "SECRET" not in summary


def test_summary_fields_are_truncated():
    summary = summarize_error_body('{"errMsg":"' + "x" * 1000 + '"}')
    assert len(summary) < 200


@pytest.mark.parametrize("exc,status,uncertain,client_error", [
    (http_error("POST", PROVISION, 400), 400, False, True),
    (http_error("POST", PROVISION, 409), 409, False, True),
    (http_error("POST", PROVISION, 500), 500, True, False),
    (requests.ReadTimeout("read timed out"), None, True, False),
    (requests.ConnectionError("refused"), None, True, False),
])
def test_failure_classification(exc, status, uncertain, client_error):
    client = FakeClient({("POST", PROVISION): exc})

    with pytest.raises(RedactedApiError) as info:
        redacted_call(client, "POST", PROVISION, json_body={})

    assert info.value.status == status
    assert info.value.is_uncertain is uncertain
    assert info.value.is_client_error is client_error
