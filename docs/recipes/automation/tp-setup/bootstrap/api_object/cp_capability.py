#
# Copyright 2025 Cloud Software Group, Inc.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0

"""Capability provisioning through the public CP API (`/cp/api/v1/data-planes/{dp}/capabilities/*`).

A transitional REST path for capabilities tibcop cannot provision yet (SB; AS will reuse
it — PCP-25476). It deliberately lives in its own module rather than in `CpRestApi`, so it
can be deleted once tibcop grows `--capability SB|AS`.

The class only exposes the primitives; idempotency and recovery are composed by the caller
(find -> reuse, else provision; on an uncertain POST failure, find once more). It never
re-sends a POST and never deletes-and-reprovisions on its own: a retry here would hide a
platform failure that the pipeline re-run is the right place to retry.

Every HTTP failure is re-raised as `RedactedApiError` (method, path, status, short summary)
BEFORE anything logs it. Some CP responses carry a plaintext DP `secrets.iat`, and
`ConsoleApiError` embeds the raw response body in both its message and `.body`.
"""

import json
import time

import requests

from api_object.client import ConsoleApiError
from utils.color_logger import ColorLogger

# Error-body keys that are safe to echo: CP uses errorCode/errorMsg, the SB capability
# API uses errCode/errMsg. Everything else in an error body (errDetail, contextAttributes,
# recipes...) is dropped, because it is free-form and not ours to vet.
_SAFE_ERROR_KEYS = ("errorCode", "errorMsg", "errCode", "errMsg")
_SUMMARY_FIELD_MAX = 160
_NAME_FIELD_MAX = 80
# Per-request timeout inside a polling loop: the client default, capped to what is left of
# the loop's budget.
REQUEST_TIMEOUT_DEFAULT = 30


class RedactedApiError(RuntimeError):
    """An HTTP failure reduced to method, path, status code and a short summary.

    `status` is None when no HTTP response was received (timeout, connection error), which
    is exactly the case where the caller cannot know whether the server acted on a POST.
    """

    def __init__(self, method, path, status=None, summary=""):
        self.method = method
        self.path = path
        self.status = status
        self.summary = summary
        status_text = f"HTTP {status}" if status is not None else "no response"
        super().__init__(f"{method} {path} -> {status_text}" + (f": {summary}" if summary else ""))

    @property
    def is_client_error(self):
        """A definite rejection (4xx): the request was understood and refused."""
        return self.status is not None and 400 <= self.status < 500

    @property
    def is_uncertain(self):
        """Timeout, connection error or 5xx: the server may or may not have acted."""
        return self.status is None or self.status >= 500


# What a polling loop may treat as "not ready yet": a failed HTTP exchange. Anything else
# (a KeyError, a shape RuntimeError from parsing) is a deterministic bug and must surface at
# once instead of burning the whole timeout.
TRANSIENT_ERRORS = (RedactedApiError, requests.RequestException)


def summarize_error_body(body):
    """Return a short, safe summary of an HTTP error body: whitelisted code/message keys only."""
    if not body:
        return "empty error body"
    try:
        data = json.loads(body)
    except (TypeError, ValueError):
        return "non-JSON error body"
    if not isinstance(data, dict):
        return "unexpected error body"
    parts = []
    for key in _SAFE_ERROR_KEYS:
        value = data.get(key)
        if isinstance(value, (str, int)) and str(value).strip():
            parts.append(f"{key}={str(value)[:_SUMMARY_FIELD_MAX]}")
    return ", ".join(parts) or "no error code in body"


def _describe(path, params):
    if not params:
        return path
    return path + "?" + "&".join(f"{k}={v}" for k, v in params.items())


def request_timeout(remaining, default=REQUEST_TIMEOUT_DEFAULT):
    """Per-request timeout for an attempt with `remaining` (> 0) seconds of budget left.

    Capped to the remaining budget with no floor — callers time out instead of starting an
    attempt once remaining <= 0. This bounds when an attempt may START, not when it ends: a
    `requests` timeout limits connect and read INACTIVITY only, so a response that keeps
    trickling bytes can overrun the deadline indefinitely. Callers therefore treat their
    deadline as an attempt/acceptance deadline and reject a success that completes late.
    """
    return min(default, remaining)


def _redact(exc, method, where):
    """Map a ConsoleApiError / requests exception to a RedactedApiError (no body, no text)."""
    if isinstance(exc, ConsoleApiError):
        return RedactedApiError(method, where, exc.status, summarize_error_body(exc.body))
    if isinstance(exc, requests.Timeout):
        return RedactedApiError(method, where, None, "timed out")
    if isinstance(exc, requests.ConnectionError):
        return RedactedApiError(method, where, None, "connection error")
    return RedactedApiError(method, where, None, type(exc).__name__)


def redacted_call(client, method, path, params=None, json_body=None, files=None,
                  timeout=None, headers=None):
    """Send one request through a ConsoleApiClient and redact any failure.

    Body-less POST/PUT calls (scale, buildpack provisioning) and the YAML values GET go
    through `client._request` rather than the JSON helpers, which always send a body and
    the session's JSON Accept header.
    """
    try:
        if files is not None:
            return client.post_multipart(path, files, params=params, timeout=timeout)
        kwargs = {}
        if params:
            kwargs["params"] = params
        if json_body is not None:
            kwargs["data"] = json.dumps(json_body)
        if headers:
            kwargs["headers"] = headers
        return client._request(method, path, timeout=timeout, **kwargs)
    except (ConsoleApiError, requests.RequestException) as e:
        error = _redact(e, method, _describe(path, params))
    # Raised OUTSIDE the except block, so the original exception (which carries the raw
    # response body) is not even kept as __context__ — not merely hidden by `from None`.
    # traceback.print_exc() in the orchestrator workers would otherwise print it.
    raise error from None


def _describe_release(release):
    """A failed releasesStatus entry, from controlled fields only.

    Name and status are echoed only when they are plain strings (truncated); `error` is
    never echoed — helm errors are free-form text — only whether one was reported. A
    non-dict entry is described by its type name, never stringified.
    """
    if not isinstance(release, dict):
        return f"<{type(release).__name__} entry>"

    def text(key):
        value = release.get(key)
        if value is None:
            return None
        return value[:_NAME_FIELD_MAX] if isinstance(value, str) else f"<{type(value).__name__}>"

    name = text("name") or text("releaseName") or "<unnamed>"
    error = release.get("error")
    if not error:
        error_note = "no error reported"
    elif isinstance(error, str):
        error_note = f"error reported ({len(error)} chars)"
    else:
        error_note = f"error reported (<{type(error).__name__}>)"
    return f"{name}: status={text('status')}, {error_note}"


class CpCapabilityApi:
    """Find, provision, wait for and delete capability instances via the public CP API."""

    PROVISION_TIMEOUT = 120  # the POST is synchronous (8.7 s measured for SB)

    def __init__(self, client):
        """
        Args:
            client: ConsoleApiClient bound to the CP host (same host as list_dataplanes).
        """
        self.client = client

    def _instances_path(self, dp_id):
        return f"/cp/api/v1/data-planes/{dp_id}/capabilities/instances"

    def resolve_dataplane_id(self, dp_name):
        """Return the id of the data plane named `dp_name`.

        Same lookup as ConsoleApiClient.resolve_dataplane_id, but through the redaction
        boundary: an HTTP/transport failure is a RedactedApiError (chain suppressed), an
        unknown name or an unexpected shape a plain RuntimeError with no response text.
        """
        path = "/cp/api/v1/data-planes"
        resp = redacted_call(self.client, "GET", path)
        items = resp.get("response") if isinstance(resp, dict) else None
        if not isinstance(items, list):
            raise RuntimeError(f"GET {path} returned an unexpected shape")
        for dp in items:
            if isinstance(dp, dict) and dp.get("name") == dp_name and dp.get("id"):
                return dp["id"]
        raise RuntimeError(f"DataPlane '{dp_name}' not found")

    def find_instance(self, dp_id, capability_id):
        """Return the id of the DP's `capability_id` instance, or None when there is none.

        None only ever means "the CP says there is none": a failed GET or an unexpected
        response shape raises, and so does more than one instance of the same type.
        """
        path = self._instances_path(dp_id)
        resp = redacted_call(self.client, "GET", path)
        items = resp.get("response") if isinstance(resp, dict) else None
        if not isinstance(items, list):
            raise RuntimeError(f"GET {path} returned an unexpected shape "
                               f"(keys={sorted(resp) if isinstance(resp, dict) else type(resp).__name__})")
        matches = [i for i in items if isinstance(i, dict) and i.get("capability") == capability_id]
        if not matches:
            return None
        if len(matches) > 1:
            raise RuntimeError(f"DataPlane '{dp_id}' has {len(matches)} {capability_id} instances "
                               f"({[m.get('id') for m in matches]}), expected at most one")
        ci = matches[0].get("id")
        if not ci:
            raise RuntimeError(f"GET {path} listed a {capability_id} instance without an id")
        return ci

    def provision(self, dp_id, capability_id, provision_schema, capability_version=None):
        """POST a provision request and return the new capability instance id.

        The 2xx alone is not trusted: every `releasesStatus` item must be `deployed` with an
        empty `error`. No dedup or recovery here — see the module docstring.
        """
        path = f"/cp/api/v1/data-planes/{dp_id}/capabilities/{capability_id}"
        body = {"provision-schema": provision_schema}
        if capability_version is not None:
            body["capability-version"] = capability_version
        resp = redacted_call(self.client, "POST", path, json_body=body, timeout=self.PROVISION_TIMEOUT)

        response = resp.get("response") if isinstance(resp, dict) else None
        ci = response.get("capabilityInstanceId") if isinstance(response, dict) else None
        if not ci:
            raise RuntimeError(f"POST {path} succeeded but returned no response.capabilityInstanceId")

        releases = response.get("releasesStatus")
        if not isinstance(releases, list):
            raise RuntimeError(f"POST {path} created instance '{ci}' but returned no releasesStatus list")
        failed = [
            r for r in releases
            if not isinstance(r, dict) or r.get("status") != "deployed" or r.get("error")
        ]
        if failed:
            summary = "; ".join(_describe_release(r) for r in failed)
            raise RuntimeError(f"{capability_id} instance '{ci}' was created but not all releases "
                               f"deployed: {summary}")
        return ci

    def wait_green(self, dp_id, ci, timeout=600, interval=10):
        """Poll the instance status until it is "green".

        Only "green" is ready. red/amber/anything else and a failed GET all mean "not yet"
        (a fresh SB instance reports red "Capability Not found running in DP" for ~70 s).
        The only failure is the timeout, reported with the last status seen. A response
        that is not shaped like a status reply is not "not yet" but a bug, and raises at once.

        The deadline is an attempt/acceptance deadline: no attempt starts once it has passed,
        each request's timeout is capped to the remaining budget, and a "green" that completes
        after it is rejected. It is not a hard wall-clock limit — a `requests` timeout bounds
        connect/read inactivity only, so a response that keeps trickling bytes can overrun it
        indefinitely, and is rejected once it completes.
        """
        path = f"{self._instances_path(dp_id)}/{ci}/status"
        deadline = time.monotonic() + timeout
        last = "no status read yet"
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"Capability instance '{ci}' not green after {timeout}s; last: {last}")
            try:
                resp = redacted_call(self.client, "GET", path, timeout=request_timeout(remaining))
            except TRANSIENT_ERRORS as e:  # transient: keep polling until the deadline
                last = f"status read failed: {e}"
            else:
                response = resp.get("response") if isinstance(resp, dict) else None
                if not isinstance(response, dict):
                    raise RuntimeError(f"GET {path} returned no 'response' object")
                status = response.get("status")
                if status == "green":
                    if time.monotonic() > deadline:
                        raise TimeoutError(f"Capability instance '{ci}' turned green only after the "
                                           f"{timeout}s deadline")
                    ColorLogger.success(f"Capability instance '{ci}' is green")
                    return
                services = ", ".join(
                    f"{s.get('name')}={s.get('status')}"
                    for s in (response.get("services") or []) if isinstance(s, dict)
                ) or "none"
                last = f"status={status}, services=[{services}]"
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"Capability instance '{ci}' not green after {timeout}s; last: {last}")
            ColorLogger.info(f"Capability instance '{ci}' not green yet ({last}), "
                             f"checking again in {interval}s...")
            time.sleep(min(interval, remaining))

    def delete_instance(self, dp_id, ci, force_remove=False):
        """DELETE a capability instance; raises on non-2xx.

        Only sends the request — the caller polls for cleanup if it needs to. Not used by
        the SB production path (no automatic delete-and-reprovision); for tests and cleanup.
        """
        params = {"forceRemove": "true"} if force_remove else None
        redacted_call(self.client, "DELETE", f"{self._instances_path(dp_id)}/{ci}", params=params)
