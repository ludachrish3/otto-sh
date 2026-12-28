#!/usr/bin/env bash
#
# Build the project3 LLEXT coverage extension (cov_ext.stripped.llext) into the
# given build dir. This is the single command the TestEmbeddedCoverage class
# runs to keep the product up to date before loading it — the embedded analogue
# of project1's `make -C product clean all`.
#
# Usage:
#   build.sh <build-dir> [zver]     # e.g. build.sh ~/build/cov_ext_app v3_7
#
#   zver is v2_7 | v3_7 | v4_4 (default v3_7). May also be set via ZVER=.
#   The venv, workspace, SDK, and board are all auto-selected from zver; each
#   can be overridden individually via the env vars below.
#
# Required env (no default; a guess would be whichever otto PATH finds):
#   OTTO                     the otto whose shipped patch and starter this build
#                            consumes, e.g. <checkout>/.venv/bin/otto
#
# Env overrides (default to `install_root` of scripts/bed/zephyr_guests.json, where the lab file's
# toolchains name them too, not to $HOME. The provisioners (zephyr_build.sh build) install under
# their own $HOME, which on a bed host is the same directory):
#   ZVER                     Zephyr version tag                (v3_7)
#   ZEPHYR_VENV              python venv with west            (<install_root>/zephyr-venv-<zver>)
#   ZEPHYR_WORKSPACE         the Zephyr west workspace        (<install_root>/zephyrproject-<zver>)
#   ZSDK                     the Zephyr SDK release           (versions.<zver>.sdk of scripts/bed/zephyr_guests.json)
#   ZEPHYR_SDK_INSTALL_DIR   the Zephyr SDK                   (<install_root>/zephyr-sdk-<ver>)
#   BOARD                    board name passed to west build   (the table's ARM board for <zver>; none for v2_7)
#
# SDK layout note: SDK 0.16.8 (used for 2.7/3.7) has a flat layout:
#   arm-zephyr-eabi/bin/arm-zephyr-eabi-objcopy
# SDK 1.0.1 (used for 4.4) has an extra gnu/ segment:
#   gnu/arm-zephyr-eabi/bin/arm-zephyr-eabi-objcopy
# The objcopy path is resolved with `find` to handle both layouts.
#
# Recipe and the why-behind-each-step live in ./README.md and ../docs/feasibility.md.
set -euo pipefail

BUILD_DIR="${1:?usage: build.sh <build-dir> [zver]}"

ZVER="${ZVER:-v3_7}"            # v2_7 | v3_7 | v4_4 ; or pass as 2nd positional arg
[ "${2:-}" != "" ] && ZVER="$2"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PRODUCT_DIR="$SCRIPT_DIR"                       # tests/project3/product
PROJECT3_DIR="$(dirname "$SCRIPT_DIR")"            # tests/project3
TOPLEVEL="$(git -C "$SCRIPT_DIR" rev-parse --show-toplevel)"
SUBMODULE="$PROJECT3_DIR/third_party/embedded-gcov"

# Both shipped inputs (the patch and the starter source) come from ONE otto, so say
# which: never whichever `otto` PATH happens to find (it can be another checkout's,
# with another version's patch). Its interpreter sits beside it.
if [ -z "${OTTO:-}" ]; then
    echo "ERROR: OTTO is not set. Point it at the otto whose shipped embedded-gcov patch and" >&2
    echo "       starter to use, e.g. OTTO=\"$TOPLEVEL/.venv/bin/otto\" bash $0 <build-dir> [zver]" >&2
    exit 1
fi
if [ ! -x "$OTTO" ]; then
    echo "ERROR: OTTO=$OTTO is not executable; point it at an otto console script." >&2
    exit 1
fi
if [ ! -x "$(dirname "$OTTO")/python" ]; then
    echo "ERROR: no python beside OTTO=$OTTO; point it at an otto inside a virtualenv," >&2
    echo "       e.g. OTTO=\"$TOPLEVEL/.venv/bin/otto\"." >&2
    exit 1
fi

# Where the venvs, workspaces and SDKs are: the table's install root, asked of its reader like the
# SDK and the board below.
INSTALL_ROOT="$(python3 -B "$TOPLEVEL/scripts/bed/zephyr_guests.py" get install_root)"
ZEPHYR_VENV="${ZEPHYR_VENV:-$INSTALL_ROOT/zephyr-venv-${ZVER}}"
ZEPHYR_WORKSPACE="${ZEPHYR_WORKSPACE:-$INSTALL_ROOT/zephyrproject-${ZVER}}"
# The SDK of each Zephyr version is in scripts/bed/zephyr_guests.json, the one copy of the version
# map; ask its reader rather than restate it. An unknown version is refused, by name.
if [ -z "${ZSDK:-}" ]; then
    ZSDK="$(python3 -B "$TOPLEVEL/scripts/bed/zephyr_guests.py" get "versions.${ZVER}.sdk")" || {
        echo "ERROR: ${ZVER} is not a Zephyr version of scripts/bed/zephyr_guests.json." >&2
        exit 1
    }
fi
ZEPHYR_SDK_INSTALL_DIR="${ZEPHYR_SDK_INSTALL_DIR:-$INSTALL_ROOT/zephyr-sdk-${ZSDK}}"
export ZEPHYR_SDK_INSTALL_DIR

# The extension is built for the board of the base image it loads into: the one board the table's
# ARM guests of this version are built for. A version with no ARM guest (2.7 predates LLEXT) has
# none to name, so BOARD must be given.
if [ -z "${BOARD:-}" ]; then
    BOARD="$(python3 -B "$TOPLEVEL/scripts/bed/zephyr_guests.py" board arm "${ZVER}")" || {
        echo "ERROR: no ARM board for ${ZVER} in scripts/bed/zephyr_guests.json; set BOARD." >&2
        exit 1
    }
fi

# `|| true` keeps `set -e`/`pipefail` from aborting before the guard below can
# fire its actionable message (e.g. a missing/wrong SDK dir makes `find` exit 1).
OBJCOPY="$(find "$ZEPHYR_SDK_INSTALL_DIR" -maxdepth 4 -type f -name 'arm-zephyr-eabi-objcopy' 2>/dev/null | head -1)" || true
if [ -z "$OBJCOPY" ]; then
    echo "ERROR: arm-zephyr-eabi-objcopy not found under $ZEPHYR_SDK_INSTALL_DIR" >&2
    exit 1
fi

# 1. embedded-gcov submodule + gcc-12+ patch (idempotent). The runtime is NASA's
#    embedded-gcov (a submodule otto doesn't own); the patch is the one otto
#    ships (`otto cov embedded-gcov export`), `#if __GNUC__>=12` gated, so it
#    covers gcc 12 through 14 (3.7's gcc 12.2 and 4.4's gcc 14.3).
#    An uninitialized submodule fails here, loudly, rather than as a stale-bed
#    error much later (#401): this script never initializes it for you.
if [ ! -e "$SUBMODULE/code" ]; then
    echo "ERROR: the embedded-gcov submodule is not initialized ($SUBMODULE/code is missing)." >&2
    echo "       Run: git -C \"$TOPLEVEL\" submodule update --init -- ${SUBMODULE#"$TOPLEVEL"/}" >&2
    exit 1
fi
PATCH_DIR="$(mktemp -d)"
trap 'rm -rf "$PATCH_DIR"' EXIT
"$OTTO" cov embedded-gcov export "$PATCH_DIR" >/dev/null
# The starter source ships beside the patch; ask the same otto's interpreter where
# (the library's own constants, not a path spelled here).
COV_STARTER_DIR="$("$(dirname "$OTTO")/python" -c \
    'import otto.coverage.embedded_gcov.library as m; print((m.LIBRARY_DIR / m.STARTER_FILES[0]).parent)')"
PATCH="$PATCH_DIR/embedded-gcov-zephyr-gcc12plus.patch"
if git -C "$SUBMODULE" apply --reverse --check "$PATCH" 2>/dev/null; then
    echo "=== embedded-gcov: gcc-12+ patch already applied ==="
else
    echo "=== embedded-gcov: applying gcc-12+ patch ==="
    git -C "$SUBMODULE" apply "$PATCH"
fi

# 2. Zephyr build environment.
cd "$ZEPHYR_WORKSPACE"
# shellcheck disable=SC1091
source "$ZEPHYR_VENV/bin/activate"
# shellcheck disable=SC1091
source zephyr/zephyr-env.sh

# 3. Build the LLEXT extension. Incremental (no `-p always`): ninja rebuilds only
#    changed sources, so the .llext + .gcno track edits without a full rebuild.
#    Idempotent: re-running rebuilds in place. If the build dir was initialized
#    for a *different* source tree (e.g. a prior build from another checkout or
#    worktree), `west build` refuses to reconfigure — fall back to a pristine
#    rebuild so the script succeeds regardless of any pre-existing build state.
#
#    Force the LLEXT link tail to track the (re)compiled object. Zephyr's LLEXT
#    codegen lists cov_ext.c.obj only as an *order-only* ninja dep of the
#    generated extension (llext/cov_ext_debug.elf is a bare `cmake -E copy` of the
#    object, named only inside the command string, not as a build input), so an
#    incremental recompile updates cov_ext.c.{obj,gcno} with a fresh gcov stamp
#    but never re-links cov_ext.llext — the stale extension's stamp then mismatches
#    the new .gcno and `otto cov report` dies in gcov with "stamp mismatch with
#    notes file" (0% coverage). Removing the link-tail outputs makes ninja
#    regenerate them from the current object, since it always rebuilds a *missing*
#    output regardless of order-only input timestamps. Cheap: a copy + the strip
#    below, not a full Zephyr rebuild.
rm -f "$BUILD_DIR/llext/cov_ext_debug.elf" "$BUILD_DIR/zephyr/cov_ext.llext"
# `west build` re-runs the CMake configure whenever it is given CMake arguments
# (anything after `--`), even for a directory already configured with the same
# values: tens of seconds of Kconfig parsing per run for a build that is otherwise
# an incremental ninja. So the argument is passed only when the directory does not
# already hold this starter directory. (Ninja still re-configures by itself when a
# CMakeLists or Kconfig input changed.)
starter_configured() {  # <build-dir> <starter-dir>
    # Whatever type the cache recorded the entry with; the value compared whole.
    sed -n 's/^COV_STARTER_DIR:[A-Z]*=//p' "$1/CMakeCache.txt" 2>/dev/null | grep -qxF -- "$2"
}

cmake_args=()
if ! starter_configured "$BUILD_DIR" "$COV_STARTER_DIR"; then
    cmake_args=(-- -DCOV_STARTER_DIR="$COV_STARTER_DIR")
fi
echo "=== west build ($BOARD) -> $BUILD_DIR ==="
if ! west build -b "$BOARD" -d "$BUILD_DIR" "$PRODUCT_DIR" ${cmake_args[@]+"${cmake_args[@]}"}; then
    echo "=== incremental build rejected the existing dir; retrying pristine ==="
    west build -p always -b "$BOARD" -d "$BUILD_DIR" "$PRODUCT_DIR" -- -DCOV_STARTER_DIR="$COV_STARTER_DIR"
fi

# 4. Strip the sections LLEXT 3.7 cannot relocate and check that the extension
#    still shares its gcov stamp with the .gcno that decodes its counters (a stale
#    link would otherwise surface late, as a silent 0% report). One command owns
#    both, so no build script restates the strip list or the check.
echo "=== finish -> cov_ext.stripped.llext (strip + gcov stamp) ==="
"$OTTO" cov embedded-gcov finish \
    "$BUILD_DIR/zephyr/cov_ext.llext" "$BUILD_DIR/zephyr/cov_ext.stripped.llext" \
    --objcopy "$OBJCOPY" --gcno-dir "$BUILD_DIR/CMakeFiles/cov_ext_llext_lib.dir"

echo "=== built $BUILD_DIR/zephyr/cov_ext.stripped.llext ==="
