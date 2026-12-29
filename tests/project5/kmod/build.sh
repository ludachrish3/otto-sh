#!/usr/bin/env bash
# Build project5's kernel-module products: the library out of tree into
# build/lib/ (git-ignored — third_party/otto_kmodcov/build.sh does that half),
# then the demo and the second consumer IN PLACE under kmod/demo/ and
# kmod/demo2/ against it. The demo's sources are
# committed here rather than copied: otto's coverage capture anchors every
# measured file to a committed git blob under the project root, so only the
# library (never itself directly measured) needs an out-of-tree build.
#
# The library is the project's OWN vendored copy at third_party/otto_kmodcov/,
# written by `otto cov kmodcov export` — exactly what a user's project holds,
# never a reach into otto's package sources.
#
#   kmod/build.sh [<kernel-release>]
#
# The kernel tree and toolchain are the environment's, exactly as
# third_party/otto_kmodcov/build.sh takes them: KDIR (default
# /lib/modules/<release>/build), ARCH, CROSS_COMPILE, LLVM, CC, KMAKEFLAGS.
# <release> defaults to the running kernel, or to the tree's own release
# when KDIR is set; both modules' vermagic is checked against it.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/.." && pwd)"

if [ -n "${KDIR:-}" ]; then
	[ -d "$KDIR" ] || { echo "KDIR=$KDIR is not a directory" >&2; exit 1; }
	if [ -z "${1:-}" ] && [ ! -f "$KDIR/include/config/kernel.release" ]; then
		echo "$KDIR has no include/config/kernel.release (a source tree needs 'make ... modules_prepare' first); or pass <kernel-release> explicitly" >&2
		exit 1
	fi
	RELEASE="${1:-$(cat "$KDIR/include/config/kernel.release")}"
else
	RELEASE="${1:-$(uname -r)}"
	KDIR="/lib/modules/${RELEASE}/build"
fi
export KDIR

"$REPO/third_party/otto_kmodcov/build.sh" "$REPO/build" "$RELEASE"
# The demo builds IN PLACE (unlike the library, which build.sh always starts
# from a clean copy) so a previous run's objects for another compiler or
# ARCH must be cleaned first, or they can survive into this one's link.
# The second consumer, demo2, builds the same way beside it.
for d in demo:otto_kmod_demo demo2:otto_kmod_demo2; do
	dir="${d%%:*}" mod="${d#*:}"
	# shellcheck disable=SC2086
	make -C "$HERE/$dir" KDIR="$KDIR" KMODCOV="$REPO/build/lib" ${CC:+"CC=$CC"} ${KMAKEFLAGS:-} clean
	# shellcheck disable=SC2086
	make -C "$HERE/$dir" KDIR="$KDIR" KMODCOV="$REPO/build/lib" ${CC:+"CC=$CC"} ${KMAKEFLAGS:-}

	vermagic="$(modinfo -F vermagic "$HERE/$dir/$mod.ko")"
	case "$vermagic" in
	    "$RELEASE "*) ;;
	    *)
		echo "kmod/$dir/$mod.ko: vermagic '$vermagic' is not for $RELEASE" >&2
		exit 1
		;;
	esac
	ls "$HERE/$dir"/*.gcno >/dev/null
done
echo "built: $REPO/build/lib/otto_kmodcov.ko $HERE/demo/otto_kmod_demo.ko $HERE/demo2/otto_kmod_demo2.ko (for $RELEASE)"

# The single writer of the stamp the fixture's e2e helper
# (tests/e2e/cov/_project5_build.py) reads to know what built these modules:
# "<compiler> <kernel release> <architecture>". A hand run leaves
# OTTO_KMODCOV_TOOLCHAIN unset, so it stamps "manual" — a name no helper
# Toolchain ever carries, so the next ensure_kmod_artifacts() call always
# rebuilds rather than trusting it. The architecture is the caller's
# (OTTO_KMODCOV_ARCH, the module definition's) or else this machine's.
printf '%s\n' "${OTTO_KMODCOV_TOOLCHAIN:-manual} $RELEASE ${OTTO_KMODCOV_ARCH:-$(uname -m)}" > "$REPO/build/toolchain"
