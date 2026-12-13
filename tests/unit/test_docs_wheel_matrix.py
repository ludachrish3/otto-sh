"""Guard the air-gap wheel claims in docs/installation.md and docs/dependencies.md.

The gate under test answers one question: would the documented download
recipe actually place, inside the air gap, a wheel for every non-pure runtime
dependency on every Python otto claims to support? Every hostile condition
here is INJECTED into a synthetic lock/table — inheriting the real checkout's
(currently healthy) state would score green no matter what the gate did.
"""

import importlib.util

import pytest

from tests._fixtures.paths import CHECKOUT_ROOT

_MODULE_PATH = CHECKOUT_ROOT / "scripts" / "check_docs_wheel_matrix.py"


def _load_gate():
    spec = importlib.util.spec_from_file_location("check_docs_wheel_matrix", _MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _wheels(*names):
    return [{"url": f"https://example.invalid/{n}"} for n in names]


# --------------------------------------------------------------------------
# classify(): what kind of wheel matrix does this package ship?
# --------------------------------------------------------------------------


def test_classify_pure_package():
    mod = _load_gate()
    assert mod.classify(_wheels("pydantic-2.13.4-py3-none-any.whl")) == mod.PURE


def test_classify_per_version_package():
    mod = _load_gate()
    wheels = _wheels(
        "pydantic_core-2.46.4-cp310-cp310-manylinux_2_17_x86_64.whl",
        "pydantic_core-2.46.4-cp311-cp311-manylinux_2_17_x86_64.whl",
    )
    assert mod.classify(wheels) == mod.PER_VERSION


def test_classify_abi3_package():
    mod = _load_gate()
    wheels = _wheels(
        "cryptography-49.0.0-cp39-abi3-manylinux_2_34_x86_64.whl",
        "cryptography-49.0.0-cp314-cp314t-manylinux_2_34_x86_64.whl",
    )
    assert mod.classify(wheels) == mod.ABI3


def test_classify_per_version_with_pure_fallback():
    mod = _load_gate()
    wheels = _wheels(
        "tomli-2.4.1-cp311-cp311-manylinux_2_17_x86_64.whl",
        "tomli-2.4.1-py3-none-any.whl",
    )
    assert mod.classify(wheels) == mod.PER_VERSION_PURE_FALLBACK


def test_classify_py3_none_platform_wheels_as_any_python():
    mod = _load_gate()
    wheels = _wheels(
        "uv-0.13.6-py3-none-manylinux_2_17_x86_64.manylinux2014_x86_64.whl",
        "uv-0.13.6-py3-none-macosx_11_0_arm64.whl",
    )
    assert mod.classify(wheels) == mod.ANY_PYTHON


def test_classify_mixed_per_version_and_py3_none_stays_per_version():
    mod = _load_gate()
    wheels = _wheels(
        "example-1.0-cp312-cp312-manylinux_2_17_x86_64.whl",
        "example-1.0-py3-none-manylinux_2_17_x86_64.whl",
    )
    assert mod.classify(wheels) == mod.PER_VERSION


def test_classify_only_exact_py3_none_counts_as_any_python():
    # py2.py3 / py30 are not "py3": they must not be read as serving any Python.
    mod = _load_gate()
    names = (
        "example-1.0-py2.py3-none-manylinux_2_17_x86_64.whl",
        "example-1.0-py30-none-manylinux_2_17_x86_64.whl",
    )
    for name in names:
        assert mod.classify(_wheels(name)) != mod.ANY_PYTHON
    # The py2 half of a py2.py3 set is not any-python; neither is py30.
    assert not any(t.is_any_python for t in mod.wheel_tags(names[1]))
    assert not [t for t in mod.wheel_tags(names[0]) if t.interpreter == "py2" and t.is_any_python]


# --------------------------------------------------------------------------
# runtime_closure(): dev dependencies must never reach the air-gap claims
# --------------------------------------------------------------------------


def _lock(packages, root_deps, root_dev_deps=()):
    entries = [
        {
            "name": "otto-sh",
            "dependencies": [{"name": n} for n in root_deps],
            "dev-dependencies": {"dev": [{"name": n} for n in root_dev_deps]},
        }
    ]
    entries.extend(packages)
    return {"package": entries}


def test_runtime_closure_is_transitive():
    mod = _load_gate()
    lock = _lock(
        packages=[
            {"name": "asyncssh", "dependencies": [{"name": "cryptography"}], "wheels": []},
            {"name": "cryptography", "dependencies": [{"name": "cffi"}], "wheels": []},
            {"name": "cffi", "wheels": []},
        ],
        root_deps=["asyncssh"],
    )
    assert mod.runtime_closure(lock).keys() == {"asyncssh", "cryptography", "cffi"}


def test_runtime_closure_excludes_dev_dependencies():
    mod = _load_gate()
    lock = _lock(
        packages=[
            {"name": "asyncssh", "wheels": []},
            {"name": "ruff", "wheels": []},
        ],
        root_deps=["asyncssh"],
        root_dev_deps=["ruff"],
    )
    assert mod.runtime_closure(lock).keys() == {"asyncssh"}


def test_runtime_closure_keeps_every_version_of_a_forked_package():
    # markdown-it-py resolves to 3.0.0 below 3.11 and 4.0.0 at/above it; both
    # entries must be considered or the gate inspects only one fork's wheels.
    mod = _load_gate()
    lock = _lock(
        packages=[
            {"name": "markdown-it-py", "version": "3.0.0", "wheels": []},
            {"name": "markdown-it-py", "version": "4.0.0", "wheels": []},
        ],
        root_deps=["markdown-it-py"],
    )
    assert len(mod.runtime_closure(lock)["markdown-it-py"]) == 2


# --------------------------------------------------------------------------
# wheel_gaps(): the air-gap question itself
# --------------------------------------------------------------------------

MINORS = [(3, 10), (3, 11), (3, 12)]


def test_wheel_gaps_flags_a_missing_minor():
    # INJECTED hole: cp311 ships, cp310 and cp312 do not.
    mod = _load_gate()
    wheels = _wheels("pydantic_core-2.46.4-cp311-cp311-manylinux_2_17_x86_64.whl")
    gaps = mod.wheel_gaps("pydantic-core", wheels, MINORS, "x86_64")
    assert len(gaps) == 2
    assert "3.10" in gaps[0]


def test_wheel_gaps_accepts_forward_compatible_abi3():
    # One cp39-abi3 wheel covers every supported minor at or above 3.9.
    mod = _load_gate()
    wheels = _wheels("cryptography-49.0.0-cp39-abi3-manylinux_2_34_x86_64.whl")
    assert mod.wheel_gaps("cryptography", wheels, MINORS, "x86_64") == []


def test_wheel_gaps_rejects_abi3_wheel_newer_than_the_target():
    # A cp312-abi3 wheel does NOT run on 3.10/3.11 — abi3 is forward-only.
    mod = _load_gate()
    wheels = _wheels("example-1.0-cp312-abi3-manylinux_2_34_x86_64.whl")
    gaps = mod.wheel_gaps("example", wheels, MINORS, "x86_64")
    assert len(gaps) == 2


def test_wheel_gaps_accepts_a_pure_wheel_for_every_minor():
    mod = _load_gate()
    wheels = _wheels("tomli-2.4.1-py3-none-any.whl")
    assert mod.wheel_gaps("tomli", wheels, MINORS, "x86_64") == []


def test_wheel_gaps_ignores_a_wheel_for_another_platform():
    # macOS-only wheels must not satisfy a Linux air gap.
    mod = _load_gate()
    wheels = _wheels(
        "pydantic_core-2.46.4-cp310-cp310-macosx_11_0_arm64.whl",
        "pydantic_core-2.46.4-cp311-cp311-manylinux_2_17_x86_64.whl",
        "pydantic_core-2.46.4-cp312-cp312-manylinux_2_17_x86_64.whl",
    )
    gaps = mod.wheel_gaps("pydantic-core", wheels, MINORS, "x86_64")
    assert len(gaps) == 1
    assert "3.10" in gaps[0]


def test_wheel_gaps_ignores_free_threaded_only_builds():
    # cp314t is the free-threaded ABI; it does not satisfy a stock 3.14.
    mod = _load_gate()
    wheels = _wheels("cryptography-49.0.0-cp314-cp314t-manylinux_2_34_x86_64.whl")
    assert mod.wheel_gaps("cryptography", wheels, [(3, 14)], "x86_64") != []


def test_wheel_gaps_accepts_a_py3_none_linux_wheel_for_every_minor():
    mod = _load_gate()
    wheels = _wheels("uv-0.13.6-py3-none-manylinux_2_17_x86_64.manylinux2014_x86_64.whl")
    assert mod.wheel_gaps("uv", wheels, MINORS, "x86_64") == []


def test_wheel_gaps_rejects_a_py3_none_wheel_for_another_arch():
    mod = _load_gate()
    wheels = _wheels("uv-0.13.6-py3-none-manylinux_2_17_aarch64.whl")
    assert len(mod.wheel_gaps("uv", wheels, MINORS, "x86_64")) == len(MINORS)


# --------------------------------------------------------------------------
# Claim 4 applies only where the dependency markers select the package
# --------------------------------------------------------------------------

_AARCH64_ONLY = "sys_platform == 'linux' and platform_machine == 'aarch64'"


def _marked_lock(marker, wheels, children=()):
    return {
        "package": [
            {"name": "otto-sh", "dependencies": [{"name": "binding", "marker": marker}]},
            {
                "name": "binding",
                "dependencies": [{"name": c} for c in children],
                "wheels": _wheels(*wheels),
            },
            *(
                {"name": c, "wheels": _wheels(f"{c}-1.0-cp310-cp310-linux_aarch64.whl")}
                for c in children
            ),
        ]
    }


def test_claim_4_skips_a_package_its_marker_deselects_on_the_target():
    # gojsonnet's shape: Linux aarch64 only, so the x86_64 target owes it no wheel.
    mod = _load_gate()
    lock = _marked_lock(_AARCH64_ONLY, ["binding-1.0-cp310-cp310-manylinux2014_aarch64.whl"])
    assert mod.closure_wheel_gaps(lock, [(3, 10)]) == []


def test_claim_4_checks_a_package_its_marker_selects_on_the_target():
    # INJECTED: the marker selects x86_64 Linux, the wheels serve aarch64 only.
    mod = _load_gate()
    lock = _marked_lock(
        "platform_machine == 'x86_64'", ["binding-1.0-cp310-cp310-manylinux2014_aarch64.whl"]
    )
    gaps = mod.closure_wheel_gaps(lock, [(3, 10)])
    assert len(gaps) == 1
    assert "binding: no wheel for Python 3.10" in gaps[0]


def test_claim_4_reads_a_python_version_marker_per_minor():
    # Selected below 3.15 only: a missing cp315 wheel is no gap, a missing cp311 one is.
    mod = _load_gate()
    lock = _marked_lock(
        "python_version < '3.15'", ["binding-1.0-cp310-cp310-manylinux_2_17_x86_64.whl"]
    )
    gaps = mod.closure_wheel_gaps(lock, [(3, 10), (3, 11), (3, 15)])
    assert len(gaps) == 1
    assert "3.11" in gaps[0]


def test_claim_4_skips_what_only_a_deselected_package_pulls_in():
    # The child carries no marker of its own; its only path runs through the parent's.
    mod = _load_gate()
    lock = _marked_lock(
        _AARCH64_ONLY, ["binding-1.0-cp310-cp310-manylinux2014_aarch64.whl"], children=["child"]
    )
    assert mod.runtime_closure(lock, mod.target_environment((3, 10))) == {}
    assert mod.closure_wheel_gaps(lock, [(3, 10)]) == []
    aarch64 = mod.target_environment((3, 10), arch="aarch64")
    assert mod.runtime_closure(lock, aarch64).keys() == {"binding", "child"}
    # With no environment the walk ignores markers: the table claims see every package.
    assert mod.runtime_closure(lock).keys() == {"binding", "child"}


# --------------------------------------------------------------------------
# Docs parsing
# --------------------------------------------------------------------------

TABLE = """\
## Native-extension dependencies

| Package | Pulled in by | Wheel matrix | Notes |
| ------- | ------------ | ------------ | ----- |
| `cffi` | cryptography | per-version | C FFI bindings |
| `cryptography` | asyncssh | abi3 | SSH encryption |

## Next section
"""


def test_parse_native_table_reads_package_and_matrix():
    mod = _load_gate()
    assert mod.parse_native_table(TABLE) == {"cffi": "per-version", "cryptography": "abi3"}


def test_parse_native_table_stops_at_the_next_section():
    mod = _load_gate()
    text = TABLE + "\n| `ruff` | dev | per-version | not a runtime dep |\n"
    assert "ruff" not in mod.parse_native_table(text)


def test_supported_minors_come_from_pyproject_classifiers():
    mod = _load_gate()
    pyproject = (
        "[project]\n"
        'requires-python = ">=3.10"\n'
        "classifiers = [\n"
        '  "Programming Language :: Python :: 3",\n'
        '  "Programming Language :: Python :: 3.10",\n'
        '  "Programming Language :: Python :: 3.11",\n'
        "]\n"
    )
    assert mod.supported_minors(pyproject) == [(3, 10), (3, 11)]


def test_parse_download_minors_reads_the_recipe_loop():
    mod = _load_gate()
    docs = "Some prose.\n\n```bash\nfor PYVER in 3.10 3.11 3.12; do\n    echo hi\ndone\n```\n"
    assert mod.parse_download_minors(docs) == [(3, 10), (3, 11), (3, 12)]


# --------------------------------------------------------------------------
# audit(): the assembled gate, and the mutations that must turn it red
# --------------------------------------------------------------------------


def _healthy_inputs(mod):
    lock = _lock(
        packages=[
            {
                "name": "cryptography",
                "wheels": _wheels("cryptography-49.0.0-cp39-abi3-manylinux_2_34_x86_64.whl"),
            },
            {"name": "certifi", "wheels": _wheels("certifi-2026.1.1-py3-none-any.whl")},
        ],
        root_deps=["cryptography", "certifi"],
    )
    pyproject = (
        "[project]\n"
        'requires-python = ">=3.10"\n'
        "classifiers = [\n"
        '  "Programming Language :: Python :: 3.10",\n'
        '  "Programming Language :: Python :: 3.11",\n'
        "]\n"
    )
    docs = (
        "```bash\nfor PYVER in 3.10 3.11; do\n    echo hi\ndone\n```\n\n"
        "## Native-extension dependencies\n\n"
        "| Package | Pulled in by | Wheel matrix | Notes |\n"
        "| ------- | ------------ | ------------ | ----- |\n"
        "| `cryptography` | asyncssh | abi3 | SSH encryption |\n"
    )
    return lock, pyproject, docs


def test_audit_is_clean_on_consistent_inputs():
    mod = _load_gate()
    lock, pyproject, docs = _healthy_inputs(mod)
    assert mod.audit(lock, pyproject, docs) == []


def test_audit_flags_a_non_pure_package_missing_from_the_table():
    # INJECTED: a compiled package enters the closure, docs never mention it.
    mod = _load_gate()
    lock, pyproject, docs = _healthy_inputs(mod)
    lock["package"].append(
        {"name": "tomli", "wheels": _wheels("tomli-2.4.1-cp310-cp310-manylinux_2_17_x86_64.whl")}
    )
    lock["package"][0]["dependencies"].append({"name": "tomli"})
    problems = mod.audit(lock, pyproject, docs)
    assert any("tomli" in p and "missing from" in p for p in problems)


def test_audit_flags_a_table_row_that_is_not_a_runtime_dependency():
    mod = _load_gate()
    lock, pyproject, docs = _healthy_inputs(mod)
    docs += "| `numpy` | nothing | per-version | not actually a dep |\n"
    problems = mod.audit(lock, pyproject, docs)
    assert any("numpy" in p for p in problems)


def test_audit_flags_a_wrong_wheel_matrix_label():
    # INJECTED: docs claim abi3; the lock says one wheel per minor.
    mod = _load_gate()
    lock, pyproject, docs = _healthy_inputs(mod)
    for entry in lock["package"]:
        if entry["name"] == "cryptography":
            entry["wheels"] = _wheels(
                "cryptography-49.0.0-cp310-cp310-manylinux_2_34_x86_64.whl",
                "cryptography-49.0.0-cp311-cp311-manylinux_2_34_x86_64.whl",
            )
    problems = mod.audit(lock, pyproject, docs)
    assert any("abi3" in p and "per-version" in p for p in problems)


def test_audit_flags_a_recipe_that_skips_a_supported_python():
    # INJECTED: pyproject supports 3.10 and 3.11; the recipe downloads only 3.11.
    mod = _load_gate()
    lock, pyproject, docs = _healthy_inputs(mod)
    docs = docs.replace("for PYVER in 3.10 3.11;", "for PYVER in 3.11;")
    problems = mod.audit(lock, pyproject, docs)
    assert any("3.10" in p and "recipe" in p for p in problems)


def test_audit_flags_a_dependency_with_no_wheel_for_a_supported_python():
    # INJECTED: the true air-gap failure — nothing to install on 3.11.
    mod = _load_gate()
    lock, pyproject, docs = _healthy_inputs(mod)
    for entry in lock["package"]:
        if entry["name"] == "cryptography":
            entry["wheels"] = _wheels("cryptography-49.0.0-cp310-cp310-manylinux_2_34_x86_64.whl")
    docs = docs.replace("| abi3 |", "| per-version |")
    problems = mod.audit(lock, pyproject, docs)
    assert any("no wheel" in p and "3.11" in p for p in problems)


# --------------------------------------------------------------------------
# --minor: the next-Python canary's readiness rung, claim 4 alone
# --------------------------------------------------------------------------


def _write_lock(tmp_path, lock):
    lines = []
    for entry in lock["package"]:
        lines.append(f'[[package]]\nname = "{entry["name"]}"')
        if "dependencies" in entry:
            deps = ", ".join(f'{{ name = "{d["name"]}" }}' for d in entry["dependencies"])
            lines.append(f"dependencies = [{deps}]")
        wheels = ", ".join(f'{{ url = "{w["url"]}" }}' for w in entry.get("wheels", []))
        lines.append(f"wheels = [{wheels}]\n")
    path = tmp_path / "uv.lock"
    path.write_text("\n".join(lines))
    return path


def test_minor_mode_and_audit_share_one_gap_answer():
    # Both entry points judge claim 4 through closure_wheel_gaps: same lock, same gaps.
    mod = _load_gate()
    lock, pyproject, docs = _healthy_inputs(mod)
    for entry in lock["package"]:
        if entry["name"] == "cryptography":
            entry["wheels"] = _wheels("cryptography-49.0.0-cp310-cp310-manylinux_2_34_x86_64.whl")
    docs = docs.replace("| abi3 |", "| per-version |")
    gaps = mod.closure_wheel_gaps(lock, [(3, 11)])
    assert gaps
    assert all(gap in mod.audit(lock, pyproject, docs) for gap in gaps)


def test_minor_mode_reports_a_missing_wheel_for_an_undeclared_python(tmp_path, capsys):
    # INJECTED: a cp310-only package; 3.15 is in no classifier, which --minor ignores.
    mod = _load_gate()
    lock, _pyproject, _docs = _healthy_inputs(mod)
    lock["package"].append(
        {"name": "pyyaml", "wheels": _wheels("pyyaml-6.0.3-cp310-cp310-manylinux_2_17_x86_64.whl")}
    )
    lock["package"][0]["dependencies"].append({"name": "pyyaml"})
    path = _write_lock(tmp_path, lock)
    assert mod.main(["--minor", "3.15", str(path)]) == 1
    out = capsys.readouterr().out
    assert "pyyaml: no wheel for Python 3.15" in out
    assert "cryptography" not in out  # cp39-abi3 covers 3.15


def test_minor_mode_is_clean_when_every_binary_dependency_has_a_wheel(tmp_path, capsys):
    mod = _load_gate()
    lock, _pyproject, _docs = _healthy_inputs(mod)
    assert mod.main(["--minor", "3.15", str(_write_lock(tmp_path, lock))]) == 0
    assert capsys.readouterr().out == ""


def test_minor_mode_refuses_a_malformed_minor():
    mod = _load_gate()
    with pytest.raises(SystemExit, match=r"MAJOR\.MINOR"):
        mod.main(["--minor", "3"])


def test_minor_mode_checks_the_architecture_it_is_given(tmp_path, capsys):
    # INJECTED: an x86_64-only abi3 package. Clean on the default target, a gap on
    # aarch64: the canary's aarch64 leg must not borrow the x86_64 answer.
    mod = _load_gate()
    lock, _pyproject, _docs = _healthy_inputs(mod)
    lock["package"].append(
        {"name": "native", "wheels": _wheels("native-1.0-cp38-abi3-manylinux_2_28_x86_64.whl")}
    )
    lock["package"][0]["dependencies"].append({"name": "native"})
    path = _write_lock(tmp_path, lock)
    assert mod.main(["--minor", "3.15", str(path)]) == 0
    assert "native" not in capsys.readouterr().out
    assert mod.main(["--minor", "3.15", "--arch", "aarch64", str(path)]) == 1
    assert "native: no wheel for Python 3.15 on aarch64" in capsys.readouterr().out


def test_minor_mode_reads_the_architecture_marker_of_the_leg(tmp_path):
    # gojsonnet's shape, but with no cp315 wheel: the aarch64 leg owes it one, x86_64 does not.
    mod = _load_gate()
    lock = _marked_lock(_AARCH64_ONLY, ["binding-1.0-cp314-cp314-manylinux2014_aarch64.whl"])
    assert mod.closure_wheel_gaps(lock, [(3, 15)]) == []
    gaps = mod.closure_wheel_gaps(lock, [(3, 15)], "aarch64")
    assert gaps == [
        (
            "binding: no wheel for Python 3.15 on aarch64 -- an air-gap bundle built for "
            "that interpreter would be incomplete"
        )
    ]


def test_minor_mode_refuses_an_arch_flag_after_the_lock_path(tmp_path):
    # Read as a lock path plus stray words, it would silently check x86_64.
    mod = _load_gate()
    lock, _pyproject, _docs = _healthy_inputs(mod)
    path = _write_lock(tmp_path, lock)
    with pytest.raises(SystemExit, match=r"in that order"):
        mod.main(["--minor", "3.15", str(path), "--arch", "aarch64"])


def test_minor_mode_refuses_an_arch_flag_with_no_value():
    mod = _load_gate()
    with pytest.raises(SystemExit, match=r"--arch wants a machine name"):
        mod.main(["--minor", "3.15", "--arch"])


# --------------------------------------------------------------------------
# The live repository must satisfy its own gate.
# --------------------------------------------------------------------------


def test_live_checkout_passes_the_gate():
    mod = _load_gate()
    assert mod.main([]) == 0
