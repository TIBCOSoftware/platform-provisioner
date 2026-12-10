#!/bin/bash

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

# scale down so will not update dns config
kubectl scale deployment dns-operator --replicas=0 -n openshift-dns-operator
# this operator will scale dns operator back
kubectl scale deployment cluster-version-operator --replicas=0 -n openshift-cluster-version

export REGEX_PATTERN_BASE64=${REGEX_PATTERN_BASE64:-"KC4qKVwubG9jYWxob3N0XC5kYXRhcGxhbmVzXC5wcm8K"}
export TARGET_SERVICE=${TARGET_SERVICE:-"ingress-nginx-controller.ingress-system.svc.cluster.local"}
REGEX_PATTERN=$(echo $REGEX_PATTERN_BASE64 | base64 --decode)
# "answer auto" (as in the k3s pp-maintain-tp-config-coredns.yaml) rewrites the answer's owner name back to
# the queried name; without it the answer carries the target service name and glibc resolvers drop it.
kubectl get configmap dns-default -n openshift-dns -o json | jq --arg regex "$REGEX_PATTERN" --arg target "$TARGET_SERVICE" '
# Work line by line on the ACTIVE directives only: a "#" comment line never counts as an existing rule.
# The decision is made once for the whole Corefile, not per server block:
#   - if any active rule for this regex/target exists, every such rule that lacks "answer auto" is upgraded in
#     place (so a legacy rule in a second block is not hidden by an upgraded one), and nothing is inserted: a
#     server block that has no rule at all does not get one;
#   - a legacy rule followed by anything other than whitespace or a "# comment" (another option) is left
#     unchanged, silently;
#   - if no rule exists, one is inserted after every "ready" line; a Corefile without a "ready" line is left
#     unchanged.
# (fields may be separated by spaces or TABs)
def head: "^\\s*rewrite\\s+name\\s+regex\\s+\\Q" + $regex + "\\E\\s+\\Q" + $target + "\\E";
# the rule for our regex/target, followed by whitespace or end of line
def isrule: test(head + "(\\s|$)");
.data.Corefile |= (
(split("\n")) as $lines |
if ($lines | any(isrule)) then
  # A rule exists: upgrade each legacy one in place that has nothing or only a "# comment" after the target;
  # rules that already carry "answer auto" and rules with other trailing options stay as they are
  ($lines | map(
    if isrule and (test(head + "\\s+answer auto(\\s|$)") | not) then
      if test(head + "\\s*$") then
        # nothing after the target: drop trailing whitespace, append the option
        sub("\\s+$"; "") + " answer auto"
      elif test(head + "\\s+#") then
        # trailing inline comment: put the option before it, keep the comment
        sub("^(?<h>" + head[1:] + ")(?<c>\\s+#.*)$"; "\(.h) answer auto\(.c)")
      else
        .
      end
    else
      .
    end
  ) | join("\n"))
else
  # No rule at all: insert it after every "ready" line
  ($lines | map(
    if test("^\\s*ready") then
      . + "\n    rewrite name regex " + $regex + " " + $target + " answer auto"
    else
      .
    end
  ) | join("\n"))
end
)
' > oc-dns-updated.json

kubectl apply -f oc-dns-updated.json

kubectl rollout restart daemonset dns-default -n openshift-dns
