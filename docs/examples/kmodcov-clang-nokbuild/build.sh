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
#
# The consumer directory holds kmodcov_begin.c, kmodcov_end.c and the
# module's own .c files; every other .c there is instrumented. Writes
# <out>/otto_kmodcov.ko and <out>/<name>.ko (default otto_kmod_demo); the
# consumer's .gcno files stay in <out>/<name>/ for the report. For an x86_64
# kernel before 4.16, and for every i386 kernel, each .ko's PLT32 relocations
# (R_X86_64_PLT32, R_386_PLT32) are rewritten to PC32 after its last link (the library's plt32_to_pc32.py, run by
# $PYTHON, default python3); --keep-plt32 leaves them as built.
set -euo pipefail

usage() {
  echo "$1" >&2
  echo "usage: build.sh --clang <clang> --ld <ld> --kdir <kernel tree> --lib <otto_kmodcov sources> --demo <consumer sources> --out <dir> [--name <module>] [--vermagic <string>] [--local <kmodcov_local.h>] [--keep-plt32]" >&2
  exit 2
}
CLANG='' LD='' KDIR='' LIB='' CONSUMER='' OUT='' NAME=otto_kmod_demo VERMAGIC='' LOCAL='' KEEP_PLT32=''
while [ $# -gt 0 ]; do
  if [ "$1" = --keep-plt32 ]; then
    KEEP_PLT32=1
    shift
    continue
  fi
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
NM=${NM:-nm}
READELF=${READELF:-readelf}
PYTHON=${PYTHON:-python3}
# Every path absolute, so the build does not depend on where it runs from.
KDIR=$(realpath "$KDIR") LIB=$(realpath "$LIB") CONSUMER=$(realpath "$CONSUMER")
OUT=$(realpath -m "$OUT")
[ -z "$LOCAL" ] || LOCAL=$(realpath "$LOCAL")

# Version magic: where the kernel's names its compiler (2.6.16 does), clang
# cannot take it from the headers, because clang reports itself as gcc 4.2.
if [ -z "$VERMAGIC" ] && grep -q '"gcc-"' "$KDIR/include/linux/vermagic.h"; then
  echo "this kernel's version magic names its compiler; pass --vermagic with the target kernel's exact string, as modinfo -F vermagic prints it for one of that kernel's modules (for example \"2.6.16.62 SMP preempt gcc-4.7\")" >&2
  exit 2
fi

AUTOCONF=$KDIR/include/linux/autoconf.h
[ -f "$AUTOCONF" ] || AUTOCONF=$KDIR/include/generated/autoconf.h
# kernel_config <option>: true when the tree's autoconf.h sets it.
kernel_config() { grep -qE "^#define $1 1\$" "$AUTOCONF" 2>/dev/null; }

# Target: the one the kernel tree was configured for.
if kernel_config CONFIG_X86_64; then
  ARCH=x86_64 RELOC=R_X86_64
elif kernel_config CONFIG_X86_32; then
  ARCH=i386 RELOC=R_386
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
  local mod=$1 dir=$2 src=$3 base
  shift 3
  base=$(basename "$src" .c)
  "$CLANG" "${TARGET_FLAGS[@]}" -nostdinc -isystem "$("$CLANG" -print-resource-dir)/include" \
    ${LOCAL_INCLUDE[@]+"${LOCAL_INCLUDE[@]}"} ${KERNEL_INCLUDE[@]+"${KERNEL_INCLUDE[@]}"} ${ARCH_INCLUDE[@]+"${ARCH_INCLUDE[@]}"} "${CONFIG_INCLUDE[@]}" \
    -D__KERNEL__ -DMODULE -O2 \
    -mno-sse -mno-mmx -mno-sse2 -mno-3dnow -fno-pic -fno-common -fno-strict-aliasing \
    -fno-delete-null-pointer-checks -fno-strict-overflow -fno-stack-protector \
    -fno-omit-frame-pointer -fno-optimize-sibling-calls -fno-asynchronous-unwind-tables \
    -Wall -Wundef -Wstrict-prototypes -Wno-trigraphs -Wno-pointer-sign -Wno-format-security \
    -Werror-implicit-function-declaration ${PARAM_FLAGS[@]+"${PARAM_FLAGS[@]}"} \
    "-DKBUILD_STR(s)=#s" "-DKBUILD_BASENAME=KBUILD_STR($base)" "-DKBUILD_MODNAME=KBUILD_STR($mod)" \
    "$@" -c -o "$dir/$base.o" "$src"
}

# The version magic line of a descriptor: the string given, or the tree's own.
if [ -n "$VERMAGIC" ]; then VM="\"$VERMAGIC\""; else VM=VERMAGIC_STRING; fi
# A tree whose linux/vermagic.h refuses any file but the module loader and
# a descriptor (5.15 does; 5.4 does not) is told, as modpost tells it, that
# the file including it is a descriptor.
DESCRIPTOR_FLAGS=()
grep -qs INCLUDE_VERMAGIC "$KDIR/include/linux/vermagic.h" && DESCRIPTOR_FLAGS=(-DINCLUDE_VERMAGIC)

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
    done <<< "$symbols"
  done
  cat "$TABLE" >> "$LIBOUT/otto_kmodcov.mod.c"
  rm "$TABLE"
fi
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
"$LD" -m $LD_EMULATION -r ${MODULE_LDS[@]+"${MODULE_LDS[@]}"} -o "$OUT/otto_kmodcov.ko" \
  "$LIBOUT/kmodcov.o" "$LIBOUT/kmodcov_clang.o" "$LIBOUT/otto_kmodcov.mod.o"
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
compile "$NAME" "$MODOUT" "$MODOUT/$NAME.mod.c" ${DESCRIPTOR_FLAGS[@]+"${DESCRIPTOR_FLAGS[@]}"}

# Begin sentinel first, end sentinel last: they bracket the constructors
# otto_kmodcov walks. Then the descriptor, in a second link.
"$LD" -m $LD_EMULATION -r -T "$LIB/kmodcov.lds" -o "$MODOUT/$NAME.o" "$MODOUT/kmodcov_begin.o" ${UNIT_OBJS[@]+"${UNIT_OBJS[@]}"} "$MODOUT/kmodcov_end.o"
"$LD" -m $LD_EMULATION -r ${MODULE_LDS[@]+"${MODULE_LDS[@]}"} -o "$OUT/$NAME.ko" "$MODOUT/$NAME.o" "$MODOUT/$NAME.mod.o"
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
  local ko=$1 sym
  shift
  for sym in $("$NM" -u "$ko" | awk '{print $2}'); do
    grep -qxF "$sym" "$@" || {
      echo "undefined symbol $sym in $(basename "$ko") is exported by neither the kernel nor otto_kmodcov" >&2
      exit 1
    }
  done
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
