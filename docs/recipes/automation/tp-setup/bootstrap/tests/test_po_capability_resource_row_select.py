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
# PCP-25229 — selecting a row in the capability wizard's Resources step.
#
# CP 1.22 (tp-cp-web-server PCP-22553) migrated the shared capability-resources component's
# radios from UXPL `<input type="radio"> + <label for=...>` to Fresco `<tibco-radiobutton>`,
# which renders no <label>. Every capability page object clicked `row.locator('label')`, so
# GUI-mode provisioning timed out on the label (observed: SpringBoot 'traefik-springboot').
#
# The behaviour tests pin which control PageObjectDataPlane.select_resource_row() operates for
# each markup; the source guard keeps the capability page objects routed through it.

import re
from pathlib import Path

import pytest

from page_object.po_dataplane import PageObjectDataPlane

PAGE_OBJECT_DIR = Path(__file__).resolve().parent.parent / "page_object"

# The page objects that drive the shared capability Resources step via a row radio.
CAPABILITY_PAGE_OBJECTS = [
    "po_dp_springboot.py",
    "po_dp_flogo.py",
    "po_dp_bwce.py",
    "po_dp_tibcohub.py",
    "po_dp_pulsar.py",
]


class _Control:
    def __init__(self, selector, calls):
        self._selector = selector
        self._calls = calls

    def click(self):
        self._calls.append(("click", self._selector))

    def check(self, force=False):
        self._calls.append(("check", self._selector, force))


class _Row:
    """A wizard row: a UXPL radio + <label for> (pre-1.22), or only a Fresco radio.

    `stray_label` models a <label> without `for` in some other cell - it must not be
    mistaken for the radio's own label.
    """

    def __init__(self, has_label, stray_label=False):
        self.has_label = has_label
        self.stray_label = stray_label
        self.calls = []

    def locator(self, selector):
        row = self

        class _Located(_Control):
            def count(self_inner):
                if selector == "label[for]":
                    return 1 if row.has_label else 0
                if selector == "label":
                    return 1 if (row.has_label or row.stray_label) else 0
                return 1

        return _Located(selector, self.calls)


@pytest.fixture
def po():
    # select_resource_row() only touches the row it is given, so no page is needed.
    return PageObjectDataPlane.__new__(PageObjectDataPlane)


def test_fresco_row_without_label_checks_the_radio_input(po):
    row = _Row(has_label=False)

    po.select_resource_row(row)

    assert row.calls == [("check", 'input[type="radio"]', True)]


def test_legacy_row_with_label_keeps_the_label_click(po):
    row = _Row(has_label=True)

    po.select_resource_row(row)

    assert row.calls == [("click", "label[for]")]


def test_fresco_row_with_an_unrelated_label_still_checks_the_radio(po):
    row = _Row(has_label=False, stray_label=True)

    po.select_resource_row(row)

    assert row.calls == [("check", 'input[type="radio"]', True)]


@pytest.mark.parametrize("filename", CAPABILITY_PAGE_OBJECTS)
def test_capability_page_objects_no_longer_target_the_row_label(filename):
    src = (PAGE_OBJECT_DIR / filename).read_text(encoding="utf-8")

    # A raw label click/wait is exactly what timed out on the Fresco markup.
    assert not re.search(r"\.locator\([\"']label[\"']\)", src), filename
    assert "self.select_resource_row(" in src, filename
