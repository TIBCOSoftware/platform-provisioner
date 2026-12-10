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
# PCP-28817 renamed the visible text of the CLI Commands "Automation Case" options to a readable
# label with the command kept in ( ). Only the text may change: static/index.js, server.py and the
# skills that drive the Hub select options by VALUE, and the Advanced-mode toggle keys on optgroup
# labels and the simple-mode-option class. These tests pin that contract.

import re
from html.parser import HTMLParser
from pathlib import Path

import pytest

INDEX_HTML = Path(__file__).resolve().parent.parent / "templates" / "index.html"

# (optgroup label, option value) in page order, as before PCP-28817.
CLI_OPTIONS = [
    ("Kubectl Commands", "kubectl:list-cluster-resources"),
    ("Platform Commands", "tplatform:list-dataplanes"),
    ("Platform Commands", "tplatform:register-k8s-dataplane"),
    ("Platform Commands", "tplatform:register-control-tower-dataplane"),
    ("Platform Commands", "tplatform:unregister-dataplane"),
    ("Resource Management", "tplatform:list-resource-instances"),
    ("Resource Management", "create-storage-resource"),
    ("Resource Management", "create-ingress-resource"),
    ("Resource Management", "create-activation-file-resource"),
    ("Resource Management", "create-o11y-resources"),
    ("Resource Management", "delete-resource-instance"),
    ("Capability Management", "tplatform:list-capabilities"),
    ("Capability Management", "provision-capability"),
    ("Capability Management", "delete-capability-instance"),
    ("App Management", "tplatform:list-apps"),
    ("App Management", "delete-app"),
    ("App Management", "bwce-build-and-deploy"),
    ("App Management", "flogo-build-and-deploy"),
    ("App Management", "bw5ce-build-and-deploy"),
    ("App Management", "springboot-build-and-deploy"),  # PCP-28817, REST (not tibcop)
    ("App Management", "springboot-delete-app"),  # PCP-28817, REST (not tibcop)
] + [
    (group, f"{prefix}:{step}")
    for group, prefix in (("BWCE Management", "bwce"), ("Flogo Management", "flogo"), ("BW5CE Management", "bw5ce"))
    for step in ("list-versions", "provision-version", "create-build", "deploy-app")
]
# Each X Management group ends with its own build-and-deploy entry.
for _group, _prefix in (("BWCE Management", "bwce"), ("Flogo Management", "flogo"), ("BW5CE Management", "bw5ce")):
    _last = max(i for i, (g, _) in enumerate(CLI_OPTIONS) if g == _group)
    CLI_OPTIONS.insert(_last + 1, (_group, f"{_prefix}-build-and-deploy"))

SIMPLE_MODE_VALUES = {"bwce-build-and-deploy", "flogo-build-and-deploy", "bw5ce-build-and-deploy"}
ADVANCED_GROUPS = {"Kubectl Commands", "BWCE Management", "Flogo Management", "BW5CE Management"}


class _SelectParser(HTMLParser):
    """Collects (optgroup label, optgroup class, option value, option class, option text) of one select."""

    def __init__(self, select_id):
        super().__init__()
        self.select_id = select_id
        self.inside = False
        self.group = (None, "")
        self.current = None
        self.options = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "select":
            self.inside = attrs.get("id") == self.select_id
        elif self.inside and tag == "optgroup":
            self.group = (attrs.get("label"), attrs.get("class") or "")
        elif self.inside and tag == "option":
            self.current = [*self.group, attrs.get("value"), attrs.get("class") or "", ""]

    def handle_data(self, data):
        if self.current is not None:
            self.current[4] += data

    def handle_endtag(self, tag):
        if tag == "option" and self.current is not None:
            self.options.append(tuple(self.current))
            self.current = None
        elif tag == "optgroup":
            self.group = (None, "")
        elif tag == "select":
            self.inside = False


def _options(select_id):
    parser = _SelectParser(select_id)
    parser.feed(INDEX_HTML.read_text(encoding="utf-8"))
    return [o for o in parser.options if o[2] is not None]


def test_cli_values_groups_and_order_unchanged():
    assert [(group, value) for group, _, value, _, _ in _options("cliAutoCase")] == CLI_OPTIONS


def test_cli_mode_classes_unchanged():
    for group, group_class, value, option_class, _ in _options("cliAutoCase"):
        assert ("advanced-optgroup" in group_class) == (group in ADVANCED_GROUPS), group
        if group == "App Management":
            assert ("simple-mode-option" in option_class) == (value in SIMPLE_MODE_VALUES), value


@pytest.mark.parametrize("value", [v for _, v in CLI_OPTIONS])
def test_cli_label_is_readable_text_with_command_in_parentheses(value):
    texts = [text.strip() for _, _, v, _, text in _options("cliAutoCase") if v == value]
    for text in texts:
        label, _, command = text.rpartition(" (")
        assert label and not label.startswith(value), text
        # The previous visible text, i.e. the command name, is kept in the trailing ( ).
        assert command.endswith(")") and command.rstrip(")").split(",")[0] == value, text


def test_field_hints_name_existing_cli_options():
    # Field hints such as "Run 'List Resources' first" must name an option the dropdown shows.
    labels = {text.strip().rpartition(" (")[0] for _, _, _, _, text in _options("cliAutoCase")}
    hinted = set(re.findall(r"'(List [^']+)'", INDEX_HTML.read_text(encoding="utf-8")))
    assert hinted, "expected field hints that name a List option"
    assert hinted <= labels, sorted(hinted - labels)


def test_gui_page_setting_label_names_both_actions():
    labels = {value: text.strip() for _, _, value, _, text in _options("guiAutoCase")}
    assert labels["page_setting"] == "Enable MCP Servers and Create OAuth Token"
