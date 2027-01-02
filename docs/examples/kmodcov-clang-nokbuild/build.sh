#!/bin/bash
# Build otto_kmodcov and one instrumented consumer with clang, without kbuild:
# one compile line per file, two hand-written module descriptors, two links,
# and the symbol check modpost would have done. Written for x86_64 and i386
# kernel trees from 2.6.16 to 6.17. An i386 tree keeps its default
# sub-architecture headers in include/asm-i386/mach-default (to 2.6.23),
# include/asm-x86/mach-default (2.6.24 to 2.6.27) or arch/x86/include/asm
# (as 5.15 does); any other i386 tree is refused. Only the default
# sub-architecture is handled: a kernel configured for one with its own
# headers (voyager, visws, numaq, bigsmp, summit, generic, es7000, rdc321x)
# is refused too. The target is the one the tree's autoconf.h configures.
# Adapt the flags in compile() to your own makefiles. NM and READELF name
# the nm and readelf to run (default nm, readelf).
#
#   build.sh --clang <clang> --ld <ld.lld|ld> --kdir <kernel tree>
#            --lib <otto_kmodcov sources> --demo <consumer sources> --out <dir>
#            [--name <consumer module name>] [--vermagic "<the target kernel's exact string>"]
#            [--local <kmodcov_local.h>] [--keep-plt32]
#            [--library-symvers <the loaded library's Module.symvers>]
#            [--cflag <file>.c:<flag>] [--no-coverage <file.c>]
#   test aids only (see below): [--no-versions] [--drop-version <symbol>] [--break-version <symbol>] [--no-export-crcs]
#
# The consumer directory holds kmodcov_begin.c, kmodcov_end.c and the
# module's own .c files; every other .c there is instrumented. Writes
# <out>/otto_kmodcov.ko and <out>/<name>.ko (default otto_kmod_demo); the
# consumer's .gcno files stay in <out>/<name>/ for the report. For an x86_64
# kernel before 4.16, and for every i386 kernel, each .ko's PLT32 relocations
# (R_X86_64_PLT32, R_386_PLT32) are rewritten to PC32 after its last link (the library's plt32_to_pc32.py, run by
# $PYTHON, default python3); --keep-plt32 leaves them as built.
#
# Most modules need neither of these, and each may be given more than once:
# --cflag adds a compiler flag for one source file, named without its
# directory, as kbuild's CFLAGS_<file>.o does, and --no-coverage a source file
# from elsewhere that belongs to the consumer but is not to be measured.
#
# Symbol versions: on a tree configured with CONFIG_MODVERSIONS (its .config
# says so, or its autoconf.h where it has no .config; a tree whose two
# disagree is refused) each module gets the version table modpost would
# have written: one entry for every symbol it takes from elsewhere, and the
# loader's layout symbol first (module_layout where the tree's
# Module.symvers has it, struct_module before). The kernel's CRCs come from
# the tree's Module.symvers, which such a tree must have. Every export of
# the library gets a CRC, the CRC-32 of "<symbol>:<interface n>" (1 where
# that is 0), so a library of the same interface keeps its CRCs whichever
# otto built it, in the form the tree's export macros expect, and
# <out>/Module.symvers lists them in the columns of the tree's own
# Module.symvers. The consumer takes the library's CRCs from that file, or
# from --library-symvers: the Module.symvers of the resident library, which
# must be one this script built for the same interface. It is read before
# anything is written; a CRC there that differs from the library this run
# builds is refused, because this run's library is the one its consumer is
# versioned against. After each last link the CRCs are read back from the
# built module: every export's must be the one intended, the library's CRC
# tables must be where the loader reads them, and every library entry of
# the consumer's table (its extended table where it has one) the library's. A symbol
# name too long for a version entry (56 characters on a 64-bit kernel, 60
# on a 32-bit one) is refused, unless the tree has
# CONFIG_EXTENDED_MODVERSIONS, which takes it in its own tables only. An
# unversioned tree builds as it always did, and ignores --library-symvers.
# OBJCOPY names the objcopy to run (only --no-export-crcs runs it); by
# default the llvm-objcopy beside --clang (found on PATH for a bare name),
# with clang's version suffix (clang-21: llvm-objcopy-21), which reads x86
# objects on any build host, and objcopy where there is none.
#
# Test aids, for building modules the loader must refuse or taint: never
# for a module meant to be used, and only on a tree with CONFIG_MODVERSIONS. --no-versions leaves out the version
# tables, --drop-version <symbol> that symbol's entry, --break-version
# <symbol> gives that entry a wrong CRC, --no-export-crcs builds the library
# with no export CRC table at all: no CRC entries in its descriptor where
# the descriptor carries them, otherwise its __kcrctab and __kcrctab_gpl
# sections renamed away (to .no_kcrctab, .no_kcrctab_gpl) after its last
# link. --drop-version and --break-version may be given more than once.
set -euo pipefail

usage() {
  echo "$1" >&2
  echo "usage: build.sh --clang <clang> --ld <ld> --kdir <kernel tree> --lib <otto_kmodcov sources> --demo <consumer sources> --out <dir> [--name <module>] [--vermagic <string>] [--local <kmodcov_local.h>] [--keep-plt32] [--library-symvers <file>] [--cflag <file>.c:<flag>] [--no-coverage <file.c>]" >&2
  echo "test aids only: [--no-versions] [--drop-version <symbol>] [--break-version <symbol>] [--no-export-crcs]" >&2
  exit 2
}
CLANG='' LD='' KDIR='' LIB='' CONSUMER='' OUT='' NAME=otto_kmod_demo VERMAGIC='' LOCAL='' KEEP_PLT32=''
LIBRARY_SYMVERS='' LIBRARY_SYMVERS_GIVEN='' NO_VERSIONS='' NO_EXPORT_CRCS='' DROP_VERSIONS=() BREAK_VERSIONS=()
CFLAGS_OF=() NO_COVERAGE=()
while [ $# -gt 0 ]; do
  case $1 in
    --keep-plt32 | --no-versions | --no-export-crcs)
      case $1 in
        --keep-plt32) KEEP_PLT32=1 ;;
        --no-versions) NO_VERSIONS=1 ;;
        --no-export-crcs) NO_EXPORT_CRCS=1 ;;
      esac
      shift
      continue
      ;;
  esac
  [ $# -ge 2 ] || usage "$1 needs a value"
  case $1 in
    --clang) CLANG=$2 ;;
    --ld) LD=$2 ;;
    --kdir) KDIR=$2 ;;
    --lib) LIB=$2 ;;
    --demo) CONSUMER=$2 ;;
    --out) OUT=$2 ;;
    --name) NAME=$2 ;;
    --vermagic) VERMAGIC=$2 ;;
    --local) LOCAL=$2 ;;
    --library-symvers) LIBRARY_SYMVERS=$2 LIBRARY_SYMVERS_GIVEN=1 ;;
    --drop-version) DROP_VERSIONS+=("$2") ;;
    --break-version) BREAK_VERSIONS+=("$2") ;;
    --cflag) CFLAGS_OF+=("$2") ;;
    --no-coverage) NO_COVERAGE+=("$2") ;;
    *) usage "unknown argument $1" ;;
  esac
  shift 2
done
for opt in clang:CLANG ld:LD kdir:KDIR lib:LIB demo:CONSUMER out:OUT; do
  var=${opt#*:}
  [ -n "${!var}" ] || usage "missing --${opt%%:*}"
done
for opt in kdir:KDIR lib:LIB demo:CONSUMER; do
  var=${opt#*:}
  [ -d "${!var}" ] || usage "--${opt%%:*} ${!var}: no such directory"
done
[ -z "$LOCAL" ] || [ -f "$LOCAL" ] || usage "--local $LOCAL: no such file"
# Each source is compiled to <its name>.o in one directory, so no two may share a
# name; and a flag for a file that is not compiled would do nothing.
NO_COVERAGE_NAMES=()
for opt in ${NO_COVERAGE[@]+"${NO_COVERAGE[@]}"}; do
  [ -f "$opt" ] || usage "--no-coverage $opt: no such file"
  name=$(basename "$opt")
  [[ $name == ?*.c ]] || usage "--no-coverage $opt: not a .c file"
  if [ -f "$CONSUMER/$name" ] || [ "$name" = "$NAME.c" ] || [ "$name" = "$NAME.mod.c" ]; then
    usage "--no-coverage $opt: the consumer already has an object of that name"
  fi
  for other in ${NO_COVERAGE_NAMES[@]+"${NO_COVERAGE_NAMES[@]}"}; do
    [ "$other" != "$name" ] || usage "--no-coverage $opt: another --no-coverage file has that name"
  done
  NO_COVERAGE_NAMES+=("$name")
done
for opt in ${CFLAGS_OF[@]+"${CFLAGS_OF[@]}"}; do
  name=${opt%%:*} compiled=''
  [[ $name == ?*.c && $name != */* && ${opt#"$name"} == :-?* ]] \
    || usage "--cflag $opt: expected <file>.c:<flag>, the file without a directory"
  for other in kmodcov.c kmodcov_clang.c ${NO_COVERAGE_NAMES[@]+"${NO_COVERAGE_NAMES[@]}"}; do
    [ "$other" != "$name" ] || compiled=1
  done
  [[ ! -f $CONSUMER/$name || $name == *.mod.c ]] || compiled=1
  [ -n "$compiled" ] || usage "--cflag $opt: this script compiles no source file $name"
done
NM=${NM:-nm}
READELF=${READELF:-readelf}
if [ -z "${OBJCOPY:-}" ]; then
  OBJCOPY=objcopy
  clang_path=$(command -v "$CLANG" || echo "$CLANG")
  sibling=$(dirname "$clang_path")/llvm-objcopy
  case $(basename "$clang_path") in clang-*) sibling=$sibling-${clang_path##*/clang-} ;; esac
  [ ! -x "$sibling" ] || OBJCOPY=$sibling
fi
PYTHON=${PYTHON:-python3}
# Every path absolute, so the build does not depend on where it runs from.
KDIR=$(realpath "$KDIR") LIB=$(realpath "$LIB") CONSUMER=$(realpath "$CONSUMER")
OUT=$(realpath -m "$OUT")
[ -z "$LOCAL" ] || LOCAL=$(realpath "$LOCAL")
[ -z "$LIBRARY_SYMVERS" ] || LIBRARY_SYMVERS=$(realpath -m "$LIBRARY_SYMVERS")

# Version magic: where the kernel's names its compiler (2.6.16 does), clang
# cannot take it from the headers, because clang reports itself as gcc 4.2.
if [ -z "$VERMAGIC" ] && grep -q '"gcc-"' "$KDIR/include/linux/vermagic.h"; then
  echo "this kernel's version magic names its compiler; pass --vermagic with the target kernel's exact string, as modinfo -F vermagic prints it for one of that kernel's modules (for example \"2.6.16.62 SMP preempt gcc-4.7\")" >&2
  exit 2
fi

AUTOCONF=$KDIR/include/linux/autoconf.h
[ -f "$AUTOCONF" ] || AUTOCONF=$KDIR/include/generated/autoconf.h
# kernel_config <option>: true when the tree's autoconf.h sets it.
kernel_config() { grep -qE "^#define $1 1"$'\r'"?\$" "$AUTOCONF" 2>/dev/null; }
# tree_config <option>: true when the tree sets it: its .config says so, or
# its autoconf.h where it has no .config. A tree whose .config and
# autoconf.h disagree is refused: it was configured again and not prepared.
tree_config() {
  local in_config=0 in_autoconf=0
  [ -f "$KDIR/.config" ] || { kernel_config "$1"; return; }
  grep -qsE "^$1=y"$'\r'"?\$" "$KDIR/.config" && in_config=1
  kernel_config "$1" && in_autoconf=1
  if [ -f "$AUTOCONF" ] && [ $in_config != $in_autoconf ]; then
    echo "build.sh: $KDIR/.config and $AUTOCONF disagree about $1; prepare the tree again" >&2
    exit 2
  fi
  [ $in_config = 1 ]
}

# Symbol versions: refused before anything is built when the tree cannot
# give its CRCs. The consumer takes the library's from the Module.symvers
# this run writes unless another is given.
VERSIONED=''
if tree_config CONFIG_MODVERSIONS; then
  VERSIONED=1
  if [ ! -f "$KDIR/Module.symvers" ]; then
    echo "build.sh: $KDIR has CONFIG_MODVERSIONS but no Module.symvers" >&2
    exit 2
  fi
  # A given file must exist; without one, the consumer takes the CRCs this
  # run writes, overwriting any file an earlier build left there.
  if [ -n "$LIBRARY_SYMVERS_GIVEN" ] && [ -z "$LIBRARY_SYMVERS" ]; then
    usage "--library-symvers: an empty path"
  fi
  if [ -n "$LIBRARY_SYMVERS_GIVEN" ] && [ ! -f "$LIBRARY_SYMVERS" ]; then
    usage "--library-symvers $LIBRARY_SYMVERS: no such file"
  fi
  [ -n "$LIBRARY_SYMVERS" ] || LIBRARY_SYMVERS=$OUT/Module.symvers
else
  for opt in no-versions:NO_VERSIONS no-export-crcs:NO_EXPORT_CRCS; do
    var=${opt#*:}
    [ -z "${!var}" ] || usage "--${opt%%:*}: the aid needs a tree with CONFIG_MODVERSIONS"
  done
  [ ${#DROP_VERSIONS[@]} = 0 ] || usage "--drop-version: the aid needs a tree with CONFIG_MODVERSIONS"
  [ ${#BREAK_VERSIONS[@]} = 0 ] || usage "--break-version: the aid needs a tree with CONFIG_MODVERSIONS"
fi
# A given resident library's CRCs, read before anything is written: the file
# may be this run's own output, rewritten only once it has passed.
RESIDENT_CRCS=''
if [ -n "$VERSIONED" ] && [ -n "$LIBRARY_SYMVERS_GIVEN" ]; then
  RESIDENT_CRCS=$(cut -f1,2 "$LIBRARY_SYMVERS")
fi

# Target: the one the kernel tree was configured for.
if kernel_config CONFIG_X86_64; then
  ARCH=x86_64 RELOC=R_X86_64 WORD=8
elif kernel_config CONFIG_X86_32; then
  ARCH=i386 RELOC=R_386 WORD=4
else
  echo "$AUTOCONF sets neither CONFIG_X86_32 nor CONFIG_X86_64: this script builds for x86 kernels only" >&2
  exit 2
fi

# Relocations: clang emits R_X86_64_PLT32 for calls, which a kernel before
# 4.16 refuses in a module ("Unknown rela relocation: 4"). A module has no
# PLT and from 4.16 the loader computes the type as R_X86_64_PC32, so
# rewriting the type in the built .ko is exact. On i386 clang's coverage
# calls carry R_386_PLT32, which old i386 kernels refuse ("Unknown
# relocation: 4"); which version first accepts it is not established, so an
# i386 module is always rewritten. The version comes from the tree's
# top-level Makefile; a tree without one is rewritten (harmless).
read -r KVERSION KPATCHLEVEL KSUBLEVEL < <(awk '$1 == "VERSION" && $2 == "=" { v = $3 }
  $1 == "PATCHLEVEL" && $2 == "=" { p = $3 } $1 == "SUBLEVEL" && $2 == "=" { s = $3 }
  END { print v + 0, p + 0, s + 0 }' "$KDIR/Makefile" 2>/dev/null || echo 0 0 0)
if [ -n "$KEEP_PLT32" ]; then
  REWRITE_PLT32=''
  echo "--keep-plt32: ${RELOC}_PLT32 relocations kept as built"
elif [ $ARCH = i386 ]; then
  REWRITE_PLT32=1
  echo "i386: rewriting R_386_PLT32 relocations to R_386_PC32, which is harmless where the kernel accepts them"
elif [ "$KVERSION" -eq 0 ]; then
  REWRITE_PLT32=1
  echo "could not read the kernel version from $KDIR/Makefile; rewriting, which is harmless on 4.16 and later"
elif [ "$KVERSION" -gt 4 ] || { [ "$KVERSION" -eq 4 ] && [ "$KPATCHLEVEL" -ge 16 ]; }; then
  REWRITE_PLT32=''
  echo "kernel $KVERSION.$KPATCHLEVEL loads ${RELOC}_PLT32 as built: no rewrite"
else
  REWRITE_PLT32=1
  echo "kernel $KVERSION.$KPATCHLEVEL is older than 4.16: rewriting ${RELOC}_PLT32 relocations to ${RELOC}_PC32"
fi
if [ -n "$REWRITE_PLT32" ] && ! command -v "$PYTHON" >/dev/null; then
  echo "$PYTHON not found: the PLT32 rewrite needs Python 3.6 or newer (set PYTHON, or pass --keep-plt32 to skip the rewrite)" >&2
  exit 2
fi
# The kernel's own code-generation flags for the target. An i386 kernel
# passes arguments in registers when its Makefile says so: from 2.6.21
# -mregparm=3 -freg-struct-return, in 2.6.20 -mregparm=3, and before that
# -mregparm=3 only with CONFIG_REGPARM. Its mach-default headers are on the
# include path, from include/asm-i386 or include/asm-x86, whichever the tree
# has; a tree with neither is refused.
ARCH_INCLUDE=()
[ -d "$KDIR/arch/x86/include" ] && ARCH_INCLUDE=(-I"$KDIR/arch/x86/include")
# A tree whose headers are split into kernel and user-space (uapi) halves,
# with generated ones beside each, needs them all, in kbuild's order, the
# architecture's first: needed by 3.13 (the oldest tree checked that needs
# it), not needed by 2.6.32, which has no include/uapi.
KERNEL_INCLUDE=(-I"$KDIR/include")
if [ -d "$KDIR/include/uapi" ]; then
  KERNEL_INCLUDE=()
  ARCH_INCLUDE=(-I"$KDIR/arch/x86/include" -I"$KDIR/arch/x86/include/generated" -I"$KDIR/include"
    -I"$KDIR/arch/x86/include/uapi" -I"$KDIR/arch/x86/include/generated/uapi"
    -I"$KDIR/include/uapi" -I"$KDIR/include/generated/uapi")
fi
if [ $ARCH = x86_64 ]; then
  TARGET_FLAGS=(--target=x86_64-linux-gnu -m64 -mcmodel=kernel -mno-red-zone)
  LD_EMULATION=elf_x86_64
else
  TARGET_FLAGS=(--target=i386-linux-gnu -m32 -march=i686 -msoft-float -mstack-alignment=4 -ffreestanding)
  LD_EMULATION=elf_i386
  if [ "$KVERSION" -eq 0 ]; then
    echo "could not read the kernel version from $KDIR/Makefile: cannot tell whether this i386 kernel passes arguments in registers" >&2
    exit 2
  fi
  KCODE=$((KVERSION * 65536 + KPATCHLEVEL * 256 + KSUBLEVEL))
  if [ $KCODE -ge $((2 * 65536 + 6 * 256 + 21)) ]; then
    TARGET_FLAGS+=(-mregparm=3 -freg-struct-return)
  elif [ $KCODE -eq $((2 * 65536 + 6 * 256 + 20)) ] || kernel_config CONFIG_REGPARM; then
    TARGET_FLAGS+=(-mregparm=3)
  fi
  # The kernel's Makefile puts a sub-architecture's own headers before
  # mach-default; the script adds none, so such a kernel is refused.
  for sub in VOYAGER VISWS NUMAQ BIGSMP SUMMIT GENERICARCH ES7000 RDC321X; do
    if kernel_config CONFIG_X86_$sub; then
      echo "this i386 kernel is configured for a sub-architecture with its own headers (CONFIG_X86_$sub): the 32-bit mode handles only the default one (mach-default)" >&2
      exit 2
    fi
  done
  MACH=''
  for d in "$KDIR"/include/asm-i386/mach-default "$KDIR"/include/asm-x86/mach-default; do
    [ -d "$d" ] && MACH=$d
  done
  # A tree that keeps those headers in arch/x86/include/asm with the rest
  # (5.15 keeps mach_timer.h there) needs no directory of its own.
  if [ -n "$MACH" ]; then
    ARCH_INCLUDE+=(-I"$MACH")
  elif [ ! -d "$KDIR/arch/x86/include/asm" ]; then
    echo "none of $KDIR/include/asm-i386/mach-default, $KDIR/include/asm-x86/mach-default and $KDIR/arch/x86/include/asm exists: the 32-bit mode handles only trees with one of them" >&2
    exit 2
  fi
fi

# rewrite_plt32 <ko>: after the module's last link, before anything reads it.
rewrite_plt32() {
  [ -z "$REWRITE_PLT32" ] || "$PYTHON" "$LIB/plt32_to_pc32.py" "$1"
}

LIBOUT=$OUT/otto_kmodcov MODOUT=$OUT/$NAME
mkdir -p "$LIBOUT" "$MODOUT"
if [ -n "$VERSIONED" ]; then : > "$LIBOUT/exports"; fi

# After the configuration, as kbuild does: the header may include the kernel's own.
LOCAL_INCLUDE=()
[ -n "$LOCAL" ] && LOCAL_INCLUDE=(-include "$LOCAL")
# The configuration every unit sees first. A tree with linux/kconfig.h has
# kbuild force-include it: it includes the configuration and defines
# IS_ENABLED, which the headers use: needed by 3.13 (the oldest tree checked
# that needs it), not needed by 2.6.32, which has none.
CONFIG_INCLUDE=(-include "$AUTOCONF")
[ -f "$KDIR/include/linux/kconfig.h" ] && CONFIG_INCLUDE=(-include "$KDIR/include/linux/kconfig.h")
# A tree whose module_param_call still checks the setter against the old
# prototype without const (3.13 and 4.4 do, 5.4 does not) makes a setter
# written for the new one an incompatible function pointer: the gcc of that
# era warns, clang 16 and later refuse it unless told to warn too.
PARAM_FLAGS=()
grep -q __check_old_set_param "$KDIR/include/linux/moduleparam.h" 2>/dev/null \
  && PARAM_FLAGS=(-Wno-error=incompatible-function-pointer-types)

# compile <module name> <output dir> <source.c> [extra flags...]
# The kernel's own flags for a module, KBUILD_MODNAME and KBUILD_BASENAME.
compile() {
  local mod=$1 dir=$2 src=$3 base opt own=()
  shift 3
  base=$(basename "$src" .c)
  for opt in ${CFLAGS_OF[@]+"${CFLAGS_OF[@]}"}; do
    [ "${opt%%:*}" != "$base.c" ] || own+=("${opt#*:}")
  done
  "$CLANG" "${TARGET_FLAGS[@]}" -nostdinc -isystem "$("$CLANG" -print-resource-dir)/include" \
    ${KERNEL_INCLUDE[@]+"${KERNEL_INCLUDE[@]}"} ${ARCH_INCLUDE[@]+"${ARCH_INCLUDE[@]}"} \
    "${CONFIG_INCLUDE[@]}" ${LOCAL_INCLUDE[@]+"${LOCAL_INCLUDE[@]}"} \
    -D__KERNEL__ -DMODULE -O2 \
    -mno-sse -mno-mmx -mno-sse2 -mno-3dnow -fno-pic -fno-common -fno-strict-aliasing \
    -fno-delete-null-pointer-checks -fno-strict-overflow -fno-stack-protector \
    -fno-omit-frame-pointer -fno-optimize-sibling-calls -fno-asynchronous-unwind-tables \
    -Wall -Wundef -Wstrict-prototypes -Wno-trigraphs -Wno-pointer-sign -Wno-format-security \
    -Werror-implicit-function-declaration ${PARAM_FLAGS[@]+"${PARAM_FLAGS[@]}"} \
    "-DKBUILD_STR(s)=#s" "-DKBUILD_BASENAME=KBUILD_STR($base)" "-DKBUILD_MODNAME=KBUILD_STR($mod)" \
    "$@" ${own[@]+"${own[@]}"} -c -o "$dir/$base.o" "$src"
}

# The version magic line of a descriptor: the string given, or the tree's own.
if [ -n "$VERMAGIC" ]; then VM="\"$VERMAGIC\""; else VM=VERMAGIC_STRING; fi
# A tree whose linux/vermagic.h refuses any file but the module loader and
# a descriptor (5.15 does; 5.4 does not) is told, as modpost tells it, that
# the file including it is a descriptor.
DESCRIPTOR_FLAGS=()
grep -qs INCLUDE_VERMAGIC "$KDIR/include/linux/vermagic.h" && DESCRIPTOR_FLAGS=(-DINCLUDE_VERMAGIC)

# --- Symbol versions, on a tree configured with CONFIG_MODVERSIONS.

# crc32 <text>: its CRC-32 (zlib's), as 0x%08x, 1 where that is 0: the
# loader takes a zero CRC for none.
crc32() {
  local LC_ALL=C
  local text=$1 crc=$((0xffffffff)) i j byte
  for ((i = 0; i < ${#text}; i++)); do
    printf -v byte '%d' "'${text:i:1}"
    crc=$((crc ^ (byte & 255)))
    for ((j = 0; j < 8; j++)); do
      if ((crc & 1)); then crc=$(((crc >> 1) ^ 0xedb88320)); else crc=$((crc >> 1)); fi
    done
  done
  crc=$((crc ^ 0xffffffff))
  ((crc)) || crc=1
  printf '0x%08x' $crc
}

# TEMPORARY: files this run made outside its output, removed when it ends,
# whether it succeeds or not.
TEMPORARY=()
trap 'rm -f ${TEMPORARY[@]+"${TEMPORARY[@]}"}' EXIT

# listed_symbols <Module.symvers>...: LISTED names a new temporary file
# holding the symbol of every row of the files, one a line. Run in this
# shell, not a subshell, so the file is removed at exit. cut fails on a
# file it cannot read, and the script with it.
listed_symbols() {
  LISTED=$(mktemp)
  TEMPORARY+=("$LISTED")
  cut -f2 "$@" > "$LISTED"
}

# undefined_symbols <Module.symvers>... -- <object>...: what the objects take
# from elsewhere, one a line, sorted: their undefined symbols less those one
# of them defines globally (a local definition in one object does not
# resolve another's reference) and __this_module, which the descriptor
# defines. A weak reference is an import only where one of the files lists
# the symbol, as modpost versions it; a weak __crc_ reference never is.
undefined_symbols() {
  local files=() listed
  while [ "$1" != -- ]; do files+=("$1"); shift; done
  shift
  listed_symbols "${files[@]}"
  listed=$LISTED
  "$NM" "$@" | awk -v listed_file="$listed" '
    BEGIN {
      while ((got = (getline line < listed_file)) > 0) listed[line] = 1
      if (got < 0) { print "build.sh: cannot read " listed_file > "/dev/stderr"; exit 2 }
    }
    NF == 3 && $2 ~ /^[A-TV-Z]$/ { defined[$3] = 1 }
    NF == 2 && $1 == "U" { undefined[$2] = 1 }
    NF == 2 && ($1 == "w" || $1 == "v") && $2 !~ /^__crc_/ { weak[$2] = 1 }
    END {
      for (s in weak) if (s in listed) undefined[s] = 1
      for (s in undefined) if (!(s in defined) && s != "__this_module") print s
    }' | LC_ALL=C sort
}

# valid_symbol <symbol> <where>: refuses a name that is not a C or
# assembler identifier before it is written into generated source.
valid_symbol() {
  [[ $1 =~ ^[A-Za-z_][A-Za-z0-9_.]*$ ]] && return
  echo "build.sh: refusing the symbol name '$1' ($2): not an identifier" >&2
  exit 1
}

# version_entries <module> <symbols file> <Module.symvers>...: "<crc>\t<symbol>"
# for the layout symbol and each symbol, the first file naming it giving its
# CRC (the first two columns of every layout); the test aids applied.
version_entries() {
  local module=$1 symbols=$2 layout crc sym drop broken
  shift 2
  layout=module_layout
  awk -F'\t' '$2 == "module_layout" { found = 1 } END { exit !found }' "$KDIR/Module.symvers" || layout=struct_module
  { echo "$layout"; cat "$symbols"; } > "$symbols.wanted"
  while read -r sym; do valid_symbol "$sym" "taken by $module"; done < "$symbols.wanted"
  awk -F'\t' -v module="$module" -v files="$*" -v wanted="$symbols.wanted" '
    FILENAME != wanted { if (!($2 in crc)) crc[$2] = $1; next }
    !($1 in crc) { print "build.sh: no CRC for " $1 " (taken by " module ") in " files > "/dev/stderr"; failed = 1; exit 1 }
    { print crc[$1] "\t" $1 }
    END { exit failed }' "$@" "$symbols.wanted" | while IFS=$'\t' read -r crc sym; do
    for drop in ${DROP_VERSIONS[@]+"${DROP_VERSIONS[@]}"}; do
      [ "$sym" != "$drop" ] || continue 2
    done
    for broken in ${BREAK_VERSIONS[@]+"${BREAK_VERSIONS[@]}"}; do
      if [ "$sym" = "$broken" ]; then
        crc=$((crc ^ 0xffffffff))
        ((crc)) || crc=1
        printf -v crc '0x%08x' $crc
      fi
    done
    printf '%s\t%s\n' "$crc" "$sym"
  done
  rm "$symbols.wanted"
}

# versions_basic <entries> <longest name>: the __versions table every era
# reads, one struct modversion_info (64 bytes on either word size) an
# entry; a longer name is left to the extended tables.
versions_basic() {
  echo 'static const struct { unsigned long crc; char name[64 - sizeof(unsigned long)]; } ____versions[]'
  echo '__attribute__((used, section("__versions"))) = {'
  while IFS=$'\t' read -r crc sym; do
    [ ${#sym} -gt "$2" ] || echo "  { $crc, \"$sym\" },"
  done < "$1"
  echo '};'
}

# versions_extended <entries>: the tables a tree with
# CONFIG_EXTENDED_MODVERSIONS reads (6.13 and later), CRCs and names apart.
versions_extended() {
  echo 'static const unsigned int ____version_ext_crcs[]'
  echo '__attribute__((used, section("__version_ext_crcs"))) = {'
  while IFS=$'\t' read -r crc _; do printf '\t%s,\n' "$crc"; done < "$1"
  echo '};'
  echo 'static const char ____version_ext_names[]'
  echo '__attribute__((used, section("__version_ext_names"))) ='
  while IFS=$'\t' read -r _ sym; do printf '\t"%s\\0"\n' "$sym"; done < "$1"
  echo ';'
}

# version_tables <dir> <module> <symbols file> <Module.symvers>...: the
# tables the tree's loader reads, for its descriptor. The basic table
# unless the tree turns it off (a tree that has no CONFIG_BASIC_MODVERSIONS
# always reads it), the extended ones where the tree turns them on. A name
# longer than a basic entry holds (55 characters on a 64-bit kernel, 59 on
# a 32-bit one) is refused where only the basic table is read, as modpost
# refuses it.
version_tables() {
  local entries=$1/$2.versions longest sym extended=''
  shift
  [ -z "$NO_VERSIONS" ] || return 0
  longest=$((64 - WORD - 1))
  if tree_config CONFIG_EXTENDED_MODVERSIONS; then extended=1; fi
  version_entries "$@" > "$entries"
  if [ -z "$extended" ]; then
    while IFS=$'\t' read -r _ sym; do
      if [ ${#sym} -gt $longest ]; then
        echo "build.sh: the symbol $sym (taken by $1) is longer than a version entry holds ($longest characters) and the tree has no CONFIG_EXTENDED_MODVERSIONS" >&2
        exit 1
      fi
    done < "$entries"
  fi
  if tree_config CONFIG_BASIC_MODVERSIONS || ! grep -qs CONFIG_BASIC_MODVERSIONS "$KDIR/.config" "$AUTOCONF"; then
    versions_basic "$entries" $longest
  fi
  if [ -n "$extended" ]; then versions_extended "$entries"; fi
  rm "$entries"
}

# section_of <readelf -S output> <index or name>: "<offset> <size>" of the
# section, in hexadecimal; nothing when there is none.
section_of() {
  awk -v want="$2" 'match($0, /^ *\[ *[0-9]+\] /) {
      head = substr($0, RSTART, RLENGTH); rest = substr($0, RSTART + RLENGTH)
      gsub(/[^0-9]/, "", head); split(rest, f, " ")
      if (head == want || f[1] == want) { print f[4], f[5]; exit }
    }' <<< "$1"
}

# read_le <file> <offset> <count>: the little-endian number there, 0x%08x
# (a CRC fills the low 32 bits of a wider word).
read_le() {
  od -An -v -tu1 -j "$2" -N "$3" "$1" | awk '{ for (i = 1; i <= NF; i++) b[n++] = $i }
    END { v = 0; for (i = (n > 4 ? 3 : n - 1); i >= 0; i--) v = v * 256 + b[i]; printf "0x%08x", v }'
}

# export_crcs_of <ko>: "<crc>\t<symbol>" for each __crc_<symbol> of a built
# module: an absolute symbol's value, or the 32 bits at a defined one.
export_crcs_of() {
  local ko=$1 sections ndx value sym where
  sections=$("$READELF" -S -W "$ko")
  "$READELF" -s -W "$ko" | awk '$8 ~ /^__crc_/ && $4 != "SECTION" { print $7, $2, substr($8, 7) }' \
    | while read -r ndx value sym; do
      if [ "$ndx" = ABS ]; then
        printf '0x%08x\t%s\n' $((16#$value & 0xffffffff)) "$sym"
      elif [[ $ndx =~ ^[0-9]+$ ]]; then
        where=$(section_of "$sections" "$ndx")
        [ -n "$where" ] || continue
        printf '%s\t%s\n' "$(read_le "$ko" $((16#${where%% *} + 16#$value)) 4)" "$sym"
      fi
    done
}

# versions_of <ko>: "<crc>\t<symbol>" for each entry of the version table
# the loader reads in a built module: the extended one alone where its CRC
# section is present, the basic one otherwise.
versions_of() {
  local ko=$1 sections where names
  sections=$("$READELF" -S -W "$ko")
  where=$(section_of "$sections" __versions)
  if [ -n "$where" ] && [ -z "$(section_of "$sections" __version_ext_crcs)" ]; then
    od -An -v -tu1 -j $((16#${where%% *})) -N $((16#${where#* })) "$ko" | awk -v word="$WORD" '
      { for (i = 1; i <= NF; i++) b[n++] = $i }
      END {
        for (e = 0; e + 64 <= n; e += 64) {
          v = 0; for (i = 3; i >= 0; i--) v = v * 256 + b[e + i]
          name = ""; for (i = e + word; i < e + 64 && b[i] != 0; i++) name = name sprintf("%c", b[i])
          printf "0x%08x\t%s\n", v, name
        }
      }'
  fi
  where=$(section_of "$sections" __version_ext_crcs)
  names=$(section_of "$sections" __version_ext_names)
  if [ -n "$where" ]; then
    if [ -z "$names" ]; then
      echo "$(basename "$ko"): __version_ext_crcs without __version_ext_names" >&2
      exit 1
    fi
    if [ $((16#${where#* } % 4)) != 0 ]; then
      echo "$(basename "$ko"): __version_ext_crcs is not a whole number of CRCs" >&2
      exit 1
    fi
    local crcs listed dup count=$((16#${where#* } / 4))
    crcs=$(od -An -v -tu1 -j $((16#${where%% *})) -N $((16#${where#* })) "$ko" \
      | awk '{ for (i = 1; i <= NF; i++) b[n++] = $i }
        END { for (e = 0; e + 4 <= n; e += 4) printf "0x%08x\n", ((b[e + 3] * 256 + b[e + 2]) * 256 + b[e + 1]) * 256 + b[e] }')
    # One NUL-terminated name per CRC, by position (an empty name keeps its
    # place), then at most the one NUL that ends the C string literal. Each
    # name is printed after a "=", so an empty one survives the capture.
    listed=$(od -An -v -tu1 -j $((16#${names%% *})) -N $((16#${names#* })) "$ko" \
      | awk -v count=$count -v ko="$(basename "$ko")" '
        { for (i = 1; i <= NF; i++) b[n++] = $i + 0 }
        END {
          at = 0
          for (k = 0; k < count; k++) {
            name = ""
            while (at < n && b[at] != 0) name = name sprintf("%c", b[at++])
            if (at >= n) { print ko ": the extended tables hold fewer than " count " names" > "/dev/stderr"; exit 1 }
            at++
            print "=" name
          }
          if (n - at > 1 || (n - at == 1 && b[at] != 0)) {
            print ko ": the extended tables hold more than " count " names" > "/dev/stderr"; exit 1
          }
        }') || exit 1
    dup=$(awk '$0 != "=" && seen[$0]++ { print substr($0, 2); exit }' <<< "$listed")
    if [ -n "$dup" ]; then
      echo "$(basename "$ko"): the extended tables name $dup twice" >&2
      exit 1
    fi
    [ "$count" = 0 ] || paste <(echo "$crcs") <(echo "$listed") | sed 's/\t=/\t/'
  fi
}

# check_library_crcs: every export of the built library has the CRC this
# run gave it.
check_library_crcs() {
  local found crc sym got
  found=$(export_crcs_of "$OUT/otto_kmodcov.ko")
  while IFS=$'\t' read -r crc sym _; do
    got=$(awk -F'\t' -v s="$sym" '$2 == s { print $1; exit }' <<< "$found")
    if [ -z "$got" ]; then
      echo "otto_kmodcov.ko: the export $sym has no CRC" >&2
      exit 1
    elif [ "$got" != "$crc" ]; then
      echo "otto_kmodcov.ko: the export $sym has the CRC $got, not $crc" >&2
      exit 1
    fi
  done < "$LIBOUT/export.crcs"
}

# check_crc_tables: the loader reads an export's CRC from the __kcrctab
# table of its license (__kcrctab_gpl for EXPORT_SYMBOL_GPL), one entry per
# export of the matching __ksymtab, in step with it. So each table must be
# in the linked library with exactly one entry per export of its license:
# 4 bytes for a relative CRC, where the descriptor writes the CRCs, and for
# an absolute __crc_ symbol where the tree's export.h stores it with an
# assembler .long; an unsigned long for an absolute one otherwise. Where
# the descriptor writes the CRCs each label must sit in its export's table.
check_crc_tables() {
  local sections symbols kind sec n where size width=4 ndx sym label
  if [ "$CRC_ERA" = absolute ] \
    && ! grep -qsE '\.long[[:space:]]+__crc_' "$KDIR/include/linux/export.h"; then
    width=$WORD
  fi
  sections=$("$READELF" -S -W "$OUT/otto_kmodcov.ko")
  for kind in EXPORT_SYMBOL EXPORT_SYMBOL_GPL; do
    sec=__kcrctab
    [ $kind = EXPORT_SYMBOL ] || sec=__kcrctab_gpl
    n=$(awk -F'\t' -v k=$kind '$3 == k' "$LIBOUT/export.crcs" | wc -l)
    [ "$n" -gt 0 ] || continue
    where=$(section_of "$sections" $sec)
    if [ -z "$where" ]; then
      echo "otto_kmodcov.ko: $n $kind export(s) but no $sec section for the loader to read their CRCs from" >&2
      exit 1
    fi
    size=$((16#${where#* }))
    if [ $size != $((n * width)) ]; then
      echo "otto_kmodcov.ko: $sec holds $size bytes, not $((n * width)) ($n $kind export(s) of $width bytes)" >&2
      exit 1
    fi
  done
  [ "$CRC_ERA" = descriptor ] || return 0
  symbols=$("$READELF" -s -W "$OUT/otto_kmodcov.ko")
  while IFS=$'\t' read -r _ sym kind; do
    sec=__kcrctab
    [ "$kind" = EXPORT_SYMBOL ] || sec=__kcrctab_gpl
    ndx=$(awk -v s="__crc_$sym" '$8 == s && $4 != "SECTION" { print $7; exit }' <<< "$symbols")
    label=$(awk -v want="$ndx" 'match($0, /^ *\[ *[0-9]+\] /) {
        head = substr($0, RSTART, RLENGTH); gsub(/[^0-9]/, "", head)
        if (head == want) { split(substr($0, RSTART + RLENGTH), f, " "); print f[1]; exit } }' <<< "$sections")
    if [ "$label" != "$sec" ]; then
      echo "otto_kmodcov.ko: the CRC of $sym sits in ${label:-no section}, not $sec" >&2
      exit 1
    fi
  done < "$LIBOUT/export.crcs"
}

# check_consumer_versions: every symbol the consumer takes from the library
# has the library's CRC in the built module's tables, but those a test aid
# drops or breaks.
check_consumer_versions() {
  local found sym want got aid
  found=$(versions_of "$OUT/$NAME.ko")
  while read -r sym; do
    want=$(awk -F'\t' -v s="$sym" '$2 == s { print $1; exit }' "$LIBRARY_SYMVERS")
    [ -n "$want" ] || continue
    for aid in ${DROP_VERSIONS[@]+"${DROP_VERSIONS[@]}"} ${BREAK_VERSIONS[@]+"${BREAK_VERSIONS[@]}"}; do
      [ "$sym" != "$aid" ] || continue 2
    done
    got=$(awk -F'\t' -v s="$sym" '$2 == s { print $1; exit }' <<< "$found")
    if [ -z "$got" ]; then
      echo "$NAME.ko: no version entry for $sym, which otto_kmodcov exports" >&2
      exit 1
    elif [ "$got" != "$want" ]; then
      echo "$NAME.ko: the version entry for $sym is $got, but otto_kmodcov's CRC is $want" >&2
      exit 1
    fi
  done < "$MODOUT/undefined"
}

# check_module_versions <ko> <Module.symvers>...: every symbol the linked
# module still takes from elsewhere has an entry in its version table: each
# strong reference, and each weak one the files list. A weak __crc_
# reference and a weak symbol nobody exports need none; neither does a
# symbol a test aid drops.
check_module_versions() {
  local ko=$1 found sym aid undefined listed imports
  shift
  found=$(versions_of "$ko" | cut -f2)
  listed_symbols "$@"
  listed=$LISTED
  # Captured, not piped, so a failing nm fails the script.
  undefined=$("$NM" -u "$ko")
  imports=$(awk -v listed_file="$listed" '
    BEGIN {
      while ((got = (getline line < listed_file)) > 0) listed[line] = 1
      if (got < 0) { print "build.sh: cannot read " listed_file > "/dev/stderr"; exit 2 }
    }
    $1 == "U" { print $2 }
    ($1 == "w" || $1 == "v") && $2 !~ /^__crc_/ && ($2 in listed) { print $2 }' <<< "$undefined")
  while read -r sym; do
    [ -n "$sym" ] || continue
    for aid in ${DROP_VERSIONS[@]+"${DROP_VERSIONS[@]}"}; do
      [ "$sym" != "$aid" ] || continue 2
    done
    if ! grep -qxF "$sym" <<< "$found"; then
      echo "$(basename "$ko"): no version entry for $sym" >&2
      exit 1
    fi
  done <<< "$imports"
}

# The library's exports, "<symbol>\tEXPORT_SYMBOL[_GPL]" a line, into
# $LIBOUT/exports. Where the export records were read for the descriptor's
# export table the licenses came from them; otherwise each __ksymtab_<name>
# symbol's section names the license (__ksymtab_gpl or ___ksymtab_gpl+<name>).
library_exports() {
  local obj sections
  [ -s "$LIBOUT/exports" ] && return
  for obj in "$LIBOUT/kmodcov.o" "$LIBOUT/kmodcov_clang.o"; do
    sections=$("$READELF" -S -W "$obj")
    "$READELF" -s -W "$obj" | awk -v sections="$sections" '
      BEGIN {
        n = split(sections, line, "\n")
        for (i = 1; i <= n; i++) if (match(line[i], /^ *\[ *[0-9]+\] [^ ]+/)) {
          s = substr(line[i], RSTART, RLENGTH); sub(/^ *\[ */, "", s)
          index_ = s; sub(/\].*/, "", index_); name = s; sub(/^[0-9]+\] /, "", name)
          section[index_] = name
        }
      }
      $4 != "SECTION" && $8 ~ /^__ksymtab_/ && $8 != "__ksymtab_strings" && $7 ~ /^[0-9]+$/ \
        && section[$7] ~ /^_+ksymtab/ {
        print substr($8, 11) "\tEXPORT_SYMBOL" (section[$7] ~ /ksymtab_gpl/ ? "_GPL" : "")
      }'
  done > "$LIBOUT/exports"
}

# The three forms an export's CRC takes, one function per era. Each reads
# "<crc>\t<symbol>\t<kind>" lines.
# Up to 5.18 without CONFIG_MODULE_REL_CRCS: the export macro stores the
# address of a weak __crc_<symbol>, which genksyms and the linker normally
# define; here the library's last link defines it as an absolute symbol.
export_crcs_absolute() {
  local crc sym
  while IFS=$'\t' read -r crc sym _; do DEFSYM+=(--defsym "__crc_$sym=$crc"); done
}
# With CONFIG_MODULE_REL_CRCS (4.10 to 5.18, on architectures that select
# it): the table holds a 32-bit PC-relative reference to __crc_<symbol>,
# a data object holding the CRC, which the descriptor defines.
export_crcs_relative() {
  local crc sym
  while IFS=$'\t' read -r crc sym _; do
    printf 'asm(".section \\".rodata\\", \\"a\\"\\n.globl __crc_%s\\n.balign 4\\n__crc_%s:\\n.long %s\\n.previous\\n");\n' \
      "$sym" "$sym" "$crc"
  done >> "$LIBOUT/otto_kmodcov.mod.c"
}
# From 5.19 (linux/export-internal.h defines SYMBOL_CRC): the export macro
# emits no CRC and the descriptor carries the table, as modpost writes it.
export_crcs_descriptor() {
  local crc sym kind sec
  grep -qx '#include <linux/export-internal.h>' "$LIBOUT/otto_kmodcov.mod.c" \
    || echo '#include <linux/export-internal.h>' >> "$LIBOUT/otto_kmodcov.mod.c"
  while IFS=$'\t' read -r crc sym kind; do
    sec=''
    [ "$kind" != EXPORT_SYMBOL_GPL ] || sec=_gpl
    echo "SYMBOL_CRC($sym, $crc, \"$sec\");"
  done >> "$LIBOUT/otto_kmodcov.mod.c"
}

# symvers_row <crc> <symbol> <kind>: a row of <out>/Module.symvers in the
# columns of the tree's own: crc, symbol, module (three columns on 2.6.16);
# the export kind after them (four columns on 2.6.25); a namespace third
# (5.4 to 5.9) or last (from 5.10, and distribution 5.4 kernels that took
# the change).
symvers_row() {
  case $SYMVERS_COLUMNS in
    3) printf '%s\t%s\totto_kmodcov\n' "$1" "$2" ;;
    4) printf '%s\t%s\totto_kmodcov\t%s\n' "$1" "$2" "$3" ;;
    namespace-third) printf '%s\t%s\t\totto_kmodcov\t%s\n' "$1" "$2" "$3" ;;
    *) printf '%s\t%s\totto_kmodcov\t%s\t\n' "$1" "$2" "$3" ;;
  esac
}

# library_versions: the library's export CRCs, its <out>/Module.symvers and
# its descriptor's version tables. Run once the library's objects and the
# start of its descriptor exist, before the descriptor is compiled.
library_versions() {
  local tag crcs sym kind crc given
  # The interface number of the version tag; read to the end, for the reason
  # given at the version tag check below.
  tag=$(tr '\0' '\n' < "$LIBOUT/kmodcov.o" | awk '/^version=.*\+kmodcov[0-9]+$/ && tag == "" {
    tag = $0; sub(/.*\+kmodcov/, "", tag) } END { print tag }')
  if [ -z "$tag" ]; then
    echo "$LIBOUT/kmodcov.o has no version=<otto version>+kmodcov<n> tag to version its exports with" >&2
    exit 1
  fi
  library_exports
  while IFS=$'\t' read -r sym _; do
    valid_symbol "$sym" "exported by otto_kmodcov"
    if awk -F'\t' -v s="$sym" '$2 == s { found = 1 } END { exit !found }' "$KDIR/Module.symvers"; then
      echo "build.sh: otto_kmodcov exports $sym, which $KDIR/Module.symvers already lists" >&2
      exit 1
    fi
  done < "$LIBOUT/exports"
  crcs=$LIBOUT/export.crcs
  LC_ALL=C sort -u "$LIBOUT/exports" | while IFS=$'\t' read -r sym kind; do
    printf '%s\t%s\t%s\n' "$(crc32 "$sym:$tag")" "$sym" "$kind"
  done > "$crcs"
  # A given resident library's Module.symvers, as read before this run wrote
  # anything, must list every export of the library built here at its CRC.
  if [ -n "$LIBRARY_SYMVERS_GIVEN" ]; then
    while IFS=$'\t' read -r crc sym _; do
      given=$(awk -F'\t' -v s="$sym" '$2 == s { print $1; exit }' <<< "$RESIDENT_CRCS")
      if [ -z "$given" ]; then
        echo "build.sh: $LIBRARY_SYMVERS lists no CRC for $sym, which this run's library exports" >&2
        exit 1
      elif [ "$given" != "$crc" ]; then
        echo "build.sh: $LIBRARY_SYMVERS gives $sym the CRC $given; this run's library has $crc (a library built by kbuild, or for another interface)" >&2
        exit 1
      fi
    done < "$crcs"
  fi
  SYMVERS_COLUMNS=$(awk -F'\t' 'NR == 1 { if (NF <= 3) print 3; else if (NF == 4) print 4
    else if ($4 ~ /^EXPORT_/) print "namespace-last"; else print "namespace-third"; exit }' "$KDIR/Module.symvers")
  while IFS=$'\t' read -r crc sym kind; do symvers_row "$crc" "$sym" "$kind"; done < "$crcs" > "$OUT/Module.symvers"
  if grep -qs SYMBOL_CRC "$KDIR/include/linux/export-internal.h"; then
    CRC_ERA=descriptor
  elif tree_config CONFIG_MODULE_REL_CRCS; then
    CRC_ERA=relative
  else
    CRC_ERA=absolute
  fi
  [ -n "$NO_EXPORT_CRCS" ] || "export_crcs_$CRC_ERA" < "$crcs"
  undefined_symbols "$KDIR/Module.symvers" -- "$LIBOUT/kmodcov.o" "$LIBOUT/kmodcov_clang.o" > "$LIBOUT/undefined"
  version_tables "$LIBOUT" otto_kmodcov "$LIBOUT/undefined" "$KDIR/Module.symvers" >> "$LIBOUT/otto_kmodcov.mod.c"
}

# --- The library: kmodcov.c and the clang backend, no coverage flags.
compile otto_kmodcov "$LIBOUT" "$LIB/kmodcov.c"
compile otto_kmodcov "$LIBOUT" "$LIB/kmodcov_clang.c"

# Its descriptor (what modpost would have written). The library has no init
# or exit routine, so this names neither.
cat > "$LIBOUT/otto_kmodcov.mod.c" <<EOF
#include <linux/module.h>
#include <linux/vermagic.h>
#include <linux/compiler.h>
MODULE_INFO(vermagic, $VM);
struct module __this_module
__attribute__((section(".gnu.linkonce.this_module"))) = {
 .name = KBUILD_MODNAME,
#ifdef MODULE_ARCH_INIT
 .arch = MODULE_ARCH_INIT,
#endif
};
static const char __module_depends[]
__attribute__((used, section(".modinfo"))) = "depends=";
EOF
# Where linux/export-internal.h defines KSYMTAB_FUNC, EXPORT_SYMBOL only
# records an export in .export_symbol (at the label __export_symbol_<name>:
# the license, then the namespace) and the descriptor carries the export
# table (6.17 does; 5.15 has no linux/export-internal.h). The table is
# written here from those records.
# The table is built apart and appended only once every record is read, so
# an unknown license leaves the descriptor as it was.
if grep -qs KSYMTAB_FUNC "$KDIR/include/linux/export-internal.h"; then
  TABLE=$LIBOUT/otto_kmodcov.exports.part
  echo '#include <linux/export-internal.h>' > "$TABLE"
  for obj in "$LIBOUT/kmodcov.o" "$LIBOUT/kmodcov_clang.o"; do
    headers=$("$READELF" -S -W "$obj")
    section=$(sed -n 's/^ *\[ *[0-9]*\] \.export_symbol  *[A-Z]*  *[0-9a-f]*  *\([0-9a-f]*\) .*/\1/p' <<< "$headers")
    [ -n "$section" ] || continue
    symbols=$("$NM" "$obj")
    while read -r value _ label; do
      case $label in __export_symbol_*) ;; *) continue ;; esac
      sym=${label#__export_symbol_}
      record=$(dd if="$obj" bs=1 skip=$((16#$section + 16#$value)) count=256 2>/dev/null | tr '\0' '\n')
      { read -r license || license=''; read -r ns || ns=''; } <<< "$record"
      case $license in
        GPL) sec=_gpl ;;
        '') sec='' ;;
        *)
          echo "$obj: unknown license '$license' for the export $sym" >&2
          exit 1
          ;;
      esac
      kind=DATA
      grep -qE "^[0-9a-f]+ [Tt] $sym\$" <<< "$symbols" && kind=FUNC
      echo "KSYMTAB_$kind($sym, \"$sec\", \"$ns\");" >> "$TABLE"
      [ -z "$VERSIONED" ] || printf '%s\tEXPORT_SYMBOL%s\n' "$sym" "${sec^^}" >> "$LIBOUT/exports"
    done <<< "$symbols"
  done
  cat "$TABLE" >> "$LIBOUT/otto_kmodcov.mod.c"
  rm "$TABLE"
fi
DEFSYM=()
if [ -n "$VERSIONED" ]; then library_versions; fi
compile otto_kmodcov "$LIBOUT" "$LIBOUT/otto_kmodcov.mod.c" ${DESCRIPTOR_FLAGS[@]+"${DESCRIPTOR_FLAGS[@]}"}
# A tree whose exports sit in one section per symbol (___ksymtab+<name>)
# merges them into the tables the loader reads (__ksymtab, __ksymtab_gpl)
# with its module linker script at each module's last link, as kbuild does:
# 3.13, 4.4 and 5.4 name it scripts/module-common.lds, 5.15 and 6.17
# scripts/module.lds. 2.6.32's merges no export and is not needed.
MODULE_LDS=()
for lds in "$KDIR/scripts/module.lds" "$KDIR/scripts/module-common.lds"; do
  if grep -qs '___ksymtab' "$lds"; then
    MODULE_LDS=(-T "$lds")
    break
  fi
done
"$LD" -m $LD_EMULATION -r ${DEFSYM[@]+"${DEFSYM[@]}"} ${MODULE_LDS[@]+"${MODULE_LDS[@]}"} -o "$OUT/otto_kmodcov.ko" \
  "$LIBOUT/kmodcov.o" "$LIBOUT/kmodcov_clang.o" "$LIBOUT/otto_kmodcov.mod.o"
if [ -n "$VERSIONED" ]; then
  if [ -z "$NO_EXPORT_CRCS" ]; then
    check_library_crcs
    check_crc_tables
  fi
  [ -n "$NO_VERSIONS" ] || check_module_versions "$OUT/otto_kmodcov.ko" "$KDIR/Module.symvers"
  if [ -n "$NO_EXPORT_CRCS" ] && [ "$CRC_ERA" != descriptor ]; then
    if ! "$OBJCOPY" --rename-section __kcrctab=.no_kcrctab --rename-section __kcrctab_gpl=.no_kcrctab_gpl "$OUT/otto_kmodcov.ko"; then
      echo "$OBJCOPY could not rename otto_kmodcov.ko's CRC tables; set OBJCOPY to an objcopy that reads $ARCH objects (llvm-objcopy, or a cross binutils objcopy)" >&2
      exit 1
    fi
  fi
fi
rewrite_plt32 "$OUT/otto_kmodcov.ko"

# otto reads the library's version tag and refuses a library without it.
# grep -c reads to the end: grep -q would stop at the tag and, under
# pipefail, tr's write into the closed pipe would fail a large module.
tr '\0' '\n' < "$OUT/otto_kmodcov.ko" | grep -c '^version=.*+kmodcov[0-9]' >/dev/null \
  || { echo "otto_kmodcov.ko has no version=<otto version>+kmodcov<n> tag" >&2; exit 1; }

# --- The consumer: the sentinels without coverage flags, each unit with them.
# clang records a source path relative to its compilation directory (by
# default the directory this script runs from) when the source lies under
# it; with "/" as that directory every .gcno names its source absolutely.
COVERAGE_FLAGS=(-fprofile-arcs -ftest-coverage -fdebug-compilation-dir=/)
compile "$NAME" "$MODOUT" "$CONSUMER/kmodcov_begin.c" -I"$LIB"
compile "$NAME" "$MODOUT" "$CONSUMER/kmodcov_end.c" -I"$LIB"
UNIT_OBJS=()
for unit in "$CONSUMER"/*.c; do
  case $(basename "$unit") in kmodcov_begin.c | kmodcov_end.c | *.mod.c) continue ;; esac
  compile "$NAME" "$MODOUT" "$unit" -I"$LIB" "${COVERAGE_FLAGS[@]}" # .gcno lands beside the .o
  UNIT_OBJS+=("$MODOUT/$(basename "$unit" .c).o")
done
for unit in ${NO_COVERAGE[@]+"${NO_COVERAGE[@]}"}; do
  compile "$NAME" "$MODOUT" "$(realpath "$unit")" -I"$LIB"
  UNIT_OBJS+=("$MODOUT/$(basename "$unit" .c).o")
done

cat > "$MODOUT/$NAME.mod.c" <<EOF
#include <linux/module.h>
#include <linux/vermagic.h>
#include <linux/compiler.h>
MODULE_INFO(vermagic, $VM);
struct module __this_module
__attribute__((section(".gnu.linkonce.this_module"))) = {
 .name = KBUILD_MODNAME,
 .init = init_module,
#ifdef CONFIG_MODULE_UNLOAD
 .exit = cleanup_module,
#endif
#ifdef MODULE_ARCH_INIT
 .arch = MODULE_ARCH_INIT,
#endif
};
static const char __module_depends[]
__attribute__((used, section(".modinfo"))) = "depends=otto_kmodcov";
EOF
if [ -n "$VERSIONED" ]; then
  if [ ! -f "$LIBRARY_SYMVERS" ]; then
    echo "build.sh: --library-symvers $LIBRARY_SYMVERS: no such file" >&2
    exit 2
  fi
  undefined_symbols "$KDIR/Module.symvers" "$LIBRARY_SYMVERS" -- \
    "$MODOUT/kmodcov_begin.o" ${UNIT_OBJS[@]+"${UNIT_OBJS[@]}"} "$MODOUT/kmodcov_end.o" > "$MODOUT/undefined"
  version_tables "$MODOUT" "$NAME" "$MODOUT/undefined" "$KDIR/Module.symvers" "$LIBRARY_SYMVERS" >> "$MODOUT/$NAME.mod.c"
fi
compile "$NAME" "$MODOUT" "$MODOUT/$NAME.mod.c" ${DESCRIPTOR_FLAGS[@]+"${DESCRIPTOR_FLAGS[@]}"}

# Begin sentinel first, end sentinel last: they bracket the constructors
# otto_kmodcov walks. Then the descriptor, in a second link.
"$LD" -m $LD_EMULATION -r -T "$LIB/kmodcov.lds" -o "$MODOUT/$NAME.o" "$MODOUT/kmodcov_begin.o" ${UNIT_OBJS[@]+"${UNIT_OBJS[@]}"} "$MODOUT/kmodcov_end.o"
"$LD" -m $LD_EMULATION -r ${MODULE_LDS[@]+"${MODULE_LDS[@]}"} -o "$OUT/$NAME.ko" "$MODOUT/$NAME.o" "$MODOUT/$NAME.mod.o"
if [ -n "$VERSIONED" ] && [ -z "$NO_VERSIONS" ]; then
  check_consumer_versions
  check_module_versions "$OUT/$NAME.ko" "$KDIR/Module.symvers" "$LIBRARY_SYMVERS"
fi
rewrite_plt32 "$OUT/$NAME.ko"

# --- The symbol check modpost would have done: every undefined symbol is
# exported by the kernel or, for the consumer, by otto_kmodcov.
if [ -f "$KDIR/Module.symvers" ]; then
  cut -f2 "$KDIR/Module.symvers" > "$OUT/kernel.exports"
else
  sed -n 's/^.* __ksymtab_//p' "$KDIR/System.map" > "$OUT/kernel.exports"
fi
"$NM" "$OUT/otto_kmodcov.ko" | sed -n 's/^.* __ksymtab_//p' > "$OUT/otto_kmodcov.exports"
check() { # <ko> <export lists...>
  local ko=$1 sym undefined
  shift
  # Captured, not piped, so a failing nm fails the script. A weak undefined
  # symbol nobody exports is accepted, as modpost accepts it: the loader
  # leaves it at 0.
  undefined=$("$NM" -u "$ko")
  while read -r sym; do
    [ -n "$sym" ] || continue
    grep -qxF "$sym" "$@" || {
      echo "undefined symbol $sym in $(basename "$ko") is exported by neither the kernel nor otto_kmodcov" >&2
      exit 1
    }
  done < <(awk '$1 != "w" && $1 != "v" {print $2}' <<< "$undefined")
}
# The loader reads the library's exports only from its __ksymtab tables:
# on a tree whose exports can sit in per-symbol sections, none is left.
# grep -c reads to the end, for the reason given for the version tag.
if grep -qs '___ksymtab' "$KDIR/include/linux/export.h" "$KDIR/include/linux/export-internal.h" "$KDIR/include/linux/module.h" \
  && [ "$("$READELF" -S -W "$OUT/otto_kmodcov.ko" | grep -c ' ___ksymtab')" != 0 ]; then
  echo "otto_kmodcov.ko keeps its exports in per-symbol sections the loader does not read; link it with the tree's module linker script" >&2
  exit 1
fi
check "$OUT/otto_kmodcov.ko" "$OUT/kernel.exports"
check "$OUT/$NAME.ko" "$OUT/kernel.exports" "$OUT/otto_kmodcov.exports"
echo "built $OUT/otto_kmodcov.ko and $OUT/$NAME.ko"
