#!/usr/bin/env bats
#
# PCP-26624: openshift/adjust-dns.sh must leave EVERY active CoreDNS rewrite rule with
# "answer auto": upgrade each legacy rule (also in a second server block, also with a
# trailing inline comment), never trust "answer auto" text inside a comment, insert after
# "ready" only when no active rule exists, leave other trailing options, TAB-separated rules
# and a Corefile without "ready" as documented, and stay idempotent. Runs the real script with
# a stubbed kubectl that reads/writes the Corefile in $STATE.
#

bats_require_minimum_version 1.5.0

PROJECT_ROOT="$(cd "$(dirname "${BATS_TEST_DIRNAME}")/../.." && pwd)"
SCRIPT="${PROJECT_ROOT}/docs/recipes/k8s/on-prem/scripts/openshift/adjust-dns.sh"
TGT="traefik.ingress-system.svc.cluster.local"
RULE='rewrite name regex (.*)\.localhost\.dataplanes\.pro '"$TGT"

setup() {
  # jq is a hard requirement (GitHub ubuntu runners ship it): fail, do not skip, so CI cannot go green unrun
  command -v jq >/dev/null || { echo "jq is required for this test" >&2; return 1; }
  WORK="$(mktemp -d)"
  mkdir -p "$WORK/bin"
  cat > "$WORK/bin/kubectl" <<'EOK'
#!/bin/bash
case "$*" in
  *"get configmap dns-default"*) jq -n --rawfile c "$STATE" '{data:{Corefile:$c}}' ;;
  "apply -f "*) jq -j '.data.Corefile' "$3" > "$STATE" ;;
esac
EOK
  chmod +x "$WORK/bin/kubectl"
  export STATE="$WORK/state" TARGET_SERVICE="$TGT"
}

teardown() { rm -rf "$WORK"; }

run_script() { ( cd "$WORK" && PATH="$WORK/bin:$PATH" bash "$SCRIPT" >/dev/null ); }

block() { # $1 = extra line(s) after ready
  printf '.:5353 {\n    errors\n    ready\n%s    forward . /etc/resolv.conf\n}\n' "$1"
}

@test "no rule: inserted after ready with answer auto, second run identical" {
  block "" > "$STATE"
  run_script
  [ "$(grep -cFx "    $RULE answer auto" "$STATE")" = 1 ]
  [ "$(sed -n 4p "$STATE")" = "    $RULE answer auto" ]
  cp "$STATE" "$WORK/1"; run_script; cmp "$WORK/1" "$STATE"
}

@test "legacy rule (also with trailing whitespace): upgraded" {
  block "    $RULE   "$'\n' > "$STATE"
  run_script
  [ "$(sed -n 4p "$STATE")" = "    $RULE answer auto" ]
  cp "$STATE" "$WORK/1"; run_script; cmp "$WORK/1" "$STATE"
}

@test "rule with answer auto: unchanged" {
  block "    $RULE answer auto"$'\n' > "$STATE"; cp "$STATE" "$WORK/0"
  run_script; cmp "$WORK/0" "$STATE"
}

@test "two server blocks, one upgraded and one legacy: both end up upgraded" {
  { block "    $RULE answer auto"$'\n'; block "    $RULE"$'\n'; } > "$STATE"
  run_script
  [ "$(grep -cFx "    $RULE answer auto" "$STATE")" = 2 ]
  cp "$STATE" "$WORK/1"; run_script; cmp "$WORK/1" "$STATE"
}

@test "legacy rule with inline comment: option inserted before the comment" {
  block "    $RULE  # CP ingress"$'\n' > "$STATE"
  run_script
  [ "$(sed -n 4p "$STATE")" = "    $RULE answer auto  # CP ingress" ]
  cp "$STATE" "$WORK/1"; run_script; cmp "$WORK/1" "$STATE"
}

@test "commented-out 'answer auto' text is ignored; the active legacy rule is upgraded" {
  block "    # old: $RULE answer auto"$'\n'"    $RULE"$'\n' > "$STATE"
  run_script
  [ "$(sed -n 4p "$STATE")" = "    # old: $RULE answer auto" ]
  [ "$(sed -n 5p "$STATE")" = "    $RULE answer auto" ]
}

@test "only a commented-out rule: a new active rule is inserted after ready" {
  block "    # $RULE"$'\n' > "$STATE"
  run_script
  [ "$(sed -n 4p "$STATE")" = "    $RULE answer auto" ]
}

@test "legacy rule with another trailing option: left unchanged, nothing inserted" {
  block "    $RULE foo"$'\n' > "$STATE"; cp "$STATE" "$WORK/0"
  run_script; cmp "$WORK/0" "$STATE"
}

@test "TAB-separated legacy rule: upgraded" {
  block "    rewrite name regex"$'\t''(.*)\.localhost\.dataplanes\.pro'$'\t'"$TGT"$'\n' > "$STATE"
  run_script
  [ "$(grep -c 'answer auto' "$STATE")" = 1 ]
  [ "$(grep -c '^ *rewrite' "$STATE")" = 1 ]
  cp "$STATE" "$WORK/1"; run_script; cmp "$WORK/1" "$STATE"
}

@test "TAB before a trailing comment: option goes before the comment" {
  block "    $RULE"$'\t''# CP ingress'$'\n' > "$STATE"
  run_script
  [ "$(sed -n 4p "$STATE")" = "    $RULE answer auto"$'\t''# CP ingress' ]
}

@test "Corefile without a ready line: unchanged (nothing to anchor the insert on)" {
  printf '.:5353 {\n    errors\n    forward . /etc/resolv.conf\n}\n' > "$STATE"; cp "$STATE" "$WORK/0"
  run_script; cmp "$WORK/0" "$STATE"
}
