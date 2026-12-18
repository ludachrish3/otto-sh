#!/usr/bin/env bash
# Refuse to build or upload kmodcov guests that a guests release already holds.
#
#   scripts/check_kmodcov_guests_unpublished.sh <pin file> <planned asset list>
#
# Lists every ci-assets-kmodcov-guests-* release of $GITHUB_REPOSITORY, drafts included, with
# its asset names, and fails when any planned asset (one name per line) is already in one of
# them. The listing is trusted only when it holds the release the pin file names (.release)
# with at least one asset, and the plan must name at least one asset: an empty plan or an
# empty or partial listing fails, never reads as "nothing published". A failed API call fails.
set -euo pipefail

pins=$1
plan=$2
pinned=$(jq -r '.release // ""' "$pins")
[ -n "$pinned" ] || { echo "$pins names no guests release (.release)" >&2; exit 1; }
grep -q . "$plan" || { echo "the plan names no asset to upload" >&2; exit 1; }

listing=$(mktemp)
trap 'rm -f "$listing"' EXIT
# shellcheck disable=SC2016 # a jq program: $t is jq's, not the shell's
gh api --paginate "repos/$GITHUB_REPOSITORY/releases" \
  --jq '.[] | select(.tag_name | startswith("ci-assets-kmodcov-guests-")) | .tag_name as $t | .assets[] | "\($t)\t\(.name)"' \
  > "$listing"
if ! awk -F'\t' -v r="$pinned" '$1 == r { found = 1 } END { exit !found }' "$listing"; then
  echo "the release listing does not show $pinned with its assets: refusing to read it as complete" >&2
  exit 1
fi
clash=$(awk -F'\t' 'NR == FNR { plan[$0] = 1; next } ($2 in plan) { print $2 " is already in " $1 }' \
  "$plan" "$listing")
if [ -n "$clash" ]; then
  echo "$clash; a published guest is never uploaded again" >&2
  exit 1
fi
