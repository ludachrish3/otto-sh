"""``otto._agent_skills``: copy otto's bundled agent skills into a project, and check a copy."""

import os
import re
import shutil
from pathlib import Path

import pytest

from otto import _agent_skills
from otto._agent_skills import (
    SKILL_NAMES,
    SkillInstallError,
    SkillProblem,
    SkillReport,
    check_skills,
    install_skills,
    is_otto_skill,
)

OTTO_FRONT_MATTER = (
    "---\n"
    "name: {name}\n"
    "description: The {name} skill.\n"
    "metadata:\n"
    "  generator: otto\n"
    '  otto_version: "0.0.0"\n'
    "---\n"
)

skip_as_root = pytest.mark.skipif(os.geteuid() == 0, reason="root ignores directory permissions")


@pytest.fixture
def bundled(tmp_path, monkeypatch):
    """Four fake bundled skills with otto's front matter; ``_bundled_root`` points at them."""
    root = tmp_path / "bundle" / ".agents" / "skills"
    for name in SKILL_NAMES:
        (root / name / "references").mkdir(parents=True)
        (root / name / "SKILL.md").write_text(
            OTTO_FRONT_MATTER.format(name=name) + f"\nBody of {name}.\n"
        )
        (root / name / "references" / "notes.md").write_text(f"notes for {name}\n")
    monkeypatch.setattr(_agent_skills, "_bundled_root", lambda: root)
    return root


@pytest.fixture
def proj(tmp_path):
    path = tmp_path / "proj"
    path.mkdir()
    return path


def _tree(directory: Path) -> dict[str, bytes | None]:
    found: dict[str, bytes | None] = {}
    for entry in sorted(directory.rglob("*")):
        rel = entry.relative_to(directory).as_posix()
        found[rel] = entry.read_bytes() if entry.is_file() else None
    return found


def _everything(directory: Path) -> dict[str, tuple[bool, bytes | str | None]]:
    """Every entry under *directory*, links by their text: a snapshot to prove nothing changed."""
    found: dict[str, tuple[bool, bytes | str | None]] = {}
    for dirpath, dirnames, filenames in os.walk(directory):
        for name in dirnames + filenames:
            entry = Path(dirpath) / name
            rel = entry.relative_to(directory).as_posix()
            if entry.is_symlink():
                found[rel] = (True, os.readlink(entry))  # noqa: PTH115
            elif entry.is_file():
                found[rel] = (False, entry.read_bytes())
            else:
                found[rel] = (False, None)
    return found


def _leftovers(proj: Path) -> list[str]:
    skills = proj / ".agents" / "skills"
    return sorted(p.name for p in skills.iterdir() if ".tmp-" in p.name or ".old-" in p.name)


def test_install_copies_every_skill(bundled, proj):
    reports = install_skills(proj)

    assert reports == [SkillReport(name, "installed") for name in SKILL_NAMES]
    for name in SKILL_NAMES:
        assert _tree(proj / ".agents" / "skills" / name) == _tree(bundled / name)
    assert not (proj / ".claude").exists()


def test_second_install_is_unchanged(bundled, proj):
    install_skills(proj)
    skills = proj / ".agents" / "skills"
    before = {p: p.stat().st_mtime_ns for p in skills.rglob("*")}

    reports = install_skills(proj)

    assert reports == [SkillReport(name, "unchanged") for name in SKILL_NAMES]
    assert {p: p.stat().st_mtime_ns for p in skills.rglob("*")} == before


def test_changed_bundle_upgrades_and_drops_extra_files(bundled, proj):
    install_skills(proj)
    installed = proj / ".agents" / "skills"
    (installed / "otto-tests" / "extra.txt").write_text("not bundled\n")
    (bundled / "otto-labs" / "references" / "notes.md").write_text("new notes\n")

    reports = install_skills(proj)

    assert reports == [
        SkillReport("otto-instructions", "unchanged"),
        SkillReport("otto-labs", "upgraded"),
        SkillReport("otto-projects", "unchanged"),
        SkillReport("otto-tests", "upgraded"),
    ]
    assert not (installed / "otto-tests" / "extra.txt").exists()
    assert (installed / "otto-labs" / "references" / "notes.md").read_text() == "new notes\n"
    assert _leftovers(proj) == []


def test_claude_links_are_relative(bundled, proj):
    install_skills(proj, claude=True)

    for name in SKILL_NAMES:
        link = proj / ".claude" / "skills" / name
        assert os.readlink(link) == f"../../.agents/skills/{name}"  # noqa: PTH115
        assert (link / "SKILL.md").read_bytes() == (bundled / name / "SKILL.md").read_bytes()


def test_dangling_otto_link_is_repaired(bundled, proj):
    install_skills(proj, claude=True)
    shutil.rmtree(proj / ".agents" / "skills" / "otto-labs")
    link = proj / ".claude" / "skills" / "otto-labs"
    assert not link.exists()

    reports = install_skills(proj, claude=True)

    assert SkillReport("otto-labs", "installed") in reports
    assert (link / "SKILL.md").is_file()
    assert os.readlink(link) == "../../.agents/skills/otto-labs"  # noqa: PTH115


@pytest.mark.parametrize("kind", ["dir", "file"])
def test_foreign_skill_refuses_before_writing(bundled, proj, kind):
    """otto-labs is the second skill: an in-loop check would already have written the first."""
    foreign = proj / ".agents" / "skills" / "otto-labs"
    if kind == "dir":
        foreign.mkdir(parents=True)
        (foreign / "SKILL.md").write_text("---\nname: otto-labs\ndescription: mine\n---\n")
    else:
        foreign.parent.mkdir(parents=True)
        foreign.write_text("a stray file\n")
    before = _everything(proj)

    with pytest.raises(SkillInstallError, match="otto-labs"):
        install_skills(proj)

    assert _everything(proj) == before


@skip_as_root
@pytest.mark.parametrize("locked", ["above-path", ".agents"])
def test_unsearchable_directory_refuses_in_one_line(bundled, tmp_path, locked):
    if locked == "above-path":
        directory = tmp_path / "locked"
        path = directory / "proj"
        path.mkdir(parents=True)
    else:
        path = tmp_path / "proj"
        directory = path / ".agents"
        (directory / "skills").mkdir(parents=True)
    directory.chmod(0o000)
    try:
        for verb in (install_skills, check_skills):
            with pytest.raises(SkillInstallError) as refused:
                verb(path)
            message = str(refused.value)
            assert "\n" not in message
            assert str(directory) in message
            assert "Permission denied" in message
    finally:
        directory.chmod(0o700)
    assert not (tmp_path / "proj" / ".claude").exists()


@skip_as_root
def test_unreadable_skill_file_refuses_check_in_one_line(bundled, proj):
    install_skills(proj)
    notes = proj / ".agents" / "skills" / "otto-labs" / "references" / "notes.md"
    notes.chmod(0o000)
    try:
        with pytest.raises(SkillInstallError, match=str(notes)):
            check_skills(proj)
    finally:
        notes.chmod(0o600)


@pytest.mark.parametrize("kind", ["dir", "link-elsewhere", "file"])
def test_foreign_claude_entry_refuses(bundled, proj, tmp_path, kind):
    entry = proj / ".claude" / "skills" / "otto-tests"
    entry.parent.mkdir(parents=True)
    if kind == "dir":
        entry.mkdir()
    elif kind == "file":
        entry.write_text("mine\n")
    else:
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        entry.symlink_to(elsewhere)
    before = _everything(proj)

    with pytest.raises(SkillInstallError, match="otto-tests"):
        install_skills(proj, claude=True)

    assert _everything(proj) == before


@pytest.mark.parametrize("parent", [".agents", ".agents/skills", ".claude", ".claude/skills"])
def test_symlinked_parent_refuses(bundled, proj, tmp_path, parent):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    link = proj / parent
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(elsewhere)
    before = _everything(proj)

    with pytest.raises(SkillInstallError, match=str(link)):
        install_skills(proj, claude=True)
    with pytest.raises(SkillInstallError, match=str(link)):
        check_skills(proj, claude=True)

    assert _everything(proj) == before
    assert list(elsewhere.iterdir()) == []


def test_missing_path_refuses(bundled, tmp_path):
    missing = tmp_path / "nowhere"

    with pytest.raises(SkillInstallError, match=str(missing)):
        install_skills(missing)
    with pytest.raises(SkillInstallError, match=str(missing)):
        check_skills(missing)
    assert not missing.exists()


def test_file_path_refuses(bundled, tmp_path):
    a_file = tmp_path / "a_file"
    a_file.write_text("")

    with pytest.raises(SkillInstallError, match=str(a_file)):
        install_skills(a_file)


@skip_as_root
def test_unwritable_path_refuses(bundled, proj):
    proj.chmod(0o500)
    try:
        with pytest.raises(SkillInstallError, match=str(proj)):
            install_skills(proj)
        assert not (proj / ".agents").exists()
    finally:
        proj.chmod(0o700)


@skip_as_root
def test_unwritable_skills_dir_refuses_before_writing(bundled, proj):
    install_skills(proj)
    (bundled / "otto-labs" / "SKILL.md").write_text(
        OTTO_FRONT_MATTER.format(name="otto-labs") + "changed\n"
    )
    skills = proj / ".agents" / "skills"
    before = _everything(proj)
    skills.chmod(0o500)
    try:
        with pytest.raises(SkillInstallError, match=str(skills)):
            install_skills(proj)
    finally:
        skills.chmod(0o700)
    assert _everything(proj) == before


def test_symlink_unsupported_refuses_before_writing(bundled, proj, monkeypatch):
    def no_symlinks(*args, **kwargs):
        raise OSError("symbolic link privilege not held")

    monkeypatch.setattr(os, "symlink", no_symlinks)

    with pytest.raises(SkillInstallError) as refused:
        install_skills(proj, claude=True)

    message = str(refused.value)
    assert "--claude" in message
    assert "Developer Mode" in message
    assert "\n" not in message
    assert not (proj / ".agents" / "skills").exists()
    assert _everything(proj) == {}


def test_check_reports_missing_stale_foreign_and_links(bundled, proj, tmp_path):
    install_skills(proj, claude=True)
    assert check_skills(proj, claude=True) == []
    skills = proj / ".agents" / "skills"
    links = proj / ".claude" / "skills"

    shutil.rmtree(skills / "otto-instructions")
    (skills / "otto-labs" / "extra.txt").write_text("extra\n")
    (skills / "otto-projects" / "SKILL.md").write_text(
        "---\nname: otto-projects\ndescription: mine\n---\n"
    )
    (links / "otto-tests").unlink()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (links / "otto-labs").unlink()
    (links / "otto-labs").symlink_to(elsewhere)

    problems = check_skills(proj, claude=True)

    assert problems == [
        SkillProblem("otto-instructions", "missing", skills / "otto-instructions"),
        SkillProblem("otto-labs", "stale", skills / "otto-labs"),
        SkillProblem("otto-labs", "link-wrong", links / "otto-labs"),
        SkillProblem("otto-projects", "foreign", skills / "otto-projects"),
        SkillProblem("otto-tests", "link-missing", links / "otto-tests"),
    ]
    assert [p for p in check_skills(proj) if p.kind.startswith("link")] == []


def test_check_on_empty_project_reports_every_skill_missing(bundled, proj):
    assert [(p.name, p.kind) for p in check_skills(proj)] == [
        (name, "missing") for name in SKILL_NAMES
    ]


def test_check_writes_nothing(bundled, proj):
    install_skills(proj, claude=True)
    (bundled / "otto-labs" / "SKILL.md").write_text(
        OTTO_FRONT_MATTER.format(name="otto-labs") + "changed\n"
    )
    shutil.rmtree(proj / ".agents" / "skills" / "otto-tests")
    (proj / ".claude" / "skills" / "otto-projects").unlink()
    before = _everything(proj)

    assert check_skills(proj, claude=True) != []
    assert _everything(proj) == before


_real_replace = os.replace
_real_rmtree = shutil.rmtree


@pytest.mark.parametrize(
    "point", ["after-staging", "after-moving-old-aside", "before-removing-old"]
)
def test_interrupted_install_recovers(bundled, proj, monkeypatch, point):
    install_skills(proj)
    old_tree = _tree(bundled / "otto-labs")
    (bundled / "otto-labs" / "SKILL.md").write_text(
        OTTO_FRONT_MATTER.format(name="otto-labs") + "new body\n"
    )
    new_tree = _tree(bundled / "otto-labs")
    skills = proj / ".agents" / "skills"
    calls = {"replace": 0}

    def flaky_replace(src, dst):
        calls["replace"] += 1
        fail_on = 1 if point == "after-staging" else 2
        if calls["replace"] == fail_on:
            raise OSError("interrupted")
        return _real_replace(src, dst)

    def flaky_rmtree(target, *args, **kwargs):
        if ".old-" in Path(target).name:
            raise OSError("interrupted")
        return _real_rmtree(target, *args, **kwargs)

    if point == "before-removing-old":
        monkeypatch.setattr(shutil, "rmtree", flaky_rmtree)
    else:
        monkeypatch.setattr(os, "replace", flaky_replace)

    with pytest.raises(SkillInstallError, match="otto-labs"):
        install_skills(proj)
    monkeypatch.undo()
    monkeypatch.setattr(_agent_skills, "_bundled_root", lambda: bundled)

    on_disk = skills / "otto-labs"
    olds = sorted(skills.glob(".otto-labs.old-*"))
    if point == "after-staging":
        assert _tree(on_disk) == old_tree
    elif point == "after-moving-old-aside":
        assert not on_disk.exists()
        assert len(olds) == 1
        assert _tree(olds[0]) == old_tree
    else:
        assert _tree(on_disk) == new_tree
        assert len(olds) == 1

    install_skills(proj)

    assert _tree(on_disk) == new_tree
    assert _leftovers(proj) == []
    assert check_skills(proj) == []


@pytest.mark.parametrize("member", ["SKILL.md", "references/notes.md", "references"])
def test_symlink_inside_owned_tree_is_foreign(bundled, proj, tmp_path, member):
    install_skills(proj)
    skill = proj / ".agents" / "skills" / "otto-labs"
    target = tmp_path / "target"
    if member == "references":
        shutil.copytree(skill / member, target)
        shutil.rmtree(skill / member)
    else:
        target.write_bytes((skill / member).read_bytes())
        (skill / member).unlink()
    (skill / member).symlink_to(target)

    assert not is_otto_skill(skill)
    with pytest.raises(SkillInstallError, match="otto-labs"):
        install_skills(proj)
    assert (skill / member).is_symlink()
    assert SkillProblem("otto-labs", "foreign", skill) in check_skills(proj)


def test_symlinked_skill_dir_is_foreign(bundled, proj, tmp_path):
    install_skills(proj)
    skill = proj / ".agents" / "skills" / "otto-labs"
    target = tmp_path / "moved"
    shutil.move(str(skill), target)
    skill.symlink_to(target)

    assert not is_otto_skill(skill)
    with pytest.raises(SkillInstallError, match="otto-labs"):
        install_skills(proj)


@pytest.mark.parametrize(
    "text",
    [
        "no front matter\n",
        "---\nname: x\n",
        "---\n: [unbalanced\n---\n",
        "---\n- a list\n---\n",
        "---\nmetadata: otto\n---\n",
        "---\nmetadata:\n  generator: someone-else\n---\n",
    ],
)
def test_malformed_marker_is_not_otto(tmp_path, text):
    skill = tmp_path / "otto-labs"
    skill.mkdir()
    (skill / "SKILL.md").write_text(text)

    assert not is_otto_skill(skill)


def test_marker_reads_only_the_leading_block(tmp_path):
    skill = tmp_path / "otto-labs"
    skill.mkdir()
    (skill / "SKILL.md").write_text(
        "---\nname: otto-labs\nmetadata:\n  generator: otto\n---\n\nbody: [not yaml\n"
    )

    assert is_otto_skill(skill)


def test_shipped_skills_carry_the_marker():
    """The four bundled skills pass the marker check every installed copy is judged by."""
    import yaml

    from otto.version import get_version

    root = Path(str(_agent_skills._bundled_root()))
    version = re.match(r"\d+\.\d+\.\d+", get_version()).group()
    for name in SKILL_NAMES:
        assert is_otto_skill(root / name)
        front = yaml.safe_load((root / name / "SKILL.md").read_text().split("---\n")[1])
        assert front["name"] == name
        assert 0 < len(front["description"]) <= 1024
        assert front["metadata"] == {"generator": "otto", "otto_version": version}
