#!/usr/bin/env bash
# Provision the kernel set `make kmodcov`'s build columns compile against.
#
#   scripts/provision_kmodcov_kernels.sh [<id>...]   # default: the columns and the published guest trees
#   scripts/provision_kmodcov_kernels.sh --list      # the pin table, no network, no docker
#   scripts/provision_kmodcov_kernels.sh --clear-trees <id>...   # drop fetched guest trees
#   scripts/provision_kmodcov_kernels.sh --grep-shims [<column>...]   # only the grep shims (below)
#   scripts/provision_kmodcov_kernels.sh --inputs <guest tree id>...   # the pinned files those trees need
#
# For each kernel, idempotently, under ${OTTO_KMODCOV_KERNELS_DIR:-/home/vagrant/build/kmodcov-kernels}/<id>/:
#   1. fetch its files into _downloads/ and verify each against the sha256 pinned here;
#   2. build the column's image, otto-kmodcov-kernel:<id>, from a base image pinned by
#      digest -- a container of the kernel's OWN Ubuntu release with that release's gcc,
#      make and kmod, because a kernel tree is coupled to the compilers of its era
#      (docs/cli/cov/instrumenting/kmodcov-reference.md, "Another kernel, ISA or compiler");
#   3. prepare the tree: `dpkg -x` for a headers pair; for the 2.6.32 source tree
#      `make CC=gcc-4.7 HOSTCC=gcc-4.7 defconfig modules_prepare` INSIDE its image, so its
#      host tools and its configuration come from the compiler that will build against it.
# A prepared tree carries a stamp, `.prepared-<tree>` beside it: `<release> <recipe> <tree_hash>`
# (the tree's release, the recipe hash of the image it was prepared under, and the sha256 of
# tree_pins_for's lines), written only once, atomically, after include/config/kernel.release and
# scripts/mod/modpost both exist (that first file alone lands early on both paths and cannot
# prove the tree is finished). A tree whose stamp is missing, stale (its recipe or tree_hash
# field no longer matches the id's current values) or no longer backed by those two files is
# cleared and redone -- the OLD stamp removed FIRST, before any rm -rf, because the redo's own
# first step recreates the very two files the post-condition reads (the -generic deb; 2.6.32's
# modules_prepare reaching modpost), so an interruption partway through the rest (the _all deb's
# 15-17k entries; modules_prepare's tail) must never be read back as a false "prepared". An
# image carries the sha256 of its recipe -- the Dockerfile text plus context_pins_for's lines
# (today: 2.6.32's nine debs; empty for headers columns) -- as the label otto.kmodcov.recipe, and
# is rebuilt when that label is missing or differs; a headers column's own deb re-pin (that's
# tree_pins_for's, not context_pins_for's) does not touch its recipe, since those debs go into
# the TREE, never the image. A download whose sha256 matches is not fetched again. A file that
# fails its sha256 is deleted and reported: a pin that rots is a failure to re-pin, never a skip.
# Ubuntu's pool (ports.ubuntu.com, the toolchain PPA) drops a build once a newer one supersedes
# it, on no fixed schedule of its own; a fetch that 404s means the same thing and the same
# remedy -- re-pin here, never skip.
#
# 2.6.32 builds in Ubuntu 12.04 (amd64, emulated where need_platform says so) with gcc 4.7.3
# from Ubuntu's toolchain team's build of it for that release (the ubuntu-toolchain-r/test
# PPA, nine pinned debs): 12.04's own archive carries gcc 4.4 to 4.6 and only 4.7's base
# package, 12.10/13.04 exist on Docker Hub only as schema-1 manifests docker refuses, and
# Debian wheezy's binaries segfault under qemu-user (vsyscall). The x86_64-cross column is
# not provisioned here: it is the 6.8 source tree at KMODCOV_CROSS_KDIR, prepared by hand as
# the docs describe.
#
# The guest-tree ids (GUESTS: 2.6.16-x86_64 to 2.6.32-guest, then 3.13-x86_64 to
# 6.17-x86_64-gcov) are not prepared here: each is the published build tree of one QEMU guest,
# <guest>-buildtree.tar.xz, fetched through tests/_fixtures/kmodcov_guests.py from the
# release tests/_fixtures/kmodcov_guest_pins.json names and checked against its sha256 there,
# then unpacked under <id>/. Their stamp is `<release> guest <tarball sha256>`. Each builds in
# its guest's build column image (built here if absent) with the compiler the guest kernel was
# built with: the 2.6 guests with gcc 4.7 in the 2.6.32 column's image, the newer ones in their
# amd64 guest build column. For each distinct column among the requested trees, provisioning
# writes ${ROOT}/<gcov>-wrapper once (that column's gcov, e.g. gcov-4.7, run in its image, the
# working directory mounted at its own path) and builds the image once; any guest tree also
# unpacks the pinned clang 21.1.8 packages of this machine's own architecture (clang runs here, not
# in a column's image), fetched the same way from the pinned inputs
# release, into ${ROOT}/clang-21/ (clang at clang-21/usr/lib/llvm-21/bin/clang). The images and
# clang are tooling and stay; the trees are a cache that --clear-trees removes, stamp first.
# A run given no id provisions every column and the trees of the published guests only
# (`python3 -I tests/_fixtures/kmodcov_guests.py provisionable-trees`); a tree of a guest not
# yet published is provisioned only when named. PROVISION_DRY_IDS=1, for tests, prints the ids
# a run would provision, one per line, and exits before any tool is required.
#
# The guest build columns (3.13-amd64, 4.4-amd64, 5.4-amd64, 5.15-amd64, 6.17-amd64) are the
# amd64 images the 3.13-and-newer guest kernels build in, one per Ubuntu release. They are
# image-only (no tree) and not `make kmodcov` columns, so --list leaves them out. Each is built
# from mirrored inputs only: its base, loaded with `docker load` and named by its local image
# ID, one of the two pinned in BASE_IDS, and its toolchain debs (scripts/kmodcov_guests/toolchains/<id>.debs) installed
# with `docker run --pull never --network none <base ID> dpkg -i` and `docker commit`, with no
# Dockerfile, so no registry is consulted. A base absent locally is pulled by its digest
# unless OTTO_KMODCOV_NO_PULL=1, which refuses instead. Under that switch nothing is downloaded
# or pulled: every pinned file, of any column or guest tree, must already be in that column's
# $ROOT/<column>/_downloads with its sha256 (fetch never downloads), and every file the release
# fetch helper (fetch_pinned) gives must already be in the guest cache,
# ~/.cache/otto/kmodcov-guests, with its pin. scripts/build_kmodcov_guest_images.py honours the
# same switch, and so does the docker run that prepares a column's tree. It does not stop the
# docker build of the 2.6.32 column or of the arm64 headers columns, which still pull their bases
# and apt packages. A gcov wrapper this script writes, and a module build in a column's image,
# never pull, with or without the switch: the image is made here, and no registry has it.
# A column whose base or debs still read TO-FETCH is refused (column_ready) before anything is
# fetched.
#
# Each tree is checked, cleared, unpacked and stamped under an exclusive flock of its own,
# $ROOT/.tree-<id>.lock (with_tree_lock), so two runs never leave one's stamp on the other's
# tree. A run that cannot take it within PROVISION_LOCK_SECONDS (600) names the file and exits
# 75 (LOCK_EXIT), so a caller can tell a tree another run holds from one this run left half made.
set -euo pipefail

ROOT="${OTTO_KMODCOV_KERNELS_DIR:-/home/vagrant/build/kmodcov-kernels}"
IMAGE_PREFIX="otto-kmodcov-kernel"
# Every container this script starts carries two labels: the kernels directory's digest
# (kernels_digest) and this run's id, which a caller that stops the run passes in
# OTTO_KMODCOV_RUN so it can remove exactly the containers this run left behind.
RUN_ID="${OTTO_KMODCOV_RUN:-$$}"
FETCH_HELPER="${BASH_SOURCE[0]%/*}/../tests/_fixtures/kmodcov_guests.py"
GUEST_PINS="kmodcov_guest_pins.json"
# The file need_platform takes as the proof that an emulator is registered; empty is the real
# binfmt_misc entry of the architecture in question. A unit test points it at a file it controls.
PROVISION_BINFMT_CHECK="${OTTO_KMODCOV_BINFMT_CHECK:-}"
# How long a run waits for another run's lock on the same tree (with_tree_lock).
LOCK_SECONDS="${PROVISION_LOCK_SECONDS:-600}"
# The status of a run that gave up on that lock, and only of that: sysexits' EX_TEMPFAIL. The tree
# stager reads it as TREE_LOCKED_EXIT (tests/e2e/cov/_kmodcov_cells.py).
LOCK_EXIT=75
KERNEL_ORG="https://cdn.kernel.org/pub/linux/kernel/v2.6/longterm/v2.6.32"
PORTS="http://ports.ubuntu.com/pool/main/l/linux"
PPA="https://ppa.launchpadcontent.net/ubuntu-toolchain-r/test/ubuntu/pool/main/g"
OLD_RELEASES="old-releases.ubuntu.com"

# The pin table: id | docker platform | base image by digest | CC | tree relative to <id>/.
# The digests are the RepoDigests docker recorded for the tags on 2026-09-28
# (ubuntu:12.04 and arm64v8/ubuntu:{14.04,16.04,20.04,22.04,25.10}). The amd64 guest build
# columns pin the linux/amd64 image manifest of ubuntu:{14.04,16.04,20.04,22.04,25.10}, as
# listed on 2026-12-17.
COLUMNS=(
  "2.6.32|linux/amd64|ubuntu@sha256:18305429afa14ea462f810146ba44d4363ae76e4c8dfc38288cf73aa07485005|gcc-4.7|src/linux-2.6.32.71"
  "3.13|linux/arm64|arm64v8/ubuntu@sha256:5ed16aa332467821529d451800e6fe599d83e30471e91b096752f8696d9bf6e9|gcc|root/usr/src/linux-headers-3.13.0-170-generic"
  "4.4|linux/arm64|arm64v8/ubuntu@sha256:f4c51ba054967fd4b06715f1b67078efbe9ca152e8be98d8f3c1f4d08c6042f8|gcc|root/usr/src/linux-headers-4.4.0-210-generic"
  "5.4|linux/arm64|arm64v8/ubuntu@sha256:0908a765aeb02fe4e564b543eaed1d77839b7a08de94041e24328b2cb62ac553|gcc|root/usr/src/linux-headers-5.4.0-218-generic"
  "5.15|linux/arm64|arm64v8/ubuntu@sha256:a0c17bf45e5df8a1434cc5501c157fa175def4b86b6db39d97182a403e43d97c|gcc|root/usr/src/linux-headers-5.15.0-198-generic"
  "6.17|linux/arm64|arm64v8/ubuntu@sha256:b04591b69a7431ee0349621b300793b2dbc996d59ccf73bbd227903359790c3c|gcc|root/usr/src/linux-headers-6.17.0-41-generic"
  "3.13-amd64|linux/amd64|ubuntu@sha256:881afbae521c910f764f7187dbfbca3cc10c26f8bafa458c76dda009a901c29d|gcc|-"
  "4.4-amd64|linux/amd64|ubuntu@sha256:a3785f78ab8547ae2710c89e627783cfa7ee7824d3468cae6835c9f4eae23ff7|gcc|-"
  "5.4-amd64|linux/amd64|ubuntu@sha256:c664f8f86ed5a386b0a340d981b8f81714e21a8b9c73f658c4bea56aa179d54a|gcc|-"
  "5.15-amd64|linux/amd64|ubuntu@sha256:9040fa528ca1bf83869d9572c53fa2047335e980ac5606774b369d3363d97591|gcc|-"
  "6.17-amd64|linux/amd64|ubuntu@sha256:e0b84ef30bbe766773e6056c60a3e706712e4119508e3da12516f1eddd6f761b|gcc|-"
  "6.17-amd64-gnu|linux/amd64|ubuntu@sha256:e0b84ef30bbe766773e6056c60a3e706712e4119508e3da12516f1eddd6f761b|gcc|-"
)

# The guest build columns' bases: id | manifest ID | config ID | the input that holds the base
# (base_tarball). The same loaded base has a
# different local image ID (`docker image inspect --format '{{.Id}}'`) on each docker image
# store: the manifest digest on the containerd store, the config digest (the mirrored
# tarball's manifest.json Config) on the classic store. Both are pinned and either is accepted
# (ensure_base); the image is built from the one that matched, never from a tag or digest, so
# building it consults no registry. TO-FETCH means not mirrored.
BASE_IDS=(
  "3.13-amd64|sha256:881afbae521c910f764f7187dbfbca3cc10c26f8bafa458c76dda009a901c29d|sha256:13b66b487594a1f2b75396013bc05d29d9f527852d96c5577cc4f187559875d0|ubuntu-14.04-amd64.docker.tar.xz"
  "4.4-amd64|sha256:a3785f78ab8547ae2710c89e627783cfa7ee7824d3468cae6835c9f4eae23ff7|sha256:b6f50765242581c887ff1acc2511fa2d885c52d8fb3ac8c4bba131fd86567f2e|ubuntu-16.04-amd64.docker.tar.xz"
  "5.4-amd64|sha256:c664f8f86ed5a386b0a340d981b8f81714e21a8b9c73f658c4bea56aa179d54a|sha256:b7bab04fd9aa0c771e5720bf0cc7cbf993fd6946645983d9096126e5af45d713|ubuntu-20.04-amd64.docker.tar.xz"
  "5.15-amd64|sha256:9040fa528ca1bf83869d9572c53fa2047335e980ac5606774b369d3363d97591|sha256:8e9535ad1abbecf1f8f7b41afd69df511aea86a0b908a53c73118c21e6c4c50f|ubuntu-22.04-amd64.docker.tar.xz"
  "6.17-amd64|sha256:e0b84ef30bbe766773e6056c60a3e706712e4119508e3da12516f1eddd6f761b|sha256:3a2e92b4133d06d1287f96ec47bacd743717b377f4b9df6be1e3af626c35dbb0|ubuntu-25.10-amd64.docker.tar.xz"
  "6.17-amd64-gnu|sha256:e0b84ef30bbe766773e6056c60a3e706712e4119508e3da12516f1eddd6f761b|sha256:3a2e92b4133d06d1287f96ec47bacd743717b377f4b9df6be1e3af626c35dbb0|ubuntu-25.10-amd64.docker.tar.xz"
)

# The amd64 columns the guest kernels build in (Ubuntu 14.04, 16.04, 20.04, 22.04, 25.10).
# They are not `make kmodcov` columns, so --list leaves them out; guest trees build in them.
GUEST_BUILD_COLUMNS=(3.13-amd64 4.4-amd64 5.4-amd64 5.15-amd64 6.17-amd64)
TOOLCHAINS_DIR="${BASH_SOURCE[0]%/*}/kmodcov_guests/toolchains"

# The module-build columns: where a guest tree's modules build when that is not the column its
# kernel was built in. 6.17-amd64-gnu exists because Ubuntu 25.10 makes the Rust coreutils the
# default (/usr/bin/ls is a link into /usr/lib/cargo), and under qemu-user on an arm64 machine
# those crash, so `dpkg -i` of the 6.17 toolchain fails there and 6.17-amd64's image cannot be
# built. The base ships GNU coreutils beside them as /usr/bin/gnu<tool>, which run fine. This
# column is 6.17-amd64's base and debs (6.17-amd64.debs, not a copy) with one step first: a
# directory of links to the gnu<tool> programs, first on PATH, and each /usr/bin/<tool> link
# into /usr/lib/cargo pointed at its gnu<tool> instead (/bin is merged into /usr/bin), made with
# gnumkdir, gnuln and gnureadlink because the default ones are the crashing ones. PATH alone is
# not enough: an absolute /usr/bin/<tool>, such as the `#!/usr/bin/env bash` line of the module
# library's build.sh, still ran the Rust tool, and /usr/bin/env hangs under qemu-user. So the
# build also refuses the image if a /usr/bin link still leads into /usr/lib/cargo for a tool not
# in GNU_RUST_ONLY (GNU_CHECK, which runs no Rust code), and if /usr/bin/env does not finish in
# GNU_SMOKE_SECONDS in the committed image (gnu_smoke). 6.17-amd64 itself stays as it is: the published 6.17 guests were
# built in it and their source records name its recipe.
MODULE_BUILD_COLUMNS=(6.17-amd64-gnu)
GNU_PATH="/usr/local/gnubin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
GNU_SMOKE_SECONDS=60
# The grep shim: a workaround for an emulator crash, not part of any column's recipe. On a
# non-x86 machine the amd64 columns run under qemu-user, and there (qemu-user 8.2.2 on arm64,
# measured) the GNU grep of 5.15-amd64 (3.7) and 6.17-amd64-gnu (3.11) dies with SIGSEGV on
# every call, even `grep --version`. kbuild's `objdump -h $@ | grep -q __ksymtab` is then false,
# genksyms is skipped without a word, and a module built on a CONFIG_MODVERSIONS kernel exports
# no CRCs. One fixed rule: provisioning runs `grep --version` in each column image it sets up;
# where grep crashes, it copies 5.4-amd64's grep (GNU grep 3.4, which runs under the same
# emulator) and the libpcre it links into $ROOT/<column>/grep-shim/, each file at its path
# relative to /, and every launcher mounts each file there read-only over the image's own
# (grep_shim_mounts; a shim missing a file is refused, never mounted in part). The guest-image
# builder (scripts/build_kmodcov_guest_images.py) never uses it: the published guests are
# built on x86. This changes those columns' build environment (grep 3.4 instead of the
# image's grep) only where the image's grep cannot run at all; where the probe passes -- always
# on an x86 machine -- there is no shim and nothing is mounted. The images are never changed.
GREP_SHIM_SOURCE=5.4-amd64
# The shim's files, named once (tests/e2e/cov/_project5_build.py mirrors them); a plain
# string, because the POSIX gcov wrapper carries it too. The library path is the x86_64
# userland's: an i386 (-m32) build runs the same amd64 userland's grep.
GREP_SHIM_FILES="/usr/bin/grep /usr/lib/x86_64-linux-gnu/libpcre.so.3"
GREP_PROBE_SECONDS=120
# What the probe exits with in both images whose grep crashes: 128 + SIGSEGV, through sh.
GREP_CRASH_STATUS=139
# The Rust tools with no GNU version, measured in the 25.10 base: they stay Rust. A new entry
# means someone checked that kbuild and the module builds never call that tool.
GNU_RUST_ONLY="b3sum hashsum sha3-224sum sha3-256sum sha3-384sum sha3-512sum sha3sum shake128sum shake256sum"
# Every part fails loudly: no gnu<tool> in the base, or a link gnureadlink cannot resolve,
# stops the build instead of keeping the Rust link. The GNU programs are in /usr/bin and, for
# chroot, /usr/sbin. GNU_CHECK refuses, naming it, any /usr/bin link still into the Rust tools
# whose tool is not in GNU_RUST_ONLY.
# shellcheck disable=SC2016 # expanded by the container's sh, not here
GNU_LAYER='n=0; /usr/bin/gnumkdir -p /usr/local/gnubin || exit 1; for g in /usr/bin/gnu* /usr/sbin/gnu*; do [ -e "$g" ] || continue; n=$((n + 1)); t=${g##*/gnu}; /usr/bin/gnuln -sf "$g" "/usr/local/gnubin/$t" || exit 1; if [ -L "/usr/bin/$t" ]; then r=$(/usr/bin/gnureadlink -f "/usr/bin/$t") || { echo "gnureadlink failed on /usr/bin/$t" >&2; exit 1; }; case "$r" in /usr/lib/cargo/*) /usr/bin/gnuln -sf "$g" "/usr/bin/$t" || exit 1 ;; esac; fi; done; [ "$n" -gt 0 ] || { echo "no /usr/bin/gnu<tool> or /usr/sbin/gnu<tool> in the base" >&2; exit 1; }'
# shellcheck disable=SC2016 # expanded by the container's sh, not here
GNU_CHECK="rust_only=' $GNU_RUST_ONLY '"'; for p in /usr/bin/*; do [ -L "$p" ] || continue; r=$(/usr/bin/gnureadlink -f "$p") || { echo "gnureadlink failed on $p" >&2; exit 1; }; case "$r" in /usr/lib/cargo/*) case "$rust_only" in *" ${p##*/} "*) ;; *) echo "$p still links to $r, a Rust tool that crashes or hangs under qemu-user and is not in GNU_RUST_ONLY" >&2; exit 1 ;; esac ;; esac; done'

# The guest-tree ids: id | guest | kbuild ARCH | module-build column | gcov. The column is the
# recipe's build column but for the 6.17 trees, whose modules build in 6.17-amd64-gnu (see
# MODULE_BUILD_COLUMNS). The column and gcov agree with tests/_fixtures/kmodcov_toolchain.py,
# which derives them from the guest build recipe and the column's pinned gcc (a unit test holds
# the two together).
GUESTS=(
  "2.6.16-x86_64|kg2616-64|x86_64|2.6.32|gcov-4.7"
  "2.6.16-x86_64-plain|kg2616-64-plain|x86_64|2.6.32|gcov-4.7"
  "2.6.16-i386|kg2616-32|i386|2.6.32|gcov-4.7"
  "2.6.16-i386-plain|kg2616-32-plain|i386|2.6.32|gcov-4.7"
  "2.6.25-x86_64|kg2625-64|x86_64|2.6.32|gcov-4.7"
  "2.6.25-x86_64-plain|kg2625-64-plain|x86_64|2.6.32|gcov-4.7"
  "2.6.25-i386|kg2625-32|i386|2.6.32|gcov-4.7"
  "2.6.25-i386-plain|kg2625-32-plain|i386|2.6.32|gcov-4.7"
  "2.6.32-guest|kg2632-64|x86_64|2.6.32|gcov-4.7"
  "2.6.32-x86_64-plain|kg2632-64-plain|x86_64|2.6.32|gcov-4.7"
  "3.13-x86_64|kg313-64|x86_64|3.13-amd64|gcov-4.8"
  "3.13-x86_64-gcov|kg313-64-gcov|x86_64|3.13-amd64|gcov-4.8"
  "3.13-x86_64-plain|kg313-64-plain|x86_64|3.13-amd64|gcov-4.8"
  "4.4-x86_64|kg44-64|x86_64|4.4-amd64|gcov-5"
  "4.4-x86_64-gcov|kg44-64-gcov|x86_64|4.4-amd64|gcov-5"
  "4.4-x86_64-plain|kg44-64-plain|x86_64|4.4-amd64|gcov-5"
  "5.4-x86_64|kg54-64|x86_64|5.4-amd64|gcov-9"
  "5.4-x86_64-gcov|kg54-64-gcov|x86_64|5.4-amd64|gcov-9"
  "5.4-x86_64-plain|kg54-64-plain|x86_64|5.4-amd64|gcov-9"
  "5.15-x86_64|kg515-64|x86_64|5.15-amd64|gcov-11"
  "5.15-x86_64-gcov|kg515-64-gcov|x86_64|5.15-amd64|gcov-11"
  "5.15-x86_64-plain|kg515-64-plain|x86_64|5.15-amd64|gcov-11"
  "5.15-i386|kg515-32|i386|5.15-amd64|gcov-11"
  "5.15-i386-gcov|kg515-32-gcov|i386|5.15-amd64|gcov-11"
  "5.15-i386-plain|kg515-32-plain|i386|5.15-amd64|gcov-11"
  "6.17-x86_64|kg617-64|x86_64|6.17-amd64-gnu|gcov-15"
  "6.17-x86_64-gcov|kg617-64-gcov|x86_64|6.17-amd64-gnu|gcov-15"
  "6.17-x86_64-plain|kg617-64-plain|x86_64|6.17-amd64-gnu|gcov-15"
)

# Every id the script knows: the Makefile's KMODCOV_KERNELS order (oldest first; x86_64-cross is
# not here), then the newer guests' trees in recipe order.
inventory=(2.6.16-x86_64 2.6.16-i386 2.6.25-x86_64 2.6.25-i386 2.6.32 2.6.32-guest 3.13 4.4 5.4 5.15 6.17
  2.6.16-x86_64-plain 2.6.16-i386-plain 2.6.25-x86_64-plain 2.6.25-i386-plain 2.6.32-x86_64-plain
  3.13-x86_64 3.13-x86_64-gcov 3.13-x86_64-plain 4.4-x86_64 4.4-x86_64-gcov 4.4-x86_64-plain
  5.4-x86_64 5.4-x86_64-gcov 5.4-x86_64-plain 5.15-x86_64 5.15-x86_64-gcov 5.15-x86_64-plain
  5.15-i386 5.15-i386-gcov 5.15-i386-plain 6.17-x86_64 6.17-x86_64-gcov 6.17-x86_64-plain)

# clang 21.1.8 as the inputs release names it (pins: the `inputs` section): one set of packages
# for each architecture clang_debs may be asked for.
CLANG_VERSION="21.1.8___20251221032922_2078da43e25a-1_exp1_20251221153059.70"
CLANG_PACKAGES=(clang-21 libclang-common-21-dev libclang-cpp21 libclang1-21 libllvm21 lld-21
  llvm-21-linker-tools llvm-21-runtime llvm-21)
CLANG_DIR_NAME="clang-21"

# What this machine is, asked once: HOST_ARCH (docker's and Debian's name) and HOST_TRIPLET (the
# directory of its libraries). Everything that depends on the machine reads these two: whether a
# column is emulated (need_platform), and which clang runs here (clang_debs, provision_clang).
HOST_ARCH=""
HOST_TRIPLET=""
read_host() {
  local machine
  [ -z "$HOST_ARCH" ] || return 0
  machine=$(uname -m)
  case "$machine" in
    x86_64) HOST_ARCH=amd64 ;;
    aarch64) HOST_ARCH=arm64 ;;
    *) echo "this machine is $machine; $0 knows x86_64 and aarch64" >&2; exit 1 ;;
  esac
  HOST_TRIPLET="$machine-linux-gnu"
}

need_platform() { # <docker platform> <who>: refuse a platform that can run here only through an
                  # emulator when none is registered; the machine's own platform needs none
  local arch=${1#linux/} entry
  read_host
  [ "$arch" != "$HOST_ARCH" ] || return 0
  case "$arch" in
    amd64) entry=qemu-x86_64 ;;
    arm64) entry=qemu-aarch64 ;;
    *) echo "$2 runs $arch, and only amd64 and arm64 are known" >&2; exit 1 ;;
  esac
  entry=${PROVISION_BINFMT_CHECK:-/proc/sys/fs/binfmt_misc/$entry}
  [ -e "$entry" ] \
    || { echo "$2 runs $arch under emulation: install qemu-user-static and binfmt-support (no $entry)" >&2; exit 1; }
}

clang_debs() { # clang's packages for this machine, one per line; read_host first
  local package
  for package in "${CLANG_PACKAGES[@]}"; do printf '%s_%s_%s.deb\n' "$package" "$CLANG_VERSION" "$HOST_ARCH"; done
}

# Downloads per id: "<url> <sha256>" lines. Headers columns: the -generic deb, then the _all deb.
downloads_for() {
  case "$1" in
    2.6.32) cat <<EOF
$KERNEL_ORG/linux-2.6.32.71.tar.xz 60a5ffe0206a0ea8997c29ccc595aa7dae55f6cb20c7d92aab88029ca4fef598
$PPA/gcc-4.7/gcc-4.7_4.7.3-2ubuntu1~12.04_amd64.deb c5d4886208a4c971e825141dfe873965ea380680477f3268a21d394ecd7b29b3
$PPA/gcc-4.7/cpp-4.7_4.7.3-2ubuntu1~12.04_amd64.deb b2439897dec6065e6a8330b7e6b1effccf11c6f58b747bb63488fa63de27f493
$PPA/gcc-4.7/gcc-4.7-base_4.7.3-2ubuntu1~12.04_amd64.deb cd09e0dc10a938fdede78cb3df96ed9e6737f7b9a11a3655a5cf6b1878162133
$PPA/gcc-4.7/libgcc-4.7-dev_4.7.3-2ubuntu1~12.04_amd64.deb 8337398c70cfbb8ee596a6da304ddb49a5ae2c8e6727e90a07e1bab78490efc1
$PPA/gcc-9/gcc-9-base_9.3.0-10ubuntu2~12.04_amd64.deb f1e4e760de0484c3c53f4d73a83e6831a8f6b663d39a4c333eb1f467ea34d36f
$PPA/gcc-9/libgcc1_9.3.0-10ubuntu2~12.04_amd64.deb a955cb763f040e317e5cdde16c18d87ce35a285393b12758a3f4746cd30056dd
$PPA/gcc-9/libgomp1_9.3.0-10ubuntu2~12.04_amd64.deb d0ab4a3dfb2f33d9255b6c960069b8c344b10ef54f73412a2c7efd1912e2afc7
$PPA/gcc-9/libitm1_9.3.0-10ubuntu2~12.04_amd64.deb 0015996dfc2a8abae6ca0384a75c7817d2bee612f5b1f3b6bb994a3444c401fd
$PPA/gcc-9/libquadmath0_9.3.0-10ubuntu2~12.04_amd64.deb e34758990eae5688858d9262f34502081c092e0e23407d7dc399e2a783a7fab6
EOF
    ;;
    3.13) cat <<EOF
$PORTS/linux-headers-3.13.0-170-generic_3.13.0-170.220_arm64.deb 8043465263c948da7bed82c541720e295fd0f586d9957b595f1f7ac3c48055d1
$PORTS/linux-headers-3.13.0-170_3.13.0-170.220_all.deb 32d8b5f1b41b0b15c56f98511f3e8ea2f5c510a1cd093d8bf95fe57a17ae7717
EOF
    ;;
    4.4) cat <<EOF
$PORTS/linux-headers-4.4.0-210-generic_4.4.0-210.242_arm64.deb 58dfb40f7bfef072f7bc8ced29657709a83cbc244d52b4d03a367d0bc615d543
$PORTS/linux-headers-4.4.0-210_4.4.0-210.242_all.deb 813c33c988531545ef3762fee6b472df8c9d38b74d3f969102e7679cd684bd2f
EOF
    ;;
    5.4) cat <<EOF
$PORTS/linux-headers-5.4.0-218-generic_5.4.0-218.238_arm64.deb ecba222861fcc1fd5d90b8cd4349fa116064a6da68e4c9ecaeec89d360d0ed16
$PORTS/linux-headers-5.4.0-218_5.4.0-218.238_all.deb e67d9b22a425c2519536813908bd5c2cf80aa609c83f17d5c43875cf01549838
EOF
    ;;
    5.15) cat <<EOF
$PORTS/linux-headers-5.15.0-198-generic_5.15.0-198.208_arm64.deb 1cce5a97c3ef98694e6ffe4790636b4994aa3d17f35212a8b21f091de9c87720
$PORTS/linux-headers-5.15.0-198_5.15.0-198.208_all.deb 7ad14fd344c5fbc8b7b250747ac700a3e6be08937f7a5d38a0a6c7b8d4c00287
EOF
    ;;
    *-amd64 | *-amd64-gnu)
      local line
      while IFS= read -r line || [ -n "$line" ]; do
        case "$line" in '' | '#'*) ;; *) printf '%s\n' "$line" ;; esac
      done < "$TOOLCHAINS_DIR/${1%-gnu}.debs" # a -gnu column installs its guest column's debs
    ;;
    6.17) cat <<EOF
$PORTS/linux-headers-6.17.0-41-generic_6.17.0-41.41_arm64.deb 740b75c38e80eea384d070795970939b3fe441fd300f980ae7b186279b6c35e8
$PORTS/linux-headers-6.17.0-41_6.17.0-41.41_all.deb f94c2e09446c652f481e4f68ceab39cf486e4b41de3ad0683969521050719f10
EOF
    ;;
  esac
}

context_pins_for() { # <id>: the downloads_for lines copied into the id's build context (today:
                      # 2.6.32's nine .deb lines; empty for headers columns, whose debs feed the
                      # TREE, never the image, so their own re-pin must not touch the recipe)
  local id=$1
  case "$id" in
    *-amd64 | *-amd64-gnu) downloads_for "$id" ;; # every line is a toolchain deb for the image
    2.6.32) downloads_for "$id" | grep '\.deb ' ;;
  esac
}

tree_pins_for() { # <id>: the downloads_for lines the tree is made from -- every line
                   # context_pins_for does not claim (the headers pair; 2.6.32's tarball).
                   # Every downloads_for line belongs to exactly one of the two (provision()
                   # asserts it).
  local id=$1 context
  case "$id" in *-amd64 | *-amd64-gnu) return 0 ;; esac # image only: no tree
  context=$(context_pins_for "$id")
  if [ -z "$context" ]; then downloads_for "$id"; return; fi
  grep -vFxf <(printf '%s\n' "$context") <(downloads_for "$id") || [ $? -eq 1 ]
}

packages_for() { # <id>: the Ubuntu packages a guest build column's toolchain debs provide
  case "$1" in
    3.13-amd64 | 4.4-amd64) echo "gcc make binutils libc6-dev bc kmod" ;;
    5.4-amd64 | 5.15-amd64 | 6.17-amd64 | 6.17-amd64-gnu) echo "gcc make binutils libc6-dev bc kmod flex bison libelf-dev" ;;
  esac
}

base_ids_for() { # <id>: the guest build column's two pinned base image IDs (BASE_IDS),
                   # manifest ID then config ID, one line, space-separated
  local b f
  for b in "${BASE_IDS[@]}"; do
    IFS='|' read -r -a f <<<"$b"
    if [ "${f[0]}" = "$1" ]; then printf '%s %s\n' "${f[1]:-}" "${f[2]:-}"; return; fi
  done
  return 1
}

base_tarball() { # <id>: the input that holds the guest build column's base, for docker load
  local b f
  for b in "${BASE_IDS[@]}"; do
    IFS='|' read -r -a f <<<"$b"
    if [ "${f[0]}" = "$1" ]; then printf '%s\n' "${f[3]:-}"; return; fi
  done
  return 1
}

column_ready() { # <id>: 0 when every input the id is built from is pinned; else why not, status 1
  local id=$1 base_ids manifest_id config_id debs pinned=1 _url sum
  local digest='sha256:[0-9a-f]{64}'
  case "$id" in *-amd64 | *-amd64-gnu) ;; *) return 0 ;; esac
  base_ids=$(base_ids_for "$id") || base_ids=
  read -r manifest_id config_id <<<"$base_ids" || true
  # Each base ID, and the base's registry digest, must be a full sha256 digest.
  [[ "${manifest_id:-}" =~ ^${digest}$ && "${config_id:-}" =~ ^${digest}$ ]] || pinned=0
  [[ "$(column_field "$id" 3)" =~ @${digest}$ ]] || pinned=0
  debs=$(downloads_for "$id")
  # A debs line counts only with a real checksum: a placeholder would fail later, at the fetch.
  while read -r _url sum; do
    [[ "$sum" =~ ^[0-9a-f]{64}$ ]] || pinned=0
  done <<<"$debs"
  if [[ -z "$debs" || "$pinned" == 0 ]]; then
    echo "$id: its toolchain is not mirrored yet: pin its base digest and both image IDs in COLUMNS/BASE_IDS and its debs in scripts/kmodcov_guests/toolchains/${id%-gnu}.debs" >&2
    return 1
  fi
}

all_ids() { printf '%s\n' "${inventory[@]}"; }

provisionable_ids() { # what a run given no id provisions: every column, and the trees of the
                      # published guests only, in the order of `inventory`
  local trees id
  trees=$(python3 -I "$FETCH_HELPER" provisionable-trees) \
    || { echo "could not read the published guest trees from $GUEST_PINS" >&2; return 1; }
  for id in "${inventory[@]}"; do
    if ! is_guest "$id" || grep -qxF -- "$id" <<<"$trees"; then printf '%s\n' "$id"; fi
  done
}

guest_field() { # <id> <n>: the n-th |-separated field of the id's GUESTS row
  local g f
  for g in "${GUESTS[@]}"; do
    IFS='|' read -r -a f <<<"$g"
    if [ "${f[0]}" = "$1" ]; then printf '%s\n' "${f[$(($2 - 1))]}"; return; fi
  done
  return 1
}

is_guest() { guest_field "$1" 1 >/dev/null; }

guest_gcov_of_column() { # <column>: the gcov of the first guest tree that builds in it
  local g f
  for g in "${GUESTS[@]}"; do
    IFS='|' read -r -a f <<<"$g"
    if [ "${f[3]}" = "$1" ]; then printf '%s\n' "${f[4]}"; return; fi
  done
  return 1
}
is_known() { is_guest "$1" || column_field "$1" 1 >/dev/null; }

column_field() { # <id> <n>: the n-th |-separated field of the id's row; pure bash, like --list
  local c f
  for c in "${COLUMNS[@]}"; do
    IFS='|' read -r -a f <<<"$c"
    if [ "${f[0]}" = "$1" ]; then printf '%s\n' "${f[$(($2 - 1))]}"; return; fi
  done
  return 1
}

usage_text() {
  printf 'usage: %s [--list] [--help] [--clear-trees] [<id>...]   ids: %s\n' "$0" "$(all_ids | tr '\n' ' ')"
  printf '       %s --grep-shims [<column>...]   only the grep shims; --grep-shims must come first\n' "$0"
  printf '       %s --inputs <guest tree id>...   the pinned files those trees need; --inputs must come first\n' "$0"
  printf 'guest build columns: %s\n' "${GUEST_BUILD_COLUMNS[*]}"
  printf 'module-build columns: %s (6.17-amd64 with GNU coreutils first, which build on an arm64 machine under emulation)\n' "${MODULE_BUILD_COLUMNS[*]}"
}
usage() { usage_text >&2; exit 2; }

list_table() { # pure bash: no external command, so a machine without docker can read it
  local id c cc tree column
  for id in "${inventory[@]}"; do
    if is_guest "$id"; then
      column=$(guest_field "$id" 4)
      printf '%s %s:%s %s %s-buildtree %s %s\n' "$id" "$IMAGE_PREFIX" "$column" \
        "$(column_field "$column" 4)" "$(guest_field "$id" 2)" "$(guest_field "$id" 3)" "$GUEST_PINS"
      continue
    fi
    for c in "${COLUMNS[@]}"; do
      if [ "${c%%|*}" = "$id" ]; then
        IFS='|' read -r _ _ _ cc tree <<<"$c"
        printf '%s %s:%s %s %s\n' "$id" "$IMAGE_PREFIX" "$id" "$cc" "$tree"
      fi
    done
  done
}

list_inputs() { # <guest tree id>...: every pinned file that provisioning the trees here reads,
                # once each, without reading any: "asset <name>" and "input <name>" as the fetch
                # helper names them, and "sha256 <sum> <column> <file name>" for a deb of a
                # column, which downloads_for knows by its URL: fetch looks for it under that file
                # name in the column's _downloads. Not here: what the 2.6.32 column's docker
                # build pulls, and the column a grep shim comes from, which an emulated column needs.
  local id column columns=() url sum
  for id in "$@"; do
    is_guest "$id" || { echo "$id is not a guest-tree id; --inputs takes: $(printf '%s ' "${GUESTS[@]%%|*}")" >&2; exit 1; }
    column=$(guest_field "$id" 4)
    column_ready "$column" || exit 1
    [[ " ${columns[*]} " == *" $column "* ]] || columns+=("$column")
  done
  read_host
  for id in "$@"; do printf 'asset %s-buildtree.tar.xz\n' "$(guest_field "$id" 2)"; done
  clang_debs | while read -r url; do printf 'input %s\n' "$url"; done
  for column in "${columns[@]}"; do
    if url=$(base_tarball "$column"); then printf 'input %s\n' "$url"; fi
    while read -r url sum; do printf 'sha256 %s %s %s\n' "$sum" "$column" "${url##*/}"; done < <(context_pins_for "$column")
  done
}

require() { # <tool> <package>
  command -v "$1" >/dev/null 2>&1 || { echo "$1 is not on PATH; apt install $2 (needed by $0)" >&2; exit 1; }
}

fetch() { # <dir> <url> <sha256>: download once, verify always
  local dir=$1 url=$2 sum=$3 file
  file="$dir/$(basename "$url")"
  mkdir -p "$dir"
  if [ -f "$file" ] && printf '%s  %s\n' "$sum" "$file" | sha256sum -c --quiet - 2>/dev/null; then
    return
  fi
  if [ "${OTTO_KMODCOV_NO_PULL:-}" = 1 ]; then
    echo "$(basename "$url"): not in $dir with its pinned sha256, and OTTO_KMODCOV_NO_PULL=1 refuses any download: copy the mirrored file there first" >&2
    exit 1
  fi
  echo "fetching $url"
  curl -fsSL --retry 3 -o "$file.part" "$url" \
    || { rm -f "$file.part"; echo "$(basename "$url"): could not fetch $url -- a pin has rotted: Ubuntu's pool drops a kernel deb once a newer one supersedes it (every published build stays under https://launchpad.net/ubuntu/+source/linux), and a PPA or kernel.org file can move; re-pin in $0, never skip" >&2; exit 1; }
  if ! printf '%s  %s\n' "$sum" "$file.part" | sha256sum -c --quiet -; then
    rm -f "$file.part"
    echo "$(basename "$url"): sha256 does not match the pin in $0 -- re-pin, never skip" >&2
    exit 1
  fi
  mv "$file.part" "$file"
}

dockerfile_for() { # <id> <base image>: the image recipe on stdout
  case "$1" in
    2.6.32) cat <<EOF
FROM $2
RUN sed -i 's|archive.ubuntu.com|$OLD_RELEASES|g; s|security.ubuntu.com|$OLD_RELEASES|g' /etc/apt/sources.list \\
 && apt-get update \\
 && apt-get install -y --no-install-recommends make module-init-tools libc6-dev binutils libgmp10 libmpc2 libmpfr4 zlib1g \\
 && rm -rf /var/lib/apt/lists/*
COPY *.deb /tmp/debs/
RUN dpkg -i /tmp/debs/*.deb && rm -rf /tmp/debs
EOF
    ;;
    # Not a Dockerfile: the guest build column's recipe text, built by build_amd64_image.
    *-amd64) cat <<EOF
BASE_ID $(base_ids_for "$1")
dpkg -i /ctx/*.deb
EOF
    ;;
    # The same, with the GNU coreutils layer (MODULE_BUILD_COLUMNS) run first.
    *-amd64-gnu) cat <<EOF
BASE_ID $(base_ids_for "$1")
ENV PATH=$GNU_PATH
$GNU_LAYER
dpkg -i /ctx/*.deb
$GNU_CHECK
smoke /usr/bin/env true ${GNU_SMOKE_SECONDS}s
EOF
    ;;
    # libdw1: kbuild from 6.14 on links modules through gendwarfksyms, which needs libdw.so.1.
    *) cat <<EOF
FROM $2
RUN apt-get update \\
 && apt-get install -y --no-install-recommends gcc make kmod libc6-dev libdw1 \\
 && rm -rf /var/lib/apt/lists/*
EOF
    ;;
  esac
}

recipe_for() { # <id>: sha256 of the Dockerfile text plus context_pins_for's lines -- so a
                # headers column's own deb re-pin (tree_pins_for's, not context_pins_for's)
                # leaves its image recipe, and thus its image, alone.
  local id=$1 base result
  base=$(column_field "$id" 3)
  result=$( { dockerfile_for "$id" "$base"; context_pins_for "$id"; } | sha256sum )
  printf '%s\n' "${result%% *}"
}

local_base_id() { # <id>: the pinned base ID docker reports for a loaded base, on stdout;
                    # status 1 with nothing on stdout when neither is loaded under its own ID
  local want got
  for want in $(base_ids_for "$1"); do
    if got=$(docker image inspect --format '{{.Id}}' "$want" 2>/dev/null) && [ "$got" = "$want" ]; then
      printf '%s\n' "$want"; return 0
    fi
    [ -z "$got" ] || FOUND_BASE_ID=$got
  done
  return 1
}

ensure_base() { # <id>: the local ID of the guest build column's base on stdout. Either pinned
                 # ID is accepted (manifest ID on the containerd image store, config ID on the
                 # classic one); anything else is refused, naming both and what was found.
  local id=$1 ids digest
  ids=$(base_ids_for "$id"); ids=${ids/ / or }; digest=$(column_field "$id" 3)
  FOUND_BASE_ID=
  local_base_id "$id" && return 0
  if [ -z "$FOUND_BASE_ID" ]; then
    if [ "${OTTO_KMODCOV_NO_PULL:-}" = 1 ]; then
      echo "$id: base $ids is not loaded and pulling is off: docker load the mirrored base" >&2
      return 1
    fi
    docker pull --platform "$(column_field "$id" 2)" "$digest" >&2
    local_base_id "$id" && return 0
  fi
  echo "$id: the local base is ${FOUND_BASE_ID:-nothing after pulling $digest}, not the pinned $ids" >&2
  return 1
}

build_amd64_image() { # <id> <recipe> <context dir> <base ID>: the guest build column's image,
                       # no Dockerfile, run from the base ID ensure_base resolved
  # The base is named by its full local image ID, which docker never resolves against a
  # registry, and --pull never forbids the pull a missing image would otherwise trigger.
  # The container name is unique per run, so two sessions building the same column never
  # remove each other's container.
  # A -gnu column runs the GNU coreutils layer first, with its PATH, checks after dpkg that no
  # Rust tool link is left, keeps that PATH, and smoke-runs the committed image.
  local id=$1 recipe=$2 ctx=$3 base_id=$4 name status=0 steps='dpkg -i /ctx/*.deb' env=() changes=()
  # The image is committed under a tag of this run's own and takes the shared tag only once
  # it passed: a failed build or smoke removes only that temporary tag, so the shared tag and
  # whatever image it names are never touched.
  name="otto-kmodcov-build-$id-$$-$RANDOM"; begin_temp_tag "$id"
  if [[ "$id" == *-amd64-gnu ]]; then
    steps="$GNU_LAYER && $steps && $GNU_CHECK"
    env=(-e "PATH=$GNU_PATH"); changes=(--change "ENV PATH=$GNU_PATH")
  fi
  local labels=(); mapfile -t labels < <(container_labels)
  docker run --name "$name" "${labels[@]}" --pull never --network none --platform "$(column_field "$id" 2)" \
      "${env[@]}" -v "$ctx:/ctx:ro" "$base_id" sh -c "$steps" \
    && docker commit "${changes[@]}" --change "LABEL otto.kmodcov.recipe=$recipe" \
      --change "$NEUTRAL_LABELS" "$name" "$TEMP_TAG" \
    || status=$?
  docker rm "$name" >/dev/null || true
  if [ "$status" = 0 ] && [[ "$id" == *-amd64-gnu ]] && ! gnu_smoke "$TEMP_TAG"; then status=1; fi
  promote "$IMAGE_PREFIX:$id" "$status" || status=1
  return "$status"
}

# `docker commit` copies the build container's labels into the image, and every container
# started from it would inherit them: emptied, they no longer match a stop path's
# label=key=value filter.
NEUTRAL_LABELS="LABEL otto.kmodcov.run= otto.kmodcov.kernels="

begin_temp_tag() { # <id>: name this run's own temporary tag (TEMP_TAG) before anything
                   # creates it; an interrupt from here on removes it if it exists
  local uuid
  uuid=$(cat /proc/sys/kernel/random/uuid 2>/dev/null) || uuid=$(od -An -N16 -tx1 /dev/urandom | tr -d ' \n')
  TEMP_TAG="$IMAGE_PREFIX:$1-tmp-$uuid"
  trap 'drop_temp_tag; exit 130' INT TERM
}

drop_temp_tag() { # remove TEMP_TAG whenever it exists: a uuid tag only this run can have made
  if [ -n "${TEMP_TAG:-}" ] && docker image inspect "$TEMP_TAG" >/dev/null 2>&1; then
    docker rmi "$TEMP_TAG" >/dev/null 2>&1 || true
  fi
}

promote() { # <shared tag> <status>: on status 0 tag TEMP_TAG's image shared; then remove the
            # temporary tag if it exists (only the tag when promoted, the image this
            # run built when not)
  local status=$2
  if [ "$status" = 0 ]; then docker tag "$TEMP_TAG" "$1" || status=1; fi
  drop_temp_tag
  trap - INT TERM
  return "$status"
}

kernels_digest() { # the first 12 hex digits of the kernels directory's sha256
  local digest
  digest=$(printf '%s' "$ROOT" | sha256sum); printf '%s\n' "${digest:0:12}"
}

container_labels() { # the --label options every container this script starts carries, one
                     # word per line (read with mapfile)
  printf -- '%s\n' --label "otto.kmodcov.kernels=$(kernels_digest)" --label "otto.kmodcov.run=$RUN_ID"
}

gnu_smoke() { # <image>: /usr/bin/env true in the image, bounded; a hang is killed by name
  # Detached, then waited for by a plain `docker wait` under timeout: the waiter dies on TERM
  # even when the container ignores it, so the bound holds; the container is then killed by its
  # name. It is removed with rm -f on every path.
  local image=$1 smoke status=0 code=
  smoke="otto-kmodcov-smoke-$$-$RANDOM"
  local labels=(); mapfile -t labels < <(container_labels)
  if ! docker run -d --name "$smoke" "${labels[@]}" --pull never --network none --platform linux/amd64 \
      "$image" /usr/bin/env true >/dev/null; then
    docker rm -f "$smoke" >/dev/null 2>&1 || true
    echo "$image: could not start /usr/bin/env true in the image; not kept" >&2
    return 1
  fi
  code=$(timeout "$GNU_SMOKE_SECONDS" docker wait "$smoke") || status=$?
  if [ "$status" = 124 ]; then
    docker kill "$smoke" >/dev/null 2>&1 || true
    docker rm -f "$smoke" >/dev/null 2>&1 || true
    echo "$image: /usr/bin/env true did not finish in ${GNU_SMOKE_SECONDS}s: the image hangs under emulation (a Rust tool is still reachable); not kept" >&2
    return 1
  fi
  docker rm -f "$smoke" >/dev/null 2>&1 || true
  if [ "$status" != 0 ] || [ "$code" != 0 ]; then
    echo "$image: /usr/bin/env true failed (exit ${code:-unknown}) in the image; not kept" >&2
    return 1
  fi
}

build_image() { # <id> <recipe>
  local id=$1 recipe=$2 platform base image ctx current url old_id new_id rmi_err base_id
  platform=$(column_field "$id" 2); base=$(column_field "$id" 3); image="$IMAGE_PREFIX:$id"
  # The recipe (computed once in provision() and shared with prepare_tree, so the image and the
  # stamp that names it always agree) is compared against the otto.kmodcov.recipe label the image
  # was built with, never just the tag's presence, so a changed pin rebuilds instead of reading
  # as done.
  if current=$(docker image inspect --format '{{index .Config.Labels "otto.kmodcov.recipe"}}' "$image" 2>/dev/null) \
      && [ "$current" = "$recipe" ]; then
    echo "$image: present"
    return
  fi
  old_id=$(docker image inspect --format '{{.Id}}' "$image" 2>/dev/null) || old_id=
  if [ -n "$old_id" ]; then
    echo "rebuilding $image (recipe changed)"
  else
    echo "building $image from $base ($platform)"
  fi
  ctx="$ROOT/$id/image"; rm -rf "$ctx"; mkdir -p "$ctx"
  while read -r url _; do cp "$ROOT/$id/_downloads/$(basename "$url")" "$ctx/"; done < <(context_pins_for "$id")
  if [[ "$id" == *-amd64 || "$id" == *-amd64-gnu ]]; then
    base_id=$(ensure_base "$id") || exit 1
    build_amd64_image "$id" "$recipe" "$ctx" "$base_id" > "$ROOT/$id/image-build.log" 2>&1 \
      || { tail -30 "$ROOT/$id/image-build.log" >&2; echo "$image: build failed (log: $ROOT/$id/image-build.log)" >&2; exit 1; }
  else
    dockerfile_for "$id" "$base" > "$ctx/Dockerfile"
    local status=0; begin_temp_tag "$id"
    docker build --platform "$platform" --label "otto.kmodcov.recipe=$recipe" -t "$TEMP_TAG" "$ctx" > "$ROOT/$id/image-build.log" 2>&1 \
      || status=$?
    promote "$image" "$status" \
      || { tail -30 "$ROOT/$id/image-build.log" >&2; echo "$image: docker build failed (log: $ROOT/$id/image-build.log)" >&2; exit 1; }
  fi
  # A rebuild retires precisely the id it replaced -- never `docker image prune`, which would
  # also sweep other sessions' dangling images that are not ours to remove. This is the only
  # place the script removes an image it did not build in this run: the one the shared tag
  # named, whose recipe label was stale, once the rebuild has taken the tag.
  if [ -n "$old_id" ]; then
    new_id=$(docker image inspect --format '{{.Id}}' "$image")
    if [ "$new_id" != "$old_id" ]; then
      rmi_err=$(docker rmi "$old_id" 2>&1) \
        || echo "warning: could not remove the previous $image image ($old_id): $rmi_err" >&2
    fi
  fi
}

prep_container() { # <id>: the name of the container that prepares the id's tree, so a stopped
  # run's caller can remove it (killing the docker client does not stop the container). Scoped by
  # the first 12 hex digits of the kernels directory's sha256, so lanes on other kernels
  # directories sharing one docker daemon never meet; tests/e2e/cov/_kmodcov_cells.py computes
  # the same name.
  printf 'otto-kmodcov-prep-%s-%s\n' "$(kernels_digest)" "$1"
}

remove_stale_container() { # <name>: remove a container of that name a stopped run left behind
  if docker container inspect "$1" >/dev/null 2>&1; then
    docker rm -f "$1" >/dev/null || { echo "$1: could not remove the stale container" >&2; exit 1; }
    echo "$1: removed a stale container left by a stopped run" >&2
  fi
}

with_tree_lock() { # <id> <command...>: the command, holding the id's tree lock
  # Never the kernels directory's .kmodcov-stage.lock: the tree stager that runs this script
  # (tests/e2e/cov/_kmodcov_cells.py) holds that one until the script returns. One lock is held
  # at a time, so two runs over the same trees in another order cannot block each other.
  local id=$1 lock="$ROOT/.tree-$1.lock" fd
  shift
  require flock util-linux
  mkdir -p "$ROOT"
  exec {fd}>>"$lock"
  flock -w "$LOCK_SECONDS" "$fd" \
    || { echo "$id: could not lock $lock within ${LOCK_SECONDS}s: another run is provisioning or clearing this tree; this tree was left alone, run again when it is done" >&2; exit "$LOCK_EXIT"; }
  "$@"
  exec {fd}>&-
}

prepare_tree() { # <id> <recipe>: called under with_tree_lock
  local id=$1 recipe=$2 dir tree stamp platform image url downloads tarball release
  local stamped_recipe stamped_tree_hash tree_hash valid
  dir="$ROOT/$id"; tree="$dir/$(column_field "$id" 5)"
  stamp="$dir/.prepared-$(basename "$tree")"
  tree_hash=$(tree_pins_for "$id" | sha256sum); tree_hash=${tree_hash%% *}
  # The stamp (`<release> <recipe> <tree_hash>`, written atomically) is the idempotency proof,
  # and it counts only while everything it asserts still holds: its own content non-empty, both
  # include/config/kernel.release and scripts/mod/modpost still present (the stamp lives beside
  # root/ or src/, so it outlives either being deleted to free space), its recipe field matching
  # the id's CURRENT recipe (so the tree redoes under the compiler it now pairs with), AND its
  # tree_hash field (the sha256 of tree_pins_for's lines) matching the id's CURRENT tree_hash (so
  # a re-pinned headers deb or tarball -- same path, new sha -- redoes the tree instead of
  # leaving the old extraction in place). kernel.release alone lands early on both paths and
  # cannot prove the tree is finished. Anything else -- missing, stale, or no longer backed by
  # those files -- is cleared and redone, stamp removed FIRST (before any rm -rf): the redo's
  # first step (the -generic deb; 2.6.32's modules_prepare reaching modpost) recreates the very
  # two files the post-condition reads, so an interruption partway through the rest of the redo
  # (the _all deb's 15-17k entries; modules_prepare's tail) must never be read back as done.
  valid=0
  if [ -s "$stamp" ] && [ -f "$tree/include/config/kernel.release" ] && [ -f "$tree/scripts/mod/modpost" ]; then
    read -r release stamped_recipe stamped_tree_hash < "$stamp" || true
    if [ "$stamped_recipe" = "$recipe" ] && [ "$stamped_tree_hash" = "$tree_hash" ]; then valid=1; fi
  fi
  if [ "$valid" = 1 ]; then echo "$tree: prepared ($release)"; return; fi
  echo "$tree: no valid stamp; clearing and redoing"
  rm -f "$stamp"
  if [ "$id" = "2.6.32" ]; then
    rm -rf "$dir/src"
    downloads=$(tree_pins_for "$id")
    tarball=${downloads%%$'\n'*}; tarball=${tarball%% *}
    mkdir -p "$dir/src"
    tar -xJf "$dir/_downloads/$(basename "$tarball")" -C "$dir/src"
    platform=$(column_field "$id" 2); image="$IMAGE_PREFIX:$id"
    echo "preparing $tree inside $image (emulated; about a minute)"
    # Mirror-only: the column image must be the one built or loaded here, never pulled.
    local pull=()
    if [ "${OTTO_KMODCOV_NO_PULL:-}" = 1 ]; then pull=(--pull never); fi
    local shim=(); grep_shim_args "$(grep_shim_dir "$id")" shim
    local name; name=$(prep_container "$id")
    remove_stale_container "$name"
    local labels=(); mapfile -t labels < <(container_labels)
    docker run --rm --name "$name" "${labels[@]}" "${pull[@]}" "${shim[@]}" --platform "$platform" --user "$(id -u):$(id -g)" -v "$dir/src:$dir/src" -w "$tree" "$image" \
      make CC=gcc-4.7 HOSTCC=gcc-4.7 defconfig modules_prepare > "$dir/prepare.log" 2>&1 \
      || { tail -30 "$dir/prepare.log" >&2; echo "$tree: modules_prepare failed (log: $dir/prepare.log)" >&2; exit 1; }
  else
    rm -rf "$dir/root"
    mkdir -p "$dir/root"
    while read -r url _; do dpkg -x "$dir/_downloads/$(basename "$url")" "$dir/root"; done < <(tree_pins_for "$id")
  fi
  [ -f "$tree/include/config/kernel.release" ] || { echo "$tree: no include/config/kernel.release after preparation" >&2; exit 1; }
  [ -f "$tree/scripts/mod/modpost" ] || { echo "$tree: no scripts/mod/modpost after preparation" >&2; exit 1; }
  release=$(cat "$tree/include/config/kernel.release")
  printf '%s %s %s\n' "$release" "$recipe" "$tree_hash" > "$stamp.part"
  mv "$stamp.part" "$stamp"
  echo "$tree: prepared ($release)"
}

fetch_pinned() { # <asset|input> <name>: the verified local path, through the fetch helper
  local path
  path=$(python3 -I "$FETCH_HELPER" "$1" "$2") \
    || { echo "$2: not fetched -- it comes only from the release $GUEST_PINS names, verified against its pin there; never skip" >&2; exit 1; }
  printf '%s\n' "$path"
}

release_file() { # <tree>: kbuild's release file (2.6.16 writes .kernelrelease instead)
  if [ -f "$1/include/config/kernel.release" ]; then printf '%s\n' "$1/include/config/kernel.release"
  elif [ -f "$1/.kernelrelease" ]; then printf '%s\n' "$1/.kernelrelease"
  else return 1; fi
}

write_gcov_wrapper() { # <column> <gcov tool>: $ROOT/<tool>-wrapper, the tool run in the column's image
  local column=$1 tool=$2 wrapper platform
  wrapper="$ROOT/$tool-wrapper"; platform=$(column_field "$column" 2)
  mkdir -p "$ROOT"
  cat > "$wrapper.part" <<WRAPPER
#!/bin/sh
# ${tool/-/ }, run in $IMAGE_PREFIX:$column (written by $0), with the working
# directory bind-mounted at its own path so the paths a .gcno names resolve inside too,
# and, read-only, the directory of every absolute file named on the command line (otto
# names a .gcda by its absolute path) and the directory its .gcno link resolves to (otto
# stages the .gcno as a link to the build's own). gcov writes only in its working
# directory. Each directory is mounted once, and one that does not exist is not mounted
# (docker would create it, owned by root).
mounts="-v \$PWD:\$PWD"
seen=" \$PWD "
mount_ro() {
  case "\$seen" in *" \$1 "*) return ;; esac
  [ -d "\$1" ] || return 0
  seen="\$seen\$1 "
  mounts="\$mounts -v \$1:\$1:ro"
}
for arg in "\$@"; do
  case "\$arg" in
    /*)
      mount_ro "\$(dirname "\$arg")"
      notes="\${arg%.gcda}.gcno"
      if [ -L "\$notes" ]; then mount_ro "\$(dirname "\$(readlink -f "\$notes")")"; fi ;;
  esac
done
# The column's grep shim, when provisioning installed one (GREP_SHIM_SOURCE in
# scripts/provision_kmodcov_kernels.sh says why): its files mounted read-only.
GREP_SHIM_FILES="$GREP_SHIM_FILES"
$(declare -f grep_shim_mounts)
shim=\$(grep_shim_mounts $(grep_shim_dir "$column")) || exit 1
mounts="\$mounts \$shim"
# shellcheck disable=SC2086 # each mount is one word: the paths have no spaces
exec docker run --rm --pull never --platform $platform --user "\$(id -u):\$(id -g)" \$mounts -w "\$PWD" $IMAGE_PREFIX:$column $tool "\$@"
WRAPPER
  chmod 0755 "$wrapper.part"
  mv "$wrapper.part" "$wrapper"
  echo "$wrapper: written"
}

grep_shim_dir() { # <column>: where the column's grep shim lives when it has one: a link to the
                  # directory beside it that holds the files (publish_grep_shim)
  printf '%s/%s/grep-shim\n' "$ROOT" "$1"
}

# <shim>: the read-only bind mounts of GREP_SHIM_FILES from the shim, one docker word per line
# (`-v`, then `<shim><file>:<file>:ro`); nothing when the path does not exist. Anything but a
# link is no shim and fails naming the remedy, and so does a shim whose files are not all regular
# (no directory, no link), non-empty and, for a program, executable: a grep that cannot start
# would let kbuild skip genksyms silently again. POSIX sh, because write_gcov_wrapper copies it
# (and GREP_SHIM_FILES) into the wrapper it writes.
grep_shim_mounts() {
  [ -e "$1" ] || [ -L "$1" ] || return 0
  g=${1%/grep-shim}
  if [ ! -L "$1" ]; then
    echo "$1: not a grep shim (it is not a link); remove it by hand, then run scripts/provision_kmodcov_kernels.sh --grep-shims ${g##*/}" >&2
    return 1
  fi
  for f in $GREP_SHIM_FILES; do
    bad=
    if [ -L "$1$f" ] || [ ! -f "$1$f" ]; then bad="is missing or not a regular file"
    elif [ ! -s "$1$f" ]; then bad="is empty"
    else case "$f" in */bin/*) [ -x "$1$f" ] || bad="is not executable" ;; esac
    fi
    if [ -n "$bad" ]; then
      echo "$1: incomplete grep shim ($f $bad); run scripts/provision_kmodcov_kernels.sh --grep-shims ${g##*/}" >&2
      return 1
    fi
  done
  for f in $GREP_SHIM_FILES; do printf -- '-v\n%s:%s:ro\n' "$1$f" "$f"; done
}

grep_shim_args() { # <shim dir> <array name>: grep_shim_mounts into a bash array; exits on a bad shim
  local out
  out=$(grep_shim_mounts "$1") || exit 1
  if [ -n "$out" ]; then mapfile -t "$2" <<<"$out"; fi
}

image_present() { # <image>: 0 when docker has it, 1 when it does not; exits when docker cannot say
  local err
  if err=$(docker image inspect "$1" 2>&1 >/dev/null); then return 0; fi
  case "$err" in *"No such image"*) return 1 ;; esac
  echo "$1: docker image inspect failed: $err" >&2; exit 1
}

# A shim is a link to a generation: a directory beside it, <shim>.<random>, that this script made
# with mktemp -d and marked before publishing it (begin_generation). A launcher reads through the
# link, so it finds the whole old shim or the whole new one. The generation just replaced is kept,
# named in the new one's `previous` file, until the next replacement: a container that was
# starting may have followed the link already.
# Anything else at the shim path, or named by `previous`, is refused before anything is changed
# (check_grep_shim): the script writes only into the directory it has just made.
# Accepted limits: a reader that spans two replacements can lose its generation (a replacement
# happens only when the shim's content changes); a shim is removed at once, with its generations,
# when the image's own grep starts to run; there is no lock between provisioners, so two at the
# same moment can leave an unused generation behind.
SHIM_STAGE="" # this run's generation while it is built and published; the link to it waits at
              # $SHIM_STAGE.link, and publishing takes that link away

# The ownership mark names the directory too, so a copy of a generation does not pass for one.
generation_mark() { printf 'made by scripts/provision_kmodcov_kernels.sh as %s\n' "$1"; } # <name>

begin_generation() { # <shim>: SHIM_STAGE, a new marked directory beside the shim, and the link to it
  local dir
  dir=$(mktemp -d "$1.XXXXXX")
  { chmod 0755 "$dir" && generation_mark "${dir##*/}" > "$dir/.generation" && ln -sT "${dir##*/}" "$dir.link"; } \
    || { rm -rf "$dir"; shim_failed "$dir: could not start a new grep shim; nothing was changed"; }
  SHIM_STAGE=$dir
}

drop_shim_stage() { # on every exit during an install: remove this run's unpublished generation
  # Published once our link has left its temporary path: a reader may be in the generation, even
  # if another run has replaced it since.
  if [ -n "$SHIM_STAGE" ] && [ "$(readlink "$SHIM_STAGE.link")" = "${SHIM_STAGE##*/}" ]; then
    rm -f "$SHIM_STAGE.link"; rm -rf "$SHIM_STAGE"
  fi
}

owns_generation() { # <shim> <name>: 0 when the name is a generation this script made
  local dir="${1%/*}/$2" mark
  case "$2" in ""|*/*) return 1 ;; esac
  [ -d "$dir" ] && [ ! -L "$dir" ] && [ -f "$dir/.generation" ] && [ ! -L "$dir/.generation" ] || return 1
  mark=$(cat "$dir/.generation") || return 1
  [ "$mark" = "$(generation_mark "$2")" ]
}

check_grep_shim() { # <shim>: SHIM_OLD and SHIM_OLDER, the generations the shim names ("" for
                    # none); exits, changing nothing, unless this script made all of it
  local live=$1 bad=""
  SHIM_OLD=""; SHIM_OLDER=""
  [ -e "$live" ] || [ -L "$live" ] || return 0
  if [ ! -L "$live" ] || ! SHIM_OLD=$(readlink "$live") || ! owns_generation "$live" "$SHIM_OLD"; then
    bad="$live: not a grep shim this script made"
  elif [ -L "$live/previous" ] || { [ -e "$live/previous" ] && [ ! -f "$live/previous" ]; }; then
    bad="$live/previous: not a record this script made"
  elif [ -e "$live/previous" ]; then
    SHIM_OLDER=$(cat "$live/previous") || bad="$live/previous: cannot be read"
    # One that is gone was removed by another provisioner, or by hand.
    if [[ "$SHIM_OLDER" != */* ]] && [ ! -e "${live%/*}/$SHIM_OLDER" ] && [ ! -L "${live%/*}/$SHIM_OLDER" ]; then
      SHIM_OLDER=""
    elif [ -z "$bad" ] && ! owns_generation "$live" "$SHIM_OLDER"; then
      bad="$live/previous names ${live%/*}/$SHIM_OLDER, which this script did not make"
    fi
  fi
  [ -z "$bad" ] || shim_failed "$bad; nothing was changed. Remove it by hand when nothing builds in this column, then run --grep-shims again"
}

drop_generation() { # <shim> <name>: remove a generation, if this script made it
  if owns_generation "$1" "$2"; then rm -rf "${1%/*}/${2:?}"; fi
}

publish_grep_shim() { # <shim>: point the shim link at SHIM_STAGE; the path is never absent
  check_grep_shim "$1"
  if [ -n "$SHIM_OLD" ]; then printf '%s\n' "$SHIM_OLD" > "$SHIM_STAGE/previous"; fi
  # -T: over the link itself, never into the directory it names.
  mv -fT "$SHIM_STAGE.link" "$1" || shim_failed "$1: could not publish the new shim; the shim is unchanged"
  if [ "$SHIM_OLDER" != "$SHIM_OLD" ]; then drop_generation "$1" "$SHIM_OLDER"; fi
}

remove_grep_shim() { # <shim>: gone in one unlink, then its generations
  check_grep_shim "$1"
  rm -f "$1"; drop_generation "$1" "$SHIM_OLD"; drop_generation "$1" "$SHIM_OLDER"
}

shim_failed() { # <message>: the shim install stops; its exit trap removes what was not published
  echo "$1" >&2; exit 1
}

shim_run() { # <name> <docker run args...>: bounded, named; a timed-out container is removed
  local name=$1 rc=0 labels=(); shift
  mapfile -t labels < <(container_labels)
  timeout -k 10 "$GREP_PROBE_SECONDS" docker run --rm --name "$name" "${labels[@]}" --pull never --network none "$@" || rc=$?
  if [ "$rc" = 124 ] || [ "$rc" = 137 ]; then docker rm -f "$name" >/dev/null 2>&1 || true; fi
  return "$rc"
}

install_grep_shim() { # <column>: probe the image's grep; shim it only where grep crashes
  local column=$1 image platform shim source file out rc=0 name
  image="$IMAGE_PREFIX:$column"; platform=$(column_field "$column" 2); shim=$(grep_shim_dir "$column")
  # This run's own names: another provisioner of the column never meets, or removes, them.
  name="otto-kmodcov-grep-$(kernels_digest)-$column-$$-$RANDOM"
  image_present "$image" \
    || { echo "$image: not present; provision the column first (nothing about its grep shim changed)" >&2; exit 1; }
  need_platform "$platform" "$column"
  check_grep_shim "$shim"
  # Through sh, never as the container's PID 1: qemu-user's crash kills its own process with
  # SIGSEGV, which PID 1 ignores, so a crashing grep run directly hangs instead of failing.
  # Only GREP_CRASH_STATUS takes the shim. A timeout (124, 137), an interrupted probe (130, 143),
  # docker's own failures (125-127) and every other status are refused and change nothing.
  shim_run "$name-probe" --platform "$platform" "$image" sh -c 'grep --version >/dev/null' >/dev/null 2>&1 || rc=$?
  case "$rc" in
    0)
      if [ -L "$shim" ]; then remove_grep_shim "$shim"; echo "$shim: removed (the image's own grep runs)"; fi
      return 0 ;;
    124|137) echo "$image: the grep probe did not finish in ${GREP_PROBE_SECONDS}s, or was killed; its grep shim is unchanged" >&2; exit 1 ;;
    "$GREP_CRASH_STATUS") ;;
    *) echo "$image: the grep probe failed (docker exit $rc), and only exit $GREP_CRASH_STATUS is the known crash of grep; its grep shim is unchanged" >&2; exit 1 ;;
  esac
  [ "$column" != "$GREP_SHIM_SOURCE" ] \
    || { echo "$image: grep crashes in the image (exit $rc), and it is the grep shim's own source" >&2; exit 1; }
  echo "$image: grep crashes in the image (exit $rc); mounting $GREP_SHIM_SOURCE's grep over it"
  source="$IMAGE_PREFIX:$GREP_SHIM_SOURCE"
  image_present "$source" || ensure_column_image "$GREP_SHIM_SOURCE"
  mkdir -p "${shim%/*}"
  trap drop_shim_stage EXIT; trap 'exit 130' INT TERM
  begin_generation "$shim"
  # cp -L: the library is a link to libpcre.so.3.<minor> in the source image.
  # shellcheck disable=SC2016,SC2086 # expanded by the container's shell; the paths have no spaces
  shim_run "$name-copy" --platform linux/amd64 --user "$(id -u):$(id -g)" -v "$SHIM_STAGE:/out" "$source" \
      sh -c 'set -e; for f in "$@"; do mkdir -p "/out${f%/*}"; cp -L "$f" "/out$f"; done' sh $GREP_SHIM_FILES \
    || shim_failed "$source: could not copy $GREP_SHIM_FILES out of the image"
  out=$(grep_shim_mounts "$SHIM_STAGE.link") || shim_failed "$source: its copied grep is not usable; nothing installed"
  local mounts=(); mapfile -t mounts <<<"$out"
  # The shim must cure the crash for the test kbuild relies on, not just print a version.
  # shellcheck disable=SC2016 # expanded by the container's shell
  shim_run "$name-check" --platform "$platform" "${mounts[@]}" \
      "$image" sh -c 'grep --version >/dev/null && echo __ksymtab | grep -q __ksymtab' >/dev/null 2>&1 \
    || shim_failed "$image: $GREP_SHIM_SOURCE's grep does not run in it either; nothing installed"
  # The same bytes in a shim the launchers accept: keep it in place.
  local same=1
  grep_shim_mounts "$shim" >/dev/null 2>&1 || same=0
  for file in $GREP_SHIM_FILES; do cmp -s "$SHIM_STAGE$file" "$shim$file" || same=0; done
  if [ "$same" = 1 ]; then
    drop_shim_stage
    echo "$shim: unchanged"
  else
    publish_grep_shim "$shim"
    echo "$shim: installed"
  fi
  trap - EXIT INT TERM; SHIM_STAGE=""
}

grep_shims() { # [<column>...]: only the grep shims; no column = every column image present here
  local columns=("$@") column
  require docker docker.io
  if [ ${#columns[@]} -eq 0 ]; then
    for column in "${inventory[@]}" "${GUEST_BUILD_COLUMNS[@]}" "${MODULE_BUILD_COLUMNS[@]}"; do
      is_guest "$column" && continue
      [[ " ${columns[*]} " == *" $column "* ]] && continue
      if image_present "$IMAGE_PREFIX:$column"; then columns+=("$column"); fi
    done
  fi
  for column in "${columns[@]}"; do
    column_field "$column" 1 >/dev/null || { echo "$column is not a column" >&2; exit 1; }
    install_grep_shim "$column"
  done
}

ensure_column_image() { # <column>: the image a guest tree builds in, built once per run
  local column=$1 url sum
  echo "== $IMAGE_PREFIX:$column (a guest tree's compiler)"
  column_ready "$column" || exit 1
  while read -r url sum; do fetch "$ROOT/$column/_downloads" "$url" "$sum"; done < <(context_pins_for "$column")
  build_image "$column" "$(recipe_for "$column")"
}

provision_clang() { # clang 21.1.8 for this machine under $ROOT/clang-21, kept between runs
  local debs dir="$ROOT/$CLANG_DIR_NAME" stamp="$ROOT/.prepared-$CLANG_DIR_NAME" deb paths=() sums="" sum hash lib libs tool
  echo "== clang 21"
  read_host
  mapfile -t debs < <(clang_debs)
  for deb in "${debs[@]}"; do
    paths+=("$(fetch_pinned input "$deb")")
    sum=$(sha256sum "${paths[-1]}"); sums+="${sum%% *} $deb"$'\n'
  done
  hash=$(printf '%s' "$sums" | sha256sum); hash=${hash%% *}
  if [ -s "$stamp" ] && [ "$(cat "$stamp")" = "$hash" ] && [ -x "$dir/usr/lib/llvm-21/bin/clang" ]; then
    echo "$dir: present"; return
  fi
  rm -f "$stamp"; rm -rf "$dir"; mkdir -p "$dir"
  for deb in "${paths[@]}"; do dpkg -x "$deb" "$dir"; done
  [ -x "$dir/usr/lib/llvm-21/bin/clang" ] || { echo "$dir: no usr/lib/llvm-21/bin/clang after unpacking" >&2; exit 1; }
  # clang's RUNPATH is $ORIGIN/../lib, and an installed system finds libLLVM.so.21.1 in
  # /usr/lib/<triplet> through ld.so's cache instead; unpacked here, it must sit in that lib/.
  libs=$(shopt -s nullglob; printf '%s\n' "$dir/usr/lib/$HOST_TRIPLET"/lib*.so.21.1)
  [ -n "$libs" ] || { echo "$dir: no lib*.so.21.1 under usr/lib/$HOST_TRIPLET after unpacking (is a pinned clang package missing?)" >&2; exit 1; }
  while read -r lib; do
    [ -e "$dir/usr/lib/llvm-21/lib/${lib##*/}" ] || ln -s "../../$HOST_TRIPLET/${lib##*/}" "$dir/usr/lib/llvm-21/lib/${lib##*/}"
  done <<<"$libs"
  # Each needs libraries of this machine's own that the packages here do not hold: libxml2 all
  # three, libcurl only llvm-cov.
  for tool in clang ld.lld llvm-cov; do
    "$dir/usr/lib/llvm-21/bin/$tool" --version >/dev/null \
      || { echo "$dir: the unpacked $tool does not run (see the error above)" >&2; exit 1; }
  done
  printf '%s\n' "$hash" > "$stamp.part"; mv "$stamp.part" "$stamp"
  echo "$dir: unpacked ($dir/usr/lib/llvm-21/bin/clang)"
}

GUEST_ARCHIVE="" # this run's private copy of a guest's archive, while it is hashed and unpacked

provision_guest() { with_tree_lock "$1" prepare_guest_tree "$1"; } # <id>

prepare_guest_tree() { # <id>: fetch, verify and unpack the guest's published build tree
  local id=$1 gid dir tree stamp tarball pin sum release rel
  gid=$(guest_field "$id" 2); dir="$ROOT/$id"; tree="$dir/$gid-buildtree"; stamp="$dir/.prepared-$gid-buildtree"
  echo "== $id"
  pin=$(python3 -I "$FETCH_HELPER" pin "$gid-buildtree.tar.xz") \
    || { echo "$id: no pin for the build tree of $gid in $GUEST_PINS" >&2; exit 1; }
  if [ -s "$stamp" ] && rel=$(release_file "$tree") && [ -f "$tree/scripts/mod/modpost" ]; then
    # The stamp byte for byte as this script writes it: stricter than the suite's reading, so
    # nothing kept here is refused there.
    release=$(cat "$rel")
    if printf '%s guest %s\n' "$release" "$pin" | cmp -s - "$stamp"; then
      echo "$tree: prepared ($release)"; return
    fi
  fi
  tarball=$(fetch_pinned asset "$gid-buildtree.tar.xz")
  # The cache is shared by every checkout, and one on other pins may replace the file at any
  # moment: what is hashed and what is unpacked must be one copy nothing else writes.
  mkdir -p "$dir"
  trap 'rm -f "$GUEST_ARCHIVE"' EXIT; trap 'exit 130' INT TERM
  GUEST_ARCHIVE=$(mktemp "$dir/.$gid-buildtree.tar.xz.XXXXXX")
  cp "$tarball" "$GUEST_ARCHIVE"
  sum=$(sha256sum "$GUEST_ARCHIVE"); sum=${sum%% *}
  [ "$sum" = "$pin" ] \
    || { echo "$id: the build tree archive of $gid at $tarball has sha256 $sum, not the pin $pin in $GUEST_PINS (another checkout may have replaced it); nothing was unpacked: run scripts/provision_kmodcov_kernels.sh $id again" >&2; exit 1; }
  echo "$tree: not prepared from the pinned archive; clearing and unpacking"
  rm -f "$stamp"; rm -rf "$tree"
  tar -xJf "$GUEST_ARCHIVE" -C "$dir"
  rm -f "$GUEST_ARCHIVE"; trap - EXIT INT TERM; GUEST_ARCHIVE=""
  rel=$(release_file "$tree") || { echo "$tree: no kernel release file after unpacking" >&2; exit 1; }
  [ -f "$tree/scripts/mod/modpost" ] || { echo "$tree: no scripts/mod/modpost after unpacking" >&2; exit 1; }
  release=$(cat "$rel")
  printf '%s guest %s\n' "$release" "$sum" > "$stamp.part"
  mv "$stamp.part" "$stamp"
  echo "$tree: prepared ($release)"
}

clear_trees() { # <id>...: remove fetched guest trees, stamp first; refuses any other id
  local id
  for id in "$@"; do
    is_guest "$id" || { echo "$id is not a guest-tree id; --clear-trees takes: $(printf '%s ' "${GUESTS[@]%%|*}")" >&2; exit 1; }
  done
  for id in "$@"; do with_tree_lock "$id" clear_guest_tree "$id"; done
}

clear_guest_tree() { # <id>
  local id=$1 gid
  gid=$(guest_field "$id" 2)
  rm -f "$ROOT/$id/.prepared-$gid-buildtree"
  rm -rf "$ROOT/$id/$gid-buildtree"
  # Private archive copies (prepare_guest_tree) of runs killed before their exit trap.
  rm -f "$ROOT/$id/.$gid-buildtree.tar.xz."*
  echo "$ROOT/$id/$gid-buildtree: cleared"
}

provision() { # <id>
  local id=$1 url sum recipe total ctx_n tree_n
  column_ready "$id" || exit 1
  echo "== $id"
  while read -r url sum; do fetch "$ROOT/$id/_downloads" "$url" "$sum"; done < <(downloads_for "$id")
  # Every downloads_for line must belong to exactly one of context_pins_for/tree_pins_for
  # (recipe_for and build_image trust the first; prepare_tree trusts the second): a line that
  # belonged to neither, or to both, would silently drop a file from the image or the tree, or
  # double-count it in the recipe hash.
  total=$(downloads_for "$id" | wc -l); ctx_n=$(context_pins_for "$id" | wc -l); tree_n=$(tree_pins_for "$id" | wc -l)
  [ "$((ctx_n + tree_n))" -eq "$total" ] \
    || { echo "$id: context_pins_for ($ctx_n) + tree_pins_for ($tree_n) != downloads_for ($total) -- every pin line must belong to exactly one" >&2; exit 1; }
  recipe=$(recipe_for "$id")
  build_image "$id" "$recipe"
  install_grep_shim "$id"
  if [ "$(column_field "$id" 5)" != - ]; then with_tree_lock "$id" prepare_tree "$id" "$recipe"; fi
}

main() {
  local ids=() columns=() arg clear=0 column
  # docker takes a relative source of -v as the name of a volume, and mounts an empty one.
  case "$ROOT" in
    /*) ;;
    *) echo "OTTO_KMODCOV_KERNELS_DIR is $ROOT: give an absolute path" >&2; exit 1 ;;
  esac
  if [ "${1:-}" = --grep-shims ]; then shift; grep_shims "$@"; exit 0; fi
  if [ "${1:-}" = --inputs ]; then
    shift
    [ $# -gt 0 ] || usage
    list_inputs "$@"; exit 0
  fi
  for arg in "$@"; do
    case "$arg" in
      --list) list_table; exit 0 ;;
      --clear-trees) clear=1 ;;
      --help) usage_text; exit 0 ;;
      -*) usage ;;
      *) ids+=("$arg") ;;
    esac
  done
  if [ "$clear" = 1 ]; then
    [ ${#ids[@]} -gt 0 ] || usage
    clear_trees "${ids[@]}"; exit 0
  fi
  if [ ${#ids[@]} -eq 0 ]; then
    local resolved
    require python3 python3
    resolved=$(provisionable_ids) || exit 1
    mapfile -t ids <<<"$resolved"
  fi
  for arg in "${ids[@]}"; do
    is_known "$arg" || { echo "$arg is not a kernel id; the set is: $(all_ids | tr '\n' ' ')" >&2; exit 1; }
    # An unpinned guest build column is refused here, before need_platform: an input that
    # is not mirrored is the truer reason it cannot be built.
    column_ready "$arg" || exit 1
    if is_guest "$arg"; then
      column=$(guest_field "$arg" 4)
      column_ready "$column" || exit 1
      # Each distinct column once, in the order its first tree was asked for.
      [[ " ${columns[*]} " == *" $column "* ]] || columns+=("$column")
    fi
  done
  if [ "${PROVISION_DRY_IDS:-}" = 1 ]; then printf '%s\n' "${ids[@]}"; exit 0; fi
  for arg in "${ids[@]}"; do
    column=$arg
    if is_guest "$arg"; then column=$(guest_field "$arg" 4); fi
    need_platform "$(column_field "$column" 2)" "$arg"
  done
  require docker docker.io
  require curl curl
  require sha256sum coreutils
  require dpkg dpkg
  require tar tar
  require xz xz-utils
  if [ ${#columns[@]} -gt 0 ]; then
    require python3 python3
    for column in "${columns[@]}"; do
      write_gcov_wrapper "$column" "$(guest_gcov_of_column "$column")"
    done
    provision_clang
    for column in "${columns[@]}"; do ensure_column_image "$column"; install_grep_shim "$column"; done
  fi
  for arg in "${ids[@]}"; do
    if is_guest "$arg"; then provision_guest "$arg"; else provision "$arg"; fi
  done
  echo "provisioned under $ROOT: ${ids[*]}"
}

# Run only when executed: scripts/build_kmodcov_guest_images.py sources this file for
# recipe_for, and sourcing must never provision anything.
if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
  main "$@"
fi
