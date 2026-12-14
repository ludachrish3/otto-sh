"""otto_kmodcov's compatibility ladder: the 2.6.16 to 2.6.31 arms and the override surface.

Source-level checks only. Whether each arm compiles is the kernel-build column
suite's job (tests/e2e/cov/test_kmodcov_kernel_builds.py); whether it loads is
the guest proof's.
"""

import re
import shutil
import subprocess

import pytest

from tests._fixtures.paths import CHECKOUT_ROOT

LIB = CHECKOUT_ROOT / "src" / "otto" / "kmodcov"
compat = (LIB / "kmodcov_compat.h").read_text()

NEW_SHIM_SWITCHES = [
    "KMODCOV_HAVE_KOBJ_ATTRIBUTE",
    "KMODCOV_HAVE_KMEMDUP",
    "KMODCOV_HAVE_KASPRINTF",
    "KMODCOV_HAVE_BOOL",
    "KMODCOV_HAVE_LIST_IS_LAST",
    "KMODCOV_ATTR_TYPE",
    "KMODCOV_ATTR",
    "KMODCOV_INODE_UNLOCK",
]


def strip_default_of(text: str, name: str) -> str:
    return re.sub(rf"#ifndef {name}\b.*?#endif", "", text, count=1, flags=re.DOTALL)


def test_kmodcov_c_names_no_kernel_attribute_type_directly():
    src = (LIB / "kmodcov.c").read_text()
    assert "struct kobj_attribute" not in src
    assert "__ATTR(" not in src


def test_no_unconditional_mutex_header():
    assert re.search(
        r"#if !defined\(KMODCOV_DEFINE_LOCK\).*?#include <linux/mutex.h>", compat, re.DOTALL
    )


def test_inode_unlock_goes_through_its_name():
    assert "mutex_unlock(&" not in strip_default_of(compat, "KMODCOV_INODE_UNLOCK")


def test_ratelimit_header_is_gone():
    assert "linux/ratelimit.h" not in (LIB / "kmodcov_clang.c").read_text()


def test_unused_gcov_lock_extern_is_gone():
    assert "gcov_lock" not in (LIB / "kmodcov_gcov.h").read_text()


@pytest.mark.parametrize("name", NEW_SHIM_SWITCHES)
def test_every_shim_sits_behind_a_switch(name):
    assert f"#ifndef {name}" in compat


@pytest.mark.parametrize(
    "name",
    [
        "within_module_core",
        "kmemdup",
        "kasprintf",
        "bool",
        "linux/uaccess.h",
        "pr_err",
        "pr_warning",
        "pr_fmt",
        "list_first_entry",
        "list_is_last",
    ],
)
def test_every_to_confirm_boundary_records_its_tag(name):
    assert re.search(rf"{re.escape(name)}: 2\.6\.\d+, read from v2\.6\.\d+", compat)


def test_max_unit_functions_is_defined_once_in_the_shared_header():
    assert "#define KMODCOV_MAX_UNIT_FUNCTIONS" in (LIB / "kmodcov_gcov.h").read_text()
    for backend in ("kmodcov_gcc.c", "kmodcov_clang.c"):
        assert "#define KMODCOV_MAX_UNIT_FUNCTIONS" not in (LIB / backend).read_text()


@pytest.mark.parametrize("backend", ["kmodcov_gcc.c", "kmodcov_clang.c"])
def test_plausibility_checks_take_the_module_without_casting_const_away(backend):
    src = (LIB / backend).read_text()
    assert "const struct module *mod" not in src
    assert "(struct module *)mod" not in src


def _clang_plausible_body() -> str:
    src = (LIB / "kmodcov_clang.c").read_text()
    m = re.search(r"static int kmodcov_clang_plausible\(.*?\n}\n", src, re.DOTALL)
    assert m, "kmodcov_clang.c has no kmodcov_clang_plausible()"
    return m.group(0)


def test_clang_self_check_accepts_a_unit_with_no_functions():
    # clang 21 emits an llvm_gcov_init constructor for a unit with data and no
    # functions (measured: nm shows llvm_gcov_init and .init_array.0 for such a
    # unit at -O0 and -O2), so a consumer whose first unit is one is legitimate.
    body = _clang_plausible_body()
    assert not re.search(r"if \(!n\)\s*goto refuse", body)


def test_the_sysfs_dir_shim_compiles_nothing_when_both_names_are_overridden():
    m = re.search(
        r"#if !defined\(KMODCOV_SYSFS_DIR\) \|\| !defined\(KMODCOV_SYSFS_DIR_PUT\)\n(.*?)"
        r"#endif /\* the directory object \*/",
        compat,
        re.DOTALL,
    )
    assert m, "the directory object is not behind both override names"
    for name in (
        "kmodcov_compat_attr_store(",
        "kmodcov_compat_sysfs_ops",
        "kmodcov_compat_ktype",
        "kmodcov_compat_sysfs_dir(",
    ):
        assert name in m.group(1)
        assert name not in compat.replace(m.group(1), "")


def test_the_sysfs_dir_shim_sets_the_parent_only_around_kobject_add():
    m = re.search(r"kmodcov_compat_sysfs_dir\(const char \*name.*?\n}\n", compat, re.DOTALL)
    assert m
    body = m.group(0)
    assert body.index("kobject_set_name(") < body.index("kobj->parent = parent;")
    assert "kobj->parent = NULL;" in body.split("kobject_add(kobj)")[1]


def test_the_sysfs_dir_shim_teardown_drops_the_consumer_parent_itself():
    # A control file held open past teardown makes the last put late; by then
    # the consumer's struct module (holding the parent kobject) may be freed,
    # so teardown must drop the parent and clear the pointer itself.
    m = re.search(
        r"kmodcov_compat_sysfs_dir_put\(struct kobject \*kobj\)\n{\n(.*?)\n}\n", compat, re.DOTALL
    )
    assert m
    body = m.group(1)
    assert body.index("kobject_del(kobj)") < body.index("kobj->parent = NULL;")
    assert body.index("kobj->parent = NULL;") < body.index("kobject_put(parent);")
    assert body.index("kobject_put(parent);") < body.index("kobject_put(kobj);")


@pytest.mark.parametrize("name", ["Kbuild", "consumer.mk"])
def test_old_kbuild_arms_use_extra_flags(name):
    """kbuild before 2.6.24 ignores ccflags-y/ldflags-y; the EXTRA_ names reach it."""
    text = (LIB / name).read_text()
    assert "ifeq ($(VERSION).$(PATCHLEVEL),2.6)" in text
    assert "$(shell test $(SUBLEVEL) -lt 24 && echo old)" in text
    arms = re.search(
        r"\nifeq \(\$\(KMODCOV_OLD_KBUILD\),old\)\n(.*?)\nelse\n(.*?)\nendif", text, re.DOTALL
    )
    assert arms, f"{name} has no old-kbuild arm"
    old, new = arms.groups()
    assert "EXTRA_CFLAGS +=" in old
    assert "ccflags-y" not in old
    assert "ccflags-y +=" in new
    assert "EXTRA_CFLAGS" not in new
    if name == "consumer.mk":
        assert "EXTRA_LDFLAGS +=" in old
        assert "ldflags-y" not in old
        assert "ldflags-y +=" in new
        assert "EXTRA_LDFLAGS" not in new


@pytest.mark.parametrize(
    ("sublevel", "old"), [("16", True), ("23", True), ("24", False), ("25", False)]
)
def test_consumer_mk_picks_its_arm_by_kernel_version(tmp_path, sublevel, old):
    """make itself, given the kernel's version, sets exactly one pair of flag names."""
    probe = tmp_path / "probe.mk"
    probe.write_text(
        f"include {LIB / 'consumer.mk'}\n"
        "all:\n"
        "\t@echo 'EXTRA_CFLAGS=$(EXTRA_CFLAGS)'\n"
        "\t@echo 'EXTRA_LDFLAGS=$(EXTRA_LDFLAGS)'\n"
        "\t@echo 'ccflags-y=$(ccflags-y)'\n"
        "\t@echo 'ldflags-y=$(ldflags-y)'\n"
    )
    run = subprocess.run(
        [
            "make",
            "-s",
            "-f",
            str(probe),
            "VERSION=2",
            "PATCHLEVEL=6",
            f"SUBLEVEL={sublevel}",
            "KMODCOV=/lib",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    got = dict(line.split("=", 1) for line in run.stdout.splitlines())
    cflags, ldflags = "-I/lib", "-T /lib/kmodcov.lds"
    set_pair = ("EXTRA_CFLAGS", "EXTRA_LDFLAGS") if old else ("ccflags-y", "ldflags-y")
    empty_pair = ("ccflags-y", "ldflags-y") if old else ("EXTRA_CFLAGS", "EXTRA_LDFLAGS")
    assert (got[set_pair[0]], got[set_pair[1]]) == (cflags, ldflags)
    assert (got[empty_pair[0]], got[empty_pair[1]]) == ("", "")


# A function declaration or definition starts in the first column; a call is
# indented, and EXPORT_SYMBOL(llvm_...) has the name inside parentheses.
HOOK_NAME = re.compile(r"\b(llvm_gc(?:ov|da)_\w+)\s*\(")


def clang_hooks(src: str) -> list[tuple[str, str]]:
    """(name, everything before the name) for each llvm_gcov_*/llvm_gcda_* declared or defined.

    Any return type and any qualifiers count; when the name opens its line,
    the line before it is the lead.
    """
    hooks, lines = [], src.splitlines()
    for i, line in enumerate(lines):
        m = HOOK_NAME.search(line)
        if not m or line[:1].isspace() or line.startswith(("#", "/", "*")):
            continue
        lead = line[: m.start()]
        if "(" in lead or "=" in lead:
            continue
        if not lead.strip() and i:
            lead = lines[i - 1]
        hooks.append((m[1], lead))
    return hooks


def unmarked(src: str) -> list[str]:
    return [name for name, lead in clang_hooks(src) if "KMODCOV_LLVM_ABI" not in lead]


def test_every_compiler_called_clang_hook_takes_its_arguments_on_the_stack():
    """clang 21's gcov pass calls these with every argument on the stack, whatever -mregparm says.

    A hook without KMODCOV_LLVM_ABI reads its arguments from registers on a
    regparm i386 kernel, so it gets wrong arguments.
    """
    src = (LIB / "kmodcov_clang.c").read_text()
    names = [name for name, _ in clang_hooks(src)]
    for hook in (
        "llvm_gcov_init",
        "llvm_gcda_start_file",
        "llvm_gcda_emit_function",
        "llvm_gcda_emit_arcs",
        "llvm_gcda_summary_info",
        "llvm_gcda_end_file",
    ):
        assert names.count(hook) == 2, hook  # declaration and definition
    assert not unmarked(src), unmarked(src)


@pytest.mark.parametrize(
    "added",
    [
        "void llvm_gcda_new(u32 x);\n",
        "int llvm_gcda_new(u32 x)\n{\n\treturn 0;\n}\n",
        "u32 llvm_gcov_new(void);\n",
        "static noinline void llvm_gcda_new(u32 x)\n{\n}\n",
        "void notrace llvm_gcda_new(u32 x);\n",
        "void\nllvm_gcda_new(u32 x);\n",
    ],
)
def test_a_hook_added_without_the_stack_convention_is_caught(added):
    src = (LIB / "kmodcov_clang.c").read_text()
    names = {"llvm_gcda_new", "llvm_gcov_new"}
    assert set(unmarked(src + added)) & names


def _llvm_abi_expansion(*defines: str) -> str:
    src = (LIB / "kmodcov_clang.c").read_text()
    m = re.search(r"#ifdef __i386__\n#define KMODCOV_LLVM_ABI.*?#endif\n", src, re.DOTALL)
    assert m, "kmodcov_clang.c defines no KMODCOV_LLVM_ABI under __i386__"
    run = subprocess.run(
        ["cpp", "-P", "-undef", *defines],
        input=m.group(0) + "KMODCOV_LLVM_ABI\n",
        capture_output=True,
        text=True,
        check=True,
    )
    return " ".join(run.stdout.split())


@pytest.mark.skipif(shutil.which("cpp") is None, reason="cpp not installed")
def test_llvm_abi_is_regparm_zero_on_i386_and_empty_elsewhere():
    assert _llvm_abi_expansion("-D__i386__") == "__attribute__((regparm(0)))"
    assert _llvm_abi_expansion("-D__x86_64__") == ""
