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

"""PCP-29092: no tag the CLI path sends with an app may contain "-".

The platform joins an app's tags with "-" when it stores them, so a tag with "-" is stored as
two tags, and the Flogo provisioner rejects it outright ("invalid tag "cli-created": a tag
cannot contain "-", which separates tags") - which left rest-flogo-1 undeployed on every
CLI-mode run with flogo chart 1.23.0-alpha.19 or later.
"""

import json
from pathlib import Path

import pytest

from api_object.springboot import CLI_APP_TAG

UPLOAD = Path(__file__).resolve().parent.parent / "upload"
# The deploy payloads only: upload/rest-flogo-1.json is a Flogo app model, whose "tags" are not
# deploy tags.
PAYLOADS = sorted(UPLOAD.glob("*-payload*.json"))


def tag_lists(node):
    """Every value under a "tags" key, at any depth."""
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "tags":
                yield value
            else:
                yield from tag_lists(value)
    elif isinstance(node, list):
        for item in node:
            yield from tag_lists(item)


def test_every_deploy_payload_is_scanned():
    names = {p.name for p in PAYLOADS}
    for app in ("flogo", "bwce", "bw5ce"):
        assert {f"{app}-payload.json", f"{app}-payload-full.json"} <= names


@pytest.mark.parametrize("payload", PAYLOADS, ids=lambda p: p.name)
def test_payload_tags_have_no_dash(payload):
    found = list(tag_lists(json.loads(payload.read_text(encoding="utf-8"))))
    assert found, f"{payload.name} has no tags at all"
    for tags in found:
        assert isinstance(tags, list) and all(isinstance(t, str) for t in tags), f"{payload.name}: {tags!r}"
        assert [t for t in tags if "-" in t] == [], f"{payload.name}: a tag cannot contain '-'"


@pytest.mark.parametrize("app", ["flogo", "bwce", "bw5ce"])
def test_cli_payloads_carry_the_cli_app_tag(app):
    payload = json.loads((UPLOAD / f"{app}-payload.json").read_text(encoding="utf-8"))
    assert [CLI_APP_TAG] in list(tag_lists(payload))


def test_cli_app_tag_has_no_dash():
    assert "-" not in CLI_APP_TAG
    assert CLI_APP_TAG == "clicreated"


def test_the_scan_catches_a_nested_dashed_tag():
    sample = {"appConfig": {"tags": ["ok", "cli-created"]}, "tags": ["x"]}
    assert [t for tags in tag_lists(sample) for t in tags if "-" in t] == ["cli-created"]
