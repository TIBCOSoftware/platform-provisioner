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
# CLI-based DP deployment orchestrator.
#
# This script mirrors the workflow of page_dp.py but uses the tibcop CLI
# for DP operations instead of GUI (Playwright) automation.
#
# Steps that use GUI (Playwright): NONE. CLI mode is browser-free (PCP-24380).
#   O11Y stopped being one when the Console API learned to link a data plane to the
#   Global resource (PCP-21434, api_object/o11y_console.py); EMS was the last, and
#   tibcop 1.21's --capability EMS retired it. The browser entry points page_dp.py /
#   page_bmdp.py and the case/ scripts still drive both wizards - it is only CLI mode
#   that no longer detours through them.
#   (BMDP domain configs use REST via _run_api_bmdp_config; app-level
#    status verification is deferred — only registration-level "Connected"
#    is recorded, pending ct-auth-token sourcing for the BW5 v1 API)
# Steps that use REST API: OAuth token bootstrap (IAT -> client -> token),
#   O11Y global config + per-DP link, Global + DP activation file upload,
#   BMDP domain/agent/EMS-server registration, app endpoint testing
# Steps that use CLI (tibcop): DP registration, resource creation,
#   capability provisioning (including EMS), app build & deploy, BMDP registration
#
# Usage:
#   export TP_AUTO_USE_CLI=true
#   python -u -m page_cli
#
# Environment variables:
#   TP_AUTO_USE_CLI=true          - Enable CLI mode (required)
#   TP_AUTO_K8S_DP_NAME           - DataPlane name (same as GUI mode)
#   TIBCOP_CLI_CPURL               - CP URL (auto-derived from TP_AUTO_LOGIN_URL if not set)
#   TIBCOP_CLI_OAUTH_TOKEN         - OAuth token (auto-read from k8s secret if not set)

import contextlib
import os
import sys
import threading
import time
import traceback

from api_object import (
    ApiAuth,
    ApiUserPermission,
    BmdpBw5Api,
    BmdpBw6Api,
    BmdpEmsApi,
    ConsoleApiClient,
    ConsoleApiError,
    LicenseApi,
    O11yConsoleApi,
)
from cli_object.facade import TibcopCLI
from cli_object.orchestrator import THREAD_STAGGER_DELAY
from utils.color_logger import ColorLogger
from utils.env import ENV
from utils.helper import Helper
from utils.report import ReportYaml
from utils.util import Util

# No browser imports above, and no _gui_lock. Both existed solely for
# _run_gui_ems_provision, the last browser step in CLI mode, which PCP-24380 replaced
# with tibcop's EMS arm. tests/test_capability_ems_provision.py asserts at SOURCE level
# that this module imports no page object - the property is invisible at runtime until
# the one code path that would need one happens to run, so nothing else would catch a
# regression. `import threading` stays: the DP/BMDP threads are still started here.


def _assert_o11y_recorded(dp_name, report_key, failure_message):
    """Fail unless the o11y wizard recorded `report_key` for `dp_name` (PCP-23553).

    The page-object wizards signal failure with a warning + screenshot and then simply
    return; only a confirmed success writes its report key. So the key is the outcome,
    and "no exception was raised" is not.
    """
    if str(ReportYaml.get_dataplane_info(dp_name, report_key)).lower() == "true":
        return
    raise RuntimeError(f"{failure_message} ({report_key} not recorded)")


def _o11y_console():
    """Console-API client for the Global observability configuration."""
    return O11yConsoleApi(ConsoleApiClient.from_auto_token())


def _run_api_o11y(subject, is_bmdp=False):
    """Configure o11y for `subject` over the Console API. Browser-free.

    Same contract and same report keys as the wizard the browser entry points drive
    (page_dp.py / page_bmdp.py), so the recorded outcome is comparable across modes:
      - Global  -> CREATE the one observability resource set  (writes o11yConfig)
      - any DP  -> LINK that data plane to it                 (writes switchGlobal)

    `is_bmdp` is accepted for signature parity with the UI path and deliberately
    unused: over the API a Control Tower data plane takes the identical contract —
    same endpoint, same body, same semantics — and the only DP-type-dependent value
    in the whole exchange is `dataPlaneId`. Verified on a live BMDP.
    """
    ColorLogger.info("=" * 60)
    ColorLogger.info(f"CLI Mode - Configure o11y for '{subject}' (API)")
    ColorLogger.info("=" * 60)
    try:
        console = _o11y_console()
        if subject == ENV.TP_AUTO_DP_NAME_GLOBAL:
            console.ensure_global_config()
            ReportYaml.set_dataplane(subject)
            ReportYaml.set_dataplane_info(subject, "o11yConfig", True)
        else:
            dp_id = console.client.resolve_dataplane_id(subject)
            if not console.link_to_global(dp_id):
                ColorLogger.error(f"o11y API link did not take effect for '{subject}'")
                return False
            ReportYaml.set_dataplane(subject)
            ReportYaml.set_dataplane_info(subject, "switchGlobal", True)
        ColorLogger.success(f"o11y configured via API for '{subject}'")
        return True
    except Exception as e:
        ColorLogger.error(f"o11y API config failed for '{subject}': {e}")
        traceback.print_exc()
        return False


def _configure_o11y(subject, is_bmdp=False):
    """Configure o11y for one subject over the Console API.

    The contract (PCP-23553) is unchanged: create ONE Global observability resource,
    then switch every data plane — the k8s DP and the BMDP — TO that resource. A
    DP-local resource set is never the right answer.

    Success is decided here, in one place. It used to be spelled out separately at
    three call sites, and every one of PCP-23553's three regressions was a path that
    reported the call instead of the outcome — so the report key is read back, and
    "nothing raised" is not success.
    """
    if not _run_api_o11y(subject, is_bmdp=is_bmdp):
        return False
    report_key = "o11yConfig" if subject == ENV.TP_AUTO_DP_NAME_GLOBAL else "switchGlobal"
    try:
        _assert_o11y_recorded(subject, report_key, f"o11y was not confirmed for '{subject}'")
    except RuntimeError as e:
        ColorLogger.error(str(e))
        return False
    return True


def _run_api_steps():
    """Browser-free replacement for the old GUI bootstrap path.

    Assumes the CP subscription was provisioned via the api-samples flow
    (`userRoles=["*"]`, `generateIAT=true`), so:
      - No UI login needed (Bearer token replaces session cookie).
      - No UI permission grant needed (`*` already grants all roles).

    Steps:
      1. OAuth token: IAT -> client -> token (api-samples steps 8-9).
      2. Global O11Y resources via the Console API (SUBSCRIPTION scope).
      3. Global activation license file via LicenseApi (SUBSCRIPTION scope).
         Activation server URL handled separately in run() via tibcop CLI.
    """
    ColorLogger.info("=" * 60)
    ColorLogger.info("CLI Mode - API bootstrap (no browser)")
    ColorLogger.info("=" * 60)

    # Step 1: OAuth token
    token = _ensure_oauth_token()

    # cp_url is still needed by Step 3 (activation) regardless of the o11y path.
    cp_url = _cp_url()

    # Step 2: Global O11Y resources
    if ENV.TP_AUTO_IS_CONFIG_O11Y:
        # Raise on failure: every data plane later SWITCHES to this resource, so continuing
        # without it guarantees the PCP-23553 failure mode (each data plane falling back to,
        # or being reported as, something that is not the Global resource).
        ColorLogger.info("Step 2: Creating Global O11Y resources")
        if not _configure_o11y(ENV.TP_AUTO_DP_NAME_GLOBAL):
            raise RuntimeError("Global o11y configuration failed; data planes have nothing to switch to")
    else:
        ColorLogger.info("Step 2: TP_AUTO_IS_CONFIG_O11Y=false, skipping Global O11Y (activation upload still runs)")

    # Step 3: Global activation license file (optional)
    license_path = ENV.TP_AUTO_LICENSE_FILE_PATH
    have_license = bool(license_path and os.path.isfile(license_path))
    if have_license and not cp_url:
        # Surface the skip: a configured license file is present but no cp_url was
        # resolved (e.g. o11y went via UI so cp_url was never required) — the upload
        # is skipped rather than silently dropped.
        ColorLogger.warning(f"Step 3: license file {license_path} present but no cp_url resolved; skipping Global activation upload")
    elif have_license:
        ColorLogger.info(f"Step 3: Uploading Global activation file via API: {license_path}")
        result = LicenseApi(cp_url, token).upload_license_file(license_path, dp_id=None)
        if result:
            ReportYaml.set_dataplane_info(ENV.TP_AUTO_DP_NAME_GLOBAL, "activation", "uploaded")
            ColorLogger.success("Step 3: Global activation file uploaded")
        else:
            ColorLogger.warning("Step 3: Global activation file upload failed")
    else:
        _warn_if_license_missing(f"Step 3: license file not found at {license_path}, skipping license file upload")


def _warn_if_license_missing(info_msg):
    """Log a missing license file: a WARNING when an app capability that needs the
    activation entitlement is enabled (its apps may fail with entitlement errors, e.g.
    "does not have entitlement to TIBCO_FLOGO_CCS"), otherwise the plain info message.
    Never fatal: the activation-server path may still supply the entitlement."""
    apps = [n for n, on in (("Flogo", ENV.TP_AUTO_IS_PROVISION_FLOGO),
                            ("BWCE", ENV.TP_AUTO_IS_PROVISION_BWCE)) if on]
    if apps:
        ColorLogger.warning(f"{info_msg}; {'/'.join(apps)} enabled, apps may fail with entitlement errors without an activation file")
    else:
        ColorLogger.info(info_msg)


def _cp_url():
    """Tenant CP URL: TIBCOP_CLI_CPURL, else the subscription URL captured by the bootstrap."""
    return os.environ.get("TIBCOP_CLI_CPURL", "").rstrip("/") or (ApiAuth.get_subscription_url() or "").rstrip("/")


def _ensure_oauth_token():
    """Step 1: return the OAuth token, bootstrapping it when none is usable.

    A token given in TIBCOP_CLI_OAUTH_TOKEN is used as is. A cached auto-token that the
    Control Plane rejects with 401 is replaced (PCP-28572: before, the CLI path stored an 8 h
    client_credentials token, and a box deployed then kept a dead token that this step
    accepted forever).
    """
    env_token = os.environ.get("TIBCOP_CLI_OAUTH_TOKEN")
    token = env_token or Helper.get_auto_token()
    if token and not env_token and _is_cached_token_rejected(token):
        ColorLogger.warning("Step 1: the cached auto-token is rejected by the Control Plane (401), generating a new one")
        token = None
    if not token:
        ColorLogger.info("Step 1: No usable OAuth token cached — bootstrapping via IAT -> client -> token")
        _bootstrap_oauth_token_via_iat()
        token = Helper.get_auto_token()
        if not token:
            raise RuntimeError("Token bootstrap completed but auto-token secret read empty")
    else:
        ColorLogger.success("Step 1: OAuth token already available, skipping bootstrap")
    return token


def _is_cached_token_rejected(token):
    """True only when the Control Plane answers 401 to the cached token (expired or revoked).

    Any other outcome (success, another HTTP error, a transport error) keeps the token: only a
    definitive rejection is a reason to replace it.
    """
    base_url = _cp_url() or f"https://{ENV.DP_HOST_PREFIX}.{ENV.TP_AUTO_CP_SERVICE_DNS_DOMAIN}"
    try:
        ConsoleApiClient(base_url, token).get("/cp/v1/whoami")
    except ConsoleApiError as e:
        return e.status == 401
    except Exception as e:
        ColorLogger.warning(f"Could not check the cached auto-token ({type(e).__name__}: {e}); keeping it")
    return False


def _bootstrap_oauth_token_via_iat():
    """Back-compat wrapper around ApiAuth.bootstrap_tenant_token()."""
    ApiAuth.bootstrap_tenant_token()


def _run_dp_o11y(cli, dp_name):
    """DP-level O11Y configuration after DP is created via CLI.

    O11Y resources: the DP is switched to the Global observability resource over the
    Console API. Activation file: PUT /cp/api/v1/data-planes/{dpId}/license over REST.

    The two are INDEPENDENT and are sequenced, not nested: a failed o11y switch must never
    skip the activation upload (PCP-23558).
    """
    # nullcontext when the orchestrator did not supply a lock (standalone runs), so every
    # report write below goes through ONE code path. ReportYaml is not thread-safe - each
    # setter is a whole-file `yq -i` read-modify-write whose CalledProcessError is
    # swallowed - and with o11y no longer serialised behind _gui_lock the DP and BMDP
    # threads reach these writes concurrently for the first time.
    report_lock = getattr(getattr(cli, "orchestrator", None), "report_lock", None) or contextlib.nullcontext()

    if not ENV.TP_AUTO_IS_CONFIG_O11Y:
        # The activation upload is independent of o11y (PCP-23558): still upload it.
        ColorLogger.info("TP_AUTO_IS_CONFIG_O11Y is false, skipping DP-level O11Y config (activation upload still runs)")
        if not ReportYaml.get_dataplane_info(dp_name, "activation"):
            _run_dp_activation_upload(cli, dp_name, report_lock)
        return

    activation = ReportYaml.get_dataplane_info(dp_name, "activation")
    o11y_done = ReportYaml.get_dataplane_info(dp_name, "o11yResources")
    if str(o11y_done).lower() == "true" and activation:
        ColorLogger.success(f"DP '{dp_name}' O11Y already configured (report: o11yResources={o11y_done}, activation={activation}), skipping")
        return

    try:
        ColorLogger.info("=" * 60)
        ColorLogger.info(f"CLI Mode - DP O11Y switch to Global for '{dp_name}'")
        ColorLogger.info("=" * 60)
        if not _configure_o11y(dp_name):
            raise RuntimeError("o11y config did not confirm the switch to Global")
        # Record o11yResources so the idempotency guard above short-circuits on re-run,
        # regardless of which path (API or UI) configured it.
        with report_lock:
            ReportYaml.set_dataplane_info(dp_name, "o11yResources", True)
    except (Exception, SystemExit) as e:
        # SystemExit is caught EXPLICITLY, same trap as po_bmdp_config.py:124/150.
        # Util.exit_error() deep in a shared navigation helper (goto_dataplane ->
        # refresh_until_success miss) calls sys.exit(1), and SystemExit is a
        # BaseException that sails straight past "except Exception" - it would exit this
        # function without ever reaching the activation upload, which is exactly the
        # PCP-23558 failure mode arriving through a second door. Reachable from the o11y
        # step both on the way in (o11y_config_switch_to_global navigates) and now on the
        # way out (recheck_linked_to_global_config re-navigates). Deliberately NOT
        # BaseException: KeyboardInterrupt must still abort the run.
        #
        # DELIBERATELY non-fatal, unlike the Global path in _run_api_steps (PCP-23553,
        # reviewed decision). A missing Global resource means every data plane has
        # nothing to switch to, so the whole deploy is void; one data plane failing to
        # link is a localised o11y gap on an otherwise working deploy, and the
        # pre-existing behaviour is to keep going. What PCP-23553 fixed here is the
        # lying report: o11yResources is only written on the success path above, so a
        # failed link is no longer recorded as configured and no longer short-circuits
        # the next run. The exit code still does not reflect it - if that should change,
        # append to the caller's `errors` list rather than widening this except.
        #
        # It must NOT `return`: the activation upload below is a separate concern that a
        # localised o11y gap has no business skipping (PCP-23558 - it left the DP with no
        # tp-dp-license-file, so every Flogo app CrashLooped on license validation while
        # the pipeline still reported SUCCESS).
        ColorLogger.error(f"DP-level O11Y resource create failed: {e}")
        traceback.print_exc()

    _run_dp_activation_upload(cli, dp_name, report_lock)


def _run_dp_activation_upload(cli, dp_name, report_lock):
    """Upload the DP activation (license) file via PUT /cp/api/v1/data-planes/{dpId}/license.

    Split out of _run_dp_o11y so it runs whatever the o11y step did (PCP-23558). Without
    the license file the DP never gets the tp-dp-license-file capability and every Flogo
    app fails to start with "does not have entitlement to TIBCO_FLOGO_CCS".
    """
    license_path = ENV.TP_AUTO_LICENSE_FILE_PATH
    if license_path and os.path.isfile(license_path):
        ColorLogger.info("=" * 60)
        ColorLogger.info(f"CLI Mode - DP activation file upload for '{dp_name}' (REST API)")
        ColorLogger.info("=" * 60)
        try:
            # Resolve DP ID for the upload endpoint
            dp_id = cli.dataplane.get_dataplane_id(dp_name)
            if not dp_id:
                ColorLogger.warning(f"Could not resolve DP ID for '{dp_name}', skipping activation file upload")
            else:
                # Build CP URL and token from CLI environment
                cp_url = (getattr(cli.base, "CUSTOM_ENV", {}) or {}).get("TIBCOP_CLI_CPURL") or os.environ.get("TIBCOP_CLI_CPURL", "").rstrip("/")
                token = (getattr(cli.base, "CUSTOM_ENV", {}) or {}).get("TIBCOP_CLI_OAUTH_TOKEN") or os.environ.get("TIBCOP_CLI_OAUTH_TOKEN", "") or Helper.get_auto_token()
                if not (cp_url and token):
                    ColorLogger.warning("CP URL or token missing, skipping activation file upload")
                else:
                    result = LicenseApi(cp_url, token).upload_license_file(license_path, dp_id)
                    if result:
                        if report_lock:
                            with report_lock:
                                ReportYaml.set_dataplane_info(dp_name, "activation", "uploaded")
                        else:
                            ReportYaml.set_dataplane_info(dp_name, "activation", "uploaded")
                        ColorLogger.success(f"DP-level O11Y activation configured for '{dp_name}'")
                    else:
                        ColorLogger.warning(f"License file upload failed for '{dp_name}'")
        except Exception as e:
            ColorLogger.error(f"DP-level O11Y activation upload failed: {e}")
            traceback.print_exc()
    else:
        _warn_if_license_missing(f"license file not found at {license_path}, skipping DP activation file upload")


def _run_cli_ems_provision(cli, dp_name):
    """Provision the EMS capability through the tibcop CLI. Browser-free.

    This was `_run_gui_ems_provision`, the last function in CLI mode that opened a
    browser: it launched Playwright, logged in, drove the EMS fresco wizard and logged
    out again, purely because `tplatform:provision-capability` had no EMS arm. tibcop
    1.21 added one (`--capability EMS` plus the `--ems-*` / `--msg-data-*` / `--log-data-*`
    flags), so the detour is gone and with it the browser, the login round trip, the
    `_gui_lock` that serialized it, and the ~3 minutes of wizard clicking (PCP-24380).

    The GUI wizard is NOT retired - page_dp.py and case/k8s_provision_capability.py still
    drive it, and PCP-24380 fixes the `-dev` name bug that had been hard-failing it. It is
    only CLI mode that no longer detours through it.

    Failure handling is deliberately unchanged in SHAPE, because the reasoning behind it
    survives the rewrite: raising here is what stops a data plane with no EMS from being
    reported as a green run (the silent-green class of PCP-23553 / PCP-23558). The full
    propagation chain, end to end:

      on_ems_needed(dp_name)          orchestrator.py - NO try/except, propagates
      _provision_and_deploy           EMS is its LAST step, so nothing is skipped
      run_dataplane_setup             propagates
      _run_dp_setup                   `except Exception` -> errors.append(e)
      main                            `if errors: sys.exit(1)`

    SystemExit is still caught explicitly even though nothing on this path calls
    Util.exit_error() any more: `except Exception` does not catch it, and re-introducing
    a sys.exit() anywhere below would otherwise kill the DP setup THREAD silently and
    leave `errors` empty - a run that exits 0 with no EMS. Deliberately NOT BaseException:
    KeyboardInterrupt must still abort the run.

    The try covers ONLY the CLI call, which is the one thing that can fail for a reason
    this function does not already know. The None check and the ReportYaml write sit
    outside it: a None return is fully diagnosed (the CLI layer has already logged why),
    so re-wrapping it printed a stack trace that pointed at the `raise` and nothing else,
    and a ReportYaml failure inside the try was reported as "EMS provisioning failed" for
    an EMS that had just provisioned fine. Both raise the same message text as before, so
    log scraping and the propagation chain above are unaffected.
    """
    ColorLogger.info("=" * 60)
    ColorLogger.info(f"CLI Mode - Provision EMS for '{dp_name}' (CLI)")
    ColorLogger.info("=" * 60)

    try:
        result = cli.capability.provision_capability(
            dp_name, "EMS",
            ems_name=ENV.TP_AUTO_EMS_CAPABILITY_SERVER_NAME,
            ems_sizing=ENV.TP_AUTO_EMS_CAPABILITY_SIZING,
        )
    except (Exception, SystemExit) as e:
        ColorLogger.error(f"EMS provisioning failed: {e}")
        traceback.print_exc()
        raise RuntimeError(f"EMS provisioning failed for '{dp_name}': {e}") from e

    # provision_capability returns None on failure and never raises, so the return
    # value IS the outcome - exactly the trap PCP-23553 was about. "ALREADY_PROVISIONED"
    # is a success: the server the run asked for is there.
    if result is None:
        ColorLogger.error("EMS provisioning failed: provision-capability returned no result")
        raise RuntimeError(
            f"EMS provisioning failed for '{dp_name}': provision-capability returned no result")

    ReportYaml.set_capability(dp_name, "ems")
    ColorLogger.success(f"EMS capability provisioned for '{dp_name}'")


def _run_api_bmdp_config(bmdp_name, report_lock):
    """API-based BMDP configuration. Sequential.

    Browser-free except for the o11y step, which switches the BMDP to the Global
    observability resource through the UI (PCP-23553 — the API cannot link a data plane
    to the Global resource, only create a BMDP-local set).

    Writes domain-/server-level ReportYaml entries (`capability` +
    `capability_info` with value "Connected") only when the underlying API
    confirms registration succeeded (HAWKDOMAIN status == "REGISTERED" or
    MSGSERVER successfully created). Does NOT write app-level
    `set_capability_app_info("Status", "Running")` — that requires the BW5
    v1 API (ct-auth-token), which is not yet accessible outside the browser.

    `report_lock` serializes ReportYaml writes against concurrent DP-thread
    writes; reuse `cli.orchestrator.report_lock`.
    """
    ColorLogger.info("=" * 60)
    ColorLogger.info(f"CLI Mode - BMDP API configuration for '{bmdp_name}' (no browser)")
    ColorLogger.info("=" * 60)

    client = ConsoleApiClient.from_auto_token()
    dp_id = client.resolve_dataplane_id(bmdp_name)
    bw5 = BmdpBw5Api(client)
    bw6 = BmdpBw6Api(client)
    ems = BmdpEmsApi(client)

    # ReportYaml capability/info writers require the dataplane entry to exist;
    # set_dataplane is idempotent. Orchestrator flow already calls this before
    # invoking us, but standalone callers may not — be defensive.
    with report_lock:
        ReportYaml.set_dataplane(bmdp_name)

    # Grant the user Product Permission via API (replaces the GUI "Assign
    # Permissions" wizard). Without it the product cards are disabled and the
    # capability/domain config below is rejected. BW5 and BW6 are the products
    # gated behind product permission (see po_bmdp_config.goto_products); EMS
    # server registration is not. Idempotent — a present grant is left as-is.
    perm = ApiUserPermission(client)
    if ENV.TP_AUTO_IS_ENABLE_RVDM or ENV.TP_AUTO_IS_ENABLE_EMSDM:
        perm.grant_product_permission(bmdp_name, "BW5")
    if ENV.TP_AUTO_IS_ENABLE_BW6DM:
        perm.grant_product_permission(bmdp_name, "BW6")

    def _hawkdomain_registered(name):
        d = bw5.find_domain(dp_id, name)
        if not d:
            return False
        meta = d.get("resource_instance_metadata") or {}
        domains = meta.get("domains") or [{}]
        return (domains[0] or {}).get("status") == "REGISTERED"

    # --- BW5 RVDM ---
    if ENV.TP_AUTO_IS_ENABLE_RVDM:
        try:
            bw5.add_rv_domain(
                dp_id, ENV.TP_AUTO_K8S_BMDP_BW5_RVDM,
                ENV.TP_AUTO_K8S_BMDP_BW5_RVDM_RV_SERVICE,
                ENV.TP_AUTO_K8S_BMDP_BW5_RVDM_RV_NETWORK,
                ENV.TP_AUTO_K8S_BMDP_BW5_RVDM_RV_DAEMON,
            )
            if _hawkdomain_registered(ENV.TP_AUTO_K8S_BMDP_BW5_RVDM):
                with report_lock:
                    ReportYaml.set_capability(bmdp_name, "BW5")
                    ReportYaml.set_capability_info(bmdp_name, "BW5",
                        ENV.TP_AUTO_K8S_BMDP_BW5_RVDM, "Connected")
        except Exception as e:
            ColorLogger.error(f"BW5 RVDM registration failed: {e}")
            traceback.print_exc()

    # --- EMS Server + BW5 EMSDM ---
    if ENV.TP_AUTO_IS_ENABLE_EMSDM:
        try:
            ems.register_ems(
                dp_id, ENV.TP_BMDP_IMAGE_TAG_EMS,
                ENV.TP_AUTO_K8S_BMDP_BW5_EMS_SERVER_URL,
                ENV.TP_AUTO_K8S_BMDP_BW5_EMS_MONITOR_URL,
                ENV.TP_AUTO_K8S_BMDP_BW5_EMS_USERNAME,
                ENV.TP_AUTO_K8S_BMDP_BW5_EMS_PASSWORD,
            )
            with report_lock:
                ReportYaml.set_capability(bmdp_name, "EMSServer")
                ReportYaml.set_capability_info(bmdp_name, "EMSServer",
                    ENV.TP_BMDP_IMAGE_TAG_EMS, "Connected")
        except Exception as e:
            ColorLogger.error(f"EMS Server registration failed: {e}")
            traceback.print_exc()

        try:
            bw5.add_ems_domain(
                dp_id, ENV.TP_AUTO_K8S_BMDP_BW5_EMSDM,
                ENV.TP_AUTO_K8S_BMDP_BW5_EMS_SERVER_URL,
                ENV.TP_AUTO_K8S_BMDP_BW5_EMS_USERNAME,
                ENV.TP_AUTO_K8S_BMDP_BW5_EMS_PASSWORD,
            )
            if _hawkdomain_registered(ENV.TP_AUTO_K8S_BMDP_BW5_EMSDM):
                with report_lock:
                    ReportYaml.set_capability(bmdp_name, "BW5")
                    ReportYaml.set_capability_info(bmdp_name, "BW5",
                        ENV.TP_AUTO_K8S_BMDP_BW5_EMSDM, "Connected")
        except Exception as e:
            ColorLogger.error(f"BW5 EMSDM registration failed: {e}")
            traceback.print_exc()

    # --- BW6 Agent ---
    if ENV.TP_AUTO_IS_ENABLE_BW6DM:
        try:
            bw6.add_agent(
                dp_id, ENV.TP_AUTO_K8S_BMDP_BW6DM,
                ENV.TP_AUTO_K8S_BMDP_BW6DM_URL,
            )
            with report_lock:
                ReportYaml.set_capability(bmdp_name, "BW6")
                ReportYaml.set_capability_info(bmdp_name, "BW6",
                    ENV.TP_AUTO_K8S_BMDP_BW6DM, "Connected")
        except Exception as e:
            ColorLogger.error(f"BW6 Agent registration failed: {e}")
            traceback.print_exc()

    # --- O11Y — mirror DP: switch to the Global resource + activation upload ---
    if ENV.TP_AUTO_IS_CONFIG_O11Y:
        # PCP-23553: the BMDP used to create its own resource set, leaving a third,
        # BMDP-local set. It now goes through the same _configure_o11y as the k8s DP, so
        # "switch to Global" is structurally the only thing it can do.
        try:
            if not _configure_o11y(bmdp_name, is_bmdp=True):
                raise RuntimeError("o11y config did not confirm the switch to Global")
            with report_lock:
                ReportYaml.set_dataplane_info(bmdp_name, "o11yResources", True)
        except (Exception, SystemExit) as e:
            # Same shape, same reasoning as _run_dp_o11y (PCP-23558): the activation
            # upload used to live INSIDE this try, after the raise above, so a failed
            # BMDP switch skipped the BMDP's license file exactly the way it skipped the
            # k8s DP's. It is now sequenced after this block instead of nested in it.
            # SystemExit is caught explicitly for the same reason as there
            # (Util.exit_error -> sys.exit(1) is a BaseException); KeyboardInterrupt is
            # deliberately still fatal.
            ColorLogger.error(f"BMDP O11Y configuration failed: {e}")
            traceback.print_exc()

    # Sequenced after (not inside) the o11y gate: the activation upload is independent of
    # o11y (PCP-23558), so it must also run when TP_AUTO_IS_CONFIG_O11Y is false.
    _run_bmdp_activation_upload(client, bmdp_name, dp_id, report_lock)

    ColorLogger.success(f"BMDP API configuration completed for '{bmdp_name}'")


def _run_bmdp_activation_upload(client, bmdp_name, dp_id, report_lock):
    """Upload the BMDP activation (license) file. The BMDP mirror of
    _run_dp_activation_upload — runs whatever the o11y step did (PCP-23558)."""
    license_path = ENV.TP_AUTO_LICENSE_FILE_PATH
    if not (license_path and os.path.isfile(license_path)):
        _warn_if_license_missing(f"License file not found at {license_path}, skipping BMDP activation upload")
        return
    try:
        token = Helper.get_auto_token()
        if LicenseApi(client.base_url, token).upload_license_file(license_path, dp_id):
            with report_lock:
                ReportYaml.set_dataplane_info(bmdp_name, "activation", "uploaded")
            ColorLogger.success(f"BMDP activation file uploaded for '{bmdp_name}'")
        else:
            ColorLogger.warning(f"License file upload failed for '{bmdp_name}'")
    except (Exception, SystemExit) as e:
        ColorLogger.error(f"BMDP activation upload failed: {e}")
        traceback.print_exc()


def _run_dp_setup(cli, errors):
    """Thread target: run K8S DataPlane setup."""
    try:
        cli.orchestrator.run_dataplane_setup(
            ENV.TP_AUTO_K8S_DP_NAME,
            ENV.TP_AUTO_K8S_DP_NAMESPACE,
            on_o11y_needed=lambda dp: _run_dp_o11y(cli, dp),
            on_ems_needed=lambda dp: _run_cli_ems_provision(cli, dp)
        )
    except Exception as e:
        ColorLogger.error(f"[DP] Setup failed: {e}")
        traceback.print_exc()
        errors.append(e)


def _run_bmdp_setup(cli, errors):
    """Thread target: run BMDP (Control Tower) setup."""
    try:
        cli.orchestrator.run_bmdp_setup(
            ENV.TP_AUTO_K8S_BMDP_NAME,
            ENV.TP_AUTO_K8S_BMDP_NAMESPACE,
            ENV.TP_AUTO_K8S_BMDP_SERVICE_ACCOUNT,
            ENV.TP_AUTO_FQDN_BMDP,
            on_config_needed=lambda name: _run_api_bmdp_config(
                name, cli.orchestrator.report_lock),
        )
    except Exception as e:
        ColorLogger.error(f"[BMDP] Setup failed: {e}")
        traceback.print_exc()
        errors.append(e)


def run():
    """Main entry point for CLI-based DP deployment."""
    ColorLogger.info("=" * 60)
    ColorLogger.info("Starting CLI-based DP deployment workflow")
    ColorLogger.info("=" * 60)

    ENV.pre_check()

    # Write CP environment info to report
    Util.set_cp_env()

    # Phase 1: API bootstrap (no browser; permissions baked into subscription via userRoles=["*"])
    try:
        _run_api_steps()
    except Exception as e:
        # Exit non-zero, matching the errors branch at the end of this function. A
        # bootstrap failure means no OAuth token and/or no Global o11y resource, so
        # nothing below can run and no data plane is created - returning 0 here reported
        # a green pipeline for a deploy that did nothing (PCP-23553).
        ColorLogger.error(f"API bootstrap failed: {e}")
        traceback.print_exc()
        sys.exit(1)

    # Phase 2: CLI steps
    try:
        cli = TibcopCLI.from_env()
    except RuntimeError as e:
        # Raised by TibcopBase.assert_min_version: the image shipped a tibcop older
        # than the command surface this automation targets. Exit non-zero - a wrong
        # CLI produces "command not found" failures that look like platform bugs.
        ColorLogger.error(str(e))
        sys.exit(1)
    if not cli:
        ColorLogger.error("Failed to build CLI environment. Aborting.")
        return

    ReportYaml.set(".ENV.TIBCOP_VERSION", cli.tibcop_version)

    # Global Activation Server (CLI fallback — only if GUI didn't configure)
    if ReportYaml.get_dataplane_info("Global", "activation"):
        ColorLogger.success("Global activation already configured, skipping CLI")
    elif ENV.TP_ACTIVATION_URL:
        ColorLogger.info("Creating Global Activation Server resource via CLI...")
        result = cli.resource.create_activation_server("Global", scope="SUBSCRIPTION")
        if result:
            ReportYaml.set_dataplane_info("Global", "activation", "server")

    # Phase 2: Create DP and BMDP concurrently
    threads = []
    errors = []

    if ENV.TP_AUTO_IS_CREATE_DP:
        t = threading.Thread(
            target=_run_dp_setup,
            args=(cli, errors),
            name="DP-Setup"
        )
        threads.append(t)

    if ENV.TP_AUTO_IS_CREATE_BMDP:
        t = threading.Thread(
            target=_run_bmdp_setup,
            args=(cli, errors),
            name="BMDP-Setup"
        )
        threads.append(t)

    for i, t in enumerate(threads):
        t.start()
        if i < len(threads) - 1:
            time.sleep(THREAD_STAGGER_DELAY)
    for t in threads:
        t.join()

    # Phase 3: Print environment info
    Util.print_env_info(is_print_auth=False)

    if errors:
        ColorLogger.error("=" * 60)
        ColorLogger.error(f"CLI-based DP deployment failed with {len(errors)} error(s)")
        ColorLogger.error("=" * 60)
        sys.exit(1)

    ColorLogger.info("=" * 60)
    ColorLogger.success("CLI-based DP deployment workflow completed")
    ColorLogger.info("=" * 60)


if __name__ == "__main__":
    run()
