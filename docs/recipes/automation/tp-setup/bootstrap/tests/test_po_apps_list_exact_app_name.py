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
# The apps-list probes must find an app by its exact name. A has_text string is a substring
# match, and StubPage cannot evaluate a text filter, so these tests load the apps list into a
# real Chromium page.
#
# Each row builder renders one whole data-plane row of tp-cp-web-server apps-list.component.html,
# with the tags component inside it, every cell in product order: the native table row, and the
# tibco-table row whose cells come from the component's ng-templates. Each optional block of a
# data-plane row is an App field.
#
# A probe test runs on every page of a page set and derives each expected answer from the page's
# rows. Across a set the wanted row is first, in the middle and last, every two rows are next to
# each other in both orders, and the wanted capability changes; the other rows named like the
# wanted row belong to two other capabilities. A probe that keys on row position, on a
# neighbouring row or on the absence of one capability instead of on the name and the capability
# then fails on some page.
# The page also holds the hidden sign-out modal of the CP navigation, which the data-plane page
# renders with a second .pl-modal__container and #confirm-button.
#
# No row puts a status word in a free-text slot: is_app_running matches its status cell with a
# substring has_text, which would match such a slot too.

import itertools
from dataclasses import dataclass, replace

import pytest

from page_object.po_dataplane import PageObjectDataPlane
from page_object.po_dp_bwce import PageObjectDataPlaneBWCE
from page_object.po_dp_flogo import PageObjectDataPlaneFlogo
from page_object.po_dp_springboot import PageObjectDataPlaneSpringBoot
from utils.report import ReportYaml
from utils.util import Util

DP = "k8s-auto-dp1"
APP = "rest-app"
PREFIX_DECOY = "rest-app-v2"
SUFFIX_DECOY = "v2-rest-app"
SLOT_DECOY = "other-app"
# The app capability ids of the product, as its app rows carry them (Springboot is "sb").
CAPABILITIES = ("bwce", "bw5ce", "flogo", "sb", "bcce", "inframcpserver")
NOT_RUNNING = ("Stopped", "Failed", "Warning", "Scaling", "Pending", "Error")
LONG_TAGS = ("team-a", "team-b", "team-c")

# The row text that both apps-list templates bind from app data (row.app_name, row.app_tags through
# the tags component, row.app_version, row.app_namespace, row.created_by, row.modified_by). Only
# these can put the wanted name into an element that a selector step excludes; every other row
# text is product text, a date, an instance count, a status word, or comes from the capability's
# actions config.
USER_DATA = ("name", "tags", "app_version", "app_namespace", "created_by", "modified_by")


ICONS = "/cp/web-ui-content/assets/uxpl.icons.svg"
IMAGES = "/cp/web-ui-content/assets/images"
ACTIONS = (("stop", "Stop", "pl-icon-stop"), ("delete", "Delete", "pl-icon-trash"))
AUTO_DISCOVERED_APP = "Auto discovered app"
AUTO_DISCOVERED_ACTIONS = "App actions are currently not allowed for auto discovered apps."
DENIED = {
    "stop": "You do not have permission to manage this app. Ask an administrator for the Application Manager "
            "or Application Operator permission on this data plane.",
    "delete": "You do not have permission to delete this app. Ask an administrator for the Application Manager "
              "permission on this data plane.",
}
STATUS_ICONS = {
    "running": f'<svg class="status running"><use xlink:href="{ICONS}#pl-icon-success"></use></svg>',
    "failed": f'<svg class="status error"><use xlink:href="{ICONS}#pl-icon-critical-error"></use></svg>',
    "warning": f'<svg class="status warning"><use xlink:href="{ICONS}#pl-icon-warning-triangle"></use></svg>',
    "stopped": f'<img class="status" src="{IMAGES}/stopped.svg" alt="">',
    "scaling": f'<img class="status" src="{IMAGES}/scaling.svg" alt="">',
}
STATUS_ICONS["failure"] = STATUS_ICONS["error"] = STATUS_ICONS["failed"]


@dataclass(frozen=True)
class App:
    name: str
    status: str = "Running"
    capability: str = CAPABILITIES[0]
    installed: bool = True
    auto_discovered: bool = False
    denied: bool = False
    tags: tuple = ()
    tag_update: bool = True
    tags_open: bool = False
    expanded: bool = False
    image_icon: bool = False
    app_version: str = "1.0.0"
    app_namespace: str = "apps"
    created_by: str = "admin@example.com"
    modified_by: str = "admin@example.com"
    instances: str = "1"


def app_id(app):
    return f"{app.capability}-{app.name}"


def name_element(app):
    return (f'<a onclick="log(\'open {app.capability} {app.name}\')">{app.name}</a>' if app.installed
            else f"<span>{app.name}</span>")


def capability_image(capability):
    return ('<div class="capability-image-version"><div class="capability-image-container">'
            f'<img class="capability-image" src="{IMAGES}/capabilities/{capability}/{capability}_disabled.svg" alt="capability image">'
            '</div></div>')


def status_flex(status):
    return f'<div class="flex">{STATUS_ICONS.get(status.lower(), "")} {status[:1].upper() + status[1:].lower()} </div>'


def tags_text(tags):
    text = ",".join(tags)
    return text[:15] + "..." if len(text) > 18 else text


def native_tags_tooltip(text, tags):
    trigger = (f'<span class="tags-text pl-tooltip__trigger" id="tags-text" aria-label="tooltip icon" '
               f'aria-describedby="changeME-tooltip5">{text}</span>') if text else ""
    return (f'<div class="pl-tooltip pl-tooltip--hover pl-tooltip--right">{trigger}'
            f'<div class="pl-tooltip__content max-width-none" role="tooltip" id="changeME-tooltip10">{",".join(tags)}</div></div>')


def tibco_tags_tooltip(text, _tags):
    trigger = f'<span class="tags-text" id="tags-text">{text}</span>' if text else ""
    return f"<tibco-tooltip><span>{trigger}</span></tibco-tooltip>"


def tags_modal(app):
    added = '<div class="added-tags-text"> ADDED TAGS: </div>' if app.tags else ""
    items = "".join(f'<div class="tag-item" id="{tag}"><div class="group-white-icon"><img alt="" src="{IMAGES}/group-white.svg">'
                    f'</div> {tag} <svg id="delete-{tag}"><use xlink:href="{ICONS}#pl-icon-close"></use></svg></div>'
                    for tag in app.tags)
    return ('<div class="tags-container"><div class="modal-header"><div>Create a tag</div>'
            '<div class="modal-sub-text">This application must be restarted before tags can be applied.</div></div>'
            f'<div class="available-tags">{added}<div class="pl-8">{items}</div></div>'
            '<div class="pl-search search-input"><label class="pl-search__label">Search Tags or create a new tags</label>'
            '<input class="pl-search__input" name="search-tags-input" placeholder="Search Tags or create a new tags" '
            'id="search-tags-input" autocomplete="off">'
            f'<svg class="pl-search__icon" role="img" aria-hidden="true"><use xlink:href="{ICONS}#pl-icon-search"></use></svg></div>'
            '<div class="modal-footer"><button type="button" class="pl-button pl-button--primary" disabled>Save and restart app</button>'
            '<button type="button" class="pl-button pl-button--secondary ml-10" disabled>Apply tags next time the app is restarted</button>'
            '<button type="button" class="pl-button pl-button--no-border">Cancel</button></div></div>')


def tags_cell(app, tooltip):
    if not app.tags and not app.tag_update:
        return ""
    text = tags_text(app.tags)
    disabled = "" if app.installed else " pcp-disabled"
    add = "" if text else '<span class="add-tags-text">+Tags</span>'
    backdrop = '<div class="backdrop"></div>' if app.tags_open else ""
    modal = tags_modal(app) if app.tags_open else ""
    return (f'<div id="app-tags-{app_id(app)}"><tags>{backdrop}<div class="tags-content{disabled}"><div class="add-tags-container">'
            f'<div class="add-tags"><img alt="" src="{IMAGES}/tag.svg">{add}{tooltip(text, app.tags)}</div>{modal}</div></div></tags></div>')


def app_actions(app, wrap):
    aid = app_id(app)
    disabled = " disabled" if app.auto_discovered or app.denied else ""
    links = []
    for action, text, icon in ACTIONS:
        image = app.image_icon and action != "delete"
        controls = "" if image else (f'<svg class="{disabled.strip()}" id="{action}-{aid}">'
                                     f'<use xlink:href="{ICONS}#{icon}"></use></svg>')
        if action != "delete":
            img = f'<img src="{IMAGES}/{action}.svg" alt="{action}">' if image else ""
            controls += (f'<div class="action-with-text{disabled}" id="{action}-{aid}">{img}'
                         f'<span class="action-text">{text}</span></div>')
        onclick = (f' onclick="askDelete(\'{app.capability} {app.name}\', this, {str(app.auto_discovered).lower()}, '
                   f'{str(app.denied).lower()})"' if action == "delete" else "")
        links.append(f'<a class="app-action flex"{onclick}>{wrap(action, controls)}</a>')
    return f'<div class="flex">{"".join(links)}</div>'


def app_details(app):
    return "".join(f'<div class="app-details__data"><span class="app-details__data-key">{key}</span>'
                   f'<span class="app-details__data-value">{value}</span></div>'
                   for key, value in (("Last modified: ", "01/06/2026 09:00:00"), ("Created by: ", app.created_by),
                                      ("Updated by: ", app.modified_by)))


def native_row(app, index):
    cap, aid = app.capability.upper(), app_id(app)
    active = " active" if app.installed else ""
    bottom = " pl-tooltip--bottom" if index < 2 else ""

    def action_tooltip(action, controls):
        if app.auto_discovered:
            tip = (f'<div class="pl-tooltip__content app-z-index" role="tooltip" id="app-action-tooltip-{aid}">'
                   f'<span>{AUTO_DISCOVERED_ACTIONS}</span></div>')
        elif app.denied:
            tip = (f'<div class="pl-tooltip__content app-z-index" role="tooltip" id="app-action-denied-tooltip-{action}-{aid}">'
                   f'<span>{DENIED[action]}</span></div>')
        else:
            tip = ""
        return (f'<div class="pl-tooltip pl-tooltip--small pl-tooltip--hover pcp-ml1{bottom}" id="app-action-{aid}">'
                f'<div class="pl-tooltip__trigger pcp-flex" id="app-action-container-{aid}">{controls}</div>{tip}</div>')

    info = (f'<div class="pl-tooltip pl-tooltip--small pl-tooltip--hover pcp-ml1" id="app-info-{aid}">'
            f'<div class="pl-tooltip__trigger" id="app-info-container-{aid}">'
            f'<img class="status auto-discovered-icon" src="{IMAGES}/auto-discovered.svg" alt="auto-discovered"></div>'
            f'<div class="pl-tooltip__content app-z-index" role="tooltip" id="app-info-tooltip-{aid}">'
            f'<span>{AUTO_DISCOVERED_APP}</span></div></div>') if app.auto_discovered else ""
    caret, toggle_tip = ("caret-down", "Click to collapse") if app.expanded else ("caret-right", "Click to expand")
    row = (f'<tr class="pl-table__row {cap}" id="{cap}">'
           f'<td class="capability" id="app-capability-{aid}">{capability_image(app.capability)}</td>'
           f'<td class="app-name{active}" id="app-name-{aid}">{name_element(app)}{info}</td>'
           f'<td id="app-version-{aid}">{app.app_version}</td>'
           f'<td id="app-namespace-{aid}">{app.app_namespace}</td>'
           f'<td id="app-created-time-{aid}"><span>01/05/2026 10:00:00</span></td>'
           f'<td class="tags-column">{tags_cell(app, native_tags_tooltip)}</td>'
           f'<td id="app-instances-{aid}">{app.instances}</td>'
           f'<td id="app-status-{aid}">{status_flex(app.status)}</td>'
           f'<td class="actions" id="app-actions-{aid}">{app_actions(app, action_tooltip)}</td>'
           f'<td><div class="pl-tooltip pl-tooltip--small pl-tooltip--hover pl-tooltip--left" id="toggle-app-details-expansion-{aid}">'
           '<button type="button" class="pl-tooltip__trigger pl-button pl-button--no-border pl-button--mini '
           'pl-button--icon-only pl-table__cell-button pl-table__expand-button" '
           f'id="app-details-toggle-{aid}" aria-describedby="expand-tooltip" data-div-expand="button">'
           f'<svg class="pl-button__icon" aria-hidden="true" role="img"><use xlink:href="{ICONS}#pl-icon-{caret}"></use></svg>'
           f'</button><div class="pl-tooltip__content" role="tooltip" id="app-details-toggle-tooltip-{aid}">'
           f'<span>{toggle_tip}</span></div></div></td></tr>')
    if app.expanded:
        row += ('<tr data-table-row="toggle-div"><td colspan="10" class="ux-demo-inner-table-td">'
                f'<div class="pl-table__nested app-details">{app_details(app)}</div></td></tr>')
    return row


def tibco_table_row(app, _index):
    aid = app_id(app)
    active = " active" if app.installed else ""
    actions = app_actions(app, lambda _action, controls: (
        f'<div class="pcp-ml1" id="app-action-{aid}"><tibco-tooltip><span class="pcp-flex">'
        f'<div class="pcp-flex" id="app-action-container-{aid}">{controls}</div></span></tibco-tooltip></div>'))
    info = (f'<div class="pcp-ml1" id="app-info-{aid}"><tibco-tooltip><span class="pcp-flex">'
            f'<img class="status auto-discovered-icon" id="app-info-container-{aid}" src="{IMAGES}/auto-discovered.svg" alt="auto-discovered">'
            '</span></tibco-tooltip></div>') if app.auto_discovered else ""
    chevron = "pi-chevron-down" if app.expanded else "pi-chevron-right"
    cells = [
        f'<i class="pi pi-fw {chevron} table-icons" style="cursor: pointer;"></i>',
        f'<div class="capability">{capability_image(app.capability)}</div>',
        f'<div class="app-name{active}" id="app-name-{aid}">{name_element(app)}{info}</div>',
        app.app_version,
        app.app_namespace,
        f'<span id="app-created-time-{aid}">01/05/2026 10:00:00</span>',
        tags_cell(app, tibco_tags_tooltip),
        app.instances,
        status_flex(app.status),
        f'<div class="actions">{actions}</div>',
    ]
    row = "<tr>" + "".join(f'<td class="p-datatable-frozen-column">{cell}</td>' for cell in cells) + "</tr>"
    if app.expanded:
        row += f'<tr><td colspan="{len(cells) + 1}"><div class="app-details" expandedrowcell="">{app_details(app)}</div></td></tr>'
    return row


NAV_SIGN_OUT = (
    '<div class="nav-bar-display-none"><div class="pl-modal pl-modal--small ux-DEMO-modal" role="dialog" aria-modal="true">'
    '<div class="pl-modal__container"><div class="pl-modal__body"><div class="pl-modal__heading">Confirm Sign Out</div></div>'
    '<div class="pl-modal__footer">'
    '<button type="button" class="pl-button pl-button--primary" id="confirm-button">Sign Out</button>'
    '<button type="button" class="pl-button pl-button--no-border" id="cancel-confirm-button">Cancel</button>'
    '</div></div></div></div>')


def decoys(capability, status):
    """Rows of the wanted capability whose names hold APP as a prefix or a suffix, and a row that
    holds APP in every USER_DATA field but its name."""
    slot_data = {field: (APP,) if field == "tags" else APP for field in USER_DATA if field != "name"}
    return [App(PREFIX_DECOY, status, capability, denied=True, tags=LONG_TAGS),
            App(SUFFIX_DECOY, status, capability, auto_discovered=True, tag_update=False, instances="Not Available"),
            App(SLOT_DECOY, status, capability, installed=False, tags_open=True, expanded=True, image_icon=True,
                **slot_data)]


def rows(capability, others, target=None, status="Running", same_name_installed=True):
    """The wanted row if given, the decoys, and a row named APP for each other capability."""
    wanted = [replace(target, capability=capability)] if target else []
    same_name = [App(APP, status, other, installed=same_name_installed) for other in others]
    return wanted + decoys(capability, status) + same_name


def orders(n):
    """Orders of n rows in which every row comes first and last and every two rows are next to
    each other both ways: the zigzag paths that split the complete graph on n rows (n rounded up
    to even, the extra row dropped), and their reverses."""
    m = n + n % 2
    paths = [[(start + (k + 1) // 2 * (-1) ** (k + 1)) % m for k in range(m)] for start in range(m // 2)]
    return [[i for i in path if i < n] for path in paths + [path[::-1] for path in paths]]


def capabilities(index):
    """The wanted capability of page `index` and two other capabilities."""
    k = index % len(CAPABILITIES)
    rotated = CAPABILITIES[k:] + CAPABILITIES[:k]
    return rotated[0], rotated[1:3]


@dataclass(frozen=True)
class Page:
    capability: str
    rows: tuple


def page_set(build):
    """One page per order; build(index, capability, others) returns the rows to order."""
    pages = []
    for index, order in enumerate(orders(len(build(0, *capabilities(0))))):
        capability, others = capabilities(index)
        built = build(index, capability, others)
        pages.append(Page(capability, tuple(built[k] for k in order)))
    return pages


# Expected answers follow the page objects' matching rule: _app_row, is_app_running and
# k8s_delete_app take the row with the exact name and the capability; is_app_created takes the
# exact name in any capability; goto_app_detail and the deploy skip checks take an exact-name
# link in any capability, and a row whose capability is not installed shows the name as plain text.
def named(page_rows, capability=None):
    return [app for app in page_rows if app.name == APP and capability in (None, app.capability)]


TARGETS = (App(APP, auto_discovered=True), App(APP, installed=False))


def apps_list(row, *apps):
    rows_html = "".join(row(app, index) for index, app in enumerate(apps))
    table = (f'<table id="app-list-table"><tbody>{rows_html}</tbody></table>' if row is native_row
             else f'<tibco-table><table><tbody>{rows_html}</tbody></table></tibco-table>')
    # set_content keeps the window, so a top-level const or let would throw on the next load and
    # leave the handlers unbound. askDelete returns early where the product's appAction() does.
    return f"""
<style>.nav-bar-display-none {{ display: none; }}</style>
{NAV_SIGN_OUT}
<apps-list>{table}</apps-list>
<div class="confirmation" hidden><div class="pl-modal__container"><button id="confirm-button">Yes</button></div></div>
<div id="events"></div>
<script>
  {{
    let pending = null;
    window.log = e => document.getElementById('events').insertAdjacentHTML('beforeend', `<span class="event">${{e}}</span>`);
    window.askDelete = (label, action, autoDiscovered, disabled) => {{
      if (autoDiscovered || disabled) return;
      pending = {{label, row: action.closest('tr')}};
      document.querySelector('.confirmation').hidden = false;
    }};
    document.querySelector('.confirmation #confirm-button').addEventListener('click', () => {{
      log('delete ' + pending.label);
      document.querySelector('.confirmation').hidden = true;
      pending.row.remove();
    }});
  }}
</script>
"""


MARKUPS = pytest.mark.parametrize("row", [native_row, tibco_table_row], ids=["native-table", "tibco-table"])

# The element each template binds a USER_DATA field to.
EXPANDED = ".app-details__data:has(.app-details__data-key:text('{}')) .app-details__data-value"
COMMON_FIELDS = {"name": "[id^='app-name-'] > :is(a, span)", "tags": "[id^='app-tags-'] .tags-text",
                 "created_by": EXPANDED.format("Created by"), "modified_by": EXPANDED.format("Updated by")}
FIELDS = {
    native_row: {**COMMON_FIELDS, "app_version": "[id^='app-version-']", "app_namespace": "[id^='app-namespace-']"},
    tibco_table_row: {**COMMON_FIELDS, "app_version": "tbody > tr > td:nth-child(4)",
                      "app_namespace": "tbody > tr > td:nth-child(5)"},
}


@pytest.fixture()
def page(browser):
    context = browser.new_context()
    context.set_default_timeout(5000)
    pg = context.new_page()
    pg.wait_for_timeout = lambda _ms: None
    try:
        yield pg
    finally:
        context.close()


@pytest.fixture(autouse=True)
def no_report_yaml(monkeypatch):
    for name in ("set_capability_app", "set_capability_app_info", "remove_capability_app"):
        monkeypatch.setattr(ReportYaml, name, staticmethod(lambda *a, **k: None))
    monkeypatch.setattr(ReportYaml, "is_app_created", staticmethod(lambda *a, **k: False))
    monkeypatch.setattr(Util, "screenshot_page", staticmethod(lambda *a, **k: None))


def events(page):
    return page.locator("#events .event").all_inner_texts()


def on_dp_page(po):
    po.goto_dataplane = lambda *a, **k: None
    return po


def load(page, row, p):
    page.set_content(apps_list(row, *p.rows))


def label(p):
    return " ".join(f"{app.capability}:{app.name}:{app.status}" for app in p.rows)


def test_the_page_sets_vary_row_position_neighbours_and_capability():
    for n in (3, 5, 6):
        found = orders(n)
        assert {(order[k], order[k + 1]) for order in found for k in range(n - 1)} == set(itertools.permutations(range(n), 2))
        assert {order[0] for order in found} == {order[-1] for order in found} == set(range(n))
    assert {order.index(0) for order in orders(6)} == set(range(6))

    pages = page_set(lambda _i, capability, others: rows(capability, others, App(APP)))
    assert all(len({app.capability for app in p.rows}) == 3 and {app.capability for app in p.rows} <= set(CAPABILITIES)
               for p in pages)
    assert {p.capability for p in pages} == set(CAPABILITIES)


@MARKUPS
def test_the_decoys_hold_the_wanted_name_in_every_user_data_field(page, row):
    # The page has no wanted row; its rows of other capabilities hold the wanted name as their name.
    page.set_content(apps_list(row, *rows(*capabilities(0))))

    held = {field: APP in [text.strip() for text in page.locator(selector).all_inner_texts()]
            for field, selector in FIELDS[row].items()}

    assert held == dict.fromkeys(USER_DATA, True)


@MARKUPS
def test_is_app_created_needs_the_exact_name_in_any_capability(page, row):
    for build in (lambda i, capability, others: rows(capability, others, TARGETS[i % 2]),
                  lambda _i, capability, others: rows(capability, others),
                  lambda _i, capability, _others: decoys(capability, "Running"),
                  lambda _i, capability, _others: [App(APP, capability=capability, installed=False),
                                                   *decoys(capability, "Running")]):
        for p in page_set(build):
            load(page, row, p)
            assert PageObjectDataPlane(page).is_app_created(p.capability, APP) is bool(named(p.rows)), label(p)


def status(running, index):
    return "Running" if running else NOT_RUNNING[index % len(NOT_RUNNING)]


@MARKUPS
def test_is_app_running_reads_the_row_of_the_exact_name_and_capability(page, row):
    builds = [lambda i, capability, others, wanted=wanted, rest=rest: rows(
                  capability, others, replace(TARGETS[i % 2], status=status(wanted, i)), status(rest, i))
              for wanted, rest in itertools.product((True, False), repeat=2)]
    builds.append(lambda _i, capability, others: rows(capability, others))
    for build in builds:
        for p in page_set(build):
            load(page, row, p)
            expected = any(app.status == "Running" for app in named(p.rows, p.capability))
            assert on_dp_page(PageObjectDataPlane(page)).is_app_running(DP, p.capability, APP) is expected, label(p)


@MARKUPS
def test_goto_app_detail_opens_an_app_of_the_exact_name(page, row):
    for p in page_set(lambda i, capability, others: rows(capability, others, App(APP), same_name_installed=i % 2 == 0)):
        load(page, row, p)

        on_dp_page(PageObjectDataPlane(page)).goto_app_detail(DP, APP, "apps-list")

        opened = events(page)
        assert len(opened) == 1 and opened[0] in {f"open {app.capability} {APP}" for app in named(p.rows) if app.installed}, label(p)


@MARKUPS
def test_k8s_delete_app_deletes_the_row_of_the_exact_name_and_capability(page, row):
    # All pages load into one window, so every delete after the first runs on a reloaded page.
    for build in (lambda _i, capability, others: rows(capability, others, App(APP)),
                  lambda _i, capability, others: rows(capability, others)):
        for p in page_set(build):
            load(page, row, p)

            on_dp_page(PageObjectDataPlane(page)).k8s_delete_app(DP, p.capability, APP)

            assert events(page) == [f"delete {app.capability} {APP}" for app in named(p.rows, p.capability)], label(p)


@MARKUPS
@pytest.mark.parametrize("app", [App(APP, auto_discovered=True), App(APP, denied=True)], ids=["auto-discovered", "denied"])
def test_the_delete_action_of_an_app_the_product_cannot_delete_does_nothing(page, row, app):
    page.set_content(apps_list(row, app))

    page.locator(".actions a:has(svg[id^='delete'])").click()

    assert page.locator(".confirmation").is_hidden()
    assert events(page) == []


class Deploying(Exception):
    pass


def deploys(po, deploy):
    """Whether the deploy goes past its 'already deployed' check."""
    on_dp_page(po)

    def goto_capability(*_a, **_k):
        raise Deploying()

    po.goto_capability = goto_capability
    try:
        deploy(po)
    except Deploying:
        return True
    return False


DEPLOYS = pytest.mark.parametrize("make, deploy", [
    (lambda page: PageObjectDataPlaneBWCE(page, "bwce"), lambda po: po.bwce_app_deploy(DP, APP)),
    (PageObjectDataPlaneFlogo, lambda po: po.flogo_app_deploy(DP, APP)),
    (PageObjectDataPlaneSpringBoot, lambda po: po.springboot_app_deploy(DP, APP)),
], ids=["bwce", "flogo", "springboot"])


@MARKUPS
@DEPLOYS
def test_app_deploy_is_skipped_only_for_a_link_of_the_exact_name(page, row, make, deploy):
    for build in (lambda _i, capability, others: rows(capability, others, App(APP)),
                  lambda i, capability, others: rows(capability, others, App(APP, installed=False),
                                                     same_name_installed=i % 2 == 0),
                  lambda _i, capability, _others: decoys(capability, "Running")):
        for p in page_set(build):
            load(page, row, p)
            assert deploys(make(page), deploy) is not any(app.installed for app in named(p.rows)), label(p)
