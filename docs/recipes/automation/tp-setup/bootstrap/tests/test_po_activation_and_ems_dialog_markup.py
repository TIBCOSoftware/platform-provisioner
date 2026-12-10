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
# The activation radios, the Global license dialog and the EMS registration dialog each
# render in two markups that supported Control Planes still ship. A selector string cannot
# be judged by reading it, and StubPage keys on the string, so these tests load each markup
# into a real Chromium page and drive the real page-object methods against it.
#
# The markup is the rendered DOM, trimmed: pcp-radio from tp-cp-web-server
# radio.component.html before and after the Fresco migration, add-license-modal from its
# wizard template, and the EMS dialog roots as the CP 1.21 and 1.22 msg UI bundles render them.

import pytest

from page_object.po_bmdp_config import (EMS_DIALOG, EMS_DONE, EMS_REGISTER_GROUPS, EMS_VALIDATE_ALL,
                                        EMS_YAML_EDITOR, EMS_YAML_FILE_INPUT, PageObjectBMDPConfiguration)
from page_object import po_dp_config
from page_object.po_dp_config import PageObjectDataPlaneConfiguration
from utils.report import ReportYaml
from utils.util import Util

IN_PRODUCT = "In-Product Activation (Recommended)"
ACTIVATION_SERVICE = "TIBCO Activation Service"


def fresco_radio(input_id, label, checked=False, disabled=False):
    return (f'<tibco-radiobutton><div class="fc-container">'
            f'<p-radiobutton class="p-radiobutton"><input type="radio" class="p-radiobutton-input" id="{input_id}" name="type"'
            f'{" checked" if checked else ""}{" disabled" if disabled else ""}>'
            f'<div class="p-radiobutton-box"></div></p-radiobutton>'
            f'<label for="{input_id}">{label}</label><tibco-field-messages></tibco-field-messages>'
            f'</div></tibco-radiobutton>')


def uxpl_radio(input_id, label, checked=False, disabled=False):
    return (f'<div class="pcp-field"><div class="pl-form-field pl-form-field--radio-button">'
            f'<input class="pl-form-field__input" type="radio" id="{input_id}" name="type"'
            f'{" checked" if checked else ""}{" disabled" if disabled else ""}>'
            f'<label class="pl-form-field__label" for="{input_id}">{label}</label></div></div>')


EMS_BODY = ('<div id="yaml-editor" class="ace_editor">server_groups:</div>'
            '<label for="yaml-input">Upload YAML</label><input id="yaml-input" type="file" style="width:0;height:0">'
            '<button aria-label="Validate All">Validate All</button>'
            '<button aria-label="Register 0 Server Groups">Register 0 Server Groups</button>'
            '<button aria-label="Done">Done</button>')
EMS_DIALOG_CP121 = f'<section class="gemsModalDialog">{EMS_BODY}</section>'
EMS_DIALOG_CP122 = (f'<div class="p-dialog-mask"><div id="pr_id_2" class="tibco-gems fresco-react p-dialog p-component" role="dialog">'
                    f'<div class="p-dialog-header"><div class="p-dialog-title">Register Enterprise Message Service&trade; Servers</div></div>'
                    f'<div class="p-dialog-content">{EMS_BODY}</div></div></div>')

# The wizard's own behaviour, reduced to what the page object observes. As in the CP, the
# PrimeNG dialog sits in its own mask appended to body, and the toast stays in the host.
# Selecting a file shows the parsed license or the inline error; 'Upload' moves to the
# 'Configure alert' page or, for a file the server refuses, shows the toast for 5 s;
# 'Done' closes the wizard unless an alert rule turns it into 'Save'; 'Cancel' and Escape
# close it. A file name containing 'blocked' covers the footer with an overlay.
# The script runs in a block: set_content keeps the window, so a top-level const or let would
# throw on a second load and leave the handlers unbound.
LICENSE_WIZARD = """
<add-license-modal>
  <tibco-toast><p-toast class="p-toast" data-testid="add-license-modal-toast" style="position:fixed;right:20px;top:20px"></p-toast></tibco-toast>
</add-license-modal>
<div class="p-dialog-mask" style="position:fixed;inset:0"><div class="p-dialog" role="dialog">
  <div id="page1">
    <div id="toast"></div>
    <div data-testid="add-license-modal-uploader">
      <span class="p-button"><input type="file" accept=".bin" aria-label="Browse Files"></span>
      <input type="file" accept=".bin" aria-label="Browse Files" style="display:none">
    </div>
  </div>
  <div id="page2" hidden><span>Configure alert</span></div>
  <tibco-button data-testid="add-license-modal-cancel-button"><button>Cancel</button></tibco-button>
  <tibco-button data-testid="add-license-modal-next-button" id="next"><button>Upload</button></tibco-button>
  <tibco-button data-testid="add-license-modal-submit-button" id="submit" hidden><button>Done</button></tibco-button>
</div></div>
<div id="events"></div>
<script>
{
  let file = '';
  const log = e => document.getElementById('events').insertAdjacentHTML('beforeend', `<span class="event">${e}</span>`);
  const close = () => { document.querySelector('.p-dialog-mask')?.remove(); document.querySelector('add-license-modal')?.remove(); };
  document.querySelector('[data-testid=add-license-modal-uploader] input').addEventListener('change', e => {
    file = e.target.files[0].name;
    document.getElementById('toast').outerHTML = file.includes('expired')
      ? '<p-message data-testid="add-license-modal-error-toast"><span>This license file has expired.</span><button>Try again</button></p-message>'
      : '<div data-testid="add-license-modal-details-card">Customer name: TIBCO</div>';
    if (file.includes('blocked')) {
      document.body.insertAdjacentHTML('beforeend', '<div id="overlay" style="position:fixed;inset:0;z-index:9"></div>');
    }
  });
  document.querySelector('#next button').addEventListener('click', () => {
    log('upload');
    if (file.includes('server-error')) {
      document.querySelector('[data-testid=add-license-modal-toast]').innerHTML =
        '<div class="p-toast-message"><div class="p-toast-summary">Error</div><div class="p-toast-detail">CP-60000: license refused</div></div>';
      setTimeout(() => { document.querySelector('[data-testid=add-license-modal-toast]').innerHTML = ''; }, 5000);
      return;
    }
    document.getElementById('page1').hidden = true;
    document.getElementById('page2').hidden = false;
    document.getElementById('next').hidden = true;
    document.getElementById('submit').hidden = false;
  });
  document.querySelector('#submit button').addEventListener('click', () => {
    log('done');
    if (file.includes('alert-rule')) return;
    close();
    document.body.insertAdjacentHTML('beforeend', '<span>View License</span>');
  });
  document.querySelector('[data-testid=add-license-modal-cancel-button] button').addEventListener('click', () => { log('cancel'); close(); });
  document.addEventListener('keydown', e => { if (e.key === 'Escape') { log('escape'); close(); document.getElementById('overlay')?.remove(); } });
}
</script>
"""


@pytest.fixture()
def page(browser):
    context = browser.new_context()
    pg = context.new_page()
    try:
        yield pg
    finally:
        context.close()


@pytest.fixture(autouse=True)
def fast_util(monkeypatch):
    def visible_within(page, locator, interval=10, max_wait=180, is_refresh=False):
        try:
            locator.wait_for(state="visible", timeout=1000)
            return True
        except Exception:
            return False

    monkeypatch.setattr(Util, "check_dom_visibility", staticmethod(visible_within))
    monkeypatch.setattr(Util, "screenshot_page", staticmethod(lambda *a, **k: None))


def checked(page, input_id):
    return page.locator(f"#{input_id}").is_checked()


@pytest.mark.parametrize("radio", [fresco_radio, uxpl_radio], ids=["fresco-tibco-radiobutton", "uxpl-pl-form-field"])
def test_activation_radios_are_selected_on_both_markups(page, radio):
    page.set_content(radio("type-local", IN_PRODUCT, checked=True) + radio("type-remote", ACTIVATION_SERVICE))
    po = PageObjectDataPlaneConfiguration(page)

    assert po.select_tibco_activation_service() is True
    assert checked(page, "type-remote") and not checked(page, "type-local")

    assert po.select_in_product_activation() is True
    assert checked(page, "type-local") and not checked(page, "type-remote")


@pytest.mark.parametrize("radio", [fresco_radio, uxpl_radio], ids=["fresco-tibco-radiobutton", "uxpl-pl-form-field"])
def test_disabled_activation_radio_returns_false_for_the_api_fallback(page, radio):
    page.set_content(radio("type-licenseFile", IN_PRODUCT, disabled=True)
                     + radio("type-activationServer", ACTIVATION_SERVICE, disabled=True))
    po = PageObjectDataPlaneConfiguration(page)

    assert po.select_in_product_activation() is False
    assert po.select_tibco_activation_service() is False


def test_blocked_activation_radio_returns_false_instead_of_raising(page, short_click_timeout):
    page.set_content(fresco_radio("type-local", IN_PRODUCT) + fresco_radio("type-remote", ACTIVATION_SERVICE)
                     + '<div style="position:fixed;inset:0;z-index:9"></div>')
    po = PageObjectDataPlaneConfiguration(page)

    assert po.select_in_product_activation() is False
    assert po.select_tibco_activation_service() is False


@pytest.mark.parametrize("dialog", [EMS_DIALOG_CP121, EMS_DIALOG_CP122], ids=["cp121-section", "cp122-p-dialog"])
def test_ems_dialog_selectors_resolve_one_element_on_both_roots(page, dialog):
    page.set_content(dialog)

    for selector in (EMS_DIALOG, EMS_YAML_EDITOR, EMS_YAML_FILE_INPUT, EMS_VALIDATE_ALL, EMS_REGISTER_GROUPS, EMS_DONE):
        assert page.locator(selector).count() == 1, selector
    assert PageObjectBMDPConfiguration(page).is_yaml_registration_dialog() is True


def test_ems_dialog_root_ignores_other_primeng_dialogs(page):
    page.set_content('<div class="p-dialog" role="dialog"><div id="yaml-editor"></div></div>')

    assert page.locator(EMS_DIALOG).count() == 0


def wizard_reason(page, tmp_path, file_name):
    license_file = tmp_path / file_name
    license_file.write_bytes(b"license")
    page.set_content(LICENSE_WIZARD)
    return PageObjectDataPlaneConfiguration(page)._upload_license_in_wizard(str(license_file))


def events(page):
    return page.locator("#events .event").all_inner_texts()


def wizard_gone(page):
    return page.locator(".p-dialog-mask").count() == 0 and page.locator("add-license-modal").count() == 0


@pytest.fixture()
def short_click_timeout(monkeypatch):
    monkeypatch.setattr(po_dp_config, "ACTIVATION_DIALOG_CLICK_TIMEOUT", 500)


def test_license_wizard_uploads_then_closes_on_done(page, tmp_path):
    assert wizard_reason(page, tmp_path, "license-file.bin") == ""
    assert events(page) == ["upload", "done"]
    assert wizard_gone(page)


def test_license_wizard_reports_a_rejected_file_and_cancels(page, tmp_path):
    reason = wizard_reason(page, tmp_path, "expired-license.bin")

    assert "rejected the file" in reason and "This license file has expired." in reason
    assert events(page) == ["cancel"]
    assert wizard_gone(page)


def test_license_wizard_reports_the_server_error_toast_without_waiting_for_done(page, tmp_path, monkeypatch):
    polled = []
    real_poll = Util.check_dom_visibility

    def poll(page, locator, interval=10, max_wait=180, is_refresh=False):
        polled.append((interval, max_wait))
        return real_poll(page, locator, interval, max_wait)

    monkeypatch.setattr(Util, "check_dom_visibility", staticmethod(poll))

    reason = wizard_reason(page, tmp_path, "server-error-license.bin")

    assert reason == "The license wizard could not upload the file: 'Error CP-60000: license refused'."
    # The toast lives 5 s, so the poll after 'Upload' must be finer than that.
    assert polled[-1][0] < 5
    assert events(page) == ["upload", "cancel"]
    assert wizard_gone(page)


def test_license_wizard_that_stays_open_after_done_is_reported_and_cancelled(page, tmp_path):
    reason = wizard_reason(page, tmp_path, "alert-rule-license.bin")

    assert reason == "The license wizard stayed open after 'Done'."
    assert events(page) == ["upload", "done", "cancel"]
    assert wizard_gone(page)


def test_license_wizard_blocked_upload_click_is_reported_and_the_mask_removed(page, tmp_path, short_click_timeout):
    reason = wizard_reason(page, tmp_path, "blocked-license.bin")

    assert reason == "The 'Upload' button in the license wizard could not be clicked."
    assert events(page) == ["escape"]
    assert wizard_gone(page)


def test_license_wizard_is_closed_when_the_step_raises(page, tmp_path, monkeypatch):
    def die(*_a, **_k):
        raise SystemExit("stop")

    monkeypatch.setattr(Util, "check_dom_visibility", staticmethod(die))

    with pytest.raises(SystemExit):
        wizard_reason(page, tmp_path, "license-file.bin")
    assert events(page) == ["cancel"]
    assert wizard_gone(page)


def global_license_page(page):
    """The Global activation page, whose 'Upload' option opens the wizard."""
    page.set_content(fresco_radio("type-local", IN_PRODUCT, checked=True)
                     + fresco_radio("type-remote", ACTIVATION_SERVICE)
                     + '<div id="add-global-license-file" onclick="document.querySelector(\'.p-dialog-mask\').hidden = false">Upload</div>'
                     + LICENSE_WIZARD.replace('<div class="p-dialog-mask"', '<div class="p-dialog-mask" hidden', 1))


def test_global_upload_takes_the_wizard_branch_and_records_the_file(page, tmp_path, monkeypatch):
    recorded = []
    monkeypatch.setattr(ReportYaml, "set_dataplane_info", staticmethod(lambda *args: recorded.append(args)))
    license_file = tmp_path / "license-file.bin"
    license_file.write_bytes(b"license")
    global_license_page(page)

    PageObjectDataPlaneConfiguration(page).dp_config_activation_file("Global", False, str(license_file))

    assert events(page) == ["upload", "done"]
    assert recorded == [("Global", "activation", "file")]


def test_global_upload_warns_with_the_server_error_and_leaves_no_wizard(page, tmp_path, monkeypatch):
    recorded, warnings = [], []
    monkeypatch.setattr(ReportYaml, "set_dataplane_info", staticmethod(lambda *args: recorded.append(args)))
    monkeypatch.setattr(Util, "warning_screenshot", staticmethod(lambda message, *a, **k: warnings.append(message)))
    license_file = tmp_path / "server-error-license.bin"
    license_file.write_bytes(b"license")
    global_license_page(page)

    PageObjectDataPlaneConfiguration(page).dp_config_activation_file("Global", False, str(license_file))

    assert recorded == []
    assert any("could not upload the file: 'Error CP-60000: license refused'" in w for w in warnings)
    assert wizard_gone(page)
