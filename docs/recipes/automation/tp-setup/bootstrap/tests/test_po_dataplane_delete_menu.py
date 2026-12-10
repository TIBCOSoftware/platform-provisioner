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
# k8s_delete_dataplane must open the action menu of the data plane card in either markup that
# tp-cp-web-server renders: the pl-dropdown card menu (up to CP 1.21, which already has a
# tibco-header) and the Fresco tibco-menutrigger card menu (CP 1.22+), whose PrimeNG popup is
# appended to body. The markup is the rendered DOM, trimmed, of data-plane-card.component.html,
# Fresco TibcoMenuTriggerComponent and PrimeNG 21 Menu.

import time

import pytest

from page_object import po_dataplane
from page_object.po_dataplane import PageObjectDataPlane
from utils.util import Util

DP = "pcp-dp"
DP_ID = "d3ttarget"
OTHER = "other-dp"
OTHER_ID = "d3tother"

# Function declarations only: set_content keeps the window, so a top-level const would throw on a
# second load. pick() ignores a disabled item, as PrimeNG Menu.itemClick and a disabled button do.
SCRIPT = """
<div id="events"></div>
<script>
  function log(e) { document.getElementById('events').insertAdjacentHTML('beforeend', `<span class="event">${e}</span>`); }
  function toggleLegacy(button, id) {
    log('menu:' + id);
    button.parentElement.querySelector('.pl-dropdown__flyout').classList.toggle('is-shown');
  }
  function openFresco(id) {
    log('menu:' + id);
    document.body.appendChild(document.getElementById('menu-' + id).content.cloneNode(true));
  }
  function pick(item, event, id) {
    if (item.disabled || item.getAttribute('aria-disabled') === 'true') { return; }
    window.pendingDp = id;
    log(event);
    document.querySelector('.delete-dp-modal').hidden = false;
  }
  function confirmDelete() {
    log('confirm');
    document.getElementById('card-' + window.pendingDp).remove();
    document.getElementById('notification').hidden = false;
  }
</script>
"""

MODAL = """
<style>.pl-dropdown__flyout { display: none; } .pl-dropdown__flyout.is-shown { display: block; }</style>
<div class="delete-dp-modal" hidden><button id="confirm-button" onclick="confirmDelete()">Delete</button></div>
<div id="notification" class="notification-message" hidden>Data Plane deleted</div>
"""


def legacy_card(name, dp_id):
    items = "".join(
        f'<li class="pl-dropdown-menu__item" role="none"><button type="button" role="menuitem" '
        f'class="pl-dropdown-menu__action" onclick="pick(this, \'{event}:{dp_id}\', \'{dp_id}\')">'
        f'<svg class="pl-button__icon"></svg>&nbsp;{label}</button></li>'
        for event, label in (("delete", "Delete Data Plane"), ("force-delete", "Force Delete Data Plane")))
    return f"""
<data-plane-card id="card-{dp_id}"><div class="data-plane-title"><div class="pl-tooltip pl-tooltip--small pl-tooltip--hover">
  <div class="pl-tooltip__trigger data-plane-name" aria-label="tooltip icon" aria-describedby="dataPlane.name">
    {name}
  </div>
  <div class="pl-tooltip__content" role="tooltip" id="dataPlane.name">
    {name}
  </div></div></div>
  <div class="pl-dropdown delete-dp-dropdown" data-pl-dropdown-role="dropdown">
    <button type="button" class="pl-button pl-button--no-border pl-button--mini" id="delete-dp-{dp_id}"
      data-pl-dropdown-role="toggler" onclick="toggleLegacy(this, '{dp_id}')"><svg id="delete-dp-icon-{dp_id}" class="pl-button__icon"></svg></button>
    <div role="dialog" class="pl-dropdown__flyout" data-pl-dropdown-role="target">
      <ul role="menu" class="pl-dropdown-menu">{items}</ul></div></div></data-plane-card>
"""


def fresco_card(name, dp_id):
    return f"""
<data-plane-card id="card-{dp_id}"><div class="data-plane-name">{name}</div>
  <div class="delete-dp-dropdown" id="delete-dp-icon-{dp_id}">
    <tibco-menutrigger class="delete-dp-dropdown__toggle" id="delete-dp-{dp_id}"><div class="card flex"><p-menu></p-menu>
      <tibco-button><p-button><button type="button" class="p-button p-button-text p-button-sm" onclick="openFresco('{dp_id}')">
        <span class="p-button-icon pi pi-ellipsis-v"></span></button></p-button></tibco-button></div></tibco-menutrigger></div></data-plane-card>
"""


def fresco_menu(dp_id, force, extra_class=""):
    """The popup p-menu of buildActionItems(); force is "enabled", "disabled" or "absent" (not processed)."""
    def item(item_id, event, label, disabled):
        flag = "true" if disabled else "false"
        return (f'<li class="p-menu-item" role="menuitem" aria-label="{label}" aria-disabled="{flag}" '
                f'data-p-disabled="{flag}" id="{item_id}" onclick="pick(this, \'{event}:{dp_id}\', \'{dp_id}\')">'
                f'<div class="p-menu-item-content"><a class="p-menu-item-link"><span class="p-menu-item-icon pi pi-trash">'
                f'</span><span class="p-menu-item-label">{label}</span></a></div></li>')

    items = item(f"dp-delete-btn-{dp_id}", "delete", "Delete Data Plane", False)
    if force != "absent":
        items += item(f"dp-force-delete-btn-{dp_id}", "force-delete", "Force Delete Data Plane", force == "disabled")
    return (f'<div class="p-menu p-component p-menu-overlay {extra_class}">'
            f'<ul class="p-menu-list" role="menu">{items}</ul></div>')


def fresco_template(dp_id, force):
    return f'<template id="menu-{dp_id}">{fresco_menu(dp_id, force)}</template>'


def dp_list(cards, header=True, attached=""):
    head = '<tibco-header><div class="header-title-readonly-text">Data Planes</div></tibco-header>' if header else ""
    return f'{head}<div class="data-planes-content">{"".join(cards)}</div>{attached}{MODAL}{SCRIPT}'


LEGACY_UNDER_FRESCO_HEADER = dp_list([legacy_card(OTHER, OTHER_ID), legacy_card(DP, DP_ID)])

FRESCO_BOTH_ENABLED = dp_list([fresco_card(DP, DP_ID)], attached=fresco_template(DP_ID, "enabled"))

FRESCO_FORCE_DISABLED = dp_list([fresco_card(DP, DP_ID)], attached=fresco_template(DP_ID, "disabled"))

FRESCO_FORCE_ABSENT = dp_list([fresco_card(DP, DP_ID)], attached=fresco_template(DP_ID, "absent"))

# Menu.hide() keeps the overlay under body until its leave animation ends, so the menu of the card
# opened before is still attached when the target card's menu opens after it.
FRESCO_AFTER_OTHER_MENU = dp_list(
    [fresco_card(OTHER, OTHER_ID), fresco_card(DP, DP_ID)],
    attached=fresco_menu(OTHER_ID, "enabled", "p-anchored-overlay-leave-active")
    + fresco_template(OTHER_ID, "enabled") + fresco_template(DP_ID, "enabled"))


@pytest.fixture()
def page(browser):
    context = browser.new_context()
    pg = context.new_page()
    pg.set_default_timeout(3000)
    pg.wait_for_timeout = lambda _ms: None
    try:
        yield pg
    finally:
        context.close()


@pytest.fixture(autouse=True)
def quiet(monkeypatch):
    def die(message, page=None, filename=""):
        raise SystemExit(message)

    monkeypatch.setattr(Util, "exit_error", staticmethod(die))
    monkeypatch.setattr(PageObjectDataPlane, "goto_left_navbar", lambda self, item_name: None)
    monkeypatch.setattr(po_dataplane.ReportYaml, "remove_dataplane", lambda dp_name: None)


@pytest.mark.parametrize("markup, clicked", [
    (LEGACY_UNDER_FRESCO_HEADER, f"force-delete:{DP_ID}"),
    (FRESCO_BOTH_ENABLED, f"force-delete:{DP_ID}"),
    (FRESCO_FORCE_DISABLED, f"delete:{DP_ID}"),
    (FRESCO_FORCE_ABSENT, f"delete:{DP_ID}"),
    (FRESCO_AFTER_OTHER_MENU, f"force-delete:{DP_ID}"),
], ids=["legacy-menu-under-tibco-header", "fresco-force-enabled", "fresco-force-disabled", "fresco-force-absent",
        "fresco-menu-under-body-after-other-menu"])
def test_delete_picks_the_card_menu_item(page, markup, clicked):
    page.set_content(markup)
    PageObjectDataPlane(page).k8s_delete_dataplane(DP)
    assert events(page) == [f"menu:{DP_ID}", clicked, "confirm"]
    assert page.locator("data-plane-card").count() == (1 if "other-dp" in markup else 0)


# Names that a case-insensitive substring match on DP also selects.
NEIGHBOURS = {f"{DP}-2": "d3tprefix", f"old-{DP}": "d3tsuffix", DP.upper(): "d3tcase"}
CARDS = {"legacy": legacy_card, "fresco": fresco_card}
KINDS = pytest.mark.parametrize("kind", list(CARDS))


def card_list(kind, names):
    ids = {**NEIGHBOURS, DP: DP_ID}
    attached = "".join(fresco_template(ids[name], "enabled") for name in names) if kind == "fresco" else ""
    return dp_list([CARDS[kind](name, ids[name]) for name in names], attached=attached)


def events(page):
    return page.locator("#events .event").all_inner_texts()


def names_left(page):
    return [name.strip() for name in page.locator("data-plane-card .data-plane-name").all_inner_texts()]


def assert_deletes_nothing(page, capsys, left):
    start = time.monotonic()
    PageObjectDataPlane(page).k8s_delete_dataplane(DP)
    elapsed = time.monotonic() - start
    assert events(page) == []
    assert page.locator(".delete-dp-modal").is_hidden()
    assert names_left(page) == left
    assert f"Data Plane '{DP}' does not exist." in capsys.readouterr().out
    assert elapsed < 2


@KINDS
@pytest.mark.parametrize("neighbour", list(NEIGHBOURS))
@pytest.mark.parametrize("target_first", [True, False], ids=["target-before", "target-after"])
def test_delete_picks_the_exact_dp_beside_a_neighbour(page, capsys, kind, neighbour, target_first):
    page.set_content(card_list(kind, [DP, neighbour] if target_first else [neighbour, DP]))
    PageObjectDataPlane(page).k8s_delete_dataplane(DP)
    assert events(page) == [f"menu:{DP_ID}", f"force-delete:{DP_ID}", "confirm"]
    assert names_left(page) == [neighbour]
    # Logged after the wait for the deleted card to detach, which the neighbour's card must not hold.
    assert f"Deleted Data Plane '{DP}'" in capsys.readouterr().out


@KINDS
@pytest.mark.parametrize("neighbour", list(NEIGHBOURS))
def test_delete_of_an_absent_dp_deletes_nothing(page, monkeypatch, capsys, kind, neighbour):
    monkeypatch.setattr(Util, "refresh_page", staticmethod(lambda pg: None))
    page.set_content(card_list(kind, [neighbour]))
    assert_deletes_nothing(page, capsys, [neighbour])


@KINDS
def test_delete_of_a_dp_gone_after_the_list_check_deletes_nothing(page, monkeypatch, capsys, kind):
    list_check = Util.refresh_until_success

    def list_check_then_gone(pg, *args, **kwargs):
        visible = list_check(pg, *args, **kwargs)
        pg.evaluate(f"document.getElementById('card-{DP_ID}').remove()")
        return visible

    monkeypatch.setattr(Util, "refresh_until_success", staticmethod(list_check_then_gone))
    neighbours = list(NEIGHBOURS)
    page.set_content(card_list(kind, neighbours[:1] + [DP] + neighbours[1:]))
    assert_deletes_nothing(page, capsys, neighbours)


# PCP-28817: after the confirm click the card leaving the list is the proof of deletion. On CP 1.23 a
# force delete keeps the dialog spinning past the old 5 s notification wait, after which the case
# exited 0 whether or not the data plane was gone.
@pytest.fixture()
def fast_poll(monkeypatch):
    real_sleep = time.sleep
    monkeypatch.setattr(po_dataplane.time, "sleep", lambda _s: real_sleep(0.05))


@KINDS
def test_delete_waits_for_the_card_to_leave_without_a_notification(page, capsys, fast_poll, kind):
    page.set_content(card_list(kind, [DP]))
    # The CP removes the card a while later and never shows a notification.
    page.evaluate("""() => { window.confirmDelete = () => { log('confirm');
        setTimeout(() => document.getElementById('card-' + window.pendingDp).remove(), 400); }; }""")
    PageObjectDataPlane(page).k8s_delete_dataplane(DP)
    assert events(page) == [f"menu:{DP_ID}", f"force-delete:{DP_ID}", "confirm"]
    assert names_left(page) == []
    assert f"Deleted Data Plane '{DP}'" in capsys.readouterr().out


@KINDS
def test_delete_error_notification_fails_the_case(page, fast_poll, kind):
    page.set_content(card_list(kind, [DP]) + '<div class="pl-notification--error" hidden>Delete failed</div>')
    page.evaluate("""() => { window.confirmDelete = () => { log('confirm');
        document.querySelector('.pl-notification--error').hidden = false; }; }""")
    with pytest.raises(SystemExit, match=f"Data Plane '{DP}' was not deleted"):
        PageObjectDataPlane(page).k8s_delete_dataplane(DP)
    assert names_left(page) == [DP]


@KINDS
def test_delete_that_never_completes_fails_the_case(page, monkeypatch, kind):
    page.set_content(card_list(kind, [DP]))
    page.evaluate("() => { window.confirmDelete = () => log('confirm'); }")
    # interval=0, max_wait=0: the first poll that still sees the card is already past the deadline.
    monkeypatch.setattr(PageObjectDataPlane._wait_dataplane_deleted, "__defaults__", (0, 0))
    with pytest.raises(SystemExit, match=f"Data Plane '{DP}' was not deleted"):
        PageObjectDataPlane(page).k8s_delete_dataplane(DP)
    assert names_left(page) == [DP]
