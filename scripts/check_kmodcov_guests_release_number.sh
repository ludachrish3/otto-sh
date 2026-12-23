#!/usr/bin/env bash
# Refuse a kmodcov guests release number that is not higher than every one already used.
#
#   scripts/check_kmodcov_guests_release_number.sh ci-assets-kmodcov-guests-<n>
#
# Lists the releases of $GITHUB_REPOSITORY, drafts included. A number below an existing one is
# refused even when no release has it (a deleted draft leaves such a gap):
# check_kmodcov_guests_unpublished.sh reads the higher number as the later build. A failed API
# call fails, never reads as "no releases". A number has at most six digits: a longer one, asked
# for or already on a guests release, is refused, never compared.
set -euo pipefail

release=$1
prefix=ci-assets-kmodcov-guests-
rule="use a number higher than every guests release, drafts included"
[[ "$release" =~ ^"$prefix"[1-9][0-9]{0,5}$ ]] \
  || { echo "$release is not $prefix<n> with n from 1 to 999999" >&2; exit 1; }

tags=$(gh api --paginate "repos/$GITHUB_REPOSITORY/releases" --jq '.[].tag_name')
long=$(sed -nE "/^${prefix}[0-9]{7,}\$/p" <<< "$tags")
if [ -n "$long" ]; then
  echo "${long//$'\n'/, } has a number of more than six digits: refusing to compare it" >&2
  exit 1
fi
if grep -qxF -- "$release" <<< "$tags"; then
  echo "$release already exists and a release is never replaced: $rule" >&2
  exit 1
fi
highest=$(sed -nE "s/^$prefix([1-9][0-9]*)\$/\1/p" <<< "$tags" | sort -n | tail -n 1)
# Release 1 always exists, so a listing without a guests release is not a complete one.
if [ -z "$highest" ]; then
  echo "the release listing shows no guests release: refusing to read it as complete" >&2
  exit 1
fi
if [ "${release#"$prefix"}" -lt "$highest" ]; then
  echo "$release is not after $prefix$highest: $rule" >&2
  exit 1
fi
