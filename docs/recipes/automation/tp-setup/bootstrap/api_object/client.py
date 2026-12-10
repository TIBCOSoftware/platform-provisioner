#
# Copyright 2025 Cloud Software Group, Inc.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0

"""Minimal Bearer-token HTTP client for the CP `/cp/v1/*` Console REST API."""

import json
import requests
import urllib3

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)


class ConsoleApiError(RuntimeError):
    def __init__(self, method, url, status, body):
        super().__init__(f"{method} {url} -> HTTP {status}: {body[:500]}")
        self.status = status
        self.body = body


class ConsoleApiClient:
    def __init__(self, base_url, bearer_token, timeout=30, verify=False):
        self.base_url = base_url.rstrip("/")
        self.session = requests.Session()
        self.session.headers.update({
            "Authorization": f"Bearer {bearer_token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        })
        self.session.verify = verify
        self.timeout = timeout

    def _request(self, method, path, timeout=None, **kwargs):
        url = self.base_url + path
        # Per-call timeout override: most CP calls answer in well under the 30 s
        # default, but capability re-provisioning (`/cp/v1/switch`) is synchronous and
        # takes 12-19 s of real work, so it asks for a wider budget rather than making
        # every other call wait that long before failing.
        r = self.session.request(method, url, timeout=timeout or self.timeout, **kwargs)
        if r.status_code >= 400:
            raise ConsoleApiError(method, url, r.status_code, r.text)
        if not r.content:
            return None
        try:
            return r.json()
        except ValueError:
            return r.text

    def get(self, path, params=None):
        return self._request("GET", path, params=params)

    def post(self, path, payload):
        return self._request("POST", path, data=json.dumps(payload))

    def put(self, path, payload, timeout=None):
        return self._request("PUT", path, data=json.dumps(payload), timeout=timeout)

    def delete(self, path):
        return self._request("DELETE", path)

    def post_multipart(self, path, files, params=None, timeout=None):
        """POST a multipart/form-data body (`files` in the requests `files=` format).

        The session pins `Content-Type: application/json`, which would make requests send
        the multipart body under a JSON header with no boundary. A None value drops the
        session header for this one request (requests removes None-valued keys when it
        merges headers), so requests writes its own `multipart/form-data; boundary=...`.
        """
        return self._request("POST", path, timeout=timeout, params=params, files=files,
                             headers={"Content-Type": None})

    @staticmethod
    def register_oauth_client(sub_url, iat, client_name, scope="TSC", verify=False, timeout=30):
        """POST {sub_url}/idm/v1/oauth2/clients (TIBCO private, form-urlencoded).

        Returns dict with client_id, client_secret. Raises on non-2xx.
        """
        url = f"{sub_url.rstrip('/')}/idm/v1/oauth2/clients"
        r = requests.post(
            url,
            data={
                "client_name": client_name,
                "scope": scope,
                "token_endpoint_auth_method": "client_secret_basic",
            },
            headers={
                "Authorization": f"Bearer {iat}",
                "Content-Type": "application/x-www-form-urlencoded",
            },
            verify=verify, timeout=timeout,
        )
        if r.status_code >= 400:
            raise ConsoleApiError("POST", url, r.status_code, r.text)
        return r.json()

    @staticmethod
    def exchange_client_credentials(sub_url, client_id, client_secret, scope="TSC", verify=False, timeout=30):
        """POST {sub_url}/idm/v1/oauth2/token (client_credentials, HTTP Basic).

        Returns access_token string. Raises on non-2xx.
        """
        url = f"{sub_url.rstrip('/')}/idm/v1/oauth2/token"
        r = requests.post(
            url,
            data={"grant_type": "client_credentials", "scope": scope},
            auth=(client_id, client_secret),
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            verify=verify, timeout=timeout,
        )
        if r.status_code >= 400:
            raise ConsoleApiError("POST", url, r.status_code, r.text)
        return r.json()["access_token"]

    # ----- OAuth access tokens (CP Settings -> OAuth Access Token) -----
    #
    # The same /cp/v1 endpoints the Settings page calls (tp-cp-web-server
    # cp/web-ui/.../idm.service.ts and ws.service.ts, proxied to IdM by
    # cp/web-server/routes/idm.js). They accept a client_credentials Bearer token of the
    # subscription user (PCP-28572, verified on a CP 1.23 box) and generate a token of that
    # user with the requested lifetime, unlike client_credentials tokens (IdM default 8 h).

    # Seconds per unit, as the Settings page computes maximum_validity
    # (oauth-token.component.ts: a month is 365/12 days).
    OAUTH_TOKEN_UNIT_SECONDS = {"Minutes": 60, "Hours": 3600, "Days": 86400, "Months": 2628000}
    # The Settings page caps a token at 365 days.
    OAUTH_TOKEN_MAX_VALIDITY_SECONDS = 365 * 86400

    _FORM = {"Content-Type": "application/x-www-form-urlencoded"}

    @classmethod
    def oauth_token_validity_seconds(cls, duration, unit):
        """Return maximum_validity in seconds for `duration` `unit` (e.g. 12, "Months").

        Raises ValueError for an unknown unit, a non-positive duration or a lifetime above
        the Settings page's 365-day cap, instead of letting IdM pick something else.
        """
        if unit not in cls.OAUTH_TOKEN_UNIT_SECONDS:
            raise ValueError(f"Unknown OAuth token duration unit '{unit}', "
                             f"expected one of {sorted(cls.OAUTH_TOKEN_UNIT_SECONDS)}")
        seconds = int(duration) * cls.OAUTH_TOKEN_UNIT_SECONDS[unit]
        if seconds <= 0 or seconds > cls.OAUTH_TOKEN_MAX_VALIDITY_SECONDS:
            raise ValueError(f"OAuth token duration {duration} {unit} is outside 1 s .. 365 days")
        return seconds

    def list_oauth_tokens(self):
        """GET /cp/v1/oauth2/tokens: the user's tokens (dicts with name, expirationTime, ...)."""
        return self.get("/cp/v1/oauth2/tokens") or []

    def revoke_oauth_token(self, name):
        """POST /cp/v1/oauth2/tokens/revoke (form name=<name>), as the Settings page does."""
        return self._request("POST", "/cp/v1/oauth2/tokens/revoke", data={"name": name}, headers=self._FORM)

    def generate_oauth_token(self, name, maximum_validity, scope="TSC"):
        """POST /cp/v1/oauth2/tokens/generate and return the new access_token."""
        body = self._request("POST", "/cp/v1/oauth2/tokens/generate",
                             data={"name": name, "scope": scope, "maximum_validity": str(maximum_validity)},
                             headers=self._FORM)
        token = body.get("access_token") if isinstance(body, dict) else None
        if not token:
            keys = list(body.keys()) if isinstance(body, dict) else type(body).__name__
            raise RuntimeError(f"/cp/v1/oauth2/tokens/generate returned no access_token: {keys}")
        return token

    def whoami_subscription_id(self):
        """Return the subscription id (`gsbc`) used as `scopeId` for O11Y POSTs."""
        data = self.get("/cp/v1/whoami")
        sub_id = data.get("gsbc") or data.get("subscriptionId") or data.get("accountId")
        if not sub_id:
            raise RuntimeError(f"/cp/v1/whoami returned no subscription id: keys={list(data.keys())}")
        return sub_id

    def list_dataplanes(self):
        """Return all dataplanes as a list of `{id, name}` dicts.

        Uses the lightweight `/cp/api/v1/data-planes` summary endpoint.
        """
        resp = self.get("/cp/api/v1/data-planes")
        return (resp or {}).get("response") or []

    def resolve_dataplane_id(self, name):
        """Return the dp_id for the dataplane named `name`. Raises if not found."""
        for dp in self.list_dataplanes():
            if dp.get("name") == name:
                return dp["id"]
        raise RuntimeError(f"DataPlane '{name}' not found")

    @classmethod
    def from_auto_token(cls, base_url=None, **kwargs):
        """Build a client using the cluster `auto-token` secret.

        Reads the OAuth access_token stored by `ApiAuth.bootstrap_tenant_token()`
        and uses it as the Bearer credential. `base_url` defaults to the tenant
        CP host derived from ENV (`DP_HOST_PREFIX` + `TP_AUTO_CP_SERVICE_DNS_DOMAIN`).
        """
        from utils.env import ENV
        from utils.helper import Helper
        token = Helper.get_auto_token()
        if not token:
            raise RuntimeError(
                "auto-token secret not found in namespace 'automation'. "
                "Run ApiAuth.bootstrap_tenant_token() or the init-user task first."
            )
        if base_url is None:
            base_url = f"https://{ENV.DP_HOST_PREFIX}.{ENV.TP_AUTO_CP_SERVICE_DNS_DOMAIN}"
        return cls(base_url=base_url, bearer_token=token, **kwargs)
