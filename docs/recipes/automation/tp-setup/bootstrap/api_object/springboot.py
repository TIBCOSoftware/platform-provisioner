#
# Copyright 2025 Cloud Software Group, Inc.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0

"""Spring Boot capability public API (`https://<sb-fqdn>/tibco/sb/<dpId>/public`).

Buildpack -> build -> deploy -> public endpoint -> scale -> ping, every step re-runnable.
tibcop 1.21/1.22 has no SB build/deploy/endpoint/scale command, so this is a transitional
REST path (PCP-25475) to be deleted once tibcop covers SB.

Behaviour measured against sbprovisioner 1.22.2 (CP 1.22.0-alpha):
  * build is synchronous (~55 s) and returns `{buildId}`; there is no build-status API;
  * a deploy lands with `replicaCount: 0`, so the app is DEPLOYED but not running until
    scaled; the app name comes from `fullnameOverride` in the build's values.yaml;
  * POST endpoints/public answers 200 even when it created nothing (no ingress fields),
    and 500 with a failed helm revision when servicePath is empty — so success is only
    ever decided by reading `/endpoints` back;
  * every PUT scale adds a helm revision even at the same count, so scale is only sent
    when it changes something (to 1 when there are no instances, to 0 when there are).

All HTTP failures surface as `RedactedApiError` (see api_object/cp_capability.py).
"""

from fractions import Fraction
import json
import re
import time
from typing import NamedTuple, Optional

import requests
import yaml

from api_object.cp_capability import TRANSIENT_ERRORS, redacted_call, request_timeout
from utils.color_logger import ColorLogger

PING_PATH = "/api/public/ping"
# Tag on apps the CLI path creates; the same string the BWCE/BW5CE/Flogo CLI deploy payloads
# carry (upload/{bwce,bw5ce,flogo}-payload.json "tags"). A tag must not contain "-": the
# platform joins an app's tags with "-" when it stores them, so "cli-created" was stored as two
# tags ("cli", "created"), and the Flogo provisioner now rejects such a tag outright (PCP-29092).
# tests/test_upload_payload_tags.py pins this.
CLI_APP_TAG = "clicreated"
_PLAIN_YAML_SCALAR = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
# Statuses the app's public route answers while the backend has no ready endpoint yet
# (traefik: 404 before the route is programmed, 502/503/504 while the pod is not Ready).
PING_NOT_READY_STATUSES = frozenset({404, 502, 503, 504})
# Memory limit for the app's init container (appInit.resources.limits.memory), raised from the
# build values' 256Mi on create. Measured on the lab for the 95.7MB demo jar: app-init peaks at
# ~283MiB (it holds ~2x the jar in anonymous memory plus the jar in page cache), so 256Mi sits at
# the edge and is OOMKilled intermittently. The 256Mi default is an SB product-side limit.
APP_INIT_MEMORY_LIMIT = "512Mi"
_MEMORY_QUANTITY = re.compile(r"([0-9]+(?:\.[0-9]+)?)(Ki|Mi|Gi|Ti|k|M|G|T)?")
_MEMORY_FACTORS = {None: 1, "Ki": 1024, "Mi": 1024 ** 2, "Gi": 1024 ** 3, "Ti": 1024 ** 4,
                   "k": 1000, "M": 1000 ** 2, "G": 1000 ** 3, "T": 1000 ** 4}
_BLOCK_HEADER = r"""["']?{key}["']?:[ \t]*(#.*)?"""
_MEMORY_LINE = re.compile(r"""(["']?memory["']?:[ \t]*)(?P<q>["']?)(?P<value>[0-9A-Za-z.]+)(?P=q)"""
                          r"""(?P<comment>[ \t]+#.*)?""")


class AppInitMemoryEdit(NamedTuple):
    """Outcome of set_app_init_memory_limit.

    status: "raised" (the line was edited), "kept" (already >= the target) or "skipped"
    (left unchanged because the layout or value is not one this code edits; log a warning).
    current: the quantity found, only set when it parsed. reason: fixed text, never YAML.
    """
    status: str
    current: Optional[str] = None
    reason: Optional[str] = None


def parse_memory_quantity(text):
    """Bytes for a k8s memory quantity (plain, Ki/Mi/Gi/Ti, k/M/G/T), or None if not one."""
    match = _MEMORY_QUANTITY.fullmatch(text.strip()) if isinstance(text, str) else None
    if not match:
        return None
    try:
        number = Fraction(match.group(1))
    except ValueError:  # e.g. more digits than Python's int conversion limit
        return None
    return number * _MEMORY_FACTORS[match.group(2)]


def is_true(value):
    """True for a JSON true or the string "true" (any case); the lab returns real booleans."""
    return value is True or (isinstance(value, str) and value.strip().lower() == "true")


_REPLICA_COUNT_ERROR = "has no usable top-level replicaCount; cannot tell the desired replicas"


def parse_replica_count(values):
    """Return the top-level `replicaCount` of release values (YAML text or a parsed mapping).

    Parsed with yaml.safe_load. The document must be a mapping and the value a non-negative
    integer; a quoted numeric string ("0", "1") is accepted and converted, since helm values
    may carry it either way. A bool, a negative or non-numeric value, a nested-only key, a
    non-mapping document or unparseable YAML all raise ValueError with a fixed message: the
    values carry app secrets, so no YAML text is echoed, and the parser's exception is not
    kept in the chain (__cause__/__context__ are both None).
    """
    data = values
    if isinstance(values, str):
        parsed_ok = True
        try:
            data = yaml.safe_load(values)
        # The failures parsing untrusted text can produce: YAMLError (scanner/parser/
        # constructor), ValueError/TypeError from scalar construction (e.g. an impossible
        # timestamp), RecursionError from deep nesting. Anything else (a programming error,
        # MemoryError) is not "invalid YAML" and propagates as itself.
        except (yaml.YAMLError, ValueError, TypeError, RecursionError):
            parsed_ok = False
        if not parsed_ok:
            # Raised outside the except block so the parser exception (which can quote the
            # offending line) is not even referenced as __context__.
            raise ValueError(f"release values are not valid YAML; {_REPLICA_COUNT_ERROR}") from None
    count = data.get("replicaCount") if isinstance(data, dict) else None
    if isinstance(count, str) and count.strip().isdigit() and count.strip().isascii():
        count = int(count.strip())
    if isinstance(count, int) and not isinstance(count, bool) and count >= 0:
        return count
    raise ValueError(f"release values {_REPLICA_COUNT_ERROR}")


def _safe_load_values(values_yaml):
    """yaml.safe_load for deploy values, with a fixed error (no YAML text, nothing chained)."""
    parsed_ok = True
    try:
        data = yaml.safe_load(values_yaml)
    except (yaml.YAMLError, ValueError, TypeError, RecursionError):
        parsed_ok = False
    if not parsed_ok:
        raise RuntimeError("deploy values are not valid YAML") from None
    return data


_MISSING = object()


class _SkipEdit(Exception):
    """Internal: the app-init memory edit is not applied; args[0] is a fixed reason."""


def _child_line(lines, parent, parent_indent, key, header):
    """Index of the one direct child line `key:` of the block opened at lines[parent].

    The block's children are the content lines after `parent` indented deeper than
    `parent_indent`, up to the first content line that is not; its direct children sit at
    the indent of the first one. header=True requires a block-mapping header (`key:` with
    nothing but a comment after it). Raises _SkipEdit when the key is absent, repeated, or
    not in the expected form.
    """
    child_indent = None
    found = []
    for i in range(parent + 1, len(lines)):
        text = lines[i].rstrip("\r\n")
        if not text.strip() or text.lstrip().startswith("#"):
            continue
        indent = len(text) - len(text.lstrip(" "))
        if indent <= parent_indent:
            break
        if child_indent is None:
            child_indent = indent
        if indent == child_indent and re.match(rf"""["']?{key}["']?:""", text[indent:]):
            found.append(i)
    if not found:
        raise _SkipEdit(f"no '{key}' line in its block")
    if len(found) > 1:
        raise _SkipEdit(f"more than one '{key}' line in its block")
    text = lines[found[0]].rstrip("\r\n")
    if header and not re.fullmatch(_BLOCK_HEADER.format(key=key), text[child_indent:]):
        raise _SkipEdit(f"'{key}' is not a block mapping")
    return found[0], child_indent


def _budget(deadline, what, timeout):
    """Request timeout for the next call against `deadline`, or TimeoutError if it is spent."""
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError(f"{what} after {timeout}s: the time budget is spent")
    return request_timeout(remaining)


def _poll(what, probe, deadline, timeout, interval):
    """Call probe(request_timeout) until it returns (True, ...), before `deadline`.

    probe returns (done, description_of_state); it raises to fail at once and maps the
    transient failures it tolerates to (False, ...) itself. The deadline is established by
    the caller at method entry, so any setup calls it made count against the same budget.
    The deadline is an ATTEMPT and ACCEPTANCE deadline, not a hard wall-clock limit: no
    attempt starts once it has passed, each attempt's request timeout is capped to the
    remaining budget, and a success that completes after it is rejected. A `requests`
    timeout bounds connect and read INACTIVITY only, so a response that keeps trickling
    bytes can run past the deadline indefinitely; once it completes, a late success is
    still rejected. Returns the attempt count.
    """
    last = "no attempt yet"
    attempt = 0
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError(f"{what} after {timeout}s ({attempt} attempts); last: {last}")
        attempt += 1
        done, last = probe(request_timeout(remaining))
        if done:
            if time.monotonic() > deadline:
                raise TimeoutError(f"{what} after {timeout}s: the success arrived past the deadline")
            return attempt
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError(f"{what} after {timeout}s ({attempt} attempts); last: {last}")
        ColorLogger.info(f"{what} yet ({last}), checking again in {interval}s (attempt {attempt})")
        time.sleep(min(interval, remaining))


class SpringBootApi:
    """Idempotent wrappers over the SB capability's public DP API."""

    BUILD_TIMEOUT = 300   # synchronous build, ~55 s measured for the 96 MB test jar
    DEPLOY_TIMEOUT = 120  # synchronous helm install, ~4 s measured
    ENDPOINT_TIMEOUT = 120

    def __init__(self, client, http_get=None):
        """
        Args:
            client: ConsoleApiClient whose base_url is `https://<sb-fqdn>/tibco/sb/<dpId>/public`.
            http_get: requests.get-compatible callable used by ping() (injectable for tests).
        """
        self.client = client
        self.http_get = http_get or requests.get

    def _call(self, method, path, **kwargs):
        return redacted_call(self.client, method, path, **kwargs)

    # ------------------------------------------------------------------
    # Readiness
    # ------------------------------------------------------------------

    def wait_ready(self, timeout=300, interval=10):
        """Poll GET /v1/dp/apps until it answers with an app list.

        The capability is green a few seconds before its API answers; a failed request in
        that window means "not yet" and only the timeout fails. A 200 that is not an app
        list (e.g. a login page after a redirect) is not transient and raises at once.
        """
        def probe(req_timeout):
            try:
                apps = self._call("GET", "/v1/dp/apps", timeout=req_timeout)
            except TRANSIENT_ERRORS as e:
                return False, str(e)
            if not isinstance(apps, list):
                raise RuntimeError(f"GET /v1/dp/apps answered with {type(apps).__name__}, "
                                   f"expected an app list")
            return True, "ready"

        _poll("Spring Boot capability API not ready", probe, time.monotonic() + timeout, timeout, interval)
        ColorLogger.success("Spring Boot capability API is ready")

    # ------------------------------------------------------------------
    # Buildpack / build / app
    # ------------------------------------------------------------------

    def _provisioned_buildpacks(self):
        resp = self._call("GET", "/v1/dp/sbversions")
        catalog = resp.get("buildtypeCatalog") if isinstance(resp, dict) else None
        if catalog is None and isinstance(resp, dict) and not resp.get("totalBuildtypes"):
            catalog = []  # a fresh capability answers {"totalBuildtypes": 0} with no catalog key
        if not isinstance(catalog, list):
            raise RuntimeError("GET /v1/dp/sbversions returned an unexpected shape")
        return catalog

    @staticmethod
    def _tags_of(entry):
        tag = entry.get("buildtypeTag") if isinstance(entry, dict) else None
        images = entry.get("baseImages") if isinstance(entry, dict) else None
        image_tag = images[0].get("imageTag") if isinstance(images, list) and images and isinstance(images[0], dict) else None
        if not tag or not image_tag:
            raise RuntimeError(f"Buildpack catalog entry has no buildtypeTag/baseImages[0].imageTag (tag={tag})")
        return tag, image_tag

    def ensure_buildpack(self):
        """Make sure a buildpack is provisioned; return `(buildtypeTag, baseImageTag)`.

        Reuses the first provisioned buildpack; otherwise provisions the first version the
        CP offers. The base image is the catalog's first one (the UI default is unverified;
        both measured images build fine).
        """
        catalog = self._provisioned_buildpacks()
        if catalog:
            tag, image_tag = self._tags_of(catalog[0])
            ColorLogger.success(f"Spring Boot buildpack '{tag}' already provisioned (base image '{image_tag}')")
            return tag, image_tag

        offered = self._call("GET", "/v1/cp/sbversions")
        version = offered[0].get("version") if isinstance(offered, list) and offered and isinstance(offered[0], dict) else None
        if not version:
            raise RuntimeError("GET /v1/cp/sbversions offered no buildpack version")
        ColorLogger.info(f"Provisioning Spring Boot buildpack '{version}'...")
        self._call("POST", f"/v1/dp/sbversions/{version}")

        for entry in self._provisioned_buildpacks():
            if isinstance(entry, dict) and entry.get("buildtypeTag") == version:
                tag, image_tag = self._tags_of(entry)
                ColorLogger.success(f"Spring Boot buildpack '{tag}' provisioned (base image '{image_tag}')")
                return tag, image_tag
        raise RuntimeError(f"Buildpack '{version}' was provisioned but is not listed by GET /v1/dp/sbversions")

    def ensure_build(self, name, jar, base_version, base_image_tag):
        """Reuse the build called `name`, or create it from the jar; return its buildId.

        `jar` is a path, or a zero-argument callable returning one. A callable is only
        called when a build has to be created, so a re-run whose build already exists never
        needs the jar (no GitHub release download in a fresh container). The name is
        automation-owned, so an existing build is reused as-is (no content check).
        """
        resp = self._call("GET", "/v1/dp/builds")
        builds = resp.get("buildInfo") if isinstance(resp, dict) else resp
        if builds is None and isinstance(resp, dict) and not resp.get("totalBuilds"):
            builds = []
        if not isinstance(builds, list):
            raise RuntimeError("GET /v1/dp/builds returned an unexpected shape")
        for build in builds:
            if isinstance(build, dict) and build.get("name") == name and build.get("buildId"):
                ColorLogger.success(f"Spring Boot build '{name}' already exists, reusing buildId {build['buildId']}")
                return build["buildId"]

        jar_path = jar() if callable(jar) else jar
        ColorLogger.info(f"Creating Spring Boot build '{name}' (buildpack {base_version}, "
                         f"base image {base_image_tag}); this is synchronous and takes about a minute...")
        with open(jar_path, "rb") as jar_file:
            files = {
                "request": (None, json.dumps({"buildName": name}), "application/json"),
                "jar": (jar_path.replace("\\", "/").rsplit("/", 1)[-1], jar_file, "application/java-archive"),
            }
            result = self._call("POST", "/v1/dp/builds",
                                params={"baseversion": base_version, "baseimagetag": base_image_tag},
                                files=files, timeout=self.BUILD_TIMEOUT)
        build_id = result.get("buildId") if isinstance(result, dict) else None
        if not build_id:
            raise RuntimeError("POST /v1/dp/builds succeeded but returned no buildId")
        ColorLogger.success(f"Spring Boot build '{name}' created, buildId {build_id}")
        return build_id

    @staticmethod
    def set_fullname_override(values_yaml, app_name):
        """Return values.yaml with only the top-level `fullnameOverride` set to `app_name`.

        A line edit, not a YAML round-trip: re-serialising would reformat the whole document
        (and the values carry app secrets that must reach the server byte-for-byte).
        """
        line = f"fullnameOverride: {app_name}"
        updated, count = re.subn(r"(?m)^fullnameOverride:.*$", line, values_yaml)
        if count:
            return updated
        return values_yaml.rstrip("\n") + "\n" + line + "\n"

    @staticmethod
    def set_app_tags(values_yaml, tag=CLI_APP_TAG):
        """Return values.yaml with only `appConfig.tags` set to `tag` (a single string).

        The SB chart keeps tags as ONE string under the top-level `appConfig` mapping
        (`tags: ""` in a fresh build's values), stored on the Deployment annotation
        `platform.tibco.com/tags`. Like set_fullname_override this is a one-line edit, so
        every other byte — including the app secrets in the values — reaches the server
        unchanged; PyYAML is only used to check the document before and after.

        Raises (fixed messages, no YAML text) instead of skipping or inventing structure
        when the values are not YAML, `appConfig` is not a block mapping, or it has no
        single-line scalar `tags` key. Adding a missing key is deliberately not attempted:
        the chart always ships it, so its absence means a values layout this code has not
        seen, and guessing where it goes could deploy something else.
        """
        if not _PLAIN_YAML_SCALAR.fullmatch(tag):
            raise ValueError(f"tag {tag!r} is not a plain YAML scalar")
        before = _safe_load_values(values_yaml)
        app_config = before.get("appConfig") if isinstance(before, dict) else None
        if not isinstance(app_config, dict):
            raise RuntimeError("deploy values have no top-level 'appConfig' mapping; cannot set the app tags")
        if "tags" not in app_config:
            raise RuntimeError("deploy values have no 'appConfig.tags' key; cannot set the app tags")
        if app_config["tags"] is not None and not isinstance(app_config["tags"], str):
            raise RuntimeError(f"deploy values 'appConfig.tags' is a {type(app_config['tags']).__name__}, "
                               f"expected a string; cannot set the app tags")

        lines = values_yaml.splitlines(keepends=True)
        start = next((i for i, line in enumerate(lines)
                      if re.match(r"""^["']?appConfig["']?:[ \t]*(#.*)?$""", line.rstrip("\r\n"))), None)
        if start is None:
            raise RuntimeError("deploy values 'appConfig' is not a block mapping; cannot set the app tags")
        child_indent = None
        target = None
        for i in range(start + 1, len(lines)):
            text = lines[i].rstrip("\r\n")
            if not text.strip() or text.lstrip().startswith("#"):
                continue
            indent = len(text) - len(text.lstrip(" "))
            if indent == 0:
                break  # next top-level key: end of the appConfig block
            if child_indent is None:
                child_indent = indent
            if indent == child_indent and re.match(r"""^["']?tags["']?:""", text[indent:]):
                if target is not None:
                    raise RuntimeError("deploy values 'appConfig' has more than one 'tags' line")
                target = i
        if target is None:
            raise RuntimeError("deploy values 'appConfig.tags' is not a line of the appConfig block; "
                               "cannot set the app tags")
        eol = lines[target][len(lines[target].rstrip("\r\n")):]
        lines[target] = " " * child_indent + f"tags: {tag}" + eol
        updated = "".join(lines)

        # The edit must have changed exactly appConfig.tags and nothing else.
        after = _safe_load_values(updated)
        if not (isinstance(after, dict) and isinstance(after.get("appConfig"), dict)
                and after["appConfig"].get("tags") == tag):
            raise RuntimeError("setting 'appConfig.tags' did not produce the expected value")
        after["appConfig"]["tags"] = app_config["tags"]
        if after != before:
            raise RuntimeError("setting 'appConfig.tags' changed more than that key; not deploying it")
        return updated

    @staticmethod
    def set_app_init_memory_limit(values_yaml, limit=APP_INIT_MEMORY_LIMIT):
        """Raise `appInit.resources.limits.memory` to `limit`; return (values, AppInitMemoryEdit).

        A one-line edit like set_app_tags (indentation, quoting, trailing comment and line
        ending kept), and only ever a raise: a current value that parses as a memory quantity
        and is already >= `limit` is kept. Unlike set_app_tags this never raises on the
        values: the bump is a safety margin, not essential, so a missing key, a layout this
        walk does not edit (flow style, anchors/aliases, duplicate keys, ...), an unparseable
        value, or an edit that does not verify all return the values UNCHANGED with status
        "skipped" and a fixed reason (no YAML text) for the caller to log as a warning.
        """
        target = parse_memory_quantity(limit)
        if target is None or not _PLAIN_YAML_SCALAR.fullmatch(limit):
            raise ValueError(f"app-init memory limit {limit!r} is not a plain memory quantity")
        try:
            return SpringBootApi._edit_app_init_memory(values_yaml, limit, target)
        except _SkipEdit as e:
            return values_yaml, AppInitMemoryEdit("skipped", reason=e.args[0])

    @staticmethod
    def _edit_app_init_memory(values_yaml, limit, target):
        def memory_of(doc):
            node = doc
            for key in ("appInit", "resources", "limits"):
                node = node.get(key) if isinstance(node, dict) else None
            return node.get("memory") if isinstance(node, dict) and "memory" in node else _MISSING

        try:
            before = _safe_load_values(values_yaml)
        except RuntimeError as e:
            raise _SkipEdit(str(e)) from None
        if memory_of(before) is _MISSING:
            raise _SkipEdit("deploy values have no 'appInit.resources.limits.memory'")
        # An alias makes two keys share one mapping: the edit would change both, and the
        # verify step below (which restores the old value in place) could not see it.
        if any(isinstance(event, yaml.AliasEvent) for event in yaml.parse(values_yaml, Loader=yaml.SafeLoader)):
            raise _SkipEdit("deploy values use YAML aliases")

        lines = values_yaml.splitlines(keepends=True)
        tops = [i for i, line in enumerate(lines) if re.match(r"""["']?appInit["']?:""", line)]
        if len(tops) != 1:
            raise _SkipEdit("deploy values do not have exactly one top-level 'appInit' line")
        if not re.fullmatch(_BLOCK_HEADER.format(key="appInit"), lines[tops[0]].rstrip("\r\n")):
            raise _SkipEdit("'appInit' is not a block mapping")
        resources, indent = _child_line(lines, tops[0], 0, "resources", header=True)
        limits, indent = _child_line(lines, resources, indent, "limits", header=True)
        target_line, indent = _child_line(lines, limits, indent, "memory", header=False)

        text = lines[target_line].rstrip("\r\n")
        eol = lines[target_line][len(text):]
        match = _MEMORY_LINE.fullmatch(text[indent:])
        current = parse_memory_quantity(match.group("value")) if match else None
        if current is None:
            raise _SkipEdit("'appInit.resources.limits.memory' is not a recognised memory quantity")
        current_text = match.group("value")
        if current >= target:
            return values_yaml, AppInitMemoryEdit("kept", current=current_text)

        lines[target_line] = (text[:indent] + match.group(1) + match.group("q") + limit + match.group("q")
                              + (match.group("comment") or "") + eol)
        updated = "".join(lines)

        # The edit must have changed exactly appInit.resources.limits.memory and nothing else.
        try:
            after = _safe_load_values(updated)
        except RuntimeError:
            raise _SkipEdit("the edited values are not valid YAML") from None
        if memory_of(after) != limit:
            raise _SkipEdit("the edit did not produce the expected value")
        after["appInit"]["resources"]["limits"]["memory"] = memory_of(before)
        if after != before:
            raise _SkipEdit("the edit changed more than that key")
        return updated, AppInitMemoryEdit("raised", current=current_text)

    def _confirm_release_deployed(self, app_id, namespace):
        status = self._call("GET", f"/v2/dp/apps/{app_id}/release/status", params={"namespace": namespace})
        release_status = status.get("releaseStatus") if isinstance(status, dict) else None
        if release_status != "deployed":
            raise RuntimeError(f"Spring Boot app '{app_id}' release status is '{release_status}', expected 'deployed'")

    def ensure_app(self, build_id, app_name, namespace):
        """Reuse the app called `app_name` in `namespace`, or deploy it from `build_id`.

        Either way the helm release must read back as `deployed`. Returns the appId.
        """
        apps = self._call("GET", "/v1/dp/apps")
        if not isinstance(apps, list):
            raise RuntimeError("GET /v1/dp/apps returned an unexpected shape")
        for app in apps:
            if (isinstance(app, dict) and app.get("appName") == app_name and app.get("appId")
                    and app.get("namespace") in (None, "", namespace)):
                ColorLogger.success(f"Spring Boot app '{app_name}' already exists, reusing appId {app['appId']}")
                # Not re-tagged: the only tag API (PUT /v1/dp/apps/{id}) restarts the pods on
                # every call and bypasses helm. Only apps this path creates get CLI_APP_TAG.
                ColorLogger.info(f"Existing Spring Boot app '{app_name}' keeps its current tags "
                                 f"and app-init memory limit")
                self._confirm_release_deployed(app["appId"], namespace)
                return app["appId"]

        # The values endpoint produces application/yaml; the session's JSON Accept header
        # is not something it advertises.
        values = self._call("GET", f"/v2/dp/builds/{build_id}/values",
                            headers={"Accept": "application/yaml, */*"})
        if not isinstance(values, str) or not values.strip():
            raise RuntimeError(f"GET /v2/dp/builds/{build_id}/values returned no YAML document")
        values = self.set_fullname_override(values, app_name)
        values = self.set_app_tags(values, CLI_APP_TAG)
        values, memory = self.set_app_init_memory_limit(values, APP_INIT_MEMORY_LIMIT)
        if memory.status == "raised":
            ColorLogger.info(f"[SB] app-init memory limit {memory.current} -> {APP_INIT_MEMORY_LIMIT}")
        elif memory.status == "kept":
            ColorLogger.info(f"[SB] app-init memory limit {memory.current} is already >= "
                             f"{APP_INIT_MEMORY_LIMIT}, left unchanged")
        else:
            ColorLogger.warning(f"[SB] app-init memory limit left unchanged ({memory.reason}); "
                                f"the init container may be OOMKilled")

        ColorLogger.info(f"Deploying Spring Boot app '{app_name}' to namespace '{namespace}'...")
        result = self._call("POST", "/v2/dp/deploy/release",
                            params={"eula": "true", "namespace": namespace, "buildId": build_id},
                            files={"values.yaml": ("values.yaml", values.encode("utf-8"), "application/octet-stream")},
                            timeout=self.DEPLOY_TIMEOUT)
        app_id = result.get("appId") if isinstance(result, dict) else None
        if not app_id:
            raise RuntimeError("POST /v2/dp/deploy/release succeeded but returned no appId")
        self._confirm_release_deployed(app_id, namespace)
        ColorLogger.success(f"Spring Boot app '{app_name}' deployed, appId {app_id}")
        return app_id

    def delete_app(self, app_name, timeout=120, interval=5):
        """Delete the app called `app_name` (DELETE /v1/dp/apps/{appId}) and wait until the
        app list no longer has it. Returns the deleted appId, or None when no app has that
        name (nothing to delete, as GUI Automation's Delete App). Raises when the name
        matches more than one app (they differ by namespace) or the app is still listed
        after `timeout`.
        """
        deadline = time.monotonic() + timeout
        apps = self._call("GET", "/v1/dp/apps")
        if not isinstance(apps, list):
            raise RuntimeError("GET /v1/dp/apps returned an unexpected shape")
        matches = [app for app in apps
                   if isinstance(app, dict) and app.get("appName") == app_name and app.get("appId")]
        if not matches:
            ColorLogger.warning(f"Spring Boot app '{app_name}' does not exist, nothing to delete")
            return None
        if len(matches) > 1:
            namespaces = ", ".join(sorted(str(app.get("namespace")) for app in matches))
            raise RuntimeError(f"{len(matches)} Spring Boot apps are called '{app_name}' "
                               f"(namespaces: {namespaces}); not deleting any of them")
        app_id = matches[0]["appId"]
        ColorLogger.info(f"Deleting Spring Boot app '{app_name}' (appId {app_id})...")
        self._call("DELETE", f"/v1/dp/apps/{app_id}")

        def probe(req_timeout):
            try:
                listed = self._call("GET", "/v1/dp/apps", timeout=req_timeout)
            except TRANSIENT_ERRORS as e:
                return False, str(e)
            if not isinstance(listed, list):
                raise RuntimeError("GET /v1/dp/apps returned an unexpected shape")
            gone = not any(isinstance(app, dict) and app.get("appId") == app_id for app in listed)
            return gone, "gone" if gone else "still listed"

        _poll(f"Spring Boot app '{app_name}' not deleted", probe, deadline, timeout, interval)
        ColorLogger.success(f"Deleted Spring Boot app '{app_name}' (appId {app_id})")
        return app_id

    # ------------------------------------------------------------------
    # Public endpoint
    # ------------------------------------------------------------------

    def _endpoints(self, app_id, namespace):
        resp = self._call("GET", f"/v1/dp/apps/{app_id}/endpoints", params={"namespace": namespace})
        if not isinstance(resp, dict):
            raise RuntimeError(f"GET /v1/dp/apps/{app_id}/endpoints returned an unexpected shape")
        return resp

    @staticmethod
    def _public_url(endpoints):
        for ep in endpoints.get("endpointsInfo") or []:
            if isinstance(ep, dict) and ep.get("publicEndpoint"):
                return ep["publicEndpoint"]
        return None

    @staticmethod
    def service_path(app_id, endpoint_info):
        """servicePath the way the CP UI picks it: an existing pathPrefix, else
        `/tibco/apps/<appId>/<serviceName>` with the swagger-marked service (else the first)."""
        if endpoint_info.get("pathPrefix"):
            return endpoint_info["pathPrefix"]
        services = [s for s in endpoint_info.get("serviceInfo") or [] if isinstance(s, dict)]
        chosen = next((s for s in services if s.get("swagger")), services[0] if services else None)
        name = chosen.get("serviceName") if chosen else None
        if not name:
            raise RuntimeError(f"Spring Boot app '{app_id}' endpoint has no serviceName to build a servicePath from")
        return f"/tibco/apps/{app_id}/{name}"

    @staticmethod
    def build_public_body(app_id, endpoints, route):
        """Build the POST endpoints/public body for an ingress or a gateway route resource.

        `resourceInstanceName` makes the CP link the route resource to the app by itself
        (the UI does not send it and needs a separate internal PUT instead).
        """
        mappings = []
        for ep in endpoints.get("endpointsInfo") or []:
            if not isinstance(ep, dict) or not ep.get("targetSvcPort"):
                continue
            mappings.append({
                "port": ep["targetSvcPort"],
                "servicePath": SpringBootApi.service_path(app_id, ep),
                "isPublic": True,
                "isServiceDiscoveryEnabled": True,
            })
        if not mappings:
            raise RuntimeError(f"Spring Boot app '{app_id}' reports no endpoint port to make public")

        if route["kind"] == "gateway":
            body = {
                "resourceInstanceName": route["resource_name"],
                "gatewayControllerName": route["controller_name"],
                "gatewayName": route["gateway_name"],
                "gatewayNamespace": route["gateway_namespace"],
                "gatewayHostName": route["host"],
                "portServicePathMappings": mappings,
                "customAnnotations": [],
            }
            if route.get("section_name"):
                body["gatewaySectionName"] = route["section_name"]
            return body
        return {
            "resourceInstanceName": route["resource_name"],
            "ingressControllerName": route["controller_name"],
            "ingressClassName": route["class_name"],
            "ingressHostName": route["host"],
            "portServicePathMappings": mappings,
            "ingressTLSConfigs": [],
            "customAnnotations": [],
        }

    def make_public(self, app_id, namespace, route):
        """Make the app's endpoint public through `route`; return the public endpoint URL.

        Skipped when `/endpoints` already says public. Otherwise success is decided ONLY by
        reading `/endpoints` back: the POST answers 200 even when it changed nothing.

        Args:
            route: dict with kind ("ingress"|"gateway"), resource_name, controller_name, host,
                   plus class_name (ingress) or gateway_name/gateway_namespace/section_name (gateway).
        """
        endpoints = self._endpoints(app_id, namespace)
        if is_true(endpoints.get("isPublicEndpointenabled")):
            url = self._public_url(endpoints)
            if not url:
                raise RuntimeError(f"Spring Boot app '{app_id}' is public but reports no publicEndpoint")
            ColorLogger.success(f"Spring Boot app '{app_id}' endpoint already public: {url}")
            return url

        body = self.build_public_body(app_id, endpoints, route)
        ColorLogger.info(f"Making Spring Boot app '{app_id}' endpoint public via {route['kind']} "
                         f"resource '{route['resource_name']}'...")
        self._call("POST", f"/v2/dp/apps/{app_id}/endpoints/public", params={"namespace": namespace},
                   json_body=body, timeout=self.ENDPOINT_TIMEOUT)

        after = self._endpoints(app_id, namespace)
        if not is_true(after.get("isPublicEndpointenabled")):
            raise RuntimeError(f"POST endpoints/public for Spring Boot app '{app_id}' returned success but "
                               f"/endpoints reads back isPublicEndpointenabled="
                               f"{after.get('isPublicEndpointenabled')}")
        url = self._public_url(after)
        if not url:
            raise RuntimeError(f"Spring Boot app '{app_id}' is public but reports no publicEndpoint")
        ColorLogger.success(f"Spring Boot app '{app_id}' endpoint is public: {url}")
        return url

    # ------------------------------------------------------------------
    # Run + reachability
    # ------------------------------------------------------------------

    def _instances(self, app_id, namespace, timeout=None):
        resp = self._call("GET", f"/v1/dp/apps/{app_id}/instances", params={"namespace": namespace},
                          timeout=timeout)
        if not isinstance(resp, list):
            raise RuntimeError(f"GET /v1/dp/apps/{app_id}/instances returned an unexpected shape")
        return resp

    @staticmethod
    def _describe_instances(instances):
        return ", ".join(f"{i.get('instanceName')}={i.get('status')}"
                         for i in instances if isinstance(i, dict)) or "no instances"

    def _scale(self, app_id, namespace, count, timeout=None):
        self._call("PUT", f"/v1/dp/apps/{app_id}/scale", params={"count": count, "namespace": namespace},
                   timeout=timeout)

    def desired_replicas(self, app_id, namespace, timeout=None):
        """The release's DESIRED replica count: top-level `replicaCount` of its computed values.

        Read from GET /v2/dp/apps/{appId}/release/values?allValues=true (YAML; verified on
        the lab to carry a top-level replicaCount). Not from release/status: its swagger
        lists a `values` field, but the measured responses (sbprovisioner 1.22.2) do not
        carry it. Raises a sanitized RuntimeError when the count is unusable — never guessed.
        """
        path = f"/v2/dp/apps/{app_id}/release/values"
        values = self._call("GET", path, params={"namespace": namespace, "allValues": "true"},
                            headers={"Accept": "application/yaml, */*"}, timeout=timeout)
        try:
            return parse_replica_count(values)
        except ValueError as e:
            message = str(e)  # fixed text from parse_replica_count, no YAML content
        raise RuntimeError(f"GET {path}: {message}") from None

    @staticmethod
    def _past(deadline, what, timeout):
        """Raise if `deadline` has passed: a read that completed late is not a success."""
        if time.monotonic() > deadline:
            raise TimeoutError(f"{what} after {timeout}s: the last read completed past the deadline")

    def ensure_running(self, app_id, namespace, timeout=300, interval=10):
        """Make the release want replicas, then wait until one instance is Running.

        Symmetric with ensure_stopped, decided on DESIRED replicas: scale to 1 only when the
        release wants 0 (a positive count — e.g. 2 — is kept, never scaled down to 1; every
        PUT scale also adds a helm revision). Done means desired > 0 AND an instance is
        Running. The `timeout` budget starts at entry and covers the initial read and the
        scale; each HTTP call gets the budget left at that moment.
        """
        what = f"Spring Boot app '{app_id}' not Running"
        deadline = time.monotonic() + timeout
        desired = self.desired_replicas(app_id, namespace, timeout=_budget(deadline, what, timeout))
        if desired == 0:
            ColorLogger.info(f"Spring Boot app '{app_id}' wants 0 replicas, scaling to 1...")
            self._scale(app_id, namespace, 1, timeout=_budget(deadline, what, timeout))
        else:
            ColorLogger.info(f"Spring Boot app '{app_id}' already wants {desired} replica(s), not scaling")

        def probe(req_timeout):
            try:
                wanted = self.desired_replicas(app_id, namespace, timeout=req_timeout)
                # Re-budget before the second call; if the first used it up, it is not started.
                instances = self._instances(app_id, namespace, timeout=_budget(deadline, what, timeout))
            except TRANSIENT_ERRORS as e:
                return False, str(e)
            running = any(isinstance(i, dict) and i.get("status") == "Running" for i in instances)
            return (wanted > 0 and running), f"desired={wanted}, {self._describe_instances(instances)}"

        _poll(what, probe, deadline, timeout, interval)
        ColorLogger.success(f"Spring Boot app '{app_id}' is Running")

    def ensure_stopped(self, app_id, namespace, timeout=300, interval=10):
        """Make the release's desired replicas 0 and wait until no instance is left.

        For 'Start app' off: an app a previous run started must not be left running while
        the report says Deployed. Decided on DESIRED replicas, not observed pods — a
        Deployment can have 0 pods for a moment (rollout, reconcile) while still wanting 1.
        Scale is only sent when desired != 0, because every PUT scale adds a helm revision.
        Done means desired == 0 AND /instances empty. The `timeout` budget starts at entry;
        each HTTP call gets the budget left at that moment, and an already-stopped result
        read past the deadline is a timeout, not a success.
        """
        what = f"Spring Boot app '{app_id}' not stopped"
        deadline = time.monotonic() + timeout
        desired = self.desired_replicas(app_id, namespace, timeout=_budget(deadline, what, timeout))
        instances = self._instances(app_id, namespace, timeout=_budget(deadline, what, timeout))
        if desired == 0 and not instances:
            self._past(deadline, what, timeout)
            ColorLogger.info(f"Spring Boot app '{app_id}' wants 0 replicas and has no instances, nothing to stop")
            return
        if desired != 0:
            ColorLogger.info(f"Spring Boot app '{app_id}' wants {desired} replica(s) "
                             f"({self._describe_instances(instances)}), scaling to 0...")
            self._scale(app_id, namespace, 0, timeout=_budget(deadline, what, timeout))
        else:
            ColorLogger.info(f"Spring Boot app '{app_id}' already wants 0 replicas, waiting for "
                             f"{self._describe_instances(instances)} to go")

        def probe(req_timeout):
            try:
                wanted = self.desired_replicas(app_id, namespace, timeout=req_timeout)
                # Re-budget before the second call; if the first used it up, it is not started.
                left = self._instances(app_id, namespace, timeout=_budget(deadline, what, timeout))
            except TRANSIENT_ERRORS as e:
                return False, str(e)
            return (wanted == 0 and not left), f"desired={wanted}, {self._describe_instances(left)}"

        _poll(what, probe, deadline, timeout, interval)
        ColorLogger.success(f"Spring Boot app '{app_id}' is stopped (0 desired, no instances)")

    def ping(self, public_endpoint, timeout=300, interval=10, verify=True):
        """Wait until GET <public_endpoint>/api/public/ping answers 200 {"message": "pong"}.

        A bounded readiness wait, not a retry: pod phase Running is not container Ready
        (Spring Boot with the OTEL java agent takes a while longer), and until it is Ready
        the route answers 503. So 404/502/503/504 and connection/read timeouts mean "not
        ready yet" and are polled every `interval` seconds up to `timeout`. Any other status
        (401, 500...) or a 200 that is not pong is a real failure and raises at once.

        The app's own endpoint, so no CP bearer token is sent.
        """
        url = public_endpoint.rstrip("/") + PING_PATH

        def probe(req_timeout):
            try:
                r = self.http_get(url, timeout=req_timeout, verify=verify)
            except requests.exceptions.SSLError as e:
                # A certificate failure will not heal by waiting (SSLError is a ConnectionError).
                raise RuntimeError(f"GET {url} failed TLS verification: {type(e).__name__}") from None
            except (requests.ConnectionError, requests.Timeout) as e:
                return False, type(e).__name__
            if r.status_code == 200:
                try:
                    data = r.json()
                except ValueError:
                    data = None
                message = data.get("message") if isinstance(data, dict) else None
                if message != "pong":
                    raise RuntimeError(f"GET {url} -> HTTP 200 but message={message!r}, expected 'pong'")
                return True, "pong"
            if r.status_code not in PING_NOT_READY_STATUSES:
                raise RuntimeError(f"GET {url} -> HTTP {r.status_code}, which is not a not-ready status; "
                                   f"failing without waiting")
            return False, f"HTTP {r.status_code}"

        attempts = _poll(f"GET {url} did not answer 200 pong", probe, time.monotonic() + timeout,
                         timeout, interval)
        ColorLogger.success(f"Spring Boot app endpoint reachable: GET {url} -> 200 pong (attempt {attempts})")
        return True
