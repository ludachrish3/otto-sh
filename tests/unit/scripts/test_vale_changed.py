"""scripts/vale_changed.py judges only the docs lines a branch adds or edits (#1430)."""

import configparser
import json
import subprocess

import pytest

from scripts import vale_changed as vc
from tests._fixtures.paths import CHECKOUT_ROOT

pytestmark = pytest.mark.interpreter_agnostic

_DIFF = """\
diff --git a/docs/a.md b/docs/a.md
--- a/docs/a.md
+++ b/docs/a.md
@@ -3 +3 @@ title
-old
+new
@@ -10,0 +11,2 @@ more
+added one
+++ added two, which reads like a header
@@ -20,2 +21,0 @@ gone
-deleted
-deleted
@@ -30 +31 @@ still docs/a.md
+after the header-like line
diff --git a/docs/new.md b/docs/new.md
--- /dev/null
+++ b/docs/new.md
@@ -0,0 +1,3 @@
+one
+two
+three
diff --git a/docs/a b.md b/docs/a b.md
--- a/docs/a b.md\t
+++ b/docs/a b.md\t
@@ -1 +1 @@
+spaced
"""


def test_changed_lines_are_the_new_side_of_each_hunk_and_a_deletion_adds_none():
    assert vc.changed_lines(_DIFF) == {
        "docs/a.md": {3, 11, 12, 31},
        "docs/new.md": {1, 2, 3},
        "docs/a b.md": {1},
    }


@pytest.mark.parametrize(
    ("path", "page"),
    [
        ("docs/cli/index.md", True),
        ("docs/superpowers/specs/x.md", False),
        ("docs/examples/demo/README.md", False),
        ("docs/conf.py", False),
        ("README.md", False),
    ],
)
def test_only_published_pages_are_linted(path, page):
    assert vc.is_page(path) is page


_ALERT = {"Span": [5, 9], "Check": "Google.Latin", "Message": "Use 'for example'."}


def test_a_finding_counts_only_when_it_starts_on_a_changed_line():
    """Vale keys its report by the relative path it was given."""
    report = {"docs/a.md": [{**_ALERT, "Line": 3}, {**_ALERT, "Line": 4}]}
    assert vc.findings(report, {"docs/a.md": {3}}) == [
        vc.Finding("docs/a.md", 3, 5, "Google.Latin", "Use 'for example'.")
    ]


def _stub(monkeypatch, vale_rc, vale_out="", dirty=""):
    diff = "--- a/docs/a.md\n+++ b/docs/a.md\n@@ -3 +3 @@\n+new\n"

    def run(cmd):
        if "status" in cmd:
            return subprocess.CompletedProcess(cmd, 0, dirty, "")
        if "diff" in cmd:
            assert "--diff-filter=AMR" in cmd
            return subprocess.CompletedProcess(cmd, 0, diff, "")
        return subprocess.CompletedProcess(cmd, vale_rc, vale_out, "E100 vale broke")

    monkeypatch.setattr(vc, "_run", run)


def test_a_finding_on_a_changed_line_fails(monkeypatch, capsys):
    _stub(monkeypatch, 1, json.dumps({"docs/a.md": [{**_ALERT, "Line": 3}]}))
    assert vc.main([]) == 1
    assert "docs/a.md:3:5: Google.Latin" in capsys.readouterr().out


def test_a_clean_report_passes(monkeypatch):
    _stub(monkeypatch, 0, "{}")
    assert vc.main([]) == 0


def test_a_vale_failure_is_never_a_pass(monkeypatch, capsys):
    """Vale exits 2 with nothing on stdout when its config or binary is broken."""
    _stub(monkeypatch, 2)
    assert vc.main([]) == 2
    assert "vale broke" in capsys.readouterr().err


def test_uncommitted_docs_are_refused(monkeypatch):
    """The diff is of commits but Vale reads the tree: line numbers would drift."""
    _stub(monkeypatch, 0, "{}", dirty=" M docs/a.md\n")
    assert vc.main([]) == 2


def test_the_lint_starts_at_errors_only():
    """Chris's ruling: errors first; warnings and suggestions come by lowering the level."""
    ini = configparser.ConfigParser()
    ini.read_string("[top]\n" + (CHECKOUT_ROOT / ".vale.ini").read_text())
    assert ini["top"]["MinAlertLevel"] == "error"
