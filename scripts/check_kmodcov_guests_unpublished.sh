#!/usr/bin/env bash
# Refuse to build or upload kmodcov guests that a guests release already holds, except a
# rebuild the pin file asks for.
#
#   scripts/check_kmodcov_guests_unpublished.sh <pin file> <planned asset list>
#
# Lists every ci-assets-kmodcov-guests-* release of $GITHUB_REPOSITORY, drafts included, with
# its asset names, and checks each planned asset (one name per line). An asset of a guest on the
# pin file's rebuild list (.rebuild), by its exact name, passes only when the release the pin
# file names for it holds it and no guests release with a higher number does; earlier releases
# keep their superseded copies. Any other planned asset fails when any of the releases holds it.
#
# The listing is trusted only when it holds the release the pin file names (.release) with at
# least one asset, and the plan must name at least one asset: an empty plan or an empty or
# partial listing fails, never reads as "nothing published". A failed API call fails, and so does
# a guests release whose number has more than six digits: it is never compared.
set -euo pipefail

pins=$1
plan=$2
pinned=$(jq -r '.release // ""' "$pins")
[ -n "$pinned" ] || { echo "$pins names no guests release (.release)" >&2; exit 1; }
grep -q . "$plan" || { echo "the plan names no asset to upload" >&2; exit 1; }

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
# Each listed guest's four assets with the release each is pinned to.
# shellcheck disable=SC2016 # a jq program: $pins, $id and $name are jq's, not the shell's
jq -r '. as $pins | (.rebuild // {}) | keys[] as $id
  | ($id + (".bzImage", "-buildtree.tar.xz", "-config", "-source.tar.xz")) as $name
  | "\($name)\t\($pins.asset_release[$name] // $pins.release)"' "$pins" > "$work/listed"
# shellcheck disable=SC2016 # a jq program: $t is jq's, not the shell's
gh api --paginate "repos/$GITHUB_REPOSITORY/releases" \
  --jq '.[] | select(.tag_name | startswith("ci-assets-kmodcov-guests-")) | .tag_name as $t | .assets[] | "\($t)\t\(.name)"' \
  > "$work/held"
if ! awk -F'\t' -v r="$pinned" '$1 == r { found = 1 } END { exit !found }' "$work/held"; then
  echo "the release listing does not show $pinned with its assets: refusing to read it as complete" >&2
  exit 1
fi
long=$(cut -f 1 "$work/held" | sed -nE '/^ci-assets-kmodcov-guests-[0-9]{7,}$/p' | sort -u)
if [ -n "$long" ]; then
  echo "${long//$'\n'/, } has a number of more than six digits: refusing to compare it" >&2
  exit 1
fi
refused=$(awk -F'\t' '
  # The release number, or 0 for a tag that does not end in one.
  function number(tag) {
    sub(/^ci-assets-kmodcov-guests-/, "", tag)
    return tag ~ /^[1-9][0-9]*$/ ? tag + 0 : 0
  }
  file == "plan" { if ($0 != "") { plan[$0] = 1; order[++planned] = $0 } next }
  file == "listed" { from[$1] = $2; next }
  !($2 in plan) { next }
  !($2 in from) {
    print $2 " is already in " $1 ": a published guest is uploaded again only from the rebuild list"
    next
  }
  $1 == from[$2] { held[$2] = 1; next }
  number($1) == 0 { print $2 " is already in " $1 ", a guests release with no number"; next }
  number($1) > number(from[$2]) {
    print $2 " is already in " $1 ", after " from[$2] ", the release it is pinned to: it is rebuilt already"
  }
  END {
    for (i = 1; i <= planned; i++) {
      name = order[i]
      if ((name in from) && !(name in held))
        print name " is listed for a rebuild but " from[name] ", the release it is pinned to, does not hold it"
    }
  }' file=plan "$plan" file=listed "$work/listed" file=held "$work/held")
if [ -n "$refused" ]; then
  echo "$refused" >&2
  exit 1
fi
