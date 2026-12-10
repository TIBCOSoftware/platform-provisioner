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
# PCP-25475: api_object/springboot.py — SpringBootApi against the SB capability public API.
#
# The traps pinned here were all measured on the lab and all fail SILENTLY on the wire:
#   * POST endpoints/public answers 200 with no ingress created -> success is decided by
#     reading /endpoints back, never by the POST's status;
#   * an empty servicePath makes the POST 500 and leaves a failed helm revision;
#   * every PUT scale adds a helm revision -> scale only when there are no instances;
#   * a deployed app has replicaCount 0 and takes its name from fullnameOverride.

import json
import traceback

import pytest
import requests
import yaml

import api_object.springboot as sb_mod
from api_object.cp_capability import RedactedApiError
from api_object.springboot import (
    APP_INIT_MEMORY_LIMIT, CLI_APP_TAG, AppInitMemoryEdit, SpringBootApi, parse_memory_quantity,
    parse_replica_count,
)
from tests.sb_fakes import (
    APP_ID, APP_NAME, BUILD_ID, DP_NS, IAT_SECRET, PUBLIC_URL, SB_HOST,
    FakeClient, FakeClock, Seq, http_error,
)

CATALOG = {
    "totalBuildtypes": 1,
    "buildtypeCatalog": [{
        "buildtypeTag": "preview-0.1",
        "baseImages": [
            {"baseImageName": "Eclipse Temurin JRE 17 Alpine", "imageTag": "25-temurin17-jre-alpine"},
            {"baseImageName": "Eclipse Temurin JRE 21 UBI 10 Minimal", "imageTag": "25-ubi10-openjdk21"},
        ],
    }],
}

ENDPOINTS_PRIVATE = {
    "isPublicEndpointenabled": False,
    "endpointsInfo": [{
        "serviceInfo": [{"serviceName": "http", "serviceDescription": "http service", "serviceProtocol": "http"}],
        "targetSvcPort": 8080,
        "internalEndpoint": f"{APP_NAME}.{DP_NS}.svc.cluster.local:8080",
        "isPublic": False,
        "isServiceDiscoveryEnabled": False,
    }],
}

ENDPOINTS_PUBLIC = {
    "isPublicEndpointenabled": True,
    "ingressControllerName": "traefik",
    "ingressClassName": "traefik",
    "resourceInstanceName": "traefik-springboot",
    "endpointsInfo": [dict(ENDPOINTS_PRIVATE["endpointsInfo"][0],
                           pathPrefix=f"/tibco/apps/{APP_ID}/http",
                           publicEndpoint=PUBLIC_URL, isPublic=True)],
}

INGRESS_ROUTE = {"kind": "ingress", "resource_name": "traefik-springboot",
                 "controller_name": "traefik", "class_name": "traefik", "host": SB_HOST}
GATEWAY_ROUTE = {"kind": "gateway", "resource_name": "nginx-springboot", "controller_name": "nginx",
                 "gateway_name": "nginx-gateway", "gateway_namespace": "ingress-system",
                 "section_name": "https", "host": SB_HOST}

VALUES_YAML = (
    "appConfig:\n    appId: \"\"\n    buildId: " + BUILD_ID + "\n    tags: \"\"\n"
    "appSecrets:\n    default:\n        SPRING_DATASOURCE_PASSWORD: s3cr3t\n"
    "fullnameOverride: observability-metrics-app\n"
    "image:\n    fullnameOverride: keep-me-nested\n"
    "replicaCount: 0\n"
)

EP = f"/v1/dp/apps/{APP_ID}/endpoints"
PUBLIC = f"/v2/dp/apps/{APP_ID}/endpoints/public"
INSTANCES = f"/v1/dp/apps/{APP_ID}/instances"
SCALE = f"/v1/dp/apps/{APP_ID}/scale"
RELEASE = f"/v2/dp/apps/{APP_ID}/release/status"


def deployed_release():
    return {"releaseName": APP_NAME, "releaseStatus": "deployed", "releaseVersion": 1}


# --------------------------------------------------------------------------
# wait_ready
# --------------------------------------------------------------------------

def test_wait_ready_polls_until_the_apps_list_answers(monkeypatch):
    clock = FakeClock().install(monkeypatch, sb_mod)
    client = FakeClient({("GET", "/v1/dp/apps"): Seq([
        http_error("GET", "/v1/dp/apps", 503), http_error("GET", "/v1/dp/apps", 404),
        requests.ConnectionError("x"), []])})

    SpringBootApi(client).wait_ready(timeout=300, interval=10)

    assert len(client.calls) == 4
    assert clock.sleeps == [10, 10, 10]


def test_wait_ready_starts_no_attempt_after_the_deadline_and_caps_timeouts(monkeypatch):
    clock = FakeClock().install(monkeypatch, sb_mod)

    def slow_503(**kwargs):
        clock.now += 12
        raise http_error("GET", "/v1/dp/apps", 503)

    client = FakeClient({("GET", "/v1/dp/apps"): slow_503})

    with pytest.raises(TimeoutError, match="not ready after 30s"):
        SpringBootApi(client).wait_ready(timeout=30, interval=10)

    # t=0 (30 left) -> 30; t=22 (8 left) -> 8; t=34: past the deadline, nothing started.
    assert [c[2]["timeout"] for c in client.calls] == [30, 8]


def test_wait_ready_raises_at_once_on_a_200_that_is_not_an_app_list(monkeypatch):
    """A login page after a redirect is deterministic, not 'not ready yet'."""
    clock = FakeClock().install(monkeypatch, sb_mod)
    client = FakeClient({("GET", "/v1/dp/apps"): "<html>login</html>"})

    with pytest.raises(RuntimeError, match="expected an app list"):
        SpringBootApi(client).wait_ready(timeout=300, interval=10)
    assert len(client.calls) == 1 and clock.sleeps == []


def test_wait_ready_does_not_swallow_programming_errors(monkeypatch):
    clock = FakeClock().install(monkeypatch, sb_mod)
    client = FakeClient({("GET", "/v1/dp/apps"): KeyError("bug")})

    with pytest.raises(KeyError):
        SpringBootApi(client).wait_ready(timeout=300, interval=10)
    assert clock.sleeps == []


def test_wait_ready_fails_only_on_timeout(monkeypatch):
    FakeClock().install(monkeypatch, sb_mod)
    client = FakeClient({("GET", "/v1/dp/apps"): http_error("GET", "/v1/dp/apps", 503)})

    with pytest.raises(TimeoutError, match="not ready after 30s.*HTTP 503"):
        SpringBootApi(client).wait_ready(timeout=30, interval=10)


# --------------------------------------------------------------------------
# ensure_buildpack
# --------------------------------------------------------------------------

def test_ensure_buildpack_reuses_the_provisioned_one():
    client = FakeClient({("GET", "/v1/dp/sbversions"): CATALOG})

    assert SpringBootApi(client).ensure_buildpack() == ("preview-0.1", "25-temurin17-jre-alpine")
    assert [c[:2] for c in client.calls] == [("GET", "/v1/dp/sbversions")]


@pytest.mark.parametrize("fresh", [{"totalBuildtypes": 0}, {"totalBuildtypes": 0, "buildtypeCatalog": []}])
def test_ensure_buildpack_provisions_the_first_offered_version(fresh):
    client = FakeClient({
        ("GET", "/v1/dp/sbversions"): Seq([fresh, CATALOG]),
        ("GET", "/v1/cp/sbversions"): [{"version": "preview-0.1"}, {"version": "preview-0.0"}],
        ("POST", "/v1/dp/sbversions/preview-0.1"): {"status": "success", "code": "200"},
    })

    assert SpringBootApi(client).ensure_buildpack() == ("preview-0.1", "25-temurin17-jre-alpine")
    post = client.calls_to("POST", "/v1/dp/sbversions/preview-0.1")
    assert len(post) == 1 and "data" not in post[0][2]  # body-less, as measured


def test_ensure_buildpack_fails_when_the_cp_offers_nothing():
    client = FakeClient({("GET", "/v1/dp/sbversions"): {"totalBuildtypes": 0},
                         ("GET", "/v1/cp/sbversions"): []})

    with pytest.raises(RuntimeError, match="offered no buildpack"):
        SpringBootApi(client).ensure_buildpack()


# --------------------------------------------------------------------------
# ensure_build
# --------------------------------------------------------------------------

def test_ensure_build_reuses_a_build_with_the_same_name(tmp_path):
    client = FakeClient({("GET", "/v1/dp/builds"): {"totalBuilds": 1, "buildInfo": [
        {"buildId": BUILD_ID, "name": APP_NAME, "buildTypeVersion": "preview-0.1"}]}})

    resolver_calls = []
    build_id = SpringBootApi(client).ensure_build(APP_NAME, lambda: resolver_calls.append(1),
                                                  "preview-0.1", "25-temurin17-jre-alpine")

    assert build_id == BUILD_ID
    assert not client.calls_to("POST", "/v1/dp/builds")
    assert resolver_calls == []  # an existing build never needs the jar


def test_ensure_build_resolves_a_jar_callable_once_only_when_creating(tmp_path):
    jar = tmp_path / "a.jar"
    jar.write_bytes(b"PK")
    resolver_calls = []
    client = FakeClient({("GET", "/v1/dp/builds"): {"totalBuilds": 0, "buildInfo": []},
                         ("POST", "/v1/dp/builds"): {"buildId": BUILD_ID}})

    SpringBootApi(client).ensure_build(APP_NAME, lambda: resolver_calls.append(1) or str(jar), "v", "img")

    assert resolver_calls == [1]


def test_ensure_build_uploads_request_and_jar_parts(tmp_path):
    jar = tmp_path / "sb-observability-metrics-app-1.0.0.jar"
    jar.write_bytes(b"PK\x03\x04")
    seen = {}

    def capture(files, params, timeout):
        seen["files"] = {k: (v[0], v[1] if isinstance(v[1], (str, bytes)) else v[1].read(), v[2])
                         for k, v in files.items()}
        seen["params"], seen["timeout"] = params, timeout
        return {"buildId": BUILD_ID}

    client = FakeClient({("GET", "/v1/dp/builds"): {"totalBuilds": 0, "buildInfo": []},
                         ("POST", "/v1/dp/builds"): capture})

    build_id = SpringBootApi(client).ensure_build(APP_NAME, str(jar), "preview-0.1", "25-temurin17-jre-alpine")

    assert build_id == BUILD_ID
    assert seen["params"] == {"baseversion": "preview-0.1", "baseimagetag": "25-temurin17-jre-alpine"}
    assert seen["timeout"] == 300
    assert seen["files"]["request"] == (None, json.dumps({"buildName": APP_NAME}), "application/json")
    assert seen["files"]["jar"] == (jar.name, b"PK\x03\x04", "application/java-archive")


def test_ensure_build_fails_without_a_build_id(tmp_path):
    jar = tmp_path / "a.jar"
    jar.write_bytes(b"x")
    client = FakeClient({("GET", "/v1/dp/builds"): {"totalBuilds": 0},
                         ("POST", "/v1/dp/builds"): {"status": "success"}})

    with pytest.raises(RuntimeError, match="no buildId"):
        SpringBootApi(client).ensure_build(APP_NAME, str(jar), "preview-0.1", "img")


# --------------------------------------------------------------------------
# ensure_app
# --------------------------------------------------------------------------

def test_set_fullname_override_changes_only_the_top_level_key():
    updated = SpringBootApi.set_fullname_override(VALUES_YAML, APP_NAME)

    assert updated == VALUES_YAML.replace("fullnameOverride: observability-metrics-app",
                                          f"fullnameOverride: {APP_NAME}")
    assert "    fullnameOverride: keep-me-nested" in updated


def test_set_fullname_override_appends_when_absent():
    assert SpringBootApi.set_fullname_override("replicaCount: 0\n", APP_NAME) == \
        f"replicaCount: 0\nfullnameOverride: {APP_NAME}\n"


def test_ensure_app_reuses_an_app_with_the_same_name_in_the_namespace():
    client = FakeClient({
        ("GET", "/v1/dp/apps"): [{"appId": "other", "appName": APP_NAME, "namespace": "elsewhere"},
                                 {"appId": APP_ID, "appName": APP_NAME, "namespace": DP_NS}],
        ("GET", RELEASE): deployed_release(),
    })

    assert SpringBootApi(client).ensure_app(BUILD_ID, APP_NAME, DP_NS) == APP_ID
    assert not client.calls_to("POST", "/v2/dp/deploy/release")


def test_ensure_app_deploys_the_build_values_with_only_the_name_changed():
    seen = {}

    def capture(files, params, timeout):
        seen["files"], seen["params"], seen["timeout"] = files, params, timeout
        return {"appId": APP_ID, "status": "success", "code": "200"}

    client = FakeClient({
        ("GET", "/v1/dp/apps"): [],
        ("GET", f"/v2/dp/builds/{BUILD_ID}/values"): VALUES_YAML,
        ("POST", "/v2/dp/deploy/release"): capture,
        ("GET", RELEASE): deployed_release(),
    })

    assert SpringBootApi(client).ensure_app(BUILD_ID, APP_NAME, DP_NS) == APP_ID

    values_call = client.calls_to("GET", f"/v2/dp/builds/{BUILD_ID}/values")[0]
    assert "yaml" in values_call[2]["headers"]["Accept"]
    assert seen["params"] == {"eula": "true", "namespace": DP_NS, "buildId": BUILD_ID}
    name, content, _ = seen["files"]["values.yaml"]
    assert name == "values.yaml"
    assert content.decode() == VALUES_YAML.replace(
        "fullnameOverride: observability-metrics-app", f"fullnameOverride: {APP_NAME}").replace(
        '    tags: ""', "    tags: clicreated")
    assert client.calls_to("GET", RELEASE)[0][2]["params"] == {"namespace": DP_NS}


# Sanitized copy of the real deploy values (lab, dp-sb-app 1.22.2: GET /v2/dp/builds/{id}/values
# for the test jar). Passwords replaced; everything else byte-for-byte.
LAB_VALUES = """appConfig:
    appId: ""
    buildId: 86acf65d31b84fba8a82de66c9f7d245
    tags: ""
appInit:
    resources:
        limits:
            cpu: 200m
            memory: 256Mi
        requests:
            cpu: 50m
            memory: 64Mi
appProps:
    default:
        DEMO_JMS_ENABLED: "false"
        DEMO_JMS_QUEUE: metrics.demo.queue
        DEMO_KAFKA_ENABLED: "false"
        DEMO_KAFKA_TOPIC: metrics-demo-topic
        LOGGING_LEVEL_COM_TIBCO_DEMO_METRICS: DEBUG
        LOGGING_LEVEL_ROOT: INFO
        MANAGEMENT_ENDPOINT_HEALTH_SHOW_DETAILS: always
        MANAGEMENT_ENDPOINTS_WEB_EXPOSURE_INCLUDE: '*'
        MANAGEMENT_HEALTH_JMS_ENABLED: "false"
        MANAGEMENT_HEALTH_KAFKA_ENABLED: "false"
        MANAGEMENT_METRICS_TAGS_APPLICATION: ${spring.application.name}
        SERVER_PORT: "8080"
        SPRING_APPLICATION_NAME: observability-metrics-app
        SPRING_ARTEMIS_BROKER_URL: ${ARTEMIS_BROKER_URL:tcp://localhost:61616}
        SPRING_ARTEMIS_MODE: native
        SPRING_ARTEMIS_USER: ${ARTEMIS_USER:admin}
        SPRING_BATCH_JDBC_INITIALIZE_SCHEMA: always
        SPRING_BATCH_JOB_ENABLED: "false"
        SPRING_BATCH_OBSERVE_JOBS: "true"
        SPRING_BATCH_OBSERVE_STEPS: "true"
        SPRING_DATASOURCE_DRIVER_CLASS_NAME: org.h2.Driver
        SPRING_DATASOURCE_HIKARI_MAXIMUMPOOLSIZE: "10"
        SPRING_DATASOURCE_HIKARI_MINIMUMIDLE: "2"
        SPRING_DATASOURCE_URL: jdbc:h2:mem:metricsdb;DB_CLOSE_DELAY=-1;DB_CLOSE_ON_EXIT=FALSE
        SPRING_DATASOURCE_USERNAME: sa
        SPRING_H2_CONSOLE_ENABLED: "true"
        SPRING_JPA_HIBERNATE_DDL_AUTO: update
        SPRING_JPA_SHOW_SQL: "false"
        SPRING_KAFKA_BOOTSTRAP_SERVERS: ${KAFKA_BOOTSTRAP_SERVERS:localhost:9092}
        SPRING_KAFKA_CONSUMER_AUTO_OFFSET_RESET: earliest
        SPRING_KAFKA_CONSUMER_GROUP_ID: metrics-demo-consumer
        SPRING_KAFKA_CONSUMER_KEY_DESERIALIZER: org.apache.kafka.common.serialization.StringDeserializer
        SPRING_KAFKA_CONSUMER_VALUE_DESERIALIZER: org.apache.kafka.common.serialization.StringDeserializer
        SPRING_KAFKA_LISTENER_MISSING_TOPICS_FATAL: "false"
        SPRING_KAFKA_PRODUCER_KEY_SERIALIZER: org.apache.kafka.common.serialization.StringSerializer
        SPRING_KAFKA_PRODUCER_PROPERTIES_DELIVERY_TIMEOUT_MS: "5000"
        SPRING_KAFKA_PRODUCER_PROPERTIES_MAX_BLOCK_MS: "3000"
        SPRING_KAFKA_PRODUCER_PROPERTIES_REQUEST_TIMEOUT_MS: "2000"
        SPRING_KAFKA_PRODUCER_VALUE_SERIALIZER: org.apache.kafka.common.serialization.StringSerializer
        SPRING_SECURITY_USER_NAME: admin
        SPRING_SECURITY_USER_ROLES: ADMIN
appSecrets:
    default:
        SPRING_ARTEMIS_PASSWORD: redacted-in-test
        SPRING_DATASOURCE_PASSWORD: redacted-in-test
        SPRING_SECURITY_USER_PASSWORD: redacted-in-test
autoscaling:
    enabled: false
executionHistory:
    enabled: false
fluentBit:
    enabled: true
    lifecycle:
        preStop:
            sleep:
                seconds: 10
    resources:
        limits:
            cpu: 100m
            memory: 100Mi
        requests:
            cpu: 10m
            memory: 10Mi
fullnameOverride: observability-metrics-app
loggingFramework: logback
replicaCount: 0
runtimeConfig:
    JAVA_INITIAL_RAM_PERCENTAGE: "50"
    JAVA_MAX_RAM_PERCENTAGE: "75"
    JAVA_OPTS: ""
    LOGGING_LEVEL_ROOT: INFO
    OTEL_INSTRUMENTATION_MICROMETER_ENABLED: "true"
    OTEL_JAVAAGENT_ENABLED: "true"
    OTEL_METRICS_EXPORTER: otlp
    OTEL_TRACES_EXPORTER: none
sbapp:
    resources:
        limits:
            cpu: "1"
            memory: 4Gi
        requests:
            cpu: 250m
            memory: 1Gi
service:
    ports:
        - port: "8080"
          targetPort: "8080"
springboot:
    profile: default
"""


def changed_lines(before, after):
    a, b = before.splitlines(keepends=True), after.splitlines(keepends=True)
    assert len(a) == len(b)
    return [(x, y) for x, y in zip(a, b) if x != y]


def test_set_app_tags_on_the_lab_values_changes_exactly_one_line():
    updated = SpringBootApi.set_app_tags(LAB_VALUES)

    assert changed_lines(LAB_VALUES, updated) == [('    tags: ""\n', "    tags: clicreated\n")]
    parsed = yaml.safe_load(updated)
    assert parsed["appConfig"]["tags"] == CLI_APP_TAG == "clicreated"
    assert parsed["appConfig"]["buildId"] == "86acf65d31b84fba8a82de66c9f7d245"


def test_both_deploy_edits_on_the_lab_values_round_trip():
    """fullnameOverride + tags: two lines change, the parsed document differs in exactly those."""
    updated = SpringBootApi.set_app_tags(SpringBootApi.set_fullname_override(LAB_VALUES, APP_NAME))

    assert changed_lines(LAB_VALUES, updated) == [
        ('    tags: ""\n', "    tags: clicreated\n"),
        ("fullnameOverride: observability-metrics-app\n", f"fullnameOverride: {APP_NAME}\n"),
    ]
    before, after = yaml.safe_load(LAB_VALUES), yaml.safe_load(updated)
    after["appConfig"]["tags"], after["fullnameOverride"] = "", "observability-metrics-app"
    assert after == before


def test_set_app_tags_keeps_crlf_line_endings():
    crlf = LAB_VALUES.replace("\n", "\r\n")
    updated = SpringBootApi.set_app_tags(crlf)
    assert changed_lines(crlf, updated) == [('    tags: ""\r\n', "    tags: clicreated\r\n")]


@pytest.mark.parametrize("values", [
    "appConfig:\n  appId: x\n  tags:\n",                       # null tags, 2-space indent
    "appConfig:\n    tags: old # note\n    appId: x\n",        # existing value + comment
    "appConfig:  # app\n\n    # leading comment\n    \"tags\": ''\nother: 1\n",  # quoted key
])
def test_set_app_tags_accepted_layouts(values):
    updated = SpringBootApi.set_app_tags(values)
    assert yaml.safe_load(updated)["appConfig"]["tags"] == "clicreated"
    assert len(changed_lines(values, updated)) == 1


@pytest.mark.parametrize("values,message", [
    ("fullnameOverride: x\n", "no top-level 'appConfig' mapping"),
    ("appConfig: \"\"\nreplicaCount: 0\n", "no top-level 'appConfig' mapping"),
    ("appConfig:\n    appId: x\nreplicaCount: 0\n", "no 'appConfig.tags' key"),
    ("image:\n    tags: \"\"\nappConfig:\n    appId: x\n", "no 'appConfig.tags' key"),  # tags elsewhere only
    ("appConfig:\n    tags:\n        - a\n", "is a list, expected a string"),
    ("appConfig: {appId: x, tags: \"\"}\n", "not a block mapping"),               # flow style
    ("- appConfig\n", "no top-level 'appConfig' mapping"),
    ("appConfig: [" + "redacted-in-test\n", "not valid YAML"),
])
def test_set_app_tags_raises_instead_of_skipping_or_inventing(values, message):
    with pytest.raises(RuntimeError, match=message) as exc:
        SpringBootApi.set_app_tags(values)
    assert "redacted-in-test" not in str(exc.value)
    assert exc.value.__cause__ is None


def test_set_app_tags_rejects_a_value_that_is_not_a_plain_scalar():
    with pytest.raises(ValueError):
        SpringBootApi.set_app_tags(LAB_VALUES, "cli created: yes")


def test_reused_app_is_not_retagged_and_nothing_is_deployed(capsys):
    client = FakeClient({
        ("GET", "/v1/dp/apps"): [{"appId": APP_ID, "appName": APP_NAME, "namespace": DP_NS, "tags": []}],
        ("GET", RELEASE): deployed_release(),
    })

    assert SpringBootApi(client).ensure_app(BUILD_ID, APP_NAME, DP_NS) == APP_ID
    assert not client.calls_to("POST", "/v2/dp/deploy/release")
    assert not client.calls_to("GET", f"/v2/dp/builds/{BUILD_ID}/values")
    assert not [c for c in client.calls if c[0] == "PUT"]
    assert "keeps its current tags" in capsys.readouterr().out


def test_create_sends_the_tag_and_the_name_in_the_lab_values():
    seen = {}

    def capture(files, params, timeout):
        seen["values"] = files["values.yaml"][1].decode()
        return {"appId": APP_ID, "status": "success"}

    client = FakeClient({("GET", "/v1/dp/apps"): [],
                         ("GET", f"/v2/dp/builds/{BUILD_ID}/values"): LAB_VALUES,
                         ("POST", "/v2/dp/deploy/release"): capture,
                         ("GET", RELEASE): deployed_release()})

    SpringBootApi(client).ensure_app(BUILD_ID, APP_NAME, DP_NS)

    sent = yaml.safe_load(seen["values"])
    assert sent["appConfig"]["tags"] == "clicreated"
    assert sent["fullnameOverride"] == APP_NAME
    # name, tag and the app-init memory limit (256Mi -> 512Mi): three lines, nothing else
    assert len(changed_lines(LAB_VALUES, seen["values"])) == 3


def test_create_with_values_missing_the_tags_key_deploys_nothing():
    client = FakeClient({("GET", "/v1/dp/apps"): [],
                         ("GET", f"/v2/dp/builds/{BUILD_ID}/values"): LAB_VALUES.replace('    tags: ""\n', "")})

    with pytest.raises(RuntimeError, match="no 'appConfig.tags' key"):
        SpringBootApi(client).ensure_app(BUILD_ID, APP_NAME, DP_NS)
    assert not client.calls_to("POST", "/v2/dp/deploy/release")


# --------------------------------------------------------------------------
# app-init memory limit (appInit.resources.limits.memory)
# --------------------------------------------------------------------------

APP_INIT_SECRET = "s3cr3t-near-app-init"
APP_INIT_256 = '            memory: 256Mi\n'
APP_INIT_512 = '            memory: 512Mi\n'


def with_app_init_memory(value):
    """LAB_VALUES with the appInit limits memory line replaced by `memory: <value>`."""
    assert LAB_VALUES.count(APP_INIT_256) == 1
    return LAB_VALUES.replace(APP_INIT_256, f"            memory: {value}\n")


def test_app_init_memory_limit_constant():
    assert APP_INIT_MEMORY_LIMIT == "512Mi"


@pytest.mark.parametrize("text,expected", [
    ("256Mi", 256 * 1024 ** 2), ("1Gi", 1024 ** 3), ("0.5Gi", 512 * 1024 ** 2), ("64Ki", 64 * 1024),
    ("1Ti", 1024 ** 4), ("536870912", 536870912), ("600M", 600 * 10 ** 6), ("1G", 10 ** 9),
    ("128k", 128000), ("2T", 2 * 10 ** 12),
])
def test_parse_memory_quantity(text, expected):
    assert parse_memory_quantity(text) == expected


@pytest.mark.parametrize("text", ["", "Mi", "256MB", "256mi", "256m", "1e9", "-1Gi", "lots", "1Pi", None, 256, "1" * 5000])
def test_parse_memory_quantity_rejects(text):
    assert parse_memory_quantity(text) is None


def test_app_init_memory_raises_256mi_to_512mi_on_the_lab_values():
    updated, edit = SpringBootApi.set_app_init_memory_limit(LAB_VALUES)

    assert edit == AppInitMemoryEdit("raised", current="256Mi")
    assert changed_lines(LAB_VALUES, updated) == [(APP_INIT_256, APP_INIT_512)]
    before, after = yaml.safe_load(LAB_VALUES), yaml.safe_load(updated)
    assert after["appInit"]["resources"] == {"limits": {"cpu": "200m", "memory": "512Mi"},
                                             "requests": {"cpu": "50m", "memory": "64Mi"}}
    after["appInit"]["resources"]["limits"]["memory"] = "256Mi"
    assert after == before


@pytest.mark.parametrize("value", ["1Gi", "512Mi", "0.5Gi", "536870912", "600M", '"2Gi"'])
def test_app_init_memory_already_at_or_above_the_target_is_kept(value):
    values = with_app_init_memory(value)

    updated, edit = SpringBootApi.set_app_init_memory_limit(values)

    assert updated == values
    assert edit == AppInitMemoryEdit("kept", current=value.strip('"'))


@pytest.mark.parametrize("value,expected", [
    ('"256Mi"', '"512Mi"'),
    ("'256Mi'", "'512Mi'"),
    ("256Mi  # product default", "512Mi  # product default"),
    ("268435456", "512Mi"),                     # plain bytes (an int to YAML)
    ("300M", "512Mi"),                          # decimal suffix, still below 512Mi
])
def test_app_init_memory_keeps_quoting_and_trailing_comment(value, expected):
    values = with_app_init_memory(value)

    updated, edit = SpringBootApi.set_app_init_memory_limit(values)

    assert edit.status == "raised"
    assert changed_lines(values, updated) == [(f"            memory: {value}\n",
                                               f"            memory: {expected}\n")]
    assert yaml.safe_load(updated)["appInit"]["resources"]["limits"]["memory"] == "512Mi"


def test_app_init_memory_keeps_crlf_line_endings():
    crlf = LAB_VALUES.replace("\n", "\r\n")

    updated, edit = SpringBootApi.set_app_init_memory_limit(crlf)

    assert edit.status == "raised"
    assert changed_lines(crlf, updated) == [("            memory: 256Mi\r\n", "            memory: 512Mi\r\n")]


def test_app_init_memory_touches_only_the_app_init_limits_line():
    """requests.memory (even listed first) and other blocks' limits.memory stay as they are."""
    values = ("appInit:\n"
              "  resources:\n"
              "    requests:\n"
              "      memory: 64Mi\n"
              "    limits:\n"
              "      cpu: 200m\n"
              "      # memory: 1Gi (commented out)\n"
              "      memory: 256Mi\n"
              "sbapp:\n"
              "  resources:\n"
              "    limits:\n"
              "      memory: 256Mi\n"
              "memory: 256Mi\n")

    updated, edit = SpringBootApi.set_app_init_memory_limit(values)

    assert edit.status == "raised"
    assert changed_lines(values, updated) == [("      memory: 256Mi\n", "      memory: 512Mi\n")]
    parsed = yaml.safe_load(updated)
    assert parsed["appInit"]["resources"] == {"requests": {"memory": "64Mi"},
                                              "limits": {"cpu": "200m", "memory": "512Mi"}}
    assert parsed["sbapp"]["resources"]["limits"]["memory"] == "256Mi"
    assert parsed["memory"] == "256Mi"


@pytest.mark.parametrize("values,reason", [
    (VALUES_YAML, "no 'appInit.resources.limits.memory'"),                                  # no appInit
    ("appInit:\n    resources:\n        requests:\n            memory: 64Mi\n",
     "no 'appInit.resources.limits.memory'"),                                               # no limits
    ("appInit:\n    resources:\n        limits:\n            cpu: 200m\n",
     "no 'appInit.resources.limits.memory'"),                                               # no memory
    ("appInit: {resources: {limits: {memory: 256Mi}}}\n", "'appInit' is not a block mapping"),
    ("appInit:\n    resources:\n        limits: {cpu: 200m, memory: 256Mi}\n", "'limits' is not a block mapping"),
    ("appInit: &init\n    resources:\n        limits:\n            memory: 256Mi\n",
     "'appInit' is not a block mapping"),                                                   # anchor
    ("defaults:\n    limits: &lim\n        memory: 256Mi\n"
     "appInit:\n    resources:\n        limits: *lim\n", "use YAML aliases"),                  # alias
    ("appInit:\n    resources:\n        limits:\n            &lim\n            memory: 256Mi\n"
     "sbapp:\n    limits: *lim\n", "use YAML aliases"),                       # standalone anchor, aliased elsewhere
    ("appInit:\n    resources:\n        limits:\n            memory: \"" + "1" * 5000 + "\"\n",
     "not a recognised memory quantity"),                                   # beyond int conversion limit
    ("appInit:\n    resources:\n        limits:\n            memory: &m 256Mi\n",
     "not a recognised memory quantity"),                                                   # value anchor
    ("appInit:\n    resources:\n        limits:\n            memory: 256Mi\n            memory: 128Mi\n",
     "more than one 'memory' line"),                                                        # duplicate key
    ("appInit:\n    resources:\n        limits:\n            memory: 256Mi\n"
     "appInit:\n    resources:\n        limits:\n            memory: 128Mi\n",
     "exactly one top-level 'appInit' line"),                                               # duplicate block
    ("appInit:\n    resources:\n        limits:\n            memory: 256MB\n", "not a recognised memory quantity"),
    ("appInit:\n    resources:\n        limits:\n            memory: lots\n", "not a recognised memory quantity"),
    ("appInit:\n    resources:\n        limits:\n            memory:\n", "not a recognised memory quantity"),
    ("appInit:\n    resources:\n        limits:\n            memory: \"\"\n", "not a recognised memory quantity"),
    ("appSecrets: [" + APP_INIT_SECRET + "\n", "not valid YAML"),
])
def test_app_init_memory_unexpected_layout_is_left_unchanged_with_a_reason(values, reason):
    updated, edit = SpringBootApi.set_app_init_memory_limit(values)

    assert updated is values
    assert edit.status == "skipped" and edit.current is None
    assert reason in edit.reason
    assert APP_INIT_SECRET not in edit.reason and "256" not in edit.reason


def test_app_init_memory_two_space_indent_layout():
    values = "appInit:\n  resources:\n    limits:\n      memory: 256Mi\nreplicaCount: 0\n"

    updated, edit = SpringBootApi.set_app_init_memory_limit(values)

    assert edit == AppInitMemoryEdit("raised", current="256Mi")
    assert updated == values.replace("256Mi", "512Mi")


def test_app_init_memory_rejects_a_target_that_is_not_a_quantity():
    with pytest.raises(ValueError):
        SpringBootApi.set_app_init_memory_limit(LAB_VALUES, "lots")


def test_create_submits_the_raised_app_init_memory_limit(capsys):
    seen = {}

    def capture(files, params, timeout):
        seen["values"] = files["values.yaml"][1].decode()
        return {"appId": APP_ID, "status": "success"}

    client = FakeClient({("GET", "/v1/dp/apps"): [],
                         ("GET", f"/v2/dp/builds/{BUILD_ID}/values"): LAB_VALUES,
                         ("POST", "/v2/dp/deploy/release"): capture,
                         ("GET", RELEASE): deployed_release()})

    SpringBootApi(client).ensure_app(BUILD_ID, APP_NAME, DP_NS)

    sent = yaml.safe_load(seen["values"])
    assert sent["appInit"]["resources"]["limits"]["memory"] == "512Mi"
    assert sent["appInit"]["resources"]["requests"]["memory"] == "64Mi"
    assert (APP_INIT_256, APP_INIT_512) in changed_lines(LAB_VALUES, seen["values"])
    assert "[SB] app-init memory limit 256Mi -> 512Mi" in capsys.readouterr().out


def test_create_keeps_a_larger_app_init_memory_limit(capsys):
    seen = {}

    def capture(files, params, timeout):
        seen["values"] = files["values.yaml"][1].decode()
        return {"appId": APP_ID, "status": "success"}

    values = with_app_init_memory("1Gi")
    client = FakeClient({("GET", "/v1/dp/apps"): [],
                         ("GET", f"/v2/dp/builds/{BUILD_ID}/values"): values,
                         ("POST", "/v2/dp/deploy/release"): capture,
                         ("GET", RELEASE): deployed_release()})

    SpringBootApi(client).ensure_app(BUILD_ID, APP_NAME, DP_NS)

    assert yaml.safe_load(seen["values"])["appInit"]["resources"]["limits"]["memory"] == "1Gi"
    assert "app-init memory limit 1Gi is already >= 512Mi, left unchanged" in capsys.readouterr().out


def test_create_without_app_init_still_deploys_and_warns(capsys):
    """The bump is a safety margin: a layout it cannot edit is a warning, not a failed deploy."""
    seen = {}

    def capture(files, params, timeout):
        seen["values"] = files["values.yaml"][1].decode()
        return {"appId": APP_ID, "status": "success"}

    client = FakeClient({("GET", "/v1/dp/apps"): [],
                         ("GET", f"/v2/dp/builds/{BUILD_ID}/values"): VALUES_YAML,
                         ("POST", "/v2/dp/deploy/release"): capture,
                         ("GET", RELEASE): deployed_release()})

    assert SpringBootApi(client).ensure_app(BUILD_ID, APP_NAME, DP_NS) == APP_ID

    assert "appInit" not in seen["values"]
    out = capsys.readouterr().out
    assert "[WARNING] [SB] app-init memory limit left unchanged" in out
    assert APP_INIT_SECRET not in out and "s3cr3t" not in out


def test_reused_app_gets_no_app_init_memory_edit(capsys):
    client = FakeClient({
        ("GET", "/v1/dp/apps"): [{"appId": APP_ID, "appName": APP_NAME, "namespace": DP_NS}],
        ("GET", RELEASE): deployed_release(),
    })

    assert SpringBootApi(client).ensure_app(BUILD_ID, APP_NAME, DP_NS) == APP_ID

    assert not client.calls_to("GET", f"/v2/dp/builds/{BUILD_ID}/values")
    assert not client.calls_to("POST", "/v2/dp/deploy/release")
    assert not [c for c in client.calls if c[0] == "PUT"]
    out = capsys.readouterr().out
    assert "keeps its current tags and app-init memory limit" in out
    assert "->" not in out


@pytest.mark.parametrize("release", [{"releaseStatus": "failed"}, {"releaseStatus": "pending-install"}, {}])
def test_ensure_app_fails_unless_the_release_reads_back_deployed(release):
    client = FakeClient({
        ("GET", "/v1/dp/apps"): [],
        ("GET", f"/v2/dp/builds/{BUILD_ID}/values"): VALUES_YAML,
        ("POST", "/v2/dp/deploy/release"): {"appId": APP_ID, "status": "success"},
        ("GET", RELEASE): release,
    })

    with pytest.raises(RuntimeError, match="expected 'deployed'"):
        SpringBootApi(client).ensure_app(BUILD_ID, APP_NAME, DP_NS)


def test_ensure_app_fails_when_the_values_are_not_yaml_text():
    client = FakeClient({("GET", "/v1/dp/apps"): [],
                         ("GET", f"/v2/dp/builds/{BUILD_ID}/values"): {"appConfig": {}}})

    with pytest.raises(RuntimeError, match="no YAML document"):
        SpringBootApi(client).ensure_app(BUILD_ID, APP_NAME, DP_NS)


# --------------------------------------------------------------------------
# make_public
# --------------------------------------------------------------------------

def test_make_public_ingress_body_follows_the_ui_rule_and_links_the_resource():
    client = FakeClient({("GET", EP): Seq([ENDPOINTS_PRIVATE, ENDPOINTS_PUBLIC]),
                         ("POST", PUBLIC): {"appId": APP_ID, "status": "success"}})

    url = SpringBootApi(client).make_public(APP_ID, DP_NS, INGRESS_ROUTE)

    assert url == PUBLIC_URL
    (_, _, kwargs), = client.calls_to("POST", PUBLIC)
    assert kwargs["params"] == {"namespace": DP_NS}
    # Byte-for-byte the body the lab accepted (link-test 020).
    assert json.loads(kwargs["data"]) == {
        "resourceInstanceName": "traefik-springboot",
        "ingressControllerName": "traefik",
        "ingressClassName": "traefik",
        "ingressHostName": SB_HOST,
        "portServicePathMappings": [{"port": 8080, "servicePath": f"/tibco/apps/{APP_ID}/http",
                                     "isPublic": True, "isServiceDiscoveryEnabled": True}],
        "ingressTLSConfigs": [],
        "customAnnotations": [],
    }


def test_make_public_gateway_body():
    client = FakeClient({("GET", EP): Seq([ENDPOINTS_PRIVATE, ENDPOINTS_PUBLIC]),
                         ("POST", PUBLIC): {"appId": APP_ID, "status": "success"}})

    SpringBootApi(client).make_public(APP_ID, DP_NS, GATEWAY_ROUTE)

    body = json.loads(client.calls_to("POST", PUBLIC)[0][2]["data"])
    assert body == {
        "resourceInstanceName": "nginx-springboot",
        "gatewayControllerName": "nginx",
        "gatewayName": "nginx-gateway",
        "gatewayNamespace": "ingress-system",
        "gatewayHostName": SB_HOST,
        "gatewaySectionName": "https",
        "portServicePathMappings": [{"port": 8080, "servicePath": f"/tibco/apps/{APP_ID}/http",
                                     "isPublic": True, "isServiceDiscoveryEnabled": True}],
        "customAnnotations": [],
    }


def test_make_public_gateway_body_omits_an_empty_section_name():
    route = dict(GATEWAY_ROUTE, section_name="")
    body = SpringBootApi.build_public_body(APP_ID, ENDPOINTS_PRIVATE, route)
    assert "gatewaySectionName" not in body


def test_service_path_prefers_an_existing_path_prefix():
    ep = dict(ENDPOINTS_PRIVATE["endpointsInfo"][0], pathPrefix="/custom/prefix")
    assert SpringBootApi.service_path(APP_ID, ep) == "/custom/prefix"


def test_service_path_uses_the_swagger_marked_service_else_the_first():
    ep = {"serviceInfo": [{"serviceName": "mgmt"}, {"serviceName": "api", "swagger": {"url": "/v3"}}]}
    assert SpringBootApi.service_path(APP_ID, ep) == f"/tibco/apps/{APP_ID}/api"
    ep = {"serviceInfo": [{"serviceName": "mgmt"}, {"serviceName": "api"}]}
    assert SpringBootApi.service_path(APP_ID, ep) == f"/tibco/apps/{APP_ID}/mgmt"


def test_service_path_never_empty():
    """An empty servicePath is what made the lab POST 500 with a failed helm revision."""
    with pytest.raises(RuntimeError, match="no serviceName"):
        SpringBootApi.service_path(APP_ID, {"serviceInfo": []})


def test_make_public_skips_the_post_when_already_public():
    client = FakeClient({("GET", EP): ENDPOINTS_PUBLIC})

    assert SpringBootApi(client).make_public(APP_ID, DP_NS, INGRESS_ROUTE) == PUBLIC_URL
    assert not client.calls_to("POST", PUBLIC)


@pytest.mark.parametrize("flag", [True, "true", "True", " TRUE "])
def test_make_public_reads_the_flag_tolerantly_in_the_pre_check(flag):
    client = FakeClient({("GET", EP): dict(ENDPOINTS_PUBLIC, isPublicEndpointenabled=flag)})

    assert SpringBootApi(client).make_public(APP_ID, DP_NS, INGRESS_ROUTE) == PUBLIC_URL
    assert not client.calls_to("POST", PUBLIC)


@pytest.mark.parametrize("flag", [True, "true", "TRUE"])
def test_make_public_reads_the_flag_tolerantly_in_the_read_back(flag):
    client = FakeClient({("GET", EP): Seq([ENDPOINTS_PRIVATE, dict(ENDPOINTS_PUBLIC, isPublicEndpointenabled=flag)]),
                         ("POST", PUBLIC): {"status": "success"}})

    assert SpringBootApi(client).make_public(APP_ID, DP_NS, INGRESS_ROUTE) == PUBLIC_URL


@pytest.mark.parametrize("flag", [False, "false", None, "yes", 1])
def test_make_public_read_back_rejects_anything_but_true(flag):
    client = FakeClient({("GET", EP): Seq([ENDPOINTS_PRIVATE, dict(ENDPOINTS_PUBLIC, isPublicEndpointenabled=flag)]),
                         ("POST", PUBLIC): {"status": "success"}})

    with pytest.raises(RuntimeError, match="reads back isPublicEndpointenabled"):
        SpringBootApi(client).make_public(APP_ID, DP_NS, INGRESS_ROUTE)


def test_make_public_fails_when_the_read_back_is_not_public_despite_a_200():
    """The measured trap: 200 'Public endpoint enabled successfully' and nothing created."""
    client = FakeClient({("GET", EP): Seq([ENDPOINTS_PRIVATE, ENDPOINTS_PRIVATE]),
                         ("POST", PUBLIC): {"appId": APP_ID, "status": "success",
                                            "message": "Public endpoint enabled successfully"}})

    with pytest.raises(RuntimeError, match="isPublicEndpointenabled=False"):
        SpringBootApi(client).make_public(APP_ID, DP_NS, INGRESS_ROUTE)


def test_make_public_fails_when_public_but_no_url():
    after = dict(ENDPOINTS_PUBLIC, endpointsInfo=[dict(ENDPOINTS_PRIVATE["endpointsInfo"][0])])
    client = FakeClient({("GET", EP): Seq([ENDPOINTS_PRIVATE, after]), ("POST", PUBLIC): {"status": "success"}})

    with pytest.raises(RuntimeError, match="no publicEndpoint"):
        SpringBootApi(client).make_public(APP_ID, DP_NS, INGRESS_ROUTE)


def test_make_public_500_is_redacted():
    body = ('{"errCode":"SB-PLT-1000","errMsg":"Operation failed",'
            '"errDetail":"helm values iat: ' + IAT_SECRET + '"}')
    client = FakeClient({("GET", EP): ENDPOINTS_PRIVATE, ("POST", PUBLIC): http_error("POST", PUBLIC, 500, body)})

    with pytest.raises(RedactedApiError) as exc:
        SpringBootApi(client).make_public(APP_ID, DP_NS, INGRESS_ROUTE)

    assert IAT_SECRET not in str(exc.value)
    assert "HTTP 500" in str(exc.value) and "SB-PLT-1000" in str(exc.value)


# --------------------------------------------------------------------------
# desired_replicas / parse_replica_count
# --------------------------------------------------------------------------

RUNNING = [{"instanceName": f"{APP_NAME}-64cb8686c8-mxhbz", "status": "Running", "namespace": DP_NS}]
PENDING = [{"instanceName": f"{APP_NAME}-64cb8686c8-mxhbz", "status": "Pending", "namespace": DP_NS}]
RELEASE_VALUES = f"/v2/dp/apps/{APP_ID}/release/values"
VALUES_SECRET = "s3cr3t-in-values"


def values_with(count):
    """Computed release values as the YAML the endpoint produces (only the parts we read)."""
    return ("appSecrets:\n    default:\n        SPRING_DATASOURCE_PASSWORD: " + VALUES_SECRET + "\n"
            "autoscaling:\n    enabled: false\nfullnameOverride: " + APP_NAME + "\n"
            "image:\n    replicaCount: 9\n"          # a nested key must not be mistaken for it
            f"replicaCount: {count}\n")


def test_desired_replicas_reads_the_top_level_key_of_the_computed_values():
    client = FakeClient({("GET", RELEASE_VALUES): values_with(1)})

    assert SpringBootApi(client).desired_replicas(APP_ID, DP_NS) == 1
    (_, _, kwargs), = client.calls
    assert kwargs["params"] == {"namespace": DP_NS, "allValues": "true"}
    assert "yaml" in kwargs["headers"]["Accept"]


@pytest.mark.parametrize("body,expected", [
    ("replicaCount: 0\n", 0),
    ("replicaCount: 3  # scaled\n", 3),
    ("a: 1\r\nreplicaCount: 2\r\nb: x\r\n", 2),          # CRLF line endings
    ('"replicaCount": 1\n', 1),                           # quoted key
    ("'replicaCount': 4\n", 4),
    ('replicaCount: "0"\n', 0),                           # quoted numeric value
    ("replicaCount: '1'\n", 1),
    ("{replicaCount: 5, other: x}", 5),                   # flow mapping
    ({"replicaCount": 1}, 1),
    ({"replicaCount": "2"}, 2),
])
def test_parse_replica_count_accepted_forms(body, expected):
    assert parse_replica_count(body) == expected
    assert SpringBootApi(FakeClient({("GET", RELEASE_VALUES): body})).desired_replicas(APP_ID, DP_NS) == expected


@pytest.mark.parametrize("body", [
    "replicaCount: true\n",                               # bool
    "replicaCount: -1\n",                                 # negative
    'replicaCount: "-1"\n',
    "replicaCount: 1.5\n",
    "replicaCount: many\n",
    "replicaCount:\n",                                    # null
    "image:\n    replicaCount: 1\n",                      # nested only
    "fullnameOverride: x\n",                              # absent
    "- replicaCount: 1\n",                                # sequence, not a mapping
    "just a scalar\n",
    "",
    {"replicaCount": True}, {"replicaCount": -2}, {}, ["replicaCount: 1"], None, 7,
])
def test_parse_replica_count_rejects(body):
    with pytest.raises(ValueError, match="no usable top-level replicaCount"):
        parse_replica_count(body)


@pytest.mark.parametrize("body", [
    "replicaCount: 1\npassword: [" + VALUES_SECRET + "\n",            # unclosed flow sequence
    "a: b: c " + VALUES_SECRET + "\n",                                # mapping values not allowed
    "key: \"" + VALUES_SECRET + "\n\tbad",                            # unterminated quote + tab
])
def test_malformed_yaml_gives_a_fixed_error_with_no_yaml_text_and_no_chain(body):
    with pytest.raises(ValueError) as exc:
        parse_replica_count(body)
    err = exc.value
    assert "not valid YAML" in str(err)
    assert VALUES_SECRET not in str(err)
    assert err.__cause__ is None and err.__context__ is None
    assert VALUES_SECRET not in "".join(traceback.format_exception(err))


@pytest.mark.parametrize("body", [
    "replicaCount: 1\nwhen: 2001-13-45\n",          # impossible timestamp -> ValueError in construction
    "[" * 20000 + "]" * 20000,                        # deep nesting -> RecursionError in composition
    "replicaCount: 1\n? [a, b]\n: " + VALUES_SECRET + "\n",   # unhashable key -> constructor error
])
def test_construction_and_nesting_failures_get_the_same_fixed_error(body):
    with pytest.raises(ValueError, match="not valid YAML") as exc:
        parse_replica_count(body)
    assert VALUES_SECRET not in str(exc.value)
    assert exc.value.__cause__ is None and exc.value.__context__ is None


@pytest.mark.parametrize("bug", [KeyError("bug"), AttributeError("bug"), MemoryError()])
def test_programming_errors_are_not_relabelled_as_invalid_yaml(monkeypatch, bug):
    def broken_safe_load(text):
        raise bug

    monkeypatch.setattr(sb_mod.yaml, "safe_load", broken_safe_load)
    with pytest.raises(type(bug)):
        parse_replica_count("replicaCount: 1\n")


def test_desired_replicas_error_is_sanitized_and_unchained():
    client = FakeClient({("GET", RELEASE_VALUES): "replicaCount: [" + VALUES_SECRET + "\n"})

    with pytest.raises(RuntimeError) as exc:
        SpringBootApi(client).desired_replicas(APP_ID, DP_NS)
    err = exc.value
    assert str(err).startswith(f"GET {RELEASE_VALUES}: ")
    assert VALUES_SECRET not in "".join(traceback.format_exception(err))
    assert err.__cause__ is None and err.__context__ is None


# --------------------------------------------------------------------------
# ensure_running
# --------------------------------------------------------------------------

def test_ensure_running_desired_zero_with_an_old_pod_scales_to_one(monkeypatch):
    """Decided on desired replicas: an old/terminating pod does not mean 'running wanted'."""
    FakeClock().install(monkeypatch, sb_mod)
    client = FakeClient({("GET", RELEASE_VALUES): Seq([values_with(0), values_with(1)]),
                         ("GET", INSTANCES): Seq([PENDING, RUNNING]),
                         ("PUT", SCALE): {"status": "success", "code": "202"}})

    SpringBootApi(client).ensure_running(APP_ID, DP_NS)

    (_, _, kwargs), = client.calls_to("PUT", SCALE)
    assert kwargs["params"] == {"count": 1, "namespace": DP_NS}
    assert "data" not in kwargs


def test_ensure_running_desired_one_with_zero_pods_waits_without_scaling(monkeypatch):
    clock = FakeClock().install(monkeypatch, sb_mod)
    client = FakeClient({("GET", RELEASE_VALUES): values_with(1),
                         ("GET", INSTANCES): Seq([[], PENDING, RUNNING])})

    SpringBootApi(client).ensure_running(APP_ID, DP_NS)

    assert not client.calls_to("PUT", SCALE)
    assert clock.sleeps == [10, 10]


def test_ensure_running_keeps_a_larger_desired_count(monkeypatch):
    """Never scale a deliberate 2 down to 1."""
    FakeClock().install(monkeypatch, sb_mod)
    client = FakeClient({("GET", RELEASE_VALUES): values_with(2), ("GET", INSTANCES): RUNNING})

    SpringBootApi(client).ensure_running(APP_ID, DP_NS)

    assert not client.calls_to("PUT", SCALE)


def test_ensure_running_running_pod_is_not_enough_while_desired_is_zero(monkeypatch):
    """After the scale, a Running pod read while desired still reads 0 is not done yet."""
    clock = FakeClock().install(monkeypatch, sb_mod)
    client = FakeClient({("GET", RELEASE_VALUES): Seq([values_with(0), values_with(0), values_with(1)]),
                         ("GET", INSTANCES): RUNNING, ("PUT", SCALE): {"code": "202"}})

    SpringBootApi(client).ensure_running(APP_ID, DP_NS)

    assert clock.sleeps == [10]


def test_ensure_running_missing_count_raises_at_once(monkeypatch):
    clock = FakeClock().install(monkeypatch, sb_mod)
    client = FakeClient({("GET", RELEASE_VALUES): "fullnameOverride: x\n", ("GET", INSTANCES): RUNNING})

    with pytest.raises(RuntimeError, match="no usable top-level replicaCount"):
        SpringBootApi(client).ensure_running(APP_ID, DP_NS)
    assert not client.calls_to("PUT", SCALE) and clock.sleeps == []


def test_ensure_running_polls_through_transient_errors(monkeypatch):
    FakeClock().install(monkeypatch, sb_mod)
    client = FakeClient({("GET", RELEASE_VALUES): Seq([values_with(1), http_error("GET", RELEASE_VALUES, 503),
                                                       values_with(1)]),
                         ("GET", INSTANCES): Seq([requests.ReadTimeout("t"), RUNNING])})

    SpringBootApi(client).ensure_running(APP_ID, DP_NS)

    # entry read; poll 1: values 503; poll 2: instances timeout; poll 3: running
    assert len(client.calls_to("GET", RELEASE_VALUES)) == 4


def test_ensure_running_raises_at_once_on_a_shape_error(monkeypatch):
    clock = FakeClock().install(monkeypatch, sb_mod)
    client = FakeClient({("GET", RELEASE_VALUES): values_with(1), ("GET", INSTANCES): {"instances": []}})

    with pytest.raises(RuntimeError, match="unexpected shape"):
        SpringBootApi(client).ensure_running(APP_ID, DP_NS)
    assert clock.sleeps == []


def test_ensure_running_times_out_with_the_last_state(monkeypatch):
    FakeClock().install(monkeypatch, sb_mod)
    client = FakeClient({("GET", RELEASE_VALUES): values_with(1), ("GET", INSTANCES): PENDING})

    with pytest.raises(TimeoutError, match="not Running after 30s.*desired=1.*Pending"):
        SpringBootApi(client).ensure_running(APP_ID, DP_NS, timeout=30, interval=10)


def slow(clock, value, seconds=10):
    def answer(**kwargs):
        clock.now += seconds
        if isinstance(value, BaseException):
            raise value
        return value
    return answer


def calls_with_timeouts(client):
    return [(c[0], c[1].rsplit("/", 1)[-1], c[2]["timeout"]) for c in client.calls]


def test_ensure_running_budget_starts_at_entry(monkeypatch):
    clock = FakeClock().install(monkeypatch, sb_mod)
    client = FakeClient({("GET", RELEASE_VALUES): slow(clock, values_with(0), 20),
                         ("PUT", SCALE): slow(clock, {"code": "202"}, 20)})

    with pytest.raises(TimeoutError):
        SpringBootApi(client).ensure_running(APP_ID, DP_NS, timeout=30, interval=10)

    # values @t=0 -> 30; scale @t=20 -> 10; t=40: no poll starts.
    assert calls_with_timeouts(client) == [("GET", "values", 30), ("PUT", "scale", 10)]


def test_ensure_running_rebudgets_the_second_get_of_a_probe(monkeypatch):
    """If the values GET used up the budget, the instances GET is not started."""
    clock = FakeClock().install(monkeypatch, sb_mod)
    client = FakeClient({("GET", RELEASE_VALUES): Seq([values_with(1), slow(clock, values_with(1), 15)]),
                         ("GET", INSTANCES): slow(clock, PENDING, 1)})

    with pytest.raises(TimeoutError):
        SpringBootApi(client).ensure_running(APP_ID, DP_NS, timeout=10, interval=10)

    # entry values @t=0; probe values @t=0 (timeout 10) completes @t=15 -> instances never sent
    assert calls_with_timeouts(client) == [("GET", "values", 10), ("GET", "values", 10)]


def test_ensure_running_second_get_gets_the_shrunken_budget(monkeypatch):
    clock = FakeClock().install(monkeypatch, sb_mod)
    client = FakeClient({("GET", RELEASE_VALUES): Seq([values_with(1), slow(clock, values_with(1), 6)]),
                         ("GET", INSTANCES): RUNNING})

    SpringBootApi(client).ensure_running(APP_ID, DP_NS, timeout=20, interval=10)

    assert calls_with_timeouts(client) == [("GET", "values", 20), ("GET", "values", 20),
                                           ("GET", "instances", 14)]


def test_ensure_running_a_running_read_past_the_deadline_is_not_success(monkeypatch):
    clock = FakeClock().install(monkeypatch, sb_mod)
    client = FakeClient({("GET", RELEASE_VALUES): values_with(1),
                         ("GET", INSTANCES): slow(clock, RUNNING, 12)})

    with pytest.raises(TimeoutError, match="past the deadline"):
        SpringBootApi(client).ensure_running(APP_ID, DP_NS, timeout=10, interval=10)


# --------------------------------------------------------------------------
# ensure_stopped
# --------------------------------------------------------------------------

def test_ensure_stopped_desired_zero_and_no_pods_sends_nothing(monkeypatch):
    """No PUT: every scale adds a helm revision."""
    FakeClock().install(monkeypatch, sb_mod)
    client = FakeClient({("GET", RELEASE_VALUES): values_with(0), ("GET", INSTANCES): []})

    SpringBootApi(client).ensure_stopped(APP_ID, DP_NS)

    assert not client.calls_to("PUT", SCALE)


def test_ensure_stopped_desired_one_with_zero_pods_still_scales(monkeypatch):
    """A Deployment between pods (rollout/reconcile) still wants 1 — observed 0 is not stopped."""
    FakeClock().install(monkeypatch, sb_mod)
    client = FakeClient({("GET", RELEASE_VALUES): Seq([values_with(1), values_with(0)]),
                         ("GET", INSTANCES): [], ("PUT", SCALE): {"code": "202"}})

    SpringBootApi(client).ensure_stopped(APP_ID, DP_NS)

    (_, _, kwargs), = client.calls_to("PUT", SCALE)
    assert kwargs["params"] == {"count": 0, "namespace": DP_NS}
    assert "data" not in kwargs


def test_ensure_stopped_desired_zero_with_a_terminating_pod_waits_without_scaling(monkeypatch):
    clock = FakeClock().install(monkeypatch, sb_mod)
    terminating = [dict(RUNNING[0], status="Terminating")]
    client = FakeClient({("GET", RELEASE_VALUES): values_with(0),
                         ("GET", INSTANCES): Seq([terminating, terminating, []])})

    SpringBootApi(client).ensure_stopped(APP_ID, DP_NS, timeout=300, interval=10)

    assert not client.calls_to("PUT", SCALE)
    assert len(client.calls_to("GET", INSTANCES)) == 3
    assert clock.sleeps == [10]


def test_ensure_stopped_scales_a_running_app_and_waits_for_desired_zero_and_no_pods(monkeypatch):
    clock = FakeClock().install(monkeypatch, sb_mod)
    terminating = [dict(RUNNING[0], status="Terminating")]
    client = FakeClient({
        ("GET", RELEASE_VALUES): Seq([values_with(1), values_with(1), values_with(0), values_with(0),
                                      values_with(0)]),
        ("GET", INSTANCES): Seq([RUNNING, [], terminating, http_error("GET", INSTANCES, 502), []]),
        ("PUT", SCALE): {"status": "success", "code": "202"}})

    SpringBootApi(client).ensure_stopped(APP_ID, DP_NS, timeout=300, interval=10)

    # poll 1: desired still 1 (0 pods is not enough); poll 2: terminating; poll 3: 502; poll 4: done
    assert len(client.calls_to("PUT", SCALE)) == 1
    assert clock.sleeps == [10, 10, 10]


def test_ensure_stopped_times_out_with_the_state_left(monkeypatch):
    FakeClock().install(monkeypatch, sb_mod)
    client = FakeClient({("GET", RELEASE_VALUES): values_with(1), ("GET", INSTANCES): RUNNING,
                         ("PUT", SCALE): {"code": "202"}})

    with pytest.raises(TimeoutError, match="not stopped after 30s.*desired=1.*Running"):
        SpringBootApi(client).ensure_stopped(APP_ID, DP_NS, timeout=30, interval=10)
    assert len(client.calls_to("PUT", SCALE)) == 1  # never re-sent


def test_ensure_stopped_missing_replica_count_raises_at_once(monkeypatch):
    clock = FakeClock().install(monkeypatch, sb_mod)
    client = FakeClient({("GET", RELEASE_VALUES): "fullnameOverride: x\n", ("GET", INSTANCES): RUNNING})

    with pytest.raises(RuntimeError, match="no usable top-level replicaCount"):
        SpringBootApi(client).ensure_stopped(APP_ID, DP_NS)
    assert not client.calls_to("PUT", SCALE) and clock.sleeps == []


def test_ensure_stopped_shape_error_while_polling_raises_at_once(monkeypatch):
    clock = FakeClock().install(monkeypatch, sb_mod)
    client = FakeClient({("GET", RELEASE_VALUES): values_with(0),
                         ("GET", INSTANCES): Seq([RUNNING, {"items": []}])})

    with pytest.raises(RuntimeError, match="unexpected shape"):
        SpringBootApi(client).ensure_stopped(APP_ID, DP_NS)
    assert clock.sleeps == []


def test_ensure_stopped_scale_failure_is_redacted(monkeypatch):
    FakeClock().install(monkeypatch, sb_mod)
    client = FakeClient({("GET", RELEASE_VALUES): values_with(1), ("GET", INSTANCES): RUNNING,
                         ("PUT", SCALE): http_error("PUT", SCALE, 500)})

    with pytest.raises(RedactedApiError) as exc:
        SpringBootApi(client).ensure_stopped(APP_ID, DP_NS)
    assert IAT_SECRET not in str(exc.value)


def test_ensure_stopped_budget_starts_at_entry(monkeypatch):
    """The initial reads and the scale count against the same deadline as the polling."""
    clock = FakeClock().install(monkeypatch, sb_mod)
    client = FakeClient({("GET", RELEASE_VALUES): slow(clock, values_with(1)),
                         ("GET", INSTANCES): slow(clock, RUNNING), ("PUT", SCALE): slow(clock, {"code": "202"})})

    with pytest.raises(TimeoutError):
        SpringBootApi(client).ensure_stopped(APP_ID, DP_NS, timeout=25, interval=10)

    # values @t=0 (25 left) -> 25; instances @t=10 -> 15; scale @t=20 -> 5; t=30: spent, no poll.
    assert calls_with_timeouts(client) == [("GET", "values", 25), ("GET", "instances", 15), ("PUT", "scale", 5)]


def test_ensure_stopped_an_already_stopped_read_past_the_deadline_is_not_success(monkeypatch):
    """The early 'nothing to stop' return is a success too, so it must also meet the deadline."""
    clock = FakeClock().install(monkeypatch, sb_mod)
    client = FakeClient({("GET", RELEASE_VALUES): values_with(0), ("GET", INSTANCES): slow(clock, [], 12)})

    with pytest.raises(TimeoutError, match="past the deadline"):
        SpringBootApi(client).ensure_stopped(APP_ID, DP_NS, timeout=10, interval=10)


def test_ensure_stopped_does_not_start_the_entry_instances_get_once_spent(monkeypatch):
    clock = FakeClock().install(monkeypatch, sb_mod)
    client = FakeClient({("GET", RELEASE_VALUES): slow(clock, values_with(0), 12), ("GET", INSTANCES): []})

    with pytest.raises(TimeoutError, match="budget is spent"):
        SpringBootApi(client).ensure_stopped(APP_ID, DP_NS, timeout=10, interval=10)
    assert not client.calls_to("GET", INSTANCES)


def test_ensure_stopped_rebudgets_the_second_get_of_a_probe(monkeypatch):
    clock = FakeClock().install(monkeypatch, sb_mod)
    client = FakeClient({("GET", RELEASE_VALUES): Seq([values_with(0), slow(clock, values_with(0), 15)]),
                         ("GET", INSTANCES): Seq([RUNNING, []])})

    with pytest.raises(TimeoutError):
        SpringBootApi(client).ensure_stopped(APP_ID, DP_NS, timeout=10, interval=10)

    # entry values, entry instances, probe values (completes @t=15) -> probe instances not sent
    assert [c[1].rsplit("/", 1)[-1] for c in client.calls] == ["values", "instances", "values"]


# --------------------------------------------------------------------------
# ping
# --------------------------------------------------------------------------

class FakeResponse:
    def __init__(self, status, body=None):
        self.status_code = status
        self._body = body

    def json(self):
        if self._body is None:
            raise ValueError("no json")
        return self._body


def test_ping_hits_the_public_ping_path_without_the_cp_token(monkeypatch):
    FakeClock().install(monkeypatch, sb_mod)
    seen = []

    def http_get(url, **kwargs):
        seen.append((url, kwargs))
        return FakeResponse(200, {"message": "pong"})

    assert SpringBootApi(FakeClient(), http_get=http_get).ping(PUBLIC_URL + "/") is True
    url, kwargs = seen[0]
    assert url == PUBLIC_URL + "/api/public/ping"
    assert "headers" not in kwargs and "auth" not in kwargs


def scripted_get(answers, seen=None):
    def http_get(url, **kwargs):
        if seen is not None:
            seen.append(url)
        a = answers.pop(0) if len(answers) > 1 else answers[0]
        if isinstance(a, Exception):
            raise a
        return a
    return http_get


def test_ping_waits_through_503_until_pong(monkeypatch):
    """The QA E2E failure: pod phase Running, container not Ready, traefik answers 503 for
    longer than 3 x 10 s. Those must be waited out, not counted as failures."""
    clock = FakeClock().install(monkeypatch, sb_mod)
    answers = [FakeResponse(503), FakeResponse(503), FakeResponse(200, {"message": "pong"})]

    assert SpringBootApi(FakeClient(), http_get=scripted_get(answers)).ping(PUBLIC_URL) is True
    assert clock.sleeps == [10, 10]


@pytest.mark.parametrize("not_ready", [FakeResponse(404), FakeResponse(502), FakeResponse(504),
                                       requests.ConnectionError("refused"), requests.ReadTimeout("t"),
                                       requests.ConnectTimeout("t")])
def test_ping_treats_route_and_transport_errors_as_not_ready(monkeypatch, not_ready):
    FakeClock().install(monkeypatch, sb_mod)
    answers = [not_ready, FakeResponse(200, {"message": "pong"})]

    assert SpringBootApi(FakeClient(), http_get=scripted_get(answers)).ping(PUBLIC_URL) is True


def test_ping_times_out_with_the_last_status(monkeypatch):
    clock = FakeClock().install(monkeypatch, sb_mod)
    seen = []

    with pytest.raises(TimeoutError) as exc:
        SpringBootApi(FakeClient(), http_get=scripted_get([FakeResponse(503)], seen)).ping(
            PUBLIC_URL, timeout=300, interval=10)

    assert "after 300s" in str(exc.value) and "last: HTTP 503" in str(exc.value)
    assert len(seen) == 30            # t=0..290: no attempt starts at the 300 s deadline
    assert sum(clock.sleeps) == 300


def test_ping_timeout_is_parameterized(monkeypatch):
    FakeClock().install(monkeypatch, sb_mod)
    seen = []

    with pytest.raises(TimeoutError, match="after 30s"):
        SpringBootApi(FakeClient(), http_get=scripted_get([requests.ConnectionError("x")], seen)).ping(
            PUBLIC_URL, timeout=30, interval=10)
    assert len(seen) == 3


def test_ping_caps_the_request_timeout_and_rejects_a_late_pong(monkeypatch):
    clock = FakeClock().install(monkeypatch, sb_mod)
    timeouts = []
    answers = [FakeResponse(503), FakeResponse(200, {"message": "pong"})]

    def slow_get(url, timeout=None, **kwargs):
        timeouts.append(timeout)
        clock.now += 10
        return answers.pop(0)

    with pytest.raises(TimeoutError, match="past the deadline"):
        SpringBootApi(FakeClient(), http_get=slow_get).ping(PUBLIC_URL, timeout=25, interval=10)
    assert timeouts == [25, 5]


def test_ping_starts_no_attempt_after_the_deadline(monkeypatch):
    clock = FakeClock().install(monkeypatch, sb_mod)
    calls = []

    def hanging_get(url, timeout=None, **kwargs):
        calls.append(timeout)
        clock.now += 30  # the read timeout fires after its full 30 s
        raise requests.ReadTimeout("t")

    with pytest.raises(TimeoutError, match="after 30s"):
        SpringBootApi(FakeClient(), http_get=hanging_get).ping(PUBLIC_URL, timeout=30, interval=10)
    assert calls == [30] and clock.sleeps == []


@pytest.mark.parametrize("status", [401, 403, 500, 400])
def test_ping_fails_at_once_on_any_other_status(monkeypatch, status):
    clock = FakeClock().install(monkeypatch, sb_mod)
    seen = []

    with pytest.raises(RuntimeError, match=f"HTTP {status}"):
        SpringBootApi(FakeClient(), http_get=scripted_get([FakeResponse(status)], seen)).ping(PUBLIC_URL)
    assert len(seen) == 1 and clock.sleeps == []


@pytest.mark.parametrize("body", [{"message": "nope"}, None, ["pong"]])
def test_ping_fails_at_once_on_a_200_that_is_not_pong(monkeypatch, body):
    clock = FakeClock().install(monkeypatch, sb_mod)

    with pytest.raises(RuntimeError, match="expected 'pong'"):
        SpringBootApi(FakeClient(), http_get=scripted_get([FakeResponse(200, body)])).ping(PUBLIC_URL)
    assert clock.sleeps == []


def test_ping_does_not_swallow_other_request_errors(monkeypatch):
    """InvalidURL is a RequestException but not a connection/timeout: deterministic."""
    clock = FakeClock().install(monkeypatch, sb_mod)

    with pytest.raises(requests.exceptions.InvalidURL):
        SpringBootApi(FakeClient(), http_get=scripted_get([requests.exceptions.InvalidURL("x")])).ping(PUBLIC_URL)
    assert clock.sleeps == []


def test_ping_verifies_tls_by_default(monkeypatch):
    FakeClock().install(monkeypatch, sb_mod)
    seen = []

    def http_get(url, **kwargs):
        seen.append(kwargs.get("verify"))
        return FakeResponse(200, {"message": "pong"})

    SpringBootApi(FakeClient(), http_get=http_get).ping(PUBLIC_URL)
    SpringBootApi(FakeClient(), http_get=http_get).ping(PUBLIC_URL, verify=False)
    assert seen == [True, False]


def test_ping_fails_at_once_on_a_certificate_error(monkeypatch):
    """SSLError is a ConnectionError, but a bad certificate does not heal by waiting."""
    clock = FakeClock().install(monkeypatch, sb_mod)

    with pytest.raises(RuntimeError, match="failed TLS verification"):
        SpringBootApi(FakeClient(), http_get=scripted_get([requests.exceptions.SSLError("cert")])).ping(PUBLIC_URL)
    assert clock.sleeps == []
