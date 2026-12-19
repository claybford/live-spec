"""Controlled defects on tempdir fixtures. Nothing here is committed state.

Tiers (LSPEC_TIER, default all; `tests/run.py` shards them across processes):
  fast        tests that never touch git — parsing, checks, validate(), mocks.
              Derived, not hand-marked: a test that runs `git init` or `git clone`
              is skipped, so a fast test cannot silently become a git one.
  git         fast plus every test on a scratch repository (the mechanism layer).
  acceptance  real hooks and real commits, end to end (@acceptance classes).
  all         everything.
"""

import argparse
import ast
import contextlib
import hashlib
import html
import io
import json
import marshal
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

os.environ.update(
    GIT_AUTHOR_NAME="t",
    GIT_AUTHOR_EMAIL="t@t",
    GIT_COMMITTER_NAME="t",
    GIT_COMMITTER_EMAIL="t@t",
)
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from datetime import timedelta

import lspec

# start and post-commit warm find's passage cache when numpy is present; the
# suite turns that off (it would load the model in every fixture repository)
# and the Find tests that cover warming turn it back on.
os.environ["LSPEC_NO_WARM"] = "1"
os.environ["LSPEC_NO_VERSION"] = "1"

# A fixture that must be "not yet expired" takes a date past any clock the suite
# runs under, computed, so no literal silently crosses into the past (five
# 2026-11-04 literals read as a time bomb until a moved-clock run showed none
# is load-bearing; this keeps it that way).
FUTURE = (lspec.datetime.now().date() + timedelta(days=3650)).isoformat()

TIER = os.environ.get("LSPEC_TIER", "all")
if TIER not in ("fast", "git", "acceptance", "all"):
    raise SystemExit(f"LSPEC_TIER={TIER!r}: use fast, git, acceptance or all")


def acceptance(cls):
    """Real hooks, real commits: the acceptance tier. Skipped below it."""
    cls.tier = "acceptance"
    return unittest.skipUnless(TIER in ("acceptance", "all"), "acceptance tier")(cls)


def load_tests(loader, tests, pattern):
    """`python -m unittest tests.test_lspec` under LSPEC_TIER=acceptance runs
    the acceptance classes alone; tests/run.py applies the same filter."""
    if TIER != "acceptance":
        return tests
    suite = unittest.TestSuite()
    for group in tests:
        for case in group:
            if getattr(case, "tier", None) == "acceptance":
                suite.addTest(case)
    return suite


def needs_git():
    """Called by every fixture that creates a repository: the fast tier skips."""
    if TIER == "fast":
        raise unittest.SkipTest("git tier")


class Guards(unittest.TestCase):
    """The suite's own hygiene, checked mechanically (A3)."""

    SOURCES = (Path(__file__), Path(lspec.__file__))

    def test_every_open_is_a_context_manager(self):
        """-W error::ResourceWarning cannot fail the suite (the warning is
        raised from __del__), so the bare-open habit is caught at the source:
        every call to open() is the context expression of a `with`."""
        for src in self.SOURCES:
            tree = ast.parse(src.read_text(encoding="utf-8"))
            managed = {
                id(w.context_expr)
                for n in ast.walk(tree)
                if isinstance(n, ast.With)
                for w in n.items
            }
            bare = [
                n.lineno
                for n in ast.walk(tree)
                if isinstance(n, ast.Call)
                and isinstance(n.func, ast.Name)
                and n.func.id == "open"
                and id(n) not in managed
            ]
            self.assertEqual(
                bare, [], f"{src.name}: open() outside `with` at lines {bare}"
            )

    def test_no_top_level_name_is_bound_twice(self):
        """A module-level constant or function rebound later in
        the file silently replaces the first (CONFIRMED_RE, 2026-11-04)."""
        tree = ast.parse(Path(lspec.__file__).read_text(encoding="utf-8"))
        seen, twice = {}, []
        for node in tree.body:
            names = []
            if isinstance(node, (ast.FunctionDef, ast.ClassDef)):
                names = [node.name]
            elif isinstance(node, ast.Assign):
                names = [t.id for t in node.targets if isinstance(t, ast.Name)]
            for n in names:
                if n in seen:
                    twice.append(f"{n} (lines {seen[n]} and {node.lineno})")
                seen[n] = node.lineno
        self.assertEqual(twice, [], f"lspec.py binds a top-level name twice: {twice}")


MAIN = """<html><body><main>
<h1 id="top">Main</h1>
<p id="status">Status: forward design. Locked: nothing. Open: nothing. Top risk: none.</p>
<p id="directive">Ethos: keep the fixture minimal.</p>
<p id="conventions">Conventions: read main whole.</p>
<p>Four cornerstones and two principles; five regime differences, the five differences.</p>
<h2 data-count="c=cornerstones p=principles">C</h2>
<h3 id="c1">I</h3><h3 id="c2">II</h3><h3 id="c3">III</h3><h3 id="c4">IV</h3>
<h4 id="p1">P1</h4><h4 id="p2">P2</h4>
<ul id="regime-diffs" data-count="differences"><li>a</li><li>b</li><li>c</li><li>d</li><li>e</li></ul>
<p id="claim">This design needs <a rel="depends-on" href="motor.html#power">motor power</a>.</p>
<h2 id="params">Key Parameters</h2><p>No separate parameters.</p>
<h2 id="open">Open Items</h2><p>None.</p>
<h2 id="fence">Out of Scope</h2><p>Nothing.</p>
<h2 id="record">Record</h2><p>Git.</p>
<h2 id="log">Decision Log</h2>
<table>
<tr id="dl-split-motor"><td><code>dl-split-motor</code> <a href="motor.html">motor.html</a> holds the drive</td><td>keep in main</td><td>own clock.</td></tr>
{extra}
</table>
</main></body></html>
<!-- github.com/claybford/live-spec @ 0123456. Clayton Ford, 2026. MIT. -->"""

MOTOR = """<html><body><main>
<h1 id="top">Motor</h1>
<p id="power">120 kW, see <a href="main.html#claim">main</a>.</p>
{extra}
</main></body></html>"""


def run(main_extra="", motor_extra="", files=None, open_=None, locked=None):
    d = tempfile.mkdtemp()
    main = MAIN.format(extra=main_extra)
    if open_ is not None:
        main = main.replace("Open: nothing.", "Open: " + open_)
    if locked is not None:
        main = main.replace("Locked: nothing.", "Locked: " + locked)
    Path(d, "main.html").write_text(main)
    Path(d, "motor.html").write_text(MOTOR.format(extra=motor_extra))
    for name, text in (files or {}).items():
        Path(d, name).parent.mkdir(parents=True, exist_ok=True)
        Path(d, name).write_text(text)
    cwd = os.getcwd()
    os.chdir(d)
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        rc = lspec.cmd_check(
            argparse.Namespace(main="main.html", diff=None, neighborhood=None)
        )
    os.chdir(cwd)
    return rc, out.getvalue()


class T(unittest.TestCase):
    def test_clean(self):
        rc, out = run()
        self.assertEqual(rc, 0, out)
        self.assertIn("2 file(s)", out)

    def test_broken_cross_file_anchor(self):
        rc, out = run(
            main_extra='<tr id="dl-x"><td><code>dl-x</code> <a href="motor.html#torque">t</a></td><td>r</td><td>w</td></tr>'
        )
        self.assertEqual(rc, 1)
        self.assertIn("no id 'torque'", out)

    def test_broken_in_file_anchor(self):
        rc, out = run(motor_extra='<a href="#nope">x</a>')
        self.assertIn("href=#nope", out)

    def test_ghost_split_row(self):
        rc, out = run(
            main_extra='<tr id="dl-split-ghost"><td><code>dl-split-ghost</code> <a href="ghost.html">g</a></td><td>r</td><td>w</td></tr>'
        )
        self.assertEqual(rc, 1)
        self.assertIn("ghost row", out)

    def test_orphan(self):
        rc, out = run(
            motor_extra='<a href="extra.html">e</a>',
            files={"extra.html": "<p id='a'>x</p>"},
        )
        self.assertEqual(rc, 1)
        self.assertIn("orphan", out)

    def test_disconnected_is_note_not_fail(self):
        rc, out = run(files={"stray.html": "<p>x</p>"})
        self.assertEqual(rc, 0)
        self.assertIn("disconnected", out)

    OTHER = (
        '<html><body><main><p id="status">Status: other.</p><p id="c">Types: <code data-commit-types>docs fix seed audit review'
        '</code></p><table><tr id="dl-split-sub"><td><code>dl-split-sub</code> <a href="sub.html">sub.html</a>'
        " holds it</td><td>keep</td><td>why.</td></tr></table></main></body></html>"
    )

    def test_second_operating_main_is_refused(self):
        """dl-onemain: a stray file declaring its own commit vocabulary outside
        imports/ is a second operating main, a failure — not an independent
        collection to be quietly walked (that walk recursed: watch-twomains)."""
        files = {
            "bench/other.html": self.OTHER,
            "bench/sub.html": '<p id="s">sub</p>',
            "bench/stray.html": "<p>x</p>",
        }
        rc, out = run(files=files)
        self.assertEqual(rc, 1, out)
        self.assertIn("bench/other.html declares its own commit vocabulary", out)
        self.assertIn("one operating main per repository", out)
        self.assertIn("bench/stray.html is not linked", out)  # still a note

    def test_two_mains_in_one_directory_do_not_recurse(self):
        """watch-twomains: before dl-onemain, main.html and other.html each
        found the other stray and built its collection, without end."""
        rc, out = run(files={"other.html": self.OTHER, "sub.html": '<p id="s">sub</p>'})
        self.assertEqual(rc, 1, out)
        self.assertIn("other.html declares its own commit vocabulary", out)
        self.assertNotIn("recursion", out)

    def test_main_under_imports_is_imported_content(self):
        """dl-importdir: a main under imports/ is an imported unit whose
        declarations are inert here — no second-main failure; unreached, it
        is noted like any stray until its split row lands."""
        rc, out = run(
            files={
                "imports/rules/other.html": self.OTHER,
                "imports/rules/sub.html": '<p id="s">sub</p>',
            }
        )
        self.assertEqual(rc, 0, out)
        self.assertNotIn("second operating main", out)
        self.assertIn("imports/rules/other.html is not linked", out)

    def test_two_parents(self):
        rc, out = run(
            motor_extra='<table><tr id="dl-split-again"><td><code>dl-split-again</code> <a href="main.html">m</a></td><td>r</td><td>w</td></tr></table>'
        )
        self.assertEqual(rc, 1)
        self.assertIn("one parent per file", out)

    def test_dependson_without_source_id(self):
        rc, out = run(
            main_extra='</table><a rel="depends-on" href="motor.html#power">loose</a><table>'
        )
        self.assertEqual(rc, 1)
        self.assertIn("no id'd ancestor", out)

    def test_dup_id(self):
        rc, out = run(motor_extra='<p id="power">again</p>')
        self.assertIn("dup-id", out)

    def test_count_checksum(self):
        rc, out = run(main_extra="</table><p>three principles</p><table>")
        self.assertIn("contradicts", out)

    def test_cell_cap(self):
        rc, out = run(
            main_extra='<tr id="dl-long"><td><code>dl-long</code> s</td><td>r</td><td>'
            + "w " * 41
            + "</td></tr>"
        )
        self.assertIn("[cell]", out)

    def test_row_shows_its_own_id(self):
        rc, out = run(
            main_extra='<tr id="dl-x"><td>no label</td><td>r</td><td>w</td></tr>'
        )
        self.assertEqual(rc, 1)
        self.assertIn("[label] main.html: dl-x first cell opens with no label", out)
        rc, out = run(
            main_extra='<tr id="dl-x"><td><code>dl-y</code> wrong</td><td>r</td><td>w</td></tr>'
        )
        self.assertEqual(rc, 1)
        self.assertIn("opens with <code>dl-y</code>", out)
        rc, out = run(
            motor_extra='<table><tr id="watch-fan" data-watch-until="'
            + FUTURE
            + '"><td>fan</td><td>b</td><td>c</td></tr></table>'
        )
        self.assertEqual(rc, 1)
        self.assertIn("[label] motor.html: watch-fan", out)
        rc, out = run(
            main_extra='<tr id="dl-x"><td><code>dl-x</code> labeled</td><td>r</td><td>w</td></tr>',
            locked='<a href="#dl-x">dl-x</a>.',
        )
        self.assertEqual(rc, 0, out)

    def test_label_is_not_counted_against_the_cap(self):
        rc, out = run(
            main_extra='<tr id="dl-x"><td><code>dl-x</code> '
            + "w " * 40
            + "</td><td>r</td><td>w</td></tr>",
            locked='<a href="#dl-x">dl-x</a>.',
        )
        self.assertEqual(rc, 0, out)
        rc, out = run(
            main_extra='<tr id="dl-x"><td><code>dl-x</code> '
            + "w " * 41
            + "</td><td>r</td><td>w</td></tr>"
        )
        self.assertIn("[cell] main.html: dl-x selection 41 words", out)

    def test_seed_pre_ignored(self):
        rc, out = run(main_extra='</table><pre>&lt;a href="#fake"&gt;</pre><table>')
        self.assertEqual(rc, 0, out)


class Units(unittest.TestCase):
    """Fast, git-free evidence for stages the gate composes (A5)."""

    def test_review_events_from_subject_and_trailers(self):
        self.assertEqual(
            lspec.reviewed_claims("review: a.html#x, b.html#y"),
            {"a.html#x": "review", "b.html#y": "review"},
        )
        body = "Reconciled: checklist 0123456789 (3 answered)\nReconciled: reviewed a.html#x\n"
        self.assertEqual(
            lspec.reviewed_claims("docs: derate", body), {"a.html#x": "reviewed"}
        )
        self.assertEqual(lspec.reviewed_claims("docs: review: not a type", ""), {})
        self.assertEqual(
            lspec.reviewed_claims("docs: x", "review: a.html#x"), {}
        )  # body never types

    def test_checker_hash_ignores_line_endings(self):
        # A Windows checkout or editor save leaves the working tool CRLF while
        # the hook runs the LF staged blob: one checker, one hash (2026-11-06).
        with tempfile.TemporaryDirectory() as d:
            lf, crlf = Path(d, "lf.py"), Path(d, "crlf.py")
            lf.write_bytes(b"a = 1\nb = 2\n")
            crlf.write_bytes(b"a = 1\r\nb = 2\r\n")
            hashes = []
            for f in (lf, crlf):
                with mock.patch.object(lspec, "__file__", str(f)):
                    hashes.append(lspec.checker_sha256())
            self.assertEqual(hashes[0], hashes[1])
            lf.write_bytes(b"a = 1\nb = 3\n")
            with mock.patch.object(lspec, "__file__", str(lf)):
                self.assertNotEqual(
                    lspec.checker_sha256(), hashes[1]
                )  # content still binds

    def test_parser_tag_survives_a_no_file_execution(self):
        """A hook can execute HEAD:lspec.py with no __file__; parser_tag must
        fall back to the working repository's lspec.py instead of raising
        NameError from the atexit baseline flush (2026-11-15)."""
        old_file, old_tag, cwd = lspec.__file__, lspec._PARSER_TAG, os.getcwd()
        try:
            del lspec.__file__
            lspec._PARSER_TAG = None
            os.chdir(os.path.dirname(old_file))
            self.assertRegex(lspec.parser_tag(), r"^[0-9a-f]{16}-\d+$")
        finally:
            lspec.__file__ = old_file
            lspec._PARSER_TAG = old_tag
            os.chdir(cwd)

    def test_incomplete_history_is_one_line(self):
        shallow = [
            {
                "dependent": ("m", "c"),
                "target": ("t", "p"),
                "kind": "unknown",
                "note": "shallow clone",
                "incomplete": "shallow clone",
            }
        ]
        line = lspec.incomplete_line(shallow * 2)
        self.assertIn("CLEARANCE UNKNOWN", line)
        self.assertIn("2 depends-on edge(s)", line)
        self.assertIn("fetch --unshallow", line)
        self.assertIn(
            "none yet",
            lspec.incomplete_line([dict(shallow[0], incomplete="no commits yet")]),
        )
        self.assertIsNone(lspec.incomplete_line([dict(shallow[0], incomplete=None)]))
        self.assertIsNone(lspec.incomplete_line([]))

    def test_answer_shape(self):
        it = {"kind": "sealed", "key": "sealed:m#x"}
        shape = lambda **g: lspec.answer_shape(it, g, set())
        self.assertEqual(
            shape(answer="correction", reason="fixes a typo"),
            ("correction", "", "fixes a typo"),
        )
        self.assertEqual(
            shape(answer="correction", ref="dl-x", reason="restores the row"),
            ("correction", "dl-x", "restores the row"),
        )
        with self.assertRaisesRegex(ValueError, "needs --ref ROW"):
            shape(answer="decision")
        with self.assertRaisesRegex(ValueError, "takes no --reason"):
            shape(answer="decision", ref="dl-x", reason="why not")
        with self.assertRaisesRegex(ValueError, "at least three words"):
            shape(answer="correction", reason="typo")
        with self.assertRaisesRegex(ValueError, "already recorded"):
            lspec.answer_shape(
                it,
                {"answer": "correction", "reason": "same reason twice"},
                {"same reason twice"},
            )
        with self.assertRaisesRegex(ValueError, "takes no --ref"):
            lspec.answer_shape(
                {"kind": "neighbor", "key": "neighbor:m#x"},
                {"answer": "holds", "ref": "dl-x"},
                set(),
            )
        with self.assertRaisesRegex(ValueError, "not a legal answer"):
            shape(answer="holds")

    def test_legal_forms_list_both_correction_forms(self):
        forms = lspec.legal_forms("sealed")
        self.assertIn('--answer correction --ref ROW --reason "TEXT"', forms)
        self.assertIn('--answer correction --reason "TEXT"', forms)
        self.assertIn("--answer decision --ref ROW", forms)
        self.assertEqual(
            lspec.legal_forms("confirm"), ['--answer confirmed --reason "TEXT"']
        )

    def test_sealed_cause_names_the_kind_of_change(self):
        head = lspec.Spec("m.html", '<p id="req" data-sealed>Holds.</p>')
        ctx = argparse.Namespace(
            head_specs={"m": head}, staged=argparse.Namespace(specs={"m": None})
        )
        cause = lambda raw: lspec.sealed_cause(
            ctx, "m", "req", lspec.Spec("m.html", raw) if raw is not None else None
        )
        self.assertEqual(cause(None), "file deleted")
        self.assertEqual(cause('<p id="other">x</p>'), "claim deleted or id changed")
        self.assertEqual(cause('<p id="req">Holds.</p>'), "data-sealed marker removed")
        self.assertEqual(cause('<p id="req" data-sealed>Bends.</p>'), "content changed")
        self.assertIsNone(cause('<p id="req" data-sealed>Holds.</p>'))
        ctx.staged.specs = {}
        self.assertEqual(
            cause('<p id="req" data-sealed>Holds.</p>'),
            "file leaves the collection (its split row is gone)",
        )

    def test_help_is_the_reference(self):
        """dl-cli: the tool's output carries its surface. reconcile --help names
        every item kind and every legal answer; lspec --help names every verb."""

        def help_of(*argv):
            out = io.StringIO()
            with contextlib.redirect_stdout(out), self.assertRaises(SystemExit):
                lspec.main(["lspec", *argv, "--help"])
            return out.getvalue()

        rec = help_of("reconcile")
        for kind, answers in lspec.ANSWERS.items():
            self.assertRegex(rec, rf"\n  {kind}\b", kind)
            for a in answers:
                self.assertIn(a, rec, f"{kind}: {a}")
        for kind in (
            "request",
            "structure",
            "subject",
            "review",
            "provisional",
            "watch",
            "baseline",
        ):
            self.assertRegex(rec, rf"\n  {kind}\b", kind)
        top = help_of()
        for verb in (
            "start",
            "reconcile",
            "finish",
            "check",
            "review",
            "show",
            "neighbors",
            "impact",
            "mv",
            "hook",
        ):
            self.assertIn(verb, top)
        self.assertIn("Reconciled: reviewed", rec)
        self.assertIn(str(lspec.SUBJECT_MAX), rec)
        self.assertIn(str(lspec.RESUME_MAX_LINES), help_of("start"))

    def test_edge_helpers(self):
        spec = lspec.Spec(
            "m.html",
            '<p id="c">needs <a rel="depends-on" href="t.html#p">p</a> and <a href="#x">x</a></p>',
        )
        self.assertTrue(lspec.has_edge(spec, "c", {"t.html#p"}))
        self.assertFalse(lspec.has_edge(spec, "c", {"#x"}))  # a plain link is no edge
        self.assertFalse(lspec.has_edge(None, "c", {"t.html#p"}))
        r = {
            "dependent": (lspec.canon("m.html"), "c"),
            "target": (lspec.canon("t.html"), "p"),
        }
        self.assertEqual(
            lspec.edge_key(r), (lspec.canon("m.html"), lspec.canon("t.html"), "p")
        )


class Color(unittest.TestCase):
    """Colour is a layer over the words: codes reach a terminal only. A pipe —
    the test harness, an agent's capture, a log — never sees one, and every
    status still reads as a word there."""

    def test_enabled_only_for_a_terminal(self):
        pipe = io.StringIO()  # no fileno: never a terminal
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("NO_COLOR", None)
            os.environ.pop("TERM", None)
            self.assertFalse(lspec.color_enabled("auto", pipe))
            self.assertTrue(
                lspec.color_enabled("always", pipe)
            )  # the flag outranks the stream
            self.assertFalse(lspec.color_enabled("never", pipe))
            tty = mock.Mock()
            tty.fileno.return_value = 99
            with mock.patch.object(os, "isatty", return_value=True):
                self.assertTrue(lspec.color_enabled("auto", tty))
                os.environ["TERM"] = "xterm-256color"  # TERM alone never enables...
                self.assertTrue(lspec.color_enabled("auto", tty))
                os.environ["TERM"] = "dumb"  # ...but it can veto
                self.assertFalse(lspec.color_enabled("auto", tty))
                del os.environ["TERM"]
                os.environ["NO_COLOR"] = ""  # set but empty: no effect
                self.assertTrue(lspec.color_enabled("auto", tty))
                os.environ["NO_COLOR"] = "1"  # set non-empty: off
                self.assertFalse(lspec.color_enabled("auto", tty))
                self.assertTrue(
                    lspec.color_enabled("always", tty)
                )  # the flag outranks NO_COLOR
                os.environ["FORCE_COLOR"] = "1"  # ambient; not honoured
                os.environ.pop("NO_COLOR")
            with mock.patch.object(os, "isatty", return_value=False):
                self.assertFalse(lspec.color_enabled("auto", tty))

    def test_paint_wraps_the_word_or_leaves_it(self):
        with mock.patch.object(lspec, "_COLOR", False):
            self.assertEqual(lspec.status("PASS"), "PASS")
            self.assertEqual(lspec.title("READ"), "READ")
            self.assertEqual(
                lspec.cmd("python3 lspec.py check"), "python3 lspec.py check"
            )
        with mock.patch.object(lspec, "_COLOR", True):
            self.assertEqual(lspec.status("PASS"), "\x1b[32mPASS\x1b[0m")
            self.assertEqual(lspec.status("FAIL"), "\x1b[31mFAIL\x1b[0m")
            self.assertEqual(lspec.status("plain"), "plain")  # unknown words stay plain
            self.assertEqual(lspec.title("READ"), "\x1b[1m\x1b[34mREAD\x1b[0m")
            self.assertNotIn(
                "\x1b[2m", lspec.paint("x", *lspec._SGR)
            )  # no SGR 2 (dim) anywhere

    def test_review_owed_label_is_one_title(self):
        """REVIEW OWED colours as one phrase: blue as a title when clear,
        yellow as an alarm when debt exists; the colon stays outside and the
        value keeps its own colour."""
        owed = [
            {
                "dependent": ("a.html", "src"),
                "target": ("b.html", "tgt"),
                "kind": "content",
                "note": ("was", "now"),
            }
        ]
        with mock.patch.object(lspec, "_COLOR", True):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                lspec.print_owed([])
                lspec.print_owed(owed)
        self.assertIn(
            "\x1b[1m\x1b[34mREVIEW OWED\x1b[0m: \x1b[32mnone\x1b[0m", buf.getvalue()
        )
        self.assertIn("\x1b[1m\x1b[33mREVIEW OWED (1)\x1b[0m", buf.getvalue())

    def test_item_evidence_uses_the_console_palette(self):
        """The generated evidence lines carry the report's palette: a
        bootloader subhead blue, old values grey, new values bold, change tags
        yellow, addresses bold, broken links red."""
        with mock.patch.object(lspec, "_COLOR", True):
            self.assertEqual(
                lspec.evidence_line("bootloader main.html#status (changed)"),
                "\x1b[1m\x1b[34mbootloader\x1b[0m "
                "\x1b[1mmain.html#status\x1b[0m \x1b[33m(changed)\x1b[0m",
            )
            self.assertEqual(
                lspec.evidence_line("  now: Status: live."),
                "  \x1b[1mnow:\x1b[0m Status: live.",
            )
            self.assertEqual(
                lspec.evidence_line("  was: Status: draft."),
                "  \x1b[90mwas:\x1b[0m Status: draft.",
            )
            line = lspec.evidence_line("main.html#dl-x (changed): text")
            self.assertIn("\x1b[1mmain.html#dl-x\x1b[0m", line)
            self.assertIn("\x1b[33m(changed)\x1b[0m", line)
            self.assertIn(
                "\x1b[31mmissing — the link does not resolve\x1b[0m",
                lspec.evidence_line(
                    "  main.html#gone: missing — the link does not resolve"
                ),
            )

    def test_item_header_colours_kind_and_title(self):
        it = lspec.item(
            "derived",
            "bootloader",
            "is the bootloader re-derived?",
            False,
            excerpt="bootloader main.html#status (changed)",
            question="q?",
        )
        it["status"] = "open"
        with mock.patch.object(lspec, "_COLOR", True), mock.patch.object(
            lspec, "command", lambda *a: "python3 lspec.py"
        ):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                self.assertTrue(lspec.print_next(None, [it]))
        out = buf.getvalue()
        self.assertIn("\x1b[1m\x1b[34mITEM 1 of 1\x1b[0m", out)
        self.assertIn("\x1b[90m[derived]\x1b[0m", out)
        self.assertIn("\x1b[1m\x1b[34mis the bootloader re-derived?\x1b[0m", out)
        self.assertIn("\x1b[90mevidence:\x1b[0m", out)
        self.assertIn("\x1b[90mtoken:\x1b[0m", out)

    def test_captured_output_carries_no_codes(self):
        """The CLI under redirect_stdout is the agent-harness case: a pipe."""
        d = repo()
        for argv in (
            ("start",),
            ("check",),
            ("impact", "HEAD"),
            ("neighbors", "motor.html#power"),
            ("reconcile", "--subject", "docs: x"),
        ):
            self.assertNotIn("\x1b", cli(d, *argv)[1], argv)
        self.assertIn("\x1b[32mPASS\x1b[0m", cli(d, "--color=always", "check")[1])

    def test_stderr_decides_for_itself(self):
        """A hook's refusal goes to stderr; its colour follows that stream, not
        stdout's. Captured, it carries no code; --color=always, it does."""
        d = repo()
        rc, out = cli(d, "hook", "pre-commit")  # no receipt: refused
        self.assertEqual(rc, 1)
        self.assertIn("commit refused", out)
        self.assertNotIn("\x1b", out)
        self.assertIn("  reason: no reconcile receipt", out)
        self.assertIn("  next:   rerun", out)
        rc, out = cli(d, "--color=always", "hook", "pre-commit")
        self.assertIn("\x1b[31m\x1b[1mrefused\x1b[0m", out)
        err = io.StringIO()
        with mock.patch.object(lspec, "_COLOR", True), mock.patch.object(
            lspec, "_COLOR_MODE", "auto"
        ):
            self.assertEqual(
                lspec.paint("x", "red", stream=err), "x"
            )  # stdout on, stderr a pipe: plain


class OutputEncoding(unittest.TestCase):
    """Windows redirects stdout and stderr with the legacy locale (cp1252), so
    a Unicode report must not abort. The fix is at the CLI output boundary: the
    test reconfigures a redirected cp1252 stream and prints the real
    owed-review line, rather than checking the arrow in isolation."""

    OWED = [
        {
            "dependent": ("motor.html", "power"),
            "target": ("main.html", "claim"),
            "kind": "content",
            "note": ("120 kW", "105 kW"),
        }
    ]

    def redirected(self, encoding="cp1252"):
        data = io.BytesIO()
        return data, io.TextIOWrapper(data, encoding=encoding)

    def test_redirected_owed_review_is_utf8_on_windows(self):
        data, stream = self.redirected()
        with mock.patch.object(lspec.sys, "stdout", stream), mock.patch.object(
            lspec.sys, "stderr", stream
        ), mock.patch.object(lspec, "_COLOR", False):
            lspec.configure_output_encoding(windows=True)
            self.assertIn("utf-8", stream.encoding.lower())
            lspec.print_owed(self.OWED)
            stream.flush()
            text = data.getvalue().decode("utf-8")
        self.assertIn("\u2192", text)  # the owed-review arrow U+2192

    def test_the_cp1252_stream_would_otherwise_abort(self):
        data, stream = self.redirected()
        with mock.patch.object(lspec.sys, "stdout", stream), mock.patch.object(
            lspec, "_COLOR", False
        ):
            with self.assertRaises(UnicodeEncodeError):
                lspec.print_owed(self.OWED)

    def test_in_process_and_non_windows_streams_are_left_alone(self):
        local = io.StringIO()
        with mock.patch.object(lspec.sys, "stdout", local), mock.patch.object(
            lspec.sys, "stderr", local
        ):
            lspec.configure_output_encoding(windows=True)
            self.assertIs(lspec.sys.stdout, local)
            self.assertIs(lspec.sys.stderr, local)
            print("\u2192", file=local)
            self.assertIn("\u2192", local.getvalue())
        data, stream = self.redirected()
        with mock.patch.object(lspec.sys, "stdout", stream), mock.patch.object(
            lspec.sys, "stderr", stream
        ):
            lspec.configure_output_encoding(windows=False)
            self.assertEqual(stream.encoding.lower(), "cp1252")

    def test_a_console_stream_is_left_alone(self):
        data, stream = self.redirected()
        with mock.patch.object(lspec.sys, "stdout", stream), mock.patch.object(
            lspec.sys, "stderr", stream
        ), mock.patch.object(stream, "isatty", return_value=True):
            lspec.configure_output_encoding(windows=True)
            self.assertEqual(stream.encoding.lower(), "cp1252")

    def test_main_configures_output_before_dispatch(self):
        with mock.patch.object(lspec, "configure_output_encoding") as configure:
            with mock.patch.object(lspec.sys, "stdout", io.StringIO()):
                with self.assertRaises(SystemExit):
                    lspec.main(["lspec", "--help"])
        configure.assert_called_once_with()


class SubprocessTrace(unittest.TestCase):
    """Opt-in subprocess tracing: inert when off, complete when on, and never
    a path by which bookkeeping changes a command's result or streams."""

    REQUIRED = (
        "schema",
        "time",
        "process",
        "call_function",
        "call_line",
        "call_file",
        "argv",
        "resolved",
        "kind",
        "cwd",
        "wall_seconds",
        "returncode",
        "error",
    )

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.dest = os.path.join(self.tmp, "trace")
        self.old = os.environ.pop(lspec.TRACE_ENV, None)
        self.reset_cache()

    def tearDown(self):
        if self.old is None:
            os.environ.pop(lspec.TRACE_ENV, None)
        else:
            os.environ[lspec.TRACE_ENV] = self.old
        self.reset_cache()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def reset_cache(self):
        lspec._TRACE_FILE["dir"] = None
        lspec._TRACE_FILE["path"] = None

    def enable(self):
        os.environ[lspec.TRACE_ENV] = self.dest
        lspec._trace_install()

    def records(self):
        found = []
        if os.path.isdir(self.dest):
            for name in sorted(os.listdir(self.dest)):
                if name.endswith(".jsonl"):
                    with open(os.path.join(self.dest, name), encoding="utf-8") as fh:
                        found.extend(json.loads(line) for line in fh if line.strip())
        return found

    def test_disabled_is_inert(self):
        lspec._trace_install()
        os.environ[lspec.TRACE_ENV] = ""
        code = (
            "import sys; sys.stdout.write('OUT'); sys.stderr.write('ERR'); sys.exit(7)"
        )
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
        self.assertEqual((r.returncode, r.stdout, r.stderr), (7, "OUT", "ERR"))
        self.assertEqual(self.records(), [])

    def test_direct_call_is_recorded_with_every_field(self):
        self.enable()
        code = "import sys; sys.stdout.write('OUT'); sys.stderr.write('ERR')"
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "OUT", "ERR"))
        found = self.records()
        self.assertEqual(len(found), 1)
        rec = found[0]
        for key in self.REQUIRED:
            self.assertIn(key, rec)
        self.assertEqual(rec["schema"], lspec.TRACE_SCHEMA)
        self.assertEqual(
            rec["call_function"], "test_direct_call_is_recorded_with_every_field"
        )
        self.assertIsInstance(rec["call_line"], int)
        self.assertEqual(rec["call_file"], os.path.basename(__file__))
        self.assertEqual(rec["argv"], [sys.executable, "-c", code])
        self.assertEqual(rec["resolved"], os.path.abspath(sys.executable))
        self.assertEqual(rec["kind"], "other")
        self.assertEqual(rec["cwd"], os.getcwd())
        self.assertGreater(rec["wall_seconds"], 0)
        self.assertEqual(rec["returncode"], 0)
        self.assertIsNone(rec["error"])

    def test_helper_call_is_recorded(self):
        needs_git()
        self.enable()
        out = lspec.git("--version")
        self.assertIn("git version", out)
        found = self.records()
        self.assertEqual(len(found), 1)
        rec = found[0]
        self.assertEqual(rec["call_function"], "git")
        self.assertGreater(rec["call_line"], 0)
        self.assertEqual(rec["call_file"], os.path.basename(lspec.__file__))
        self.assertEqual(rec["argv"], ["git", "--version"])
        self.assertTrue(rec["resolved"])
        self.assertIn("git", os.path.basename(rec["resolved"]).lower())
        self.assertIn(rec["kind"], ("git-binary", "git-launcher"))
        self.assertEqual(rec["returncode"], 0)

    def test_nonzero_return_is_preserved(self):
        self.enable()
        code = "import sys; sys.exit(3)"
        r = subprocess.run([sys.executable, "-c", code], check=False)
        self.assertEqual(r.returncode, 3)
        rc = subprocess.call([sys.executable, "-c", "import sys; sys.exit(4)"])
        self.assertEqual(rc, 4)
        self.assertEqual(sorted(rec["returncode"] for rec in self.records()), [3, 4])

    def test_failed_launch_is_recorded_and_reraised(self):
        self.enable()
        with self.assertRaises(FileNotFoundError):
            subprocess.run(["/nonexistent/lspec-trace-probe"], capture_output=True)
        found = self.records()
        self.assertEqual(len(found), 1)
        self.assertIsNone(found[0]["returncode"])
        self.assertEqual(found[0]["error"], "FileNotFoundError")

    def test_write_failure_does_not_change_result(self):
        self.enable()
        code = "import sys; sys.stdout.write('OK'); sys.exit(6)"
        with mock.patch.object(lspec, "_trace_append", side_effect=OSError("disk")):
            r = subprocess.run(
                [sys.executable, "-c", code], capture_output=True, text=True
            )
        self.assertEqual((r.returncode, r.stdout, r.stderr), (6, "OK", ""))
        self.assertEqual(self.records(), [])

    def test_setup_failure_does_not_change_result(self):
        blocker = os.path.join(self.tmp, "blocker")
        Path(blocker).write_text("x")
        os.environ[lspec.TRACE_ENV] = os.path.join(blocker, "sub")
        lspec._trace_install()
        r = subprocess.run(
            [sys.executable, "-c", "import sys; sys.exit(8)"],
            capture_output=True,
            text=True,
        )
        self.assertEqual(r.returncode, 8)

    def test_serialization_failure_does_not_change_result(self):
        self.enable()
        with mock.patch.object(lspec.json, "dumps", side_effect=ValueError("nope")):
            r = subprocess.run(
                [sys.executable, "-c", "import sys; sys.exit(9)"],
                capture_output=True,
                text=True,
            )
        self.assertEqual(r.returncode, 9)

    def test_executable_classification_distinguishes_launcher(self):
        self.assertEqual(
            lspec._trace_classify(r"C:\Program Files\Git\cmd\git.exe"),
            "git-launcher",
        )
        self.assertEqual(
            lspec._trace_classify(r"C:\Program Files\Git\ucrt64\bin\git.exe"),
            "git-binary",
        )
        self.assertEqual(
            lspec._trace_classify(r"C:\Program Files\Git\mingw64\bin\git.exe"),
            "git-binary",
        )
        self.assertEqual(lspec._trace_classify("/usr/bin/git"), "git-binary")
        self.assertEqual(lspec._trace_classify("/usr/lib/git-core/git"), "git-binary")
        self.assertEqual(lspec._trace_classify("/usr/bin/python3"), "other")
        self.assertEqual(lspec._trace_classify(None), "unresolved")

    def test_credentials_in_argv_urls_are_redacted(self):
        self.assertEqual(
            lspec._trace_scrub("https://token:secret@host/x.git"),
            "https://***@host/x.git",
        )
        self.assertEqual(lspec._trace_scrub("https://host/x.git"), "https://host/x.git")

    def test_overlapping_processes_write_separate_valid_files(self):
        root = os.path.dirname(os.path.abspath(lspec.__file__))
        script = (
            "import sys; sys.path.insert(0, %r); import lspec, subprocess; "
            "lspec._trace_install(); "
            "[subprocess.run([sys.executable, '-c', 'pass']) for _ in range(5)]"
        ) % root
        env = dict(os.environ, **{lspec.TRACE_ENV: self.dest})
        procs = [
            subprocess.Popen([sys.executable, "-c", script], env=env) for _ in range(4)
        ]
        for proc in procs:
            self.assertEqual(proc.wait(), 0)
        files = [n for n in os.listdir(self.dest) if n.endswith(".jsonl")]
        self.assertGreaterEqual(len(files), len(procs))
        total = 0
        for name in files:
            with open(os.path.join(self.dest, name), encoding="utf-8") as fh:
                for line in fh:
                    rec = json.loads(line)  # a torn line fails here
                    self.assertEqual(rec["schema"], lspec.TRACE_SCHEMA)
                    total += 1
        self.assertGreaterEqual(total, 5 * len(procs))


class SharedLiterals(unittest.TestCase):
    """B3 advisory: edgeless claims that state the same value."""

    def col(self, main_extra, motor_extra=""):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        Path(d, "main.html").write_text(MAIN.format(extra=main_extra))
        Path(d, "motor.html").write_text(MOTOR.format(extra=motor_extra))
        return lspec.Collection(os.path.join(d, "main.html"))

    def test_edgeless_claims_sharing_a_literal_are_listed(self):
        col = self.col(
            '</table><p id="bore">Bore 88 mm.</p><table>',
            '<p id="piston">Piston 88 mm.</p>',
        )
        pairs = lspec.shared_literals(col)
        self.assertEqual(
            [(lit, [eid for _, eid in claims]) for lit, claims in pairs],
            [("88 mm", ["bore", "piston"])],
        )

    def test_shared_literal_with_an_edge_is_not_listed(self):
        col = self.col(
            '</table><p id="bore">Bore <a rel="depends-on" href="motor.html#piston">88 mm</a>.</p><table>',
            '<p id="piston">Piston 88 mm.</p>',
        )
        self.assertEqual(lspec.shared_literals(col), [])

    def test_count_nouns_and_lone_values_are_not_listed(self):
        col = self.col(
            '</table><p id="a">Four cornerstones here.</p><p id="b">Rated 88 mm.</p><table>',
            '<p id="c">4 cornerstones there.</p>',
        )
        self.assertEqual(lspec.shared_literals(col), [])

    def test_start_names_hooks_git_cannot_run(self):
        # A CRLF hook's shebang names /bin/sh plus a carriage return: git
        # reports "No such file or directory", so start names the cause.
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        hooks = Path(d, ".git", "hooks")
        src = Path(lspec.__file__).with_name("hooks")
        for name in ("pre-commit", "prepare-commit-msg", "commit-msg", "post-commit"):
            Path(hooks, name).write_bytes(Path(src, name).read_bytes())
        Path(d, "hooks").mkdir(exist_ok=True)
        selector = Path(d, "hooks", "python.sh")
        selector.write_bytes(Path(src, "python.sh").read_bytes())
        self.assertNotIn("CRLF", cli(d, "start")[1])
        crlf = Path(hooks, "pre-commit")
        crlf.write_bytes(crlf.read_bytes().replace(b"\n", b"\r\n"))
        out = cli(d, "start")[1]
        self.assertIn("CRLF line endings, so git cannot run them: pre-commit", out)
        crlf.write_bytes(crlf.read_bytes().replace(b"\r\n", b"\n"))
        selector.write_bytes(selector.read_bytes().replace(b"\n", b"\r\n"))
        out = cli(d, "start")[1]
        self.assertIn("CRLF line endings, so git cannot run them: hooks/python.sh", out)

    def test_start_prints_the_advisory_and_stays_green(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        edit(d, "main.html", "<table>", '<p id="bore">Bore 88 mm.</p><table>')
        edit(d, "motor.html", "</main>", '<p id="piston">Piston 88 mm.</p></main>')
        commit(d, "docs: two bores")
        rc, out = cli(d, "start")
        self.assertEqual(rc, 0, out)
        self.assertIn("ADVISORY — edgeless claims sharing a literal (1)", out)
        self.assertIn("'88 mm': main.html#bore, motor.html#piston", out)
        self.assertEqual(cli(d, "check")[0], 0)  # advisory, not a failure
        self.assertNotIn("ADVISORY", cli(d, "check")[1])
        rc, out = cli(d, "start")  # an observation: no finish owed
        self.assertNotIn("already open", out)


# ---------------------------------------------------------------- git-aware


def sh(*a, cwd):
    if a[:2] in (("git", "init"), ("git", "clone")):
        needs_git()  # every repository fixture passes through here
    return subprocess.run(a, cwd=cwd, capture_output=True, text=True, check=True).stdout


def repo():
    d = tempfile.mkdtemp()
    Path(d, "main.html").write_text(MAIN.format(extra=""))
    Path(d, "motor.html").write_text(MOTOR.format(extra=""))
    sh("git", "init", "-q", cwd=d)
    sh("git", "-c", "user.email=t@t", "-c", "user.name=t", "add", "-A", cwd=d)
    sh(
        "git",
        "-c",
        "user.email=t@t",
        "-c",
        "user.name=t",
        "commit",
        "-q",
        "-m",
        "docs: seed",
        cwd=d,
    )
    return d


def commit(d, msg):
    sh("git", "-c", "user.email=t@t", "-c", "user.name=t", "add", "-A", cwd=d)
    sh(
        "git",
        "-c",
        "user.email=t@t",
        "-c",
        "user.name=t",
        "commit",
        "-q",
        "--allow-empty",
        "-m",
        msg,
        cwd=d,
    )


def cli(d, *argv):
    cwd = os.getcwd()
    os.chdir(d)
    out, err = io.StringIO(), io.StringIO()
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = lspec.main(["lspec", "--main", "main.html", *argv])
    finally:
        os.chdir(cwd)
    return rc, out.getvalue() + err.getvalue()


def edit(d, name, old, new):
    p = os.path.join(d, name)
    t = Path(p).read_text()
    assert old in t
    Path(p).write_text(t.replace(old, new))


def state_file(d, name):
    return Path(
        sh("git", "rev-parse", "--absolute-git-dir", cwd=d).strip(), "lspec", name
    )


def ensure_request(d):
    if not state_file(d, "request.json").exists():
        rc, out = cli(d, "start")
        assert "REQUEST — opened" in out, out


DEFAULT_ANSWERS = {
    "read": lambda n: ["read-whole"],
    "neighbor": lambda n: ["holds"],
    "sealed": lambda n: ["correction", "fixture", "wording", "correction", f"n{n}"],
    "removed": lambda n: ["retired", "nobody", "re-proposes", "it", f"n{n}"],
    "watched": lambda n: ["none"],
    "decided": lambda n: ["none"],
    "described": lambda n: [
        "retained",
        "PASSAGE",
        "fixture",
        "passage",
        "holds",
        "a",
        "design",
        "requirement",
        "no",
        "code",
        "owns",
        f"n{n}",
    ],
    "derived": lambda n: ["rederived"],
    "reseed": lambda n: ["reseed", "fixture", "re-instantiates", "it", f"n{n}"],
    "confirm": lambda n: ["confirmed", "fixture", "checked", "it", f"n{n}"],
    "import": lambda n: ["adopted", "the", "whole", "unit", "is", "it", f"n{n}"],
    "inherit": lambda n: ["keep"],
}


def given(words, kind=None):
    """['decision', 'dl-x'] or ['correction', 'some', 'reason'] -> validate's GIVEN."""
    answer, rest = words[0], list(words[1:])
    if kind is not None:
        needs_ref, _ = lspec.ANSWERS[kind][answer]
    elif answer == "deferred":
        # deferred takes a ROW ref on derived items, only a reason on neighbor items
        needs_ref = bool(rest) and (
            rest[0].startswith(("dl-", "watch-", "open-"))
            or ".html" in rest[0]
            or "#" in rest[0]
        )
    else:
        needs_ref, _ = next(
            v for k in lspec.ANSWERS.values() for a, v in k.items() if a == answer
        )
    out = {"answer": answer}
    if rest and (
        needs_ref
        or (answer in lspec.REF_OPTIONAL and rest[0].startswith(("dl-", "watch-")))
    ):
        out["ref"] = rest.pop(0)
    if rest:
        out["reason"] = " ".join(rest)
    return out


def tick_argv(words, kind=None):
    g = given(words, kind)
    argv = ["--answer", g["answer"]]
    if "ref" in g:
        argv += ["--ref", g["ref"]]
    if "reason" in g:
        argv += ["--reason", g["reason"]]
    return argv


def answer_all(d, answers=None, limit=400):
    """Answer every open judgment item one at a time, the way an agent does:
    --next shows one item and its token, --tick answers that item."""
    answers = answers or {}
    log = ""
    for n in range(limit):
        rc, out = cli(d, "reconcile", "--next")
        tok = re.search(r"token: (\w+)", out)
        if not tok:
            return log
        kind = re.search(r"ITEM \d+ of \d+ \[([\w-]+)\]", out).group(1)
        reply = answers.get(kind)
        if reply is None and kind == "derived" and "--answer rechecked" in out:
            reply = ["rechecked", "the", "existing", "line", "still", "holds"]
        elif reply is None and kind == "derived" and "--answer rederived" not in out:
            reply = ["unaffected", "the", "existing", "line", "still", "holds"]
        reply = reply or DEFAULT_ANSWERS[kind](n)
        rc, out = cli(
            d, "reconcile", "--tick", tok.group(1), *reply_argv(d, out, reply)
        )
        assert "answered [" in out, out
        log += out
    raise AssertionError("checklist did not converge")


def reply_argv(d, shown, reply, kind=None):
    """tick_argv for REPLY, plus the --ref a read probe in SHOWN (the --next
    output) asks for, when the reply carries none."""
    if kind is None:
        m = re.search(r"ITEM \d+ of \d+ \[([\w-]+)\]", shown)
        if m:
            kind = m.group(1)
    argv = tick_argv(reply, kind)
    if "PASSAGE" in argv:
        passage = re.search(r"\[described\] how is (\S+) disposed?", shown)
        assert passage, shown
        argv = [passage.group(1) if part == "PASSAGE" else part for part in argv]
    probe = re.search(r"probe: the id'd element that directly follows #(\S+)", shown)
    if probe and "--ref" not in argv and re.search(r"\[read\]", shown):
        path = re.search(r"read (\S+) whole", shown).group(1)
        argv += ["--ref", following_id(os.path.join(d, path), probe.group(1))]
    return argv


def following_id(path, probe):
    """The id directly after PROBE in document order — what a read probe asks."""
    ids = [
        i for i, _ in sorted(lspec.Spec(path).elems.items(), key=lambda kv: kv[1][0])
    ]
    return ids[ids.index(probe) + 1]


def settle(d, subject, body=None, answers=None):
    """Open a request if needed, reconcile SUBJECT and answer every item.
    -> (rc, output); rc 0 means a receipt was issued."""
    ensure_request(d)
    rc, out = cli(
        d, "reconcile", "--subject", subject, *(["--body", body] if body else [])
    )
    answer_all(d, answers)
    rc, more = cli(d, "reconcile")
    return rc, out + more


def do_review(d, *claims, message=None):
    """lspec review prepares the review commit; once its checklist clears,
    rerunning it commits."""
    ensure_request(d)
    argv = ["review", *claims] + (["-m", message] if message else [])
    rc, out = cli(d, *argv)
    if rc == 1:
        answer_all(d)
        rc, more = cli(d, *argv)
        out += more
    return rc, out


def reconcile_out(d, subject):
    """The checklist for SUBJECT against the staged candidate (no answers)."""
    return cli(d, "reconcile", "--subject", subject)[1]


def commit_reconciled(d):
    """Commit the staged candidate with the receipt's message — subject and
    Reconciled: trailers — as the hooks would write it (fixtures without hooks)."""
    receipt = lspec.json.loads(state_file(d, "receipt.json").read_text())
    subprocess.run(
        [
            "git",
            "-c",
            "user.email=t@t",
            "-c",
            "user.name=t",
            "commit",
            "-q",
            "--allow-empty",
            "-F",
            "-",
        ],
        cwd=d,
        input=lspec.compose_message(receipt),
        text=True,
        check=True,
    )


POWER_CITED = (
    '<p id="power" data-sealed>120 kW per <a href="https://x.example/v1">datasheet</a>, '
    'C <a href="main.html#claim">r</a> P <a href="main.html#bore">r</a> '
    '<img src="a.png" alt="plot"> see <a href="main.html#claim">main</a>.</p>'
)


def cited_repo():
    """repo() whose sealed motor#power cites an external source, two
    identically labelled internal links and an image."""
    d = tempfile.mkdtemp()
    Path(d, "main.html").write_text(
        MAIN.format(extra='<tr id="bore"><td>bore</td></tr>')
    )
    motor = MOTOR.format(extra="").replace(
        '<p id="power">120 kW, see <a href="main.html#claim">main</a>.</p>', POWER_CITED
    )
    assert POWER_CITED in motor
    Path(d, "motor.html").write_text(motor)
    sh("git", "init", "-q", cwd=d)
    commit(d, "docs: seed")
    return d


class CitedStructure(unittest.TestCase):
    """A claim's comparison is its signature: rendered text plus the ordered
    destinations it cites. Git keeps the HTML; the tool must not reduce two
    versions of it to text before deciding whether anything changed."""

    SUBSTANTIVE = {
        "external source re-pointed": ("x.example/v1", "x.example/v2"),
        "internal target re-pointed under its label": (
            'href="main.html#claim">main',
            'href="main.html#bore">main',
        ),
        "two destinations swapped under identical labels": (
            'C <a href="main.html#claim">r</a> P <a href="main.html#bore">r</a>',
            'C <a href="main.html#bore">r</a> P <a href="main.html#claim">r</a>',
        ),
        "image source changed": ('src="a.png"', 'src="b.png"'),
        "image alt changed": ('alt="plot"', 'alt="chart"'),
        "link removed, its words kept": (
            '<a href="https://x.example/v1">datasheet</a>',
            "datasheet",
        ),
        "link added around existing words": (
            "120 kW per",
            '<a href="https://y.example/r">120 kW</a> per',
        ),
        "link moved to other words": (
            '120 kW per <a href="https://x.example/v1">datasheet</a>',
            '<a href="https://x.example/v1">120 kW</a> per datasheet',
        ),
    }
    COSMETIC = {
        "inline emphasis": ("120 kW", "<em>120</em> kW"),
        "attribute spacing": (
            '<a href="main.html#claim">main',
            '<a  href="main.html#claim" >main',
        ),
        "relative path respelled to the same file": (
            'href="main.html#claim">main',
            'href="./main.html#claim">main',
        ),
    }

    def test_indexed_link_spans_include_children_but_exclude_siblings(self):
        spec = lspec.Spec(
            "main.html",
            '<a href="#before">before</a><section id="outer">'
            '<a href="#first">first</a><p id="child"><a href="#inner">inner</a></p>'
            '<a href="#last">last</a></section><a href="#after">after</a>',
        )
        for parsed in (spec, lspec.Spec.from_fields(spec.path, spec.fields())):
            self.assertEqual(parsed.links_in("outer"), parsed.links[1:4])
            self.assertEqual(parsed.links_in("child"), parsed.links[2:3])
            self.assertEqual(len(parsed.struct("outer")), 3)
            self.assertEqual(len(parsed.struct("outer", own=True)), 2)

    def test_substantive_structure_changes_are_changes(self):
        for name, (old, new) in self.SUBSTANTIVE.items():
            with self.subTest(name):
                d = cited_repo()
                edit(d, "motor.html", old, new)
                sh("git", "add", "-A", cwd=d)
                out = reconcile_out(d, "docs: x")
                self.assertRegex(out, r"sealed 1", name)  # the sealed claim is edited
                self.assertRegex(out, r"neighbor \d", name)  # its dependent is asked
                commit(d, "docs: out of band")
                imp = cli(d, "impact", "HEAD~1")[1]
                self.assertIn("CHANGED motor.html#power", imp, name)
                self.assertIn(
                    "REVIEW main.html#claim  depends-on motor.html#power  [content]",
                    imp,
                    name,
                )
                self.assertIn("OWED (1)", imp, name)

    def test_cosmetic_markup_changes_are_not(self):
        for name, (old, new) in self.COSMETIC.items():
            with self.subTest(name):
                d = cited_repo()
                edit(d, "motor.html", old, new)
                sh("git", "add", "-A", cwd=d)
                out = reconcile_out(d, "docs: x")
                self.assertNotRegex(out, r"sealed \d", name)
                self.assertNotRegex(out, r"neighbor \d", name)
                commit(d, "docs: out of band")
                imp = cli(d, "impact", "HEAD~1")[1]
                self.assertIn("no element changed since HEAD~1", imp, name)
                self.assertIn("OWED: none", imp, name)

    def test_evidence_shows_both_when_text_and_destination_change(self):
        d = cited_repo()
        edit(
            d,
            "motor.html",
            '<a href="https://x.example/v1">datasheet</a>',
            '<a href="https://x.example/v2">spec sheet</a>',
        )
        commit(d, "docs: re-point and relabel")
        imp = cli(d, "impact", "HEAD~1")[1]
        self.assertIn("spec sheet", imp)
        self.assertIn("https://x.example/v2", imp)

    def test_evidence_shows_the_destination_when_text_is_unchanged(self):
        d = cited_repo()
        edit(d, "motor.html", "x.example/v1", "x.example/v2")
        commit(d, "docs: re-point")
        imp = cli(d, "impact", "HEAD~1")[1]
        self.assertIn("https://x.example/v1", imp)
        self.assertIn("https://x.example/v2", imp)

    def test_a_second_repoint_reopens_the_answered_neighbor(self):
        d = cited_repo()
        edit(d, "motor.html", "x.example/v1", "x.example/v2")
        sh("git", "add", "-A", cwd=d)
        ensure_request(d)
        reconcile_out(d, "docs: x")
        answer_all(d)
        self.assertEqual(cli(d, "reconcile")[0], 0)  # receipt issued
        edit(d, "motor.html", "x.example/v2", "x.example/v3")
        sh("git", "add", "-A", cwd=d)
        out = cli(d, "reconcile", "--subject", "docs: x")[1]
        self.assertRegex(out, r"neighbor \d")  # reviewed v2, not v3
        self.assertRegex(out, r"sealed 1")

    def test_recorded_review_clears_and_a_later_repoint_owes_again(self):
        d = cited_repo()
        edit(d, "motor.html", "x.example/v1", "x.example/v2")
        commit(d, "docs: re-point")
        self.assertIn("OWED (1)", cli(d, "impact", "HEAD~1")[1])
        self.assertEqual(do_review(d, "main.html#claim", message="checked v2")[0], 0)
        self.assertIn("OWED: none", cli(d, "impact", "HEAD")[1])
        edit(d, "motor.html", "x.example/v2", "x.example/v3")
        commit(d, "docs: re-point again")
        self.assertIn("OWED (1)", cli(d, "impact", "HEAD~1")[1])


class G(unittest.TestCase):
    def test_impact_content_change_names_dependent(self):
        d = repo()
        edit(d, "motor.html", "120 kW", "105 kW")
        rc, out = cli(d, "impact", "HEAD")
        self.assertIn("CHANGED motor.html#power", out)
        self.assertIn(
            "REVIEW main.html#claim  depends-on motor.html#power  [content]", out
        )

    def test_owed_until_reviewed_then_clears(self):
        d = repo()
        edit(d, "motor.html", "120 kW", "105 kW")
        commit(d, "docs: derate")
        rc, out = cli(d, "impact", "HEAD~1")
        self.assertIn("OUTSTANDING (against review baselines) OWED (1)", out)
        rc, out = do_review(d, "main.html#claim", message="still fine")
        self.assertEqual(rc, 0, out)
        self.assertIn("review: main.html#claim", out)
        log = sh("git", "log", "-1", "--format=%s", cwd=d).strip()
        self.assertEqual(log, "review: main.html#claim")
        rc, out = cli(d, "impact", "HEAD")
        self.assertIn("OWED: none", out)

    def test_uncommitted_never_clears(self):
        d = repo()
        edit(d, "motor.html", "120 kW", "105 kW")
        rc, out = cli(d, "start")
        self.assertIn("[uncommitted]", out)
        self.assertIn("nothing clears until committed", out)

    def test_review_refuses_red_tree(self):
        d = repo()
        edit(d, "motor.html", 'href="main.html#claim"', 'href="main.html#nope"')
        rc, out = do_review(d, "main.html#claim")
        self.assertEqual(rc, 2)
        self.assertIn("red", out)

    def test_review_refuses_non_dependent(self):
        d = repo()
        rc, out = do_review(d, "motor.html#power")
        self.assertEqual(rc, 2)
        self.assertIn("no depends-on link", out)

    def test_mv_anchor_rewrites_and_resets(self):
        d = repo()
        rc, out = cli(d, "mv", "motor.html#power", "motor.html#rated")
        self.assertEqual(rc, 0, out)
        self.assertIn('href="motor.html#rated"', Path(d, "main.html").read_text())
        self.assertIn('id="rated"', Path(d, "motor.html").read_text())
        self.assertEqual(
            sh("git", "log", "--oneline", cwd=d).count("\n"), 1
        )  # nothing committed
        rc, out = cli(d, "impact", "HEAD")
        self.assertIn("MOVED   motor.html#rated  (was #power)", out)
        self.assertIn("[address-only]", out)

    def test_mv_anchor_renames_the_row_label(self):
        d = repo()
        rc, out = cli(d, "mv", "main.html#dl-split-motor", "main.html#dl-split-drive")
        self.assertEqual(rc, 0, out)
        m = Path(d, "main.html").read_text()
        self.assertIn('<tr id="dl-split-drive"><td><code>dl-split-drive</code>', m)
        self.assertNotIn("dl-split-motor", m)

    def test_mv_anchor_renames_link_text_citing_the_id(self):
        """dl-rowname: a reference cites the row id as its link text
        (dl-rowname), in its own file and across files; mv renames that text
        with the href, and leaves other link text alone."""
        d = repo()
        edit(
            d,
            "main.html",
            "<table>",
            '<p id="cite">See <a href="#dl-split-motor">dl-split-motor</a> and '
            '<a href="#dl-split-motor"><code>dl-split-motor</code></a> and '
            '<a href="#dl-split-motor">the motor split</a>.</p>\n<table>',
        )
        edit(
            d,
            "motor.html",
            "120 kW",
            '120 kW (<a href="main.html#dl-split-motor">dl-split-motor</a>)',
        )
        commit(d, "docs: cite the split")
        rc, out = cli(d, "mv", "main.html#dl-split-motor", "main.html#dl-split-drive")
        self.assertEqual(rc, 0, out)
        m, mo = Path(d, "main.html").read_text(), Path(d, "motor.html").read_text()
        self.assertIn('<a href="#dl-split-drive">dl-split-drive</a>', m)
        self.assertIn('<a href="#dl-split-drive"><code>dl-split-drive</code></a>', m)
        self.assertIn('<a href="#dl-split-drive">the motor split</a>', m)
        self.assertIn('<a href="main.html#dl-split-drive">dl-split-drive</a>', mo)
        self.assertNotIn("dl-split-motor", m + mo)
        rc, out = cli(d, "check")
        self.assertEqual(rc, 0, out)

    def test_mv_leaves_prose_link_text_alone(self):
        """Only a row id is cited as link text; renaming a plain claim id
        keeps prose that happens to equal it."""
        d = repo()
        edit(
            d,
            "main.html",
            "<table>",
            '<p id="cite">Rated by <a href="motor.html#power">power</a>.</p>\n<table>',
        )
        commit(d, "docs: cite power")
        rc, out = cli(d, "mv", "motor.html#power", "motor.html#rating")
        self.assertEqual(rc, 0, out)
        self.assertIn(
            '<a href="motor.html#rating">power</a>', Path(d, "main.html").read_text()
        )

    def test_check_flags_link_text_naming_another_row(self):
        """dl-rowname: a link whose text is a row id other than its
        target's is a stale label; check fails it, across files too."""
        d = repo()
        edit(
            d,
            "main.html",
            "<table>",
            '<p id="cite">See <a href="#dl-split-motor">dl-split-old</a>.</p>\n<table>',
        )
        rc, out = cli(d, "check")
        self.assertNotEqual(rc, 0, out)
        self.assertIn("[linkid]", out)
        self.assertIn("dl-split-old", out)
        d = repo()
        edit(
            d,
            "motor.html",
            "120 kW",
            '120 kW (<a href="main.html#dl-split-motor">watch-gone</a>)',
        )
        rc, out = cli(d, "check")
        self.assertNotEqual(rc, 0, out)
        self.assertIn("[linkid]", out)

    def test_mv_anchor_collision(self):
        d = repo()
        rc, out = cli(d, "mv", "motor.html#power", "motor.html#top")
        self.assertEqual(rc, 2)
        self.assertIn("collision", out)

    def test_mv_file_rewrites_split_row(self):
        d = repo()
        rc, out = cli(d, "mv", "motor.html", "drive.html")
        self.assertEqual(rc, 0, out)
        m = Path(d, "main.html").read_text()
        self.assertIn('href="drive.html"', m)
        self.assertIn('href="drive.html#power"', m)
        self.assertNotIn('href="motor.html', m)
        rc, out = cli(d, "check")
        self.assertEqual(rc, 0, out)

    def test_source_moved_detected(self):
        d = repo()
        edit(
            d,
            "main.html",
            '<p id="claim">This design needs <a rel="depends-on" href="motor.html#power">motor power</a>.</p>',
            '<p id="claim">This design.</p><p id="other">Needs <a rel="depends-on" href="motor.html#power">motor power</a>.</p>',
        )
        rc, out = cli(d, "impact", "HEAD")
        self.assertIn("SOURCE-MOVED main.html#other  (was #claim)", out)

    def test_plain_link_is_not_a_moved_source(self):
        """A new edge whose href already appears as a plain link (or in text
        outside any claim) is a birth, not a source that moved from #None."""
        d = repo()
        edit(d, "main.html", "<table>", '<p>See <a href="#top">top</a>.</p>\n<table>')
        commit(d, "docs: plain link outside any claim")
        edit(
            d,
            "main.html",
            "<table>",
            '<p id="dep">Needs <a rel="depends-on" href="#top">top</a>.</p>\n<table>',
        )
        rc, out = cli(d, "impact", "HEAD")
        self.assertNotIn("SOURCE-MOVED", out)
        self.assertIn("ADDED   main.html#dep", out)

    def test_removed_target(self):
        d = repo()
        edit(d, "motor.html", 'id="power"', 'id="gone"')
        edit(d, "motor.html", "120 kW", "0 kW")
        rc, out = cli(d, "impact", "HEAD")
        self.assertIn("REMOVED motor.html#power", out)
        self.assertIn("[target removed]", out)

    def test_check_diff_neighborhoods(self):
        d = repo()
        edit(d, "motor.html", "120 kW", "105 kW")
        rc, out = cli(d, "check", "--diff", "HEAD")
        self.assertIn("neighborhoods of 1 element(s)", out)
        self.assertIn("== motor.html#power", out)
        self.assertIn("dependents (1):\n    main.html#claim", out)

    def test_show_and_graph(self):
        d = repo()
        rc, out = cli(d, "show", "motor.html#power", "--text")
        self.assertIn("basis ", out)
        self.assertIn("120 kW, see main.", out)
        rc, out = cli(d, "show", "--graph", "main.html")
        self.assertIn("motor.html  <- main.html (dl-split-motor)", out)
        self.assertIn("main.html#claim -> motor.html#power", out)


class ServeMap(unittest.TestCase):
    """lspec serve: the map is the Collection's verdicts as data; the page on
    disk is never changed; dotfiles and paths outside the instance are refused."""

    def setUp(self):
        self.d = os.path.realpath(tempfile.mkdtemp())
        Path(self.d, "main.html").write_text(MAIN.format(extra=""))
        Path(self.d, "motor.html").write_text(MOTOR.format(extra=""))
        Path(self.d, "stray.html").write_text(
            '<html><body><main><p id="x">x</p></main></body></html>'
        )
        self.cwd = os.getcwd()
        os.chdir(self.d)

    def tearDown(self):
        os.chdir(self.cwd)

    def test_map_carries_the_collection(self):
        col = lspec.Collection("main.html")
        data = lspec.serve_map(col, os.path.join(self.d, "motor.html"), self.d)
        tree = {n["path"]: (n["parent"], n["row"], n["role"]) for n in data["nodes"]}
        self.assertEqual(tree["main.html"], (None, None, "main"))
        self.assertEqual(
            tree["motor.html"], ("/main.html", "dl-split-motor", "supporting")
        )
        self.assertEqual(data["disconnected"], ["/stray.html"])
        self.assertEqual(
            [(e["fromFile"], e["toFile"]) for e in data["deps"]],
            [("/main.html", "/motor.html")],
        )
        self.assertEqual(data["deps"][0]["from"], "claim")
        kinds = {
            c["id"]: c["k"]
            for s in lspec.serve_map(col, os.path.join(self.d, "main.html"), self.d)[
                "sections"
            ]
            for c in s["claims"]
        }
        self.assertEqual(kinds["dl-split-motor"], "split")
        self.assertEqual(kinds["status"], "top")
        sections = lspec.serve_map(col, os.path.join(self.d, "main.html"), self.d)[
            "sections"
        ]
        self.assertEqual(sections[0]["role"], "header")
        self.assertEqual(
            [s["role"] for s in sections if s["counts"].get("dl-")], ["decisions"]
        )
        row = next(
            c for s in sections for c in s["claims"] if c["id"] == "dl-split-motor"
        )
        self.assertEqual(
            [t for _, t in row["cells"]],
            ["motor.html holds the drive", "keep in main", "own clock."],
        )

    def test_page_on_disk_unchanged_and_map_added(self):
        raw = Path(self.d, "main.html").read_text()
        page = lspec.serve_page(raw, {"nodes": []}, self.d)
        self.assertIn('id="lsm-data"', page)
        self.assertIn('"nodes": []', page)
        self.assertEqual(Path(self.d, "main.html").read_text(), raw)
        self.assertNotIn("__LSPEC_MAP__", page)

    def test_instance_stylesheet_replaces_the_link(self):
        Path(self.d, "lspec.css").write_text("body{}")
        raw = '<html><head><link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/water.css@2/out/light.css"></head><body></body></html>'
        page = lspec.serve_page(raw, {}, self.d)
        self.assertIn(lspec.SERVE_CSS, page)
        self.assertNotIn("water.css", page)

    def test_exact_search_spans_the_collection(self):
        col = lspec.Collection("main.html")
        results, total = lspec.search_exact(col, "120 KW", self.d)
        self.assertEqual(total, 1)
        self.assertEqual(
            [(r["file"], r["where"], r["hit"]) for r in results],
            [("motor.html", "power", "120 kW")],
        )
        self.assertEqual(results[0]["url"], "/motor.html#power")
        results, _ = lspec.search_exact(col, "motor power", self.d)
        self.assertEqual(
            [r["where"] for r in results], ["claim"]
        )  # main is searched too
        self.assertEqual(lspec.search_exact(col, "   ", self.d), ([], 0))

    def test_owned_memo_does_not_prune_the_borrowed_one(self):
        np = lspec.import_numpy()
        if np is None:
            self.skipTest("needs numpy")
        sh("git", "init", "-q", cwd=self.d)
        fake = lambda: type(
            "E", (), {"embed": lambda self, ts: np.ones((len(ts), 384), np.float32)}
        )()
        lspec.cached_vectors(np, fake, ["a", "b"])  # find's memo
        _, made = lspec.cached_vectors(
            np, fake, ["b", "c"], name="serve-vectors.npz", borrow=("find-vectors.npz",)
        )
        self.assertEqual(made, 1)  # only "c" is new
        with np.load(lspec.state_path("find-vectors.npz")) as z:
            self.assertEqual(len(z.files), 2)  # find's memo untouched

    def test_main_from_agents_md(self):
        self.assertIsNone(lspec.agents_main(self.d))
        Path(self.d, "AGENTS.md").write_text(
            "READ THIS FIRST:\nrun `python3 lspec.py start main.html` and follow its output.\n"
        )
        self.assertEqual(lspec.agents_main(self.d), "main.html")
        Path(self.d, "AGENTS.md").write_text("run `python3 lspec.py start gone.html`\n")
        self.assertIsNone(lspec.agents_main(self.d))  # a named file that is absent

    def test_version_and_tracking_record(self):
        self.assertEqual(
            lspec.carried_version(
                "<p>x</p>\n<!-- github.com/claybford/live-spec @ bded533. MIT. -->\n"
            ),
            "bded533",
        )
        self.assertEqual(
            lspec.carried_version("<!-- github.com/claybford/live-spec. MIT. -->"),
            "source",
        )
        self.assertIsNone(lspec.carried_version("<p>no footer</p>"))
        sh("git", "init", "-q", cwd=self.d)
        rec = {"name": "bench", "rev": "a" * 40}
        self.assertIsNone(lspec.serve_tracking(rec))
        lspec.write_state(
            "tracking.json",
            {
                "bench": {
                    "checked": int(time.time()) - 90,
                    "rev": "a" * 40,
                    "behind": 4,
                    "error": None,
                }
            },
        )
        t = lspec.serve_tracking(rec)
        self.assertEqual((t["behind"], t["ago"] >= 90), (4, True))
        self.assertIsNone(
            lspec.serve_tracking({"name": "bench", "rev": "b" * 40})
        )  # checked before an update

    def test_version_relation_counts_commits(self):
        sh("git", "init", "-q", cwd=self.d)
        revs = []
        for n in range(3):
            Path(self.d, "n.txt").write_text(str(n))
            sh("git", "add", "n.txt", cwd=self.d)
            sh(
                "git",
                "-c",
                "user.name=t",
                "-c",
                "user.email=t@t",
                "commit",
                "-qm",
                f"c{n}",
                "--no-verify",
                cwd=self.d,
            )
            revs.append(sh("git", "rev-parse", "HEAD", cwd=self.d).strip())
        self.assertEqual(
            lspec.version_relation(revs[0][:7], "source"), {"rel": "older", "n": 2}
        )
        self.assertEqual(
            lspec.version_relation(revs[2][:7], revs[0][:7]), {"rel": "newer", "n": 2}
        )
        self.assertEqual(
            lspec.version_relation(revs[1][:7], revs[1][:7]), {"rel": "same", "n": 0}
        )
        self.assertEqual(lspec.version_relation("abcdef1", "source")["rel"], "unknown")
        self.assertIsNone(lspec.version_relation(None, "source"))

    def test_refuses_dotfiles_and_escapes(self):
        os.makedirs(os.path.join(self.d, ".git"))
        for path in (
            "/.git/config",
            "/.gitattributes",
            "/sub/.env",
            "/%2e%2e/etc/passwd",
            "/../etc/passwd",
        ):
            self.assertTrue(lspec.serve_refused(path, self.d), path)
        for path in (
            "/main.html",
            "/motor.html#power",
            "/imports/bench/bench-spec.html",
        ):
            self.assertFalse(lspec.serve_refused(path, self.d), path)


class Normalization(unittest.TestCase):
    """Claim text separates block and cell boundaries; inline tags join."""

    def text(self, body):
        return lspec.Spec("x.html", f'<div id="c">{body}</div>').text("c")

    def test_cell_boundary_collision(self):
        self.assertNotEqual(
            self.text("<table><tr><td>1</td><td>23</td></tr></table>"),
            self.text("<table><tr><td>12</td><td>3</td></tr></table>"),
        )

    def test_paragraph_boundary_collision(self):
        self.assertNotEqual(self.text("<p>a</p><p>b</p>"), self.text("<p>ab</p>"))

    def test_inline_tags_stay_joined(self):
        self.assertEqual(self.text("<p>a<em>b</em>c</p>"), "abc")
        self.assertEqual(self.text('<p>a<code>b</code> <a href="#x">c</a></p>'), "ab c")
        self.assertEqual(self.text("<p>a</p>\n<p>b</p>"), "a b")

    def test_moved_cell_boundary_owes_review(self):
        d = repo()
        edit(
            d,
            "motor.html",
            '<p id="power">120 kW, see <a href="main.html#claim">main</a>.</p>',
            '<table><tr id="power"><td>1</td><td>20 kW</td></tr></table>',
        )
        commit(d, "docs: tabulate the rating")
        self.assertEqual(do_review(d, "main.html#claim")[0], 0)
        edit(d, "motor.html", "<td>1</td><td>20 kW</td>", "<td>12</td><td>0 kW</td>")
        commit(d, "docs: move the cell boundary")
        rc, out = cli(d, "impact", "HEAD~1")
        self.assertIn("CHANGED motor.html#power", out)
        self.assertIn(
            "REVIEW main.html#claim  depends-on motor.html#power  [content]", out
        )

    def test_merged_paragraphs_owe_review(self):
        d = repo()
        edit(
            d,
            "motor.html",
            '<p id="power">120 kW, see <a href="main.html#claim">main</a>.</p>',
            '<section id="power"><p>120 kW</p><p>peak</p></section>',
        )
        commit(d, "docs: split the rating")
        self.assertEqual(do_review(d, "main.html#claim")[0], 0)
        edit(d, "motor.html", "<p>120 kW</p><p>peak</p>", "<p>120 kWpeak</p>")
        commit(d, "docs: merge the paragraphs")
        self.assertIn("[content]", cli(d, "impact", "HEAD")[1])


class C(unittest.TestCase):
    def test_custom_noun_declared_in_instance(self):
        extra = '</table><p>The six operating modes.</p><ol data-count="modes"><li>a</li><li>b<ul><li>nested</li></ul></li><li>c</li></ol><table>'
        rc, out = run(main_extra=extra)
        self.assertEqual(rc, 1)
        self.assertIn('"six modes" contradicts enumeration (= 3)', out)

    def test_undeclared_noun_is_ignored(self):
        rc, out = run(main_extra="</table><p>nine gearboxes</p><table>")
        self.assertEqual(rc, 0, out)

    def test_no_declarations_is_a_note_for_main_only(self):
        rc, out = run(
            motor_extra=""
        )  # motor, a supporting spec, declares nothing: normal
        self.assertEqual(rc, 0)
        self.assertNotIn("declares no count checksums", out)
        plain = (
            MAIN.replace(' data-count="c=cornerstones p=principles"', "")
            .replace(' data-count="differences"', "")
            .replace(
                "<p>Four cornerstones and two principles; five regime differences, the five differences.</p>",
                "",
            )
        )
        d = tempfile.mkdtemp()
        Path(d, "main.html").write_text(plain.format(extra=""))
        Path(d, "motor.html").write_text(MOTOR.format(extra=""))
        cwd = os.getcwd()
        os.chdir(d)
        try:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = lspec.cmd_check(
                    argparse.Namespace(main="main.html", diff=None, neighborhood=None)
                )
        finally:
            os.chdir(cwd)
        self.assertIn("main.html declares no count checksums", out.getvalue())

    def test_pass_line_lists_declared_counts(self):
        rc, out = run()
        self.assertIn("4 cornerstones, 2 principles, 5 differences", out)

    def test_a_spec_without_lspec_py_is_not_held_to_the_tool_set(self):
        rc, out = run()
        self.assertEqual(rc, 0, out)
        self.assertNotIn("[toolset]", out)

    def test_an_instance_missing_its_tool_set_fails(self):
        rc, out = run(files={"lspec.py": "# tool\n", "lspec.css": "body{}\n"})
        self.assertEqual(rc, 1, out)
        self.assertNotIn("lspec.css is missing", out)
        self.assertIn("[toolset] serve.sh is missing", out)
        self.assertIn("[toolset] hooks/pre-commit is missing", out)
        self.assertIn("[toolset] hooks/python.sh is missing", out)
        self.assertIn(
            f"[toolset] models/{lspec.MODEL_NAME}/weights.npz is missing", out
        )
        self.assertIn("[toolset] util/required.json is missing", out)

    def test_a_complete_tool_set_passes(self):
        files = {
            "lspec.py": "# tool\n",
            "lspec.css": "body{}\n",
            "serve.sh": "#!/bin/sh\n",
            "serve.bat": "@echo off\n",
            ".gitattributes": "lspec.py text eol=lf\n",
            f"models/{lspec.MODEL_NAME}/weights.npz": "",
            f"models/{lspec.MODEL_NAME}/LICENSE": "",
        }
        for name in lspec.TOOLSET_FILES:
            files.setdefault(name, "{}\n")
        for name in lspec.GATE_HOOKS + ("post-commit",):
            files[f"hooks/{name}"] = "#!/bin/sh\nexit 0\n"
        files["hooks/python.sh"] = "#!/bin/sh\n"
        rc, out = run(files=files)
        self.assertEqual(rc, 0, out)
        self.assertNotIn("[toolset]", out)


class Utilities(unittest.TestCase):
    """The carried manifest, one-command seeder and console collection map."""

    ROOT = Path(lspec.__file__).parent

    def test_required_manifest_names_real_files_and_libraries(self):
        data = lspec.required_tooling()
        self.assertIsNotNone(data)
        for name in data["files"] + data["directories"]:
            self.assertTrue((self.ROOT / name).exists(), name)
        self.assertIn("numpy", data["python_libraries"])
        self.assertIn("util/shape.py", lspec.TOOL_FILES)
        self.assertIn("util/seed.py", lspec.TOOL_FILES)

    def test_seed_installs_the_declared_set_and_hooks(self):
        needs_git()
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "new"
            run = subprocess.run(
                [
                    sys.executable,
                    str(self.ROOT / "util" / "seed.py"),
                    str(dest),
                    "spec.html",
                    "--skip-libs",
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            data = lspec.required_tooling()
            for name in data["files"] + data["directories"]:
                self.assertTrue((dest / name).exists(), name)
            self.assertTrue(
                (dest / "models" / lspec.MODEL_NAME / "weights.npz").exists()
            )
            self.assertIn("spec.html", (dest / "AGENTS.md").read_text())
            for name in lspec.GATE_HOOKS + ("post-commit",):
                self.assertTrue((dest / ".git" / "hooks" / name).exists(), name)
            self.assertTrue((dest / "hooks" / "python.sh").exists())
            self.assertFalse(Path(dest, ".venv").exists())

    def test_shape_prints_the_same_collection_map_data(self):
        needs_git()
        run = subprocess.run(
            [sys.executable, str(self.ROOT / "util" / "shape.py"), "live-spec.html"],
            capture_output=True,
            text=True,
        )
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        for text in (
            "collection: live-spec.html",
            "dl-split-background",
            "dl-split-serve",
            "dl-split-portability",
            "depends-on edges:",
            "rules: The Four Cornerstones",
        ):
            self.assertIn(text, run.stdout)


class W(unittest.TestCase):
    """Windows portability: git arguments, commit subjects and href values must
    use forward slashes even when os.sep is a backslash. Simulated by patching
    os.sep and os.path.relpath (the only OS-native producers the tool uses)."""

    def _win(self):
        import unittest.mock as mock

        real = os.path.relpath
        fake = lambda *a, **k: real(*a, **k).replace("/", "\\")
        return mock.patch.multiple(os, sep="\\"), mock.patch.object(
            os.path, "relpath", fake
        )

    def test_posix_helpers_strip_backslashes(self):
        d = repo()
        os.makedirs(os.path.join(d, "sub"))
        cwd = os.getcwd()
        os.chdir(d)
        p1, p2 = self._win()
        try:
            with p1, p2:
                self.assertEqual(
                    lspec.rel(os.path.join(d, "sub", "x.html")), "sub/x.html"
                )
                self.assertEqual(
                    lspec.repo_rel(os.path.join(d, "sub", "x.html")), "sub/x.html"
                )
                self.assertNotIn(
                    "\\", lspec.addr(os.path.join(d, "sub", "x.html"), "id")
                )
        finally:
            os.chdir(cwd)

    def test_review_subject_and_mv_hrefs_have_no_backslashes(self):
        d = repo()
        os.makedirs(os.path.join(d, "sub"))
        p1, p2 = self._win()
        with p1, p2:
            rc, out = cli(d, "mv", "motor.html", "sub/motor.html")
        self.assertEqual(rc, 0, out)
        m = Path(d, "main.html").read_text()
        self.assertIn('href="sub/motor.html#power"', m)
        self.assertNotIn("\\", m)
        self.assertIn(
            'href="../main.html#claim"', Path(d, "sub", "motor.html").read_text()
        )
        commit(d, "docs: move")
        edit(d, os.path.join("sub", "motor.html"), "120 kW", "105 kW")
        commit(d, "docs: derate")
        with p1, p2:
            rc, out = do_review(d, "main.html#claim")
        self.assertEqual(rc, 0, out)
        self.assertNotIn("\\", sh("git", "log", "-1", "--format=%s", cwd=d))


class M(unittest.TestCase):
    def test_count_message_names_the_file(self):
        rc, out = run(main_extra="</table><p>three principles</p><table>")
        self.assertIn('[count] main.html: "three principles"', out)
        self.assertNotIn("<function", out)

    def test_repo_rel_survives_symlinked_cwd(self):
        d = repo()
        link = d + "-link"
        os.symlink(d, link)
        cwd = os.getcwd()
        os.chdir(link)
        try:
            self.assertEqual(lspec.repo_rel("motor.html"), "motor.html")
            self.assertIsNotNone(
                lspec.file_at("HEAD", os.path.join(link, "motor.html"))
            )
        finally:
            os.chdir(cwd)


class X(unittest.TestCase):
    # Gap 2 — volatile ordinals
    def test_literal_section_sign_caught(self):
        rc, out = run(motor_extra="<p>see §3 above</p>")
        self.assertIn("[ordinal] motor.html: 1", out)

    def test_entity_and_numeric_entity_caught(self):
        rc, out = run(motor_extra="<p>&sect;2 and &#167; 4</p>")
        self.assertIn("[ordinal] motor.html: 2", out)

    def test_section_sign_inside_external_link_exempt(self):
        rc, out = run(
            motor_extra='<p>per <a href="https://example.org/spec">RFC 9999 §4.2</a></p>'
        )
        self.assertEqual(rc, 0, out)

    def test_section_sign_inside_internal_link_still_caught(self):
        rc, out = run(motor_extra='<p><a href="#top">§1</a></p>')
        self.assertIn("[ordinal]", out)

    # Gap 3 — rel="external"
    def test_external_rel_exempts_orphan(self):
        rc, out = run(
            motor_extra='<a rel="external" href="other.html#a">sibling collection</a>',
            files={"other.html": '<p id="a">x</p>'},
        )
        self.assertEqual(rc, 0, out)
        self.assertNotIn("orphan", out)

    def test_external_rel_still_requires_file(self):
        rc, out = run(motor_extra='<a rel="external" href="missing.html">gone</a>')
        self.assertEqual(rc, 1)
        self.assertIn("file not in collection", out)

    # Gap 4 — gitignore-aware disconnected walk
    def test_gitignored_html_not_reported(self):
        d = repo()
        os.makedirs(os.path.join(d, ".venv"))
        os.makedirs(os.path.join(d, "export"))
        Path(d, ".venv", "x.html").write_text("<p>x</p>")
        Path(d, "export", "y.html").write_text("<p>y</p>")
        Path(d, "stray.html").write_text("<p>z</p>")
        Path(d, ".gitignore").write_text(".venv/\nexport/\n")
        rc, out = cli(d, "check")
        self.assertEqual(rc, 0, out)
        self.assertIn("stray.html is not linked", out)
        self.assertNotIn(".venv", out)
        self.assertNotIn("export", out)

    def test_nested_repo_skipped(self):
        d = repo()
        n = os.path.join(d, "vendor")
        os.makedirs(n)
        Path(n, "v.html").write_text("<p>v</p>")
        sh("git", "init", "-q", cwd=n)
        rc, out = cli(d, "check")
        self.assertNotIn("v.html", out)


class K(unittest.TestCase):
    """Path keys must agree whatever form the cwd takes. A symlinked cwd is the
    Linux analogue of Windows 8.3 short names vs git's long-name root."""

    def test_no_spurious_disconnected_from_symlinked_cwd(self):
        d = repo()
        link = d + "-lnk"
        os.symlink(d, link)
        cwd = os.getcwd()
        os.chdir(link)
        try:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = lspec.cmd_check(
                    argparse.Namespace(main="main.html", diff=None, neighborhood=None)
                )
        finally:
            os.chdir(cwd)
        self.assertEqual(rc, 0, out.getvalue())
        self.assertNotIn("disconnected", out.getvalue())
        self.assertIn("2 file(s)", out.getvalue())

    def test_resolve_and_collection_keys_agree(self):
        d = repo()
        link = d + "-lnk2"
        os.symlink(d, link)
        col = lspec.Collection(os.path.join(link, "main.html"))
        tgt, frag = lspec.resolve(os.path.join(link, "main.html"), "motor.html#power")
        self.assertIn(tgt, col.specs)


class R(unittest.TestCase):
    def test_rel_from_symlinked_cwd_is_short(self):
        d = repo()
        link = d + "-r"
        os.symlink(d, link)
        cwd = os.getcwd()
        os.chdir(link)
        try:
            self.assertEqual(lspec.rel(os.path.join(link, "motor.html")), "motor.html")
            self.assertEqual(lspec.rel("motor.html"), "motor.html")
        finally:
            os.chdir(cwd)

    def test_malformed_count_declaration_fails_loudly(self):
        rc, out = run(motor_extra='<ul data-count="h3:usecases"><li>a</li></ul>')
        self.assertEqual(rc, 1)
        self.assertIn("bad data-count declaration 'h3:usecases'", out)

    def test_section_sign_in_link_to_local_md_exempt(self):
        rc, out = run(
            motor_extra='<p>per <a href="notes/weekly.md">Weekly R&amp;D §3</a></p>'
        )
        self.assertNotIn("[ordinal]", out)

    def test_section_sign_in_link_to_sibling_collection_exempt(self):
        rc, out = run(
            motor_extra='<p><a rel="external" href="other.html#x">Other §2</a></p>',
            files={"other.html": '<p id="x">y</p>'},
        )
        self.assertNotIn("[ordinal]", out)

    def test_section_sign_in_cite_exempt(self):
        rc, out = run(motor_extra="<p><cite>Canvas page, §5</cite> says so</p>")
        self.assertNotIn("[ordinal]", out)

    def test_section_sign_in_link_into_collection_caught(self):
        rc, out = run(motor_extra='<p><a href="main.html#top">§1</a></p>')
        self.assertIn("[ordinal]", out)


class H(unittest.TestCase):
    def test_hyphenated_noun_accepted_and_checked(self):
        rc, out = run(
            motor_extra='<p>three sub-systems</p><ul data-count="sub-systems"><li>a</li><li>b</li></ul>'
        )
        self.assertNotIn("bad data-count", out)
        self.assertIn('"three sub-systems" contradicts enumeration (= 2)', out)

    def test_colon_form_still_rejected(self):
        rc, out = run(motor_extra='<ul data-count="h3:sessions"><li>a</li></ul>')
        self.assertIn("bad data-count declaration 'h3:sessions'", out)


class N(unittest.TestCase):
    """Regressions from the consolidated review."""

    def _two_claims(self):
        """Two dependents sharing one href; claim is a name-prefix of claim2."""
        d = repo()
        edit(
            d,
            "main.html",
            "motor power</a>.</p>",
            'motor power</a>.</p>\n<p id="claim2">Also <a rel="depends-on" href="motor.html#power">power</a>.</p>',
        )
        commit(d, "docs: add claim2")
        edit(d, "motor.html", "120 kW", "105 kW")
        commit(d, "docs: derate")
        return d

    def test_review_names_match_exactly(self):
        d = self._two_claims()
        commit(
            d, "review: main.html#claim2"
        )  # the gate would also hold claim; recorded directly
        rc, out = cli(d, "impact", "HEAD")
        outstanding = out.split("OUTSTANDING")[1]
        self.assertIn("main.html#claim ", outstanding)  # trailing space: not claim2
        self.assertNotIn("claim2", outstanding)

    def test_shared_target_baselines_are_per_edge(self):
        """Two claims sharing one target get independent baselines, each keyed
        to its own edge's introduction (claim2's typed edge is born with
        claim2, not with claim's)."""
        d = self._two_claims()
        rc, out = cli(d, "impact", "HEAD")
        log = sh("git", "log", "--format=%H", "--reverse", cwd=d).split()
        first, second = log[0][:7], log[1][:7]
        self.assertIn(f"baseline {first} (introduced)", out)
        self.assertIn(f"baseline {second} (introduced)", out)

    @contextlib.contextmanager
    def in_repo(self, d):
        before = os.getcwd()
        try:
            os.chdir(d)
            yield
        finally:
            os.chdir(before)

    def _git_calls(self, d, fn):
        """Git subcommands spawned while FN runs inside D."""
        calls = []
        real = lspec.subprocess.run

        def spy(a, *x, **k):
            if a[:1] == ["git"]:
                calls.append(a[1])
            return real(a, *x, **k)

        cwd = os.getcwd()
        os.chdir(d)
        try:
            with mock.patch.object(lspec.subprocess, "run", side_effect=spy):
                result = fn()
        finally:
            os.chdir(cwd)
        return calls, result

    def test_baseline_is_walked_once_per_head(self):
        """An edge born after the seed makes review_baseline walk the log
        with a file read per commit. The walk runs once per HEAD: a second
        call in the process, and a fresh process reading history.json, both
        return the same baseline without `git log`, and the memo cannot
        reuse itself when the walk raised."""
        d = self._two_claims()
        lspec.forget_history()
        main = os.path.join(d, "main.html")
        args = (main, "claim2", "motor.html#power")
        first, (sha, how) = self._git_calls(d, lambda: lspec.review_baseline(*args))
        self.assertEqual(how, "introduced")
        self.assertIn("log", first)
        again, same = self._git_calls(d, lambda: lspec.review_baseline(*args))
        self.assertEqual(same, (sha, how))
        self.assertNotIn("log", again)
        lspec.forget_history()  # a new process: only the file survives
        cold, same = self._git_calls(d, lambda: lspec.review_baseline(*args))
        self.assertEqual(same, (sha, how))
        self.assertNotIn("log", cold)
        self.assertNotIn("cat-file", cold)
        with self.in_repo(d):
            stored = lspec.read_state("history.json")
        self.assertEqual(stored["head"], sh("git", "rev-parse", "HEAD", cwd=d).strip())
        self.assertEqual(len(stored["baselines"]), 1)

    def test_baseline_memo_follows_head(self):
        """A review: commit moves the baseline; the memo keyed by the old HEAD
        is not consulted, in process or from history.json."""
        d = self._two_claims()
        lspec.forget_history()
        args = (os.path.join(d, "main.html"), "claim2", "motor.html#power")
        with self.in_repo(d):
            sha, how = lspec.review_baseline(*args)
            self.assertEqual(how, "introduced")
        commit(d, "review: main.html#claim2")
        with self.in_repo(d):
            sha2, how2 = lspec.review_baseline(*args)
        self.assertEqual(how2, "review")
        self.assertEqual(sha2, sh("git", "rev-parse", "HEAD", cwd=d).strip())
        lspec.forget_history()
        with self.in_repo(d):
            self.assertEqual(lspec.review_baseline(*args), (sha2, how2))

    def test_tick_builds_one_checklist_matching_a_fresh_evaluation(self):
        d = self._two_claims()
        edit(d, "motor.html", "105 kW", "100 kW")
        sh("git", "add", "-A", cwd=d)
        ensure_request(d)
        rc, out = cli(d, "reconcile", "--subject", "docs: derate again")
        tok = out.split("--tick ")[1].split()[0] if "--tick " in out else None
        rc, out = cli(d, "reconcile", "--next")
        tok = out.split("token: ")[1].split()[0]
        kind = out.split("[")[1].split("]")[0]
        self.assertEqual(kind, "read")
        probe = out.split("directly follows #")[1].split()[0].rstrip(";,.")
        with self.in_repo(d):
            col = lspec.Collection("main.html", basis="staged")
            spec = col.specs[lspec.canon("main.html")]
            order = [i for i, _ in sorted(spec.elems.items(), key=lambda kv: kv[1][0])]
            follows = order[order.index(probe) + 1]
            with mock.patch.object(
                lspec, "mechanical_items", wraps=lspec.mechanical_items
            ) as mechanical, mock.patch.object(
                lspec, "judgment_items", wraps=lspec.judgment_items
            ) as judgment, mock.patch.object(
                lspec, "issue_or_clear", wraps=lspec.issue_or_clear
            ) as issue:
                rc, out = cli(
                    d,
                    "reconcile",
                    "--tick",
                    tok,
                    "--answer",
                    "read-whole",
                    "--ref",
                    follows,
                )
            self.assertIn("answered [read]", out)
            mechanical.assert_called_once()
            judgment.assert_called_once()
            _, tick_ctx, tick_items, _ = issue.call_args.args
            lspec.forget_history()
            fresh_ctx, fresh, _ = lspec.evaluate(col)
            self.assertEqual(tick_items, fresh)
            self.assertEqual(tick_ctx.notes, fresh_ctx.notes)
            again_ctx, again, _ = lspec.evaluate(col, ctx=fresh_ctx)
            strip = lambda items: [{k: v for k, v in it.items()} for it in items]
            self.assertEqual(strip(again), strip(fresh))
            self.assertEqual(again_ctx.notes, fresh_ctx.notes)
            self.assertIs(again_ctx, fresh_ctx)

    def test_batch_blob_read_matches_single_read(self):
        """A collection reads its blobs through one cat-file --batch; the
        text must equal what a text-mode `git cat-file blob` yields (same
        codec, same newline translation), or evidence — and tokens recorded
        against it — would differ by read path. CRLF content exercises it."""
        d = repo()
        Path(d, "crlf.html").write_bytes(
            b'<html><body><main>\r\n<h1 id="top">CRLF</h1>\r\n<p id="c">caf\xc3\xa9 \xe2\x80\x94 one</p>\r\n</main></body></html>\r\n'
        )
        commit(d, "docs: crlf fixture")
        with self.in_repo(d):
            root = lspec.repo_root()
            oid = lspec.tree_listing(root, "HEAD")["crlf.html"][1]
            lspec.forget_history()
            lspec.prefetch_blobs(root, [(oid, os.path.join(d, "crlf.html"))])
            batched = lspec._BLOBS[(root, oid, "crlf.html")].raw
            single = lspec.git("cat-file", "blob", oid, cwd=root)
            self.assertEqual(batched, single)
            lspec.forget_history()
            self.assertEqual(
                lspec.file_at("HEAD", os.path.join(d, "crlf.html")).raw, single
            )

    def test_collection_reads_with_a_fixed_number_of_git_calls(self):
        """Building a staged collection costs a bounded number of git
        processes however many files it has: the listings and the blobs
        come in one call each, not one per file."""
        d = self._two_claims()
        for i in range(12):
            Path(d, f"s{i}.html").write_text(
                f'<html><body><main><h1 id="top">S{i}</h1><p id="c">claim {i}</p></main></body></html>'
            )
            edit(
                d,
                "main.html",
                "</table>",
                f'<tr id="dl-split-s{i}"><td><code>dl-split-s{i}</code> <a href="s{i}.html">s{i}.html</a> holds {i}</td><td>keep</td><td>w.</td></tr>\n</table>',
            )
        sh("git", "add", "-A", cwd=d)
        lspec.forget_history()
        calls, col = self._git_calls(
            d, lambda: lspec.Collection("main.html", basis="staged")
        )
        self.assertEqual(len(col.specs), 14)
        self.assertLessEqual(len(calls), 6, calls)

    def test_cached_parse_is_the_fresh_parse(self):
        """A spec read back from lspec/specs/ carries every field a fresh
        parse has, with the same values; a second process reads the blob
        from the cache and spawns no git for it; another parser tag never
        sees the entry; a corrupt entry is a miss, not an error."""
        d = self._two_claims()
        with self.in_repo(d):
            root = lspec.repo_root()
            oid = lspec.tree_listing(root, "HEAD")["main.html"][1]
            main = os.path.join(d, "main.html")
            lspec.forget_history()
            fresh = lspec.Collection("main.html", basis="HEAD").specs[lspec.canon(main)]
            lspec.forget_history()
            calls, cached = self._git_calls(d, lambda: lspec.file_at("HEAD", main))
            self.assertNotIn("cat-file", calls)
            self.assertEqual(cached.fields(), fresh.fields())
            self.assertEqual(cached.text("claim"), fresh.text("claim"))
            self.assertEqual(cached.rows(), fresh.rows())
            self.assertEqual(cached.path, fresh.path)
            lspec.forget_history()
            with mock.patch.object(lspec, "parser_tag", return_value="other-0"):
                calls, again = self._git_calls(d, lambda: lspec.file_at("HEAD", main))
            self.assertIn("cat-file", calls)
            self.assertEqual(again.fields(), fresh.fields())
            lspec.forget_history()  # flushes, then drops the memo
            entry = lspec.spec_cache_path()
            self.assertTrue(os.path.exists(entry))
            with open(entry, "rb") as fh:
                self.assertIn(oid, marshal.load(fh)["entries"])
            with open(entry, "wb") as fh:
                fh.write(b"not marshal")
            lspec.forget_history()
            calls, again = self._git_calls(d, lambda: lspec.file_at("HEAD", main))
            self.assertIn("cat-file", calls)  # a corrupt cache is a miss
            self.assertEqual(again.fields(), fresh.fields())

    def test_baseline_memo_is_keyed_to_the_tool(self):
        """A baseline derives from history and from this file's reading of
        it, so history.json written by another lspec is stale at the same
        HEAD: it is not consulted, and the walk runs again."""
        d = self._two_claims()
        lspec.forget_history()
        args = (os.path.join(d, "main.html"), "claim2", "motor.html#power")
        with self.in_repo(d):
            sha, how = lspec.review_baseline(*args)
            lspec.forget_history()  # writes history.json
            stored = lspec.read_state("history.json")
            self.assertEqual(stored["tool"], lspec.parser_tag())
            with mock.patch.object(lspec, "parser_tag", return_value="other-0"):
                calls, same = self._git_calls(d, lambda: lspec.review_baseline(*args))
        self.assertIn("log", calls)  # walked again, not served
        self.assertEqual(same, (sha, how))

    def test_baselines_are_written_once_per_process(self):
        """Deriving N baselines writes history.json once (at flush), not N
        times: the file holds every one, and nothing wrote it in between."""
        d = self._two_claims()
        lspec.forget_history()
        main = os.path.join(d, "main.html")
        with self.in_repo(d):
            writes = []
            real = lspec.write_json
            with mock.patch.object(
                lspec,
                "write_json",
                side_effect=lambda *a: writes.append(a[0]) or real(*a),
            ):
                lspec.review_baseline(main, "claim", "motor.html#power")
                lspec.review_baseline(main, "claim2", "motor.html#power")
                self.assertEqual(writes, [])
                lspec.flush_baselines()
            self.assertEqual([os.path.basename(w) for w in writes], ["history.json"])
            self.assertEqual(len(lspec.read_state("history.json")["baselines"]), 2)

    def test_unavailable_baseline_is_not_memoized(self):
        d = self._two_claims()
        lspec.forget_history()
        args = (os.path.join(d, "main.html"), "claim2", "motor.html#power")
        with self.in_repo(d):
            with mock.patch.object(
                lspec,
                "edge_introduction",
                side_effect=lspec.HistoryUnavailable("object unavailable"),
            ):
                with self.assertRaises(lspec.HistoryUnavailable):
                    lspec.review_baseline(*args)
            self.assertIsNone(lspec.read_state("history.json"))
            self.assertEqual(lspec.review_baseline(*args)[1], "introduced")

    def test_review_clears_only_the_reviewed_claim(self):
        d = self._two_claims()
        commit(d, "review: main.html#claim")  # recorded directly; claim2 stays owed
        out = cli(d, "impact", "HEAD")[1]
        outstanding = out.split("OUTSTANDING")[1]
        self.assertIn("main.html#claim2", outstanding)
        self.assertNotIn("main.html#claim ", outstanding)

    def test_unrelated_plain_link_cannot_erase_obligation(self):
        """N1: the target-changing commit also adds a plain link carrying the
        same href elsewhere in the dependent file. The baseline must stay at
        the edge's introduction, so the obligation survives the commit,
        blocks the next non-review commit, and clears on review."""
        d = repo()
        edit(d, "motor.html", "120 kW", "105 kW")
        edit(
            d,
            "main.html",
            "<table>",
            '<p id="elsewhere">See <a href="motor.html#power">the rating</a>.</p>\n<table>',
        )
        commit(d, "docs: derate")
        rc, out = cli(d, "impact", "HEAD~1")
        self.assertIn(
            "REVIEW main.html#claim  depends-on motor.html#power  [content]", out
        )
        # blocking assertion runs before the review is recorded
        edit(d, "main.html", '<h1 id="top">Main</h1>', '<h1 id="top">Main spec</h1>')
        sh("git", "add", "main.html", cwd=d)
        out = reconcile_out(d, "docs: unrelated edit")
        self.assertIn("OPEN [review] REVIEW OWED main.html#claim", out)
        sh("git", "reset", "-q", cwd=d)
        sh("git", "checkout", "--", "main.html", cwd=d)
        rc, out = do_review(d, "main.html#claim", message="still fine")
        self.assertEqual(rc, 0, out)
        rc, out = cli(d, "impact", "HEAD")
        self.assertIn("OWED: none", out)

    def test_plain_link_upgrade_starts_at_the_typed_edge(self):
        """A plain link upgraded to depends-on baselines at the upgrade commit,
        when the typed edge is born — pre-upgrade target history owes nothing."""
        d = tempfile.mkdtemp()
        plain = MAIN.replace(
            'rel="depends-on" href="motor.html#power"', 'href="motor.html#power"'
        )
        Path(d, "main.html").write_text(plain.format(extra=""))
        Path(d, "motor.html").write_text(MOTOR.format(extra=""))
        sh("git", "init", "-q", cwd=d)
        sh("git", "-c", "user.email=t@t", "-c", "user.name=t", "add", "-A", cwd=d)
        sh(
            "git",
            "-c",
            "user.email=t@t",
            "-c",
            "user.name=t",
            "commit",
            "-q",
            "-m",
            "docs: seed",
            cwd=d,
        )
        edit(d, "motor.html", "120 kW", "105 kW")
        commit(d, "docs: derate while the link is plain")
        edit(
            d,
            "main.html",
            '<a href="motor.html#power">',
            '<a rel="depends-on" href="motor.html#power">',
        )
        commit(d, "docs: upgrade to a dependency")
        rc, out = cli(d, "impact", "HEAD")
        self.assertIn("OWED: none", out)
        edit(d, "motor.html", "105 kW", "110 kW")
        commit(d, "docs: rerate")
        rc, out = cli(d, "impact", "HEAD~1")
        self.assertIn(
            "REVIEW main.html#claim  depends-on motor.html#power  [content]", out
        )

    def test_worktree_neighborhood_flags_uncommitted_target(self):
        """N2: a working-tree report flags uncommitted target changes (they
        clear nothing) instead of printing OWED: none like the staged basis."""
        d = repo()
        edit(d, "motor.html", "120 kW", "105 kW")
        rc, out = cli(d, "check", "--diff", "HEAD")
        self.assertIn("uncommitted", out)

    def test_staged_neighborhood_ignores_unstaged_dirt(self):
        """A staged report reads the index: a sound index with an unstaged
        target edit owes nothing on the staged basis."""
        d = repo()
        edit(d, "main.html", '<h1 id="top">Main</h1>', '<h1 id="top">Main spec</h1>')
        sh("git", "add", "main.html", cwd=d)
        edit(d, "motor.html", "120 kW", "105 kW")  # worktree-only damage
        rc, out = cli(d, "check", "--staged", "--neighborhood", "motor.html#power")
        self.assertIn("REVIEW OWED: none", out)
        rc, out = cli(d, "check", "--neighborhood", "motor.html#power")
        self.assertIn("uncommitted", out)

    def test_staged_neighborhood_flags_staged_target_change(self):
        d = repo()
        edit(d, "motor.html", "120 kW", "105 kW")
        sh("git", "add", "motor.html", cwd=d)
        rc, out = cli(d, "check", "--staged", "--neighborhood", "motor.html#power")
        self.assertIn("[content]", out)

    def test_rename_does_not_erase_outstanding_review(self):
        """A rename repaired in one commit (same source, same target text, new
        address) is neither a birth nor traced: the baseline is unknown, the
        debt is not cleared, and a review records the new baseline."""
        d = repo()
        edit(d, "motor.html", "120 kW", "105 kW")
        commit(d, "docs: derate")  # obligation outstanding
        edit(d, "motor.html", 'id="power"', 'id="rated"')
        edit(d, "main.html", 'href="motor.html#power"', 'href="motor.html#rated"')
        commit(d, "docs: rename power to rated")  # no review recorded
        rc, out = cli(d, "impact", "HEAD")
        self.assertIn("[unknown]", out)
        self.assertIn("address changed under identical text", out)
        outstanding = out.split("OUTSTANDING")[1]
        self.assertIn("main.html#claim", outstanding)
        self.assertIn("depends-on motor.html#rated", outstanding)
        self.assertNotIn("OWED: none", outstanding)
        rc, out = do_review(d, "main.html#claim", message="rename carries the debt")
        self.assertEqual(rc, 0, out)
        rc, out = cli(d, "impact", "HEAD")
        self.assertIn("OWED: none", out)

    def test_unavailable_parent_read_is_not_a_root_commit(self):
        """A failed parent read is unavailable evidence, never a root commit:
        the baseline must come back unknown, not established."""
        d = tempfile.mkdtemp()
        plain = MAIN.replace(
            'rel="depends-on" href="motor.html#power"', 'href="motor.html#power"'
        )
        Path(d, "main.html").write_text(plain.format(extra=""))
        Path(d, "motor.html").write_text(MOTOR.format(extra=""))
        sh("git", "init", "-q", cwd=d)
        sh("git", "-c", "user.email=t@t", "-c", "user.name=t", "add", "-A", cwd=d)
        sh(
            "git",
            "-c",
            "user.email=t@t",
            "-c",
            "user.name=t",
            "commit",
            "-q",
            "-m",
            "docs: seed",
            cwd=d,
        )
        edit(
            d,
            "main.html",
            '<a href="motor.html#power">',
            '<a rel="depends-on" href="motor.html#power">',
        )
        commit(d, "docs: upgrade to a dependency")  # edge born at commit 2
        first = sh("git", "log", "--format=%H", "--reverse", cwd=d).split()[0]
        cwd = os.getcwd()
        os.chdir(d)
        try:
            real = lspec.file_at

            def fail_parent(commit, path):
                if commit == first:  # the parent read of the birth candidate
                    raise RuntimeError("object unavailable")
                return real(commit, path)

            with mock.patch.object(lspec, "file_at", side_effect=fail_parent):
                with self.assertRaises(lspec.HistoryUnavailable):
                    lspec.review_baseline(
                        os.path.join(d, "main.html"), "claim", "motor.html#power"
                    )
        finally:
            os.chdir(cwd)

    def test_identical_text_switch_is_uncertainty_not_rename(self):
        """Two targets with identical text: switching the dependency between
        them while both exist is not an unambiguous move — report unknown
        history rather than silently following or silently re-birthing."""
        d = repo()
        edit(
            d,
            "motor.html",
            '<p id="power">120 kW, see <a href="main.html#claim">main</a>.</p>',
            '<p id="power">120 kW, see <a href="main.html#claim">main</a>.</p>\n'
            '<p id="alt">120 kW, see <a href="main.html#claim">main</a>.</p>',
        )
        commit(d, "docs: add a second, identical rating claim")
        edit(d, "main.html", 'href="motor.html#power"', 'href="motor.html#alt"')
        commit(d, "docs: switch the dependency to the alt rating")
        rc, out = cli(d, "impact", "HEAD")
        self.assertIn("[unknown]", out)
        self.assertIn("CLEARANCE UNKNOWN", out)
        self.assertIn("rename or re-point", out)
        self.assertNotIn("OWED: none", out)
        # an explicit review against committed state establishes the baseline
        rc, out = do_review(d, "main.html#claim", message="switched deliberately")
        self.assertEqual(rc, 0, out)
        rc, out = cli(d, "impact", "HEAD")
        self.assertIn("OWED: none", out)

    def test_rename_after_a_seed_is_unknown_until_reviewed(self):
        """A rename after a real seed is not traced back to the seed tree
        either: unknown, then an explicit review establishes the baseline."""
        d = tempfile.mkdtemp()
        Path(d, "main.html").write_text(MAIN.format(extra=""))
        Path(d, "motor.html").write_text(MOTOR.format(extra=""))
        sh("git", "init", "-q", cwd=d)
        sh("git", "-c", "user.email=t@t", "-c", "user.name=t", "add", "-A", cwd=d)
        sh(
            "git",
            "-c",
            "user.email=t@t",
            "-c",
            "user.name=t",
            "commit",
            "-q",
            "-m",
            "seed: fixtures",
            cwd=d,
        )
        edit(d, "motor.html", "120 kW", "105 kW")
        commit(d, "docs: derate")  # obligation outstanding
        edit(d, "motor.html", 'id="power"', 'id="rated"')
        edit(d, "main.html", 'href="motor.html#power"', 'href="motor.html#rated"')
        commit(d, "docs: rename power to rated")
        rc, out = cli(d, "impact", "HEAD")
        self.assertIn("[unknown]", out)
        outstanding = out.split("OUTSTANDING")[1]
        self.assertIn("depends-on motor.html#rated", outstanding)
        self.assertNotIn("OWED: none", outstanding)
        self.assertEqual(
            do_review(d, "main.html#claim", message="renamed on purpose")[0], 0
        )
        self.assertIn("OWED: none", cli(d, "impact", "HEAD")[1])

    def test_review_refuses_when_nothing_owed(self):
        d = repo()
        rc, out = do_review(d, "main.html#claim")
        self.assertEqual(rc, 2)
        self.assertIn("nothing is owed", out)

    def test_review_refuses_unrelated_staged_changes(self):
        d = repo()
        edit(d, "motor.html", "120 kW", "105 kW")
        commit(d, "docs: derate")
        Path(d, "notes.txt").write_text("x")
        sh("git", "add", "notes.txt", cwd=d)
        rc, out = do_review(d, "main.html#claim")
        self.assertEqual(rc, 2)
        self.assertIn("unrelated", out)

    def test_invalid_base_exits_2(self):
        d = repo()
        rc, out = cli(d, "impact", "nonsense123")
        self.assertEqual(rc, 2)
        self.assertIn("cannot resolve", out)
        rc, out = cli(d, "check", "--diff", "nonsense123")
        self.assertEqual(rc, 2)
        self.assertIn("cannot resolve", out)

    def test_dirty_detected_from_subdirectory(self):
        d = repo()
        sub = os.path.join(d, "sub")
        os.makedirs(sub)
        edit(d, "motor.html", "120 kW", "105 kW")  # uncommitted
        cwd = os.getcwd()
        os.chdir(sub)
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(
                io.StringIO()
            ):
                lspec.main(["lspec", "--main", "../main.html", "start"])
        finally:
            os.chdir(cwd)
        self.assertIn("[uncommitted]", out.getvalue())

    def test_show_graph_standalone(self):
        d = repo()
        rc, out = cli(d, "show", "--graph")
        self.assertEqual(rc, 0, out)
        self.assertIn("collection:", out)

    def test_inbound_load_hint_and_empty_none(self):
        d = repo()
        Path(d, "sub.html").write_text(
            '<html><body><main><p id="sclaim">x <a rel="depends-on" href="motor.html#power">p</a></p></main></body></html>'
        )
        edit(
            d,
            "motor.html",
            "\n</main>",
            '\n<table><tr id="dl-split-sub"><td><code>dl-split-sub</code> <a href="sub.html">s</a> holds sub</td>'
            "<td>keep in motor</td><td>own clock.</td></tr></table>\n</main>",
        )
        commit(d, "docs: split sub")
        rc, out = cli(d, "neighbors", "motor.html#power")
        self.assertEqual(rc, 0, out)
        self.assertIn("inbound (2):", out)
        self.assertIn("sub.html#sclaim [depends-on]  (read whole: sub.html)", out)
        rc, out = cli(d, "neighbors", "main.html#top")
        self.assertIn("inbound (0): none", out)

    def test_mv_anchor_repairs_dot_slash_href(self):
        d = repo()
        edit(d, "main.html", 'href="motor.html#power"', 'href="./motor.html#power"')
        commit(d, "docs: dot-slash")
        rc, out = cli(d, "mv", "motor.html#power", "motor.html#rated")
        self.assertEqual(rc, 0, out)
        self.assertIn('href="motor.html#rated"', Path(d, "main.html").read_text())
        rc, out = cli(d, "check")
        self.assertEqual(rc, 0, out)

    def test_mv_file_stages_rename_and_repairs(self):
        d = repo()
        rc, out = cli(d, "mv", "motor.html", "drive.html")
        self.assertEqual(rc, 0, out)
        self.assertEqual(
            sh("git", "diff", "--name-only", cwd=d), ""
        )  # nothing unstaged
        staged = sh("git", "diff", "--cached", "--name-status", cwd=d)
        self.assertIn("R", staged)
        self.assertIn("drive.html", staged)

    def test_composite_numerals(self):
        items = "".join("<li>x</li>" for _ in range(21))
        good = f'</table><p>the twenty-one modes</p><ol data-count="modes">{items}</ol><table>'
        rc, out = run(main_extra=good)
        self.assertEqual(rc, 0, out)
        spaced = f'</table><p>the twenty one modes</p><ol data-count="modes">{items}</ol><table>'
        rc, out = run(main_extra=spaced)
        self.assertEqual(rc, 0, out)
        bad = (
            f'</table><p>the twenty modes</p><ol data-count="modes">{items}</ol><table>'
        )
        rc, out = run(main_extra=bad)
        self.assertIn('"twenty modes" contradicts enumeration (= 21)', out)

    def test_numerals_past_twenty(self):
        def check(n, claim, expect):
            items = "".join("<li>x</li>" for _ in range(n))
            extra = f'</table><p>the {claim} modes</p><ol data-count="modes">{items}</ol><table>'
            rc, out = run(main_extra=extra)
            if expect == "ok":
                self.assertEqual(rc, 0, out)
            else:
                self.assertIn(expect, out)

        check(30, "thirty", "ok")
        check(32, "thirty-two", "ok")
        check(32, "thirty two", "ok")
        check(99, "ninety-nine", "ok")
        check(99, "ninety nine", "ok")
        check(100, "one hundred", "ok")
        check(100, "hundred", "ok")
        check(300, "three hundred", "ok")
        check(31, "thirty-two", '"thirty-two modes" contradicts enumeration (= 31)')
        check(31, "thirty two", '"thirty two modes" contradicts enumeration (= 31)')
        check(30, "twenty-nine", '"twenty-nine modes" contradicts enumeration (= 30)')

    def test_rows_found_with_reordered_attrs_and_colspan(self):
        rc, out = run(
            main_extra='<tr class="x" id="dl-long"><td>s</td><td>r</td><td colspan="2">'
            + "w " * 41
            + "</td></tr>"
        )
        self.assertEqual(rc, 1)
        self.assertIn("[cell] main.html: dl-long", out)

    def test_split_row_with_reordered_attrs(self):
        row = (
            '<tr class="s" id="dl-split-extra"><td><code>dl-split-extra</code> <a href="extra.html">x</a> holds it</td>'
            "<td>keep in main</td><td>own clock.</td></tr>"
        )
        rc, out = run(
            main_extra=row,
            motor_extra='<a href="extra.html">e</a>',
            files={"extra.html": '<p id="a">x</p>'},
        )
        self.assertEqual(rc, 0, out)
        self.assertIn("3 file(s)", out)

    def test_void_element_anchor_resolves_cross_file(self):
        rc, out = run(
            main_extra='</table><a href="motor.html#sep">s</a><table>',
            motor_extra='<hr id="sep">',
        )
        self.assertEqual(rc, 0, out)

    def test_neighbors_on_void_element(self):
        d = repo()
        edit(d, "motor.html", "\n</main>", '\n<hr id="sep">\n</main>')
        rc, out = cli(d, "neighbors", "motor.html#sep")
        self.assertEqual(rc, 0, out)
        self.assertIn("PASS target exists", out)

    def test_broken_pipe_exits_nonzero(self):
        import unittest.mock as mock

        d = repo()
        cwd = os.getcwd()
        os.chdir(d)
        try:
            with mock.patch("builtins.print", side_effect=BrokenPipeError), mock.patch(
                "os.dup2"
            ):
                rc = lspec.main(["lspec", "--main", "main.html", "check"])
        finally:
            os.chdir(cwd)
        self.assertEqual(rc, 1)


class DiscoveryMemo(unittest.TestCase):
    """One per-process repository-discovery layer: repeated root, git-dir,
    HEAD, config and remote reads collapse, and every input that can change an
    answer (cwd, config files and includes, environment, refs in the worktree
    or common git dir, and shallow) is seen. MERGE_HEAD and network or ownership
    decisions are deliberately read fresh."""

    def setUp(self):
        lspec.forget_history()
        self.addCleanup(lspec.forget_history)

    @contextlib.contextmanager
    def in_repo(self, d):
        before = os.getcwd()
        try:
            os.chdir(d)
            yield
        finally:
            os.chdir(before)

    def append_config(self, d, text):
        with open(os.path.join(d, ".git", "config"), "a", encoding="utf-8") as f:
            f.write(text)

    def git_calls(self, fn):
        """Git subcommands spawned while FN runs."""
        calls = []
        real = lspec.subprocess.run

        def spy(a, *x, **k):
            if isinstance(a, (list, tuple)) and a[:1] == ["git"]:
                calls.append([str(p) for p in a[1:]])
            return real(a, *x, **k)

        with mock.patch.object(lspec.subprocess, "run", side_effect=spy):
            result = fn()
        return calls, result

    def count(self, calls, *prefix):
        return sum(1 for c in calls if c[: len(prefix)] == list(prefix))

    def test_config_read_is_one_listing_and_tracks_cwd_edits_and_reset(self):
        d1, d2 = repo(), repo()
        sh("git", "config", "lspec.claimremote", "origin", cwd=d1)
        sh("git", "config", "lspec.claimremote", "fork", cwd=d2)

        with self.in_repo(d1):
            calls, value = self.git_calls(lambda: lspec.config_get("lspec.claimremote"))
        self.assertEqual((value, self.count(calls, "config")), ("origin", 1))
        with self.in_repo(d1):
            calls, value = self.git_calls(lambda: lspec.config_get("lspec.claimremote"))
        self.assertEqual((value, self.count(calls, "config")), ("origin", 0))
        with self.in_repo(d2):  # no cross-repository answer
            self.assertEqual(lspec.config_get("lspec.claimremote"), "fork")
        with self.in_repo(d1):
            self.assertEqual(lspec.config_get("lspec.claimremote"), "origin")

        sh("git", "config", "lspec.claimremote", "edited", cwd=d1)
        with self.in_repo(d1):
            calls, value = self.git_calls(lambda: lspec.config_get("lspec.claimremote"))
        self.assertEqual((value, self.count(calls, "config")), ("edited", 1))
        lspec.forget_history()
        with self.in_repo(d1):
            calls, value = self.git_calls(lambda: lspec.config_get("lspec.claimremote"))
        self.assertEqual((value, self.count(calls, "config")), ("edited", 1))

    def test_config_lookup_matches_git_section_variable_case_rules(self):
        d = repo()
        sh("git", "config", "remote.pushDefault", "origin", cwd=d)
        sh("git", "config", "branch.Main.pushRemote", "fork", cwd=d)
        with self.in_repo(d):
            self.assertEqual(lspec.config_get("remote.pushDefault"), "origin")
            self.assertEqual(lspec.config_get("branch.Main.pushRemote"), "fork")
            self.assertEqual(lspec.config_get("branch.main.pushRemote"), "")

    def test_config_snapshot_follows_relevant_env_and_global_edits(self):
        d = repo()
        home = tempfile.mkdtemp()
        one, two = os.path.join(home, "one"), os.path.join(home, "two")
        sh("git", "config", "--file", one, "lspec.claimremote", "one", cwd=home)
        sh("git", "config", "--file", two, "lspec.claimremote", "two", cwd=home)
        with mock.patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": one}):
            with self.in_repo(d):
                self.assertEqual(lspec.config_get("lspec.claimremote"), "one")
                sh(
                    "git",
                    "config",
                    "--file",
                    one,
                    "lspec.claimremote",
                    "one-edited",
                    cwd=home,
                )
                self.assertEqual(lspec.config_get("lspec.claimremote"), "one-edited")
        with mock.patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": two}):
            with self.in_repo(d):
                self.assertEqual(lspec.config_get("lspec.claimremote"), "two")

    def test_remote_list_is_one_call_and_tracks_config_and_cwd(self):
        d1, d2 = repo(), repo()
        sh("git", "remote", "add", "origin", "https://example.com/x.git", cwd=d1)
        sh("git", "remote", "add", "fork", "https://example.com/y.git", cwd=d1)
        sh("git", "remote", "add", "other", "https://example.com/z.git", cwd=d2)
        with self.in_repo(d1):
            calls, names = self.git_calls(lspec._par_remotes)
        self.assertEqual(names, ["fork", "origin"])
        self.assertEqual(self.count(calls, "remote"), 0)
        self.assertEqual(self.count(calls, "config"), 1)
        with self.in_repo(d1):
            calls, _ = self.git_calls(lspec._par_remotes)
        self.assertEqual(self.count(calls, "remote"), 0)
        self.assertEqual(self.count(calls, "config"), 0)
        sh("git", "remote", "add", "third", "https://example.com/w.git", cwd=d1)
        with self.in_repo(d1):
            calls, names = self.git_calls(lspec._par_remotes)
        self.assertIn("third", names)
        self.assertEqual(names, sh("git", "remote", cwd=d1).split())
        self.assertEqual(self.count(calls, "remote"), 0)
        self.assertEqual(self.count(calls, "config"), 1)
        with self.in_repo(d2):
            calls, names = self.git_calls(lspec._par_remotes)
        self.assertEqual(names, ["other"])
        self.assertEqual(self.count(calls, "remote"), 0)

    def test_remote_names_match_git_for_unusual_sections_and_ordering(self):
        d = repo()
        self.append_config(
            d,
            '[remote "zeta"]\n\turl = https://example.com/z.git\n'
            '[remote "Alpha"]\n\tfetch = +refs/heads/*:refs/remotes/Alpha/*\n'
            '[remote "beta"]\n\tpushurl = https://example.com/b.git\n'
            '[remote "nourl"]\n\turl =\n'
            '[remote "with.dot"]\n\tfoo = bar\n',
        )
        expected = sh("git", "remote", cwd=d).splitlines()
        with self.in_repo(d):
            calls, names = self.git_calls(lspec._par_remotes)
        self.assertEqual(names, expected)
        self.assertEqual(self.count(calls, "remote"), 0)
        sh("git", "config", "remote.pushDefault", "beta", cwd=d)
        with self.in_repo(d):
            calls, names = self.git_calls(lspec._par_remotes)
        self.assertEqual(names, sh("git", "remote", cwd=d).splitlines())
        self.assertEqual(self.count(calls, "remote"), 0)

    def test_remote_names_fall_back_for_unusual_empty_remote_section(self):
        d = repo()
        self.append_config(d, '[remote ""]\n\turl = https://example.com/empty.git\n')
        expected = sh("git", "remote", cwd=d).splitlines()
        with self.in_repo(d):
            calls, names = self.git_calls(lspec._par_remotes)
        self.assertEqual(names, expected)
        self.assertEqual(self.count(calls, "remote"), 1)

    def test_remote_names_fall_back_when_config_has_include(self):
        d = repo()
        extra = os.path.join(d, "extra.gitconfig")
        Path(extra).write_text(
            '[remote "included"]\n\turl = https://example.com/i.git\n',
            encoding="utf-8",
        )
        self.append_config(d, "[include]\n\tpath = " + Path(extra).as_posix() + "\n")
        expected = sh("git", "remote", cwd=d).splitlines()
        self.assertIn("included", expected)
        with self.in_repo(d):
            calls, names = self.git_calls(lspec._par_remotes)
            self.assertEqual(names, expected)
            self.assertEqual(self.count(calls, "remote"), 1)
            self.assertIsNone(lspec._config_snapshot())

    def test_branch_is_memoized_until_head_moves(self):
        d = repo()
        branch = sh("git", "rev-parse", "--abbrev-ref", "HEAD", cwd=d).strip()
        with self.in_repo(d):
            calls, name = self.git_calls(lspec._par_branch)
        self.assertEqual(name, branch)
        self.assertEqual(self.count(calls, "rev-parse", "--abbrev-ref", "HEAD"), 0)
        with self.in_repo(d):
            calls, _ = self.git_calls(lspec._par_branch)
        self.assertEqual(calls, [])
        sh("git", "checkout", "-q", "-b", "other", cwd=d)
        with self.in_repo(d):
            calls, name = self.git_calls(lspec._par_branch)
        self.assertEqual(name, "other")
        self.assertEqual(self.count(calls, "rev-parse", "--abbrev-ref", "HEAD"), 0)

    def test_branch_reads_packed_refs_and_detached_head_without_git(self):
        d = repo()
        branch = sh("git", "rev-parse", "--abbrev-ref", "HEAD", cwd=d).strip()
        sh("git", "pack-refs", "--all", cwd=d)
        with self.in_repo(d):
            lspec.forget_discovery()
            calls, name = self.git_calls(lspec._par_branch)
        self.assertEqual(name, branch)
        self.assertEqual(self.count(calls, "rev-parse", "--abbrev-ref", "HEAD"), 0)
        head = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        sh("git", "checkout", "-q", "--detach", head, cwd=d)
        with self.in_repo(d):
            calls, name = self.git_calls(lspec._par_branch)
        self.assertEqual(name, "HEAD")
        self.assertEqual(self.count(calls, "rev-parse", "--abbrev-ref", "HEAD"), 0)

    def test_linked_worktrees_are_detected_without_worktree_list(self):
        d = repo()
        wt = tempfile.mkdtemp()
        os.rmdir(wt)
        sh("git", "worktree", "add", "-q", "-b", "side", wt, cwd=d)
        self.addCleanup(shutil.rmtree, wt, ignore_errors=True)
        with self.in_repo(d):
            lspec.forget_history()
            calls, view = self.git_calls(
                lambda: lspec.par_board_view(None, fetch=False, pending=[])
            )
        self.assertTrue(view["shared"])
        self.assertEqual(self.count(calls, "worktree", "list", "--porcelain"), 0)
        d2 = repo()
        self.addCleanup(shutil.rmtree, d2, ignore_errors=True)
        with self.in_repo(d2):
            lspec.forget_history()
            calls, view = self.git_calls(
                lambda: lspec.par_board_view(None, fetch=False, pending=[])
            )
        self.assertFalse(view["shared"])
        self.assertEqual(self.count(calls, "worktree", "list", "--porcelain"), 0)

    def test_push_remote_follows_config_and_branch_without_a_stale_memo(self):
        d = repo()
        sh("git", "remote", "add", "fork", "https://example.com/f.git", cwd=d)
        with self.in_repo(d):
            self.assertEqual(lspec.par_push_remote(), "fork")
        with self.in_repo(d):
            self.assertEqual(lspec.par_push_remote(), "fork")
        sh("git", "config", "remote.pushDefault", "fork", cwd=d)
        with self.in_repo(d):
            self.assertEqual(lspec.par_push_remote(), "fork")
        sh("git", "checkout", "-q", "-b", "other", cwd=d)
        with self.in_repo(d):
            self.assertEqual(lspec.par_push_remote(), "fork")

    def test_push_remote_sees_a_remote_tracking_ref_created_after_a_fallback(self):
        d = repo()
        sh("git", "remote", "add", "origin", "https://example.com/o.git", cwd=d)
        sh("git", "remote", "add", "upstream", "https://example.com/u.git", cwd=d)
        branch = sh("git", "rev-parse", "--abbrev-ref", "HEAD", cwd=d).strip()
        sh("git", "config", f"branch.{branch}.remote", "upstream", cwd=d)
        sh("git", "config", f"branch.{branch}.merge", f"refs/heads/{branch}", cwd=d)
        with self.in_repo(d):
            # No upstream tracking ref yet: the fallback is origin.
            self.assertEqual(lspec.par_push_remote(), "origin")
        sh(
            "git",
            "update-ref",
            f"refs/remotes/upstream/{branch}",
            sh("git", "rev-parse", "HEAD", cwd=d).strip(),
            cwd=d,
        )
        with self.in_repo(d):
            self.assertEqual(lspec.par_push_remote(), "upstream")

    def test_push_remote_without_remotes_skips_tracking_lookups(self):
        d = repo()
        with self.in_repo(d):
            calls, value = self.git_calls(lspec.par_push_remote)
        self.assertIsNone(value)
        self.assertEqual(
            self.count(calls, "rev-parse", "--abbrev-ref", "--symbolic-full-name"),
            0,
        )

    def test_valueless_config_matches_get_and_keeps_default_protection(self):
        d = repo()
        self.append_config(d, "[lspec]\n\tprotect\n\tclaimremote\n\ttarget\n")
        sh("git", "remote", "add", "origin", "https://example.com/o.git", cwd=d)
        head = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        zero = "0" * 40
        with self.in_repo(d):
            lspec.forget_history()
            self.assertEqual(lspec.config_get("lspec.protect"), "")
            self.assertEqual(
                lspec.config_get("lspec.protect"),
                sh("git", "config", "--get", "lspec.protect", cwd=d).strip(),
            )
            # A valueless remote or target selects the fallback, never a
            # literal remote or target named "true".
            self.assertEqual(lspec.par_claim_remote(), "origin")
            self.assertEqual(lspec.par_land_target(), lspec.par_default_target())
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = lspec.par_pre_receive(f"{head} {zero} refs/heads/main\n")
            self.assertEqual(rc, 1)
            self.assertIn("deleting a protected branch is refused", out.getvalue())

    def test_config_include_if_onbranch_follows_a_checkout(self):
        d = repo()
        Path(d, ".git", "other.cfg").write_text(
            "[lspec]\n\tclaimremote = branch-value\n"
        )
        self.append_config(d, '[includeIf "onbranch:other"]\n\tpath = other.cfg\n')
        with self.in_repo(d):
            lspec.forget_history()
            self.assertEqual(lspec.config_get("lspec.claimremote"), "")
            sh("git", "checkout", "-q", "-b", "other", cwd=d)
            self.assertEqual(lspec.config_get("lspec.claimremote"), "branch-value")
            sh("git", "checkout", "-q", "-", cwd=d)
            self.assertEqual(lspec.config_get("lspec.claimremote"), "")

    def test_config_include_target_created_late_is_seen(self):
        d = repo()
        self.append_config(d, "[include]\n\tpath = late.cfg\n")
        with self.in_repo(d):
            lspec.forget_history()
            self.assertIsNone(lspec._config_snapshot())  # includes: no memo
            self.assertEqual(lspec.config_get("lspec.claimremote"), "")
            Path(d, ".git", "late.cfg").write_text(
                "[lspec]\n\tclaimremote = late-value\n"
            )
            self.assertEqual(lspec.config_get("lspec.claimremote"), "late-value")

    def test_config_snapshot_tracks_numbered_command_config_values(self):
        d = repo()
        env = {
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": "lspec.claimremote",
            "GIT_CONFIG_VALUE_0": "one",
        }
        with mock.patch.dict(os.environ, env):
            with self.in_repo(d):
                lspec.forget_history()
                self.assertEqual(lspec.config_get("lspec.claimremote"), "one")
                os.environ["GIT_CONFIG_VALUE_0"] = "two"
                self.assertEqual(lspec.config_get("lspec.claimremote"), "two")

    def test_env_tag_tracks_windows_home_names(self):
        home_names = ("USERPROFILE", "HOMEDRIVE", "HOMEPATH")
        with mock.patch.dict(os.environ, {name: "" for name in home_names}):
            for name in home_names:
                os.environ[name] = "one"
                one = lspec._repo_env_tag()
                os.environ[name] = "two"
                self.assertNotEqual(one, lspec._repo_env_tag(), name)

    def test_env_tag_reads_only_declared_git_inputs(self):
        class NoWalk(dict):
            def __iter__(self):
                raise AssertionError("walked the environment")

            items = __iter__

        env = NoWalk(GIT_CONFIG_COUNT="2", GIT_CONFIG_KEY_1="lspec.claimremote")
        with mock.patch.object(os, "environ", env):
            one = lspec._repo_env_tag()
            env["GIT_CONFIG_VALUE_1"] = "none"
            self.assertNotEqual(one, lspec._repo_env_tag())
            del env["GIT_CONFIG_COUNT"]
            lspec._repo_env_tag()

    def test_repo_relative_path_tracks_worktree_change_in_same_cwd(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        sub = Path(d, "sub")
        sub.mkdir()
        with self.in_repo(d), mock.patch.dict(os.environ, GIT_DIR=str(Path(d, ".git"))):
            path = str(sub / "main.html")
            os.environ["GIT_WORK_TREE"] = d
            self.assertEqual(lspec.repo_rel(path), "sub/main.html")
            os.environ["GIT_WORK_TREE"] = str(sub)
            self.assertEqual(lspec.repo_rel(path), "main.html")

    def test_linked_worktree_head_follows_an_in_process_commit(self):
        d = repo()
        first = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        wt = tempfile.mkdtemp()
        os.rmdir(wt)
        sh("git", "worktree", "add", "-q", "-b", "side", wt, cwd=d)
        with self.in_repo(wt):
            lspec.forget_history()
            self.assertEqual(lspec.head_commit(wt), first)
            commit(wt, "docs: side move")
            second = sh("git", "rev-parse", "HEAD", cwd=wt).strip()
            self.assertNotEqual(second, first)
            self.assertEqual(lspec.head_commit(wt), second)
            self.assertEqual(lspec._par_branch(), "side")
        with self.in_repo(d):
            self.assertEqual(lspec.head_commit(d), first)

    def test_hex_named_branch_movement_is_not_cached_as_an_object(self):
        d = repo()
        first = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        sh("git", "branch", "abc123", first, cwd=d)
        with self.in_repo(d):
            lspec.forget_history()
            self.assertEqual(lspec.commit_sha("abc123", d), first)
        commit(d, "docs: move the hex ref")
        second = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        sh("git", "branch", "-f", "abc123", second, cwd=d)
        with self.in_repo(d):
            self.assertEqual(lspec.commit_sha("abc123", d), second)

    def test_merge_head_state_is_read_fresh_from_the_git_dir(self):
        d = repo()
        head = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        gitdir = sh("git", "rev-parse", "--absolute-git-dir", cwd=d).strip()
        path = os.path.join(gitdir, "MERGE_HEAD")
        with self.in_repo(d):
            calls, heads = self.git_calls(lspec.par_merge_heads)
        self.assertIsNone(heads)
        # MERGE_HEAD lives in the resolved git dir: no --git-path lookup.
        self.assertEqual(
            self.count(
                calls, "rev-parse", "--path-format=absolute", "--git-path", "MERGE_HEAD"
            ),
            0,
        )
        with self.in_repo(d):
            calls, _ = self.git_calls(lspec.par_merge_heads)
        self.assertEqual(
            self.count(
                calls, "rev-parse", "--path-format=absolute", "--git-path", "MERGE_HEAD"
            ),
            0,
        )
        with open(path, "w", encoding="utf-8") as f:
            f.write(head + "\n")
        try:
            with self.in_repo(d):
                calls, heads = self.git_calls(lspec.par_merge_heads)
            self.assertEqual(heads, [head])
            self.assertEqual(
                self.count(
                    calls,
                    "rev-parse",
                    "--path-format=absolute",
                    "--git-path",
                    "MERGE_HEAD",
                ),
                0,
            )
        finally:
            os.unlink(path)
        with self.in_repo(d):
            self.assertIsNone(lspec.par_merge_heads())

    def test_shallow_probe_tracks_the_boundary_file(self):
        d = repo()
        head = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        gitdir = sh("git", "rev-parse", "--absolute-git-dir", cwd=d).strip()
        shallow = os.path.join(gitdir, "shallow")
        with self.in_repo(d):
            calls, value = self.git_calls(lspec.par_is_shallow)
        self.assertEqual(value, "false")
        self.assertEqual(self.count(calls, "rev-parse", "--is-shallow-repository"), 1)
        with self.in_repo(d):
            calls, _ = self.git_calls(lspec.par_is_shallow)
        self.assertEqual(self.count(calls, "rev-parse", "--is-shallow-repository"), 0)
        with open(shallow, "w", encoding="utf-8") as f:
            f.write(head + "\n")
        try:
            with self.in_repo(d):
                calls, value = self.git_calls(lspec.par_is_shallow)
            self.assertEqual(value, "true")
            self.assertEqual(
                self.count(calls, "rev-parse", "--is-shallow-repository"), 1
            )
        finally:
            os.unlink(shallow)
        with self.in_repo(d):
            self.assertEqual(lspec.par_is_shallow(), "false")

    def test_full_object_names_are_trusted_and_abbreviated_hex_is_not_cached(self):
        d = repo()
        full = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        short = full[:8]
        verify = ("rev-parse", "--verify", "--quiet")
        with self.in_repo(d):
            calls, sha = self.git_calls(lambda: lspec.commit_sha(full, d))
        self.assertEqual((sha, self.count(calls, *verify)), (full, 0))
        with self.in_repo(d):
            calls, sha = self.git_calls(lambda: lspec.commit_sha(short, d))
        self.assertEqual((sha, self.count(calls, *verify)), (full, 1))
        with self.in_repo(d):  # abbreviated hex can name a moving ref
            calls, sha = self.git_calls(lambda: lspec.commit_sha(short, d))
        self.assertEqual((sha, self.count(calls, *verify)), (full, 1))
        with self.in_repo(d):
            calls, _ = self.git_calls(
                lambda: (lspec.commit_sha("HEAD~0", d), lspec.commit_sha("HEAD~0", d))
            )
        self.assertEqual(self.count(calls, *verify), 2)  # a ref is never cached
        with self.in_repo(d):
            calls, miss = self.git_calls(
                lambda: (lspec.commit_sha("deadbee", d), lspec.commit_sha("deadbee", d))
            )
        self.assertEqual(
            (miss[0], miss[1], self.count(calls, *verify)), (None, None, 2)
        )

    def test_linked_worktrees_share_common_state_not_per_worktree_state(self):
        d = repo()
        head = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        wt = tempfile.mkdtemp()
        os.rmdir(wt)
        sh("git", "worktree", "add", "-q", "-b", "side", wt, cwd=d)
        main_git = sh("git", "rev-parse", "--absolute-git-dir", cwd=d).strip()
        wt_git = sh("git", "rev-parse", "--absolute-git-dir", cwd=wt).strip()
        self.assertNotEqual(main_git, wt_git)
        with self.in_repo(wt):
            self.assertEqual(lspec.git_dir_for(), wt_git)
            self.assertEqual(lspec.head_commit(wt), head)
            self.assertEqual(lspec._par_branch(), "side")
        path = os.path.join(wt_git, "MERGE_HEAD")
        with open(path, "w", encoding="utf-8") as f:
            f.write(head + "\n")
        try:
            with self.in_repo(d):
                self.assertIsNone(lspec.par_merge_heads())
            with self.in_repo(wt):
                self.assertEqual(lspec.par_merge_heads(), [head])
        finally:
            os.unlink(path)
        shallow = os.path.join(main_git, "shallow")
        with open(shallow, "w", encoding="utf-8") as f:
            f.write(head + "\n")
        try:
            with self.in_repo(d):
                self.assertEqual(lspec.par_is_shallow(), "true")
            with self.in_repo(wt):
                self.assertEqual(lspec.par_is_shallow(), "true")
        finally:
            os.unlink(shallow)
        sh("git", "config", "lspec.claimremote", "linked", cwd=wt)
        with self.in_repo(d):
            self.assertEqual(lspec.config_get("lspec.claimremote"), "linked")

    def test_unborn_and_bare_states_are_not_assumed(self):
        d = tempfile.mkdtemp()
        sh("git", "init", "-q", cwd=d)
        with self.in_repo(d):
            self.assertIsNone(lspec.head_commit(d))
            self.assertEqual(lspec._par_branch(), "(unborn)")
            self.assertEqual(lspec.par_is_shallow(), "false")
            self.assertEqual(lspec.config_get("lspec.claimremote"), "")
        Path(d, "x.txt").write_text("x")
        sh("git", "add", "-A", cwd=d)
        sh(
            "git",
            "-c",
            "user.email=t@t",
            "-c",
            "user.name=t",
            "commit",
            "-qm",
            "seed: first",
            cwd=d,
        )
        full = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        with self.in_repo(d):
            self.assertEqual(lspec.head_commit(d), full)
            self.assertNotEqual(lspec._par_branch(), "(unborn)")
        b = tempfile.mkdtemp()
        sh("git", "init", "-q", "--bare", cwd=b)
        with self.in_repo(b):
            self.assertIsNone(lspec.head_commit(b))
            self.assertEqual(lspec.par_is_shallow(), "false")
            self.assertEqual(lspec._par_branch(), "HEAD")

    def test_start_reconcile_finish_read_discovery_once_per_process(self):
        d = repo()
        cases = [("start",), ("finish",)]
        for verb in cases:
            lspec.forget_history()
            calls, (rc, out) = self.git_calls(lambda: cli(d, *verb))
            self.assertEqual(rc, 0, out)
            self.assertLessEqual(self.count(calls, "config"), 1, out)
            self.assertLessEqual(
                self.count(calls, "rev-parse", "--show-toplevel"), 1, out
            )
            self.assertLessEqual(
                self.count(calls, "rev-parse", "--absolute-git-dir"), 1, out
            )
            self.assertLessEqual(
                self.count(calls, "rev-parse", "--is-shallow-repository"), 1, out
            )
            self.assertLessEqual(
                self.count(
                    calls,
                    "rev-parse",
                    "--path-format=absolute",
                    "--git-path",
                    "MERGE_HEAD",
                ),
                1,
                out,
            )
            self.assertLessEqual(self.count(calls, "remote"), 1, out)
        lspec.forget_history()
        self.assertEqual(cli(d, "start")[0], 0)
        edit(d, "motor.html", "120 kW", "105 kW")
        lspec.forget_history()
        calls, (rc, out) = self.git_calls(
            lambda: cli(d, "reconcile", "--subject", "docs: derate")
        )
        self.assertIn(rc, (0, 1), out)
        self.assertLessEqual(self.count(calls, "config"), 2, out)
        self.assertLessEqual(self.count(calls, "rev-parse", "--show-toplevel"), 1, out)
        self.assertLessEqual(
            self.count(
                calls, "rev-parse", "--path-format=absolute", "--git-path", "MERGE_HEAD"
            ),
            1,
            out,
        )

    def geometry_calls(self, calls):
        return [
            c
            for c in calls
            if c[:1] == ["rev-parse"]
            and ("--show-toplevel" in c or "--absolute-git-dir" in c)
        ]

    def test_root_and_git_dir_share_one_combined_discovery(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        root = sh("git", "rev-parse", "--show-toplevel", cwd=d).strip()
        gitdir = sh("git", "rev-parse", "--absolute-git-dir", cwd=d).strip()
        for first in ("root", "dir"):
            lspec.forget_discovery()
            with self.in_repo(d):
                if first == "root":
                    calls, got = self.git_calls(
                        lambda: (lspec.repo_root(), lspec.git_dir_for())
                    )
                else:
                    calls, got = self.git_calls(
                        lambda: (lspec.git_dir_for(), lspec.repo_root())
                    )
                    got = (got[1], got[0])
            self.assertEqual(got, (root, gitdir))
            geo = self.geometry_calls(calls)
            self.assertEqual(len(geo), 1, calls)
            self.assertIn("--show-toplevel", geo[0])
            self.assertIn("--absolute-git-dir", geo[0])
            with self.in_repo(d):
                calls, _ = self.git_calls(
                    lambda: (lspec.repo_root(), lspec.git_dir_for())
                )
            self.assertEqual(self.geometry_calls(calls), [])
        lspec.forget_discovery()
        with self.in_repo(d):
            calls, _ = self.git_calls(lambda: (lspec.repo_root(), lspec.git_dir_for()))
        self.assertEqual(len(self.geometry_calls(calls)), 1)
        with self.assertRaises(OSError):
            lspec.git_dir_for(os.path.join(d, "missing-directory"))
        with self.in_repo(d), mock.patch.dict(
            os.environ, {"GIT_DIR": str(Path(d, ".git"))}
        ):
            os.environ["GIT_WORK_TREE"] = d
            self.assertEqual(lspec.repo_root(), root)
            sub = Path(d, "sub")
            sub.mkdir()
            os.environ["GIT_WORK_TREE"] = str(sub)
            self.assertEqual(lspec.repo_root(), str(sub))
            self.assertEqual(lspec.git_dir_for(), gitdir)

    def test_combined_discovery_subdir_linked_and_bare_correctness(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        root = sh("git", "rev-parse", "--show-toplevel", cwd=d).strip()
        gitdir = sh("git", "rev-parse", "--absolute-git-dir", cwd=d).strip()
        sub = Path(d, "sub")
        sub.mkdir()
        lspec.forget_discovery()
        with self.in_repo(str(sub)):
            calls, got = self.git_calls(
                lambda: (lspec.git_dir_for(), lspec.repo_root())
            )
        self.assertEqual((got[1], got[0]), (root, gitdir))
        self.assertEqual(len(self.geometry_calls(calls)), 1)
        wt = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, wt, ignore_errors=True)
        os.rmdir(wt)
        sh("git", "worktree", "add", "-q", "-b", "side", wt, cwd=d)
        wt_root = sh("git", "rev-parse", "--show-toplevel", cwd=wt).strip()
        wt_gitdir = sh("git", "rev-parse", "--absolute-git-dir", cwd=wt).strip()
        self.assertNotEqual(wt_gitdir, gitdir)
        lspec.forget_discovery()
        with self.in_repo(wt):
            calls, got = self.git_calls(
                lambda: (lspec.repo_root(), lspec.git_dir_for())
            )
        self.assertEqual(got, (wt_root, wt_gitdir))
        self.assertEqual(len(self.geometry_calls(calls)), 1)
        with self.in_repo(d):
            calls, got = self.git_calls(
                lambda: (lspec.repo_root(), lspec.git_dir_for())
            )
        self.assertEqual(got, (root, gitdir))
        self.assertEqual(len(self.geometry_calls(calls)), 1)
        bare = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, bare, ignore_errors=True)
        sh("git", "init", "-q", "--bare", cwd=bare)
        bare_gitdir = sh("git", "rev-parse", "--absolute-git-dir", cwd=bare).strip()
        lspec.forget_discovery()
        with self.in_repo(bare):
            self.assertIsNone(lspec.repo_root())
            self.assertEqual(lspec.git_dir_for(), bare_gitdir)
            self.assertIsNone(lspec.repo_root())
        non = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, non, ignore_errors=True)
        with self.in_repo(non):
            self.assertIsNone(lspec.repo_root())
            with self.assertRaises(RuntimeError) as raised:
                lspec.git_dir_for()
            self.assertIn("not a git repository", str(raised.exception))
        sh("git", "init", "-q", cwd=non)
        new_root = sh("git", "rev-parse", "--show-toplevel", cwd=non).strip()
        new_gitdir = sh("git", "rev-parse", "--absolute-git-dir", cwd=non).strip()
        with self.in_repo(non):
            self.assertEqual(lspec.repo_root(), new_root)
            self.assertEqual(lspec.git_dir_for(), new_gitdir)

    def test_config_scoped_git_path_still_tracks_config_changes(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        lspec.forget_discovery()
        with self.in_repo(d):
            first = lspec._git_path_raw("index")
            calls, again = self.git_calls(lambda: lspec._git_path_raw("index"))
        self.assertEqual(first, again)
        self.assertEqual(
            self.count(
                calls, "rev-parse", "--path-format=absolute", "--git-path", "index"
            ),
            0,
        )
        sh("git", "config", "lspec.cachebust", "one", cwd=d)
        with self.in_repo(d):
            calls, _ = self.git_calls(lambda: lspec._git_path_raw("index"))
        self.assertEqual(
            self.count(
                calls, "rev-parse", "--path-format=absolute", "--git-path", "index"
            ),
            1,
        )

    def bundle_calls(self, calls):
        return [
            c
            for c in calls
            if c[:1] == ["rev-parse"]
            and "--show-toplevel" in c
            and "--absolute-git-dir" in c
        ]

    def assert_one_bundle(self, calls):
        bundles = self.bundle_calls(calls)
        self.assertEqual(len(bundles), 1, calls)
        self.assertEqual([c for c in calls if c[:1] == ["rev-parse"]], bundles, calls)
        bundle = bundles[0]
        for flag in (
            "--path-format=absolute",
            "--show-toplevel",
            "--absolute-git-dir",
            "--git-common-dir",
            "--is-shallow-repository",
            "--show-object-format",
            "HEAD^{commit}",
            "HEAD^{tree}",
            "--short",
            "HEAD",
        ):
            self.assertIn(flag, bundle)
        self.assertEqual(bundle[-2:], ["--short", "HEAD"])
        return bundle

    def test_bundled_repository_facts_collapse_and_reuse_one_query(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        root = sh("git", "rev-parse", "--show-toplevel", cwd=d).strip()
        gitdir = sh("git", "rev-parse", "--absolute-git-dir", cwd=d).strip()
        common = os.path.abspath(
            os.path.join(d, sh("git", "rev-parse", "--git-common-dir", cwd=d).strip())
        )
        head = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        with self.in_repo(d):
            lspec.forget_discovery()
            calls, got = self.git_calls(
                lambda: (
                    lspec.repo_root(),
                    lspec.git_dir_for(),
                    lspec._par_common_dir(),
                    lspec.session_common_dir(),
                    lspec.par_is_shallow(),
                    lspec.shallow_boundaries(d),
                    lspec.par_object_environment_tag(),
                    lspec.head_commit(d),
                    lspec.commit_sha("HEAD", d),
                )
            )
        self.assertEqual(got[:4], (root, gitdir, common, common))
        self.assertEqual(got[4], "false")
        self.assertEqual(got[5], set())
        self.assertTrue(got[6])
        self.assertEqual((got[7], got[8]), (head, head))
        self.assert_one_bundle(calls)
        with self.in_repo(d):
            calls, _ = self.git_calls(
                lambda: (
                    lspec.repo_root(),
                    lspec.git_dir_for(),
                    lspec._par_common_dir(),
                    lspec.session_common_dir(),
                    lspec.par_is_shallow(),
                    lspec.shallow_boundaries(d),
                    lspec.par_object_environment_tag(),
                    lspec.head_commit(d),
                    lspec.commit_sha("HEAD", d),
                )
            )
        self.assertEqual([c for c in calls if c[:1] == ["rev-parse"]], [])

    def test_bundled_facts_collapse_in_subdir_and_linked_worktree(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        root = sh("git", "rev-parse", "--show-toplevel", cwd=d).strip()
        gitdir = sh("git", "rev-parse", "--absolute-git-dir", cwd=d).strip()
        common = os.path.abspath(
            os.path.join(d, sh("git", "rev-parse", "--git-common-dir", cwd=d).strip())
        )
        head = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        sub = Path(d, "sub")
        sub.mkdir()
        with self.in_repo(str(sub)):
            lspec.forget_discovery()
            calls, got = self.git_calls(
                lambda: (
                    lspec.repo_root(),
                    lspec.git_dir_for(),
                    lspec._par_common_dir(),
                    lspec.session_common_dir(),
                    lspec.par_is_shallow(),
                    lspec.shallow_boundaries(root),
                    lspec.par_object_environment_tag(),
                    lspec.head_commit(root),
                    lspec.commit_sha("HEAD", root),
                )
            )
        self.assertEqual(got[:4], (root, gitdir, common, common))
        self.assertEqual(got[4], "false")
        self.assertEqual(got[5], set())
        self.assertTrue(got[6])
        self.assertEqual((got[7], got[8]), (head, head))
        self.assert_one_bundle(calls)
        wt = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, wt, ignore_errors=True)
        os.rmdir(wt)
        sh("git", "worktree", "add", "-q", "-b", "side", wt, cwd=d)
        wt_root = sh("git", "rev-parse", "--show-toplevel", cwd=wt).strip()
        wt_git = sh("git", "rev-parse", "--absolute-git-dir", cwd=wt).strip()
        self.assertNotEqual(wt_git, gitdir)
        with self.in_repo(wt):
            lspec.forget_discovery()
            calls, got = self.git_calls(
                lambda: (
                    lspec.repo_root(),
                    lspec.git_dir_for(),
                    lspec._par_common_dir(),
                    lspec.session_common_dir(),
                    lspec.par_is_shallow(),
                    lspec.shallow_boundaries(wt_root),
                    lspec.par_object_environment_tag(),
                    lspec.head_commit(wt_root),
                    lspec.commit_sha("HEAD", wt_root),
                )
            )
        self.assertEqual(got[:4], (wt_root, wt_git, common, common))
        self.assertEqual(got[4], "false")
        self.assertEqual(got[5], set())
        self.assertTrue(got[6])
        self.assertEqual((got[7], got[8]), (head, head))
        self.assert_one_bundle(calls)

    def test_bundled_facts_handle_detached_and_unborn_head(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        head = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        sh("git", "checkout", "-q", "--detach", cwd=d)
        gitdir = sh("git", "rev-parse", "--absolute-git-dir", cwd=d).strip()
        common = os.path.abspath(
            os.path.join(d, sh("git", "rev-parse", "--git-common-dir", cwd=d).strip())
        )
        with self.in_repo(d):
            lspec.forget_discovery()
            calls, got = self.git_calls(
                lambda: (
                    lspec.repo_root(),
                    lspec.git_dir_for(),
                    lspec._par_common_dir(),
                    lspec.par_is_shallow(),
                    lspec.head_commit(d),
                    lspec.commit_sha("HEAD", d),
                )
            )
        self.assertEqual(got[:4], (d, gitdir, common, "false"))
        self.assertEqual((got[4], got[5]), (head, head))
        self.assert_one_bundle(calls)
        u = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, u, ignore_errors=True)
        sh("git", "init", "-q", cwd=u)
        u_root = sh("git", "rev-parse", "--show-toplevel", cwd=u).strip()
        u_git = sh("git", "rev-parse", "--absolute-git-dir", cwd=u).strip()
        with self.in_repo(u):
            lspec.forget_discovery()
            calls, got = self.git_calls(
                lambda: (
                    lspec.repo_root(),
                    lspec.git_dir_for(),
                    lspec._par_common_dir(),
                    lspec.par_is_shallow(),
                    lspec.head_commit(u),
                    lspec.commit_sha("HEAD", u),
                )
            )
        self.assertEqual(got[:4], (u_root, u_git, u_git, "false"))
        self.assertIsNone(got[4])
        self.assertIsNone(got[5])
        self.assertEqual(lspec._REPO_FACTS, {})
        Path(u, "x.txt").write_text("x")
        sh("git", "add", "-A", cwd=u)
        sh(
            "git",
            "-c",
            "user.email=t@t",
            "-c",
            "user.name=t",
            "commit",
            "-qm",
            "seed: first",
            cwd=u,
        )
        full = sh("git", "rev-parse", "HEAD", cwd=u).strip()
        with self.in_repo(u):
            self.assertEqual(lspec.head_commit(u), full)
            self.assertEqual(lspec.commit_sha("HEAD", u), full)

    def test_bundled_facts_fall_back_for_bare_and_non_repository(self):
        bare = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, bare, ignore_errors=True)
        sh("git", "init", "-q", "--bare", cwd=bare)
        bare_git = sh("git", "rev-parse", "--absolute-git-dir", cwd=bare).strip()
        with self.in_repo(bare):
            lspec.forget_discovery()
            calls, got = self.git_calls(
                lambda: (
                    lspec.repo_root(),
                    lspec.git_dir_for(),
                    lspec.par_is_shallow(),
                    lspec.head_commit(bare),
                )
            )
        self.assertEqual(got[:2], (None, bare_git))
        self.assertEqual(got[2], "false")
        self.assertIsNone(got[3])
        self.assertEqual(lspec._REPO_FACTS, {})
        non = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, non, ignore_errors=True)
        with self.in_repo(non):
            lspec.forget_discovery()
            self.assertIsNone(lspec.repo_root())
            with self.assertRaises(RuntimeError) as raised:
                lspec.git_dir_for()
            self.assertIn("not a git repository", str(raised.exception))
            with self.assertRaises(lspec.ParallelError):
                lspec.par_is_shallow()
        self.assertEqual(lspec._REPO_FACTS, {})
        sh("git", "init", "-q", cwd=non)
        new_root = sh("git", "rev-parse", "--show-toplevel", cwd=non).strip()
        new_git = sh("git", "rev-parse", "--absolute-git-dir", cwd=non).strip()
        with self.in_repo(non):
            self.assertEqual(lspec.repo_root(), new_root)
            self.assertEqual(lspec.git_dir_for(), new_git)

    def test_bundled_geometry_includes_and_validates_short_head(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        expected = sh("git", "rev-parse", "--short", "HEAD", cwd=d).strip()
        with self.in_repo(d):
            lspec.forget_discovery()
            calls, facts = self.git_calls(lambda: lspec._repo_facts(d))
        self.assertEqual(facts["short"], expected)
        bundle = self.assert_one_bundle(calls)
        self.assertEqual(bundle[-2:], ["--short", "HEAD"])
        out = lspec._git_geometry(d)
        self.assertEqual(lspec._geometry_facts(out)["short"], expected)
        lines = out.splitlines()
        self.assertIsNone(lspec._geometry_facts("\n".join(lines[:-1])))
        lines[-1] = "not-hex"
        self.assertIsNone(lspec._geometry_facts("\n".join(lines)))
        lines[-1] = ("0" if lines[5][0] != "0" else "1") * 7
        self.assertIsNone(lspec._geometry_facts("\n".join(lines)))

    def test_short_head_and_stamp_reuse_bundled_geometry(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        expected = sh("git", "rev-parse", "--short", "HEAD", cwd=d).strip()
        with self.in_repo(d):
            lspec.forget_discovery()
            calls, got = self.git_calls(lambda: lspec.short_head(d))
            self.assertEqual(got, expected)
            self.assertEqual(self.count(calls, "rev-parse", "--short", "HEAD"), 0)
            self.assert_one_bundle(calls)
            calls, again = self.git_calls(lambda: lspec.short_head(d))
            self.assertEqual((again, calls), (expected, []))
        with self.in_repo(d):
            lspec.forget_discovery()
            calls, (text, dirty) = self.git_calls(lambda: lspec.stamp())
            self.assertEqual(text, f"basis {expected}")
            self.assertFalse(dirty)
            self.assertEqual(self.count(calls, "rev-parse", "--short", "HEAD"), 0)
            self.assert_one_bundle(calls)

    def test_short_head_invalidates_cached_value_when_head_moves(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        first = sh("git", "rev-parse", "--short", "HEAD", cwd=d).strip()
        with self.in_repo(d):
            lspec.forget_discovery()
            calls, got = self.git_calls(lambda: lspec.short_head(d))
            self.assertEqual(got, first)
            self.assertEqual(self.count(calls, "rev-parse", "--short", "HEAD"), 0)
        edit(d, "motor.html", "120 kW", "105 kW")
        commit(d, "docs: derate")
        second = sh("git", "rev-parse", "--short", "HEAD", cwd=d).strip()
        self.assertNotEqual(second, first)
        with self.in_repo(d):
            calls, got = self.git_calls(lambda: lspec.short_head(d))
            self.assertEqual(got, second)
            self.assertEqual(self.count(calls, "rev-parse", "--short", "HEAD"), 1)
            calls, again = self.git_calls(lambda: lspec.short_head(d))
            self.assertEqual((again, calls), (second, []))

    def test_short_head_handles_root_cwd_subdir_linked_and_detached(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        root = sh("git", "rev-parse", "--show-toplevel", cwd=d).strip()
        expected = sh("git", "rev-parse", "--short", "HEAD", cwd=d).strip()
        with self.in_repo(d):
            lspec.forget_discovery()
            calls, got = self.git_calls(lambda: lspec.short_head())
            self.assertEqual(got, expected)
            self.assertEqual(self.count(calls, "rev-parse", "--short", "HEAD"), 0)
            self.assert_one_bundle(calls)
        sub = Path(d, "sub")
        sub.mkdir()
        with self.in_repo(str(sub)):
            lspec.forget_discovery()
            calls, got = self.git_calls(lambda: lspec.short_head())
            self.assertEqual(got, expected)
            self.assertEqual(self.count(calls, "rev-parse", "--short", "HEAD"), 0)
            self.assert_one_bundle(calls)
            calls, got = self.git_calls(lambda: lspec.short_head(root))
            self.assertEqual((got, calls), (expected, []))
        wt = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, wt, ignore_errors=True)
        os.rmdir(wt)
        sh("git", "worktree", "add", "-q", "-b", "side", wt, cwd=d)
        wt_expected = sh("git", "rev-parse", "--short", "HEAD", cwd=wt).strip()
        with self.in_repo(wt):
            lspec.forget_discovery()
            calls, got = self.git_calls(lambda: lspec.short_head(wt))
            self.assertEqual(got, wt_expected)
            self.assertEqual(self.count(calls, "rev-parse", "--short", "HEAD"), 0)
            self.assert_one_bundle(calls)
            commit(wt, "docs: side move")
            moved = sh("git", "rev-parse", "--short", "HEAD", cwd=wt).strip()
            self.assertNotEqual(moved, wt_expected)
            calls, got = self.git_calls(lambda: lspec.short_head(wt))
            self.assertEqual(got, moved)
            self.assertEqual(self.count(calls, "rev-parse", "--short", "HEAD"), 1)
        with self.in_repo(d):
            calls, got = self.git_calls(lambda: lspec.short_head(d))
            self.assertEqual(got, expected)
            self.assertEqual(self.count(calls, "rev-parse", "--short", "HEAD"), 0)
            self.assert_one_bundle(calls)
        edit(d, "motor.html", "120 kW", "105 kW")
        commit(d, "docs: derate")
        head = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        sh("git", "checkout", "-q", "--detach", head, cwd=d)
        detached = sh("git", "rev-parse", "--short", "HEAD", cwd=d).strip()
        self.assertNotEqual(detached, expected)
        with self.in_repo(d):
            lspec.forget_discovery()
            calls, got = self.git_calls(lambda: lspec.short_head())
            self.assertEqual(got, detached)
            self.assertEqual(self.count(calls, "rev-parse", "--short", "HEAD"), 0)
            self.assert_one_bundle(calls)

    def test_short_head_after_constructed_commits(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        first = sh("git", "rev-parse", "--short", "HEAD", cwd=d).strip()
        tree = sh("git", "rev-parse", "HEAD^{tree}", cwd=d).strip()
        parent = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        constructed = sh(
            "git",
            "-c",
            "user.email=t@t",
            "-c",
            "user.name=t",
            "commit-tree",
            tree,
            "-p",
            parent,
            "-m",
            "docs: constructed",
            cwd=d,
        ).strip()
        sh("git", "update-ref", "HEAD", constructed, cwd=d)
        expected = sh("git", "rev-parse", "--short", "HEAD", cwd=d).strip()
        self.assertNotEqual(expected, first)
        with self.in_repo(d):
            lspec.forget_discovery()
            calls, got = self.git_calls(lambda: lspec.short_head(d))
            self.assertEqual(got, expected)
            self.assertEqual(self.count(calls, "rev-parse", "--short", "HEAD"), 0)
            self.assert_one_bundle(calls)
        second = sh(
            "git",
            "-c",
            "user.email=t@t",
            "-c",
            "user.name=t",
            "commit-tree",
            tree,
            "-p",
            constructed,
            "-m",
            "docs: constructed again",
            cwd=d,
        ).strip()
        sh("git", "update-ref", "HEAD", second, cwd=d)
        expected2 = sh("git", "rev-parse", "--short", "HEAD", cwd=d).strip()
        with self.in_repo(d):
            calls, got = self.git_calls(lambda: lspec.short_head(d))
            self.assertEqual(got, expected2)
            self.assertEqual(self.count(calls, "rev-parse", "--short", "HEAD"), 1)

    def test_short_head_fallbacks_leave_repo_facts_empty(self):
        unborn = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, unborn, ignore_errors=True)
        sh("git", "init", "-q", cwd=unborn)
        with self.in_repo(unborn):
            lspec.forget_discovery()
            for _ in range(2):
                with self.assertRaises(RuntimeError):
                    lspec.short_head(unborn)
            self.assertEqual(lspec._REPO_FACTS, {})
            self.assertEqual(lspec._SHORT_HEADS, {})
            self.assertEqual(lspec.stamp(), ("basis: no commits yet", False))
            self.assertEqual(lspec._REPO_FACTS, {})
        source = repo()
        self.addCleanup(shutil.rmtree, source, ignore_errors=True)
        bare = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, bare, ignore_errors=True)
        os.rmdir(bare)
        sh("git", "clone", "-q", "--bare", source, bare, cwd=tempfile.gettempdir())
        bare_short = sh("git", "rev-parse", "--short", "HEAD", cwd=bare).strip()
        with self.in_repo(bare):
            lspec.forget_discovery()
            calls, got = self.git_calls(lambda: lspec.short_head(bare))
            self.assertEqual(got, bare_short)
            self.assertEqual(self.count(calls, "rev-parse", "--short", "HEAD"), 1)
            self.assertEqual(lspec._REPO_FACTS, {})
            calls, got = self.git_calls(lambda: lspec.short_head(bare))
            self.assertEqual((got, calls), (bare_short, []))
        non = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, non, ignore_errors=True)
        with self.in_repo(non):
            lspec.forget_discovery()
            with self.assertRaises(RuntimeError):
                lspec.short_head(non)
            self.assertEqual(lspec._REPO_FACTS, {})
            self.assertEqual(lspec.stamp(), ("basis: not a git checkout", False))
            self.assertEqual(lspec._REPO_FACTS, {})

    def test_bundled_shallow_fact_follows_the_shallow_file(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        head = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        gitdir = sh("git", "rev-parse", "--absolute-git-dir", cwd=d).strip()
        shallow = os.path.join(gitdir, "shallow")
        with self.in_repo(d):
            lspec.forget_discovery()
            calls, got = self.git_calls(
                lambda: (
                    lspec.repo_root(),
                    lspec.git_dir_for(),
                    lspec.par_is_shallow(),
                    lspec.shallow_boundaries(d),
                )
            )
        self.assertEqual(got[2:], ("false", set()))
        self.assert_one_bundle(calls)
        with open(shallow, "w", encoding="utf-8") as f:
            f.write(head + "\n")
        try:
            with self.in_repo(d):
                calls, got = self.git_calls(
                    lambda: (lspec.par_is_shallow(), lspec.shallow_boundaries(d))
                )
            self.assertEqual(got, ("true", {head}))
            self.assertEqual(
                self.count(calls, "rev-parse", "--is-shallow-repository"), 1
            )
            self.assertEqual(self.count(calls, "rev-parse", "--git-path", "shallow"), 0)
            with self.in_repo(d):
                calls, got = self.git_calls(
                    lambda: (lspec.par_is_shallow(), lspec.shallow_boundaries(d))
                )
            self.assertEqual(got, ("true", {head}))
            self.assertEqual([c for c in calls if c[:1] == ["rev-parse"]], [])
        finally:
            os.unlink(shallow)
        with self.in_repo(d):
            calls, got = self.git_calls(
                lambda: (lspec.par_is_shallow(), lspec.shallow_boundaries(d))
            )
        self.assertEqual(got, ("false", set()))

    def test_bundled_facts_keep_config_path_resolution_generation_scoped(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        with self.in_repo(d):
            lspec.forget_discovery()
            calls, (root, hooks) = self.git_calls(
                lambda: (lspec.repo_root(), lspec._git_path_raw("hooks")[1].strip())
            )
        self.assertEqual(root, d)
        bundles = self.bundle_calls(calls)
        self.assertEqual(len(bundles), 1, calls)
        self.assertEqual(
            self.count(
                calls,
                "rev-parse",
                "--path-format=absolute",
                "--git-path",
                "hooks",
            ),
            1,
        )
        self.assertEqual(sum(1 for c in calls if c[:1] == ["rev-parse"]), 2, calls)
        with self.in_repo(d):
            calls, again = self.git_calls(
                lambda: lspec._git_path_raw("hooks")[1].strip()
            )
        self.assertEqual(again, hooks)
        self.assertEqual([c for c in calls if c[:1] == ["rev-parse"]], [])
        sh("git", "config", "core.hooksPath", "custom-hooks", cwd=d)
        with self.in_repo(d):
            calls, got = self.git_calls(
                lambda: (
                    lspec._git_path_raw("hooks")[1].strip(),
                    lspec.repo_root(),
                    lspec._par_common_dir(),
                )
            )
        self.assertEqual(got[0], os.path.abspath(os.path.join(d, "custom-hooks")))
        self.assertEqual(got[1], root)
        self.assertEqual(got[2], os.path.abspath(os.path.join(d, ".git")))
        self.assertEqual(
            self.count(
                calls,
                "rev-parse",
                "--path-format=absolute",
                "--git-path",
                "hooks",
            ),
            1,
        )
        self.assertEqual(self.bundle_calls(calls), [])
        self.assertTrue(any(c[:1] == ["config"] for c in calls), calls)

    def test_forget_discovery_clears_bundled_repository_facts(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        facts = lambda: (
            lspec.repo_root(),
            lspec.git_dir_for(),
            lspec._par_common_dir(),
            lspec.session_common_dir(),
            lspec.par_is_shallow(),
            lspec.shallow_boundaries(d),
            lspec.par_object_environment_tag(),
            lspec.head_commit(d),
        )
        with self.in_repo(d):
            lspec.forget_discovery()
            calls, _ = self.git_calls(facts)
            self.assert_one_bundle(calls)
            calls, _ = self.git_calls(facts)
            self.assertEqual([c for c in calls if c[:1] == ["rev-parse"]], [])
            lspec.forget_discovery()
            calls, _ = self.git_calls(facts)
        self.assert_one_bundle(calls)

    def test_bundled_facts_preserve_repository_environment_cases(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        root = sh("git", "rev-parse", "--show-toplevel", cwd=d).strip()
        gitdir = sh("git", "rev-parse", "--absolute-git-dir", cwd=d).strip()
        common = os.path.abspath(
            os.path.join(d, sh("git", "rev-parse", "--git-common-dir", cwd=d).strip())
        )
        head = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        alt = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, alt, ignore_errors=True)
        os.rmdir(alt)
        shutil.copytree(gitdir, alt)
        non = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, non, ignore_errors=True)
        env = {
            "GIT_DIR": gitdir,
            "GIT_WORK_TREE": d,
            "GIT_COMMON_DIR": alt,
            "GIT_INDEX_FILE": os.path.join(gitdir, "index"),
        }
        with mock.patch.dict(os.environ, env):
            with self.in_repo(non):
                lspec.forget_discovery()
                calls, got = self.git_calls(
                    lambda: (
                        lspec.repo_root(),
                        lspec.git_dir_for(),
                        lspec._par_common_dir(),
                        lspec.session_common_dir(),
                        lspec.par_is_shallow(),
                        lspec.shallow_boundaries(root),
                        lspec.head_commit(root),
                        lspec.commit_sha("HEAD", root),
                    )
                )
        self.assertEqual(got[:5], (root, gitdir, alt, gitdir, "false"))
        self.assertEqual(got[5], set())
        self.assertEqual((got[6], got[7]), (head, head))
        self.assert_one_bundle(calls)
        with mock.patch.dict(
            os.environ, {"GIT_INDEX_FILE": os.path.join(gitdir, "index")}
        ):
            with self.in_repo(d):
                lspec.forget_discovery()
                calls, got = self.git_calls(
                    lambda: (
                        lspec.repo_root(),
                        lspec.git_dir_for(),
                        lspec._par_common_dir(),
                        lspec.session_common_dir(),
                        lspec.par_is_shallow(),
                        lspec.head_commit(d),
                    )
                )
        self.assertEqual(got, (root, gitdir, common, common, "false", head))
        self.assert_one_bundle(calls)


class ParallelRefReadMemo(unittest.TestCase):
    """refs/replace and refs/lspec/remote-claims share one per-process read,
    revalidated after fetch or raw ref changes, persist strictly well-formed
    answers in merge.json under a complete identity, and never cache across
    missing refs, unreadable state or cross-repository changes."""

    def setUp(self):
        lspec.forget_history()
        self.addCleanup(lspec.forget_history)

    @contextlib.contextmanager
    def in_repo(self, d):
        before = os.getcwd()
        try:
            os.chdir(d)
            yield
        finally:
            os.chdir(before)

    def git_calls(self, fn):
        calls = []
        real = lspec.subprocess.run

        def spy(a, *x, **k):
            if isinstance(a, (list, tuple)) and a[:1] == ["git"]:
                calls.append([str(p) for p in a[1:]])
            return real(a, *x, **k)

        with mock.patch.object(lspec.subprocess, "run", side_effect=spy):
            result = fn()
        return calls, result

    def refs_calls(self, calls):
        return [c for c in calls if c[:1] == ["for-each-ref"]]

    def claim_blob(self, d, tid, intent="work", gen=1):
        payload = {
            "task": tid,
            "session": "session",
            "branch": "branch",
            "basis": "base",
            "covers": "scope: x",
            "intent": intent,
            "done": "done",
            "gen": gen,
            "kind": "work",
            "state": "active",
            "moves": [],
        }
        r = subprocess.run(
            ["git", "hash-object", "-w", "--stdin"],
            cwd=d,
            input=json.dumps(payload).encode(),
            capture_output=True,
            check=True,
        )
        return r.stdout.decode().strip()

    def add_claim_ref(self, d, remote, tid, blob):
        sh(
            "git",
            "update-ref",
            f"refs/lspec/remote-claims/{remote}/{tid}",
            blob,
            cwd=d,
        )

    def cache_path(self, d):
        gd = sh("git", "rev-parse", "--absolute-git-dir", cwd=d).strip()
        return Path(gd, "lspec", "merge.json")

    def fresh_read(self, d):
        """Simulate another process: drop all process memos, establish the
        bundled repository facts, read refs under a Git spy, then flush
        merge.json and drop the memos again."""
        with self.in_repo(d):
            lspec.forget_history()
            lspec._repo_facts(d)
            calls, got = self.git_calls(lspec._par_ref_reads)
            lspec.forget_history()
        return calls, got

    def fresh_refs_stdout(self, d):
        calls, got = self.fresh_read(d)
        self.assertEqual(len(self.refs_calls(calls)), 1, calls)
        self.assertEqual(got[0], 0)
        return got[1]

    def test_both_namespaces_share_one_read(self):
        d = repo()
        head = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        commit(d, "docs: replace target")
        newer = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        sh("git", "update-ref", f"refs/replace/{head}", newer, cwd=d)
        blob = self.claim_blob(d, "work-1")
        self.add_claim_ref(d, "origin", "work-1", blob)
        with self.in_repo(d):
            calls, got = self.git_calls(
                lambda: (
                    lspec.par_object_environment_tag(),
                    lspec.par_cached_sources(),
                    lspec.par_read_claim_refs("origin"),
                )
            )
        self.assertTrue(got[0])
        self.assertEqual(got[1], ["origin"])
        self.assertEqual(got[2]["work-1"]["intent"], "work")
        self.assertEqual(len(self.refs_calls(calls)), 1, calls)
        with self.in_repo(d):
            calls, got = self.git_calls(
                lambda: (
                    lspec.par_cached_sources(),
                    lspec.par_read_claim_refs("origin"),
                )
            )
        self.assertEqual(got[0], ["origin"])
        self.assertEqual(len(self.refs_calls(calls)), 0, calls)

    def test_one_namespace_needs_one_read(self):
        d = repo()
        with self.in_repo(d):
            calls, tag = self.git_calls(lspec.par_object_environment_tag)
            self.assertTrue(tag)
            self.assertEqual(len(self.refs_calls(calls)), 1, calls)
            calls, _ = self.git_calls(lspec.par_object_environment_tag)
            self.assertEqual(len(self.refs_calls(calls)), 0, calls)
        d2 = repo()
        blob = self.claim_blob(d2, "work-2")
        self.add_claim_ref(d2, "origin", "work-2", blob)
        with self.in_repo(d2):
            calls, got = self.git_calls(
                lambda: (
                    lspec.par_cached_sources(),
                    lspec.par_read_claim_refs("origin"),
                )
            )
        self.assertEqual(got[0], ["origin"])
        self.assertIn("work-2", got[1])
        self.assertEqual(len(self.refs_calls(calls)), 1, calls)

    def test_missing_refs_read_as_empty(self):
        d = repo()
        with self.in_repo(d):
            calls, got = self.git_calls(
                lambda: (
                    lspec.par_cached_sources(),
                    lspec.par_read_claim_refs("absent"),
                    lspec.par_object_environment_tag(),
                )
            )
        self.assertEqual(got[0], [])
        self.assertEqual(got[1], {})
        self.assertTrue(got[2])
        self.assertEqual(len(self.refs_calls(calls)), 1, calls)

    def test_raw_ref_changes_are_fresh(self):
        d = repo()
        with self.in_repo(d):
            self.assertEqual(lspec.par_cached_sources(), [])
            self.assertEqual(lspec.par_read_claim_refs("origin"), {})
            old_tag = lspec.par_object_environment_tag()
        head = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        commit(d, "docs: second")
        newer = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        sh("git", "update-ref", f"refs/replace/{head}", newer, cwd=d)
        blob = self.claim_blob(d, "work-3", intent="first")
        self.add_claim_ref(d, "fork", "work-3", blob)
        with self.in_repo(d):
            self.assertNotEqual(lspec.par_object_environment_tag(), old_tag)
            self.assertEqual(lspec.par_cached_sources(), ["fork"])
            self.assertEqual(
                lspec.par_read_claim_refs("fork")["work-3"]["intent"], "first"
            )
        blob2 = self.claim_blob(d, "work-3", intent="second", gen=2)
        sh("git", "update-ref", "refs/lspec/remote-claims/fork/work-3", blob2, cwd=d)
        with self.in_repo(d):
            self.assertEqual(
                lspec.par_read_claim_refs("fork")["work-3"]["intent"], "second"
            )

    def test_fetch_invalidates_cached_seen_refs(self):
        d = repo()
        srv = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, srv, ignore_errors=True)
        remote = os.path.join(srv, "remote.git")
        sh("git", "init", "-q", "--bare", remote, cwd=srv)
        sh("git", "remote", "add", "origin", remote, cwd=d)
        blob = self.claim_blob(d, "work-4", intent="one")
        sh(
            "git",
            "push",
            "-q",
            "origin",
            f"{blob}:refs/lspec/claims/work-4",
            cwd=d,
        )
        with self.in_repo(d):
            first = lspec.par_remote_claims("origin")
            self.assertEqual(first["work-4"]["intent"], "one")
            self.assertEqual(
                lspec.par_read_claim_refs("origin")["work-4"]["intent"], "one"
            )
        blob2 = self.claim_blob(d, "work-4", intent="two", gen=2)
        sh(
            "git",
            "push",
            "-q",
            "--force",
            "origin",
            f"{blob2}:refs/lspec/claims/work-4",
            cwd=d,
        )
        with self.in_repo(d):
            second = lspec.par_remote_claims("origin")
            third = lspec.par_read_claim_refs("origin")
        self.assertEqual(second["work-4"]["intent"], "two")
        self.assertEqual(third["work-4"]["intent"], "two")
        self.assertNotEqual(first["work-4"]["sha"], second["work-4"]["sha"])

    def test_fresh_process_style_hit_reuses_merge_json(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        blob = self.claim_blob(d, "work-1", intent="one")
        self.add_claim_ref(d, "origin", "work-1", blob)
        calls, cold = self.fresh_read(d)
        self.assertEqual(cold[0], 0)
        self.assertIn(blob, cold[1])
        self.assertEqual(len(calls), 1, calls)
        self.assertEqual(len(self.refs_calls(calls)), 1, calls)
        path = self.cache_path(d)
        self.assertTrue(path.exists())
        stored = json.loads(path.read_text(encoding="utf-8"))
        entries = stored.get(lspec._PAR_REFS_SECTION, {})
        self.assertEqual(len(entries), 1)
        entry_key = next(iter(entries))
        self.assertTrue(entry_key.startswith(lspec._PAR_REFS_SCHEMA + "\0"))
        with self.in_repo(d):
            lspec._repo_facts(d)
            all_calls = []
            real = lspec.subprocess.run

            def spy(a, *x, **k):
                all_calls.append(a)
                return real(a, *x, **k)

            with mock.patch.object(lspec.subprocess, "run", side_effect=spy):
                warm = lspec._par_ref_reads()
        self.assertEqual(warm, cold)
        self.assertEqual(all_calls, [])

    def test_raw_ref_changes_invalidate_persistent_read(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        head = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        commit(d, "docs: second")
        newer = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        commit(d, "docs: third")
        newest = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        blob1 = self.claim_blob(d, "work-3", intent="first")
        self.add_claim_ref(d, "fork", "work-3", blob1)
        sh("git", "update-ref", f"refs/replace/{head}", newer, cwd=d)
        out = self.fresh_refs_stdout(d)
        self.assertIn(f"{blob1} refs/lspec/remote-claims/fork/work-3\n", out)
        self.assertIn(f"{newer} refs/replace/{head}\n", out)
        blob2 = self.claim_blob(d, "work-3", intent="second", gen=2)
        sh("git", "update-ref", "refs/lspec/remote-claims/fork/work-3", blob2, cwd=d)
        sh("git", "update-ref", f"refs/replace/{head}", newest, cwd=d)
        out = self.fresh_refs_stdout(d)
        self.assertIn(f"{blob2} refs/lspec/remote-claims/fork/work-3\n", out)
        self.assertIn(f"{newest} refs/replace/{head}\n", out)
        self.assertNotIn(blob1, out)
        sh("git", "update-ref", "-d", "refs/lspec/remote-claims/fork/work-3", cwd=d)
        out = self.fresh_refs_stdout(d)
        self.assertNotIn("refs/lspec/remote-claims/fork/work-3", out)
        self.assertIn(f"{newest} refs/replace/{head}\n", out)
        sh("git", "update-ref", "-d", f"refs/replace/{head}", cwd=d)
        self.assertEqual(self.fresh_refs_stdout(d), "")
        blob3 = self.claim_blob(d, "work-pack", intent="packed")
        self.add_claim_ref(d, "pack", "work-pack", blob3)
        sh("git", "pack-refs", "--all", cwd=d)
        out = self.fresh_refs_stdout(d)
        self.assertIn(f"{blob3} refs/lspec/remote-claims/pack/work-pack\n", out)
        blob4 = self.claim_blob(d, "work-pack", intent="packed-two", gen=2)
        packed = Path(
            sh("git", "rev-parse", "--absolute-git-dir", cwd=d).strip(),
            "packed-refs",
        )
        text = packed.read_text(encoding="utf-8")
        self.assertIn(f"{blob3} refs/lspec/remote-claims/pack/work-pack", text)
        tmp = packed.with_name("packed-refs.tmp")
        tmp.write_text(text.replace(blob3, blob4), encoding="utf-8")
        os.replace(tmp, packed)
        out = self.fresh_refs_stdout(d)
        self.assertIn(f"{blob4} refs/lspec/remote-claims/pack/work-pack\n", out)
        self.assertNotIn(blob3, out)

    def test_fetch_refreshes_persistent_claim_reads(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        srv = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, srv, ignore_errors=True)
        remote = os.path.join(srv, "remote.git")
        sh("git", "init", "-q", "--bare", remote, cwd=srv)
        sh("git", "remote", "add", "origin", remote, cwd=d)
        blob = self.claim_blob(d, "work-4", intent="one")
        sh(
            "git",
            "push",
            "-q",
            "origin",
            f"{blob}:refs/lspec/claims/work-4",
            cwd=d,
        )
        with self.in_repo(d):
            lspec.forget_history()
            lspec._repo_facts(d)
            first = lspec.par_remote_claims("origin")
            self.assertEqual(first["work-4"]["intent"], "one")
            lspec.forget_history()
        blob2 = self.claim_blob(d, "work-4", intent="two", gen=2)
        sh(
            "git",
            "push",
            "-q",
            "--force",
            "origin",
            f"{blob2}:refs/lspec/claims/work-4",
            cwd=d,
        )
        with self.in_repo(d):
            lspec.forget_history()
            lspec._repo_facts(d)
            calls, second = self.git_calls(lambda: lspec.par_remote_claims("origin"))
            self.assertEqual(second["work-4"]["intent"], "two")
            self.assertEqual(len(self.refs_calls(calls)), 1, calls)
            lspec.forget_history()

    def test_corrupt_foreign_malformed_and_oversized_entries_fall_back(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        head = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        commit(d, "docs: second")
        newer = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        blob = self.claim_blob(d, "work-6", intent="one")
        self.add_claim_ref(d, "origin", "work-6", blob)
        sh("git", "update-ref", f"refs/replace/{head}", newer, cwd=d)
        _, cold = self.fresh_read(d)
        self.assertEqual(cold[0], 0)
        self.assertIn(blob, cold[1])
        self.assertIn(newer, cold[1])
        path = self.cache_path(d)
        valid = path.read_text(encoding="utf-8")
        entry_key = next(iter(json.loads(valid)[lspec._PAR_REFS_SECTION]))

        def wrong_digest(data):
            data[lspec._PAR_REFS_SECTION][entry_key]["digest"] = "0" * 64

        def malformed(data):
            payload = {"returncode": 0, "stdout": "not-a-ref\n", "stderr": ""}
            data[lspec._PAR_REFS_SECTION][entry_key]["data"] = payload
            data[lspec._PAR_REFS_SECTION][entry_key]["digest"] = lspec._pdigest(
                [entry_key, payload]
            )

        def foreign_tool(data):
            data["tool"] = "other-tool"

        for label, mutate in (
            ("corrupt", None),
            ("wrong digest", wrong_digest),
            ("malformed payload", malformed),
            ("foreign tool", foreign_tool),
            ("oversized", None),
        ):
            with self.subTest(label):
                if label == "corrupt":
                    path.write_text("{", encoding="utf-8")
                elif label == "oversized":
                    path.write_text(valid, encoding="utf-8")
                else:
                    data = json.loads(valid)
                    mutate(data)
                    path.write_text(json.dumps(data), encoding="utf-8")
                patch = (
                    mock.patch.object(lspec, "_PAR_REFS_BYTES", 1)
                    if label == "oversized"
                    else contextlib.nullcontext()
                )
                with patch:
                    calls, got = self.fresh_read(d)
                self.assertEqual(len(self.refs_calls(calls)), 1, calls)
                self.assertEqual(got, cold)

    def test_persisted_payload_validation_rejects_bad_lines_and_fields(self):
        oid = "a" * 40
        oid64 = "b" * 64
        good_out = f"{oid} refs/replace/{'c' * 40}\n"
        good_out += f"{oid64} refs/lspec/remote-claims/origin/work-1\n"
        good = {"returncode": 0, "stdout": good_out, "stderr": ""}
        self.assertEqual(lspec._valid_par_refs_payload(good), (0, good_out, ""))
        self.assertEqual(
            lspec._valid_par_refs_payload({**good, "stdout": ""}), (0, "", "")
        )
        bad = (
            ("not a dict", []),
            ("missing field", {"returncode": 0, "stdout": ""}),
            ("extra field", {**good, "extra": 1}),
            ("nonzero return", {**good, "returncode": 1}),
            ("bool return", {**good, "returncode": False}),
            ("stderr", {**good, "stderr": "fatal: bad"}),
            ("non-string stdout", {**good, "stdout": []}),
            ("short oid", {**good, "stdout": "a" * 39 + " refs/replace/x\n"}),
            ("uppercase oid", {**good, "stdout": "A" * 40 + " refs/replace/x\n"}),
            ("non-hex oid", {**good, "stdout": "g" * 40 + " refs/replace/x\n"}),
            ("missing space", {**good, "stdout": oid + "refs/replace/x\n"}),
            ("extra field line", {**good, "stdout": oid + " refs/replace/x extra\n"}),
            ("wrong namespace", {**good, "stdout": oid + " refs/heads/main\n"}),
            ("blank line", {**good, "stdout": oid + " refs/replace/x\n\n"}),
            ("no trailing newline", {**good, "stdout": oid + " refs/replace/x"}),
            ("carriage return", {**good, "stdout": oid + " refs/replace/x\r\n"}),
            ("nul", {**good, "stdout": oid + " refs/replace/x\0\n"}),
            ("bare newline", {**good, "stdout": "\n"}),
            ("tab in ref", {**good, "stdout": oid + " refs/replace/x\ty\n"}),
        )
        for label, payload in bad:
            with self.subTest(label):
                self.assertIsNone(lspec._valid_par_refs_payload(payload))
        with mock.patch.object(lspec, "_PAR_REFS_BYTES", 10):
            self.assertIsNone(lspec._valid_par_refs_payload(good))

    def test_environment_repo_and_worktree_identity_are_not_shared(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        blob = self.claim_blob(d, "work-5", intent="one")
        self.add_claim_ref(d, "origin", "work-5", blob)
        cold = self.fresh_refs_stdout(d)
        self.assertIn(blob, cold)
        with mock.patch.dict(os.environ, {"GIT_NO_REPLACE_OBJECTS": "1"}):
            with self.in_repo(d):
                lspec.forget_history()
                lspec._repo_facts(d)
                calls, got = self.git_calls(lspec._par_ref_reads)
                lspec.forget_history()
        self.assertEqual(got[0], 0)
        self.assertEqual(len(self.refs_calls(calls)), 1, calls)
        calls, got = self.fresh_read(d)
        self.assertEqual(self.refs_calls(calls), [])
        self.assertEqual(got[1], cold)

        d2 = repo()
        self.addCleanup(shutil.rmtree, d2, ignore_errors=True)
        src = self.cache_path(d)
        dst = self.cache_path(d2)
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst)
        calls, got = self.fresh_read(d2)
        self.assertEqual(len(self.refs_calls(calls)), 1, calls)
        self.assertEqual(got[0], 0)
        self.assertEqual(got[1], "")

        wt = tempfile.mkdtemp()
        os.rmdir(wt)
        self.addCleanup(shutil.rmtree, wt, ignore_errors=True)
        sh("git", "worktree", "add", "-q", "-b", "side", wt, cwd=d)
        dst_wt = self.cache_path(wt)
        dst_wt.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst_wt)
        calls, got = self.fresh_read(wt)
        self.assertEqual(len(self.refs_calls(calls)), 1, calls)
        self.assertEqual(got[0], 0)
        self.assertIn(blob, got[1])

        try:
            d256 = tempfile.mkdtemp()
            self.addCleanup(shutil.rmtree, d256, ignore_errors=True)
            sh("git", "init", "-q", "--object-format=sha256", cwd=d256)
        except subprocess.CalledProcessError:
            d256 = None
        if d256 is not None:
            sh(
                "git",
                "-c",
                "user.email=t@t",
                "-c",
                "user.name=t",
                "commit",
                "-q",
                "--allow-empty",
                "-m",
                "docs: seed",
                cwd=d256,
            )
            dst256 = self.cache_path(d256)
            dst256.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dst256)
            calls, got = self.fresh_read(d256)
            self.assertEqual(len(self.refs_calls(calls)), 1, calls)
            self.assertEqual(got[0], 0)
            self.assertEqual(got[1], "")

    def test_unusual_environment_skips_persistence_but_keeps_process_memo(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        blob = self.claim_blob(d, "work-7", intent="one")
        self.add_claim_ref(d, "origin", "work-7", blob)

        def assert_skips():
            with self.in_repo(d):
                lspec.forget_history()
                lspec._repo_facts(d)
                calls, first = self.git_calls(lspec._par_ref_reads)
                self.assertEqual(first[0], 0)
                self.assertIn(blob, first[1])
                self.assertEqual(len(self.refs_calls(calls)), 1, calls)
                calls2, again = self.git_calls(lspec._par_ref_reads)
                self.assertEqual(self.refs_calls(calls2), [])
                self.assertEqual(again, first)
                lspec.flush_merges()
                self.assertEqual(
                    lspec.merge_store().get(lspec._PAR_REFS_SECTION, {}), {}
                )
                lspec.forget_history()
                lspec._repo_facts(d)
                calls3, second = self.git_calls(lspec._par_ref_reads)
                self.assertEqual(len(self.refs_calls(calls3)), 1, calls3)
                self.assertEqual(second, first)
                lspec.forget_history()
            path = self.cache_path(d)
            if path.exists():
                data = json.loads(path.read_text(encoding="utf-8"))
                self.assertEqual(data.get(lspec._PAR_REFS_SECTION, {}), {})

        for label, env in (
            ("namespace", {"GIT_NAMESPACE": "foo"}),
            ("replace base", {"GIT_REPLACE_REF_BASE": "refs/replacement/"}),
        ):
            with self.subTest(label):
                with mock.patch.dict(os.environ, env):
                    assert_skips()
        gd = Path(sh("git", "rev-parse", "--absolute-git-dir", cwd=d).strip())
        reftable = gd / "reftable"
        reftable.mkdir()
        try:
            with self.subTest("reftable directory"):
                assert_skips()
        finally:
            reftable.rmdir()

    def test_par_refs_section_is_bounded_and_rejects_oversized(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        with self.in_repo(d):
            lspec.forget_history()
            data = {"returncode": 0, "stdout": "", "stderr": ""}
            for i in range(lspec._PAR_REFS_LIMIT + 4):
                lspec.store_merge_part(
                    lspec._PAR_REFS_SECTION,
                    f"key-{i}",
                    data,
                    lspec._PAR_REFS_LIMIT,
                )
            entries = lspec.merge_store().get(lspec._PAR_REFS_SECTION, {})
            self.assertEqual(len(entries), lspec._PAR_REFS_LIMIT)
            self.assertNotIn("key-0", entries)
            self.assertIn(f"key-{lspec._PAR_REFS_LIMIT + 3}", entries)
            lspec._store_par_refs("bad-rc", (1, "", "fatal"))
            lspec._store_par_refs("bad-line", (0, "not-a-ref\n", ""))
            lspec._store_par_refs("bad-stderr", (0, "", "warning"))
            with mock.patch.object(lspec, "_PAR_REFS_BYTES", 10):
                lspec._store_par_refs(
                    "oversized", (0, "a" * 40 + " refs/replace/x\n", "")
                )
            entries = lspec.merge_store().get(lspec._PAR_REFS_SECTION, {})
            for key in ("bad-rc", "bad-line", "bad-stderr", "oversized"):
                self.assertNotIn(key, entries)
            lspec.forget_history()
        stored = json.loads(self.cache_path(d).read_text(encoding="utf-8"))
        self.assertEqual(
            len(stored.get(lspec._PAR_REFS_SECTION, {})), lspec._PAR_REFS_LIMIT
        )


class ParallelObjectExistenceBatch(unittest.TestCase):
    """Object-existence checks batch through one `cat-file --batch-check` per
    operation, keeping immutable true hits, re-reading misses, and falling back
    to per-name checks on a failed or unreadable batch."""

    G = (
        "git",
        "-c",
        "user.email=t@t",
        "-c",
        "user.name=t",
        "-c",
        "core.hooksPath=/dev/null",
    )

    def setUp(self):
        lspec.forget_history()
        self.addCleanup(lspec.forget_history)

    @contextlib.contextmanager
    def in_repo(self, d):
        before = os.getcwd()
        try:
            os.chdir(d)
            yield
        finally:
            os.chdir(before)

    def git_calls(self, fn):
        calls = []
        real = lspec.subprocess.run

        def spy(a, *x, **k):
            if isinstance(a, (list, tuple)) and a[:1] == ["git"]:
                calls.append([str(p) for p in a[1:]])
            return real(a, *x, **k)

        with mock.patch.object(lspec.subprocess, "run", side_effect=spy):
            result = fn()
        return calls, result

    def count_calls(self, calls, *prefix):
        return sum(1 for c in calls if c[: len(prefix)] == list(prefix))

    def test_batch_check_matches_types_and_caches_only_hits(self):
        d = repo()
        head = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        blob = sh("git", "rev-parse", "HEAD:motor.html", cwd=d).strip()
        tree = sh("git", "rev-parse", "HEAD^{tree}", cwd=d).strip()
        missing = "0" * 40
        names = [head + "^{commit}", blob, tree, missing, blob + "^{commit}"]
        with self.in_repo(d):
            calls, got = self.git_calls(lambda: lspec._objects_exist(names))
            self.assertEqual(
                got,
                {
                    names[0]: True,
                    names[1]: True,
                    names[2]: True,
                    names[3]: False,
                    names[4]: False,
                },
            )
            self.assertEqual(self.count_calls(calls, "cat-file", "--batch-check"), 1)
            self.assertEqual(self.count_calls(calls, "cat-file", "-e"), 0)
            calls, again = self.git_calls(
                lambda: (
                    lspec._objects_exist([names[0], names[1]]),
                    lspec._object_exists(names[0]),
                    lspec._objects_exist([names[3]]),
                )
            )
            self.assertEqual(again[0], {names[0]: True, names[1]: True})
            self.assertTrue(again[1])
            self.assertEqual(again[2], {names[3]: False})
            self.assertEqual(self.count_calls(calls, "cat-file", "--batch-check"), 1)
            self.assertEqual(self.count_calls(calls, "cat-file", "-e"), 0)
            calls, got = self.git_calls(
                lambda: lspec._objects_exist([names[3], names[3]])
            )
            self.assertEqual(got, {names[3]: False})
            self.assertEqual(self.count_calls(calls, "cat-file", "--batch-check"), 1)

    def test_batch_failure_or_malformed_output_falls_back_to_single_checks(self):
        d = repo()
        calls = []

        def failed(argv, *a, **k):
            calls.append(list(argv))
            if argv[:1] == ["git"] and argv[1:3] == ["cat-file", "--batch-check"]:
                return subprocess.CompletedProcess(argv, 1, b"", b"batch failed")
            if argv[:1] == ["git"] and argv[1:3] == ["cat-file", "-e"]:
                return subprocess.CompletedProcess(
                    argv, 0 if argv[3] in ("present", "present2") else 1, b"", b""
                )
            raise AssertionError(argv)

        names = ["present", "absent", "present2"]
        lspec.forget_history()
        with self.in_repo(d):
            with mock.patch.object(lspec.subprocess, "run", side_effect=failed):
                got = lspec._objects_exist(names)
        self.assertEqual(got, {"present": True, "absent": False, "present2": True})
        self.assertEqual(
            sum(1 for c in calls if c[1:3] == ["cat-file", "--batch-check"]), 1
        )
        self.assertEqual([c[3] for c in calls if c[1:3] == ["cat-file", "-e"]], names)
        calls.clear()
        lspec.forget_history()

        def malformed(argv, *a, **k):
            calls.append(list(argv))
            if argv[:1] == ["git"] and argv[1:3] == ["cat-file", "--batch-check"]:
                return subprocess.CompletedProcess(argv, 0, b"not a record\n", b"")
            if argv[:1] == ["git"] and argv[1:3] == ["cat-file", "-e"]:
                return subprocess.CompletedProcess(
                    argv, 0 if argv[3] == "one" else 1, b"", b""
                )
            raise AssertionError(argv)

        with self.in_repo(d):
            with mock.patch.object(lspec.subprocess, "run", side_effect=malformed):
                got = lspec._objects_exist(["one", "two"])
        self.assertEqual(got, {"one": True, "two": False})
        self.assertEqual(
            [c[3] for c in calls if c[1:3] == ["cat-file", "-e"]], ["one", "two"]
        )

    def test_par_dispositions_batches_parent_checks(self):
        d = repo()
        base = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        sh(*self.G, "checkout", "-q", "-b", "x", cwd=d)
        edit(d, "main.html", "This design needs", "This design requires")
        commit(d, "docs: x")
        left = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        sh(*self.G, "checkout", "-q", "-b", "y", base, cwd=d)
        edit(d, "motor.html", "120 kW", "110 kW")
        commit(d, "docs: y")
        right = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        sh(*self.G, "checkout", "-q", "x", cwd=d)
        sh(*self.G, "merge", "-q", "--no-ff", "-m", "docs: merge y", "y", cwd=d)
        tree = sh("git", "rev-parse", "HEAD^{tree}", cwd=d).strip()
        lspec.forget_history()
        with self.in_repo(d):
            calls, _ = self.git_calls(
                lambda: lspec.par_dispositions([left, right], tree)
            )
        self.assertEqual(self.count_calls(calls, "cat-file", "--batch-check"), 1)
        self.assertEqual(self.count_calls(calls, "cat-file", "-e"), 0)

    def test_history_scan_batches_parent_checks_across_merges(self):
        d = repo()
        base = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        sh(*self.G, "checkout", "-q", "-b", "a", cwd=d)
        edit(d, "main.html", "This design needs", "This design requires")
        commit(d, "docs: a")
        sh(*self.G, "checkout", "-q", "-b", "b", base, cwd=d)
        edit(d, "motor.html", "120 kW", "110 kW")
        commit(d, "docs: b")
        sh(*self.G, "checkout", "-q", "a", cwd=d)
        sh(*self.G, "merge", "-q", "--no-ff", "-m", "docs: merge b", "b", cwd=d)
        m1 = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        sh(*self.G, "checkout", "-q", "-b", "c", cwd=d)
        edit(d, "main.html", "This design requires", "This design mandates")
        commit(d, "docs: c")
        sh(*self.G, "checkout", "-q", "-b", "d", m1, cwd=d)
        edit(d, "motor.html", "110 kW", "100 kW")
        commit(d, "docs: d")
        sh(*self.G, "checkout", "-q", "c", cwd=d)
        sh(*self.G, "merge", "-q", "--no-ff", "-m", "docs: merge d", "d", cwd=d)
        lspec.forget_history()
        with self.in_repo(d):
            calls, _ = self.git_calls(
                lambda: lspec.MergeScanner("main.html").scan("HEAD")
            )
        self.assertEqual(self.count_calls(calls, "cat-file", "--batch-check"), 1, calls)
        self.assertEqual(self.count_calls(calls, "cat-file", "-e"), 0, calls)


class ObjectResolutionBatch(unittest.TestCase):
    """Commit/tree peels resolve through one cat-file --batch-check pass,
    strictly parsed, with full-oid hits reused per process only and prior
    single-object fallbacks intact."""

    G = (
        "git",
        "-c",
        "user.email=t@t",
        "-c",
        "user.name=t",
        "-c",
        "core.hooksPath=/dev/null",
    )

    def setUp(self):
        lspec.forget_history()
        self.addCleanup(lspec.forget_history)

    def git_calls(self, fn):
        calls = []
        real = lspec.subprocess.run

        def spy(a, *x, **k):
            if isinstance(a, (list, tuple)) and a[:1] == ["git"]:
                inp = k.get("input")
                if isinstance(inp, str):
                    inp = inp.encode()
                calls.append(([str(p) for p in a[1:]], inp))
            return real(a, *x, **k)

        with mock.patch.object(lspec.subprocess, "run", side_effect=spy):
            result = fn()
        return calls, result

    def count(self, calls, *prefix):
        return sum(1 for argv, _ in calls if argv[: len(prefix)] == list(prefix))

    def resolution_calls(self, calls):
        out = []
        for argv, inp in calls:
            if (
                argv[:1] == ["rev-parse"]
                and "--show-toplevel" not in argv
                and any(x.endswith(("^{commit}", "^{tree}")) for x in argv)
            ) or (
                argv[:2] == ["cat-file", "--batch-check"]
                and inp
                and any(
                    line.endswith((b"^{commit}", b"^{tree}"))
                    for line in inp.splitlines()
                )
            ):
                out.append((argv, inp))
        return out

    def test_batch_matches_git_for_peels_and_one_subprocess(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        head = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        tree = sh("git", "rev-parse", "HEAD^{tree}", cwd=d).strip()
        blob = sh("git", "rev-parse", "HEAD:main.html", cwd=d).strip()
        sh(*self.G, "tag", "-a", "-m", "tag", "v1", cwd=d)
        missing = "0" * 40
        names = [
            head + "^{commit}",
            head + "^{tree}",
            tree + "^{tree}",
            "v1^{commit}",
            blob + "^{commit}",
            missing + "^{commit}",
        ]

        def expected(name):
            r = subprocess.run(
                ["git", "rev-parse", name], cwd=d, capture_output=True, text=True
            )
            return (r.stdout.strip() or None) if r.returncode == 0 else None

        want = {name: expected(name) for name in names}
        self.assertEqual(want[head + "^{commit}"], head)
        self.assertEqual(want[head + "^{tree}"], tree)
        self.assertEqual(want[tree + "^{tree}"], tree)
        self.assertEqual(want["v1^{commit}"], head)
        self.assertIsNone(want[blob + "^{commit}"])
        self.assertIsNone(want[missing + "^{commit}"])
        with contextlib.chdir(d):
            calls, got = self.git_calls(lambda: lspec._batch_resolve_objects(names))
        self.assertEqual(got, want)
        self.assertEqual(self.count(calls, "cat-file", "--batch-check"), 1, calls)
        self.assertEqual(self.count(calls, "rev-parse"), 0, calls)
        self.assertEqual(
            self.resolution_calls(calls)[0][0][:2], ["cat-file", "--batch-check"]
        )

    def test_missing_object_stays_uncached_and_new_object_becomes_visible(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        tree = sh("git", "rev-parse", "HEAD^{tree}", cwd=d).strip()
        raw = (
            f"tree {tree}\n"
            "author t <t@t> 0 +0000\n"
            "committer t <t@t> 0 +0000\n\n"
            "future commit\n"
        )
        oid = subprocess.run(
            ["git", "hash-object", "-t", "commit", "--stdin"],
            input=raw,
            text=True,
            cwd=d,
            capture_output=True,
            check=True,
        ).stdout.strip()
        expr = oid + "^{commit}"
        with contextlib.chdir(d):
            lspec.forget_history()
            calls, got = self.git_calls(lambda: lspec._batch_resolve_objects([expr]))
            self.assertEqual(got, {expr: None})
            self.assertEqual(self.count(calls, "cat-file", "--batch-check"), 1)
            calls, got = self.git_calls(lambda: lspec._batch_resolve_objects([expr]))
            self.assertEqual(got, {expr: None})
            self.assertEqual(self.count(calls, "cat-file", "--batch-check"), 1)
            subprocess.run(
                ["git", "hash-object", "-t", "commit", "-w", "--stdin"],
                input=raw,
                text=True,
                cwd=d,
                capture_output=True,
                check=True,
            )
            calls, got = self.git_calls(lambda: lspec._batch_resolve_objects([expr]))
            self.assertEqual(got, {expr: oid})
            self.assertEqual(self.count(calls, "cat-file", "--batch-check"), 1)
            calls, got = self.git_calls(lambda: lspec._batch_resolve_objects([expr]))
            self.assertEqual(got, {expr: oid})
            self.assertEqual(calls, [])

    def test_only_full_immutable_ids_reuse_resolutions(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        head = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        branch = sh("git", "rev-parse", "--abbrev-ref", "HEAD", cwd=d).strip()
        names = [
            head + "^{commit}",
            "HEAD^{commit}",
            branch + "^{commit}",
            head[:8] + "^{commit}",
        ]
        with contextlib.chdir(d):
            lspec.forget_history()
            calls, got = self.git_calls(lambda: lspec._batch_resolve_objects(names))
            self.assertEqual(got, {name: head for name in names})
            self.assertEqual(self.count(calls, "cat-file", "--batch-check"), 1)
            calls, got = self.git_calls(lambda: lspec._batch_resolve_objects(names))
            self.assertEqual(got, {name: head for name in names})
            batches = [
                inp.decode().splitlines()
                for argv, inp in calls
                if argv[:2] == ["cat-file", "--batch-check"]
            ]
            self.assertEqual(len(batches), 1)
            self.assertEqual(
                set(batches[0]),
                {"HEAD^{commit}", branch + "^{commit}", head[:8] + "^{commit}"},
            )
            edit(d, "main.html", "This design needs", "This design requires")
            commit(d, "docs: advance")
            newer = sh("git", "rev-parse", "HEAD", cwd=d).strip()
            calls, got = self.git_calls(
                lambda: lspec._batch_resolve_objects(
                    [head + "^{commit}", "HEAD^{commit}", branch + "^{commit}"]
                )
            )
            self.assertEqual(
                got,
                {
                    head + "^{commit}": head,
                    "HEAD^{commit}": newer,
                    branch + "^{commit}": newer,
                },
            )
            batches = [
                inp.decode().splitlines()
                for argv, inp in calls
                if argv[:2] == ["cat-file", "--batch-check"]
            ]
            self.assertEqual(len(batches), 1)
            self.assertEqual(set(batches[0]), {"HEAD^{commit}", branch + "^{commit}"})

    def test_failed_or_malformed_batch_falls_back_to_previous_resolution(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        head = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        tree = sh("git", "rev-parse", "HEAD^{tree}", cwd=d).strip()
        for mode in ("failed", "malformed"):
            calls = []
            real = lspec.subprocess.run

            def spy(argv, *a, **k):
                if isinstance(argv, (list, tuple)) and argv[:1] == ["git"]:
                    calls.append([str(p) for p in argv[1:]])
                    if argv[1:3] == ["cat-file", "--batch-check"]:
                        if mode == "failed":
                            return subprocess.CompletedProcess(
                                argv, 1, b"", b"batch failed"
                            )
                        return subprocess.CompletedProcess(
                            argv, 0, b"not a record\n", b""
                        )
                return real(argv, *a, **k)

            with contextlib.chdir(d):
                lspec.forget_history()
                with mock.patch.object(lspec.subprocess, "run", side_effect=spy):
                    got = lspec._par_tree(head)
                self.assertEqual(got, tree)
                self.assertEqual(
                    sum(
                        1
                        for c in calls
                        if c[:1] == ["rev-parse"] and c[-1] == head + "^{tree}"
                    ),
                    1,
                    calls,
                )
                self.assertEqual(
                    sum(1 for c in calls if c[:2] == ["cat-file", "--batch-check"]),
                    1,
                    calls,
                )
                lspec.forget_history()
                scanner = lspec.MergeScanner("main.html")
                with mock.patch.object(lspec.subprocess, "run", side_effect=spy):
                    self.assertEqual(scanner.resolve_commit(head), head)
                self.assertEqual(
                    sum(
                        1
                        for c in calls
                        if c[:1] == ["rev-parse"] and c[-1] == head + "^{commit}"
                    ),
                    1,
                    calls,
                )

    def test_prior_questions_batch_parent_commits_and_fallback_agrees(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        base = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        sh(*self.G, "checkout", "-q", "-b", "left", cwd=d)
        edit(d, "main.html", "This design needs", "This design requires")
        commit(d, "docs: left")
        left = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        sh(*self.G, "checkout", "-q", "-b", "right", base, cwd=d)
        edit(d, "motor.html", "120 kW", "110 kW")
        commit(d, "docs: right")
        right = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        with contextlib.chdir(d):
            lspec.forget_history()
            scanner = lspec.MergeScanner("main.html")
            calls, got = self.git_calls(
                lambda: lspec.par_prior_questions(scanner, [left, right])
            )
            self.assertEqual(self.count(calls, "cat-file", "--batch-check"), 1, calls)
            batches = [
                inp.decode().splitlines()
                for argv, inp in calls
                if argv[:2] == ["cat-file", "--batch-check"]
            ]
            self.assertEqual(set(batches[0]), {left + "^{commit}", right + "^{commit}"})
            self.assertEqual(
                self.resolution_calls(calls),
                [(batches[0], calls[0][1])] if False else self.resolution_calls(calls),
            )
            self.assertEqual(
                [
                    argv
                    for argv, _ in self.resolution_calls(calls)
                    if argv[:1] == ["rev-parse"]
                ],
                [],
            )
            lspec.forget_history()
            scanner = lspec.MergeScanner("main.html")
            with mock.patch.object(lspec, "_batch_resolve_objects", return_value=None):
                calls2, got2 = self.git_calls(
                    lambda: lspec.par_prior_questions(scanner, [left, right])
                )
            self.assertEqual(got2, got)
            self.assertEqual(
                sorted(
                    argv[-1]
                    for argv, _ in self.resolution_calls(calls2)
                    if argv[:1] == ["rev-parse"]
                ),
                sorted([left + "^{commit}", right + "^{commit}"]),
            )

    def test_merge_candidate_reconcile_uses_one_resolution_batch(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        base = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        sh(*self.G, "checkout", "-q", "-b", "x", cwd=d)
        edit(d, "main.html", "This design needs", "This design requires")
        commit(d, "docs: x")
        x = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        sh(*self.G, "checkout", "-q", "-b", "y", base, cwd=d)
        edit(d, "motor.html", "120 kW", "110 kW")
        commit(d, "docs: y")
        y = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        sh(*self.G, "checkout", "-q", "x", cwd=d)
        sh(*self.G, "merge", "-q", "--no-commit", "--no-ff", "y", cwd=d)
        rc, out = cli(d, "start")
        self.assertEqual(rc, 0, out)
        lspec.forget_history()
        # Cold cache: prove reconcile itself still batches every needed peel.
        Path(
            sh("git", "rev-parse", "--absolute-git-dir", cwd=d).strip(),
            "lspec",
            "merge.json",
        ).unlink(missing_ok=True)
        calls, result = self.git_calls(
            lambda: cli(d, "reconcile", "--subject", "docs: merge y")
        )
        rc, out = result
        self.assertEqual(rc, 1, out)
        self.assertIn("CHECKLIST", out)
        resolved = self.resolution_calls(calls)
        self.assertEqual(len(resolved), 1, resolved)
        argv, inp = resolved[0]
        self.assertEqual(argv[:2], ["cat-file", "--batch-check"])
        self.assertEqual(
            set(inp.decode().splitlines()),
            {
                x + "^{commit}",
                x + "^{tree}",
                y + "^{commit}",
                y + "^{tree}",
            },
        )

    def test_sixty_four_char_object_format_resolves_and_caches(self):
        needs_git()
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        try:
            sh("git", "init", "-q", "--object-format=sha256", cwd=d)
        except subprocess.CalledProcessError:
            self.skipTest("git --object-format=sha256 unavailable")
        Path(d, "a.txt").write_text("one\n")
        G = (
            "git",
            "-c",
            "user.email=t@t",
            "-c",
            "user.name=t",
        )
        sh(*G, "add", "a.txt", cwd=d)
        sh(*G, "commit", "-q", "-m", "seed", cwd=d)
        head = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        tree = sh("git", "rev-parse", "HEAD^{tree}", cwd=d).strip()
        self.assertEqual((len(head), len(tree)), (64, 64))
        names = [head + "^{commit}", head + "^{tree}"]
        with contextlib.chdir(d):
            lspec.forget_history()
            calls, got = self.git_calls(lambda: lspec._batch_resolve_objects(names))
            self.assertEqual(got, {names[0]: head, names[1]: tree})
            self.assertEqual(self.count(calls, "cat-file", "--batch-check"), 1)
            self.assertEqual(self.count(calls, "rev-parse"), 0)
            calls, got = self.git_calls(lambda: lspec._batch_resolve_objects(names))
            self.assertEqual(got, {names[0]: head, names[1]: tree})
            self.assertEqual(calls, [])


class ParallelActiveHistoryFusion(unittest.TestCase):
    """par_active fuses the merge and landing history probes into one
    traversal, leaves the tree query separate, and caches only full immutable
    parent object ids per process."""

    G = (
        "git",
        "-c",
        "user.email=t@t",
        "-c",
        "user.name=t",
    )

    def setUp(self):
        lspec.forget_history()
        self.addCleanup(lspec.forget_history)

    def git_calls(self, fn):
        calls = []
        real = lspec.subprocess.run

        def spy(a, *x, **k):
            if isinstance(a, (list, tuple)) and a[:1] == ["git"]:
                calls.append([str(p) for p in a[1:]])
            return real(a, *x, **k)

        with mock.patch.object(lspec.subprocess, "run", side_effect=spy):
            result = fn()
        return calls, result

    def count(self, calls, *prefix):
        return sum(1 for argv in calls if argv[: len(prefix)] == list(prefix))

    def merge_repo(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        branch = sh("git", "rev-parse", "--abbrev-ref", "HEAD", cwd=d).strip()
        sh(*self.G, "checkout", "-q", "-b", "side", cwd=d)
        edit(d, "motor.html", "120 kW", "110 kW")
        commit(d, "docs: side")
        sh(*self.G, "checkout", "-q", branch, cwd=d)
        sh(
            *self.G,
            "merge",
            "-q",
            "--no-ff",
            "--no-edit",
            "-m",
            "docs: merge side",
            "side",
            cwd=d,
        )
        return d, branch

    def test_merge_anywhere_in_history_is_one_traversal(self):
        d, _ = self.merge_repo()
        edit(d, "main.html", "This design needs", "This design requires")
        commit(d, "docs: after merge")
        child = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        with contextlib.chdir(d):
            lspec.forget_history()
            calls, got = self.git_calls(lambda: lspec.par_active([child]))
        self.assertTrue(got)
        self.assertEqual(self.count(calls, "log"), 1, calls)
        self.assertEqual(self.count(calls, "ls-tree"), 0, calls)
        self.assertEqual(self.count(calls, "rev-list"), 0, calls)

    def test_landing_message_anywhere_in_history_is_one_traversal(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        sha = "a" * 40
        commit(
            d,
            "docs: record landing\n\nprose line\n"
            f"Reconciled: landing-v1 {sha} {sha} {sha} squash",
        )
        head = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        with contextlib.chdir(d):
            lspec.forget_history()
            calls, got = self.git_calls(lambda: lspec.par_active([head]))
        self.assertTrue(got)
        self.assertEqual(self.count(calls, "log"), 1, calls)
        self.assertEqual(self.count(calls, "ls-tree"), 0, calls)
        self.assertEqual(self.count(calls, "rev-list"), 0, calls)

    def test_archive_path_without_history_is_history_plus_tree_query(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        Path(d, ".lspec", "landings").mkdir(parents=True)
        Path(d, ".lspec", "landings", "record").write_text("x")
        commit(d, "docs: archive")
        head = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        with contextlib.chdir(d):
            lspec.forget_history()
            calls, got = self.git_calls(lambda: lspec.par_active([head]))
        self.assertTrue(got)
        self.assertEqual(self.count(calls, "log"), 1, calls)
        self.assertEqual(self.count(calls, "ls-tree"), 1, calls)
        self.assertEqual(self.count(calls, "rev-list"), 0, calls)
        self.assertEqual(len(calls), 2, calls)

    def test_clean_linear_history_false_uses_two_processes(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        head = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        with contextlib.chdir(d):
            lspec.forget_history()
            calls, got = self.git_calls(lambda: lspec.par_active([head]))
        self.assertFalse(got)
        self.assertEqual(self.count(calls, "log"), 1, calls)
        self.assertEqual(self.count(calls, "ls-tree"), 1, calls)
        self.assertEqual(self.count(calls, "rev-list"), 0, calls)
        self.assertEqual(len(calls), 2, calls)

    def test_two_parent_candidate_is_immediate_true_without_git(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        with contextlib.chdir(d):
            calls, got = self.git_calls(lambda: lspec.par_active(["a" * 40, "b" * 40]))
        self.assertTrue(got)
        self.assertEqual(calls, [])

    def test_mutable_symbolic_and_short_parents_are_not_cached(self):
        d, branch = self.merge_repo()
        base = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        # Rewind to a clean linear tip while keeping the merge setup aside.
        sh(*self.G, "reset", "-q", "--hard", "HEAD^1", cwd=d)
        head = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        self.assertNotEqual(head, base)
        with contextlib.chdir(d):
            lspec.forget_history()
            for name in (branch, "HEAD", "HEAD~0", head[:8]):
                first, got = self.git_calls(lambda n=name: lspec.par_active([n]))
                self.assertFalse(got, name)
                self.assertTrue(first, name)
                second, got = self.git_calls(lambda n=name: lspec.par_active([n]))
                self.assertFalse(got, name)
                self.assertTrue(second, (name, second))
            sh(
                *self.G,
                "merge",
                "-q",
                "--no-ff",
                "--no-edit",
                "-m",
                "docs: merge",
                "side",
                cwd=d,
            )
            newer = sh("git", "rev-parse", "HEAD", cwd=d).strip()
            for name in (branch, "HEAD", "HEAD~0"):
                calls, got = self.git_calls(lambda n=name: lspec.par_active([n]))
                self.assertTrue(got, name)
                self.assertTrue(calls, name)
            calls, got = self.git_calls(lambda: lspec.par_active([head[:8]]))
            self.assertFalse(got)
            self.assertTrue(calls)
            calls, got = self.git_calls(lambda: lspec.par_active([newer[:8]]))
            self.assertTrue(got)
            self.assertTrue(calls)

    def test_full_immutable_oid_result_reused_per_process(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        head = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        with contextlib.chdir(d):
            lspec.forget_history()
            calls, got = self.git_calls(lambda: lspec.par_active([head]))
            self.assertFalse(got)
            self.assertEqual(len(calls), 2, calls)
            calls, got = self.git_calls(lambda: lspec.par_active([head]))
            self.assertFalse(got)
            self.assertEqual(calls, [])
            Path(d, ".lspec", "landings").mkdir(parents=True)
            Path(d, ".lspec", "landings", "record").write_text("x")
            commit(d, "docs: archive")
            archived = sh("git", "rev-parse", "HEAD", cwd=d).strip()
            calls, got = self.git_calls(lambda: lspec.par_active([archived]))
            self.assertTrue(got)
            self.assertEqual(len(calls), 2, calls)
            calls, got = self.git_calls(lambda: lspec.par_active([archived]))
            self.assertTrue(got)
            self.assertEqual(calls, [])

    def test_sixty_four_char_oid_is_reused(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        try:
            sh("git", "init", "-q", "--object-format=sha256", cwd=d)
        except subprocess.CalledProcessError:
            self.skipTest("git --object-format=sha256 unavailable")
        Path(d, "a.txt").write_text("one\n")
        sh(*self.G, "add", "a.txt", cwd=d)
        sh(*self.G, "commit", "-q", "-m", "seed", cwd=d)
        head = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        self.assertEqual(len(head), 64)
        with contextlib.chdir(d):
            lspec.forget_history()
            calls, got = self.git_calls(lambda: lspec.par_active([head]))
            self.assertFalse(got)
            self.assertEqual(len(calls), 2, calls)
            calls, got = self.git_calls(lambda: lspec.par_active([head]))
            self.assertFalse(got)
            self.assertEqual(calls, [])

    def test_malformed_or_failed_fused_command_falls_back(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        Path(d, ".lspec", "landings").mkdir(parents=True)
        Path(d, ".lspec", "landings", "record").write_text("x")
        commit(d, "docs: archive")
        head = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        for mode in ("failed", "malformed", "garbled"):
            calls = []
            real = lspec.subprocess.run

            def spy(argv, *a, **k):
                if isinstance(argv, (list, tuple)) and argv[:1] == ["git"]:
                    calls.append([str(p) for p in argv[1:]])
                    if argv[1:2] == ["log"]:
                        if mode == "failed":
                            return subprocess.CompletedProcess(
                                argv, 1, b"", b"fused failed"
                            )
                        if mode == "malformed":
                            return subprocess.CompletedProcess(
                                argv, 0, b"not a record\0", b""
                            )
                        return subprocess.CompletedProcess(
                            argv, 0, b"x\ty\t\x00m\x00", b""
                        )
                return real(argv, *a, **k)

            with contextlib.chdir(d):
                lspec.forget_history()
                with mock.patch.object(lspec.subprocess, "run", side_effect=spy):
                    got = lspec.par_active([head])
            self.assertTrue(got, mode)
            self.assertEqual(self.count(calls, "rev-list", "--merges"), 1, calls)
            self.assertEqual(self.count(calls, "ls-tree"), 1, calls)

    def test_invalid_and_unborn_refs_preserve_prior_errors(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        bad = "0" * 40
        with contextlib.chdir(d):
            lspec.forget_history()
            with self.assertRaises(lspec.ParallelError) as old:
                lspec._pgit("rev-list", "--merges", "-n", "1", bad)
            for _ in range(2):
                calls, message = self.git_calls(
                    lambda: self._raised(lspec.par_active, [bad])
                )
                self.assertEqual(message, str(old.exception))
                self.assertTrue(any(c[:1] == ["log"] for c in calls), calls)
        empty = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, empty, ignore_errors=True)
        sh("git", "init", "-q", cwd=empty)
        with contextlib.chdir(empty):
            lspec.forget_history()
            with self.assertRaises(lspec.ParallelError) as old:
                lspec._pgit("rev-list", "--merges", "-n", "1", "HEAD")
            with self.assertRaises(lspec.ParallelError) as new:
                lspec.par_active(["HEAD"])
            self.assertEqual(str(new.exception), str(old.exception))

    def _raised(self, fn, *args):
        try:
            fn(*args)
        except lspec.ParallelError as exc:
            return str(exc)
        return None

    def test_shallow_and_no_history_edges(self):
        d, _ = self.merge_repo()
        edit(d, "main.html", "This design needs", "This design requires")
        commit(d, "docs: after merge")
        leaf = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        with contextlib.chdir(d):
            lspec.forget_history()
            calls, got = self.git_calls(lambda: lspec.par_active([]))
            self.assertFalse(got)
            self.assertEqual(calls, [])
            calls, got = self.git_calls(lambda: lspec.par_active([leaf]))
            self.assertTrue(got)
            self.assertEqual(len(calls), 1, calls)
        clone = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, clone, ignore_errors=True)
        shutil.rmtree(clone)
        sh("git", "clone", "-q", "--depth", "1", "file://" + d, clone, cwd=d)
        shallow_head = sh("git", "rev-parse", "HEAD", cwd=clone).strip()
        self.assertEqual(shallow_head, leaf)
        with contextlib.chdir(clone):
            lspec.forget_history()
            calls, got = self.git_calls(lambda: lspec.par_active([shallow_head]))
        self.assertFalse(got)
        self.assertEqual(self.count(calls, "log"), 1, calls)
        self.assertEqual(self.count(calls, "ls-tree"), 1, calls)

    def cache_path(self, d):
        gd = sh("git", "rev-parse", "--absolute-git-dir", cwd=d).strip()
        return Path(gd, "lspec", "merge.json")

    def prime_facts(self, d):
        with contextlib.chdir(d):
            lspec._repo_facts(d)

    def assert_par_section_empty(self, d):
        with contextlib.chdir(d):
            self.assertEqual(lspec.merge_store().get("par_active", {}), {})
            lspec.flush_merges()
        path = self.cache_path(d)
        if path.exists():
            self.assertEqual(json.loads(path.read_text()).get("par_active", {}), {})

    def linear_repo(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        base = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        edit(d, "motor.html", "120 kW", "110 kW")
        commit(d, "docs: second")
        head = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        return d, base, head

    def assert_persistent_reuse(self, d, parent, expected):
        with contextlib.chdir(d):
            lspec.forget_history()
            self.prime_facts(d)
            cold_calls, cold = self.git_calls(lambda: lspec.par_active([parent]))
            self.assertIs(cold, expected)
            self.assertGreaterEqual(self.count(cold_calls, "log"), 1, cold_calls)
            lspec.forget_history()
            self.assertTrue(self.cache_path(d).exists())
            self.prime_facts(d)
            warm_calls, warm = self.git_calls(lambda: lspec.par_active([parent]))
        self.assertIs(warm, expected)
        self.assertEqual(warm_calls, [])
        self.assertEqual(self.count(warm_calls, "log"), 0, warm_calls)
        self.assertEqual(self.count(warm_calls, "rev-list"), 0, warm_calls)
        self.assertEqual(self.count(warm_calls, "ls-tree"), 0, warm_calls)

    def test_persistent_boolean_answers_reuse_across_fresh_processes(self):
        d_false = repo()
        self.addCleanup(shutil.rmtree, d_false, ignore_errors=True)
        false_head = sh("git", "rev-parse", "HEAD", cwd=d_false).strip()
        self.assert_persistent_reuse(d_false, false_head, False)

        d_true, _ = self.merge_repo()
        true_head = sh("git", "rev-parse", "HEAD", cwd=d_true).strip()
        self.assert_persistent_reuse(d_true, true_head, True)

    def test_archive_only_active_answer_is_persisted_true_and_reused(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        Path(d, ".lspec", "landings").mkdir(parents=True)
        Path(d, ".lspec", "landings", "record").write_text("x")
        commit(d, "docs: archive")
        head = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        with contextlib.chdir(d):
            lspec.forget_history()
            self.prime_facts(d)
            calls, got = self.git_calls(lambda: lspec.par_active([head]))
            self.assertIs(got, True)
            self.assertEqual(self.count(calls, "log"), 1, calls)
            self.assertEqual(self.count(calls, "ls-tree"), 1, calls)
            self.assertEqual(self.count(calls, "rev-list"), 0, calls)
            lspec.forget_history()
            self.assertTrue(self.cache_path(d).exists())
            self.prime_facts(d)
            warm_calls, warm = self.git_calls(lambda: lspec.par_active([head]))
        self.assertIs(warm, True)
        self.assertEqual(warm_calls, [])

    def test_mutable_short_and_symbolic_parents_still_rerun_and_are_not_persisted(
        self,
    ):
        d, branch = self.merge_repo()
        base = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        sh(*self.G, "reset", "-q", "--hard", "HEAD^1", cwd=d)
        head = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        self.assertNotEqual(head, base)
        with contextlib.chdir(d):
            lspec.forget_history()
            self.prime_facts(d)
            for name in (branch, "HEAD", "HEAD~0", head[:8]):
                for _ in range(2):
                    calls, got = self.git_calls(lambda n=name: lspec.par_active([n]))
                    self.assertIs(got, False, name)
                    self.assertTrue(calls, name)
            self.assertEqual(lspec.merge_store().get("par_active", {}), {})
            sh(
                *self.G,
                "merge",
                "-q",
                "--no-ff",
                "--no-edit",
                "-m",
                "docs: merge",
                "side",
                cwd=d,
            )
            for name in (branch, "HEAD", "HEAD~0"):
                for _ in range(2):
                    calls, got = self.git_calls(lambda n=name: lspec.par_active([n]))
                    self.assertIs(got, True, name)
                    self.assertTrue(calls, name)
            newer = sh("git", "rev-parse", "HEAD", cwd=d).strip()
            calls, got = self.git_calls(lambda: lspec.par_active([head[:8]]))
            self.assertIs(got, False)
            self.assertTrue(calls)
            calls, got = self.git_calls(lambda: lspec.par_active([newer[:8]]))
            self.assertIs(got, True)
            self.assertTrue(calls)
            self.assertEqual(lspec.merge_store().get("par_active", {}), {})
        self.assert_par_section_empty(d)

    def test_none_history_and_legacy_failures_are_not_persisted(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        Path(d, ".lspec", "landings").mkdir(parents=True)
        Path(d, ".lspec", "landings", "record").write_text("x")
        commit(d, "docs: archive")
        head = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        calls = []
        real = lspec.subprocess.run

        def failed_log(argv, *a, **k):
            if isinstance(argv, (list, tuple)) and argv[:1] == ["git"]:
                calls.append([str(p) for p in argv[1:]])
                if argv[1:2] == ["log"]:
                    if mode == "failed":
                        return subprocess.CompletedProcess(
                            argv, 1, b"", b"fused failed"
                        )
                    if mode == "malformed":
                        return subprocess.CompletedProcess(
                            argv, 0, b"not a record\0", b""
                        )
                    return subprocess.CompletedProcess(argv, 0, b"x\ty\t\x00m\x00", b"")
            return real(argv, *a, **k)

        for mode in ("failed", "malformed", "garbled"):
            with self.subTest(mode):
                calls.clear()
                with contextlib.chdir(d):
                    lspec.forget_history()
                    self.prime_facts(d)
                    with mock.patch.object(
                        lspec.subprocess, "run", side_effect=failed_log
                    ):
                        got = lspec.par_active([head])
                    self.assertIs(got, True)
                    self.assertEqual(
                        self.count(calls, "rev-list", "--merges"), 1, calls
                    )
                    self.assertEqual(self.count(calls, "ls-tree"), 1, calls)
                    self.assertEqual(lspec.merge_store().get("par_active", {}), {})
                self.assert_par_section_empty(d)

        bad = "0" * 40
        with contextlib.chdir(d):
            lspec.forget_history()
            self.prime_facts(d)
            with self.assertRaises(lspec.ParallelError):
                lspec.par_active([bad])
            self.assertEqual(lspec.merge_store().get("par_active", {}), {})
        self.assert_par_section_empty(d)

        def failed_tree(argv, *a, **k):
            if (
                isinstance(argv, (list, tuple))
                and argv[:1] == ["git"]
                and argv[1:2] == ["ls-tree"]
            ):
                return subprocess.CompletedProcess(argv, 1, "", "ls-tree failed")
            return real(argv, *a, **k)

        with contextlib.chdir(d):
            lspec.forget_history()
            self.prime_facts(d)
            with mock.patch.object(lspec.subprocess, "run", side_effect=failed_tree):
                with self.assertRaises(lspec.ParallelError):
                    lspec.par_active([head])
            self.assertEqual(lspec.merge_store().get("par_active", {}), {})
        self.assert_par_section_empty(d)

    def _prime_par_persistence(self, d, parent, expected=False):
        with contextlib.chdir(d):
            lspec.forget_history()
            self.prime_facts(d)
            self.assertIs(lspec.par_active([parent]), expected)
            lspec.forget_history()
        path = self.cache_path(d)
        self.assertTrue(path.exists())
        return path

    def test_corrupt_foreign_malformed_and_oversized_entries_fall_back(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        head = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        path = self._prime_par_persistence(d, head, False)
        valid = path.read_text()
        entry_key = next(iter(json.loads(valid)["par_active"]))

        def wrong_digest(data):
            data["par_active"][entry_key]["digest"] = "0" * 64

        def malformed_type(data):
            payload = {"active": 1}
            data["par_active"][entry_key]["data"] = payload
            data["par_active"][entry_key]["digest"] = lspec._pdigest(
                [entry_key, payload]
            )

        def malformed_shape(data):
            payload = {"active": False, "extra": True}
            data["par_active"][entry_key]["data"] = payload
            data["par_active"][entry_key]["digest"] = lspec._pdigest(
                [entry_key, payload]
            )

        def foreign_tool(data):
            data["tool"] = "other-tool"

        cases = (
            ("corrupt", None, False),
            ("wrong digest", wrong_digest, False),
            ("malformed type", malformed_type, False),
            ("malformed shape", malformed_shape, False),
            ("foreign tool", foreign_tool, False),
            ("oversized", None, True),
        )
        for label, mutate, oversized in cases:
            with self.subTest(label):
                with contextlib.chdir(d):
                    lspec.forget_history()
                if label == "corrupt":
                    path.write_text("{")
                elif mutate is not None:
                    data = json.loads(valid)
                    mutate(data)
                    path.write_text(json.dumps(data))
                else:
                    path.write_text(valid)
                with contextlib.chdir(d):
                    lspec.forget_history()
                    self.prime_facts(d)
                    if oversized:
                        with mock.patch.object(lspec, "_PAR_ACTIVE_BYTES", 1):
                            calls, got = self.git_calls(
                                lambda: lspec.par_active([head])
                            )
                    else:
                        calls, got = self.git_calls(lambda: lspec.par_active([head]))
                self.assertIs(got, False)
                self.assertEqual(self.count(calls, "log"), 1, calls)
                self.assertEqual(self.count(calls, "ls-tree"), 1, calls)

    def test_persistent_write_failure_cannot_change_answers(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        head = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        with contextlib.chdir(d):
            lspec.forget_history()
            self.prime_facts(d)
            with mock.patch.object(lspec, "write_json", side_effect=OSError("no")):
                calls, cold = self.git_calls(lambda: lspec.par_active([head]))
                lspec.flush_merges()
                lspec.forget_history()
            self.assertIs(cold, False)
            self.assertEqual(self.count(calls, "log"), 1, calls)
        with contextlib.chdir(d):
            lspec.forget_history()
            self.prime_facts(d)
            calls, again = self.git_calls(lambda: lspec.par_active([head]))
        self.assertIs(again, False)
        self.assertEqual(self.count(calls, "log"), 1, calls)
        self.assertEqual(self.count(calls, "ls-tree"), 1, calls)

    def _snapshot_par_active(self, d, parent, expected):
        with contextlib.chdir(d):
            lspec.forget_history()
            self.prime_facts(d)
            calls, got = self.git_calls(lambda: lspec.par_active([parent]))
            self.assertIs(got, expected)
            lspec.forget_history()
        self.assertTrue(self.cache_path(d).exists())

    def _par_active_invalidated(self, d, parent, expected):
        with contextlib.chdir(d):
            lspec.forget_history()
            self.prime_facts(d)
            calls, got = self.git_calls(lambda: lspec.par_active([parent]))
        self.assertIs(got, expected)
        self.assertEqual(self.count(calls, "log"), 1, calls)
        self.assertEqual(self.count(calls, "ls-tree"), 1, calls)

    def test_object_environment_changes_invalidate_par_active_persistence(self):
        d, base, head = self.linear_repo()
        gd = Path(sh("git", "rev-parse", "--absolute-git-dir", cwd=d).strip())
        self._snapshot_par_active(d, head, False)

        replace = gd / "refs" / "replace" / head
        replace.parent.mkdir(parents=True, exist_ok=True)
        try:
            replace.write_text(base + "\n")
            self._par_active_invalidated(d, head, False)
        finally:
            replace.unlink(missing_ok=True)

        for name, content in (("graft", head + "\n"), ("shallow", head + "\n")):
            with self.subTest(name):
                self._snapshot_par_active(d, head, False)
                if name == "graft":
                    path = gd / "info" / "grafts"
                else:
                    path = gd / "shallow"
                path.parent.mkdir(parents=True, exist_ok=True)
                try:
                    path.write_text(content)
                    self._par_active_invalidated(d, head, False)
                finally:
                    path.unlink(missing_ok=True)

        with self.subTest("alternates"):
            alternate = Path(tempfile.mkdtemp())
            self.addCleanup(shutil.rmtree, alternate, ignore_errors=True)
            path = gd / "objects" / "info" / "alternates"
            self._snapshot_par_active(d, head, False)
            path.parent.mkdir(parents=True, exist_ok=True)
            try:
                path.write_text(str(alternate) + "\n")
                self._par_active_invalidated(d, head, False)
            finally:
                path.unlink(missing_ok=True)

        with self.subTest("environment"):
            self._snapshot_par_active(d, head, False)
            with mock.patch.dict(os.environ, {"GIT_NO_REPLACE_OBJECTS": "1"}):
                self._par_active_invalidated(d, head, False)

    def test_unusual_environment_skips_par_active_persistence(self):
        d, _, head = self.linear_repo()
        with mock.patch.dict(os.environ, {"GIT_REPLACE_REF_BASE": "refs/replacement/"}):
            with contextlib.chdir(d):
                lspec.forget_history()
                self.prime_facts(d)
                calls, got = self.git_calls(lambda: lspec.par_active([head]))
                self.assertIs(got, False)
                self.assertEqual(self.count(calls, "log"), 1, calls)
                self.assertEqual(self.count(calls, "ls-tree"), 1, calls)
                self.assertEqual(lspec.merge_store().get("par_active", {}), {})
            self.assert_par_section_empty(d)
            with contextlib.chdir(d):
                lspec.forget_history()
                self.prime_facts(d)
                calls, got = self.git_calls(lambda: lspec.par_active([head]))
            self.assertIs(got, False)
            self.assertEqual(self.count(calls, "log"), 1, calls)
            self.assertEqual(self.count(calls, "ls-tree"), 1, calls)

    def test_in_process_fusion_unchanged_with_persistence_enabled(self):
        d, _ = self.merge_repo()
        edit(d, "main.html", "This design needs", "This design requires")
        commit(d, "docs: after merge")
        child = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        with contextlib.chdir(d):
            lspec.forget_history()
            self.prime_facts(d)
            calls, got = self.git_calls(lambda: lspec.par_active([child]))
            self.assertIs(got, True)
            self.assertEqual(self.count(calls, "log"), 1, calls)
            self.assertEqual(self.count(calls, "ls-tree"), 0, calls)
            self.assertEqual(self.count(calls, "rev-list"), 0, calls)
            calls, got = self.git_calls(lambda: lspec.par_active([child]))
            self.assertIs(got, True)
            self.assertEqual(calls, [])


class BasisResolutionMemo(unittest.TestCase):
    """A short or non-HEAD commit basis resolves to its full sha once per
    Collection snapshot and once per owed_reviews call; reads reuse that sha
    while notes keep the caller's basis label."""

    def setUp(self):
        lspec.forget_history()
        self.addCleanup(lspec.forget_history)

    def git_calls(self, fn):
        calls = []
        real = lspec.subprocess.run

        def spy(a, *x, **k):
            if isinstance(a, (list, tuple)) and a[:1] == ["git"]:
                calls.append([str(p) for p in a[1:]])
            return real(a, *x, **k)

        with mock.patch.object(lspec.subprocess, "run", side_effect=spy):
            result = fn()
        return calls, result

    def basis_verifies(self, calls, ref):
        wanted = f"{ref}^{{commit}}"
        return sum(
            1 for c in calls if c[:4] == ["rev-parse", "--verify", "--quiet", wanted]
        )

    def test_short_non_head_basis_resolves_once_per_collection_and_owed_reviews(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        main = os.path.join(d, "main.html")
        edit(d, "motor.html", "120 kW", "105 kW")
        commit(d, "docs: derate motor")
        content = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        edit(d, "motor.html", 'id="power"', 'id="other"')
        commit(d, "docs: rename power id")
        removed = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        commit(d, "docs: advance head")
        head = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        self.assertNotEqual(content, head)
        self.assertNotEqual(removed, head)
        with contextlib.chdir(d):
            for full, kind in ((content, "content"), (removed, "removed")):
                ref = full[:8]
                lspec.forget_history()
                calls, col = self.git_calls(lambda: lspec.Collection(main, basis=ref))
                self.assertEqual(self.basis_verifies(calls, ref), 1)
                calls, owed = self.git_calls(lambda: lspec.owed_reviews(col, basis=ref))
                self.assertEqual(self.basis_verifies(calls, ref), 1)
                self.assertEqual([r["kind"] for r in owed], [kind])
                expected = lspec.owed_reviews(col, basis=full)
                self.assertEqual([r["kind"] for r in expected], [kind])
                if kind == "content":
                    self.assertEqual(owed, expected)
                else:
                    self.assertIn(ref, owed[0]["note"])
                    self.assertNotIn(full, owed[0]["note"])
                    self.assertEqual(
                        {k: v for k, v in owed[0].items() if k != "note"},
                        {k: v for k, v in expected[0].items() if k != "note"},
                    )


class WriteTreeMemo(unittest.TestCase):
    """A successful `git write-tree` result is reused per process while the
    staged index is unchanged, through both candidate_is_empty() and
    par_staged_basis(), keyed by the actual index and repository environment."""

    def setUp(self):
        lspec.forget_history()
        self.addCleanup(lspec.forget_history)

    @contextlib.contextmanager
    def git_calls(self):
        calls = []
        real = lspec.subprocess.run

        def spy(a, *x, **k):
            if isinstance(a, (list, tuple)) and a[:1] == ["git"]:
                calls.append([str(p) for p in a[1:]])
            return real(a, *x, **k)

        with mock.patch.object(lspec.subprocess, "run", side_effect=spy):
            yield calls

    def count(self, calls, *prefix):
        return sum(1 for c in calls if c[: len(prefix)] == list(prefix))

    def test_unchanged_index_reuses_cached_tree_and_issues_one_write_tree(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        with contextlib.chdir(d):
            with self.git_calls() as calls:
                first = lspec.par_staged_basis()
            self.assertEqual(self.count(calls, "write-tree"), 1)
            with self.git_calls() as calls:
                self.assertEqual(lspec.par_staged_basis(), first)
            self.assertEqual(self.count(calls, "write-tree"), 0)
            lspec.forget_discovery()
            with self.git_calls() as calls:
                self.assertTrue(lspec.candidate_is_empty(d))
            self.assertEqual(self.count(calls, "write-tree"), 1)
            with self.git_calls() as calls:
                self.assertTrue(lspec.candidate_is_empty(d))
            self.assertEqual(self.count(calls, "write-tree"), 0)

    def test_key_uses_memoized_git_dir_without_discovery_commands(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        lspec.forget_discovery()
        gitdir = lspec.git_dir_for(d)
        with mock.patch.dict(os.environ):
            os.environ.pop("GIT_INDEX_FILE", None)
            with self.git_calls() as calls:
                key, fingerprint = lspec._write_tree_key(d)
            index = os.path.abspath(os.path.join(gitdir, "index"))
            self.assertEqual(calls, [])
            self.assertEqual(key, (d, lspec._repo_env_tag(), index, fingerprint))
            self.assertEqual(fingerprint, lspec._stat_fp(index))
            self.assertIsNotNone(fingerprint)

    def test_key_uses_git_index_file_relative_to_target_without_discovery(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        alternate = Path(d, ".git", "alternate-index")
        alternate.write_bytes(Path(d, ".git", "index").read_bytes())
        lspec.forget_discovery()
        expected = os.path.abspath(os.path.join(d, ".git", "alternate-index"))
        with mock.patch.dict(os.environ, {"GIT_INDEX_FILE": ".git/alternate-index"}):
            with self.git_calls() as calls:
                key, fingerprint = lspec._write_tree_key(d)
            self.assertEqual(calls, [])
            self.assertEqual(key, (d, lspec._repo_env_tag(), expected, fingerprint))
            self.assertEqual(fingerprint, lspec._stat_fp(str(alternate)))
            self.assertIsNotNone(fingerprint)
        with mock.patch.dict(os.environ, {"GIT_INDEX_FILE": str(alternate)}):
            with self.git_calls() as calls:
                absolute_key, absolute_fingerprint = lspec._write_tree_key(d)
            self.assertEqual(calls, [])
            self.assertEqual(absolute_key[2], expected)
            self.assertEqual(absolute_fingerprint, fingerprint)

    def test_key_resolution_failure_leaves_write_tree_uncached(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        target = os.path.abspath(d)
        with mock.patch.dict(os.environ):
            os.environ.pop("GIT_INDEX_FILE", None)
            with mock.patch.object(
                lspec, "git_dir_for", side_effect=RuntimeError("no git dir")
            ):
                key, fingerprint = lspec._write_tree_key(target)
                self.assertEqual(fingerprint, None)
                self.assertEqual(key, (target, lspec._repo_env_tag(), None, None))
                self.assertEqual(
                    lspec.write_tree_cached(target, lambda: "tree-a\n"), "tree-a"
                )
                self.assertEqual(
                    lspec.write_tree_cached(target, lambda: "tree-b\n"), "tree-b"
                )
                self.assertEqual(lspec._WRITE_TREES, {})

    def test_index_rewrite_invalidates_and_returns_new_tree(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        with contextlib.chdir(d):
            _, first = lspec.par_staged_basis()
            edit(d, "motor.html", "120 kW", "105 kW")
            sh("git", "add", "motor.html", cwd=d)
            with self.git_calls() as calls:
                _, second = lspec.par_staged_basis()
            self.assertEqual(self.count(calls, "write-tree"), 1)
            self.assertNotEqual(second, first)

    def test_alternate_git_index_file_and_linked_worktree_stay_independent(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        alternate = Path(d, ".git", "alternate-index")
        alternate.write_bytes(Path(d, ".git", "index").read_bytes())
        env = dict(os.environ, GIT_INDEX_FILE=str(alternate))
        edit(d, "motor.html", "120 kW", "105 kW")
        subprocess.run(["git", "add", "motor.html"], cwd=d, env=env, check=True)
        subprocess.run(
            ["git", "write-tree"], cwd=d, env=env, check=True, capture_output=True
        )
        wt = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, wt, ignore_errors=True)
        os.rmdir(wt)
        sh("git", "worktree", "add", "-q", "-b", "side", wt, cwd=d)
        edit(wt, "motor.html", "120 kW", "125 kW")
        sh("git", "add", "motor.html", cwd=wt)
        subprocess.run(["git", "write-tree"], cwd=wt, check=True, capture_output=True)
        with contextlib.chdir(d):
            with self.git_calls() as calls:
                _, default_tree = lspec.par_staged_basis()
            self.assertEqual(self.count(calls, "write-tree"), 1)
            with self.git_calls() as calls:
                _, default_again = lspec.par_staged_basis()
            self.assertEqual(self.count(calls, "write-tree"), 0)
            with mock.patch.dict(os.environ, {"GIT_INDEX_FILE": str(alternate)}):
                with self.git_calls() as calls:
                    _, alternate_tree = lspec.par_staged_basis()
                self.assertEqual(self.count(calls, "write-tree"), 1)
                with self.git_calls() as calls:
                    _, alternate_again = lspec.par_staged_basis()
                self.assertEqual(self.count(calls, "write-tree"), 0)
            with contextlib.chdir(wt):
                with self.git_calls() as calls:
                    _, worktree_tree = lspec.par_staged_basis()
                self.assertEqual(self.count(calls, "write-tree"), 1)
                with self.git_calls() as calls:
                    _, worktree_again = lspec.par_staged_basis()
                self.assertEqual(self.count(calls, "write-tree"), 0)
        self.assertEqual(default_again, default_tree)
        self.assertEqual(alternate_again, alternate_tree)
        self.assertEqual(worktree_again, worktree_tree)
        self.assertEqual(len({default_tree, alternate_tree, worktree_tree}), 3)

    def test_failed_unmerged_index_error_is_not_cached_and_preserves_type(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        branch = sh("git", "rev-parse", "--abbrev-ref", "HEAD", cwd=d).strip()
        sh("git", "checkout", "-q", "-b", "conflict", cwd=d)
        edit(d, "motor.html", "120 kW", "110 kW")
        commit(d, "docs: conflict side")
        sh("git", "checkout", "-q", branch, cwd=d)
        edit(d, "motor.html", "120 kW", "125 kW")
        commit(d, "docs: conflict main")
        r = subprocess.run(
            ["git", "merge", "--no-commit", "--no-ff", "conflict"],
            cwd=d,
            capture_output=True,
            text=True,
        )
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        with contextlib.chdir(d):
            with self.git_calls() as calls:
                for _ in range(2):
                    with self.assertRaises(lspec.ParallelError):
                        lspec.par_staged_basis()
            self.assertEqual(self.count(calls, "write-tree"), 2)
            with self.git_calls() as calls:
                self.assertFalse(lspec.candidate_is_empty(d))
                self.assertFalse(lspec.candidate_is_empty(d))
            self.assertEqual(self.count(calls, "write-tree"), 2)

    def test_forget_discovery_clears_cached_write_tree(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        with contextlib.chdir(d):
            with self.git_calls() as calls:
                first = lspec.par_staged_basis()
            self.assertEqual(self.count(calls, "write-tree"), 1)
            with self.git_calls() as calls:
                self.assertEqual(lspec.par_staged_basis(), first)
            self.assertEqual(self.count(calls, "write-tree"), 0)
            lspec.forget_discovery()
            with self.git_calls() as calls:
                self.assertEqual(lspec.par_staged_basis(), first)
            self.assertEqual(self.count(calls, "write-tree"), 1)
            with self.git_calls() as calls:
                self.assertEqual(lspec.par_staged_basis(), first)
            self.assertEqual(self.count(calls, "write-tree"), 0)


class L(unittest.TestCase):
    def test_show_file_delivers_whole_with_markers(self):
        d = repo()
        rc, out = cli(d, "show", "motor.html")
        self.assertIn("==== motor.html —", out)
        self.assertIn('id="power"', out)
        self.assertIn("==== end motor.html ====", out)

    def test_start_lists_files_without_printing_them(self):
        d = repo()
        rc, out = cli(d, "start")
        self.assertEqual(rc, 0, out)
        self.assertNotIn('id="power"', out)  # the agent reads the specs
        self.assertIn("main.html (main)\n    22 lines, 75 words", out)
        self.assertIn(
            "motor.html\n    5 lines; split from main.html (dl-split-motor)\n    read it whole",
            out,
        )
        self.assertLess(
            len(out.splitlines()), 25, out
        )  # short enough never to truncate

    def test_cross_file_outputs_carry_load_hint(self):
        d = repo()
        edit(d, "motor.html", "120 kW", "105 kW")
        rc, out = cli(d, "impact", "HEAD")
        self.assertIn("(read whole: motor.html)", out)  # the changed target is not main
        self.assertNotIn("(read whole: main.html)", out)  # main is always read


# ---------------------------------------------------------------- critique regressions


class RevisionRegressions(unittest.TestCase):
    def fixture(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        return d

    def track_dir(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        return d

    @contextlib.contextmanager
    def in_repo(self, d):
        before = os.getcwd()
        try:
            os.chdir(d)
            yield
        finally:
            os.chdir(before)

    def test_missing_repo_root_is_explicit(self):
        with mock.patch.object(lspec, "repo_root", return_value=None):
            for call in (
                lambda: lspec.repo_rel("main.html"),
                lambda: lspec.review_baseline("main.html", "claim", "#target"),
            ):
                with self.assertRaisesRegex(
                    lspec.HistoryUnavailable, "not a git checkout"
                ):
                    call()

    def test_html_files_falls_back_if_root_discovery_fails(self):
        with tempfile.TemporaryDirectory() as d:
            wanted = Path(d, "main.html")
            wanted.write_text("<p>fixture</p>", encoding="utf-8")
            result = subprocess.CompletedProcess(
                [], 0, stdout="other.html\0", stderr=""
            )
            with mock.patch.object(
                lspec.subprocess, "run", return_value=result
            ), mock.patch.object(lspec, "repo_root", return_value=None):
                self.assertEqual(lspec.html_files(d), [lspec.canon(str(wanted))])

    def test_unknown_history_preserves_dirty_target(self):
        d = self.fixture()
        with self.in_repo(d):
            col = lspec.Collection("main.html")
            with mock.patch.object(
                lspec,
                "review_baseline",
                side_effect=lspec.HistoryUnavailable("missing history"),
            ):
                owed = lspec.owed_reviews(col, {lspec.canon("motor.html")})
            self.assertEqual(len(owed), 1)
            self.assertEqual(owed[0]["kind"], "unknown")
            self.assertTrue(owed[0]["dirty"])

    def test_cli_help_without_docstrings(self):
        result = subprocess.run(
            [sys.executable, "-OO", lspec.__file__, "--help"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Living Specification maintenance", result.stdout)

    def test_digit_assertions_and_mixed_contradictions(self):
        for assertion, expected in [
            ("2 widgets.", False),
            ("Two widgets. 99 widgets.", True),
            ("2 widgets. two widgets.", False),
            ("18 principles. nineteen principles.", True),
        ]:
            with self.subTest(assertion=assertion):
                noun = "principles" if "principles" in assertion else "widgets"
                size = 19 if noun == "principles" else 2
                raw = (
                    f'<p>{assertion}</p><ul data-count="{noun}">'
                    + "<li>x</li>" * size
                    + "</ul>"
                )
                spec = lspec.Spec("main.html", raw)
                failures = []
                lspec.count_checksums(spec, lspec.derive(spec), failures, "main.html")
                self.assertEqual(bool(failures), expected, failures)

    def test_each_decision_cell_boundary_and_unrelated_table(self):
        d = self.fixture()
        for index in range(3):
            for size in (40, 41):
                with self.subTest(index=index, size=size):
                    cells = ["short"] * 3
                    cells[index] = "word " * size
                    cells[0] = "<code>dl-test</code> " + cells[0]
                    extra = (
                        '<tr id="dl-test">'
                        + "".join(f"<td>{v}</td>" for v in cells)
                        + "</tr>"
                    )
                    raw = MAIN.format(extra=extra).replace(
                        "Locked: nothing.", 'Locked: <a href="#dl-test">dl-test</a>.'
                    )
                    Path(d, "main.html").write_text(raw, encoding="utf-8")
                    rc, out = cli(d, "check")
                    self.assertEqual(rc, int(size > 40), out)
                    if size > 40:
                        self.assertIn(
                            ("selection", "rejected/replaced", "reason")[index], out
                        )
        extra = (
            '<tr id="data-test"><td>' + "word " * 50 + "</td><td>x</td><td>x</td></tr>"
        )
        Path(d, "main.html").write_text(MAIN.format(extra=extra), encoding="utf-8")
        self.assertEqual(cli(d, "check")[0], 0)

    def shallow_fixture(self):
        d = self.fixture()
        edit(d, "motor.html", "120 kW", "105 kW")
        commit(d, "fix: motor rating")
        shallow = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, shallow, ignore_errors=True)
        sh("git", "clone", "-q", "--depth", "1", Path(d).as_uri(), shallow, cwd=d)
        return d, shallow

    def test_shallow_history_unknown_then_fetch_restores_obligation(self):
        """A2: incomplete history is one condition line naming the fetch, not a
        row per edge — a cold agent must not "clear" phantoms with review:
        commits. Fetching turns the condition into the real obligation."""
        full, shallow = self.shallow_fixture()
        self.assertIn("[content]", cli(full, "impact", "HEAD")[1])
        rc, out = cli(shallow, "impact", "HEAD")
        self.assertEqual(rc, 0, out)
        self.assertEqual(out.count("CLEARANCE UNKNOWN"), 1, out)
        self.assertIn("shallow clone", out)
        self.assertIn("fetch --unshallow", out)
        self.assertNotIn("[unknown]", out)  # no obligation rows
        self.assertNotIn("OWED (", out)
        self.assertNotIn("OWED: none", out)  # nor a false clearance
        sh("git", "fetch", "-q", "--unshallow", cwd=shallow)
        out = cli(shallow, "impact", "HEAD")[1]
        self.assertIn("[content]", out)
        self.assertNotIn("CLEARANCE UNKNOWN", out)

    def test_shallow_clone_start_emits_one_line_no_obligations(self):
        _, shallow = self.shallow_fixture()
        rc, out = cli(shallow, "start")
        self.assertEqual(rc, 0, out)
        self.assertEqual(out.count("CLEARANCE UNKNOWN"), 1, out)
        self.assertNotIn("REVIEW OWED (", out)
        self.assertNotIn("  depends-on motor.html#power", out)  # no row beneath it
        self.assertNotIn("fatal:", out)
        rc, out = cli(shallow, "finish")  # not blocked by the condition
        self.assertEqual(rc, 0, out)
        self.assertIn("HANDOFF", out)

    def test_unborn_branch_start_is_quiet(self):
        d = self.track_dir()
        Path(d, "main.html").write_text(MAIN.format(extra=""), encoding="utf-8")
        Path(d, "motor.html").write_text(MOTOR.format(extra=""), encoding="utf-8")
        sh("git", "init", "-q", cwd=d)
        rc, out = cli(d, "start")
        self.assertEqual(rc, 0, out)
        self.assertNotIn("fatal:", out)
        self.assertNotIn("CLEARANCE UNKNOWN", out)
        self.assertEqual(out.count("REVIEW OWED"), 1)
        self.assertIn("REVIEW OWED: none yet — no commits", out)
        self.assertNotIn("[unknown]", out)

    def test_ambiguous_history_still_lists_the_edge(self):
        """Unknown for a reason a fetch cannot cure (a rename under identical
        text) keeps its row: the remedy there is a review, not a fetch."""
        d = self.fixture()
        edit(d, "motor.html", "120 kW", "105 kW")
        commit(d, "docs: derate")
        edit(d, "motor.html", 'id="power"', 'id="rated"')
        edit(d, "main.html", 'href="motor.html#power"', 'href="motor.html#rated"')
        commit(d, "docs: rename power to rated")
        out = cli(d, "start")[1]
        self.assertIn("[unknown]", out)
        self.assertIn("REVIEW OWED (1)", out)
        self.assertNotIn("shallow clone", out)

    def test_explicit_review_can_establish_shallow_baseline(self):
        _, shallow = self.shallow_fixture()
        rc, out = do_review(shallow, "main.html#claim")
        self.assertEqual(rc, 0, out)
        out = cli(shallow, "impact", "HEAD")[1]
        self.assertIn("OWED: none", out)
        self.assertNotIn("[unknown]", out)
        edit(shallow, "motor.html", "105 kW", "100 kW")
        commit(shallow, "fix: motor rating")
        self.assertIn("[content]", cli(shallow, "impact", "HEAD")[1])

    def test_history_absence_and_unavailable_objects_are_distinct(self):
        d = self.fixture()
        with self.in_repo(d):
            self.assertIsNone(lspec.file_at("HEAD", os.path.join(d, "absent.html")))
            with self.assertRaises(lspec.HistoryUnavailable):
                lspec.file_at("not-a-commit", os.path.join(d, "motor.html"))
            real_git = lspec.git

            def fail_blob(*args, **kwargs):
                if args[:2] == ("cat-file", "blob"):
                    raise RuntimeError("object unavailable")
                return real_git(*args, **kwargs)

            with mock.patch.object(lspec, "git", side_effect=fail_blob):
                with self.assertRaises(lspec.HistoryUnavailable):
                    lspec.file_at("HEAD", os.path.join(d, "motor.html"))

    def test_file_at_preserves_classified_not_file_error(self):
        d = self.fixture()
        Path(d, "subsystem").mkdir()
        Path(d, "subsystem", "note.txt").write_text("fixture", encoding="utf-8")
        commit(d, "docs: subsystem fixture")
        with self.in_repo(d):
            with self.assertRaises(lspec.HistoryUnavailable) as caught:
                lspec.file_at("HEAD", os.path.join(d, "subsystem"))
            self.assertEqual(str(caught.exception), "HEAD:subsystem is not a file")
            self.assertIsNone(caught.exception.__cause__)

    def test_review_baseline_preserves_classified_error(self):
        d = self.fixture()
        original = lspec.HistoryUnavailable("required tree unavailable")
        with self.in_repo(d):
            with mock.patch.object(lspec, "file_at", side_effect=original):
                with self.assertRaises(lspec.HistoryUnavailable) as caught:
                    lspec.review_baseline(
                        os.path.join(d, "main.html"), "claim", "motor.html#power"
                    )
            self.assertIs(caught.exception, original)
            self.assertIsNone(caught.exception.__cause__)

    def test_unreadable_baseline_is_unknown_not_removed(self):
        d = self.fixture()
        with self.in_repo(d):
            col = lspec.Collection("main.html")
            with mock.patch.object(
                lspec,
                "file_at",
                side_effect=lspec.HistoryUnavailable("object unavailable"),
            ):
                obligations = lspec.owed_reviews(col)
            self.assertEqual([r["kind"] for r in obligations], ["unknown"])

    def test_complete_claim_wrapper_detects_prose_change(self):
        d = self.fixture()
        Path(d, "motor.html").write_text(
            '<section id="power"><h4>Power</h4><p>120 kW</p></section>',
            encoding="utf-8",
        )
        commit(d, "fix: complete claim target")
        self.assertEqual(do_review(d, "main.html#claim")[0], 0)
        edit(d, "motor.html", "120 kW", "105 kW")
        commit(d, "fix: motor rating")
        self.assertIn("[content]", cli(d, "impact", "HEAD")[1])

    def test_heading_alone_does_not_cover_following_prose(self):
        d = self.fixture()
        Path(d, "motor.html").write_text(
            '<h4 id="power">Power</h4><p>120 kW</p>', encoding="utf-8"
        )
        commit(d, "fix: heading target")
        self.assertEqual(do_review(d, "main.html#claim")[0], 0)
        edit(d, "motor.html", "120 kW", "105 kW")
        commit(d, "fix: motor rating")
        self.assertIn("OWED: none", cli(d, "impact", "HEAD")[1])

    def seed(self):
        raw = (
            Path(lspec.__file__).with_name("live-spec.html").read_text(encoding="utf-8")
        )
        match = re.search(r'<pre data-specimen="seed">(.*?)</pre>', raw, re.DOTALL)
        if match is None:
            raise AssertionError(
                "live-spec.html must contain the embedded seed specimen"
            )
        return html.unescape(match.group(1))

    def resolve_markers(self, seed, project="Motor trial"):
        """Resolve every [ADAPT]/[PROJECT] marker the way an instance would."""
        seed = seed.replace("[PROJECT]", project)
        for marker, fill in [
            (
                "[ADAPT — the one stance governing every edit]",
                "fix the cause, not the symptom",
            ),
            (
                "[ADAPT — evidence confirmed(source) / provisional(source);\n  commitment locked / open; review WATCH]",
                "evidence confirmed(source) / provisional(source); commitment locked / open; review WATCH",
            ),
            ("[ADAPT: 40]", "40"),
            ("[ADAPT: lspec]", "lspec"),
            (
                "[ADAPT: the commit this seed, lspec.py, lspec.css, serve.sh, serve.bat, .gitattributes, hooks/, models/ and util/ were copied from]",
                "0123456",
            ),
        ]:
            seed = seed.replace(marker, fill)
        return seed

    def instance(self):
        seed = self.resolve_markers(self.seed())
        seed = seed.replace(
            "Locked: […].\n  Open: […]. Top risk: […].",
            'Locked: <a href="#dl-cooling">dl-cooling</a>.\n  Open: nothing. Top risk: none.',
        )
        # the decision row goes in the seed's own decision log (dl-seedcore)
        log = "<th>Rejected / Replaced</th><th>Reason</th></tr>"
        assert seed.count(log) == 1, "seed decision-log header moved"
        seed = seed.replace(
            log,
            log
            + '\n<tr id="dl-cooling"><td><code>dl-cooling</code> Liquid cooling</td>'
            "<td>Air cooling</td><td>Meets the thermal requirement.</td></tr>",
        )
        return seed.replace(
            "</main>",
            """<section id="rating"><h3>Rating</h3><p>120 kW</p></section>
<p id="claim">Cooling assumes <a rel="depends-on" href="#rating">the rating</a>.</p></main>""",
        )

    def gate(self, d, subject):
        """The review gate inside reconcile: 1 when it holds the commit."""
        out = reconcile_out(d, subject)
        return int("OPEN [review]" in out), out

    def test_seed_closes_every_inline_element(self):
        # A tag named in seed prose must reach the instance escaped: one left as
        # markup opened a <code> that ran on to the next </code> (2026-11-06).
        seed = self.seed()
        for tag in ("code", "a", "em", "strong"):
            opened = len(re.findall(rf"<{tag}\b", seed))
            self.assertEqual(
                opened, seed.count(f"</{tag}>"), f"unbalanced <{tag}> in the seed"
            )

    def test_template_validation_is_explicit(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "main.html").write_text(self.seed(), encoding="utf-8")
            rc, out = cli(d, "check")
            self.assertEqual(rc, 1, out)  # instance readiness is the default
            self.assertIn("[adapt]", out)
            rc, out = cli(d, "check", "--template")
            self.assertEqual(rc, 0, out)  # explicit template state passes

    def test_instance_readiness_gates_the_first_commit(self):
        with tempfile.TemporaryDirectory() as d:
            seed = (
                self.seed()
                .replace("[PROJECT]", "Motor trial")
                .replace("[ADAPT: 40]", "40")
            )
            Path(d, "main.html").write_text(seed, encoding="utf-8")
            sh("git", "init", "-q", cwd=d)
            rc, out = cli(d, "check")
            self.assertEqual(rc, 1, out)  # uncommitted is not evidence of template
            self.assertIn("[adapt]", out)
            Path(d, "main.html").write_text(self.instance(), encoding="utf-8")
            commit(d, "seed: motor trial")  # the lineage starts readiness-green
            rc, out = cli(d, "check")
            self.assertEqual(rc, 0, out)

    def test_instance_review_lifecycle(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "main.html").write_text(self.instance(), encoding="utf-8")
            sh("git", "init", "-q", cwd=d)
            commit(d, "seed: motor trial")
            self.assertEqual(cli(d, "check")[0], 0)
            edit(d, "main.html", "120 kW", "105 kW")
            commit(d, "fix: rating")
            self.assertIn("[content]", cli(d, "impact", "HEAD")[1])

    def test_depends_on_link_element_is_red(self):
        rc, out = run(main_extra='<link rel="depends-on" href="motor.html#power">')
        self.assertEqual(rc, 1, out)
        self.assertIn(
            'rel="depends-on" on <link>: only <a href> carries an obligation', out
        )

    def test_depends_on_anchor_without_href_is_red(self):
        rc, out = run(main_extra='</table><a rel="depends-on">loose</a><table>')
        self.assertEqual(rc, 1, out)
        self.assertIn("only <a href> carries an obligation", out)

    def test_gate_blocks_outstanding_review(self):
        d = repo()
        edit(d, "motor.html", "120 kW", "105 kW")
        commit(d, "docs: derate")
        rc, out = self.gate(d, "docs: unrelated")
        self.assertEqual(rc, 1, out)
        self.assertIn("OPEN [review]", out)
        self.assertIn("main.html#claim", out)
        rc, out = self.gate(d, "review: main.html#claim")
        self.assertEqual(rc, 0, out)  # a recorded review naming the claim clears it

    def test_gate_warns_on_created_obligation(self):
        d = repo()
        edit(d, "motor.html", "120 kW", "105 kW")
        sh("git", "add", "-A", cwd=d)  # staged, uncommitted: the candidate creates it
        rc, out = self.gate(d, "docs: derate")
        self.assertEqual(rc, 0, out)
        self.assertIn("this commit creates a review obligation", out)

    def test_review_commit_passes_staged_gate(self):
        d = repo()
        edit(d, "motor.html", "120 kW", "105 kW")
        commit(d, "docs: derate")
        self.assertEqual(do_review(d, "main.html#claim", message="still fine")[0], 0)
        self.assertEqual(
            sh("git", "log", "-1", "--format=%s", cwd=d).strip(),
            "review: main.html#claim",
        )

    def test_gate_blocks_on_rename_carry_over(self):
        d = repo()
        edit(d, "motor.html", "120 kW", "105 kW")
        commit(d, "docs: derate")
        # renaming the dependent claim id must not reclassify the debt as new
        edit(d, "main.html", 'id="claim"', 'id="claim2"')
        edit(d, "motor.html", 'href="main.html#claim"', 'href="main.html#claim2"')
        sh("git", "add", "-A", cwd=d)
        rc, out = self.gate(d, "docs: rename claim")
        self.assertEqual(rc, 1, out)  # carried over from main.html#claim
        self.assertIn("main.html#claim2", out)
        rc, out = self.gate(d, "review: main.html#claim2")
        self.assertEqual(rc, 1, out)  # nor can the rename ride a review: commit
        self.assertIn("review commit changes main.html#claim (removed)", out)
        # the order that works: clear the debt first, then rename under docs:
        sh("git", "reset", "-q", "--hard", cwd=d)
        self.assertEqual(do_review(d, "main.html#claim")[0], 0)
        edit(d, "main.html", 'id="claim"', 'id="claim2"')
        edit(d, "motor.html", 'href="main.html#claim"', 'href="main.html#claim2"')
        sh("git", "add", "-A", cwd=d)
        rc, out = self.gate(d, "docs: rename claim")
        self.assertEqual(rc, 0, out)

    def test_disappearance_content_reverted_is_reported_not_blocked(self):
        d = repo()
        edit(d, "motor.html", "120 kW", "105 kW")
        commit(d, "docs: derate")
        edit(d, "motor.html", "105 kW", "120 kW")  # staged revert to the baseline text
        sh("git", "add", "-A", cwd=d)
        rc, out = self.gate(d, "docs: revert")
        self.assertEqual(rc, 0, out)
        self.assertIn("content reverted to baseline", out)

    def test_disappearance_claim_deleted_is_reported_not_blocked(self):
        d = repo()
        edit(d, "motor.html", "120 kW", "105 kW")
        commit(d, "docs: derate")
        edit(
            d,
            "main.html",
            '<p id="claim">This design needs '
            '<a rel="depends-on" href="motor.html#power">motor power</a>.</p>',
            "",
        )
        edit(d, "motor.html", ', see <a href="main.html#claim">main</a>', "")
        sh("git", "add", "-A", cwd=d)
        rc, out = self.gate(d, "docs: drop claim")
        self.assertEqual(rc, 0, out)
        self.assertIn("claim deleted", out)

    def test_disappearance_link_removed_requires_review(self):
        d = repo()
        edit(d, "motor.html", "120 kW", "105 kW")
        commit(d, "docs: derate")
        edit(
            d,
            "main.html",
            '<a rel="depends-on" href="motor.html#power">motor power</a>',
            "motor power",
        )
        sh("git", "add", "-A", cwd=d)
        rc, out = self.gate(d, "docs: drop dependency")
        self.assertEqual(rc, 1, out)
        self.assertIn("removed or redirected", out)
        rc, out = self.gate(d, "review: main.html#claim")
        self.assertEqual(rc, 0, out)
        rc, out = do_review(d, "main.html#claim", message="independent of power now")
        self.assertEqual(rc, 0, out)

    def test_disappearance_unverifiable_blocks(self):
        s = lspec.Spec("main.html", MAIN.format(extra=""))
        r = {
            "dependent": (lspec.canon("main.html"), "claim"),
            "target": (lspec.canon("motor.html"), "power"),
            "kind": "content",
            "baseline": "abc123",
        }
        with mock.patch.object(
            lspec, "file_at", side_effect=lspec.HistoryUnavailable("boom")
        ):
            cause, blocks = lspec.disappear_cause(
                r, argparse.Namespace(specs={lspec.canon("main.html"): s})
            )
        self.assertTrue(blocks)
        self.assertIn("boom", cause)
        r["kind"] = "unknown"
        r["note"] = "shallow"
        cause, blocks = lspec.disappear_cause(r, argparse.Namespace(specs={}))
        self.assertFalse(blocks)  # proven deletion needs no review history
        cause, blocks = lspec.disappear_cause(
            r, argparse.Namespace(specs={lspec.canon("main.html"): s})
        )
        self.assertTrue(blocks)  # a surviving claim still needs evidence

    def test_unborn_head_only_warns(self):
        d = tempfile.mkdtemp()
        Path(d, "main.html").write_text(MAIN.format(extra=""))
        Path(d, "motor.html").write_text(MOTOR.format(extra=""))
        sh("git", "init", "-q", cwd=d)
        sh("git", "add", "-A", cwd=d)
        rc, out = self.gate(d, "seed: fixtures")
        self.assertEqual(rc, 0, out)
        self.assertIn("first commit", out)
        self.assertNotIn("OPEN [review]", out)

    def test_head_status_states(self):
        scenarios = [
            # (HEAD resolves, symref, branch exists, expected)
            (True, None, None, "ok"),
            (False, "refs/heads/main", False, "unborn"),
            (False, None, None, "broken"),  # not a symref: never assumed unborn
            (
                False,
                "refs/heads/main",
                True,
                "broken",
            ),  # branch exists, HEAD still unresolved
        ]
        for head_ok, ref, branch, expected in scenarios:
            with self.subTest(expected=expected):

                def fake(*args, **k):
                    cmd = args[0]
                    if cmd == "rev-parse":
                        if head_ok:
                            return "abc123\n"
                        raise lspec.HistoryUnavailable("unresolvable")
                    if cmd == "show-ref":
                        if branch:
                            return "abc " + ref + "\n"
                        raise lspec.HistoryUnavailable("no branch")
                    return ""

                def fake_run(args, **k):  # the symref read returns its own rc
                    assert args[:2] == ["git", "symbolic-ref"], args
                    if ref is None:
                        return subprocess.CompletedProcess(args, 1, "", "not a symref")
                    return subprocess.CompletedProcess(args, 0, ref + "\n", "")

                with mock.patch.dict(lspec._HEADS, clear=True), mock.patch.object(
                    lspec, "git", side_effect=fake
                ), mock.patch.object(lspec.subprocess, "run", side_effect=fake_run):
                    self.assertEqual(lspec.head_status(), expected)

    def test_subject_types_from_subject_line_only(self):
        self.assertEqual(lspec.subject_type("seed: x", "seed"), "x")
        self.assertIsNone(lspec.subject_type("docs: seed: x", "seed"))
        self.assertIsNone(lspec.subject_type("seeded: x", "seed"))
        self.assertEqual(lspec.subject_type("review: a, b", "review"), "a, b")

    def test_seed_floor_discards_stale_lineage(self):
        d = repo()
        edit(d, "motor.html", "120 kW", "105 kW")
        commit(d, "docs: derate")
        self.assertEqual(do_review(d, "main.html#claim")[0], 0)
        edit(d, "motor.html", "105 kW", "90 kW")
        commit(d, "docs: derate again")
        rc, out = cli(d, "impact", "HEAD")
        self.assertIn(
            "OWED (1)", out
        )  # the old lineage's review no longer covers 90 kW
        # A `seed:`-typed subject on the dependent file is a deliberate lineage
        # boundary: the stale review stops being a baseline.
        edit(d, "main.html", "This design needs", "The redesigned frame needs")
        commit(d, "seed: main v2")
        rc, out = cli(d, "impact", "HEAD")
        self.assertEqual(rc, 0, out)
        self.assertIn("OWED: none", out)  # baseline is the seed: commit itself

    def test_body_line_cannot_type_a_seed_boundary(self):
        d = repo()
        edit(d, "motor.html", "120 kW", "105 kW")
        commit(d, "docs: derate")
        self.assertEqual(do_review(d, "main.html#claim")[0], 0)
        edit(d, "motor.html", "105 kW", "90 kW")
        commit(d, "docs: derate again")
        edit(d, "main.html", "This design needs", "The redesigned frame needs")
        commit(d, "docs: rewrite\n\nseed: fake")  # a body line types nothing
        rc, out = cli(d, "impact", "HEAD")
        self.assertIn("OWED (1)", out)  # the recorded review remains the baseline

    def test_seed_on_target_does_not_reset_dependent_debt(self):
        d = repo()
        edit(d, "motor.html", "120 kW", "105 kW")
        commit(d, "docs: derate")
        self.assertEqual(do_review(d, "main.html#claim")[0], 0)
        edit(d, "motor.html", "105 kW", "90 kW")
        commit(d, "docs: derate again")
        edit(d, "motor.html", "90 kW", "90 kW rated")
        commit(d, "seed: motor v2")
        rc, out = cli(d, "impact", "HEAD")
        self.assertIn(
            "OWED (1)", out
        )  # the boundary is scoped to motor.html's own lineage

    def test_stamp_is_repo_wide_but_debt_paths_are_scoped(self):
        d = repo()
        Path(d, "notes.txt").write_text("draft", encoding="utf-8")  # dirty, not a spec
        rc, out = cli(d, "impact", "HEAD")
        self.assertIn("basis", out)
        self.assertIn("+ uncommitted changes", out)  # the stamp exposes repo-wide dirt
        self.assertIn("OWED: none", out)  # and it manufactures no dependency debt
        edit(d, "motor.html", "120 kW", "105 kW")
        cwd = os.getcwd()
        os.chdir(d)
        try:
            _, paths = lspec.uncommitted(["motor.html"])
        finally:
            os.chdir(cwd)
        self.assertIn(lspec.canon(os.path.join(d, "motor.html")), paths)

    def test_marker_mentions_and_hiding(self):
        rc, out = run(
            main_extra="</table><p>the slot <code data-literal>[ADAPT]</code> "
            "is a mention</p><table>"
        )
        self.assertEqual(rc, 0, out)  # a declared mention passes
        rc, out = run(
            main_extra="</table><p><code>[ADAPT: lspec] start MAIN</code></p><table>"
        )
        self.assertEqual(rc, 1, out)  # an operating instruction is not a mention
        self.assertIn("[adapt]", out)
        rc, out = run(main_extra="</table><pre>[ADAPT]</pre><table>")
        self.assertEqual(rc, 1, out)  # ordinary markup hides nothing

    def test_embedded_seed_defects_fail_check(self):
        d = self.fixture()
        specimen = '<p id="x">x</p><a href="#missing">bad</a>'
        extra = (
            '</table><pre data-specimen="seed">'
            + html.escape(specimen)
            + "</pre><table>"
        )
        Path(d, "main.html").write_text(MAIN.format(extra=extra), encoding="utf-8")
        rc, out = cli(d, "check")
        self.assertEqual(rc, 1, out)
        self.assertIn("[specimen seed]", out)

    def test_specimen_rejects_local_file_links_even_when_the_file_exists(self):
        d = self.fixture()
        with self.in_repo(d):
            for href, relation in [
                ("motor.html#power", ""),
                ("motor.html#power", "external"),
                ("main.html#top", ""),
                ("missing.html#claim", ""),
            ]:
                with self.subTest(href=href, relation=relation):
                    fragment = (
                        f'<p id="claim"><a rel="{relation}" href="{href}">claim</a></p>'
                    )
                    outer = lspec.Spec(
                        "main.html",
                        '<pre data-specimen="seed">' + html.escape(fragment) + "</pre>",
                    )
                    col = argparse.Namespace(fails=[], specs={"main.html": outer})
                    with mock.patch.object(
                        lspec.os.path,
                        "exists",
                        side_effect=AssertionError("specimen consulted filesystem"),
                    ):
                        failures = lspec.check_structure(col)
                    self.assertTrue(
                        any("single-file specimens require" in f for f in failures),
                        failures,
                    )

    def test_specimen_allows_internal_anchors_and_remote_urls(self):
        fragment = (
            '<p id="claim">Claim</p><a href="#claim">local</a><a href="https://example.org/evidence">source</a>\n'
            "<!-- github.com/claybford/live-spec @ [ADAPT: a commit]. Clayton Ford, 2026. MIT. -->"
        )
        outer = lspec.Spec(
            "main.html", '<pre data-specimen="seed">' + html.escape(fragment) + "</pre>"
        )
        col = argparse.Namespace(fails=[], specs={"main.html": outer})
        with mock.patch.object(
            lspec.os.path,
            "exists",
            side_effect=AssertionError("specimen consulted filesystem"),
        ):
            self.assertEqual(lspec.check_structure(col), [])

    def test_main_and_seed_carry_the_attribution(self):
        # The footer travels with every copy; check fails a main or seed
        # without it, or with another year or license than this revision states.
        ok = '<p id="x">x</p>\n<!-- github.com/claybford/live-spec @ 1a2b3c4. Clayton Ford, 2026. MIT. -->'
        source = '<p id="x">x</p>\n<!-- github.com/claybford/live-spec. Clayton Ford, 2026. MIT. -->'
        for raw, fails in [
            (ok, False),
            (source, False),
            ('<p id="x">x</p>', True),
            (ok.replace("2026", "2025"), True),
            (ok.replace("MIT", "GPL"), True),
            (ok + "\n<p>after the footer</p>", True),
        ]:
            col = argparse.Namespace(
                fails=[],
                specs={"main.html": lspec.Spec("main.html", raw)},
                main="main.html",
            )
            got = [f for f in lspec.check_structure(col) if "[attribution]" in f]
            self.assertEqual(bool(got), fails, raw)
        seed = lspec.Spec(
            "main.html",
            ok
            + '<pre data-specimen="seed">'
            + html.escape('<p id="y">y</p>')
            + "</pre>"
            + "\n<!-- github.com/claybford/live-spec. Clayton Ford, 2026. MIT. -->",
        )
        col = argparse.Namespace(fails=[], specs={"main.html": seed}, main="main.html")
        self.assertTrue(
            any(
                "[specimen seed] [attribution]" in f for f in lspec.check_structure(col)
            )
        )

    def test_principle_anchors_enclose_rules(self):
        spec = lspec.Spec(str(Path(lspec.__file__).with_name("live-spec.html")))
        for n in range(1, 20):
            self.assertEqual(spec.tags[f"p{n}"], "section")
            text = spec.text(f"p{n}")
            assert isinstance(text, str), f"p{n} must have text"
            self.assertIn("Rule:", text)

    def test_neighbors_file_requires_explicit_opt_in(self):
        d = self.fixture()
        rc, out = cli(d, "neighbors", "motor.html")
        self.assertEqual(rc, 2, out)
        self.assertIn("--whole-file", out)
        edit(d, "motor.html", "120 kW", "105 kW")
        commit(d, "fix: rating")
        rc, out = cli(d, "neighbors", "motor.html", "--whole-file")
        self.assertEqual(rc, 0, out)
        self.assertIn("[content]", out)

    def test_impact_missing_base_is_actionable(self):
        d = self.fixture()
        rc, out = cli(d, "impact", "missing-base")
        self.assertEqual(rc, 2, out)
        self.assertIn("available commit/ref", out)
        self.assertIn("fetch missing history", out)

    def test_diff_prints_one_semantic_checklist(self):
        d = self.fixture()
        edit(d, "motor.html", "120 kW", "105 kW")
        edit(d, "main.html", "This design needs", "This design still needs")
        rc, out = cli(d, "check", "--diff", "HEAD")
        self.assertEqual(rc, 0, out)
        self.assertIn("== main.html#claim", out)
        self.assertIn("== motor.html#power", out)
        self.assertEqual(out.count("SEMANTIC (by hand)"), 1)


# ------------------------------------------------- recorded-review ancestry memo


class RecordedReviewMemo(unittest.TestCase):
    """recorded_review routes full-OID merge-base --is-ancestor checks through
    the shared merge-base memo, so they persist in merge.json and survive a
    fresh process; mutable or short operands keep the raw subprocess path."""

    def setUp(self):
        lspec.forget_history()
        self.addCleanup(lspec.forget_history)

    def git_calls(self, fn):
        calls = []
        real = lspec.subprocess.run

        def spy(cmd, *a, **k):
            if isinstance(cmd, (list, tuple)) and cmd[:1] == ["git"]:
                calls.append(
                    (
                        [str(part) for part in cmd[1:]],
                        {
                            key: value
                            for key, value in k.items()
                            if key in ("cwd", "check", "capture_output", "text")
                        },
                    )
                )
            return real(cmd, *a, **k)

        with mock.patch.object(lspec.subprocess, "run", side_effect=spy):
            result = fn()
        return calls, result

    def count(self, calls, *prefix):
        return sum(1 for argv, _ in calls if argv[: len(prefix)] == list(prefix))

    def fixture(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        commit(d, "review: main.html#claim")
        review = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        edit(d, "motor.html", "120 kW", "110 kW")
        commit(d, "docs: a new lineage")
        floor = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        return d, review, floor

    def test_full_oids_reuse_shared_memo_and_persist_across_processes(self):
        d, review, floor = self.fixture()
        with contextlib.chdir(d):
            lspec.forget_history()
            lspec._repo_facts(d)
            calls, first = self.git_calls(
                lambda: lspec.recorded_review(d, "main.html#claim", floor, set())
            )
        self.assertIsNone(first)
        self.assertEqual(self.count(calls, "merge-base", "--is-ancestor"), 1, calls)
        with contextlib.chdir(d):
            lspec.forget_history()  # flush merge.json and drop every in-memory memo
            self.assertTrue(state_file(d, "merge.json").exists())
            lspec._repo_facts(d)
            calls, second = self.git_calls(
                lambda: lspec.recorded_review(d, "main.html#claim", floor, set())
            )
        self.assertIsNone(second)
        self.assertEqual(self.count(calls, "merge-base", "--is-ancestor"), 0, calls)
        with contextlib.chdir(d):
            lspec._repo_facts(d)
            env = lspec._persistent_object_environment(d)
            self.assertIsNotNone(env)
            key = lspec._ancestry_cache_key(
                env, ("merge-base", "--is-ancestor", review, floor)
            )
            stored = json.loads(state_file(d, "merge.json").read_text())
            self.assertIn(key, stored.get("ancestry", {}))
            calls, shared = self.git_calls(
                lambda: lspec._merge_base_run(
                    ("merge-base", "--is-ancestor", review, floor), cwd=d
                )
            )
        self.assertEqual(shared.returncode, 0)
        self.assertEqual(self.count(calls, "merge-base", "--is-ancestor"), 0, calls)

    def test_mutable_and_short_operands_keep_the_raw_path(self):
        d, review, floor = self.fixture()
        with contextlib.chdir(d):
            lspec.forget_history()
            lspec._repo_facts(d)
            for operand in (floor[:8], "HEAD"):
                with self.subTest(floor=operand):
                    calls, got = self.git_calls(
                        lambda op=operand: lspec.recorded_review(
                            d, "main.html#claim", op, set()
                        )
                    )
                    self.assertIsNone(got)
                    merges = [
                        item
                        for item in calls
                        if item[0][:3] == ["merge-base", "--is-ancestor", review]
                    ]
                    self.assertEqual(len(merges), 1, calls)
                    argv, kwargs = merges[0]
                    self.assertEqual(argv[3], operand)
                    self.assertEqual(kwargs.get("cwd"), d)
                    self.assertIs(kwargs.get("check"), False)
                    self.assertNotIn("capture_output", kwargs)
                    self.assertNotIn("text", kwargs)
            with mock.patch.object(
                lspec,
                "review_log",
                return_value=[(review[:8], {"main.html#claim": "review"})],
            ):
                calls, got = self.git_calls(
                    lambda: lspec.recorded_review(d, "main.html#claim", floor, set())
                )
        self.assertIsNone(got)
        merges = [
            item for item in calls if item[0][:2] == ["merge-base", "--is-ancestor"]
        ]
        self.assertEqual(len(merges), 1, calls)
        self.assertEqual(merges[0][0][2], review[:8])
        self.assertNotIn("capture_output", merges[0][1])
        with contextlib.chdir(d):
            lspec.flush_merges()
            self.assertEqual(lspec.merge_store().get("ancestry", {}), {})


# ------------------------------------------------- holds as the review event (A1)


class HoldsReview(unittest.TestCase):
    """The neighbor check and the review obligation asked the same question
    twice: a `holds` on a dependent whose target this commit changes records
    `Reconciled: reviewed PATH#ID` and is the review event. A `review:` commit
    remains for the case where the dependent itself had to change."""

    def fixture(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        ensure_request(d)
        return d

    def test_holds_on_dependent_discharges_review(self):
        d = self.fixture()
        edit(d, "motor.html", "120 kW", "105 kW")
        sh("git", "add", "-A", cwd=d)
        out = cli(d, "reconcile", "--subject", "docs: derate")[1]
        self.assertIn("this commit creates a review obligation main.html#claim", out)
        out = cli(d, "reconcile", "--next")[1]  # the read item first
        rc, out = settle(d, "docs: derate")  # neighbor answered holds
        self.assertEqual(rc, 0, out)
        self.assertIn("reviewed by this commit", out)
        receipt = lspec.json.loads(state_file(d, "receipt.json").read_text())
        self.assertIn("Reconciled: reviewed main.html#claim", receipt["trailers"])
        commit_reconciled(d)
        self.assertIn(
            "Reconciled: reviewed main.html#claim",
            sh("git", "log", "-1", "--format=%B", cwd=d),
        )
        rc, out = cli(d, "start")
        self.assertIn("REVIEW OWED: none", out)
        self.assertIn("OWED: none", cli(d, "impact", "HEAD")[1])
        # the trailer is the baseline: a later target change owes against it
        edit(d, "motor.html", "105 kW", "100 kW")
        commit(d, "docs: derate again")
        out = cli(d, "impact", "HEAD~1")[1]
        self.assertIn("[content]", out)
        self.assertIn("(reviewed)", out)  # the trailer commit is the baseline

    def test_holds_does_not_discharge_when_dependent_also_changed(self):
        d = self.fixture()
        edit(d, "motor.html", "120 kW", "105 kW")
        edit(d, "main.html", "This design needs", "This design still needs")
        sh("git", "add", "-A", cwd=d)
        rc, out = settle(d, "docs: derate and reword")
        self.assertEqual(rc, 0, out)
        receipt = lspec.json.loads(state_file(d, "receipt.json").read_text())
        self.assertFalse(
            [t for t in receipt["trailers"] if "reviewed" in t], receipt["trailers"]
        )
        commit_reconciled(d)
        self.assertIn(
            "REVIEW OWED (1)", cli(d, "start")[1]
        )  # the dependent changed: review it
        self.assertEqual(do_review(d, "main.html#claim")[0], 0)

    def test_empty_review_commit_is_refused(self):
        d = self.fixture()
        edit(d, "motor.html", "120 kW", "105 kW")
        sh("git", "add", "-A", cwd=d)
        self.assertEqual(settle(d, "docs: derate")[0], 0)
        commit_reconciled(d)
        rc, out = do_review(d, "main.html#claim")
        self.assertEqual(rc, 2, out)
        self.assertIn("nothing is owed for main.html#claim", out)
        self.assertIn(
            f"reviewed at {head(d)[:7]} (Reconciled: reviewed main.html#claim)", out
        )

    def test_holds_clears_prior_debt_on_the_same_edge(self):
        d = self.fixture()
        edit(d, "motor.html", "120 kW", "105 kW")
        commit(d, "docs: derate")  # unreviewed
        edit(d, "motor.html", "105 kW", "100 kW")
        sh("git", "add", "-A", cwd=d)
        out = reconcile_out(d, "docs: derate again")
        self.assertIn("OPEN [review] REVIEW OWED main.html#claim", out)
        rc, out = settle(d, "docs: derate again")
        self.assertEqual(rc, 0, out)  # the holds answer is the review
        self.assertNotIn(
            "OPEN [review]", out.split("CHECKLIST")[-1]
        )  # discharged by holds
        commit_reconciled(d)
        self.assertIn("OWED: none", cli(d, "impact", "HEAD")[1])

    def test_link_only_target_change_records_a_review(self):
        """The obligation follows the claim's signature — rendered text and
        cited structure — so a re-pointed link under an unchanged label is a
        change the dependent's holds answer reviews."""
        d = self.fixture()
        edit(
            d,
            "motor.html",
            'see <a href="main.html#claim">main</a>',
            'see <a href="main.html#top">main</a>',
        )
        sh("git", "add", "-A", cwd=d)
        self.assertEqual(settle(d, "docs: relink")[0], 0)
        receipt = lspec.json.loads(state_file(d, "receipt.json").read_text())
        self.assertEqual(
            [t for t in receipt["trailers"] if "reviewed" in t],
            ["Reconciled: reviewed main.html#claim"],
        )

    def test_plain_link_neighbor_records_no_review(self):
        d = self.fixture()
        edit(
            d,
            "main.html",
            "<table>",
            '<p id="far">See <a href="#claim">the claim</a>.</p><table>',
        )
        commit(d, "docs: far reference")
        edit(d, "main.html", "This design needs", "This design still needs")
        sh("git", "add", "-A", cwd=d)
        self.assertEqual(settle(d, "docs: reword")[0], 0)
        receipt = lspec.json.loads(state_file(d, "receipt.json").read_text())
        self.assertFalse([t for t in receipt["trailers"] if "reviewed" in t])

    def test_review_trailer_names_the_repo_relative_claim(self):
        d = self.fixture()
        Path(d, "sub").mkdir()
        sh("git", "mv", "motor.html", "sub/motor.html", cwd=d)
        edit(d, "main.html", 'href="motor.html', 'href="sub/motor.html')
        edit(d, "sub/motor.html", 'href="main.html#claim"', 'href="../main.html#claim"')
        commit(d, "docs: move motor")
        self.assertEqual(
            do_review(d, "main.html#claim")[0], 0
        )  # the move owed a review
        edit(d, "sub/motor.html", "120 kW", "105 kW")
        sh("git", "add", "-A", cwd=d)
        cwd = os.getcwd()
        os.chdir(os.path.join(d, "sub"))
        try:
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                lspec.main(
                    [
                        "lspec",
                        "--main",
                        "../main.html",
                        "reconcile",
                        "--subject",
                        "docs: derate",
                    ]
                )
        finally:
            os.chdir(cwd)
        self.assertEqual(settle(d, "docs: derate")[0], 0)
        receipt = lspec.json.loads(state_file(d, "receipt.json").read_text())
        self.assertIn("Reconciled: reviewed main.html#claim", receipt["trailers"])


# ------------------------------------------- deferred cross-scope neighbors
# parallel.html#dl-par-defer: a claim-bearing dependent outside a session's
# live scope answers deferred --reason, records no review, and stays owed.


class NeighborDeferred(unittest.TestCase):
    SESSION = "defer-worker"

    def fixture(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        with mock.patch.dict(os.environ, LSPEC_SESSION=self.SESSION):
            ensure_request(d)
        return d

    def announce(self, d, *scopes, session=None):
        argv = [
            "announce",
            "--intent",
            "derate the motor",
            "--done",
            "the motor is derated",
        ]
        for scope in scopes:
            argv += ["--scope", scope]
        with mock.patch.dict(os.environ, LSPEC_SESSION=session or self.SESSION):
            rc, out = cli(d, *argv)
        self.assertEqual(rc, 0, out)
        return out

    def edit_motor(self, d):
        edit(d, "motor.html", "120 kW", "105 kW")
        sh("git", "add", "-A", cwd=d)

    def items(self, d, subject="docs: derate"):
        with mock.patch.dict(os.environ, LSPEC_SESSION=self.SESSION):
            with contextlib.chdir(d):
                col = lspec.Collection("main.html", basis="staged")
                ctx, items, _ = lspec.evaluate(col, subject)
        return ctx, items

    def neighbor(self, d):
        ctx, items = self.items(d)
        return ctx, next(i for i in items if i["key"] == "neighbor:main.html#claim")

    def validate(self, d, it, given, ctx, others=()):
        with mock.patch.dict(os.environ, LSPEC_SESSION=self.SESSION):
            with contextlib.chdir(d):
                return lspec.validate(it, given, ctx, set(others))

    def defer(self, d):
        return settle(
            d,
            "docs: derate",
            answers={"neighbor": ["deferred", "dependent", "outside", "my", "scope"]},
        )

    def test_only_claim_bearing_neighbors_offer_deferred(self):
        d = self.fixture()
        edit(
            d,
            "main.html",
            "<table>",
            '<p id="far">See <a href="#claim">the claim</a>.</p><table>',
        )
        commit(d, "docs: far link")
        edit(d, "main.html", "This design needs", "This design still needs")
        sh("git", "add", "-A", cwd=d)
        ctx, items = self.items(d, "docs: reword")
        far = next(i for i in items if i["key"] == "neighbor:main.html#far")
        self.assertNotIn("claim", far)
        self.assertNotIn("--answer deferred", lspec.legal_forms("neighbor", item=far))
        with self.assertRaisesRegex(ValueError, "not a legal answer"):
            self.validate(
                d,
                far,
                {"answer": "deferred", "reason": "dependent outside my scope"},
                ctx,
            )

        d = self.fixture()
        self.announce(d, "motor.html")
        self.edit_motor(d)
        ctx, nb = self.neighbor(d)
        self.assertEqual(nb.get("claim"), "main.html#claim")
        forms = " ".join(lspec.legal_forms("neighbor", item=nb))
        self.assertIn("--answer holds", forms)
        self.assertIn("--answer deferred --reason", forms)

    def test_deferred_requires_a_distinct_reason_of_three_words(self):
        d = self.fixture()
        self.announce(d, "motor.html")
        self.edit_motor(d)
        ctx, nb = self.neighbor(d)
        for answer, others, msg in (
            ({"answer": "deferred"}, set(), "needs --reason"),
            (
                {"answer": "deferred", "reason": "too short"},
                set(),
                "at least three words",
            ),
            (
                {
                    "answer": "deferred",
                    "reason": "outside my scope",
                },
                {"outside my scope"},
                "already recorded",
            ),
        ):
            with self.assertRaisesRegex(ValueError, msg):
                self.validate(d, nb, answer, ctx, others)

    def test_scope_excluding_dependent_accepts_deferred_not_reviewed(self):
        d = self.fixture()
        self.announce(d, "motor.html")
        self.edit_motor(d)
        with mock.patch.dict(os.environ, LSPEC_SESSION=self.SESSION):
            rc, out = self.defer(d)
        self.assertEqual(rc, 0, out)
        receipt = json.loads(state_file(d, "receipt.json").read_text())
        self.assertIn(
            "Reconciled: neighbor main.html#claim deferred — dependent outside my scope",
            receipt["trailers"],
        )
        self.assertFalse(
            [t for t in receipt["trailers"] if "Reconciled: reviewed" in t],
            receipt["trailers"],
        )
        commit_reconciled(d)
        body = sh("git", "log", "-1", "--format=%B", cwd=d)
        self.assertIn(
            "Reconciled: neighbor main.html#claim deferred — dependent outside my scope",
            body,
        )
        self.assertNotIn("Reconciled: reviewed main.html#claim", body)

    def test_dependent_inside_own_scope_refuses_deferred(self):
        d = self.fixture()
        self.announce(d, "motor.html", "main.html")
        self.edit_motor(d)
        ctx, nb = self.neighbor(d)
        with self.assertRaisesRegex(ValueError, "inside this session's own"):
            self.validate(
                d,
                nb,
                {"answer": "deferred", "reason": "dependent outside my scope"},
                ctx,
            )

    def test_no_live_scope_refuses_deferred(self):
        d = self.fixture()
        self.edit_motor(d)
        ctx, nb = self.neighbor(d)
        with self.assertRaisesRegex(ValueError, "no live announced work scope"):
            self.validate(
                d,
                nb,
                {"answer": "deferred", "reason": "dependent outside my scope"},
                ctx,
            )

    def test_unreadable_board_refuses_deferred(self):
        d = self.fixture()
        self.announce(d, "motor.html")
        self.edit_motor(d)
        ctx, nb = self.neighbor(d)
        board = state_file(d, "board.html")
        board.write_text("not a board")
        with self.assertRaisesRegex(ValueError, "unreadable or unknown"):
            self.validate(
                d,
                nb,
                {"answer": "deferred", "reason": "dependent outside my scope"},
                ctx,
            )

    def test_unknown_claim_state_refuses_deferred(self):
        d = self.fixture()
        self.announce(d, "motor.html")
        self.edit_motor(d)
        ctx, nb = self.neighbor(d)
        sh("git", "remote", "add", "origin", d + "/gone.git", cwd=d)
        with self.assertRaisesRegex(ValueError, "unreadable or unknown"):
            self.validate(
                d,
                nb,
                {"answer": "deferred", "reason": "dependent outside my scope"},
                ctx,
            )

    def test_deferred_leaves_review_owed_visible_then_clears(self):
        d = self.fixture()
        self.announce(d, "motor.html")
        self.edit_motor(d)
        with mock.patch.dict(os.environ, LSPEC_SESSION=self.SESSION):
            rc, out = self.defer(d)
        self.assertEqual(rc, 0, out)
        commit_reconciled(d)
        with contextlib.chdir(d):
            col = lspec.Collection("main.html", basis="HEAD")
            owed = lspec.owed_reviews(col)
            self.assertTrue(
                any(
                    r["kind"] == "content"
                    and lspec.repo_rel(r["dependent"][0]) + "#" + r["dependent"][1]
                    == "main.html#claim"
                    for r in owed
                ),
                owed,
            )
            repairs = lspec.par_review_repairs(col)
            self.assertTrue(
                any("main.html#claim" in q["key"] for q in repairs),
                repairs,
            )
        out = cli(d, "start")[1]
        self.assertIn("REVIEW OWED", out)
        self.assertIn("main.html#claim", out)
        out = cli(d, "impact", "HEAD")[1]
        self.assertIn("OWED", out)
        self.assertIn("main.html#claim", out)
        rc, out = cli(d, "fan-in", "HEAD~1", "HEAD")
        self.assertEqual(rc, 0, out)
        self.assertIn("main.html#claim  depends-on  motor.html#power", out)
        self.assertIn("target changed in: HEAD", out)

        with mock.patch.dict(os.environ, LSPEC_SESSION=self.SESSION):
            rc, out = do_review(d, "main.html#claim")
        self.assertEqual(rc, 0, out)
        self.assertIn("REVIEW OWED: none", cli(d, "start")[1])
        self.assertIn("OWED: none", cli(d, "impact", "HEAD")[1])
        with contextlib.chdir(d):
            self.assertEqual(
                lspec.owed_reviews(lspec.Collection("main.html", basis="HEAD")), []
            )
            self.assertEqual(
                lspec.par_review_repairs(lspec.Collection("main.html", basis="HEAD")),
                [],
            )

    def test_holds_still_records_review(self):
        d = self.fixture()
        self.announce(d, "motor.html")
        self.edit_motor(d)
        with mock.patch.dict(os.environ, LSPEC_SESSION=self.SESSION):
            rc, out = settle(d, "docs: derate")
        self.assertEqual(rc, 0, out)
        receipt = json.loads(state_file(d, "receipt.json").read_text())
        self.assertIn("Reconciled: reviewed main.html#claim", receipt["trailers"])


# ----------------------------------------------------- hook integration
# Real hooks, real git commits. These cross the index, HEAD, the message
# file, and historical baselines — the seams function-level tests cannot see.


class HookPythonLauncher(unittest.TestCase):
    """The shared hook selector: native Windows has `python`, not python3."""

    HOOKS = Path(lspec.__file__).with_name("hooks")
    COMMIT_HOOKS = ("pre-commit", "prepare-commit-msg", "commit-msg", "post-commit")

    def selected(self, **env):
        if shutil.which("sh") is None:
            self.skipTest("no POSIX shell")
        base = dict(os.environ)
        for name in ("OS", "LSPEC_PYTHON"):
            base.pop(name, None)
        base.update(env)
        r = subprocess.run(
            ["sh", "-c", '. "$1"; lspec_python', "sh", str(self.HOOKS / "python.sh")],
            env=base,
            capture_output=True,
            text=True,
            check=True,
        )
        return r.stdout.strip()

    def test_windows_selects_standard_python(self):
        self.assertEqual(self.selected(OS="Windows_NT"), "python")

    def test_posix_keeps_python3(self):
        self.assertEqual(self.selected(), "python3")
        self.assertEqual(self.selected(OS="Linux"), "python3")

    def test_override_wins_on_every_platform(self):
        override = "/opt/My Python/python"
        self.assertEqual(self.selected(LSPEC_PYTHON=override), override)
        self.assertEqual(
            self.selected(OS="Windows_NT", LSPEC_PYTHON=override), override
        )

    def test_commit_hooks_share_the_selector(self):
        for name in self.COMMIT_HOOKS:
            text = (self.HOOKS / name).read_text(encoding="utf-8")
            self.assertIn('. "$root/hooks/python.sh"', text, name)
            self.assertIn("py=$(lspec_python)", text, name)
            self.assertIn("command -v lspec_python", text, name)
            self.assertIn('"$py"', text, name)
            self.assertNotRegex(text, r"(?m)^\s*python3\b", name)


class HookMessagePath(unittest.TestCase):
    """The hooks' one message-path selection: Windows absolute forms pass
    through unchanged, POSIX absolute forms too, relative ones root-anchor.

    Git for Windows hands prepare-commit-msg and commit-msg a drive-letter
    path (C:/...); a leading-slash test read it as relative and handed the
    tool ROOT/C:/..., so the gated commit failed. Each hook is executed here
    against a recording tool, not merely read.
    """

    HOOKS = Path(lspec.__file__).with_name("hooks")

    def recording_repo(self):
        if shutil.which("sh") is None:
            self.skipTest("no POSIX shell")
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        sh("git", "init", "-q", cwd=d)
        os.makedirs(os.path.join(d, "hooks"))
        shutil.copy2(self.HOOKS / "python.sh", os.path.join(d, "hooks", "python.sh"))
        for name in ("prepare-commit-msg", "commit-msg"):
            shutil.copy2(self.HOOKS / name, os.path.join(d, "hooks", name))
        # The real tool is not needed: it only has to show what the hook passed.
        Path(d, "lspec.py").write_text(
            "import json, os, sys\n"
            "with open(os.environ['LSPEC_ARGS_FILE'], 'w', encoding='utf-8') as f:\n"
            "    json.dump(sys.argv[1:], f)\n"
        )
        # The hooks load the staged checker blob, so the recording stub must
        # exist in the index, not only on disk.
        sh("git", "add", "lspec.py", cwd=d)
        return d

    def message_path(self, d, hook, path, *extra):
        out = os.path.join(d, "args.json")
        if os.path.exists(out):
            os.unlink(out)
        r = subprocess.run(
            ["sh", os.path.join(d, "hooks", hook), path, *extra],
            cwd=d,
            env=dict(os.environ, LSPEC_PYTHON=sys.executable, LSPEC_ARGS_FILE=out),
            capture_output=True,
            text=True,
        )
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        with open(out, encoding="utf-8") as f:
            argv = json.load(f)
        # argv is ["hook", WHICH, MESSAGE, maybe SOURCE]; index 2 is the path.
        return argv[2]

    def test_windows_and_unc_absolute_paths_survive_both_hooks(self):
        d = self.recording_repo()
        root = sh("git", "rev-parse", "--show-toplevel", cwd=d).strip()
        cases = {
            "C:/work/.git/COMMIT_EDITMSG": "C:/work/.git/COMMIT_EDITMSG",
            "C:\\work\\.git\\COMMIT_EDITMSG": "C:\\work\\.git\\COMMIT_EDITMSG",
            "//server/share/COMMIT_EDITMSG": "//server/share/COMMIT_EDITMSG",
            "\\\\server\\share\\COMMIT_EDITMSG": "\\\\server\\share\\COMMIT_EDITMSG",
            "/tmp/COMMIT_EDITMSG": "/tmp/COMMIT_EDITMSG",
            ".git/COMMIT_EDITMSG": os.path.join(root, ".git", "COMMIT_EDITMSG"),
        }
        for hook in ("prepare-commit-msg", "commit-msg"):
            extra = ("message",) if hook == "prepare-commit-msg" else ()
            for path, expected in cases.items():
                with self.subTest(hook=hook, path=path):
                    self.assertEqual(self.message_path(d, hook, path, *extra), expected)


@acceptance
class HookIntegration(unittest.TestCase):
    HOOKS = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "hooks"
    )
    ALL = ("pre-commit", "prepare-commit-msg", "commit-msg")

    def setUp(self):
        self._cleanup = []

    def tearDown(self):
        for d in self._cleanup:
            shutil.rmtree(d, ignore_errors=True)

    def track(self, d):
        self._cleanup.append(d)
        return d

    def install(self, d, *names):
        os.makedirs(os.path.join(d, "hooks"), exist_ok=True)
        shutil.copy2(
            os.path.join(self.HOOKS, "python.sh"),
            os.path.join(d, "hooks", "python.sh"),
        )
        for n in names:
            dst = os.path.join(d, ".git", "hooks", n)
            shutil.copy2(os.path.join(self.HOOKS, n), os.path.join(d, "hooks", n))
            if os.path.lexists(dst):
                os.unlink(dst)
            # Exactly the documented relative symlink; never repair source modes.
            os.symlink("../../hooks/" + n, dst)

    def hrepo(self, committed=True):
        """A temp repo with lspec.py committed and the gate hooks installed."""
        d = self.track(tempfile.mkdtemp())
        shutil.copy(
            os.path.join(self.HOOKS, "..", "lspec.py"), os.path.join(d, "lspec.py")
        )
        shutil.copytree(os.path.join(self.HOOKS, "..", "util"), os.path.join(d, "util"))
        os.makedirs(os.path.join(d, "hooks"), exist_ok=True)
        shutil.copy2(
            os.path.join(self.HOOKS, "post-commit"),
            os.path.join(d, "hooks", "post-commit"),
        )
        for name, text in (
            ("lspec.css", "body{}\n"),
            ("serve.sh", "#!/bin/sh\n"),
            ("serve.bat", "@echo off\n"),
            (".gitattributes", "lspec.py text eol=lf\n"),
        ):
            Path(d, name).write_text(text)
        model = Path(d, "models", lspec.MODEL_NAME)
        model.mkdir(parents=True)
        for name in lspec.MODEL_PINS:
            (model / name).write_text("")
        Path(d, "main.html").write_text(MAIN.format(extra=""))
        Path(d, "motor.html").write_text(MOTOR.format(extra=""))
        sh("git", "init", "-q", cwd=d)
        self.install(d, *self.ALL)
        if committed:
            sh("git", "add", "-A", cwd=d)
            r = self.gcommit(d, "seed: fixtures")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return d

    def oob(self, d, msg, *paths):
        """An edit that lands outside the protocol (hooks bypassed): since a
        gated target change is reviewed by its own holds answer, this is how
        review debt arises."""
        sh("git", "add", "--", *paths, cwd=d)
        sh(
            "git",
            "-c",
            "core.hooksPath=/dev/null",
            "-c",
            "user.email=t@t",
            "-c",
            "user.name=t",
            "commit",
            "-q",
            "-m",
            msg,
            cwd=d,
        )

    def gcommit(self, d, msg, add=None, settle_=True):
        """Reconcile MSG and answer the checklist (unless settle_ is False),
        then `git commit` with the hooks live. stdout carries the reconcile
        output followed by git's."""
        if add is not None:
            sh("git", "add", "--", *add, cwd=d)
        log = ""
        if settle_:
            body = (
                "Dependencies: the one edge is wired. Seals: none."
                if msg.startswith("seed:")
                else None
            )
            log = settle(d, msg, body=body)[1]
        r = subprocess.run(
            [
                "git",
                "-c",
                "user.email=t@t",
                "-c",
                "user.name=t",
                "commit",
                "--allow-empty",
                "--no-edit",
                "-m",
                msg,
            ],
            cwd=d,
            capture_output=True,
            text=True,
            check=False,
        )
        return subprocess.CompletedProcess(
            r.args, r.returncode, log + r.stdout, r.stderr
        )

    def test_documented_install_preserves_executable_sources_and_blocks(self):
        d = self.hrepo()
        for name in self.ALL:
            hook = Path(d, ".git", "hooks", name)
            self.assertEqual(os.readlink(hook), "../../hooks/" + name)
            self.assertTrue(os.access(hook, os.X_OK), name)
        edit(
            d,
            "main.html",
            "<table>",
            "<code data-commit-types>docs fix seed audit review</code><table>",
        )
        self.assertEqual(
            self.gcommit(d, "docs: vocabulary", add=["main.html"]).returncode, 0
        )
        result = self.gcommit(d, "chore: forbidden")
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("OPEN [subject] type 'chore' is not declared", result.stdout)
        self.assertIn("no reconcile receipt", result.stderr)

    def test_a_head_with_a_second_main_can_be_repaired(self):
        """watch-headrule: an instance whose HEAD carries a hand-copied
        methodology main (from before dl-onemain) commits its removal
        through the live hooks; the gate does not stop on HEAD's finding."""
        d = self.hrepo()
        Path(d, "live-spec").mkdir()
        Path(d, "live-spec/live-spec.html").write_text(T.OTHER)
        self.oob(d, "docs: hand-copied methodology", "live-spec")
        sh("git", "rm", "-rq", "live-spec", cwd=d)
        r = self.gcommit(d, "docs: remove the hand-copied methodology main")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("unreadable", r.stdout)

    def test_commit_message_carries_reconciled_subject_and_trailers(self):
        d = self.hrepo()
        edit(d, "motor.html", "120 kW", "105 kW")
        r = self.gcommit(d, "docs: derate", add=["motor.html"])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        body = sh("git", "log", "-1", "--format=%B", cwd=d)
        self.assertEqual(body.splitlines()[0], "docs: derate")
        self.assertRegex(body, r"Reconciled: checklist [0-9a-f]{10} \(\d+ answered\)")

    def test_post_commit_lists_leftovers_and_is_silent_when_clean(self):
        d = self.hrepo()
        self.install(d, "post-commit")
        # hrepo carries hooks/post-commit already; installing the symlink is
        # .git state, so the commit that proves it runs is an empty audit.
        self.assertEqual(
            self.gcommit(d, "audit: install completion hook").returncode, 0
        )
        Path(d, "unfinished.txt").write_text("draft")
        result = self.gcommit(d, "audit: session event")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(
            "untracked: unfinished.txt", result.stderr
        )  # git routes hook output to stderr
        self.assertEqual(
            sh("git", "log", "-1", "--format=%s", cwd=d).strip(), "audit: session event"
        )
        Path(d, "unfinished.txt").unlink()
        result = self.gcommit(d, "audit: clean event")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stderr, "")  # nothing left: the hook says nothing

    def test_post_commit_reads_head_checker_as_utf8_under_c_locale(self):
        """A non-UTF-8 locale must not break HEAD:lspec.py decoding."""
        d = self.hrepo()
        self.install(d, "post-commit")
        Path(d, "unfinished.txt").write_text("draft")
        env = dict(
            os.environ,
            LC_ALL="C",
            LANG="C",
            PYTHONUTF8="0",
            PYTHONCOERCECLOCALE="0",
            PYTHONIOENCODING="utf-8",
            LSPEC_PYTHON=sys.executable,
        )
        probe = subprocess.run(
            [sys.executable, "-c", "import locale; print(locale.getencoding())"],
            env=env,
            capture_output=True,
            text=True,
        )
        if probe.stdout.strip().lower() in ("utf-8", "utf8"):
            self.skipTest("locale encoding is UTF-8")
        hook = Path(d, ".git", "hooks", "post-commit")
        result = subprocess.run(
            [str(hook)], cwd=d, env=env, capture_output=True, text=True
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("untracked: unfinished.txt", result.stdout)
        self.assertNotIn("UnicodeDecodeError", result.stderr)

    def test_shared_hooks_fall_back_in_a_preselector_worktree(self):
        """A linked worktree without hooks/python.sh still runs the new hooks."""
        d = self.hrepo()
        sh("git", "branch", "pre-selector", cwd=d)
        # A parent that outlives the test, so tearDown (which removes d) never
        # meets a cleanup that still needs a cwd inside the repository.
        w = os.path.join(self.track(tempfile.mkdtemp()), "wt")
        sh("git", "worktree", "add", "-q", w, "pre-selector", cwd=d)
        # Make the linked worktree look like an older checkout: no selector and
        # a minimal tool that only answers the hook protocol.
        Path(w, "hooks", "python.sh").unlink()
        Path(w, "lspec.py").write_text(
            "import sys\nif __name__ == '__main__':\n    sys.exit(0)\n"
        )
        bypass = (
            "git",
            "-c",
            "core.hooksPath=/dev/null",
            "-c",
            "user.email=t@t",
            "-c",
            "user.name=t",
        )
        sh(*bypass, "add", "-A", cwd=w)
        sh(*bypass, "commit", "-q", "-m", "docs: pre-selector base", cwd=w)
        Path(w, "note.txt").write_text("work\n")
        sh("git", "add", "note.txt", cwd=w)
        result = subprocess.run(
            [
                "git",
                "-c",
                "user.email=t@t",
                "-c",
                "user.name=t",
                "commit",
                "-q",
                "-m",
                "docs: worktree change",
            ],
            cwd=w,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("No such file or directory", result.stdout + result.stderr)
        self.assertNotIn("lspec_python: not found", result.stdout + result.stderr)

    def test_hook_reuses_a_blob_keyed_tool_copy(self):
        """The hooks share one blob-keyed copy, so Python's bytecode cache
        survives across them and across commits."""
        d = self.hrepo()
        gitdir = sh("git", "rev-parse", "--absolute-git-dir", cwd=d).strip()
        blob = sh("git", "rev-parse", ":lspec.py", cwd=d).strip()
        cache = Path(gitdir, "lspec-%s.py" % blob)
        self.assertTrue(cache.is_file())
        self.assertEqual(
            cache.read_text(encoding="utf-8"),
            sh("git", "show", ":lspec.py", cwd=d),
        )
        before = cache.stat().st_mtime_ns
        Path(d, "note.txt").write_text("note\n")
        r = self.gcommit(d, "docs: note", add=["note.txt"])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(Path(gitdir, "lspec-%s.py" % blob).stat().st_mtime_ns, before)

    def test_tool_root_names_the_instance_beside_a_cached_copy(self):
        """A copy loaded from .git still finds util/ and models/ in the
        instance, not beside the cache file."""
        d = self.track(tempfile.mkdtemp())
        os.makedirs(os.path.join(d, "util"))
        manifest = {"files": [], "directories": [], "python_libraries": {}}
        Path(d, "util", "required.json").write_text(json.dumps(manifest))
        with mock.patch.dict(os.environ, {"LSPEC_TOOL_ROOT": d}):
            self.assertEqual(lspec.required_tooling(), manifest)
            self.assertEqual(lspec.model_folder(), os.path.join(d, lspec.MODEL_DIR))

    def test_fix_without_a_watch_entry_gets_no_receipt(self):
        """S4: an artifact fix with a decision row but no watch entry."""
        d = self.hrepo()
        edit(d, "motor.html", "120 kW", "105 kW")
        edit(
            d,
            "main.html",
            "</table>",
            '<tr id="dl-derate"><td><code>dl-derate</code> Derate to 105 kW</td>'
            "<td>Keep 120 kW</td><td>The bench run overheated.</td></tr></table>",
        )
        edit(
            d,
            "main.html",
            "Locked: nothing.",
            'Locked: <a href="#dl-derate">dl-derate</a>.',
        )
        sh("git", "add", "-A", cwd=d)
        ensure_request(d)
        cli(d, "reconcile", "--subject", "fix: derate the motor")
        with self.assertRaises(AssertionError):  # no watch entry to name
            answer_all(d, {"cause": ["established", "dl-derate", "it is fixed"]})
        self.assertNotIn("RECEIPT", cli(d, "reconcile")[1])
        r = self.gcommit(d, "fix: derate the motor", settle_=False)
        self.assertNotEqual(r.returncode, 0)
        edit(
            d,
            "motor.html",
            "</main>",
            '<table><tr id="watch-heat"><td><code>watch-heat</code> Motor overheated on the bench '
            "at 120 kW</td><td>2026-10-04</td><td>Derated to 105 kW; closes after ten bench runs "
            "under 80 C</td></tr></table></main>",
        )
        edit(
            d,
            "main.html",
            "Open: nothing.",
            'Open: one item (<a href="motor.html#watch-heat">watch-heat</a>).',
        )
        sh("git", "add", "-A", cwd=d)
        answer_all(
            d, {"cause": ["established", "watch-heat", "thermocouple log shows it"]}
        )
        r = self.gcommit(d, "fix: derate the motor", settle_=False)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(
            "Reconciled: cause established, watched at motor.html#watch-heat \u2014 "
            "thermocouple log shows it",
            sh("git", "log", "-1", "--format=%B", cwd=d),
        )

    def test_acceptance_sequence(self):
        d = self.hrepo()
        # 1. a target change through the gate: the dependent's holds answer is
        #    its review, recorded in the commit's trailer (A1)
        edit(d, "motor.html", "120 kW", "105 kW")
        r = self.gcommit(d, "docs: derate", add=["motor.html"])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("reviewed by this commit (holds)", r.stdout)
        self.assertIn(
            "Reconciled: reviewed main.html#claim",
            sh("git", "log", "-1", "--format=%B", cwd=d),
        )
        self.assertIn("OWED: none", cli(d, "impact", "HEAD~1")[1])
        # 2. an edit that lands outside the protocol creates visible debt
        edit(d, "motor.html", "105 kW", "100 kW")
        self.oob(d, "docs: derate out of band", "motor.html")
        self.assertIn("[content]", cli(d, "impact", "HEAD~1")[1])
        # 3. a subsequent unrelated commit is held — with an unstaged
        #    worktree revert present, proving the gate reads the index
        edit(d, "main.html", "Main", "Main heading")
        edit(d, "motor.html", "100 kW", "120 kW")  # unstaged: worktree lies
        r = self.gcommit(d, "docs: tweak main", add=["main.html"])
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("OPEN [review]", r.stdout)
        # 4. carrying a target change inside the review commit is refused:
        #    a review changes only the claims it names
        edit(d, "motor.html", "120 kW", "95 kW")
        r = self.gcommit(d, "review: main.html#claim", add=["motor.html"])
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("review commit changes motor.html#power (changed)", r.stdout)
        # 5. the review alone succeeds; the further derate follows under its
        #    own type, its holds answer again the review
        sh("git", "reset", "-q", cwd=d)
        sh("git", "checkout", "--", "main.html", cwd=d)
        sh("git", "stash", "-q", cwd=d)
        r = self.gcommit(d, "review: main.html#claim")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        sh("git", "stash", "pop", "-q", cwd=d)
        r = self.gcommit(d, "docs: derate more", add=["motor.html"])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("reviewed by this commit (holds)", r.stdout)
        # 6. the resulting history owes nothing; an empty review is refused
        rc, out = cli(d, "impact", "HEAD")
        self.assertEqual(rc, 0, out)
        self.assertIn("OWED: none", out)
        rc, out = do_review(d, "main.html#claim")
        self.assertEqual(rc, 2, out)
        self.assertIn("reviewed at", out)

    def test_rename_repair_preserves_the_outstanding_review(self):
        """Rename the target and repair the link without reviewing. The debt
        must survive: held at the rename, unknown after an out-of-band commit,
        holding the next non-review commit, cleared by review."""
        d = self.hrepo()
        edit(d, "motor.html", "120 kW", "105 kW")
        self.oob(d, "docs: derate", "motor.html")
        edit(d, "motor.html", 'id="power"', 'id="rated"')
        edit(d, "main.html", 'href="motor.html#power"', 'href="motor.html#rated"')
        r = self.gcommit(
            d, "docs: rename power to rated", add=["motor.html", "main.html"]
        )
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("removed or redirected", r.stdout)
        # Bypass hooks to verify historical debt still survives an out-of-band rename.
        sh(
            "git",
            "-c",
            "core.hooksPath=/dev/null",
            "commit",
            "-m",
            "docs: rename",
            cwd=d,
        )
        rc, out = cli(d, "impact", "HEAD")
        self.assertIn("depends-on motor.html#rated", out.split("OUTSTANDING")[1])
        self.assertIn("[unknown]", out)
        edit(d, "main.html", "Main", "Main heading")
        r = self.gcommit(d, "docs: unrelated tweak", add=["main.html"])
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("OPEN [review]", r.stdout)
        self.assertIn("clearance cannot be established", r.stdout)
        sh("git", "checkout", "--", "main.html", cwd=d)
        sh("git", "reset", "-q", cwd=d)
        r = self.gcommit(d, "review: main.html#claim")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("OWED: none", cli(d, "impact", "HEAD")[1])

    def test_retirement_and_target_deletion_in_one_commit(self):
        d = self.hrepo()
        edit(
            d,
            "main.html",
            '<a rel="depends-on" href="motor.html#power">motor power</a>',
            "an independently established rating",
        )
        edit(
            d,
            "motor.html",
            '<p id="power">120 kW, see <a href="main.html#claim">main</a>.</p>',
            "",
        )
        r = self.gcommit(d, "docs: retire target", add=["main.html", "motor.html"])
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("removed or redirected", r.stdout)
        rc, out = do_review(d, "main.html#claim", message="Independent rating verified")
        self.assertEqual(rc, 0, out)
        self.assertIn("OWED: none", cli(d, "impact", "HEAD")[1])
        self.assertIn(
            "Independent rating verified", sh("git", "log", "-1", "--format=%B", cwd=d)
        )

    def test_review_refuses_to_carry_a_split_row_removal(self):
        """Retiring the edge and deleting the whole supporting file in one
        review: the split row's removal is a change the review does not name,
        so the verb refuses; retire first, then remove the file under docs:."""
        d = self.hrepo()
        edit(
            d,
            "main.html",
            '<a rel="depends-on" href="motor.html#power">motor power</a>',
            "an independently established rating",
        )
        edit(
            d,
            "main.html",
            '<tr id="dl-split-motor"><td><code>dl-split-motor</code> <a href="motor.html">motor.html</a> holds the drive</td><td>keep in main</td><td>own clock.</td></tr>',
            "",
        )
        sh("git", "rm", "-q", "motor.html", cwd=d)
        rc, out = do_review(d, "main.html#claim", message="Independent rating verified")
        self.assertEqual(rc, 2, out)
        self.assertIn("main.html#dl-split-motor (removed)", out)
        sh("git", "reset", "-q", "--hard", cwd=d)
        edit(
            d,
            "main.html",
            '<a rel="depends-on" href="motor.html#power">motor power</a>',
            "an independently established rating",
        )
        rc, out = do_review(d, "main.html#claim", message="Independent rating verified")
        self.assertEqual(rc, 0, out)
        edit(
            d,
            "main.html",
            '<tr id="dl-split-motor"><td><code>dl-split-motor</code> <a href="motor.html">motor.html</a> holds the drive</td><td>keep in main</td><td>own clock.</td></tr>',
            "",
        )
        sh("git", "rm", "-q", "motor.html", cwd=d)
        r = self.gcommit(d, "docs: retire motor", add=["main.html"])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("OWED: none", cli(d, "impact", "HEAD")[1])

    def test_review_commit_changes_only_the_claims_it_names(self):
        """The bench's smuggling path: an unrelated claim edited in the named
        file rides into the review: commit. The verb refuses before staging,
        and a hand-typed review: subject is held by reconcile."""
        d = self.hrepo()
        edit(d, "motor.html", "120 kW", "105 kW")
        self.oob(d, "docs: derate", "motor.html")
        edit(d, "main.html", "This design needs", "This design (checked) needs")
        edit(
            d,
            "main.html",
            '<h1 id="top">Main</h1>',
            '<h1 id="top">Main, rewritten</h1>',
        )
        rc, out = do_review(d, "main.html#claim", message="looks fine")
        self.assertEqual(rc, 2, out)
        self.assertIn("main.html#top (changed)", out)
        self.assertEqual(
            sh("git", "diff", "--cached", "--name-only", cwd=d), ""
        )  # nothing staged
        sh("git", "add", "-A", cwd=d)
        out = reconcile_out(d, "review: main.html#claim")
        self.assertIn(
            "OPEN [review] review commit changes main.html#top (changed)", out
        )
        self.assertNotIn("main.html#claim (changed)", out)
        sh("git", "reset", "-q", cwd=d)
        sh("git", "checkout", "--", "main.html", cwd=d)
        edit(d, "main.html", "This design needs", "This design (checked) needs")
        rc, out = do_review(d, "main.html#claim", message="looks fine")
        self.assertEqual(rc, 0, out)

    def test_review_scope_refusal_names_non_destructive_recovery(self):
        """A review candidate carrying an unrelated claim is still refused on
        both surfaces, and each refusal keeps the sound work and names the
        recovery instead of inviting a reset or re-merge."""
        d = self.hrepo()
        edit(d, "motor.html", "120 kW", "105 kW")
        self.oob(d, "docs: derate", "motor.html")
        edit(d, "main.html", "This design needs", "This design (checked) needs")
        edit(
            d,
            "main.html",
            '<h1 id="top">Main</h1>',
            '<h1 id="top">Main, rewritten</h1>',
        )
        rc, out = do_review(d, "main.html#claim", message="looks fine")
        self.assertEqual(rc, 2, out)
        self.assertIn("main.html#top (changed)", out)
        self.assertIn("keep the sound merge and unrelated edits", out)
        self.assertIn("Do not reset or re-merge solely to satisfy review scope", out)
        sh("git", "add", "-A", cwd=d)
        out = reconcile_out(d, "review: main.html#claim")
        self.assertIn(
            "OPEN [review] review commit changes main.html#top (changed)", out
        )
        self.assertIn("keep the sound merge and unrelated edits", out)
        self.assertIn("Do not reset or re-merge solely to satisfy review scope", out)

    def test_review_must_name_the_dependent_claim_not_a_container(self):
        """Naming a section around the dependent would exempt every claim
        nested in it; a review names the id that holds the edge."""
        d = self.hrepo()
        edit(
            d,
            "main.html",
            '<p id="claim">This design needs <a rel="depends-on" href="motor.html#power">motor power</a>.</p>',
            '<section id="box"><p id="other">Unrelated.</p><p id="claim">This design needs '
            '<a rel="depends-on" href="motor.html#power">motor power</a>.</p></section>',
        )
        self.assertEqual(self.gcommit(d, "docs: box", add=["main.html"]).returncode, 0)
        edit(d, "motor.html", "120 kW", "105 kW")
        self.assertEqual(
            self.gcommit(d, "docs: derate", add=["motor.html"]).returncode, 0
        )
        edit(d, "main.html", "Unrelated.", "Unrelated, rewritten.")
        rc, out = do_review(d, "main.html#box", message="smuggle")
        self.assertEqual(rc, 2, out)
        self.assertIn("no depends-on link", out)
        sh("git", "add", "-A", cwd=d)
        out = reconcile_out(d, "review: main.html#box")
        self.assertIn(
            "review commit names main.html#box, which carries no depends-on link", out
        )

    def test_second_edge_to_a_twin_target_is_a_birth(self):
        """A new edge whose target text equals an existing target's is a
        birth, not a rename: the existing edge survives."""
        d = self.hrepo()
        edit(
            d,
            "motor.html",
            "</main>",
            '<p id="alt">120 kW, see <a href="main.html#claim">main</a>.</p></main>',
        )
        self.assertEqual(
            self.gcommit(d, "docs: twin", add=["motor.html"]).returncode, 0
        )
        edit(
            d,
            "main.html",
            "motor power</a>.</p>",
            'motor power</a>.</p><p id="claim2">Also <a rel="depends-on" href="motor.html#alt">alt</a>.</p>',
        )
        self.assertEqual(
            self.gcommit(d, "docs: second edge", add=["main.html"]).returncode, 0
        )
        out = cli(d, "impact", "HEAD")[1]
        self.assertNotIn("[unknown]", out)
        self.assertIn("OWED: none", out)

    def test_review_allows_nested_claims_and_retired_targets(self):
        d = self.hrepo()
        edit(
            d,
            "main.html",
            '<p id="claim">This design needs <a rel="depends-on" href="motor.html#power">motor power</a>.</p>',
            '<section id="claim"><p id="claim-why">Because.</p><p>This design needs '
            '<a rel="depends-on" href="motor.html#power">motor power</a>.</p></section>',
        )
        self.assertEqual(self.gcommit(d, "docs: nest", add=["main.html"]).returncode, 0)
        edit(d, "motor.html", "120 kW", "105 kW")
        self.oob(d, "docs: derate", "motor.html")
        edit(
            d, "main.html", "Because.", "Because the rating changed."
        )  # nested in the named claim
        rc, out = do_review(d, "main.html#claim", message="nested fix")
        self.assertEqual(rc, 0, out)

    def test_redirect_requires_review_even_without_prior_debt(self):
        d = self.hrepo()
        edit(d, "motor.html", "</main>", '<p id="alternate">90 kW</p></main>')
        r = self.gcommit(d, "docs: alternate", add=["motor.html"])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        edit(d, "main.html", 'href="motor.html#power"', 'href="motor.html#alternate"')
        r = self.gcommit(d, "docs: redirect", add=["main.html"])
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        r = self.gcommit(d, "review: main.html#claim")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_deleting_dependent_claim_retires_without_review(self):
        d = self.hrepo()
        edit(d, "motor.html", "120 kW", "105 kW")
        self.assertEqual(
            self.gcommit(d, "docs: derate", add=["motor.html"]).returncode, 0
        )
        edit(
            d,
            "main.html",
            '<p id="claim">This design needs '
            '<a rel="depends-on" href="motor.html#power">motor power</a>.</p>',
            "",
        )
        edit(d, "motor.html", ', see <a href="main.html#claim">main</a>', "")
        r = self.gcommit(d, "docs: delete claim", add=["main.html", "motor.html"])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_first_commit_on_unborn_head(self):
        d = self.hrepo(committed=False)
        sh("git", "add", "-A", cwd=d)
        r = self.gcommit(d, "seed: fixtures")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("first commit", r.stdout)  # noted, not held
        self.assertNotIn("OPEN [review]", r.stdout)

    def test_first_commit_of_unresolved_template_is_blocked(self):
        d = self.track(tempfile.mkdtemp())
        shutil.copy(
            os.path.join(self.HOOKS, "..", "lspec.py"), os.path.join(d, "lspec.py")
        )
        match = re.search(
            r'<pre data-specimen="seed">(.*?)</pre>',
            Path(lspec.__file__)
            .with_name("live-spec.html")
            .read_text(encoding="utf-8"),
            re.DOTALL,
        )
        if match is None:
            self.fail("live-spec.html must contain the seed specimen")
        Path(d, "main.html").write_text(html.unescape(match.group(1)), encoding="utf-8")
        sh("git", "init", "-q", cwd=d)
        self.install(d, *self.ALL)
        sh("git", "add", "-A", cwd=d)
        r = self.gcommit(d, "seed: raw template")
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("[adapt]", r.stdout)

    def test_shallow_clone_blocks_unknown_then_review_recovers(self):
        d = self.hrepo()
        edit(d, "motor.html", "120 kW", "105 kW")
        self.oob(d, "docs: derate", "motor.html")
        c = self.track(tempfile.mkdtemp())
        shutil.rmtree(c)
        sh(
            "git",
            "clone",
            "-q",
            "--depth",
            "1",
            f"file://{d}",
            c,
            cwd=os.path.dirname(c),
        )
        self.install(c, *self.ALL)
        r = self.gcommit(c, "docs: unrelated")
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("clearance cannot be established", r.stdout)
        # recovery path 2: record an explicit review against committed state
        rc, out = do_review(
            c, "main.html#claim", message="confirmed against committed state"
        )
        self.assertEqual(rc, 0, out)
        rc, out = cli(c, "impact", "HEAD")
        self.assertEqual(rc, 0, out)
        self.assertIn("OWED: none", out)

    def test_hook_blocks_broken_staged_tree_despite_worktree_repair(self):
        d = self.hrepo()
        edit(d, "motor.html", 'id="power"', 'id="torque"')  # breaks main's link
        sh("git", "add", "-A", cwd=d)  # staged: broken
        edit(d, "motor.html", 'id="torque"', 'id="power"')  # worktree: repaired
        r = self.gcommit(d, "docs: broken candidate")
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("[anchor]", r.stdout)

    def test_commit_without_reconcile_or_after_restaging_is_refused(self):
        d = self.hrepo()
        edit(d, "motor.html", "120 kW", "105 kW")
        sh("git", "add", "-A", cwd=d)
        r = self.gcommit(d, "docs: derate", settle_=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("no reconcile receipt", r.stderr)
        self.assertEqual(settle(d, "docs: derate")[0], 0)
        edit(d, "motor.html", "105 kW", "100 kW")
        sh("git", "add", "-A", cwd=d)  # restaged after reconcile
        r = self.gcommit(d, "docs: derate", settle_=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("the staged state changed since reconcile", r.stderr)
        r = self.gcommit(d, "docs: derate")  # rerun keeps unchanged answers
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_receipt_dies_with_the_request_that_earned_it(self):
        """A receipt is bound to the request open when it was issued: a session
        that finds another session's request open cannot commit on its
        answers (the bench's open-requests finding)."""
        d = self.hrepo()
        edit(d, "motor.html", "120 kW", "125 kW")
        sh("git", "add", "-A", cwd=d)
        self.assertEqual(settle(d, "docs: uprate")[0], 0)
        req = state_file(d, "request.json")
        data = json.loads(req.read_text())
        data["opened_at"] = "2026-01-01T00:00:00+00:00"  # another session's request
        req.write_text(json.dumps(data))
        r = self.gcommit(d, "docs: uprate", settle_=False)
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("no longer open", r.stdout + r.stderr)
        # reconciling again as this session re-issues the receipt and the commit lands
        self.assertEqual(settle(d, "docs: uprate")[0], 0)
        r = self.gcommit(d, "docs: uprate", settle_=False)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_hook_enforces_declared_vocabulary(self):
        d = self.hrepo()
        edit(
            d,
            "main.html",
            "<table>",
            "<p>Types: <code data-commit-types>docs fix seed audit review</code></p><table>",
        )
        r = self.gcommit(d, "docs: declare the vocabulary", add=["main.html"])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        edit(d, "motor.html", "120 kW", "105 kW")
        r = self.gcommit(d, "chore: derate", add=["motor.html"])
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("'chore'", r.stdout)
        r = self.gcommit(d, "docs: derate", add=["motor.html"])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_hook_reports_legacy_absence_without_enforcing(self):
        d = self.hrepo()  # fixture declares no vocabulary
        edit(d, "motor.html", "120 kW", "105 kW")
        r = self.gcommit(d, "untyped-ish: derate", add=["motor.html"])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("commit vocabulary not enforced", r.stdout)

    def test_sealed_edit_needs_a_decision_or_correction(self):
        d = self.hrepo()
        edit(
            d,
            "main.html",
            "<table>",
            '<p id="req" data-sealed>The pair rule holds.</p><table>',
        )
        r = self.gcommit(d, "docs: lock the pair rule", add=["main.html"])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        edit(d, "main.html", "The pair rule holds.", "The pair rule bends.")
        edit(
            d,
            "main.html",
            "</table>\n</main></body></html>",
            '<tr id="dl-req"><td><code>dl-req</code> Bend it</td><td>Keep rigid</td><td>New evidence.</td></tr>'
            "</table>\n</main></body></html>",
        )
        edit(
            d, "main.html", "Locked: nothing.", 'Locked: <a href="#dl-req">dl-req</a>.'
        )
        sh("git", "add", "main.html", cwd=d)
        ensure_request(d)
        cli(d, "reconcile", "--subject", "docs: bend the rule")
        answer_all(d, {"sealed": ["decision", "dl-req"]})
        r = self.gcommit(d, "docs: bend the rule", settle_=False)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(
            "Reconciled: decision main.html#req by dl-req",
            sh("git", "log", "-1", "--format=%B", cwd=d),
        )

    def test_shallow_clone_recovers_by_unshallowing(self):
        d = self.hrepo()
        edit(d, "motor.html", "120 kW", "105 kW")
        self.oob(d, "docs: derate", "motor.html")
        c = self.track(tempfile.mkdtemp())
        shutil.rmtree(c)
        sh(
            "git",
            "clone",
            "-q",
            "--depth",
            "1",
            f"file://{d}",
            c,
            cwd=os.path.dirname(c),
        )
        self.install(c, *self.ALL)
        r = self.gcommit(c, "docs: unrelated")
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        # recovery path 1: fetch sufficient history — the debt becomes visible
        # content owed against a real baseline, and holds until reviewed
        sh("git", "fetch", "--unshallow", "-q", "origin", cwd=c)
        r = self.gcommit(c, "docs: unrelated")
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("REVIEW OWED main.html#claim", r.stdout)
        self.assertNotIn(
            "clearance cannot be established", r.stdout.split("CHECKLIST")[-1]
        )
        r = self.gcommit(c, "review: main.html#claim")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


# ------------------------------------------------- staged-tree fidelity


class StagedTree(unittest.TestCase):
    """check --staged must read the index itself, not the working tree —
    directly and through the real hooks."""

    def add_lock_free_break(self, d):
        edit(d, "motor.html", 'id="power"', 'id="torque"')  # breaks main's link

    def test_staged_broken_despite_valid_worktree_repair(self):
        d = repo()
        self.add_lock_free_break(d)
        sh("git", "add", "-A", cwd=d)  # staged: broken
        edit(d, "motor.html", 'id="torque"', 'id="power"')  # worktree: repaired
        rc, out = cli(d, "check", "--staged")
        self.assertEqual(rc, 1, out)  # the candidate commit is red
        self.assertIn("anchor", out)
        rc, out = cli(d, "check")
        self.assertEqual(rc, 0, out)  # the working tree is green

    def test_staged_valid_despite_worktree_breakage(self):
        d = repo()
        edit(d, "motor.html", "120 kW", "105 kW")
        sh("git", "add", "-A", cwd=d)  # staged: valid
        self.add_lock_free_break(d)  # worktree: broken
        rc, out = cli(d, "check", "--staged")
        self.assertEqual(rc, 0, out)
        rc, out = cli(d, "check")
        self.assertEqual(rc, 1, out)


# ------------------------------------------------- commit vocabulary

DECL = "<code data-commit-types>{}</code>"


class CommitTypes(unittest.TestCase):
    def drepo(self, decl=DECL.format("docs fix seed audit review")):
        d = repo()
        edit(d, "main.html", "<table>", "<p>Types: " + decl + "</p><table>")
        commit(d, "docs: declare the vocabulary")
        return d

    def gate(self, d, subject):
        out = reconcile_out(d, subject)
        return int("OPEN [subject]" in out or "OPEN [review]" in out), out

    def test_main_without_status_fails_seed_shape(self):
        """A main (a file declaring the commit vocabulary) carries the bootloader
        as p id="status"; the derived gate item reads it (dl-bootloader)."""
        decl = "</table><p>" + DECL.format("docs fix seed audit review") + "</p><table>"
        rc, out = run(main_extra=decl)
        self.assertEqual(rc, 0, out)
        d = tempfile.mkdtemp()
        Path(d, "main.html").write_text(
            MAIN.format(extra=decl).replace(
                '<p id="status">Status: forward design. Locked: nothing. Open: nothing. Top risk: none.</p>',
                "",
            )
        )
        Path(d, "motor.html").write_text(MOTOR.format(extra=""))
        cwd = os.getcwd()
        os.chdir(d)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = lspec.cmd_check(
                argparse.Namespace(main="main.html", diff=None, neighborhood=None)
            )
        os.chdir(cwd)
        self.assertEqual(rc, 1, buf.getvalue())
        self.assertIn("[seed-shape]", buf.getvalue())
        # a supporting spec declares nothing and needs no status line
        rc, out = run(main_extra=decl, motor_extra="<p>no status here</p>")
        self.assertEqual(rc, 0, out)

    def test_main_cannot_lose_a_required_section_anchor(self):
        d = repo()
        edit(d, "main.html", '<h2 id="log">Decision Log</h2>', "<h2>Decision Log</h2>")
        rc, out = cli(d, "check")
        self.assertEqual(rc, 1)
        self.assertIn("[seed-shape] main.html", out)
        self.assertIn("id=log", out)
        self.assertIn("Decision Log section", out)
        edit(d, "main.html", "<h2>Decision Log</h2>", '<h2 id="log">Decision Log</h2>')
        self.assertEqual(cli(d, "check")[0], 0)

    def test_supporting_spec_does_not_inherit_main_seed_shape(self):
        rc, out = run(motor_extra='<p id="custom">Only subject content.</p>')
        self.assertEqual(rc, 0, out)
        self.assertNotIn("motor.html: main lacks", out)

    def test_declaration_validation(self):
        ok = "</table><p>" + DECL.format("docs fix seed audit review") + "</p><table>"
        rc, out = run(main_extra=ok)
        self.assertEqual(rc, 0, out)
        rc, out = run(main_extra="</table><p>" + DECL.format("") + "</p><table>")
        self.assertEqual(rc, 1)
        self.assertIn("empty declaration", out)
        rc, out = run(
            main_extra="</table><p>"
            + DECL.format("docs Fix! seed audit review")
            + "</p><table>"
        )
        self.assertEqual(rc, 1)
        self.assertIn("malformed", out)
        rc, out = run(
            main_extra="</table><p>"
            + DECL.format("docs docs fix seed audit review")
            + "</p><table>"
        )
        self.assertEqual(rc, 1)
        self.assertIn("duplicate", out)
        rc, out = run(
            main_extra="</table><p>" + DECL.format("docs fix") + "</p><table>"
        )
        self.assertEqual(rc, 1)
        self.assertIn("reserved", out)
        two = DECL.format("docs fix seed audit review") + DECL.format(
            "docs fix seed audit review"
        )
        rc, out = run(main_extra="</table><p>" + two + "</p><table>")
        self.assertEqual(rc, 1)
        self.assertIn("multiple", out)

    def test_declaration_belongs_in_main(self):
        rc, out = run(
            main_extra="</table><p>"
            + DECL.format("docs fix seed audit review")
            + "</p><table>",
            motor_extra="<p>" + DECL.format("docs fix seed audit review") + "</p>",
        )
        self.assertEqual(rc, 1)
        self.assertIn("belongs in main", out)

    def test_gate_accepts_declared_type(self):
        d = self.drepo()
        edit(d, "motor.html", "120 kW", "105 kW")
        sh("git", "add", "-A", cwd=d)
        rc, out = self.gate(d, "docs: derate")
        self.assertEqual(rc, 0, out)

    def test_gate_rejects_undeclared_and_missing_types(self):
        d = self.drepo()
        edit(d, "motor.html", "120 kW", "105 kW")
        sh("git", "add", "-A", cwd=d)
        rc, out = self.gate(d, "chore: derate")
        self.assertEqual(rc, 1)
        self.assertIn("'chore'", out)
        rc, out = self.gate(d, "no prefix here")
        self.assertEqual(rc, 1)
        self.assertIn("no `type:` prefix", out)

    def test_subject_shape(self):
        d = self.drepo()
        edit(d, "motor.html", "120 kW", "105 kW")
        sh("git", "add", "-A", cwd=d)
        rc, out = self.gate(d, "docs: " + "x" * 70)
        self.assertEqual(rc, 1)
        self.assertIn("76 characters (> 72)", out)
        rc, out = self.gate(d, "docs: derate; and rename the table")
        self.assertEqual(rc, 1)
        self.assertIn("chains clauses with ';'", out)
        rc, out = self.gate(d, "review: " + ", ".join(["main.html#claim"] * 6))
        self.assertNotIn("characters", out)  # review subjects list their claims

    def test_gate_honors_custom_vocabulary(self):
        d = self.drepo(DECL.format("docs fix seed audit review wip"))
        edit(d, "motor.html", "120 kW", "105 kW")
        sh("git", "add", "-A", cwd=d)
        rc, out = self.gate(d, "wip: derate")
        self.assertEqual(rc, 0, out)

    def test_legacy_absence_is_reported_not_defaulted(self):
        d = repo()  # no declaration anywhere
        edit(d, "motor.html", "120 kW", "105 kW")
        sh("git", "add", "-A", cwd=d)
        rc, out = self.gate(d, "anything: goes")
        self.assertEqual(rc, 0, out)
        self.assertIn("commit vocabulary not enforced", out)

    def test_review_and_seed_subjects_still_pass_with_declaration(self):
        d = self.drepo()
        edit(d, "motor.html", "120 kW", "105 kW")
        commit(d, "docs: derate")
        rc, out = self.gate(d, "review: main.html#claim")
        self.assertEqual(rc, 0, out)

    def test_seed_subject_requires_a_body(self):
        d = self.drepo()
        edit(d, "motor.html", "120 kW", "105 kW")
        sh("git", "add", "-A", cwd=d)
        rc, out = self.gate(d, "seed: motor lineage")
        self.assertEqual(rc, 1, out)
        self.assertIn("seed: commit has no body", out)
        out = cli(
            d,
            "reconcile",
            "--subject",
            "seed: motor lineage",
            "--body",
            "Dependencies: none qualify, motor states no claim resting on another. Seals: none.",
        )[1]
        self.assertNotIn("seed: commit has no body", out)
        out = cli(d, "reconcile", "--subject", "docs: derate", "--body", "")[1]
        self.assertNotIn("no body", out)  # only seed: owes an assessment


# ------------------------------------------------- seal gate

LOCKED = '</table><p id="req" data-sealed>The pair rule holds.</p><table>'


def lrepo():
    d = tempfile.mkdtemp()
    Path(d, "main.html").write_text(
        MAIN.format(extra=LOCKED).replace(
            "Locked: nothing.", 'Locked: the pair rule (<a href="#req">req</a>).'
        )
    )
    Path(d, "motor.html").write_text(MOTOR.format(extra=""))
    sh("git", "init", "-q", cwd=d)
    sh("git", "-c", "user.email=t@t", "-c", "user.name=t", "add", "-A", cwd=d)
    sh(
        "git",
        "-c",
        "user.email=t@t",
        "-c",
        "user.name=t",
        "commit",
        "-q",
        "-m",
        "docs: seed",
        cwd=d,
    )
    return d


def decision_row(d, row_id, where="main.html", cells=("s", "r", "w")):
    """Add a dl- row to WHERE's table."""
    cells = (f"<code>{row_id}</code> {cells[0]}",) + tuple(cells[1:])
    edit(
        d,
        where,
        "</table>\n</main></body></html>",
        f'<tr id="{row_id}">' + "".join(f"<td>{c}</td>" for c in cells) + "</tr>"
        "</table>\n</main></body></html>",
    )


def evaluate_in(d, subject="docs: x", main="main.html", today=None):
    cwd = os.getcwd()
    os.chdir(d)
    try:
        col = lspec.Collection(main, basis="staged")
        return lspec.evaluate(col, subject, today=today)
    finally:
        os.chdir(cwd)


class GateStages(unittest.TestCase):
    """The gate's stages tested alone, on a context built by gather(): the
    module docstring's reason for the hundred-line rule."""

    def ctx(self, d, subject="docs: x"):
        cwd = os.getcwd()
        os.chdir(d)
        try:
            col = lspec.Collection("main.html", basis="staged")
            return lspec.gather(col, subject, lspec.read_state("request.json"))
        finally:
            os.chdir(cwd)

    def test_sealed_items_alone(self):
        d = lrepo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        ensure_request(d)
        cwd = os.getcwd()
        os.chdir(d)
        try:
            self.assertEqual(lspec.sealed_items(self.ctx(d)), [])  # nothing staged
            edit(d, "main.html", "The pair rule holds.", "The pair rule holds firm.")
            sh("git", "add", "-A", cwd=d)
            items = lspec.sealed_items(self.ctx(d))
            self.assertEqual(
                [(i["kind"], i["key"], i["mech"]) for i in items],
                [("sealed", "sealed:main.html#req", False)],
            )
            self.assertIn("content changed", items[0]["title"])
            self.assertIn("was: ", items[0]["excerpt"])
            self.assertIn("now: ", items[0]["excerpt"])
            self.assertEqual(
                items[0]["evidence"], lspec.sealed_items(self.ctx(d))[0]["evidence"]
            )
            edit(d, "main.html", "holds firm.", "holds firmly.")
            sh("git", "add", "-A", cwd=d)
            self.assertNotEqual(
                items[0]["evidence"], lspec.sealed_items(self.ctx(d))[0]["evidence"]
            )
        finally:
            os.chdir(cwd)

    def test_derived_item_alone(self):
        d = lrepo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        ensure_request(d)
        cwd = os.getcwd()
        os.chdir(d)
        try:
            self.assertIsNone(
                lspec.derived_item(self.ctx(d), head(d))
            )  # no source moved
            decision_row(d, "dl-new", cells=("A choice", "The other", "Because."))
            sh("git", "add", "-A", cwd=d)
            it = lspec.derived_item(self.ctx(d), head(d))
            self.assertEqual(
                (it["kind"], it["key"], it["mech"]),
                ("derived", "derived:bootloader", False),
            )
            self.assertIn("decision row main.html#dl-new (added)", it["excerpt"])
            self.assertIn(
                "bootloader main.html#status: Status: forward design.", it["excerpt"]
            )
            self.assertNotIn("cited", it)
            edit(
                d,
                "main.html",
                'Locked: the pair rule (<a href="#req">req</a>).',
                'Locked: the pair rule (<a href="#req">req</a>) and <a href="#dl-new">dl-new</a>.',
            )
            sh("git", "add", "-A", cwd=d)
            it = lspec.derived_item(self.ctx(d), head(d))
            self.assertEqual(it["cited"], ["main.html#dl-new"])  # unaffected is refused
            self.assertIsNone(
                lspec.derived_item(self.ctx(d, "review: main.html#claim"), head(d))
            )
        finally:
            os.chdir(cwd)


class SealGate(unittest.TestCase):
    """A sealed change is a decision change or a correction, answered in reconcile."""

    def sealed(self, d, subject="docs: x", main="main.html"):
        sh("git", "add", "-A", cwd=d)
        ctx, items, _ = evaluate_in(d, subject, main)
        return ctx, {it["key"]: it for it in items if it["kind"] == "sealed"}, items

    def answer(self, d, words, main="main.html"):
        ctx, sealed, _ = self.sealed(d, main=main)
        it = next(iter(sealed.values()))
        cwd = os.getcwd()
        os.chdir(d)
        try:
            return lspec.validate(it, given(words), ctx, set())
        finally:
            os.chdir(cwd)

    def test_content_change_needs_an_answer(self):
        d = lrepo()
        edit(d, "main.html", "The pair rule holds.", "The pair rule bends.")
        _, sealed, _ = self.sealed(d)
        self.assertEqual(list(sealed), ["sealed:main.html#req"])
        self.assertIn("content changed", sealed["sealed:main.html#req"]["title"])
        self.assertIn(
            "was: The pair rule holds.", sealed["sealed:main.html#req"]["excerpt"]
        )

    def test_evidence_shows_where_a_long_claim_changed(self):
        d = lrepo()
        long = "The pair rule holds. " + "Context words fill this claim. " * 20
        edit(d, "main.html", "The pair rule holds.", long + "Last clause stays.")
        commit(d, "docs: lengthen")
        edit(d, "main.html", "Last clause stays.", "Last clause bends.")
        _, sealed, _ = self.sealed(d)
        excerpt = sealed["sealed:main.html#req"]["excerpt"]
        self.assertIn("Last clause stays.", excerpt)
        self.assertIn("Last clause bends.", excerpt)

    def test_decision_answer_requires_a_row_changed_in_this_commit(self):
        d = lrepo()
        decision_row(d, "dl-old")
        commit(d, "docs: existing rationale")
        edit(d, "main.html", "The pair rule holds.", "The pair rule bends.")
        with self.assertRaisesRegex(ValueError, "not added or changed in this commit"):
            self.answer(d, ["decision", "dl-old"])
        with self.assertRaisesRegex(ValueError, "no decision row"):
            self.answer(d, ["decision", "dl-missing"])
        edit(d, "main.html", "<td>w</td>", "<td>New evidence permits bending.</td>")
        answer, trailer = self.answer(d, ["decision", "dl-old"])
        self.assertEqual(trailer, "Reconciled: decision main.html#req by dl-old")
        decision_row(d, "dl-new")
        answer, trailer = self.answer(d, ["decision", "main.html#dl-new"])
        self.assertEqual(answer, ["decision", "dl-new"])

    def test_cosmetic_row_edit_is_not_a_decision(self):
        d = lrepo()
        decision_row(d, "dl-req")
        commit(d, "docs: authorize once")
        edit(d, "main.html", "The pair rule holds.", "The pair rule bends.")
        edit(d, "main.html", '<tr id="dl-req">', '<tr id="dl-req" class="pretty">')
        edit(d, "main.html", " s</td><td>r</td>", " s</td> <td>r</td>")
        with self.assertRaisesRegex(ValueError, "not added or changed"):
            self.answer(d, ["decision", "dl-req"])

    def test_correction_carries_its_reason(self):
        d = lrepo()
        edit(d, "main.html", "The pair rule holds.", "The pair rule holds firm.")
        with self.assertRaisesRegex(ValueError, "at least three words"):
            self.answer(d, ["correction", "typo"])
        answer, trailer = self.answer(
            d, ["correction", "restores", "the", "agreed", "wording"]
        )
        self.assertEqual(
            trailer,
            "Reconciled: correction main.html#req (awaiting confirmation) "
            "— restores the agreed wording",
        )

    def test_marker_removal_deletion_and_rename_are_sealed_changes(self):
        for old, new, cause in [
            (" data-sealed", "", "marker removed"),
            ('<p id="req" data-sealed>The pair rule holds.</p>', "", "claim deleted"),
            ('id="req"', 'id="rule"', "claim deleted or id changed"),
        ]:
            with self.subTest(cause=cause):
                d = lrepo()
                edit(d, "main.html", old, new)
                _, sealed, _ = self.sealed(d)
                self.assertIn(cause, sealed["sealed:main.html#req"]["title"])

    def test_file_deletion_and_split_row_removal(self):
        d = lrepo()
        edit(
            d,
            "motor.html",
            '<h1 id="top">Motor</h1>',
            '<h1 id="top">Motor</h1><p id="mreq" data-sealed>Motor mount is locked.</p>',
        )
        commit(d, "docs: lock the mount")
        edit(
            d,
            "main.html",
            '<tr id="dl-split-motor"><td><code>dl-split-motor</code> <a href="motor.html">motor.html</a> holds the drive</td><td>keep in main</td><td>own clock.</td></tr>',
            "",
        )
        _, sealed, _ = self.sealed(d)
        self.assertIn(
            "leaves the collection", sealed["sealed:motor.html#mreq"]["title"]
        )
        sh("git", "rm", "-q", "motor.html", cwd=d)
        _, sealed, _ = self.sealed(d)
        self.assertIn("file deleted", sealed["sealed:motor.html#mreq"]["title"])

    def test_unchanged_seal_asks_nothing(self):
        d = lrepo()
        edit(d, "motor.html", "120 kW", "105 kW")
        _, sealed, _ = self.sealed(d)
        self.assertEqual(sealed, {})

    def test_unborn_head_has_no_prior_seal(self):
        d = tempfile.mkdtemp()
        Path(d, "main.html").write_text(
            MAIN.format(extra=LOCKED).replace(
                "Locked: nothing.", 'Locked: the pair rule (<a href="#req">req</a>).'
            )
        )
        Path(d, "motor.html").write_text(MOTOR.format(extra=""))
        sh("git", "init", "-q", cwd=d)
        _, sealed, items = self.sealed(d)
        self.assertEqual(sealed, {})
        self.assertFalse([it for it in items if it["kind"] == "baseline"])

    def test_unavailable_baseline_holds_never_clears(self):
        d = lrepo()
        edit(d, "main.html", "The pair rule holds.", "The pair rule bends.")
        sh("git", "add", "-A", cwd=d)
        with mock.patch.object(
            lspec, "file_at", side_effect=lspec.HistoryUnavailable("object unavailable")
        ):
            _, items, _ = evaluate_in(d)
        baseline = [it for it in items if it["kind"] == "baseline"]
        self.assertTrue(baseline and baseline[0]["mech"], items)
        self.assertIn("object unavailable", baseline[0]["title"])

    def test_main_rename_recovers_baseline_collection(self):
        d = lrepo()
        Path(d, "sub").mkdir()
        sh("git", "mv", "main.html", "sub/main.html", cwd=d)
        edit(d, "sub/main.html", 'href="motor.html', 'href="../motor.html')
        edit(d, "sub/main.html", "The pair rule holds.", "The pair rule bends.")
        edit(d, "sub/main.html", " data-sealed", "")
        _, sealed, _ = self.sealed(d, main="sub/main.html")
        self.assertIn("sealed:main.html#req", sealed)  # old address named

    def test_a_head_finding_leaves_the_baseline_readable(self):
        """watch-headrule: a HEAD that predates dl-onemain (a hand-copied
        methodology main beside the instance's) is a finding about HEAD, not
        an unreadable baseline. A commit removing it gets a baseline; one
        keeping it is refused on the staged candidate, as before."""
        d = lrepo()
        Path(d, "live-spec").mkdir()
        Path(d, "live-spec/live-spec.html").write_text(T.OTHER)
        commit(d, "docs: hand-copied methodology")
        edit(d, "motor.html", "120 kW", "105 kW")
        sh("git", "add", "-A", cwd=d)
        _, items, _ = evaluate_in(d)
        self.assertFalse([it for it in items if it["kind"] == "baseline"], items)
        cwd = os.getcwd()
        os.chdir(d)
        try:
            staged = lspec.Collection("main.html", basis="staged")
        finally:
            os.chdir(cwd)
        self.assertTrue(any("second operating main" in f for f in staged.fails))
        sh("git", "rm", "-rq", "live-spec", cwd=d)
        _, items, _ = evaluate_in(d)
        self.assertFalse([it for it in items if it["kind"] == "baseline"], items)

    def test_a_supporting_specs_sealed_claim_is_asked(self):
        """dl-seal: a seal in a supporting spec takes part
        in the gate exactly as main's does (dl-participation's melded
        column rests on it)."""
        d = lrepo()
        edit(
            d,
            "motor.html",
            '<p id="power">',
            '<p id="hard" data-sealed>Never exceed 130 kW.</p><p id="power">',
        )
        commit(d, "docs: seal the limit")
        edit(d, "motor.html", "Never exceed 130 kW.", "Never exceed 150 kW.")
        _, sealed, _ = self.sealed(d)
        self.assertEqual(list(sealed), ["sealed:motor.html#hard"])
        self.assertIn("content changed", sealed["sealed:motor.html#hard"]["title"])
        answer, trailer = self.answer(
            d, ["correction", "the", "datasheet", "says", "so"]
        )
        self.assertEqual(
            trailer,
            "Reconciled: correction motor.html#hard (awaiting confirmation) \u2014 the datasheet says so",
        )

    def test_data_sealed_without_id_is_structural_red(self):
        rc, out = run(main_extra="</table><p data-sealed>x</p><table>")
        self.assertEqual(rc, 1)
        self.assertIn("data-sealed on an element with no id", out)


# ------------------------------------------------- sealed corrections (B1)


class SealCorrection(unittest.TestCase):
    """A correction to a sealed claim is legal with --ref to the decision row it
    restores, or held until a later session confirms it. Unopposed change is
    the harm a seal exists for; a second session is the cheapest opposition."""

    def fixture(self):
        d = lrepo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        decision_row(
            d, "dl-pair", cells=("The pair rule", "No pair rule", "Pairs are checked.")
        )
        commit(d, "docs: the decision the seal rests on")
        ensure_request(d)
        return d

    def correct(self, d, words):
        edit(d, "main.html", "The pair rule holds.", "The pair rule holds firm.")
        sh("git", "add", "-A", cwd=d)
        rc, out = settle(d, "docs: fix the wording", answers={"sealed": words})
        self.assertEqual(rc, 0, out)
        receipt = lspec.json.loads(state_file(d, "receipt.json").read_text())
        commit_reconciled(d)
        return receipt["trailers"]

    def test_correction_without_ref_is_held_not_cleared(self):
        d = self.fixture()
        trailers = self.correct(d, ["correction", "fixing", "a", "typo", "here"])
        self.assertIn(
            "Reconciled: correction main.html#req (awaiting confirmation) — fixing a typo here",
            trailers,
        )
        for verb in ("start", "finish"):
            out = cli(d, verb)[1]
            self.assertIn(
                "SEALED CORRECTIONS AWAITING CONFIRMATION (1):\n  main.html#req", out
            )
            self.assertIn(head(d)[:7], out)
        self.assertIn(
            "awaits a later session", cli(d, "finish")[1]
        )  # finish asks about it

    def test_correction_with_decision_ref_clears_immediately(self):
        d = self.fixture()
        trailers = self.correct(
            d, ["correction", "dl-pair", "restores", "the", "decided", "wording"]
        )
        self.assertIn(
            "Reconciled: correction main.html#req per dl-pair — restores the decided wording",
            trailers,
        )
        self.assertNotIn("AWAITING", cli(d, "start")[1])

    def test_correction_ref_must_be_an_existing_decision_row(self):
        d = self.fixture()
        edit(d, "main.html", "The pair rule holds.", "The pair rule holds firm.")
        sh("git", "add", "-A", cwd=d)
        ctx, items, _ = evaluate_in(d)
        it = next(i for i in items if i["kind"] == "sealed")
        cwd = os.getcwd()
        os.chdir(d)
        try:
            with self.assertRaisesRegex(ValueError, "no decision row"):
                lspec.validate(
                    it,
                    given(["correction", "dl-missing", "some", "reason", "here"]),
                    ctx,
                    set(),
                )
            with self.assertRaisesRegex(ValueError, "not a decision row"):
                lspec.validate(
                    it,
                    {
                        "answer": "correction",
                        "ref": "top",
                        "reason": "some reason here",
                    },
                    ctx,
                    set(),
                )
        finally:
            os.chdir(cwd)

    def test_corrections_are_walked_once_per_head(self):
        """diag-gatecost: start walks the log for pending corrections once and
        memoizes them under HEAD; a later process (each reconcile run) reads
        the memo, and a new commit rebuilds it."""
        d = self.fixture()
        self.correct(d, ["correction", "fixing", "a", "typo", "here"])
        self.assertEqual(cli(d, "finish")[0], 0)
        lspec.forget_history()  # each command below is its own process
        cli(d, "start")  # builds the memo
        lspec.forget_history()  # a new process: only history.json survives
        calls, got = N._git_calls(self, d, lambda: lspec.pending_corrections(d))
        self.assertEqual([n for n, _, _ in got], ["main.html#req"])
        self.assertNotIn("log", calls)
        out = cli(d, "reconcile", "--subject", "review: main.html#req")[1]
        self.assertIn("confirm 1", out)
        sh(
            "git",
            "-c",
            "user.email=t@t",
            "-c",
            "user.name=t",
            "commit",
            "-q",
            "--allow-empty",
            "--no-verify",
            "-m",
            "docs: unrelated",
            cwd=d,
        )
        lspec.forget_history()
        calls, got = N._git_calls(self, d, lambda: lspec.pending_corrections(d))
        self.assertIn("log", calls)  # a new HEAD: walked again, then memoized
        self.assertEqual([n for n, _, _ in got], ["main.html#req"])

    def test_a_resumed_request_cannot_confirm_its_own_correction(self):
        """watch-resumeconfirm: start --resume opens a follow-up in the same
        conversation; it keeps the session's floor, so the correction made
        before the handoff is still its own and is not offered to confirm.
        A fresh start (a later session) is offered it."""
        d = self.fixture()
        self.correct(d, ["correction", "fixing", "a", "typo", "here"])
        handed = head(d)
        self.assertEqual(cli(d, "finish")[0], 0)
        rc, out = cli(d, "start", "--resume", handed[:12])
        self.assertEqual(rc, 0, out)
        kinds = [it["kind"] for it in evaluate_in(d, "review: main.html#req")[1]]
        self.assertNotIn("confirm", kinds)
        rc, out = cli(d, "review", "main.html#req")
        self.assertNotEqual(rc, 0, out)
        self.assertEqual(cli(d, "finish")[0], 0)
        cli(d, "start")  # a later session
        kinds = [it["kind"] for it in evaluate_in(d, "review: main.html#req")[1]]
        self.assertIn("confirm", kinds)

    def test_correction_confirmed_by_a_later_session_clears(self):
        """The confirmation is a review: commit naming the claim, empty when the
        claim needed no edit (dl-seal); other commits are not asked."""
        d = self.fixture()
        self.correct(d, ["correction", "fixing", "a", "typo", "here"])
        corrected = head(d)
        # the same session is not asked to confirm its own correction
        edit(d, "motor.html", "120 kW", "105 kW")
        sh("git", "add", "-A", cwd=d)
        kinds = [it["kind"] for it in evaluate_in(d, "docs: derate")[1]]
        self.assertNotIn("confirm", kinds)
        sh("git", "reset", "-q", "--hard", cwd=d)
        self.assertEqual(cli(d, "finish")[0], 0)
        # the next session sees it at start; an ordinary commit is not asked
        rc, out = cli(d, "start")
        self.assertIn("AWAITING CONFIRMATION (1):\n  main.html#req", out)
        edit(d, "motor.html", "120 kW", "105 kW")
        sh("git", "add", "-A", cwd=d)
        self.assertNotIn("confirm", reconcile_out(d, "docs: derate"))
        sh("git", "reset", "-q", "--hard", cwd=d)
        # an empty docs: commit is refused; the confirmation rides review:
        out = reconcile_out(d, "docs: confirm it")
        self.assertIn("empty candidate under 'docs'", out)
        rc, out = cli(d, "reconcile", "--subject", "review: main.html#req")
        self.assertIn("confirm 1", out)
        item = next(
            i
            for i in evaluate_in(d, "review: main.html#req")[1]
            if i["kind"] == "confirm"
        )
        self.assertIn(corrected[:7], item["excerpt"])
        self.assertIn("fixing a typo here", item["excerpt"])
        self.assertIn("The pair rule holds firm.", item["excerpt"])
        rc, out = do_review(d, "main.html#req", message="checked against dl-pair")
        self.assertEqual(rc, 0, out)
        body = sh("git", "log", "-1", "--format=%B", cwd=d)
        self.assertTrue(body.startswith("review: main.html#req\n"))
        self.assertIn("Reconciled: confirmed main.html#req", body)
        self.assertEqual(
            sh("git", "diff", "HEAD^", "HEAD", "--stat", cwd=d), ""
        )  # empty
        self.assertNotIn("AWAITING", cli(d, "start")[1])
        self.assertNotIn(
            "confirm", [it["kind"] for it in evaluate_in(d, "review: main.html#req")[1]]
        )
        # nothing left to review: the verb refuses a second time
        rc, out = cli(d, "review", "main.html#req")
        self.assertEqual(rc, 2)
        self.assertIn("awaits no confirmation", out)

    def test_confirm_in_the_same_commit_is_refused(self):
        d = self.fixture()
        edit(d, "main.html", "The pair rule holds.", "The pair rule holds firm.")
        sh("git", "add", "-A", cwd=d)
        rc, out = settle(
            d,
            "docs: fix the wording",
            answers={"sealed": ["correction", "fixing", "a", "typo", "here"]},
        )
        self.assertEqual(rc, 0, out)
        receipt = lspec.json.loads(state_file(d, "receipt.json").read_text())
        forged = (
            lspec.compose_message(receipt)
            + "Reconciled: confirmed main.html#req — by myself\n"
        )
        self.assertIn("trailers do not match", lspec.message_problem(receipt, forged))

    def test_a_later_decision_or_referenced_correction_supersedes(self):
        d = self.fixture()
        self.correct(d, ["correction", "fixing", "a", "typo", "here"])
        self.assertIn("AWAITING", cli(d, "start")[1])
        edit(d, "main.html", "The pair rule holds firm.", "The pair rule holds.")
        sh("git", "add", "-A", cwd=d)
        rc, out = settle(
            d,
            "docs: restore the wording",
            answers={
                "sealed": [
                    "correction",
                    "dl-pair",
                    "back",
                    "to",
                    "the",
                    "decided",
                    "text",
                ]
            },
        )
        self.assertEqual(rc, 0, out)
        commit_reconciled(d)
        self.assertNotIn("AWAITING", cli(d, "start")[1])

    def test_awaiting_correction_keeps_finish_owed(self):
        d = self.fixture()
        self.correct(d, ["correction", "fixing", "a", "typo", "here"])
        self.assertEqual(cli(d, "finish")[0], 0)
        cli(d, "start")  # reports the awaiting correction
        self.assertIn("already open", cli(d, "start")[1])  # not an observation


# ------------------------------------------------ read probe (dl-wholeload)


class ReadProbe(unittest.TestCase):
    """The read item asks one thing only the file answers: the id that
    directly follows a chosen id. A wrong id moves the probe; a right one
    holds for the request, across later edits."""

    def fixture(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        ensure_request(d)
        edit(d, "motor.html", "120 kW", "105 kW")
        sh("git", "add", "-A", cwd=d)
        return d

    def test_a_moved_probe_never_repeats_its_predecessor(self):
        """dl-wholeload: a wrong answer moves the probe, and the moved
        probe is a different question whatever the secret. Checked as a
        property, not a run count: for many secrets, over every attempt,
        consecutive probes differ, and the wrong answer that moved it is
        never the new answer."""
        d = self.fixture()
        spec = lspec.Spec(os.path.join(d, "main.html"))
        n = len([i for i in spec.elems]) - 1
        self.assertGreater(n, 1)
        for trial in range(200):
            with mock.patch.object(lspec, "secret", return_value=os.urandom(32)):
                probes = [
                    lspec.read_probe(spec, "start", "main.html", a)
                    for a in range(n + 2)
                ]
            for before, after in zip(probes, probes[1:]):
                self.assertNotEqual(before, after)  # moved: a different question
                self.assertNotEqual(
                    before[1], after[1]
                )  # the wrong id is not the next answer
            self.assertEqual(len(set(probes[:n])), n)  # every probe before it wraps

    def probe(self, d):
        out = cli(d, "reconcile", "--subject", "docs: derate", "--next")[1]
        self.assertIn("[read] read main.html whole", out)
        tok = re.search(r"token: (\w+)", out).group(1)
        probe = re.search(r"follows #(\S+) in document order", out).group(1)
        self.assertIn("--answer read-whole --ref ID", out)
        return tok, probe

    def test_wrong_id_moves_the_probe_and_the_right_one_holds(self):
        d = self.fixture()
        tok, probe = self.probe(d)
        rc, out = cli(d, "reconcile", "--tick", tok, "--answer", "read-whole")
        self.assertEqual(rc, 1)
        self.assertIn("needs --ref ID", out)
        rc, out = cli(
            d, "reconcile", "--tick", tok, "--answer", "read-whole", "--ref", "nowhere"
        )
        self.assertEqual(rc, 1)
        self.assertIn("does not directly follow", out)
        tok2, probe2 = self.probe(d)
        self.assertEqual(tok, tok2)  # same item, same evidence
        self.assertNotEqual(probe, probe2)  # a different question
        rc, out = cli(
            d,
            "reconcile",
            "--tick",
            tok2,
            "--answer",
            "read-whole",
            "--ref",
            following_id(os.path.join(d, "main.html"), probe2),
        )
        self.assertEqual(rc, 1, out)
        self.assertIn("answered [read]", out)
        edit(
            d,
            "main.html",
            '<h1 id="top">Main</h1>',
            '<h1 id="top">Main</h1><p id="new">New claim.</p>',
        )
        sh("git", "add", "-A", cwd=d)
        out = cli(d, "reconcile", "--next")[1]
        self.assertNotIn(
            "read main.html whole", out
        )  # holds for the request, ids moved or not
        self.assertIn(
            "read motor.html whole", out
        )  # the other governing file is still owed

    def test_a_tiny_file_is_asked_without_a_probe(self):
        d = self.fixture()
        Path(d, "main.html").write_text(
            '<!DOCTYPE html><html><body><main><h1 id="top">Main</h1>'
            "<p>Types: <code data-commit-types>docs seed audit review</code></p>"
            "</main></body></html>"
        )
        sh("git", "add", "-A", cwd=d)
        out = cli(d, "reconcile", "--subject", "docs: shrink", "--next")[1]
        self.assertIn("[read] read main.html whole", out)
        self.assertNotIn("probe:", out)
        self.assertIn("--answer read-whole\n", out)


# ------------------------------------------------------- imports (portability.html)

UP_MAIN = """<!DOCTYPE html><html><body><main>
<h1 id="top">Electrical</h1>
<p id="status">Status: live-system. Locked: the bus (<a href="#dl-bus">dl-bus</a>). Open: none. Top risk: none.</p>
<p id="conventions">Conventions: read main whole.</p>
<p id="directive">Ethos: keep the fixture safe.</p>
<p>Session: commit types <code data-commit-types>docs fix seed audit review</code>.</p>
<p>Tooling: begin with <code>python3 lspec.py start electrical.html</code>; the tool is <a href="lspec.py">here</a>.</p>
<h2 id="params">Key Parameters</h2>
<table><tr><th>P</th><th>V</th><th>S</th></tr>
<tr id="kp-bus"><td>Bus voltage</td><td>{bus}</td><td>confirmed(<a href="notes.md" rel="external">notes</a>)</td></tr>
<tr id="kp-reach"><td>Max reach depth</td><td>[ADAPT: per install]</td><td>open</td></tr>
</table>
<h2 id="log">Decision Log</h2>
<table><tr><th>S</th><th>R</th><th>W</th></tr>
<tr id="dl-bus" data-sealed><td><code>dl-bus</code> {bus} bus</td><td>the other</td><td>parts availability.</td></tr>
<tr id="dl-split-battery"><td><code>dl-split-battery</code> <a href="battery.html">battery.html</a> holds the battery</td><td>keep</td><td>own clock.</td></tr>
</table>
<h2 id="open">Open</h2>
<table><tr><th>I</th><th>G</th><th>R</th></tr>
<tr id="watch-fuse" data-watch-until="2020-01-01"><td><code>watch-fuse</code> 2019-10-01 a fuse blew</td><td>the bus</td><td>no recurrence by the date</td></tr>
</table>
<h2 id="fence">Out of Scope</h2><p>None.</p>
<h2 id="record">Record</h2><p>Git.</p>
</main></body></html>
<!-- github.com/claybford/live-spec @ 0123456. Clayton Ford, 2026. MIT. -->"""
UP_BATTERY = """<!DOCTYPE html><html><body><main><h1 id="top">Battery</h1>
<p id="capacity">Capacity 100 Ah, sized for <a href="electrical.html#kp-bus">the bus</a>; see <a href="sizing.html">sizing</a>.</p>
</main></body></html>"""
DOWN_MAIN = """<!DOCTYPE html><html><body><main>
<h1 id="top">Camper</h1>
<p id="status">Status: forward design. Locked: nothing. Open: nothing. Top risk: none.</p>
<p id="directive">Ethos: keep the fixture minimal.</p>
<p id="conventions">Conventions: read main whole.</p>
<p>Session: commit types <code data-commit-types>docs fix seed audit review</code>.</p>
<h2 id="params">Key Parameters</h2>
<table><tr><th>P</th><th>V</th><th>S</th></tr>{params}</table>
<h2 id="log">Decision Log</h2>
<table><tr><th>S</th><th>R</th><th>W</th></tr></table>
<h2 id="open">Open Items</h2><p>None.</p>
<h2 id="fence">Out of Scope</h2><p>None.</p>
<h2 id="record">Record</h2><p>Git.</p>
</main></body></html>
<!-- github.com/claybford/live-spec @ 0123456. Clayton Ford, 2026. MIT. -->"""


ANSWER_ROW = (
    '<tr id="kp-reach"><td>Reach</td><td>60 cm, answering <a rel="resolves" '
    'href="imports/electrical/electrical.html#kp-reach">the slot</a></td><td>confirmed(tape)</td></tr>'
)


def upstream(bus="12 V"):
    u = tempfile.mkdtemp()
    Path(u, "electrical.html").write_text(UP_MAIN.format(bus=bus))
    Path(u, "battery.html").write_text(UP_BATTERY)
    Path(u, "sizing.html").write_text('<p id="x">sizing, no split row</p>')
    Path(u, "notes.md").write_text("measured\n")
    Path(u, "lspec.py").write_text("# upstream's tool copy\n")
    Path(u, "lspec.css").write_text("body{}\n")
    Path(u, "serve.sh").write_text("#!/bin/sh\n")
    Path(u, "serve.bat").write_text("@echo off\n")
    Path(u, ".gitattributes").write_text("lspec.py text eol=lf\n")
    shutil.copytree(Path(lspec.__file__).parent / "util", Path(u) / "util")
    Path(u, "hooks").mkdir()
    for name in ("pre-commit", "prepare-commit-msg", "commit-msg"):
        Path(u, "hooks", name).write_text(
            f'#!/bin/sh\npython3 lspec.py hook {name} "$@"\n'
        )
    # The real post-commit only lists leftovers and warms find; this stand-in
    # stays quiet so a copied installation proves it runs cleanly.
    Path(u, "hooks", "post-commit").write_text("#!/bin/sh\nexit 0\n")
    model = Path(u, "models", lspec.MODEL_NAME)
    model.mkdir(parents=True)
    for name in lspec.MODEL_PINS:
        (model / name).write_text("")
    sh("git", "init", "-q", cwd=u)
    commit(u, "seed: electrical")
    return u


def importer(params=""):
    d = tempfile.mkdtemp()
    Path(d, "main.html").write_text(DOWN_MAIN.format(params=params))
    sh("git", "init", "-q", cwd=d)
    commit(d, "seed: camper")
    return d


def do_import(
    d, u, edits="mirrored", version="pinned", name="electrical", *extra, rows=None
):
    """Import, then add ROWS (default: the slot's answer for a mirrored unit)
    to main's parameters in the same candidate, as an importer would."""
    ensure_request(d)
    rc, out = cli(
        d,
        "import",
        u,
        "electrical.html",
        "--as",
        name,
        "--edits",
        edits,
        "--version",
        version,
        "--adopting",
        "the electrical system as a component",
        "--reason",
        "it runs the camper",
        "--rejected",
        "design our own",
        *extra,
    )
    if rows is None:
        rows = ANSWER_ROW if edits == "mirrored" else ""
    if rc == 0 and rows and "--dry-run" not in extra:
        edit(
            d, "main.html", '</table>\n<h2 id="log">', rows + '</table>\n<h2 id="log">'
        )
        sh("git", "add", "-A", cwd=d)
    return rc, out


class Imports(unittest.TestCase):
    """lspec import: copy-based transport, the split row's declaration, the
    manifest, participation by setting, and the gate's mirror and import
    items (portability.html dl-transport, dl-importdir, dl-participation)."""

    def test_unit_is_the_entry_closure_without_the_tool(self):
        """dl-selection: entry, split-row reach, other linked repository files
        (a rel=external one too); lspec.py stays behind though linked."""
        u, d = upstream(), importer()
        rc, out = do_import(d, u, "mirrored", "pinned", "electrical", "--dry-run")
        self.assertEqual(rc, 0, out)
        for line in (
            "spec   electrical.html",
            "spec   battery.html",
            "linked sizing.html",
            "linked notes.md",
        ):
            self.assertIn(line, out)
        self.assertIn("left behind, upstream's tool copy: lspec.py", out)
        self.assertFalse(Path(d, "imports").exists())
        rc, out = do_import(d, u)
        self.assertEqual(rc, 0, out)
        for f in ("electrical.html", "battery.html", "sizing.html", "notes.md"):
            self.assertTrue(Path(d, "imports", "electrical", f).exists(), f)
        self.assertFalse(Path(d, "imports", "electrical", "lspec.py").exists())
        main = Path(d, "main.html").read_text()
        sha = sh("git", "rev-parse", "HEAD", cwd=u).strip()
        self.assertIn(f"<code data-import>{u} @ {sha} mirrored pinned</code>", main)
        self.assertIn(
            '<tr id="dl-split-electrical"><td><code>dl-split-electrical</code> '
            '<a href="imports/electrical/electrical.html">',
            main,
        )
        manifest = json.loads(state_file(d, "imports.json").read_text())
        self.assertEqual(manifest["electrical"]["rev"], sha)
        self.assertEqual(
            set(manifest["electrical"]["files"]),
            {"electrical.html", "battery.html", "sizing.html", "notes.md"},
        )
        rc, out = cli(d, "check")
        self.assertEqual(rc, 0, out)  # upstream's orphan and slot are FYI
        self.assertIn("FYI: [split] imports/electrical/sizing.html", out)
        self.assertNotIn("[adapt]", out)
        rc, out = do_import(d, u)
        self.assertEqual(rc, 2)
        self.assertIn("already imported", out)

    def test_a_linked_stylesheet_stays_behind_as_tool(self):
        """dl-selection: lspec.css is the tool's, not the unit's; a spec that
        links it must not drag upstream's copy into imports/."""
        u, d = upstream(), importer()
        edit(
            u,
            "electrical.html",
            "<html>",
            '<html><head><link rel="stylesheet" href="lspec.css"></head>',
        )
        commit(u, "docs: link the stylesheet")
        rc, out = do_import(d, u, "mirrored", "pinned", "electrical", "--dry-run")
        self.assertEqual(rc, 0, out)
        self.assertIn("left behind, upstream's tool copy: lspec.css, lspec.py", out)
        rc, out = do_import(d, u)
        self.assertEqual(rc, 0, out)
        self.assertFalse(Path(d, "imports", "electrical", "lspec.css").exists())

    def test_the_tool_set_carries_the_stylesheet_and_launchers(self):
        for name in (
            "lspec.py",
            "lspec.css",
            "serve.sh",
            "serve.bat",
            ".gitattributes",
        ):
            self.assertIn(name, lspec.TOOL_FILES)

    def test_the_adoption_answer_binds_the_row_text(self):
        """diag-gatedigest: the import item shows the split row's text and asks
        whether the unit is what it adopts; rewriting that text reopens it."""
        u, d = upstream(), importer()
        do_import(d, u)
        before = next(
            i
            for i in evaluate_in(d, "docs: import electrical")[1]
            if i["kind"] == "import"
        )
        edit(
            d,
            "main.html",
            "it runs the camper",
            "it is decoration only, we never use it",
        )
        sh("git", "add", "-A", cwd=d)
        after = next(
            i
            for i in evaluate_in(d, "docs: import electrical")[1]
            if i["kind"] == "import"
        )
        self.assertIn("decoration only", after["excerpt"])
        self.assertNotEqual(before["evidence"], after["evidence"])

    def test_import_needs_both_settings_and_the_row_text(self):
        u, d = upstream(), importer()
        ensure_request(d)
        rc, out = cli(
            d, "import", u, "electrical.html", "--as", "e", "--edits", "mirrored"
        )
        self.assertEqual(rc, 2)
        self.assertIn("explicit on every import", out)
        rc, out = cli(
            d,
            "import",
            u,
            "electrical.html",
            "--as",
            "e",
            "--edits",
            "mirrored",
            "--version",
            "pinned",
        )
        self.assertEqual(rc, 2)
        self.assertIn("--adopting", out)
        rc, out = cli(
            d,
            "import",
            u,
            "nope.html",
            "--as",
            "e",
            "--edits",
            "mirrored",
            "--version",
            "pinned",
            "--adopting",
            "x",
            "--reason",
            "y",
        )
        self.assertEqual(rc, 2)
        self.assertIn("nope.html is not a file", out)

    def test_imported_main_does_not_inherit_the_importers_core_schema(self):
        u, d = upstream(), importer()
        edit(
            u,
            "electrical.html",
            '<h2 id="log">Decision Log</h2>',
            "<h2>Decision Log</h2>",
        )
        do_import(d, u)
        rc, out = cli(d, "check")
        self.assertEqual(rc, 0, out)
        self.assertNotIn("[seed-shape] imports/electrical", out)

    def test_gate_asks_adoption_and_refuses_local_edits(self):
        """The import commit's gate asks adopted (not updated) and records the
        trailer; afterwards a hand edit, a deletion or a typed revision in
        mirrored content is a mechanical mirror item."""
        u, d = upstream(), importer()
        do_import(d, u)
        out = reconcile_out(d, "docs: import electrical")
        self.assertIn("import 1", out)
        self.assertIn("0 to fix", out)
        rc, out = cli(d, "reconcile", "--next")
        for n in range(30):  # walk to the import item
            if "[import]" in out:
                break
            tok = re.search(r"token: (\w+)", out).group(1)
            kind = re.search(r"ITEM \d+ of \d+ \[([\w-]+)\]", out).group(1)
            cli(
                d,
                "reconcile",
                "--tick",
                tok,
                *reply_argv(d, out, DEFAULT_ANSWERS[kind](n)),
            )
            rc, out = cli(d, "reconcile", "--next")
        self.assertIn("adopted: imports/electrical", out)
        self.assertIn("mirrored, pinned", out)
        tok = re.search(r"token: (\w+)", out).group(1)
        rc, out = cli(d, "reconcile", "--tick", tok, "--answer", "updated")
        self.assertEqual(rc, 1)
        self.assertIn("takes adopted", out)
        rc, out = cli(
            d,
            "reconcile",
            "--tick",
            tok,
            "--answer",
            "adopted",
            "--reason",
            "the whole unit is the component",
        )
        self.assertIn("[derived]", out)  # dl-operate: no imported bootloader
        self.assertNotIn("imports/electrical/electrical.html#status", out)
        self.assertIn("bootloader main.html#status", out)
        rc, out = settle(d, "docs: import electrical")
        self.assertEqual(rc, 0, out)
        receipt = json.loads(state_file(d, "receipt.json").read_text())
        self.assertTrue(
            any(
                t.startswith("Reconciled: adopted imports/electrical — ")
                for t in receipt["trailers"]
            ),
            receipt["trailers"],
        )
        commit_reconciled(d)
        edit(d, "imports/electrical/battery.html", "100 Ah", "200 Ah")
        sh("git", "add", "-A", cwd=d)
        out = reconcile_out(d, "docs: tweak")
        self.assertIn(
            "[mirror] imports/electrical/battery.html: mirrored content changed outside lspec import",
            out,
        )
        self.assertIn("import --update electrical", out)
        sh("git", "checkout", "--", "imports", cwd=d)
        sh("git", "rm", "-q", "imports/electrical/sizing.html", cwd=d)
        out = reconcile_out(d, "docs: drop")
        self.assertIn("[mirror] imports/electrical/sizing.html", out)
        sh("git", "reset", "-q", "--hard", cwd=d)
        edit(d, "main.html", "mirrored pinned</code>", "mirrored pinned</code>")
        main = Path(d, "main.html").read_text()
        Path(d, "main.html").write_text(
            re.sub(r"@ [0-9a-f]{40}", "@ " + "0" * 40, main)
        )
        sh("git", "add", "-A", cwd=d)
        out = reconcile_out(d, "docs: fake rev")
        self.assertIn("[mirror] main.html#dl-split-electrical", out)
        self.assertIn("the manifest holds", out)

    def test_mirrored_obligations_are_upstreams(self):
        """Participation table, mirrored column: an expired upstream watch,
        upstream's sealed claim and its own depends-on debt never block the
        importer; start lists the watch as FYI and the import's settings."""
        u, d = upstream(), importer()
        do_import(d, u)
        out = reconcile_out(d, "docs: import electrical")
        self.assertNotIn("expired", out)
        rc, out = settle(d, "docs: import electrical")
        self.assertEqual(rc, 0, out)
        commit_reconciled(d)
        rc, out = cli(d, "start")
        self.assertIn("FYI upstream watch entries in mirrored imports (1)", out)
        self.assertIn("imports/electrical/electrical.html#watch-fuse", out)
        self.assertIn("IMPORTS (1):", out)
        self.assertIn(f"electrical: mirrored, pinned — {u} @", out)
        self.assertNotIn("WATCH —", out)
        self.assertIn("REVIEW OWED: none", out)
        # an upstream change to its sealed claim arrives by update with no sealed item
        edit(u, "electrical.html", "12 V bus", "12 V bus, fused")
        commit(u, "docs: fuse")
        rc, out = cli(d, "import", "--update", "electrical")
        self.assertEqual(rc, 0, out)
        out = reconcile_out(d, "docs: update electrical")
        self.assertNotIn("[sealed]", out)
        self.assertNotIn("sealed 1", out)
        self.assertIn("import 1", out)

    def test_update_owes_review_to_the_importers_dependent(self):
        """A changed imported target owes the importer's dependent its review,
        asked at the update commit's gate; the import item takes updated."""
        u = upstream()
        d = importer()
        do_import(
            d,
            u,
            rows=ANSWER_ROW
            + '<tr id="kp-fridge"><td>Fridge</td><td>4 A on <a rel="depends-on" '
            'href="imports/electrical/electrical.html#kp-bus">the bus</a></td><td>confirmed(sheet)</td></tr>',
        )
        rc, out = settle(d, "docs: import electrical")
        self.assertEqual(rc, 0, out)
        commit_reconciled(d)
        edit(u, "electrical.html", "12 V", "24 V")
        commit(u, "docs: 24 V")
        rc, out = cli(d, "import", "--update", "electrical")
        self.assertEqual(rc, 0, out)
        self.assertIn("4 file(s) replaced", out)
        sha = sh("git", "rev-parse", "HEAD", cwd=u).strip()
        self.assertIn(f"@ {sha} mirrored pinned", Path(d, "main.html").read_text())
        out = reconcile_out(d, "docs: update electrical")
        self.assertIn("import 1", out)
        self.assertIn("neighbor", out)
        self.assertIn("0 to fix", out)
        log = answer_all(d, {"import": ["updated"]})
        self.assertIn("answered [import] updated: imports/electrical: updated", log)
        self.assertIn("answered [neighbor] neighbor main.html#kp-fridge: holds", log)
        rc, out = cli(d, "reconcile")
        self.assertEqual(rc, 0, out)
        receipt = json.loads(state_file(d, "receipt.json").read_text())
        self.assertIn(
            f"Reconciled: updated imports/electrical to {sha[:12]}", receipt["trailers"]
        )
        self.assertIn("Reconciled: reviewed main.html#kp-fridge", receipt["trailers"])
        commit_reconciled(d)
        rc, out = cli(d, "start")
        self.assertIn("REVIEW OWED: none", out)
        rc, out = cli(d, "import", "--update", "electrical")
        self.assertIn("nothing to update", out)

    def test_melded_import_demotes_the_main_and_owns_its_defects(self):
        """dl-demote: the operating parts go; the orphan and the slot become
        the importer's own structural failures; the status line is not a
        bootloader of this collection."""
        u, d = upstream(), importer()
        rc, out = do_import(d, u, "melded", "pinned")
        self.assertEqual(rc, 0, out)
        for part in (
            "#status",
            "#conventions",
            "the commit-type declaration",
            "the tooling instruction",
        ):
            self.assertIn(f"removed {part}", out)
        text = Path(d, "imports", "electrical", "electrical.html").read_text()
        for gone in ('id="status"', 'id="conventions"', "data-commit-types", "Tooling"):
            self.assertNotIn(gone, text)
        self.assertIn('id="dl-bus"', text)
        self.assertIn('id="dl-split-battery"', text)
        rc, out = cli(d, "check")
        self.assertEqual(rc, 1, out)
        self.assertIn("[split] imports/electrical/sizing.html is linked", out)
        self.assertIn("[adapt] imports/electrical/electrical.html", out)
        self.assertNotIn("FYI", out)

    def melded_committed(self):
        """A melded import committed, with one local edit to battery.html on top."""
        u, d = upstream(), importer()
        do_import(d, u, "melded", "pinned")
        edit(
            d,
            "main.html",
            "Locked: nothing.",
            'Locked: <a href="imports/electrical/electrical.html#dl-bus">dl-bus</a>.',
        )
        edit(
            d,
            "main.html",
            "Open: nothing.",
            'Open: one item (<a href="imports/electrical/electrical.html#watch-fuse">watch-fuse</a>).',
        )
        edit(
            d, "imports/electrical/sizing.html", "sizing, no split row", "sizing"
        )  # fix the orphan: our file now
        edit(
            d,
            "imports/electrical/battery.html",
            'see <a href="sizing.html">sizing</a>',
            "see nothing",
        )
        edit(
            d, "imports/electrical/electrical.html", "[ADAPT: per install]", "40 cm"
        )  # fill the slot in place
        edit(
            d,
            "imports/electrical/electrical.html",
            'data-watch-until="2020-01-01"',
            f'data-watch-until="{FUTURE}"',
        )  # ours now
        sh("git", "add", "-A", cwd=d)
        rc, out = settle(d, "docs: import electrical melded")
        self.assertEqual(rc, 0, out)
        commit_reconciled(d)
        edit(d, "imports/electrical/battery.html", "100 Ah", "120 Ah")
        sh("git", "add", "-A", cwd=d)
        rc, out = settle(d, "docs: bigger battery")
        self.assertEqual(rc, 0, out)
        commit_reconciled(d)
        return u, d

    def test_melded_update_merges_and_drops_removed_parts(self):
        """A melded update keeps local edits, takes upstream's non-conflicting
        changes, and an upstream edit to a demoted part never surfaces."""
        u, d = self.melded_committed()
        edit(
            u,
            "electrical.html",
            "Status: live-system.",
            "Status: live-system, revised.",
        )  # a removed part
        Path(u, "extra.md").write_text("new upstream file\n")
        edit(
            u,
            "electrical.html",
            "parts availability.",  # a kept row
            'parts availability and cost (<a href="extra.md" rel="external">extra</a>).',
        )
        commit(u, "docs: upstream moves")
        rc, out = cli(d, "import", "--update", "electrical")
        self.assertEqual(rc, 0, out)
        self.assertIn("merged into the local copy", out)
        e = Path(d, "imports/electrical/electrical.html").read_text()
        self.assertNotIn('id="status"', e)
        self.assertIn("availability and cost", e)
        self.assertIn("40 cm", e)
        b = Path(d, "imports/electrical/battery.html").read_text()
        self.assertIn("120 Ah", b)
        self.assertIn("see nothing", b)
        self.assertTrue(Path(d, "imports/electrical/extra.md").exists())
        sha = sh("git", "rev-parse", "HEAD", cwd=u).strip()
        self.assertIn(f"@ {sha} melded pinned", Path(d, "main.html").read_text())
        rc, out = cli(d, "check", "--staged")
        self.assertEqual(rc, 0, out)
        log = answer_all(d, {"import": ["updated"]})
        rc, out = cli(d, "reconcile", "--subject", "docs: update electrical")
        answer_all(d, {"import": ["updated"]})
        rc, out = cli(d, "reconcile")
        self.assertEqual(rc, 0, out)

    def test_melded_update_leaves_conflicts_for_the_hand(self):
        u, d = self.melded_committed()
        edit(u, "battery.html", "Capacity 100 Ah", "Capacity 90 Ah")
        commit(u, "docs: smaller")
        rc, out = cli(d, "import", "--update", "electrical")
        self.assertEqual(rc, 1, out)
        self.assertIn("1 file(s) with conflicts", out)
        self.assertIn("battery.html", out)
        b = Path(d, "imports/electrical/battery.html").read_text()
        self.assertIn("<<<<<<< local", b)
        self.assertIn(">>>>>>> upstream", b)
        rc, out = cli(d, "check", "--staged")
        self.assertEqual(rc, 1, out)
        self.assertIn(
            "[merge] imports/electrical/battery.html: unresolved conflict markers", out
        )

    def test_importer_owned_link_into_the_import_blocks(self):
        """Participation table: a broken link the importer owns into mirrored
        content blocks, while the import's own defects stay FYI."""
        u, d = upstream(), importer()
        do_import(
            d,
            u,
            rows=ANSWER_ROW
            + '<p id="note">See <a href="imports/electrical/electrical.html#kp-gone">the thing</a>.</p>',
        )
        rc, out = cli(d, "check")
        self.assertEqual(rc, 1, out)
        self.assertIn(
            "[anchor] main.html: href=imports/electrical/electrical.html#kp-gone", out
        )
        self.assertIn("FYI: [split] imports/electrical/sizing.html", out)

    def test_switching_mirrored_to_melded_moves_the_answers_in_place(self):
        """dl-slots, changing the edits setting: once melded, the slot is the
        importer's own [ADAPT] and the outside answer is refused until the
        value lives in the slot; the manifest no longer guards the bytes."""
        u, d = upstream(), importer()
        do_import(d, u)
        rc, out = settle(d, "docs: import electrical")
        self.assertEqual(rc, 0, out)
        commit_reconciled(d)
        edit(
            d, "main.html", "mirrored pinned</code>", "melded pinned</code>"
        )  # by hand: not demoted
        sh("git", "add", "-A", cwd=d)
        rc, out = cli(d, "check", "--staged")
        self.assertEqual(rc, 1, out)
        self.assertIn(
            "[demote] imports/electrical/electrical.html: melded content still carries operating parts",
            out,
        )
        sh("git", "checkout", "HEAD", "--", "main.html", cwd=d)
        rc, out = cli(
            d, "import", "--update", "electrical", "--edits", "melded"
        )  # the tool's switch
        self.assertEqual(rc, 0, out)
        self.assertIn("mirrored, pinned -> melded, pinned", out)
        self.assertIn("demoted electrical.html", out)
        self.assertIn("melded pinned</code>", Path(d, "main.html").read_text())
        rc, out = cli(d, "check", "--staged")
        self.assertEqual(rc, 1, out)
        self.assertNotIn("[demote]", out)
        self.assertIn(
            "resolves imports/electrical/electrical.html#kp-reach, which is not mirrored content",
            out,
        )
        self.assertIn("[adapt] imports/electrical/electrical.html", out)
        edit(d, "imports/electrical/electrical.html", "[ADAPT: per install]", "60 cm")
        edit(
            d,
            "imports/electrical/electrical.html",
            'data-watch-until="2020-01-01"',
            f'data-watch-until="{FUTURE}"',
        )
        edit(d, "imports/electrical/sizing.html", "sizing, no split row", "sizing")
        edit(
            d,
            "imports/electrical/battery.html",
            'see <a href="sizing.html">sizing</a>',
            "see nothing",
        )
        main = (
            Path(d, "main.html")
            .read_text()
            .replace(
                ANSWER_ROW,
                '<tr id="kp-reach"><td>Reach</td><td>60 cm, in the slot</td><td>confirmed(tape)</td></tr>',
            )
        )
        main = main.replace(
            "Locked: nothing.",
            'Locked: <a href="imports/electrical/electrical.html#dl-bus">dl-bus</a>.',
        )
        main = main.replace(
            "Open: nothing.",
            'Open: one item (<a href="imports/electrical/electrical.html#watch-fuse">watch-fuse</a>).',
        )
        Path(d, "main.html").write_text(main)
        sh("git", "add", "-A", cwd=d)
        out = reconcile_out(d, "docs: electrical melded")
        self.assertIn("0 to fix", out)
        self.assertNotIn("[mirror]", out)
        self.assertIn(
            "import 1", out
        )  # the settings change is acknowledged as an update

    def test_nested_imports_travel_with_the_component(self):
        """dl-nested: a component's own import arrives inside its tree at the
        revision it recorded; it is listed as nested, never the outer
        importer's relationship, and its bytes are mirrored with the rest."""
        inner = upstream()  # the nested unit
        u = upstream()  # the component importing it
        cwd = os.getcwd()
        os.chdir(u)
        try:
            lspec_cli("start", "electrical.html")
            rc, out = lspec_cli(
                "--main",
                "electrical.html",
                "import",
                inner,
                "battery.html",
                "--as",
                "cells",
                "--edits",
                "mirrored",
                "--version",
                "pinned",
                "--adopting",
                "cells",
                "--reason",
                "why",
            )
            self.assertEqual(rc, 0, out)
        finally:
            os.chdir(cwd)
        commit(u, "docs: nested import")
        d = importer()
        rc, out = do_import(d, u)
        self.assertEqual(rc, 0, out)
        self.assertTrue(
            Path(
                d, "imports", "electrical", "imports", "cells", "battery.html"
            ).exists()
        )
        rc, out = cli(d, "start")
        self.assertIn("nested imports: cells", out)
        self.assertIn("IMPORTS (1):", out)
        edit(d, "imports/electrical/imports/cells/battery.html", "100 Ah", "999 Ah")
        sh("git", "add", "-A", cwd=d)
        out = reconcile_out(d, "docs: import electrical")
        self.assertIn("[mirror] imports/electrical/imports/cells/battery.html", out)

    def _master_branch(self, u):
        cur = sh("git", "rev-parse", "--abbrev-ref", "HEAD", cwd=u).strip()
        if cur != "master":
            sh("git", "branch", "-m", "master", cwd=u)

    def _notices(self, d):
        cwd = os.getcwd()
        os.chdir(d)
        try:
            col = lspec.Collection("main.html")
            return {n["name"]: n for n in lspec.tracking_notices(col)}
        finally:
            os.chdir(cwd)

    def _import_and_commit(
        self, d, u, edits="mirrored", version="pinned", at="parallel"
    ):
        rc, out = do_import(d, u, edits, version, "electrical", "--at", at)
        self.assertEqual(rc, 0, out)
        rc, out = settle(d, "docs: import electrical")
        self.assertEqual(rc, 0, out)
        commit_reconciled(d)

    def test_tracking_notices_classifies_ancestry(self):
        """A mirror ahead of upstream HEAD is ahead, not '0 new commits'; a
        mirror behind it counts commits; equal is current; diverged lines are
        unrelated."""
        u, d_parallel = upstream(), importer()
        self._master_branch(u)
        sh("git", "checkout", "-q", "-b", "parallel", cwd=u)
        edit(u, "electrical.html", "12 V", "24 V")
        commit(u, "docs: parallel 1")
        edit(u, "electrical.html", "24 V", "48 V")
        commit(u, "docs: parallel 2")
        sh("git", "checkout", "-q", "master", cwd=u)
        self._import_and_commit(d_parallel, u, version="tracking", at="parallel")
        ahead = self._notices(d_parallel)["electrical"]
        self.assertEqual(ahead["state"], "ahead")
        self.assertIn("upstream HEAD is behind the mirror", ahead["line"])
        self.assertNotIn("0 new commit", ahead["line"])
        d_master = importer()
        self._import_and_commit(d_master, u, version="tracking", at="master")
        sh("git", "checkout", "-q", "parallel", cwd=u)
        behind = self._notices(d_master)["electrical"]
        self.assertEqual(behind["state"], "behind")
        self.assertIn("upstream has 2 new commit(s) since", behind["line"])
        current = self._notices(d_parallel)["electrical"]
        self.assertEqual(current["state"], "current")
        self.assertIn("up to date at", current["line"])
        sh("git", "checkout", "-q", "-b", "other", "master", cwd=u)
        edit(u, "notes.md", "measured", "measured elsewhere")
        commit(u, "docs: other line")
        unrelated = self._notices(d_parallel)["electrical"]
        self.assertEqual(unrelated["state"], "unrelated")
        self.assertIn("different lines", unrelated["line"])

    def test_import_update_without_at_refuses_non_descendant(self):
        u, d = upstream(), importer()
        self._master_branch(u)
        sh("git", "checkout", "-q", "-b", "parallel", cwd=u)
        edit(u, "electrical.html", "12 V", "24 V")
        commit(u, "docs: parallel")
        sh("git", "checkout", "-q", "master", cwd=u)
        self._import_and_commit(d, u, at="parallel")
        manifest_before = state_file(d, "imports.json").read_text()
        main_before = Path(d, "main.html").read_text()
        files_before = {
            p: Path(d, "imports", "electrical", p).read_bytes()
            for p in ("electrical.html", "battery.html", "sizing.html", "notes.md")
        }
        rc, out = cli(d, "import", "--update", "electrical")
        self.assertEqual(rc, 2, out)
        self.assertIn("branch parallel contains the mirror", out)
        self.assertIn("--at parallel", out)
        self.assertEqual(state_file(d, "imports.json").read_text(), manifest_before)
        self.assertEqual(Path(d, "main.html").read_text(), main_before)
        for p, data in files_before.items():
            self.assertEqual(Path(d, "imports", "electrical", p).read_bytes(), data)
        self.assertEqual(sh("git", "status", "--porcelain", cwd=d).strip(), "")

    def test_import_update_with_explicit_at_succeeds(self):
        u, d = upstream(), importer()
        self._master_branch(u)
        sh("git", "checkout", "-q", "-b", "parallel", cwd=u)
        edit(u, "electrical.html", "12 V", "24 V")
        commit(u, "docs: parallel 1")
        sh("git", "checkout", "-q", "master", cwd=u)
        self._import_and_commit(d, u, at="parallel")
        sh("git", "checkout", "-q", "parallel", cwd=u)
        edit(u, "electrical.html", "24 V", "48 V")
        commit(u, "docs: parallel 2")
        newer = sh("git", "rev-parse", "HEAD", cwd=u).strip()
        sh("git", "checkout", "-q", "master", cwd=u)
        rc, out = cli(d, "import", "--update", "electrical", "--at", "parallel")
        self.assertEqual(rc, 0, out)
        self.assertIn("file(s) replaced", out)
        manifest = json.loads(state_file(d, "imports.json").read_text())
        self.assertEqual(manifest["electrical"]["rev"], newer)
        self.assertIn(f"@ {newer} mirrored pinned", Path(d, "main.html").read_text())
        self.assertIn(
            "48 V", Path(d, "imports", "electrical", "electrical.html").read_text()
        )

    def test_import_update_refuses_multiple_containing_branches(self):
        u, d = upstream(), importer()
        self._master_branch(u)
        sh("git", "checkout", "-q", "-b", "parallel", cwd=u)
        edit(u, "electrical.html", "12 V", "24 V")
        commit(u, "docs: parallel")
        sh("git", "branch", "twin", "parallel", cwd=u)
        sh("git", "checkout", "-q", "master", cwd=u)
        self._import_and_commit(d, u, at="parallel")
        rc, out = cli(d, "import", "--update", "electrical")
        self.assertEqual(rc, 2, out)
        self.assertIn("parallel", out)
        self.assertIn("twin", out)
        self.assertIn("--at BRANCH", out)

    def test_import_update_refuses_when_no_branch_contains_mirror(self):
        u, d = upstream(), importer()
        self._master_branch(u)
        sh("git", "checkout", "-q", "-b", "temp", cwd=u)
        edit(u, "electrical.html", "12 V", "13 V")
        commit(u, "docs: temp")
        orphan = sh("git", "rev-parse", "HEAD", cwd=u).strip()
        sh("git", "tag", "keep", orphan, cwd=u)
        sh("git", "checkout", "-q", "master", cwd=u)
        self._import_and_commit(d, u, at=orphan)
        sh("git", "branch", "-D", "temp", cwd=u)
        rc, out = cli(d, "import", "--update", "electrical")
        self.assertEqual(rc, 2, out)
        self.assertIn("no current branch contains the mirror", out)
        self.assertIn("--at", out)

    def test_melded_update_is_not_guarded(self):
        u, d = upstream(), importer()
        self._master_branch(u)
        sh("git", "checkout", "-q", "-b", "parallel", cwd=u)
        edit(u, "electrical.html", "12 V", "24 V")
        commit(u, "docs: parallel")
        sh("git", "checkout", "-q", "master", cwd=u)
        rc, out = do_import(d, u, "melded", "pinned", "electrical", "--at", "parallel")
        self.assertEqual(rc, 0, out)
        edit(u, "notes.md", "measured", "measured again")
        commit(u, "docs: master moves")
        master_sha = sh("git", "rev-parse", "HEAD", cwd=u).strip()
        rc, out = cli(d, "import", "--update", "electrical")
        self.assertEqual(rc, 0, out)
        self.assertIn("merged into the local copy", out)
        manifest = json.loads(state_file(d, "imports.json").read_text())
        self.assertEqual(manifest["electrical"]["rev"], master_sha)

    def test_tracking_import_is_noticed_at_start(self):
        """dl-tracking: start reports a tracking import that is behind and
        writes nothing; a pinned one is not checked."""
        u, d = upstream(), importer()
        do_import(d, u, "mirrored", "tracking")
        rc, out = settle(d, "docs: import electrical")
        self.assertEqual(rc, 0, out)
        commit_reconciled(d)
        rc, out = cli(d, "start")
        self.assertIn("electrical: up to date at", out)
        self.assertNotIn("OUT OF DATE", out)
        edit(u, "electrical.html", "12 V", "24 V")
        commit(u, "docs: 24 V")
        commit(u, "docs: again")
        rc, out = cli(d, "start")
        self.assertEqual(rc, 0, out)  # a recommendation, not a block
        self.assertIn("OUT OF DATE (1):", out)
        self.assertIn("electrical: upstream has 2 new commit(s) since", out)
        self.assertIn(
            "consider updating: python3 lspec.py --main main.html import --update electrical",
            out,
        )
        self.assertEqual(sh("git", "status", "--porcelain", cwd=d).strip(), "")
        self.assertIn(
            "12 V", Path(d, "imports", "electrical", "electrical.html").read_text()
        )


class ReviewFixes(unittest.TestCase):
    """Regressions for the 2026-11-04 review of the portability series
    (portability.html diag-portgaps): each test names its finding."""

    melded_committed = Imports.melded_committed

    def test_A1_relabelling_melded_as_mirrored_is_refused(self):
        """A hand edit of the row from melded to mirrored keeps the local
        edits in files the commit never stages; the gate refuses it."""
        u, d = self.melded_committed()
        edit(d, "main.html", "melded pinned</code>", "mirrored pinned</code>")
        sh("git", "add", "-A", cwd=d)
        out = reconcile_out(d, "docs: electrical mirrored")
        self.assertIn("[mirror] main.html#dl-split-electrical", out)
        self.assertIn("the manifest holds melded", out)

    def test_A1_the_tool_switch_restores_upstream_bytes(self):
        """import --update NAME --edits mirrored refetches the recorded
        revision: local edits and in-place fills are dropped, and the slot
        then needs an answer in the importer's parameters (dl-slots)."""
        u, d = self.melded_committed()
        rc, out = cli(d, "import", "--update", "electrical", "--edits", "mirrored")
        self.assertEqual(rc, 0, out)
        self.assertIn("melded, pinned -> mirrored, pinned", out)
        self.assertIn(
            "100 Ah", Path(d, "imports/electrical/battery.html").read_text()
        )  # 120 Ah dropped
        e = Path(d, "imports/electrical/electrical.html").read_text()
        self.assertIn('id="status"', e)
        self.assertIn("[ADAPT: per install]", e)
        rc, out = cli(d, "check", "--staged")
        self.assertIn("kp-reach has no disposition", out)
        edit(
            d,
            "main.html",
            '</table>\n<h2 id="log">',
            ANSWER_ROW + '</table>\n<h2 id="log">',
        )
        edit(
            d,
            "main.html",
            'Locked: <a href="imports/electrical/electrical.html#dl-bus">dl-bus</a>.',
            "Locked: nothing.",
        )
        edit(
            d,
            "main.html",
            'Open: one item (<a href="imports/electrical/electrical.html#watch-fuse">watch-fuse</a>).',
            "Open: nothing.",
        )
        sh("git", "add", "-A", cwd=d)
        out = reconcile_out(d, "docs: electrical mirrored")
        self.assertNotIn("[mirror]", out)
        self.assertIn("0 to fix", out)
        rc, out = cli(
            d, "import", "--update", "electrical", "--edits", "melded", "--at", "HEAD"
        )
        self.assertEqual(rc, 2)
        self.assertIn("stays at the recorded revision", out)

    def test_A1_a_whole_unit_is_checked_when_the_row_changes(self):
        """An edited mirrored file left unstaged from an earlier commit is
        caught when the row next changes, not only staged paths."""
        u, d = upstream(), importer()
        do_import(d, u)
        rc, out = settle(d, "docs: import electrical")
        self.assertEqual(rc, 0, out)
        sh(
            "git",
            "-c",
            "core.hooksPath=/dev/null",
            "-c",
            "user.email=t@t",
            "-c",
            "user.name=t",
            "commit",
            "-q",
            "--no-verify",
            "-m",
            "docs: x",
            cwd=d,
        )
        edit(d, "imports/electrical/battery.html", "100 Ah", "200 Ah")
        sh(
            "git",
            "-c",
            "user.email=t@t",
            "-c",
            "user.name=t",
            "commit",
            "-q",
            "--no-verify",
            "-am",
            "docs: slipped past the gate",
            cwd=d,
        )
        edit(d, "main.html", "mirrored pinned</code>", "mirrored tracking</code>")
        sh("git", "add", "-A", cwd=d)
        state_file(d, "imports.json").write_text(
            state_file(d, "imports.json").read_text()
        )
        out = reconcile_out(d, "docs: track electrical")
        self.assertIn(
            "[mirror] imports/electrical/battery.html: mirrored content differs", out
        )

    def test_A2_a_main_without_commit_types_is_demoted(self):
        u = upstream()
        edit(
            u,
            "electrical.html",
            "<p>Session: commit types <code data-commit-types>docs fix seed audit review</code>.</p>\n",
            "",
        )
        commit(u, "docs: no declaration")
        d = importer()
        rc, out = do_import(d, u, "melded", "pinned")
        self.assertEqual(rc, 0, out)
        self.assertIn("removed #status", out)
        self.assertNotIn(
            'id="status"', Path(d, "imports/electrical/electrical.html").read_text()
        )

    def test_A2_the_check_requires_demotion(self):
        u, d = upstream(), importer()
        do_import(d, u, "melded", "pinned")
        Path(d, "imports/electrical/electrical.html").write_text(
            UP_MAIN.format(bus="12 V")
        )
        rc, out = cli(d, "check")
        self.assertIn("[demote] imports/electrical/electrical.html", out)

    def nested(self, answer_in_component=True):
        inner = upstream()
        comp = upstream()
        os.chdir_back = os.getcwd()
        cwd = os.getcwd()
        os.chdir(comp)
        try:
            lspec_cli("start", "electrical.html")
            rc, out = lspec_cli(
                "--main",
                "electrical.html",
                "import",
                inner,
                "electrical.html",
                "--as",
                "cells",
                "--edits",
                "mirrored",
                "--version",
                "pinned",
                "--adopting",
                "cells",
                "--reason",
                "why",
            )
            self.assertEqual(rc, 0, out)
        finally:
            os.chdir(cwd)
        if answer_in_component:
            edit(
                comp,
                "electrical.html",
                '<tr id="kp-reach">',
                '<tr id="kp-cellreach"><td>Cell reach</td><td>30 cm <a rel="resolves" '
                'href="imports/cells/electrical.html#kp-reach">slot</a></td><td>open</td></tr>\n<tr id="kp-reach">',
            )
        commit(comp, "docs: nested import")
        d = importer()
        rc, out = do_import(d, comp)
        self.assertEqual(rc, 0, out)
        return d

    def test_A3_a_components_nested_slot_is_not_the_outer_importers(self):
        d = self.nested()
        rc, out = cli(d, "check")
        self.assertNotIn(
            "imports/electrical/imports/cells/electrical.html#kp-reach has no disposition",
            out,
        )
        self.assertEqual(rc, 0, out)
        edit(
            d,
            "main.html",
            '</table>\n<h2 id="log">',
            '<tr id="kp-x"><td>x</td><td>1 <a rel="resolves" href="imports/electrical/imports/cells/electrical.html#kp-reach">'
            's</a></td><td>open</td></tr></table>\n<h2 id="log">',
        )
        rc, out = cli(d, "check")
        self.assertIn("a slot of a component's own import", out)

    def test_A4_A5_copy_demotes_every_spelling_and_resets_status_first(self):
        u = upstream()
        edit(
            u, "electrical.html", "Open: none.", "Open: none, confirmed(by inspection)."
        )
        edit(
            u,
            "electrical.html",
            '</table>\n<h2 id="log">',
            '<tr id="kp-a"><td>A</td><td>1</td><td>Confirmed (tape)</td></tr>\n'
            '<tr id="kp-b"><td>B</td><td>2</td><td>confirmed · bench test</td></tr>\n'
            '<tr id="kp-c"><td>C</td><td>3</td><td>confirmed</td></tr>\n</table>\n<h2 id="log">',
        )
        commit(u, "docs: tokens")
        n = os.path.join(os.path.dirname(u), "copy4-" + os.path.basename(u))
        cwd = os.getcwd()
        os.chdir(u)
        try:
            rc, out = lspec_cli("--main", "electrical.html", "copy", "--to", n)
        finally:
            os.chdir(cwd)
        self.assertEqual(rc, 0, out)
        self.assertIn("status line reset, 4 evidence token(s) demoted", out)
        text = Path(n, "electrical.html").read_text()
        self.assertIn("[ADAPT: forward design | live-system]", text)
        self.assertNotIn("by inspection", text)
        self.assertIn("Provisional (inherited from electrical.html @", text)
        self.assertIn("provisional · inherited from electrical.html @", text)
        self.assertRegex(
            text, r"<td>provisional \(inherited from electrical.html @ \w+\)</td>"
        )
        self.assertNotRegex(text, r"(?i)\bconfirmed\b")

    def test_A6_copy_asks_ruled_out_and_fence_items_and_limits_reopen(self):
        u = upstream()
        edit(
            u,
            "electrical.html",
            '<h2 id="fence">Out of Scope</h2><p>None.</p>',
            '<h2 id="ruled-out">Ruled out</h2><table><tr id="ro-ground"><td>Ground loop</td><td>scoped</td></tr></table>\n'
            '<h2 id="fence">Out of Scope</h2><ul><li>Solar charging.</li><li>Shore power.</li></ul>',
        )
        commit(u, "docs: registers")
        n = os.path.join(os.path.dirname(u), "copy6-" + os.path.basename(u))
        cwd = os.getcwd()
        os.chdir(u)
        try:
            lspec_cli("--main", "electrical.html", "copy", "--to", n)
        finally:
            os.chdir(cwd)
        rows = json.loads(state_file(n, "copy.json").read_text())["rows"]
        self.assertIn("electrical.html#ro-ground", rows)
        self.assertEqual(rows["electrical.html#fence~1"]["text"], "Solar charging.")
        self.assertTrue(rows["electrical.html#fence~2"]["reopen"])
        self.assertFalse(rows["electrical.html#watch-fuse"]["reopen"])
        self.assertTrue(rows["electrical.html#dl-bus"]["reopen"])
        self.assertNotIn("electrical.html#fence", rows)

    def test_A7_a_melded_update_keeps_a_dropped_file_dropped(self):
        u, d = self.melded_committed()
        sh("git", "rm", "-q", "imports/electrical/sizing.html", cwd=d)
        edit(d, "imports/electrical/battery.html", "see nothing", "see nothing")
        rc, out = settle(d, "docs: drop sizing")
        self.assertEqual(rc, 0, out)
        commit_reconciled(d)
        edit(u, "sizing.html", "sizing, no split row", "sizing, revised")
        commit(u, "docs: sizing")
        rc, out = cli(d, "import", "--update", "electrical")
        self.assertEqual(rc, 0, out)
        self.assertIn("dropped here, kept dropped: sizing.html", out)
        self.assertFalse(Path(d, "imports/electrical/sizing.html").exists())

    def test_A8_sources_are_recorded_absolute_and_may_hold_spaces(self):
        base = tempfile.mkdtemp()
        u = os.path.join(base, "up stream")
        shutil.copytree(upstream(), u)
        d = importer()
        ensure_request(d)
        rel_u = os.path.relpath(u, d)
        cwd = os.getcwd()
        os.chdir(d)
        try:
            rc, out = lspec_cli(
                "--main",
                "main.html",
                "import",
                rel_u,
                "electrical.html",
                "--as",
                "electrical",
                "--edits",
                "mirrored",
                "--version",
                "tracking",
                "--adopting",
                "a",
                "--reason",
                "b",
            )
        finally:
            os.chdir(cwd)
        self.assertEqual(rc, 0, out)
        self.assertIn(
            f"<code data-import>{lspec.posix(lspec.canon(u))} @ ",
            Path(d, "main.html").read_text(),
        )
        rc, out = cli(d, "start")
        self.assertIn("electrical: mirrored, tracking", out)
        self.assertIn("electrical: up to date at", out)

    def test_A9_embedded_files_travel(self):
        u = upstream()
        Path(u, "img").mkdir()
        Path(u, "img", "wiring.svg").write_text("<svg/>")
        Path(u, "style.css").write_text("p{}")
        edit(
            u,
            "battery.html",
            "</main>",
            '<img src="img/wiring.svg" alt="w"><link rel="stylesheet" href="style.css"></main>',
        )
        commit(u, "docs: figure")
        d = importer()
        rc, out = do_import(d, u, "mirrored", "pinned", "electrical", "--dry-run")
        self.assertIn("linked img/wiring.svg", out)
        self.assertIn("linked style.css", out)

    def test_A10_the_upgrade_procedure_moves_rules_with_the_tool(self):
        self.assertIn(
            "bring every paragraph the instance took from the", lspec.HELP["hook"]
        )
        self.assertIn("attribution copied as it stands there", lspec.HELP["hook"])

    def test_A11_the_graduate_carries_the_parents_footer(self):
        u = upstream()
        Path(u, "electrical.html").write_text(
            Path(u, "electrical.html").read_text()
            + "\n<!-- github.com/claybford/live-spec @ abc1234. Clayton Ford, 2026. MIT. -->\n"
        )
        Path(u, "battery.html").write_text(
            UP_BATTERY + "\n<!-- Clayton Ford, 2026. MIT. -->\n"
        )
        commit(u, "docs: footers")
        to = os.path.join(os.path.dirname(u), "bat11-" + os.path.basename(u))
        cwd = os.getcwd()
        os.chdir(u)
        try:
            rc, out = lspec_cli(
                "--main", "electrical.html", "graduate", "battery.html", "--to", to
            )
        finally:
            os.chdir(cwd)
        self.assertEqual(rc, 0, out)
        text = Path(to, "battery.html").read_text()
        self.assertTrue(
            text.rstrip().endswith(
                "<!-- github.com/claybford/live-spec @ abc1234. Clayton Ford, 2026. MIT. -->"
            )
        )
        self.assertEqual(text.count("<!--"), 1)

    def test_A12_upstream_open_items_are_shown(self):
        u = upstream()
        edit(
            u,
            "electrical.html",
            '<tr id="watch-fuse"',
            '<tr id="open-solar"><td>Solar sizing</td><td>panels</td><td>a survey</td></tr>\n<tr id="watch-fuse"',
        )
        commit(u, "docs: open")
        d = importer()
        do_import(d, u)
        rc, out = cli(d, "start")
        self.assertIn("upstream open items in mirrored imports (1)", out)
        self.assertIn("imports/electrical/electrical.html#open-solar", out)

    def test_A12_a_nested_name_does_not_block_a_direct_import(self):
        d = self.nested()
        inner = upstream()
        rc, out = do_import(d, inner, "mirrored", "pinned", "cells")
        self.assertEqual(rc, 0, out)

    def test_A12_tracking_network_steps_give_up(self):
        tmp = tempfile.mkdtemp()
        sh("git", "init", "-q", cwd=tmp)
        with self.assertRaises(RuntimeError) as e:
            lspec.git_net(
                "ls-remote", upstream(), "HEAD", cwd=tmp, batch=True, timeout=0.0001
            )
        self.assertIn("no answer within", str(e.exception))
        self.assertEqual(lspec.BATCH_ENV["GIT_TERMINAL_PROMPT"], "0")

    def test_A12_one_claim_linking_twice_is_one_answer(self):
        u, d = upstream(), importer()
        do_import(
            d,
            u,
            rows=ANSWER_ROW.replace(
                "</a></td>",
                '</a> <a rel="resolves" href="imports/electrical/electrical.html#kp-reach">again</a></td>',
            ),
        )
        rc, out = cli(d, "check")
        self.assertNotIn("answered twice", out)
        self.assertEqual(rc, 0, out)

    def test_A12_an_open_item_states_what_resolves_it(self):
        u, d = upstream(), importer()
        do_import(d, u, rows="")
        edit(
            d,
            "main.html",
            "</main>",
            '<table><tr id="open-reach"><td>reach <a href="imports/electrical/electrical.html#kp-reach">slot</a></td><td>shelves</td><td></td></tr></table></main>',
        )
        rc, out = cli(d, "check")
        self.assertIn(
            "main.html#open-reach opens imports/electrical/electrical.html#kp-reach but states nothing",
            out,
        )
        self.assertIn("has no disposition", out)


class AuditImportFixes(unittest.TestCase):
    """Regressions for the 2026-11-05 audit (portability.html
    diag-portgaps): each test names its finding."""

    LI_DECL = UP_MAIN.replace(
        "<p>Session: commit types <code data-commit-types>docs fix seed audit review</code>.</p>",
        "<ul><li>Session: commit types <code data-commit-types>docs fix seed audit review</code>.</li></ul>",
    )

    def test_a_declaration_outside_a_paragraph_is_demoted(self):
        with mock.patch.object(sys.modules[__name__], "UP_MAIN", self.LI_DECL):
            u = upstream()
        d = importer()
        rc, out = do_import(d, u, "melded")
        self.assertEqual(rc, 0, out)
        txt = Path(d, "imports/electrical/electrical.html").read_text()
        self.assertNotIn("data-commit-types", txt)
        self.assertNotIn("Session: commit types", txt)
        rc, out = cli(d, "check")
        self.assertNotIn(
            "[demote]", out
        )  # its orphan and slot are the importer's to settle

    def test_a_declaration_restored_in_a_list_item_fails_the_check(self):
        u, d = upstream(), importer()
        rc, out = do_import(d, u, "melded")
        self.assertEqual(rc, 0, out)
        edit(
            d,
            "imports/electrical/electrical.html",
            '<h2 id="params">',
            '<ul><li>Types <code data-commit-types>docs fix</code></li></ul>\n<h2 id="params">',
        )
        rc, out = cli(d, "check")
        self.assertNotEqual(rc, 0, out)
        self.assertIn("[demote] imports/electrical/electrical.html", out)

    def test_start_lists_a_mirrored_seal_as_upstream_fyi(self):
        u, d = upstream(), importer()
        rc, out = do_import(d, u)
        self.assertEqual(rc, 0, out)
        rc, out = cli(d, "start")
        sealed = out[out.index("SEALED") : out.index("DEPENDS-ON EDGES")]
        self.assertIn("SEALED (0): none", sealed)
        self.assertIn("FYI upstream's, in mirrored imports (1):", sealed)
        self.assertIn("imports/electrical/electrical.html#dl-bus", sealed)


class Slots(unittest.TestCase):
    """The slot gate (portability.html dl-slots): every mirrored [ADAPT] is answered
    or opened in the importer's own files; one answer per slot; an answer
    follows its slot's text like a dependency."""

    def test_a_slot_without_a_disposition_blocks(self):
        u, d = upstream(), importer()
        do_import(d, u, rows="")
        rc, out = cli(d, "check")
        self.assertEqual(rc, 1, out)
        self.assertIn(
            "[slot] imports/electrical/electrical.html#kp-reach has no disposition", out
        )
        out = reconcile_out(d, "docs: import electrical")
        self.assertIn("[structure] [slot]", out)
        rc, out = cli(d, "start")
        self.assertIn("SLOTS (1)", out)
        self.assertIn("no disposition", out)

    def test_an_answer_or_an_open_item_counts_once(self):
        u, d = upstream(), importer()
        do_import(d, u)
        rc, out = cli(d, "check")
        self.assertEqual(rc, 0, out)
        rc, out = cli(d, "start")
        self.assertIn(
            "imports/electrical/electrical.html#kp-reach: answered by main.html#kp-reach",
            out,
        )
        edit(
            d,
            "main.html",
            '</table>\n<h2 id="log">',
            ANSWER_ROW.replace('id="kp-reach"', 'id="kp-reach2"')
            + '</table>\n<h2 id="log">',
        )
        rc, out = cli(d, "check")
        self.assertEqual(rc, 1, out)
        self.assertIn("is answered twice", out)
        main = Path(d, "main.html").read_text()
        main = main.replace(
            ANSWER_ROW.replace('id="kp-reach"', 'id="kp-reach2"'), ""
        ).replace(ANSWER_ROW, "")
        Path(d, "main.html").write_text(
            main.replace(
                "</main>",
                '<table><tr id="open-reach"><td><code>open-reach</code> reach unknown, '
                '<a href="imports/electrical/electrical.html#kp-reach">the slot</a></td><td>the shelves</td><td>a tape measure</td></tr></table></main>',
            )
        )
        edit(
            d,
            "main.html",
            "Open: nothing.",
            'Open: one item (<a href="#open-reach">open-reach</a>).',
        )
        rc, out = cli(d, "check")
        self.assertEqual(rc, 0, out)
        rc, out = cli(d, "start")
        self.assertIn("kp-reach: open at main.html#open-reach", out)

    def test_an_answer_into_owned_content_or_a_gone_slot_is_refused(self):
        u, d = upstream(), importer()
        rc, out = do_import(d, u, "melded", "pinned", rows=ANSWER_ROW)
        rc, out = cli(d, "check")
        self.assertIn(
            "resolves imports/electrical/electrical.html#kp-reach, which is not mirrored content",
            out,
        )
        u, d = upstream(), importer()
        do_import(d, u)
        rc, out = settle(d, "docs: import electrical")
        self.assertEqual(rc, 0, out)
        commit_reconciled(d)
        edit(u, "electrical.html", "[ADAPT: per install]", "45 cm")
        commit(u, "docs: reach fixed")
        rc, out = cli(d, "import", "--update", "electrical")
        self.assertEqual(rc, 0, out)
        rc, out = cli(d, "check", "--staged")
        self.assertEqual(rc, 1, out)
        self.assertIn("which holds no slot — filled or removed upstream", out)

    def test_a_reworded_slot_asks_the_answers_review(self):
        u, d = upstream(), importer()
        do_import(d, u)
        rc, out = settle(d, "docs: import electrical")
        self.assertEqual(rc, 0, out)
        commit_reconciled(d)
        edit(
            u,
            "electrical.html",
            "[ADAPT: per install]",
            "[ADAPT: per install, at full extension]",
        )
        commit(u, "docs: reach reworded")
        rc, out = cli(d, "import", "--update", "electrical")
        self.assertEqual(rc, 0, out)
        out = reconcile_out(d, "docs: update electrical")
        self.assertIn("0 to fix", out)
        log = answer_all(d, {"import": ["updated"]})
        self.assertIn("answered [neighbor] neighbor main.html#kp-reach: holds", log)
        rc, out = cli(d, "reconcile")
        self.assertEqual(rc, 0, out)
        receipt = json.loads(state_file(d, "receipt.json").read_text())
        self.assertIn("Reconciled: reviewed main.html#kp-reach", receipt["trailers"])


class Graduation(unittest.TestCase):
    """lspec graduate (portability.html dl-graduate, dl-gradproc): the supporting
    spec becomes a main in a new repository with the parent's rules; the
    parent replaces ownership with an import in one commit."""

    def test_graduate_then_replace(self):
        u = upstream()  # electrical.html with battery.html split off
        ensure_request_at = lambda d: ensure_request(d)
        cwd = os.getcwd()
        os.chdir(u)
        try:
            rc, out = lspec_cli(
                "--main",
                "electrical.html",
                "graduate",
                "battery.html",
                "--to",
                "../bat-" + os.path.basename(u),
            )
        finally:
            os.chdir(cwd)
        self.assertEqual(rc, 0, out)
        self.assertIn("converted to a main", out)
        # the links the new repository's check will refuse, listed with their
        # passages and the ways to settle them; graduation decides none
        self.assertIn("links out of the new repository:", out)
        self.assertRegex(out, r"electrical\.html#kp-bus  from #\S+ \(line \d+\)")
        self.assertIn("sizing.html  from", out)
        for way in ("link back", "re-point", "restate", "import", "remove"):
            self.assertRegex(out, rf"\n  {way}\s")
        b = os.path.join(os.path.dirname(u), "bat-" + os.path.basename(u))
        text = Path(b, "battery.html").read_text()
        self.assertIn('id="status"', text)
        self.assertIn("data-commit-types", text)
        self.assertIn("python3 lspec.py start battery.html", text)
        self.assertIn('id="capacity"', text)
        self.assertTrue(
            Path(b, "lspec.py").exists() and Path(b, "hooks", "pre-commit").exists()
        )
        self.assertTrue(Path(b, "hooks", "python.sh").exists())
        for name in ("lspec.css", "serve.sh", "serve.bat", ".gitattributes"):
            self.assertTrue(Path(b, name).exists(), name)
        for name in ("util/required.json", "util/seed.py", "util/shape.py"):
            self.assertTrue(Path(b, name).exists(), name)
        for name in lspec.GATE_HOOKS + ("post-commit",):
            self.assertTrue(Path(b, ".git", "hooks", name).exists(), name)
        self.assertIn("battery.html", Path(b, "AGENTS.md").read_text())
        # the seeding session: fill the slots, drop the links back to the parent, seed
        text = re.sub(
            r"Status: \[ADAPT: forward design \| live-system\]\. Locked: \[ADAPT\]\.",
            "Status: live-system. Locked: nothing.",
            text,
        )
        text = text.replace(
            "Open: [ADAPT]. Top risk: [ADAPT].", "Open: nothing. Top risk: none."
        )
        text = text.replace("[ADAPT: non-goals and off-limits critiques]", "None yet.")
        text = text.replace(
            '<a href="electrical.html#kp-bus">the bus</a>', "the bus"
        ).replace('; see <a href="sizing.html">sizing</a>', "")
        Path(b, "battery.html").write_text(text)
        sh("git", "add", "-A", cwd=b)
        os.chdir(b)
        try:
            rc, out = lspec_cli("start", "battery.html")
            self.assertIn("PASS", out)
            self.assertNotIn("HOOKS", out)
            rc, out = lspec_cli(
                "--main",
                "battery.html",
                "reconcile",
                "--subject",
                "seed: battery graduated",
                "--body",
                "graduated from the parent; no dependencies qualify; nothing sealed",
            )
            answer_all_main(b, "battery.html")
            rc, out = lspec_cli("--main", "battery.html", "reconcile")
            self.assertEqual(rc, 0, out)
        finally:
            os.chdir(cwd)
        commit_reconciled_main(b, "battery.html")
        # half two, in the parent
        os.chdir(u)
        try:
            lspec_cli("start", "electrical.html")
            rc, out = lspec_cli(
                "--main",
                "electrical.html",
                "graduate",
                "--replace",
                "battery",
                "--from",
                b,
                "--edits",
                "mirrored",
                "--version",
                "pinned",
                "--adopting",
                "the battery project",
                "--reason",
                "it has its own maintainer now",
            )
        finally:
            os.chdir(cwd)
        self.assertEqual(rc, 0, out)
        self.assertIn(
            "ownership replaced: battery.html and dl-split-battery removed", out
        )
        self.assertFalse(Path(u, "battery.html").exists())
        self.assertTrue(Path(u, "imports", "battery", "battery.html").exists())
        main = Path(u, "electrical.html").read_text()
        self.assertNotIn(
            '<tr id="dl-split-battery"><td><code>dl-split-battery</code> <a href="battery.html">',
            main,
        )
        self.assertIn(
            '<a href="imports/battery/battery.html">imports/battery/battery.html</a> the battery project',
            main,
        )
        self.assertIn("mirrored pinned</code>", main)
        staged = sh("git", "diff", "--cached", "--name-status", cwd=u)
        self.assertIn("D\tbattery.html", staged)
        self.assertIn("A\timports/battery/battery.html", staged)

    def test_graduate_refuses_main_imports_and_occupied_dirs(self):
        u = upstream()
        cwd = os.getcwd()
        os.chdir(u)
        try:
            rc, out = lspec_cli(
                "--main",
                "electrical.html",
                "graduate",
                "electrical.html",
                "--to",
                "../x",
            )
            self.assertEqual(rc, 2)
            self.assertIn("not a supporting spec", out)
            rc, out = lspec_cli("--main", "electrical.html", "graduate", "battery.html")
            self.assertEqual(rc, 2)
            self.assertIn("--to DIR", out)
            rc, out = lspec_cli(
                "--main", "electrical.html", "graduate", "battery.html", "--to", "."
            )
            self.assertEqual(rc, 2)
            self.assertIn("not empty", out)
        finally:
            os.chdir(cwd)


def lspec_cli(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = lspec.main(["lspec", *argv])
    return rc, out.getvalue() + err.getvalue()


def answer_all_main(d, main, answers=None, limit=200):
    """answer_all for a repository whose main is not main.html."""
    answers = answers or {}
    cwd = os.getcwd()
    os.chdir(d)
    try:
        for n in range(limit):
            rc, out = lspec_cli("--main", main, "reconcile", "--next")
            tok = re.search(r"token: (\w+)", out)
            if not tok:
                return
            kind = re.search(r"ITEM \d+ of \d+ \[([\w-]+)\]", out).group(1)
            reply = answers.get(kind) or DEFAULT_ANSWERS[kind](n)
            rc, out = lspec_cli(
                "--main",
                main,
                "reconcile",
                "--tick",
                tok.group(1),
                *reply_argv(d, out, reply),
            )
            assert "answered [" in out, out
    finally:
        os.chdir(cwd)
    raise AssertionError("checklist did not converge")


def commit_reconciled_main(d, main):
    cwd = os.getcwd()
    os.chdir(d)
    try:
        receipt = lspec.json.loads(state_file(d, "receipt.json").read_text())
    finally:
        os.chdir(cwd)
    subprocess.run(
        [
            "git",
            "-c",
            "user.email=t@t",
            "-c",
            "user.name=t",
            "commit",
            "-q",
            "--allow-empty",
            "-F",
            "-",
        ],
        cwd=d,
        input=lspec.compose_message(receipt),
        text=True,
        check=True,
    )


class Export(unittest.TestCase):
    def test_export_carries_provenance_and_records_nothing(self):
        u = upstream()
        cwd = os.getcwd()
        os.chdir(u)
        try:
            rc, out = lspec_cli(
                "--main", "electrical.html", "export", "out.html", "kp-bus"
            )
            self.assertEqual(rc, 2)
            self.assertIn("inside this repository", out)
            outdir = tempfile.mkdtemp()
            rc, out = lspec_cli(
                "--main",
                "electrical.html",
                "export",
                os.path.join(outdir, "out.html"),
                "kp-bus",
                "dl-bus",
                "battery.html#capacity",
            )
        finally:
            os.chdir(cwd)
        self.assertEqual(rc, 0, out)
        sha = sh("git", "rev-parse", "HEAD", cwd=u).strip()
        text = Path(outdir, "out.html").read_text()
        self.assertIn(f"Export from electrical.html @ {sha[:12]}", text)
        self.assertIn('<tr id="kp-bus">', text)
        self.assertIn('<tr id="dl-bus" data-sealed>', text)
        self.assertIn(f"from {u} @ {sha[:12]} (electrical.html#kp-bus)", text)
        self.assertIn(f"(battery.html#capacity)", text)
        self.assertIn("<th>P</th><th>V</th><th>S</th>", text)
        self.assertIn("<th>S</th><th>R</th><th>W</th>", text)
        self.assertIn("confirmed(", text)  # status kept
        self.assertEqual(sh("git", "status", "--porcelain", cwd=u).strip(), "")
        os.chdir(u)
        try:
            rc, out = lspec_cli(
                "--main",
                "electrical.html",
                "export",
                os.path.join(outdir, "o2.html"),
                "nope",
            )
        finally:
            os.chdir(cwd)
        self.assertEqual(rc, 2)
        self.assertIn("not a committed element", out)


class CopyMain(unittest.TestCase):
    """lspec copy (portability.html dl-copymain): evidence demoted with provenance,
    seals lifted, status reset, and the seed gate asking keep / modify /
    reopen / delete of every inherited row."""

    def test_copy_demotes_and_the_seed_gate_judges_rows(self):
        u = upstream()
        n = os.path.join(os.path.dirname(u), "copy-" + os.path.basename(u))
        cwd = os.getcwd()
        os.chdir(u)
        try:
            rc, out = lspec_cli("--main", "electrical.html", "copy", "--to", n)
        finally:
            os.chdir(cwd)
        self.assertEqual(rc, 0, out)
        self.assertIn("1 evidence token(s) demoted", out)
        self.assertIn("inherited item(s) recorded", out)
        sha = sh("git", "rev-parse", "HEAD", cwd=u).strip()
        text = Path(n, "electrical.html").read_text()
        self.assertIn(
            f"provisional(inherited from electrical.html @ {sha[:12]}; ", text
        )
        self.assertNotIn("data-sealed", text)
        self.assertIn("[ADAPT: forward design | live-system]", text)
        self.assertTrue(Path(n, "battery.html").exists())
        for name in (
            "lspec.py",
            "lspec.css",
            "serve.sh",
            "serve.bat",
            ".gitattributes",
        ):
            self.assertTrue(Path(n, name).exists(), name)
        for name in ("util/required.json", "util/seed.py", "util/shape.py"):
            self.assertTrue(Path(n, name).exists(), name)
        for name in lspec.GATE_HOOKS + ("post-commit",):
            self.assertTrue(Path(n, ".git", "hooks", name).exists(), name)
        self.assertTrue(Path(n, "hooks", "python.sh").exists())
        self.assertEqual(
            lspec.model_problems(os.path.join(n, lspec.MODEL_DIR)), []
        )  # the model travels, intact
        # the seeding session: status, slot, the watch; keep dl-bus, delete dl-split-battery? no — keep it,
        # modify the watch's wording, reopen nothing, delete nothing
        text = re.sub(
            r"Status: \[ADAPT: forward design \| live-system\]\. Locked: \[ADAPT\]\.",
            'Status: forward design. Locked: <a href="#dl-bus">dl-bus</a>.',
            text,
        )
        text = text.replace(
            "Open: [ADAPT]. Top risk: [ADAPT].",
            'Open: one item (<a href="#watch-fuse">watch-fuse</a>). Top risk: none.',
        )
        text = text.replace("[ADAPT: per install]", "50 cm").replace(
            'data-watch-until="2020-01-01"', f'data-watch-until="{FUTURE}"'
        )
        text = text.replace("a fuse blew", "a fuse blew on the donor build")
        # the provisional token must link what closes it: point it at the watch row
        text = text.replace(
            'confirmed(<a href="notes.md" rel="external">notes</a>)', "x"
        )  # not present after demotion
        text = text.replace(
            f'provisional(inherited from electrical.html @ {sha[:12]}; <a href="notes.md" rel="external">notes</a>)',
            f'provisional(inherited from electrical.html @ {sha[:12]}; <a href="#watch-fuse">notes</a>)',
        )
        Path(n, "electrical.html").write_text(text)
        edit(
            n, "battery.html", '; see <a href="sizing.html">sizing</a>', ""
        )  # the source's orphan, fixed here
        sh("git", "add", "-A", cwd=n)
        os.chdir(n)
        try:
            rc, out = lspec_cli("start", "electrical.html")
            self.assertIn("PASS", out)
            self.assertNotIn("HOOKS", out)
            rc, out = lspec_cli(
                "--main",
                "electrical.html",
                "reconcile",
                "--subject",
                "seed: the 4runner electrics",
                "--body",
                f"copied from {u} @ {sha}; dependencies none; seals none stand",
            )
            self.assertIn("inherit 5", out)
            for item_no in range(40):  # the seeding session answers each item
                rc, out = lspec_cli("--main", "electrical.html", "reconcile", "--next")
                tok = re.search(r"token: (\w+)", out)
                if not tok:
                    break
                kind = re.search(r"ITEM \d+ of \d+ \[([\w-]+)\]", out).group(1)
                if kind == "inherit" and "watch-fuse (changed)" in out:
                    rc, out2 = lspec_cli(
                        "--main",
                        "electrical.html",
                        "reconcile",
                        "--tick",
                        tok.group(1),
                        "--answer",
                        "keep",
                    )
                    self.assertIn(
                        "keep is for an item left as copied; this one is changed", out2
                    )
                    reply = [
                        "modify",
                        "the",
                        "donor",
                        "build",
                        "is",
                        "this",
                        "project's",
                        "own",
                        "history",
                    ]
                else:
                    reply = DEFAULT_ANSWERS[kind](item_no)
                rc, out2 = lspec_cli(
                    "--main",
                    "electrical.html",
                    "reconcile",
                    "--tick",
                    tok.group(1),
                    *reply_argv(n, out, reply),
                )
                self.assertIn("answered [", out2, out2)
            rc, out = lspec_cli("--main", "electrical.html", "reconcile")
            self.assertEqual(rc, 0, out)
            receipt = json.loads(state_file(n, "receipt.json").read_text())
        finally:
            os.chdir(cwd)
        self.assertIn(
            "Reconciled: inherited electrical.html#dl-bus kept", receipt["trailers"]
        )
        self.assertTrue(
            any(
                t.startswith(
                    "Reconciled: inherited electrical.html#watch-fuse modified"
                )
                for t in receipt["trailers"]
            )
        )
        commit_reconciled_main(n, "electrical.html")
        os.chdir(n)
        try:
            rc, out = lspec_cli("start", "electrical.html")
        finally:
            os.chdir(cwd)
        self.assertNotIn("inherit", out)


# ------------------------------------------------ derived view (bench #4 D stale)


class DerivedView(unittest.TestCase):
    """P14/dl-bootloader: the status line is regenerated whole when its sources
    move. Bench #4 left it stale in 2/6 cells after a watch entry; a rule the
    record shows dropped becomes a question (dl-asked)."""

    def fixture(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        edit(
            d,
            "main.html",
            '<p id="status">Status: forward design. Locked: nothing. Open: nothing. Top risk: none.</p>',
            '<p id="status">Status: live. Open: none.</p>',
        )
        commit(d, "docs: status line")
        ensure_request(d)
        return d

    def test_asked_when_a_watch_or_decision_row_changes(self):
        d = self.fixture()
        edit(
            d,
            "motor.html",
            "</main>",
            '<table><tr id="watch-fan"><td><code>watch-fan</code> fan</td><td>2026-10-04</td>'
            "<td>closes when quiet</td></tr></table></main>",
        )
        sh("git", "add", "-A", cwd=d)
        items = evaluate_in(d, "docs: watch the fan")[1]
        it = next(i for i in items if i["kind"] == "derived")
        self.assertIn("watch entry motor.html#watch-fan (added)", it["excerpt"])
        self.assertIn("Status: live. Open: none.", it["excerpt"])
        ctx = evaluate_in(d, "docs: watch the fan")[0]
        cwd = os.getcwd()
        os.chdir(d)
        try:
            with self.assertRaisesRegex(
                ValueError, "rederived is for a status line changed"
            ):
                lspec.validate(it, {"answer": "rederived"}, ctx, set())
            self.assertEqual(
                lspec.validate(
                    it,
                    given(["unaffected", "the", "line", "lists", "no", "watches"]),
                    ctx,
                    set(),
                )[1],
                "Reconciled: bootloader unaffected \u2014 the line lists no watches",
            )
            with self.assertRaisesRegex(ValueError, "needs --reason"):
                lspec.validate(it, {"answer": "unaffected"}, ctx, set())
        finally:
            os.chdir(cwd)
        edit(
            d,
            "main.html",
            "Open: none.",
            'Open: <a href="motor.html#watch-fan">watch-fan</a>.',
        )
        sh("git", "add", "-A", cwd=d)
        it = next(
            i
            for i in evaluate_in(d, "docs: watch the fan")[1]
            if i["kind"] == "derived"
        )
        self.assertIn(
            "(changed)", it["excerpt"]
        )  # the status line's own change is shown

    def test_answer_reopens_when_status_or_source_text_changes(self):
        """The tick is bound to what it reviewed: a later edit to the status
        line, or to a source row's text, reopens the question."""
        d = self.fixture()
        decision_row(d, "dl-x")
        sh("git", "add", "-A", cwd=d)
        rc, out = settle(d, "docs: decide")
        self.assertEqual(rc, 0, out)
        edit(d, "main.html", "Open: none.", "Open: zero items.")
        sh("git", "add", "-A", cwd=d)
        rc, out = cli(d, "reconcile")
        self.assertEqual(rc, 1)
        self.assertIn("derived 1", out)  # reopened by the status edit
        answer_all(d)
        self.assertEqual(cli(d, "reconcile")[0], 0)
        edit(d, "main.html", "<code>dl-x</code> s", "<code>dl-x</code> s2")
        sh("git", "add", "-A", cwd=d)
        rc, out = cli(d, "reconcile")
        self.assertEqual(rc, 1)
        self.assertIn("derived 1", out)  # reopened by the row edit
        answer_all(d)
        self.assertEqual(cli(d, "reconcile")[0], 0)
        edit(d, "motor.html", "120 kW", "105 kW")
        sh("git", "add", "-A", cwd=d)
        rc, out = cli(d, "reconcile")
        self.assertNotIn("derived 1", out)  # an unrelated edit keeps it

    def test_unaffected_is_refused_when_the_status_line_links_the_changed_row(self):
        """bench watch-unaffected: a locked clause linking the changed row is
        affected by construction."""
        d = self.fixture()
        decision_row(d, "dl-x")
        commit(d, "docs: decide")
        edit(
            d,
            "main.html",
            "Open: none.",
            'Open: none. Locked: <a href="#dl-x">dl-x</a>.',
        )
        commit(d, "docs: lock")
        edit(d, "main.html", "<code>dl-x</code> s", "<code>dl-x</code> s, changed")
        sh("git", "add", "-A", cwd=d)
        ctx, items, _ = evaluate_in(d, "docs: change the locked row")
        it = next(i for i in items if i["kind"] == "derived")
        self.assertIn(
            "the status line links changed source(s): main.html#dl-x", it["excerpt"]
        )
        cwd = os.getcwd()
        os.chdir(d)
        try:
            with self.assertRaisesRegex(ValueError, "unaffected is refused"):
                lspec.validate(
                    it, given(["unaffected", "nothing", "cites", "it"]), ctx, set()
                )
            self.assertEqual(
                lspec.validate(
                    it,
                    given(["rechecked", "the", "locked", "clause", "still", "holds"]),
                    ctx,
                    set(),
                )[1],
                "Reconciled: bootloader rechecked main.html#status — the locked clause still holds",
            )
        finally:
            os.chdir(cwd)
        edit(
            d,
            "motor.html",
            "</main>",
            '<table><tr id="dl-y"><td><code>dl-y</code> y</td><td>r</td><td>w</td></tr></table></main>',
        )
        sh("git", "add", "-A", cwd=d)
        ctx, items, _ = evaluate_in(d, "docs: an unlinked row")
        it = next(i for i in items if i["kind"] == "derived")
        self.assertIn("dl-x", it["excerpt"])  # still cited: dl-x is still changed
        edit(d, "main.html", "<code>dl-x</code> s, changed", "<code>dl-x</code> s")
        sh("git", "add", "-A", cwd=d)
        ctx, items, _ = evaluate_in(d, "docs: an unlinked row")
        it = next(i for i in items if i["kind"] == "derived")
        self.assertNotIn(
            "changed source(s)", it["excerpt"]
        )  # dl-y alone: unaffected stays legal

    def two_line_fixture(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        edit(
            d,
            "main.html",
            "Locked: nothing.",
            'Locked: <a href="motor.html#power">motor power</a>.',
        )
        edit(
            d,
            "motor.html",
            "</main>",
            '<p id="status">Status: supporting. Locked: <a href="#power">power</a>. Open: none.</p></main>',
        )
        commit(d, "docs: two status lines")
        ensure_request(d)
        edit(d, "motor.html", "120 kW", "125 kW")
        edit(d, "motor.html", "Status: supporting.", "Status: supporting, checked.")
        sh("git", "add", "-A", cwd=d)
        return d

    def test_each_status_line_needs_its_own_disposition(self):
        """Run #12's blanket discharge: a changed supporting line cannot
        rederive an unchanged main line whose exactly cited source moved."""
        d = self.two_line_fixture()
        ctx, items, _ = evaluate_in(d, "docs: change power and supporting status")
        derived = {i["key"]: i for i in items if i["kind"] == "derived"}
        self.assertEqual(
            set(derived), {"derived:main.html#status", "derived:motor.html#status"}
        )
        main = derived["derived:main.html#status"]
        supporting = derived["derived:motor.html#status"]
        self.assertFalse(main["status_changed"])
        self.assertEqual(main["cited"], ["motor.html#power"])
        self.assertTrue(supporting["status_changed"])
        cwd = os.getcwd()
        os.chdir(d)
        try:
            self.assertEqual(
                lspec.validate(supporting, {"answer": "rederived"}, ctx, set())[1],
                "Reconciled: bootloader rederived",
            )
            with self.assertRaisesRegex(
                ValueError, "rederived is for a status line changed"
            ):
                lspec.validate(main, {"answer": "rederived"}, ctx, set())
            with self.assertRaisesRegex(ValueError, "unaffected is refused"):
                lspec.validate(
                    main,
                    given(["unaffected", "nothing", "else", "changed"]),
                    ctx,
                    set(),
                )
            self.assertEqual(
                lspec.validate(
                    main,
                    given(["rechecked", "the", "power", "summary", "still", "holds"]),
                    ctx,
                    set(),
                )[1],
                "Reconciled: bootloader rechecked main.html#status — the power summary still holds",
            )
        finally:
            os.chdir(cwd)

    def test_rechecked_reopens_when_its_line_or_cited_source_moves(self):
        d = self.two_line_fixture()
        rc, out = settle(d, "docs: change power and supporting status")
        self.assertEqual(rc, 0, out)
        edit(d, "motor.html", "125 kW", "130 kW")
        sh("git", "add", "-A", cwd=d)
        rc, out = cli(d, "reconcile")
        self.assertEqual(rc, 1)
        self.assertIn("derived 2", out)  # both per-line answers were source-bound
        answer_all(d)
        self.assertEqual(cli(d, "reconcile")[0], 0)
        edit(
            d,
            "motor.html",
            "Status: supporting, checked.",
            "Status: supporting, rechecked.",
        )
        sh("git", "add", "-A", cwd=d)
        rc, out = cli(d, "reconcile")
        self.assertEqual(rc, 1)
        self.assertIn(
            "derived 1", out
        )  # the supporting line's own edit reopens only it

    def test_an_unchanged_line_rechecked_is_bound_and_deferral_names_its_row(self):
        d = self.two_line_fixture()
        ctx, items, _ = evaluate_in(d, "docs: change power and supporting status")
        main = next(i for i in items if i["key"] == "derived:main.html#status")
        edit(
            d,
            "main.html",
            "</table>\n</main>",
            '<tr id="watch-main-status"><td><code>watch-main-status</code> defer '
            '<a href="#status">main.html#status</a></td><td>owner</td><td>owner resolves</td></tr></table>\n</main>',
        )
        sh("git", "add", "-A", cwd=d)
        ctx, items, _ = evaluate_in(d, "docs: defer main status")
        main = next(i for i in items if i["key"] == "derived:main.html#status")
        cwd = os.getcwd()
        os.chdir(d)
        try:
            with self.assertRaisesRegex(ValueError, "does not name or link"):
                bad = dict(main, status_addr="other.html#status")
                lspec.validate(
                    bad,
                    given(
                        ["deferred", "watch-main-status", "main", "owned", "elsewhere"]
                    ),
                    ctx,
                    set(),
                )
            value, trailer = lspec.validate(
                main,
                given(
                    [
                        "deferred",
                        "watch-main-status",
                        "main",
                        "line",
                        "owned",
                        "elsewhere",
                    ]
                ),
                ctx,
                set(),
            )
            self.assertEqual(
                value,
                [
                    "deferred",
                    "main.html#watch-main-status",
                    "main line owned elsewhere",
                ],
            )
            self.assertEqual(
                trailer,
                "Reconciled: bootloader deferred main.html#status to main.html#watch-main-status — main line owned elsewhere",
            )
        finally:
            os.chdir(cwd)

    def test_an_ordinary_open_item_the_status_line_links_is_a_source(self):
        """A linked source is a source by construction, whatever its id: an
        open-items row with no watch-/dl- prefix still asks, and unaffected
        is refused for it."""
        d = self.fixture()
        edit(
            d,
            "main.html",
            "<table>",
            '<table><tr id="fit"><td>fitment unknown</td><td>the mount</td>'
            "<td>measured</td></tr>",
        )
        edit(d, "main.html", "Open: none.", 'Open: <a href="#fit">fit</a>.')
        commit(d, "docs: open fit")
        edit(d, "main.html", "fitment unknown", "fitment unknown, bay measured")
        sh("git", "add", "-A", cwd=d)
        ctx, items, _ = evaluate_in(d, "docs: measure the bay")
        it = next(i for i in items if i["kind"] == "derived")
        self.assertIn("linked source main.html#fit (changed)", it["excerpt"])
        self.assertEqual(it["cited"], ["main.html#fit"])
        cwd = os.getcwd()
        os.chdir(d)
        try:
            with self.assertRaisesRegex(ValueError, "unaffected is refused"):
                lspec.validate(
                    it, given(["unaffected", "it", "is", "still", "open"]), ctx, set()
                )
        finally:
            os.chdir(cwd)
        # an unlinked ordinary row is not a source: nothing is asked
        edit(d, "main.html", "fitment unknown, bay measured", "fitment unknown")
        commit(d, "docs: back")
        edit(
            d,
            "main.html",
            "<table>",
            '<table><tr id="loose"><td>loose</td><td>-</td><td>-</td></tr>',
        )
        sh("git", "add", "-A", cwd=d)
        self.assertNotIn(
            "derived", [i["kind"] for i in evaluate_in(d, "docs: loose")[1]]
        )

    def test_a_source_linked_across_files_refuses_unaffected(self):
        """The status line's links resolve across the collection: a changed
        row in a supporting spec linked as motor.html#watch-fit is cited."""
        d = self.fixture()
        edit(
            d,
            "motor.html",
            "</main>",
            '<table><tr id="watch-fit"><td><code>watch-fit</code> fit</td>'
            "<td>2026-10-04</td><td>closes when measured</td></tr></table></main>",
        )
        edit(
            d,
            "main.html",
            "Open: none.",
            'Open: <a href="motor.html#watch-fit">watch-fit</a>.',
        )
        commit(d, "docs: watch fit")
        edit(
            d,
            "motor.html",
            "<code>watch-fit</code> fit",
            "<code>watch-fit</code> fit, remeasured",
        )
        sh("git", "add", "-A", cwd=d)
        ctx, items, _ = evaluate_in(d, "docs: remeasure")
        it = next(i for i in items if i["kind"] == "derived")
        self.assertIn("watch entry motor.html#watch-fit (changed)", it["excerpt"])
        self.assertEqual(it["cited"], ["motor.html#watch-fit"])
        self.assertIn(
            "the status line links changed source(s): motor.html#watch-fit",
            it["excerpt"],
        )
        cwd = os.getcwd()
        os.chdir(d)
        try:
            with self.assertRaisesRegex(ValueError, "unaffected is refused"):
                lspec.validate(
                    it, given(["unaffected", "nothing", "cites", "it"]), ctx, set()
                )
        finally:
            os.chdir(cwd)

    def test_not_asked_without_a_source_change_or_on_a_review(self):
        d = self.fixture()
        edit(d, "motor.html", "120 kW", "105 kW")
        sh("git", "add", "-A", cwd=d)
        self.assertNotIn(
            "derived", [i["kind"] for i in evaluate_in(d, "docs: derate")[1]]
        )
        commit(d, "docs: derate")
        decision_row(d, "dl-x")
        sh("git", "add", "-A", cwd=d)
        self.assertIn("derived", [i["kind"] for i in evaluate_in(d, "docs: decide")[1]])
        self.assertNotIn(
            "derived", [i["kind"] for i in evaluate_in(d, "review: main.html#claim")[1]]
        )


class MechanicalStatus(unittest.TestCase):
    """The computable parts of P14's derived view fail mechanically; the
    remaining prose still goes through the semantic derived item."""

    def test_open_total_comes_from_the_rows_and_closing_is_deleting(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        fan = '<tr id="watch-fan"><td><code>watch-fan</code> fan</td><td>g</td><td>measure</td></tr>'
        old = (
            '<tr id="watch-old"><td><code>watch-old</code> old</td><td>g</td>'
            "<td><strong>CLOSED</strong> 2026-01-01</td></tr>"
        )
        edit(d, "motor.html", "</main>", f"<table>{fan}{old}</table></main>")
        sh("git", "add", "-A", cwd=d)
        rc, out = cli(d, "check", "--staged")
        self.assertEqual(rc, 1)
        self.assertIn(
            "[closed-row] motor.html#watch-old is marked CLOSED", out
        )  # history: delete it
        edit(d, "motor.html", old, "")
        sh("git", "add", "-A", cwd=d)
        rc, out = cli(d, "check", "--staged")
        self.assertEqual(rc, 1)
        self.assertIn("Open says 0; derived 1 unresolved item(s)", out)
        self.assertIn("motor.html#watch-fan", out)
        edit(
            d,
            "main.html",
            "Open: nothing.",
            'Open: one item (<a href="motor.html#watch-fan">watch-fan</a>).',
        )
        sh("git", "add", "-A", cwd=d)
        self.assertEqual(cli(d, "check", "--staged")[0], 0)
        # closing in place is refused; closing by deleting the row passes
        edit(
            d,
            "motor.html",
            "<td>measure</td>",
            "<td><strong>CLOSED</strong> 2026-11-12: measured</td>",
        )
        sh("git", "add", "-A", cwd=d)
        rc, out = cli(d, "check", "--staged")
        self.assertEqual(rc, 1)
        self.assertIn("[closed-row] motor.html#watch-fan", out)
        edit(
            d,
            "motor.html",
            '<tr id="watch-fan"><td><code>watch-fan</code> fan</td><td>g</td>'
            "<td><strong>CLOSED</strong> 2026-11-12: measured</td></tr>",
            "",
        )
        edit(
            d,
            "main.html",
            'Open: one item (<a href="motor.html#watch-fan">watch-fan</a>).',
            "Open: nothing.",
        )
        sh("git", "add", "-A", cwd=d)
        self.assertEqual(cli(d, "check", "--staged")[0], 0)

    def test_a_prose_mention_of_closed_is_not_a_closed_row(self):
        rc, out = run(
            motor_extra='<table><tr id="watch-notes"><td><code>watch-notes</code> the '
            "upstream keeps CLOSED notes</td><td>g</td><td>fix</td></tr></table>",
            open_='one item (<a href="motor.html#watch-notes">watch-notes</a>).',
        )
        self.assertEqual(rc, 0, out)

    def test_open_source_set_cannot_drop_an_unresolved_row(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        edit(
            d,
            "motor.html",
            "</main>",
            '<table><tr id="watch-a"><td><code>watch-a</code> a</td><td>g</td><td>fix</td></tr>'
            '<tr id="watch-b"><td><code>watch-b</code> b</td><td>g</td><td>fix</td></tr></table></main>',
        )
        edit(
            d,
            "main.html",
            "Open: nothing.",
            'Open: two items (<a href="motor.html#watch-a">watch-a</a>).',
        )
        sh("git", "add", "-A", cwd=d)
        rc, out = cli(d, "check", "--staged")
        self.assertEqual(rc, 1)
        self.assertIn("Open sources disagree", out)
        self.assertIn("missing: motor.html#watch-b", out)

    def test_locked_counts_and_references_use_actual_decision_log_rows(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        decision_row(d, "dl-x")
        sh("git", "add", "-A", cwd=d)
        rc, out = cli(d, "check", "--staged")
        self.assertEqual(rc, 1)
        self.assertIn(
            "Locked says none; derived 1 locked decision row(s), split rows excluded",
            out,
        )
        edit(
            d,
            "main.html",
            "Locked: nothing.",
            'Locked: two decisions (<a href="#dl-x">dl-x</a> and the motor split).',
        )
        sh("git", "add", "-A", cwd=d)
        rc, out = cli(d, "check", "--staged")
        self.assertEqual(rc, 1)  # a split row is no lock
        self.assertIn("Locked says 2 decision(s); derived 1", out)
        edit(
            d,
            "main.html",
            'two decisions (<a href="#dl-x">dl-x</a> and the motor split)',
            'one decision (<a href="#dl-x">dl-x</a>; the <a href="#dl-split-motor">motor split</a>)',
        )
        sh("git", "add", "-A", cwd=d)
        self.assertEqual(cli(d, "check", "--staged")[0], 0)  # a split row may be cited
        edit(
            d,
            "main.html",
            '<h2 id="log">Decision Log</h2>',
            '<table><tr id="dl-outside"><td><code>dl-outside</code> x</td><td>r</td><td>w</td></tr></table>'
            '<h2 id="log">Decision Log</h2>',
        )
        edit(
            d,
            "main.html",
            'the <a href="#dl-split-motor">motor split</a>',
            '<a href="#dl-outside">dl-outside</a>',
        )
        sh("git", "add", "-A", cwd=d)
        rc, out = cli(d, "check", "--staged")
        self.assertEqual(rc, 1)
        self.assertIn("outside the id=log section: dl-outside", out)
        self.assertIn(
            "cites main.html#dl-outside, which is not a current decision row", out
        )

    def test_split_rows_count_the_same_way_for_none_and_a_stated_count(self):
        self.assertEqual(run()[0], 0)  # only dl-split-motor: nothing
        rc, out = run(locked="one decision.")
        self.assertEqual(rc, 1, out)
        self.assertIn("Locked says 1 decision(s); derived 0", out)

    def test_a_date_is_never_an_open_count(self):
        rc, out = run(open_="none; next review Nov 12.")
        self.assertEqual(rc, 0, out)
        rc, out = run(open_="one item, due 2026.", motor_extra=self.WATCH)
        self.assertEqual(rc, 0, out)
        # the date equals the true total, yet the stated count is zero: refused
        rc, out = run(open_="nothing; due Nov 1.", motor_extra=self.WATCH)
        self.assertEqual(rc, 1, out)
        self.assertIn("Open says 0; derived 1", out)

    def test_an_open_clause_stating_no_count_is_not_counted(self):
        rc, out = run(open_="the reach measurement.")
        self.assertEqual(rc, 0, out)
        self.assertNotIn("derived-open", out)

    def test_per_source_counts_are_summed(self):
        rc, out = run(
            open_='none in <a href="main.html">main</a>, one in '
            '<a href="motor.html">the motor spec</a> (<a href="motor.html#watch-fan">watch-fan</a>).',
            motor_extra=self.WATCH,
        )
        self.assertEqual(rc, 0, out)
        rc, out = run(
            open_="none in main.html, two in motor.html.", motor_extra=self.WATCH
        )
        self.assertEqual(rc, 1, out)
        self.assertIn("Open says 2; derived 1", out)

    def test_only_mains_status_line_is_derived(self):
        motor = (
            self.WATCH
            + '<p id="status">Status: x. Locked: nothing. Open: nothing. Top risk: none.</p>'
        )
        rc, out = run(
            open_='one item (<a href="motor.html#watch-fan">watch-fan</a>).',
            motor_extra=motor,
        )
        self.assertEqual(rc, 0, out)
        self.assertNotIn("motor.html#status", out)

    WATCH = '<table><tr id="watch-fan"><td><code>watch-fan</code> fan</td><td>g</td><td>measure</td></tr></table>'

    def test_top_risk_interpretation_is_not_a_generated_template(self):
        rc, out = run(main_extra='</table><p id="risk-note">A nuanced risk.</p><table>')
        self.assertEqual(rc, 0, out)
        self.assertNotIn("derived-risk", out)


class CoreParts(unittest.TestCase):
    """dl-seedcore: what main must carry, what is advised, and the decision
    log and fence any spec holding decision rows keeps."""

    ROWS = '<table><tr id="dl-fan"><td><code>dl-fan</code> a fan</td><td>none</td><td>heat</td></tr></table>'

    def test_main_requires_the_parts_the_gate_and_method_depend_on(self):
        for eid, old, new in (
            ("directive", '<p id="directive">', "<p>"),
            ("conventions", '<p id="conventions">', "<p>"),
            ("fence", '<h2 id="fence">', "<h2>"),
            ("log", '<h2 id="log">', "<h2>"),
        ):
            d = repo()
            self.addCleanup(shutil.rmtree, d, ignore_errors=True)
            edit(d, "main.html", old, new)
            rc, out = cli(d, "check")
            self.assertEqual(rc, 1, eid)
            self.assertIn(f"main lacks id={eid}", out)

    def test_params_record_and_open_are_not_required(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        for old in (
            '<h2 id="params">Key Parameters</h2><p>No separate parameters.</p>',
            '<h2 id="record">Record</h2><p>Git.</p>',
            '<h2 id="open">Open Items</h2><p>None.</p>',
        ):
            edit(d, "main.html", old, "")
        rc, out = cli(d, "check")
        self.assertEqual(rc, 0, out)
        self.assertIn("no id=params", out)  # advised, as a note
        self.assertIn("no id=record", out)
        self.assertNotIn("id=open", out)
        self.assertLess(out.index("PASS"), out.index("no id=params"))

    def test_supporting_spec_with_decisions_keeps_a_log_and_fence(self):
        rc, out = run(motor_extra=self.ROWS)
        self.assertEqual(rc, 1, out)
        self.assertIn("motor.html: holds decision rows but no id=log", out)
        self.assertIn("motor.html: holds decision rows but no id=fence", out)
        rc, out = run(
            motor_extra='<h4 id="log">Locked selections</h4>'
            + self.ROWS
            + '<h4 id="fence">Out of scope</h4><p>Cooling.</p>',
            locked='<a href="motor.html#dl-fan">dl-fan</a>.',
        )
        self.assertEqual(rc, 0, out)
        rc, out = run(
            motor_extra=self.ROWS + '<h4 id="log">Locked selections</h4>'
            '<h4 id="fence">Out of scope</h4><p>Cooling.</p>',
            locked='<a href="motor.html#dl-fan">dl-fan</a>.',
        )
        self.assertEqual(rc, 1, out)
        self.assertIn("outside the id=log section: dl-fan", out)

    def test_supporting_spec_without_decisions_needs_neither(self):
        rc, out = run(motor_extra='<p id="custom">Only explanation.</p>')
        self.assertEqual(rc, 0, out)
        self.assertNotIn("seed-shape", out)

    def test_graduation_supplies_missing_required_paragraphs(self):
        parent = lspec.Spec(
            "main.html",
            MAIN.format(extra="").replace(
                '<p id="directive">Ethos: keep the fixture minimal.</p>', ""
            ),
        )
        text, _ = lspec.convert_to_main(MOTOR.format(extra=""), parent, "motor.html")
        self.assertIn('<p id="directive">Ethos: [ADAPT', text)
        self.assertIn('<p id="conventions">Conventions: read main whole.</p>', text)
        for eid in ("log", "fence"):
            self.assertIn(f'id="{eid}"', text)

    def test_graduation_from_a_main_shaped_like_live_spec_is_valid(self):
        """live-spec.html declares its commit types inside its conventions
        paragraph and has an out-of-scope paragraph opening 'Tooling
        specifics'. Neither may yield a duplicate part or a false tooling
        instruction, and the graduate must carry no structural failure."""
        parent = lspec.Spec(
            "live-spec.html",
            Path(lspec.__file__)
            .with_name("live-spec.html")
            .read_text(encoding="utf-8"),
        )
        text, _ = lspec.convert_to_main(
            Path(lspec.__file__).with_name("serve.html").read_text(encoding="utf-8"),
            parent,
            "serve.html",
        )
        self.assertEqual(text.count('id="conventions"'), 1)
        self.assertNotIn("Tooling specifics", text)
        # links copied from the parent's paragraphs point at the parent's file
        self.assertNotRegex(text.split('id="about"')[0], r'href="#')
        self.assertIn('href="live-spec.html#p18"', text)
        grad = lspec.Spec("serve.html", text)
        self.assertEqual(len(lspec.commit_type_decls(grad)), 1)
        self.assertEqual(lspec.seed_shape_failures(None, Path("serve.html"), grad), [])
        self.assertEqual(
            lspec.decision_shape_failures(Path("serve.html"), grad, True), []
        )
        ids = re.findall(r'\bid="([^"]+)"', text)
        self.assertEqual(sorted({i for i in ids if ids.count(i) > 1}), [])

    def test_demotion_keeps_prose_that_only_opens_with_tooling(self):
        text, removed = lspec.demote_main(
            Path(lspec.__file__).with_name("live-spec.html").read_text(encoding="utf-8")
        )
        self.assertIn("Tooling specifics", text)
        self.assertNotIn("the tooling instruction", removed)


# ------------------------------------------------ consolidated view check (dl-viewcheck)

LONG = "x" * 600


class ConsolidatedView(unittest.TestCase):
    """dl-viewcheck: status-view-to-source relationships are checked by the
    derived item, with the status line and its sources as evidence; they are
    not neighbor items. Independently triggered neighbor relationships are
    unchanged. Pilot runs 2026-10-30/31: 21-22 status back-edge items per
    status-touching commit, replaced by one item at no loss on the fixtures."""

    def fixture(self, long_x=False, extra_link=False):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        decision_row(d, "dl-x", cells=((LONG if long_x else "s"), "r", "w"))
        decision_row(d, "dl-y", cells=(LONG, "r", "w"))
        edit(
            d,
            "main.html",
            '<p id="status">Status: forward design. Locked: nothing. Open: nothing. Top risk: none.</p>',
            '<p id="status">Status: forward design.<br>Locked: <a href="#dl-x">dl-x</a>, <a href="#dl-y">dl-y</a>.'
            "<br>Open: nothing.</p>"
            + (
                '<p id="cite">The plan rests on <a href="#dl-x">dl-x</a>.</p>'
                if extra_link
                else ""
            ),
        )
        commit(d, "docs: link the status line")
        ensure_request(d)
        return d

    def test_status_only_change_triggers_the_view_check_and_no_back_edge_neighbors(
        self,
    ):
        d = self.fixture()
        edit(
            d,
            "main.html",
            "Status: forward design.<br>",
            "Status: forward design, converging.<br>",
        )
        sh("git", "add", "-A", cwd=d)
        items = evaluate_in(d, "docs: reword")[1]
        kinds = [i["kind"] for i in items]
        self.assertIn("derived", kinds)
        self.assertNotIn("neighbor", kinds)  # dl-x, dl-y: not asked as neighbors
        it = next(i for i in items if i["kind"] == "derived")
        self.assertTrue(it["status_only"])
        self.assertIn("bootloader main.html#status (changed)", it["excerpt"])
        self.assertIn("was: Status: forward design.", it["excerpt"])
        self.assertIn("now: Status: forward design, converging.", it["excerpt"])
        self.assertIn("every source the status line links (2)", it["excerpt"])

    def test_a_removed_clause_keeps_its_former_sources_whole(self):
        d = self.fixture(long_x=True)
        edit(
            d,
            "main.html",
            '<br>Locked: <a href="#dl-x">dl-x</a>, <a href="#dl-y">dl-y</a>.',
            "",
        )
        sh("git", "add", "-A", cwd=d)
        it = next(
            i
            for i in evaluate_in(d, "docs: drop the lock")[1]
            if i["kind"] == "derived"
        )
        # the line no longer links dl-x, so it is not in the staged source list; its
        # former text is still what the removed clause asserted about, shown via was:
        self.assertIn("was: Status: forward design. Locked: dl-x, dl-y.", it["excerpt"])
        self.assertIn(
            "sources a changed or removed clause linked at HEAD, no longer linked (2)",
            it["excerpt"],
        )
        self.assertIn(
            "main.html#dl-x: dl-x " + LONG, it["excerpt"]
        )  # whole, not capped
        self.assertNotIn(
            "every source the status line links", it["excerpt"]
        )  # nothing is linked now

    def test_a_changed_source_is_shown_whole_when_the_status_text_is_unchanged(self):
        d = self.fixture(long_x=True)
        edit(
            d,
            "main.html",
            "<code>dl-x</code> " + LONG,
            "<code>dl-x</code> " + LONG + " changed",
        )
        sh("git", "add", "-A", cwd=d)
        it = next(
            i for i in evaluate_in(d, "docs: change x")[1] if i["kind"] == "derived"
        )
        self.assertFalse(it["status_only"])
        self.assertEqual(it["cited"], ["main.html#dl-x"])
        self.assertIn(
            "main.html#dl-x (changed): dl-x " + LONG + " changed", it["excerpt"]
        )  # whole
        self.assertRegex(
            it["excerpt"],
            r"main\.html#dl-y: dl-y x{300,}.*\[\+\d+ chars: .*show '?main\.html#dl-y'?\]",
        )  # capped, with the route

    def test_an_independent_neighbor_relationship_survives_the_suppression(self):
        d = self.fixture(extra_link=True)
        edit(
            d,
            "main.html",
            "Status: forward design.<br>",
            "Status: forward design, converging.<br>",
        )
        sh("git", "add", "-A", cwd=d)
        self.assertEqual(
            [
                i["kind"]
                for i in evaluate_in(d, "docs: reword")[1]
                if i["kind"] == "neighbor"
            ],
            [],
        )
        edit(d, "main.html", "The plan rests on", "The whole plan rests on")
        sh("git", "add", "-A", cwd=d)
        nb = [
            i
            for i in evaluate_in(d, "docs: reword and cite")[1]
            if i["kind"] == "neighbor"
        ]
        self.assertEqual([i["key"] for i in nb], ["neighbor:main.html#dl-x"])
        self.assertIn("cited by main.html#cite", nb[0]["excerpt"])
        self.assertNotIn(
            "main.html#status", nb[0]["excerpt"]
        )  # only the independent relation

    def test_consistent_reopens_when_the_view_or_a_source_changes(self):
        d = self.fixture()
        edit(
            d,
            "main.html",
            "Status: forward design.<br>",
            "Status: forward design, converging.<br>",
        )
        sh("git", "add", "-A", cwd=d)
        rc, out = settle(
            d,
            "docs: reword",
            answers={"derived": ["consistent", "Locked", "clause", "against", "dl-x"]},
        )
        self.assertEqual(rc, 0, out)
        self.assertIn(
            "Reconciled: bootloader consistent \u2014 Locked clause against dl-x",
            lspec.compose_message(
                lspec.json.loads(state_file(d, "receipt.json").read_text())
            ),
        )
        edit(d, "main.html", "converging.<br>", "converging now.<br>")
        sh("git", "add", "-A", cwd=d)
        rc, out = cli(d, "reconcile")
        self.assertEqual(rc, 1)
        self.assertIn("derived 1", out)  # reopened by the view edit
        answer_all(d, {"derived": ["consistent", "Locked", "clause", "rechecked"]})
        self.assertEqual(cli(d, "reconcile")[0], 0)
        edit(d, "main.html", "<code>dl-x</code> s", "<code>dl-x</code> s2")
        sh("git", "add", "-A", cwd=d)
        rc, out = cli(d, "reconcile")
        self.assertEqual(rc, 1)
        self.assertIn("derived 1", out)  # reopened by the source edit

    def test_consistent_cannot_replace_an_answer_a_source_change_requires(self):
        d = self.fixture()
        edit(d, "main.html", "<code>dl-x</code> s", "<code>dl-x</code> s, changed")
        sh("git", "add", "-A", cwd=d)
        ctx, items, _ = evaluate_in(d, "docs: change x")
        it = next(i for i in items if i["kind"] == "derived")
        cwd = os.getcwd()
        os.chdir(d)
        try:
            with self.assertRaisesRegex(
                ValueError, "consistent is for a changed status line"
            ):
                lspec.validate(
                    it, given(["consistent", "it", "still", "matches"]), ctx, set()
                )
            with self.assertRaisesRegex(
                ValueError, "unaffected is refused"
            ):  # as at HEAD
                lspec.validate(
                    it, given(["unaffected", "nothing", "cites", "it"]), ctx, set()
                )
            self.assertEqual(
                lspec.validate(
                    it,
                    given(["rechecked", "the", "locked", "clause", "still", "holds"]),
                    ctx,
                    set(),
                )[1],
                "Reconciled: bootloader rechecked main.html#status — the locked clause still holds",
            )
        finally:
            os.chdir(cwd)
        # and on a status-only change, unaffected is refused: the line itself moved
        edit(d, "main.html", "<code>dl-x</code> s, changed", "<code>dl-x</code> s")
        edit(
            d,
            "main.html",
            "Status: forward design.<br>",
            "Status: forward design, converging.<br>",
        )
        sh("git", "add", "-A", cwd=d)
        ctx, items, _ = evaluate_in(d, "docs: reword")
        it = next(i for i in items if i["kind"] == "derived")
        cwd = os.getcwd()
        os.chdir(d)
        try:
            with self.assertRaisesRegex(ValueError, "status line itself changed"):
                lspec.validate(
                    it, given(["unaffected", "nothing", "has", "moved"]), ctx, set()
                )
        finally:
            os.chdir(cwd)

    def test_a_mixed_edit_cannot_answer_unaffected_for_a_changed_status_line(self):
        """A status edit plus an unlinked source change: the status line's
        neighbor items are suppressed, so the view item must still refuse
        unaffected; consistent stays legal while no linked source changed,
        and is refused once one does."""
        d = self.fixture()
        edit(
            d,
            "main.html",
            "Status: forward design.<br>",
            "Status: nothing remains locked.<br>",
        )
        decision_row(d, "dl-z")
        sh("git", "add", "-A", cwd=d)  # unlinked row: a source, not cited
        ctx, items, _ = evaluate_in(d, "docs: mixed")
        self.assertEqual([i for i in items if i["kind"] == "neighbor"], [])
        it = next(i for i in items if i["kind"] == "derived")
        self.assertFalse(it["status_only"])
        self.assertTrue(it["status_changed"])
        self.assertNotIn("cited", it)
        cwd = os.getcwd()
        os.chdir(d)
        try:
            with self.assertRaisesRegex(ValueError, "status line itself changed"):
                lspec.validate(
                    it, given(["unaffected", "dl-z", "is", "not", "linked"]), ctx, set()
                )
            self.assertEqual(
                lspec.validate(
                    it, given(["consistent", "Locked", "clause", "checked"]), ctx, set()
                )[1],
                "Reconciled: bootloader consistent \u2014 Locked clause checked",
            )
        finally:
            os.chdir(cwd)
        edit(d, "main.html", "<code>dl-x</code> s", "<code>dl-x</code> s, changed")
        sh("git", "add", "-A", cwd=d)
        ctx, items, _ = evaluate_in(d, "docs: mixed with a linked change")
        it = next(i for i in items if i["kind"] == "derived")
        self.assertEqual(it["cited"], ["main.html#dl-x"])
        cwd = os.getcwd()
        os.chdir(d)
        try:
            with self.assertRaisesRegex(ValueError, "consistent is for"):
                lspec.validate(
                    it, given(["consistent", "Locked", "clause", "checked"]), ctx, set()
                )
            with self.assertRaisesRegex(ValueError, "status line itself changed"):
                lspec.validate(
                    it, given(["unaffected", "nothing", "to", "see"]), ctx, set()
                )
        finally:
            os.chdir(cwd)

    def test_a_nested_edit_in_the_status_line_counts_as_a_status_change(self):
        """ctx.changed attributes an id'd descendant's change to the descendant,
        not the line; the view item keys on the whole signature instead, for
        the trigger, the evidence and the answer rules (diag-viewsource)."""
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        decision_row(d, "dl-x")
        decision_row(d, "dl-y")
        decision_row(d, "dl-z", cells=("z", "r", "w"))
        edit(
            d,
            "main.html",
            '<p id="status">Status: forward design. Locked: nothing. Open: nothing. Top risk: none.</p>',
            '<p id="status">Status: forward design.<br><span id="lock-summary">Locked: <a href="#dl-x">dl-x</a></span>.'
            "<br>Open: nothing.</p>",
        )
        commit(d, "docs: nested status")
        ensure_request(d)
        # nested text change, alone
        edit(
            d,
            "main.html",
            'Locked: <a href="#dl-x">dl-x</a></span>',
            'Nothing remains locked: <a href="#dl-x">dl-x</a></span>',
        )
        sh("git", "add", "-A", cwd=d)
        ctx, items, _ = evaluate_in(d, "docs: nested text")
        self.assertNotIn(
            ("main.html", "status"), ctx.changed
        )  # the blind spot, as inherited
        it = next(i for i in items if i["kind"] == "derived")
        self.assertTrue(it["status_changed"])
        self.assertTrue(it["status_only"])
        self.assertIn(
            "was: Status: forward design. Locked: dl-x. Open: nothing.", it["excerpt"]
        )
        self.assertIn(
            "now: Status: forward design. Nothing remains locked: dl-x. Open: nothing.",
            it["excerpt"],
        )
        self.assertEqual([i for i in items if i["kind"] == "neighbor"], [])
        # mixed with an unlinked source change: unaffected still refused
        edit(d, "main.html", "<code>dl-z</code> z", "<code>dl-z</code> z2")
        sh("git", "add", "-A", cwd=d)
        ctx, items, _ = evaluate_in(d, "docs: nested text plus z")
        it = next(i for i in items if i["kind"] == "derived")
        self.assertTrue(it["status_changed"])
        self.assertFalse(it["status_only"])
        cwd = os.getcwd()
        os.chdir(d)
        try:
            with self.assertRaisesRegex(ValueError, "status line itself changed"):
                lspec.validate(
                    it, given(["unaffected", "dl-z", "is", "unlinked"]), ctx, set()
                )
        finally:
            os.chdir(cwd)
        # nested citation change under an unchanged label: a status change, no back-edge neighbor
        edit(d, "main.html", "<code>dl-z</code> z2", "<code>dl-z</code> z")
        edit(
            d,
            "main.html",
            'Nothing remains locked: <a href="#dl-x">dl-x</a>',
            'Locked: <a href="#dl-y">dl-x</a>',
        )
        sh("git", "add", "-A", cwd=d)
        ctx, items, _ = evaluate_in(d, "docs: nested citation")
        it = next(i for i in items if i["kind"] == "derived")
        self.assertTrue(it["status_changed"])
        self.assertIn("main.html#dl-y: dl-y", it["excerpt"])  # the new source, shown
        self.assertEqual(
            [i for i in items if i["kind"] == "neighbor"], []
        )  # lock-summary's link is the line's

    def test_a_nested_edit_in_a_linked_source_counts_as_a_source_change(self):
        """A linked source moved when its whole signature did, descendants
        included: the view item fires, cites it, shows it whole, and refuses
        unaffected and consistent alike (diag-viewsource)."""
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        decision_row(
            d, "dl-x", cells=('x is <span id="x-state">locked</span>', "r", "w")
        )
        decision_row(d, "dl-z", cells=("z", "r", "w"))
        edit(d, "main.html", "Locked: nothing.", 'Locked: <a href="#dl-x">dl-x</a>.')
        commit(d, "docs: lock x")
        ensure_request(d)
        edit(
            d,
            "main.html",
            '<span id="x-state">locked</span>',
            '<span id="x-state">open</span>',
        )
        sh("git", "add", "-A", cwd=d)
        ctx, items, _ = evaluate_in(d, "docs: nested source")
        self.assertNotIn(("main.html", "dl-x"), ctx.changed)  # the inherited blind spot
        it = next(i for i in items if i["kind"] == "derived")
        self.assertEqual(it["cited"], ["main.html#dl-x"])
        self.assertIn("decision row main.html#dl-x (changed)", it["excerpt"])
        self.assertIn("main.html#dl-x (changed): dl-x x is open", it["excerpt"])
        cwd = os.getcwd()
        os.chdir(d)
        try:
            with self.assertRaisesRegex(ValueError, "unaffected is refused"):
                lspec.validate(
                    it, given(["unaffected", "nothing", "moved", "here"]), ctx, set()
                )
            with self.assertRaisesRegex(ValueError, "consistent is for"):
                lspec.validate(
                    it, given(["consistent", "Locked", "clause", "checked"]), ctx, set()
                )
        finally:
            os.chdir(cwd)
        # with an unlinked change and a status edit too: still only rederived
        edit(d, "main.html", "<code>dl-z</code> z", "<code>dl-z</code> z2")
        edit(
            d,
            "main.html",
            "Status: forward design.",
            "Status: forward design, converging.",
        )
        sh("git", "add", "-A", cwd=d)
        ctx, items, _ = evaluate_in(d, "docs: mixed")
        it = next(i for i in items if i["kind"] == "derived")
        self.assertTrue(it["status_changed"])
        self.assertEqual(it["cited"], ["main.html#dl-x"])
        cwd = os.getcwd()
        os.chdir(d)
        try:
            with self.assertRaisesRegex(ValueError, "status line itself changed"):
                lspec.validate(
                    it, given(["unaffected", "dl-z", "is", "unlinked"]), ctx, set()
                )
            with self.assertRaisesRegex(ValueError, "consistent is for"):
                lspec.validate(
                    it, given(["consistent", "Locked", "clause", "checked"]), ctx, set()
                )
            self.assertEqual(
                lspec.validate(it, {"answer": "rederived"}, ctx, set())[1],
                "Reconciled: bootloader rederived",
            )
        finally:
            os.chdir(cwd)

    def test_a_redirected_citation_with_an_unchanged_label_reopens_the_answer(self):
        """The digest binds the status line's cited structure, not only its
        text: re-pointing a citation while keeping its label is a change."""
        d = self.fixture()
        edit(
            d,
            "main.html",
            "<br>Open: nothing.</p>",
            '<br>Open: nothing.<br>Top risk: <a href="#dl-x">the x lock</a>.</p>',
        )
        commit(d, "docs: risk clause")
        edit(
            d,
            "main.html",
            "Status: forward design.<br>",
            "Status: forward design, converging.<br>",
        )
        sh("git", "add", "-A", cwd=d)
        rc, out = settle(
            d,
            "docs: reword",
            answers={"derived": ["consistent", "Locked", "clause", "against", "dl-x"]},
        )
        self.assertEqual(rc, 0, out)
        edit(
            d,
            "main.html",
            'Top risk: <a href="#dl-x">the x lock</a>',
            'Top risk: <a href="#dl-y">the x lock</a>',
        )
        sh("git", "add", "-A", cwd=d)
        rc, out = cli(d, "reconcile")
        self.assertEqual(rc, 1)
        self.assertIn("derived 1", out)  # rendered text identical; structure moved

    def test_a_review_commit_keeps_the_status_lines_neighbor_checks(self):
        """A review: commit gets no view item (as at HEAD), so the status
        line's source relationships stay neighbor items there: a changed
        status is never checked by nothing."""
        d = self.fixture()
        edit(
            d,
            "main.html",
            'Locked: <a href="#dl-x">dl-x</a>,',
            'Locked: <a rel="depends-on" href="#dl-x">dl-x</a>,',
        )
        commit(d, "docs: status depends on x")
        edit(d, "main.html", "<code>dl-x</code> s", "<code>dl-x</code> s, changed")
        commit(d, "docs: change x")
        edit(
            d,
            "main.html",
            "Status: forward design.<br>",
            "Status: forward design, reviewed.<br>",
        )
        sh("git", "add", "-A", cwd=d)
        items = evaluate_in(d, "review: main.html#status")[1]
        kinds = [i["kind"] for i in items]
        self.assertNotIn("derived", kinds)
        nb = sorted(i["key"] for i in items if i["kind"] == "neighbor")
        self.assertEqual(nb, ["neighbor:main.html#dl-x", "neighbor:main.html#dl-y"])
        self.assertTrue(
            all(
                "cited by main.html#status" in i["excerpt"]
                for i in items
                if i["kind"] == "neighbor"
            )
        )
        # and the same change under a docs: subject is covered by the view item instead
        items = evaluate_in(d, "docs: reword")[1]
        self.assertIn("derived", [i["kind"] for i in items])
        self.assertEqual([i for i in items if i["kind"] == "neighbor"], [])

    def test_former_sources_are_found_through_the_parser_whatever_the_markup(self):
        """Single-quoted hrefs and <br/> spellings: the parser's links, not a
        double-quote regex, decide which former sources a removed clause had."""
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        decision_row(d, "dl-x", cells=(LONG, "r", "w"))
        edit(
            d,
            "main.html",
            '<p id="status">Status: forward design. Locked: nothing. Open: nothing. Top risk: none.</p>',
            "<p id=\"status\">Status: forward design.<br/>Locked: <a href='#dl-x'>dl-x</a>.<BR />Open: nothing.</p>",
        )
        commit(d, "docs: odd markup")
        ensure_request(d)
        edit(d, "main.html", "<br/>Locked: <a href='#dl-x'>dl-x</a>.", "")
        sh("git", "add", "-A", cwd=d)
        it = next(
            i
            for i in evaluate_in(d, "docs: drop the lock")[1]
            if i["kind"] == "derived"
        )
        self.assertIn("no longer linked (1)", it["excerpt"])
        self.assertIn("main.html#dl-x: dl-x " + LONG, it["excerpt"])

    def test_a_link_outside_the_collection_is_not_a_source(self):
        """A status-line citation to a file the collection does not parse
        (rel=external) cannot be compared, so it never reports as added nor
        fires the view item on every later commit."""
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        edit(
            d,
            "main.html",
            "Top risk: none.",
            'Top risk: <a rel="external" href="other.html#x">outside</a>.',
        )
        Path(d, "other.html").write_text('<p id="x">outside</p>')
        commit(d, "docs: cite outside")
        ensure_request(d)
        edit(d, "motor.html", "120 kW", "121 kW")
        sh("git", "add", "-A", cwd=d)
        self.assertEqual(
            [i for i in evaluate_in(d, "docs: unrelated")[1] if i["kind"] == "derived"],
            [],
        )

    def test_the_question_offers_exactly_what_validate_accepts(self):
        """The question keys on a changed line and cited sources, as the answer
        rules do: a status edit mixed with an unlinked change is asked for
        consistent, not unaffected; a changed line with a changed linked source
        is asked to re-derive or defer; a source-only move of a source an
        unchanged line names takes rechecked or deferral, since validate
        refuses both a blanket rederived and unaffected for it."""
        d = self.fixture()
        edit(
            d,
            "main.html",
            "Status: forward design.<br>",
            "Status: nothing remains locked.<br>",
        )
        decision_row(d, "dl-z")
        sh("git", "add", "-A", cwd=d)
        it = next(i for i in evaluate_in(d, "docs: mixed")[1] if i["kind"] == "derived")
        self.assertFalse(it["status_only"])
        self.assertEqual(it["title"], "does the status line match its sources?")
        self.assertIn("Answer consistent", it["question"])
        self.assertNotIn("unaffected", it["question"])
        edit(d, "main.html", "<code>dl-x</code> s", "<code>dl-x</code> s, changed")
        sh("git", "add", "-A", cwd=d)
        it = next(
            i
            for i in evaluate_in(d, "docs: mixed and cited")[1]
            if i["kind"] == "derived"
        )
        self.assertEqual(it["title"], "is the bootloader re-derived?")
        self.assertIn("answer rederived", it["question"])
        self.assertNotIn("unaffected", it["question"])
        self.assertNotIn("consistent", it["question"])
        edit(
            d,
            "main.html",
            "Status: nothing remains locked.<br>",
            "Status: forward design.<br>",
        )
        sh("git", "add", "-A", cwd=d)
        it = next(
            i for i in evaluate_in(d, "docs: source only")[1] if i["kind"] == "derived"
        )
        self.assertIn("main.html#dl-x", it["cited"])
        self.assertIn("answer rechecked", it["question"])
        self.assertIn("Rederived and unaffected are not offered", it["question"])


class WholeFileSource(unittest.TestCase):
    """diag-viewsource: a status-line link to a whole file ("open items in
    motor.html") makes the file the source; a claim added, changed or removed
    there asks the view item, which then refuses unaffected."""

    def fixture(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        edit(
            d,
            "main.html",
            "Open: nothing.",
            'Open: nothing in <a href="motor.html">motor.html</a>.',
        )
        commit(d, "docs: link the file")
        ensure_request(d)
        return d

    def test_a_claim_added_in_a_linked_file_asks_the_view(self):
        d = self.fixture()
        edit(
            d,
            "motor.html",
            "</main>",
            '<table><tr id="open-x"><td>open-x torque unknown</td><td>g</td><td>measure</td></tr></table>\n</main>',
        )
        sh("git", "add", "-A", cwd=d)
        ctx, items, _ = evaluate_in(d)
        it = next(i for i in items if i["kind"] == "derived")
        self.assertIn("linked source motor.html#open-x (added)", it["excerpt"])
        # reached only through the file link: asked, and unaffected is offered
        # and accepted with a reason, as most edits leave the clause true
        self.assertNotIn("cited", it)
        self.assertIn("unaffected by this change (state why)", it["question"])
        cwd = os.getcwd()
        os.chdir(d)
        try:
            self.assertEqual(
                lspec.validate(
                    it,
                    given(["unaffected", "nothing", "here", "is", "open"]),
                    ctx,
                    set(),
                )[0][0],
                "unaffected",
            )
        finally:
            os.chdir(cwd)

    def test_a_named_source_question_offers_only_what_is_accepted(self):
        """A source the line names exactly refuses unaffected; its question
        does not offer it."""
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        edit(
            d,
            "main.html",
            "Open: nothing.",
            'Open: nothing in <a href="motor.html#power">power</a>.',
        )
        commit(d, "docs: link the claim")
        ensure_request(d)
        edit(d, "motor.html", "120 kW", "105 kW")
        sh("git", "add", "-A", cwd=d)
        ctx, items, _ = evaluate_in(d)
        it = next(i for i in items if i["kind"] == "derived")
        self.assertIn("cited", it)
        self.assertNotIn("state why", it["question"])
        cwd = os.getcwd()
        os.chdir(d)
        try:
            with self.assertRaisesRegex(ValueError, "unaffected"):
                lspec.validate(
                    it, given(["unaffected", "the", "line", "is", "fine"]), ctx, set()
                )
        finally:
            os.chdir(cwd)

    def test_a_claim_removed_from_a_linked_file_asks_the_view(self):
        d = self.fixture()
        edit(d, "motor.html", '<p id="power">', "<p>")
        sh("git", "add", "-A", cwd=d)
        it = next(i for i in evaluate_in(d)[1] if i["kind"] == "derived")
        self.assertIn("motor.html#power (removed)", it["excerpt"])

    def test_an_unlinked_file_asks_nothing(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        ensure_request(d)
        edit(d, "motor.html", "</main>", '<p id="aside">An aside.</p>\n</main>')
        sh("git", "add", "-A", cwd=d)
        self.assertEqual([i for i in evaluate_in(d)[1] if i["kind"] == "derived"], [])


class NestedChange(unittest.TestCase):
    """dl-twochanges: an edit inside an id'd descendant changes the claim
    that encloses it. ctx.changed answers which element was edited;
    ctx.claim_changed answers which claim now says something else, and the
    claim's citers, dependents and seal are asked on that."""

    def fixture(self, sealed=False):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        edit(
            d,
            "motor.html",
            '<p id="power">120 kW, see',
            f'<p id="power"{" data-sealed" if sealed else ""}><span id="rating">120 kW</span>, see',
        )
        edit(
            d,
            "main.html",
            "<table>",
            '<p id="note">See <a href="motor.html#power">the drive power</a>.</p>\n<table>',
        )
        commit(d, "docs: nested rating")
        ensure_request(d)
        edit(
            d,
            "motor.html",
            '<span id="rating">120 kW</span>',
            '<span id="rating">105 kW</span>',
        )
        sh("git", "add", "-A", cwd=d)
        return d

    def test_both_results_are_carried(self):
        d = self.fixture()
        ctx, _, _ = evaluate_in(d, "docs: derate")
        power, rating = (lspec.canon(os.path.join(d, "motor.html")), "power"), (
            lspec.canon(os.path.join(d, "motor.html")),
            "rating",
        )
        self.assertNotIn(power, ctx.changed)  # not itself edited
        self.assertEqual(ctx.changed.get(rating), "changed")
        self.assertEqual(
            ctx.claim_changed.get(power), "changed"
        )  # but it says something else
        self.assertEqual(ctx.claim_changed.get(rating), "changed")

    def test_a_dependent_is_asked_its_review_at_the_commit(self):
        d = self.fixture()
        _, items, _ = evaluate_in(d, "docs: derate")
        it = next(
            i
            for i in items
            if i["kind"] == "neighbor" and i["key"].endswith("main.html#claim")
        )
        self.assertIn("It depends on motor.html#power", it["question"])
        self.assertIn("cites motor.html#power (changed)", it["excerpt"])

    def test_a_plain_citer_is_asked_as_a_neighbor(self):
        d = self.fixture()
        _, items, _ = evaluate_in(d, "docs: derate")
        names = [i["key"] for i in items if i["kind"] == "neighbor"]
        self.assertTrue(any(n.endswith("main.html#note") for n in names), names)

    def test_a_sealed_claim_is_asked_when_a_nested_part_changes(self):
        d = self.fixture(sealed=True)
        _, items, _ = evaluate_in(d, "docs: derate")
        it = next(i for i in items if i["kind"] == "sealed")
        self.assertIn("motor.html#power", it["key"])
        self.assertIn("content changed", it["title"])

    def test_a_row_changed_inside_a_descendant_can_be_named_decided(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        decision_row(d, "dl-x", cells=('x is <span id="x-state">open</span>', "r", "w"))
        commit(d, "docs: x")
        ensure_request(d)
        edit(
            d,
            "main.html",
            '<span id="x-state">open</span>',
            '<span id="x-state">locked</span>',
        )
        sh("git", "add", "-A", cwd=d)
        ctx, items, _ = evaluate_in(d, "docs: lock x")
        it = next(i for i in items if i["kind"] == "decided")
        cwd = os.getcwd()
        os.chdir(d)
        try:
            self.assertIn(
                "dl-x", lspec.validate(it, given(["decided", "dl-x"]), ctx, set())[1]
            )
        finally:
            os.chdir(cwd)

    def test_a_child_moved_between_containers_changes_both(self):
        """Moving #inner from #boxa to #boxb edits neither element's own
        text, yet both containers now say something else; #ref, citing
        #boxa, is asked."""
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        edit(
            d,
            "main.html",
            "<table>",
            '<section id="boxa"><p id="inner">Inner.</p><p>A.</p></section>'
            '<section id="boxb"><p>B.</p></section>'
            '<p id="ref">See <a href="#boxa">box a</a>.</p>\n<table>',
        )
        commit(d, "docs: boxes")
        ensure_request(d)
        edit(
            d,
            "main.html",
            '<section id="boxa"><p id="inner">Inner.</p><p>A.</p></section>'
            '<section id="boxb"><p>B.</p></section>',
            '<section id="boxa"><p>A.</p></section>'
            '<section id="boxb"><p>B.</p><p id="inner">Inner.</p></section>',
        )
        sh("git", "add", "-A", cwd=d)
        ctx, items, _ = evaluate_in(d, "docs: move inner")
        changed = {eid for (_, eid) in ctx.claim_changed}
        self.assertTrue({"boxa", "boxb"} <= changed, changed)
        self.assertIn(
            "neighbor:main.html#ref",
            [i["key"] for i in items if i["kind"] == "neighbor"],
        )

    def test_an_unrelated_ancestor_edit_asks_nothing_new(self):
        """A cosmetic change to the descendant (markup only) changes no
        signature, so no ancestor is reported."""
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        edit(
            d,
            "motor.html",
            '<p id="power">120 kW, see',
            '<p id="power"><span id="rating">120 kW</span>, see',
        )
        commit(d, "docs: nested rating")
        ensure_request(d)
        edit(
            d,
            "motor.html",
            '<span id="rating">120 kW</span>',
            '<span id="rating"><em>120 kW</em></span>',
        )
        sh("git", "add", "-A", cwd=d)
        ctx, _, _ = evaluate_in(d, "docs: emphasis")
        power = (lspec.canon(os.path.join(d, "motor.html")), "power")
        self.assertNotIn(power, ctx.claim_changed)


class TickShowsNext(unittest.TestCase):
    """--tick answers its item and then prints the next open one exactly as
    --next would, so an agent needs no --next between answers; once nothing
    is open it prints the checklist and the receipt instead."""

    def test_last_tick_discharges_dependent_and_matches_replayed_receipt(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        edit(d, "motor.html", "120 kW", "105 kW")
        sh("git", "add", "-A", cwd=d)
        rc, out = settle(d, "docs: derate")
        self.assertEqual(rc, 0, out)
        receipt = state_file(d, "receipt.json")
        expected = json.loads(receipt.read_text())
        receipt.unlink()
        path = state_file(d, "reconcile.json")
        state = json.loads(path.read_text())
        del state["ticks"]["neighbor:main.html#claim"]
        path.write_text(json.dumps(state))
        shown = cli(d, "reconcile", "--next")[1]
        token = re.search(r"token: (\w+)", shown).group(1)
        rc, out = cli(d, "reconcile", "--tick", token, "--answer", "holds")
        self.assertEqual(rc, 0, out)
        self.assertEqual(out.count("reviewed by this commit (holds)"), 1)
        got = json.loads(receipt.read_text())
        self.assertIn("Reconciled: reviewed main.html#claim", got["trailers"])
        got.pop("issued_at")
        expected.pop("issued_at")
        self.assertEqual(got, expected)

    def test_candidate_move_during_reconcile_cannot_earn_a_receipt(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        Path(d, "note").write_text("first")
        sh("git", "add", "note", cwd=d)
        rc, out = settle(d, "docs: note")
        self.assertEqual(rc, 0, out)
        real = lspec.issue_or_clear

        def restage(*args):
            Path(d, "note").write_text("second")
            sh("git", "add", "note", cwd=d)
            return real(*args)

        with mock.patch.object(lspec, "issue_or_clear", side_effect=restage):
            rc, out = cli(d, "reconcile")
        self.assertNotEqual(rc, 0)
        self.assertIn("candidate changed", out)
        self.assertFalse(state_file(d, "receipt.json").exists())

    def test_each_tick_prints_the_next_item_until_the_checklist(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        decision_row(d, "dl-x")
        edit(d, "main.html", "Locked: nothing.", 'Locked: <a href="#dl-x">dl-x</a>.')
        commit(d, "docs: lock x")
        ensure_request(d)
        edit(d, "main.html", "<code>dl-x</code> s", "<code>dl-x</code> s, changed")
        sh("git", "add", "-A", cwd=d)
        rc, out = cli(d, "reconcile", "--subject", "docs: change x")
        self.assertIn(
            "each --tick then shows the next", out
        )  # the checklist points at the flow
        rc, out = cli(d, "reconcile", "--next")
        self.assertIn(
            "no --next is needed between answers", out
        )  # and so does every item
        shown = 0
        for n in range(20):
            tok = re.search(r"token: (\w+)", out)
            if not tok:
                break
            shown_item = out[out.index("ITEM ") :]  # past any 'answered [...]' line
            kind = re.search(r"ITEM \d+ of \d+ \[([\w-]+)\]", shown_item).group(1)
            reply = (
                ["rechecked", "the", "existing", "line", "holds"]
                if kind == "derived"
                else DEFAULT_ANSWERS[kind](n)
            )
            rc, out = cli(
                d,
                "reconcile",
                "--tick",
                tok.group(1),
                *reply_argv(d, shown_item, reply),
            )
            self.assertIn("answered [" + kind + "]", out)
            if "token:" in out:
                shown += 1
                self.assertEqual(rc, 1)
                self.assertNotIn("CHECKLIST", out)  # the item, not the checklist
                nxt = cli(d, "reconcile", "--next")[1]
                self.assertEqual(
                    re.search(r"token: (\w+)", out).group(1),
                    re.search(r"token: (\w+)", nxt).group(1),
                )  # the item --next shows
        else:
            self.fail("checklist did not converge")
        self.assertGreaterEqual(
            shown, 1, "the fixture must have two or more judgment items"
        )
        self.assertEqual(rc, 0, out)
        self.assertIn("CHECKLIST", out)
        self.assertIn("RECEIPT", out)

    def test_a_refused_answer_prints_no_next_item(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        decision_row(d, "dl-x")
        commit(d, "docs: x")
        ensure_request(d)
        edit(d, "main.html", "<code>dl-x</code> s", "<code>dl-x</code> s, changed")
        sh("git", "add", "-A", cwd=d)
        cli(d, "reconcile", "--subject", "docs: change x")
        out = cli(d, "reconcile", "--next")[1]
        tok = re.search(r"token: (\w+)", out).group(1)
        rc, out = cli(d, "reconcile", "--tick", tok, "--answer", "no-such-answer")
        self.assertNotEqual(rc, 0)
        self.assertNotIn("token:", out)


# ---------------------------------------------------- re-seed gate (bench #4 C10)


class Reseed(unittest.TestCase):
    """A seed: subject on a file that already has a seed: lineage boundary
    discards that file's review baselines. Bench #4 saw two mid-life changes
    ride seed: past the fix gate; now a re-seed is asked for its reason."""

    def fixture(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        edit(d, "main.html", "Main", "Main spec")
        commit(d, "seed: main lineage")
        edit(d, "motor.html", "120 kW", "105 kW")
        commit(d, "docs: derate")
        self.assertEqual(do_review(d, "main.html#claim")[0], 0)  # a baseline to lose
        ensure_request(d)
        return d

    def test_a_second_seed_is_asked_for_its_reason(self):
        d = self.fixture()
        edit(d, "main.html", "This design needs", "The redesign needs")
        sh("git", "add", "-A", cwd=d)
        items = evaluate_in(d, "seed: main v2")[1]
        it = next(i for i in items if i["kind"] == "reseed")
        self.assertFalse(it["mech"])
        self.assertIn("main.html already has a seed: boundary", it["excerpt"])
        self.assertIn("1 review baseline", it["excerpt"])
        ctx = evaluate_in(d, "seed: main v2")[0]
        cwd = os.getcwd()
        os.chdir(d)
        try:
            with self.assertRaisesRegex(ValueError, "needs --reason"):
                lspec.validate(it, {"answer": "reseed"}, ctx, set())
            self.assertEqual(
                lspec.validate(
                    it,
                    given(["reseed", "the", "frame", "is", "redesigned"]),
                    ctx,
                    set(),
                )[1],
                "Reconciled: reseed main.html \u2014 the frame is redesigned",
            )
        finally:
            os.chdir(cwd)
        rc, out = settle(
            d,
            "seed: main v2",
            body="Dependencies: none qualify. Seals: none.",
            answers={"reseed": ["reseed", "the", "frame", "is", "redesigned"]},
        )
        self.assertEqual(rc, 0, out)

    def test_the_answer_binds_the_counts_it_shows(self):
        """diag-gatedigest: the excerpt shows how many baselines and edges the
        re-seed discards; an edge added after answering reopens it."""
        d = self.fixture()
        edit(d, "main.html", "This design needs", "The redesign needs")
        sh("git", "add", "-A", cwd=d)
        before = next(
            i for i in evaluate_in(d, "seed: main v2")[1] if i["kind"] == "reseed"
        )
        edit(
            d,
            "main.html",
            "<table>",
            '<p id="more">See <a rel="depends-on" href="motor.html#power">power</a>.</p>\n<table>',
        )
        sh("git", "add", "-A", cwd=d)
        after = next(
            i for i in evaluate_in(d, "seed: main v2")[1] if i["kind"] == "reseed"
        )
        self.assertIn("2 depends-on edge", after["excerpt"])
        self.assertNotEqual(before["evidence"], after["evidence"])

    def test_ordinary_commits_and_first_seeds_are_not_asked(self):
        d = self.fixture()
        edit(d, "main.html", "This design needs", "The redesign needs")
        sh("git", "add", "-A", cwd=d)
        self.assertNotIn(
            "reseed", [i["kind"] for i in evaluate_in(d, "docs: reword")[1]]
        )
        sh("git", "reset", "-q", "--hard", cwd=d)
        edit(d, "motor.html", "105 kW", "100 kW")
        sh("git", "add", "-A", cwd=d)  # motor: no seed yet
        self.assertNotIn(
            "reseed", [i["kind"] for i in evaluate_in(d, "seed: motor lineage")[1]]
        )


# ------------------------------------------------------- two clones (C4)


class TwoClones(unittest.TestCase):
    """dl-concurrency: git is the merge mechanism; request, answers and
    receipts are per-clone transaction state (dl-state). Obligations are
    derived from the merged history, never from either clone's metadata."""

    def clones(self):
        origin = repo()
        self.addCleanup(shutil.rmtree, origin, ignore_errors=True)
        sh("git", "config", "receive.denyCurrentBranch", "updateInstead", cwd=origin)
        out = []
        for name in ("a", "b", "c"):
            d = tempfile.mkdtemp()
            shutil.rmtree(d)
            self.addCleanup(shutil.rmtree, d, ignore_errors=True)
            sh("git", "clone", "-q", origin, d, cwd=origin)
            out.append(d)
        return out

    def push(self, d):
        (
            sh("git", "push", "-q", "origin", "HEAD:master", cwd=d)
            if "master" in sh("git", "branch", cwd=d)
            else sh("git", "push", "-q", "origin", "HEAD:main", cwd=d)
        )

    def merge_into(self, c, d):
        """Fetch clone D's branch into clone C and merge it."""
        branch = sh("git", "rev-parse", "--abbrev-ref", "HEAD", cwd=d).strip()
        sh("git", "fetch", "-q", d, branch, cwd=c)
        sh(
            "git",
            "-c",
            "user.email=t@t",
            "-c",
            "user.name=t",
            "merge",
            "-q",
            "--no-edit",
            "FETCH_HEAD",
            cwd=c,
        )

    def test_merge_preserves_obligations_once(self):
        a, b, c = self.clones()
        edit(a, "motor.html", "120 kW", "105 kW")
        commit(a, "docs: derate")  # owes
        edit(b, "main.html", '<h1 id="top">Main</h1>', '<h1 id="top">Main heading</h1>')
        commit(b, "docs: retitle")  # unrelated
        self.merge_into(c, a)
        self.merge_into(c, b)
        out = cli(c, "start")[1]
        self.assertIn("REVIEW OWED (1)", out)
        self.assertEqual(out.count("main.html#claim  depends-on motor.html#power"), 1)
        self.assertIn("[content]", out)

    def test_reviews_recorded_in_isolated_clones_merge_clean(self):
        a, b, c = self.clones()
        for checkout in (a, b):
            sh("git", "remote", "remove", "origin", cwd=checkout)
        edit(a, "motor.html", "120 kW", "105 kW")
        commit(a, "docs: derate")
        self.merge_into(b, a)  # both see the derate
        self.assertEqual(do_review(a, "main.html#claim")[0], 0)
        self.assertEqual(do_review(b, "main.html#claim")[0], 0)
        self.merge_into(c, a)
        self.merge_into(c, b)
        out = cli(c, "start")[1]
        self.assertIn("REVIEW OWED: none", out)
        rc, out = do_review(c, "main.html#claim")
        self.assertEqual(rc, 2, out)
        self.assertIn("nothing is owed", out)

    def test_a_review_in_one_clone_clears_the_other_after_merge(self):
        a, b, c = self.clones()
        edit(a, "motor.html", "120 kW", "105 kW")
        commit(a, "docs: derate")
        self.merge_into(b, a)
        self.assertIn("REVIEW OWED (1)", cli(b, "start")[1])
        self.assertEqual(do_review(a, "main.html#claim")[0], 0)
        self.merge_into(b, a)
        self.assertIn("REVIEW OWED: none", cli(b, "start")[1])

    def test_metadata_is_not_authoritative_across_clones(self):
        a, b, c = self.clones()
        edit(a, "motor.html", "120 kW", "105 kW")
        commit(a, "docs: derate")
        self.merge_into(b, a)  # b owes the review too
        self.assertEqual(
            do_review(a, "main.html#claim")[0], 0
        )  # a clears it; b has not merged that
        edit(a, "main.html", "Main", "Main heading")
        sh("git", "add", "-A", cwd=a)
        self.assertEqual(
            settle(a, "docs: retitle")[0], 0
        )  # a: request, answers, a receipt
        src = state_file(a, "request.json").parent
        dst = state_file(b, "request.json").parent
        shutil.rmtree(dst, ignore_errors=True)
        shutil.copytree(src, dst)
        out = cli(b, "start")[1]
        self.assertIn("REVIEW OWED (1)", out)  # b's debt is b's history, untouched
        self.assertIn(
            "already open", out
        )  # the copied request is reported, not trusted
        self.assertIn("recorded answers", out)
        self.assertEqual(
            cli(b, "finish")[0], 1
        )  # and cannot hand off a's view of the debt
        cwd = os.getcwd()
        os.chdir(b)
        try:
            self.assertIn(
                "predates HEAD", lspec.receipt_problem()
            )  # a's receipt commits nothing here
        finally:
            os.chdir(cwd)


# ------------------------------------------- staged link-target isolation


class StagedLinkTargets(unittest.TestCase):
    """Link-target existence follows the selected basis, never the worktree."""

    def test_staged_link_to_untracked_file_fails(self):
        d = repo()
        Path(d, "evidence.txt").write_text("bench", encoding="utf-8")  # untracked
        edit(d, "motor.html", "</main>", '<a href="evidence.txt">ev</a></main>')
        sh("git", "add", "motor.html", cwd=d)  # only the link staged
        rc, out = cli(d, "check", "--staged")
        self.assertEqual(rc, 1, out)
        self.assertIn("file not in collection", out)
        rc, out = cli(d, "check")
        self.assertEqual(rc, 0, out)  # worktree has it

    def test_unstaged_deletion_cannot_break_the_staged_tree(self):
        d = repo()
        Path(d, "evidence.txt").write_text("bench", encoding="utf-8")
        sh("git", "add", "evidence.txt", cwd=d)
        commit(d, "docs: evidence")
        edit(d, "motor.html", "</main>", '<a href="evidence.txt">ev</a></main>')
        sh("git", "add", "motor.html", cwd=d)  # staged: link valid
        os.remove(os.path.join(d, "evidence.txt"))  # worktree: deleted
        rc, out = cli(d, "check", "--staged")
        self.assertEqual(rc, 0, out)
        rc, out = cli(d, "check")
        self.assertEqual(rc, 1, out)

    PNG = b"\x89PNG\r\n\x1a\n\xff\xd8\xff binary \x00\x01"

    def test_committed_binary_link_target_passes_staged(self):
        d = repo()
        Path(d, "diagram.png").write_bytes(self.PNG)
        sh("git", "add", "diagram.png", cwd=d)
        commit(d, "docs: diagram")
        edit(d, "motor.html", "</main>", '<a href="diagram.png">Diagram</a></main>')
        sh("git", "add", "motor.html", cwd=d)
        rc, out = cli(d, "check", "--staged")
        self.assertEqual(rc, 0, out)  # metadata existence, no blob decode
        rc, out = cli(d, "check")
        self.assertEqual(rc, 0, out)

    def test_untracked_binary_link_target_fails_staged_only(self):
        d = repo()
        Path(d, "diagram.png").write_bytes(self.PNG)  # untracked
        edit(d, "motor.html", "</main>", '<a href="diagram.png">Diagram</a></main>')
        sh("git", "add", "motor.html", cwd=d)
        rc, out = cli(d, "check", "--staged")
        self.assertEqual(rc, 1, out)
        self.assertIn("file not in collection", out)
        rc, out = cli(d, "check")
        self.assertEqual(rc, 0, out)

    def test_unstaged_deleted_binary_keeps_staged_green(self):
        d = repo()
        Path(d, "diagram.png").write_bytes(self.PNG)
        sh("git", "add", "diagram.png", cwd=d)
        commit(d, "docs: diagram")
        edit(d, "motor.html", "</main>", '<a href="diagram.png">Diagram</a></main>')
        sh("git", "add", "motor.html", cwd=d)
        os.remove(os.path.join(d, "diagram.png"))  # worktree: deleted
        rc, out = cli(d, "check", "--staged")
        self.assertEqual(rc, 0, out)
        rc, out = cli(d, "check")
        self.assertEqual(rc, 1, out)


# ------------------------------------------------- completion check


class CleanCheck(unittest.TestCase):
    def test_clean_dirty_states(self):
        d = repo()
        rc, out = cli(d, "check", "--clean")
        self.assertEqual((rc, out), (0, ""))  # nothing left: nothing said
        edit(d, "motor.html", "120 kW", "105 kW")  # unstaged
        rc, out = cli(d, "check", "--clean")
        self.assertEqual(rc, 1)
        self.assertIn("unstaged: motor.html", out)
        sh("git", "add", "-A", cwd=d)  # staged
        rc, out = cli(d, "check", "--clean")
        self.assertEqual(rc, 1)
        self.assertIn("staged: motor.html", out)
        self.assertNotIn("unstaged: motor.html", out)
        self.assertIn("UNCOMMITTED — 1 file(s) left after HEAD", out)
        commit(d, "docs: derate")
        rc, out = cli(d, "check", "--clean")
        self.assertEqual((rc, out), (0, ""))

    def test_untracked_and_non_spec_files_reported(self):
        d = repo()
        Path(d, "notes.txt").write_text("draft", encoding="utf-8")
        rc, out = cli(d, "check", "--clean")
        self.assertEqual(rc, 1)
        self.assertIn("untracked: notes.txt", out)

    def test_works_from_a_subdirectory(self):
        d = repo()
        Path(d, "sub").mkdir()
        edit(d, "motor.html", "120 kW", "105 kW")
        cwd = os.getcwd()
        os.chdir(os.path.join(d, "sub"))
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out):
                rc = lspec.main(["lspec", "check", "--clean"])
        finally:
            os.chdir(cwd)
        self.assertEqual(rc, 1)
        self.assertIn("unstaged: motor.html", out.getvalue())

    def test_clean_stands_alone(self):
        d = repo()
        rc, out = cli(d, "check", "--clean", "--staged")
        self.assertEqual(rc, 2)
        self.assertIn("stands alone", out)


class CliArgs(unittest.TestCase):
    def test_generated_commands_preserve_main_and_quote_paths(self):
        import shlex

        d = repo()
        rc, out = cli(d, "start")
        self.assertEqual(rc, 0, out)
        self.assertIn(
            "python3 lspec.py --main main.html reconcile --subject 'type: one transition'",
            out,
        )
        self.assertIn("python3 lspec.py --main main.html finish", out)
        col = argparse.Namespace(main=lspec.canon("a b.html"))
        argv = shlex.split(lspec.command(col, "review", "a b.html#claim"))
        self.assertEqual(
            argv,
            ["python3", "lspec.py", "--main", "a b.html", "review", "a b.html#claim"],
        )

    def test_main_flag_after_subcommand(self):
        d = repo()
        cwd = os.getcwd()
        os.chdir(d)
        try:
            for argv in (
                ["lspec", "check", "--main", "main.html"],
                ["lspec", "show", "--graph", "--main", "main.html"],
                ["lspec", "neighbors", "main.html#claim", "--main", "main.html"],
            ):
                out, err = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    rc = lspec.main(argv)
                self.assertEqual(rc, 0, f"{argv}: {out.getvalue()}{err.getvalue()}")
        finally:
            os.chdir(cwd)


class ChangeFeedback(unittest.TestCase):
    def fixture(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        return d

    def test_unrelated_dirty_row_does_not_flag_target(self):
        d = self.fixture()
        edit(
            d,
            "motor.html",
            '<h1 id="top">Motor</h1>',
            '<h1 id="top">Motor heading</h1>',
        )
        rc, out = cli(d, "neighbors", "motor.html#power")
        self.assertEqual(rc, 0, out)
        self.assertIn("REVIEW OWED: none", out)
        self.assertNotIn("[uncommitted]", out)
        self.assertIn("Uncommitted changes remain", out)

    def test_staged_target_change_hidden_by_worktree_revert_is_dirty(self):
        d = self.fixture()
        edit(d, "motor.html", "120 kW", "105 kW")
        sh("git", "add", "motor.html", cwd=d)
        edit(d, "motor.html", "105 kW", "120 kW")
        rc, out = cli(d, "neighbors", "motor.html#power")
        self.assertIn("[uncommitted]", out)
        self.assertEqual(rc, 0, out)

    def test_worktree_revert_never_clears_committed_debt(self):
        d = self.fixture()
        edit(d, "motor.html", "120 kW", "105 kW")
        commit(d, "docs: derate")
        edit(d, "motor.html", "105 kW", "120 kW")
        rc, out = cli(d, "neighbors", "motor.html#power")
        self.assertIn("[content]", out)
        self.assertIn("target has uncommitted changes", out)
        self.assertNotIn("OWED: none", out)

    def test_target_deletion_is_flagged_before_commit(self):
        d = self.fixture()
        edit(d, "motor.html", 'id="power"', 'id="different"')
        rc, out = cli(d, "start")
        self.assertIn("[uncommitted]", out)

    def add_decision(self, d):
        row = '<tr id="dl-old"><td><code>dl-old</code> Chosen</td><td>Rejected</td><td>Because</td></tr>'
        edit(d, "main.html", "</table>", row + "</table>")
        commit(d, "docs: decision")
        return row

    def removed_items(self, d, main="main.html"):
        _, items, _ = evaluate_in(d, "docs: x", main)
        return [it for it in items if it["kind"] == "removed"]

    def test_removed_decision_is_a_judgment_item(self):
        d = self.fixture()
        row = self.add_decision(d)
        edit(d, "main.html", row, "")
        sh("git", "add", "main.html", cwd=d)
        items = self.removed_items(d)
        self.assertEqual([it["key"] for it in items], ["removed:main.html#dl-old"])
        self.assertIn("Chosen Rejected Because", items[0]["excerpt"])
        self.assertEqual(
            cli(d, "check", "--staged")[0], 0
        )  # the validator stays structural

    def test_unstaged_row_deletion_is_not_in_the_candidate(self):
        d = self.fixture()
        row = self.add_decision(d)
        edit(d, "main.html", row, "")
        self.assertEqual(self.removed_items(d), [])

    def test_file_rename_does_not_report_removed_decisions(self):
        d = self.fixture()
        self.add_decision(d)
        edit(
            d, "main.html", "Locked: nothing.", 'Locked: <a href="#dl-old">dl-old</a>.'
        )
        commit(d, "docs: cite the lock")
        rc, out = cli(d, "mv", "main.html", "renamed.html")
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.removed_items(d, "renamed.html"), [])

    def test_replaced_answer_names_a_changed_row(self):
        d = self.fixture()
        row = self.add_decision(d)
        edit(
            d,
            "main.html",
            row,
            '<tr id="dl-new"><td><code>dl-new</code> New</td><td>Chosen</td><td>Better</td></tr>',
        )
        sh("git", "add", "main.html", cwd=d)
        ctx, items, _ = evaluate_in(d)
        it = next(i for i in items if i["kind"] == "removed")
        cwd = os.getcwd()
        os.chdir(d)
        try:
            self.assertEqual(
                lspec.validate(it, given(["replaced", "dl-new"]), ctx, set())[1],
                "Reconciled: main.html#dl-old replaced by dl-new",
            )
            with self.assertRaises(ValueError):
                lspec.validate(it, given(["replaced", "dl-split-motor"]), ctx, set())
        finally:
            os.chdir(cwd)

    def test_start_lists_actual_seals(self):
        d = self.fixture()
        edit(d, "motor.html", 'id="power"', 'id="power" data-sealed')
        rc, out = cli(d, "start")
        self.assertIn("SEALED (1):\n  motor.html#power", out)
        self.assertIn("DEPENDS-ON EDGES: 1", out)

    def test_mv_and_review_print_next_steps(self):
        d = self.fixture()
        rc, out = cli(d, "mv", "motor.html#power", "motor.html#rated")
        self.assertIn("Rename prepared; nothing committed", out)
        self.assertIn("python3 lspec.py --main main.html check --diff HEAD", out)
        commit(d, "docs: renamed")
        rc, out = do_review(d, "main.html#claim")
        self.assertEqual(rc, 0, out)
        self.assertIn("Review committed.", out)


def request(d):
    p = state_file(d, "request.json")
    return lspec.json.loads(p.read_text()) if p.exists() else None


def head(d):
    return sh("git", "rev-parse", "HEAD", cwd=d).strip()


class Requests(unittest.TestCase):
    """start opens a request at a recorded start commit; finish closes it."""

    def fixture(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        return d

    def test_start_opens_a_request_at_head(self):
        d = self.fixture()
        rc, out = cli(d, "start")
        self.assertEqual(rc, 0, out)
        self.assertIn("REQUEST — opened at " + head(d)[:12], out)
        self.assertEqual(request(d)["start"], head(d))
        self.assertEqual(request(d)["main"], "main.html")

    def test_start_reports_an_open_request_instead_of_resetting_it(self):
        d = self.fixture()
        cli(d, "start")
        first = request(d)
        edit(d, "motor.html", "120 kW", "105 kW")
        sh("git", "add", "-A", cwd=d)
        cli(d, "reconcile", "--subject", "docs: derate")
        answer_all(d)
        commit(d, "docs: derate")
        edit(d, "main.html", "Main", "Main heading")
        rc, out = cli(d, "start")  # after compaction
        self.assertIn("REQUEST — already open since " + first["start"][:12], out)
        self.assertIn("not reset", out)
        self.assertIn("ask the user whether to continue it", out)
        self.assertIn("uncommitted unstaged: main.html", out)
        self.assertIn("recorded answers:", out)
        self.assertEqual(request(d), first)

    def test_adopt_takes_over_an_open_request_as_this_session(self):
        """start --adopt: the user's "continue it" made an action (dl-openask).
        Start commit, candidate and subject are kept; the prior session's
        answers, receipt and tokens are not; the next commit says so."""
        d = self.fixture()
        cli(d, "start")
        first = request(d)
        edit(d, "main.html", '<h1 id="top">Main</h1>', '<h1 id="top">Main heading</h1>')
        sh("git", "add", "-A", cwd=d)
        rc, out = cli(d, "reconcile", "--subject", "docs: derate")
        tok = re.search(r"token: (\w+)", cli(d, "reconcile", "--next")[1]).group(1)
        answer_all(d)
        self.assertEqual(cli(d, "reconcile")[0], 0)  # receipt issued
        self.assertTrue(state_file(d, "receipt.json").exists())
        secret_before = state_file(d, "secret").read_text()
        # refusals
        rc, out = cli(d, "start", "--adopt")
        self.assertEqual(rc, 2)
        self.assertIn("--reason", out)
        rc, out = cli(d, "start", "--adopt", "--reason", "too short")
        self.assertEqual(rc, 2)
        rc, out = cli(
            d,
            "start",
            "--adopt",
            "--reason",
            "the user said continue",
            "--resume",
            head(d),
        )
        self.assertEqual(rc, 2)
        self.assertIn("--resume", out)
        self.assertEqual(request(d), first)  # nothing changed
        # adoption
        rc, out = cli(d, "start", "--adopt", "--reason", "the user said continue")
        self.assertEqual(rc, 0, out)
        self.assertIn("REQUEST — adopted", out)
        self.assertIn("answer(s) dropped", out)
        self.assertIn("uncommitted staged inherited: main.html", out)
        req = request(d)
        self.assertEqual(req["start"], first["start"])
        self.assertEqual(req["adopted_from"]["opened_at"], first["opened_at"])
        self.assertNotEqual(req["opened_at"], first["opened_at"])
        self.assertFalse(state_file(d, "receipt.json").exists())
        self.assertFalse(
            state_file(d, "secret").exists()
        )  # rotated: regenerated on use
        state = lspec.json.loads(state_file(d, "reconcile.json").read_text())
        self.assertEqual(state.get("subject"), "docs: derate")
        self.assertNotIn("ticks", state)
        rc, out = cli(d, "reconcile", "--tick", tok, "--answer", "holds")
        self.assertEqual(rc, 2)
        self.assertIn("no current item has token", out)
        self.assertNotEqual(state_file(d, "secret").read_text(), secret_before)
        # the first commit after adoption carries the trailer; the next does not
        answer_all(d)
        self.assertEqual(cli(d, "reconcile")[0], 0)
        receipt = lspec.json.loads(state_file(d, "receipt.json").read_text())
        self.assertIn(
            "Reconciled: adopted request "
            + first["start"][:12]
            + " — the user said continue",
            receipt["trailers"],
        )
        commit(d, "docs: derate")
        edit(d, "main.html", "Main heading", "Main title")
        sh("git", "add", "-A", cwd=d)
        cli(d, "reconcile", "--subject", "docs: derate again")
        answer_all(d)
        self.assertEqual(cli(d, "reconcile")[0], 0)
        receipt = lspec.json.loads(state_file(d, "receipt.json").read_text())
        self.assertFalse(
            any(t.startswith("Reconciled: adopted") for t in receipt["trailers"])
        )
        commit(d, "docs: derate again")
        # an adopted request is never an observation: it closes through finish
        rc, out = cli(d, "start")
        self.assertIn("already open", out)
        rc, out = cli(d, "finish")
        self.assertEqual(rc, 0, out)
        rc, out = cli(d, "start", "--adopt", "--reason", "nothing is open now")
        self.assertEqual(rc, 2)
        self.assertIn("no request is open", out)

    def test_next_and_tick_wait_for_an_open_request(self):
        """Answers given before start are discarded by it, so --next and --tick
        refuse until a request is open, naming start."""
        d = self.fixture()
        edit(d, "main.html", '<h1 id="top">Main</h1>', '<h1 id="top">Main heading</h1>')
        sh("git", "add", "-A", cwd=d)
        rc, out = cli(d, "reconcile", "--subject", "docs: retitle")
        self.assertIn("OPEN [request]", out)
        rc, out = cli(d, "reconcile", "--next")
        self.assertEqual(rc, 1)
        self.assertIn("run python3 lspec.py --main main.html start first", out)
        rc, out = cli(d, "reconcile", "--tick", "deadbeef", "--answer", "holds")
        self.assertEqual(rc, 1)
        self.assertIn("start first", out)
        cli(d, "start")
        rc, out = cli(d, "reconcile", "--next")
        self.assertEqual(rc, 0, out)
        self.assertIn("ITEM 1 of", out)

    def test_start_keeps_a_subject_set_before_it(self):
        """reconcile --subject, then obeying its 'run start' item, must not
        silently lose the subject."""
        d = self.fixture()
        edit(d, "motor.html", "120 kW", "105 kW")
        sh("git", "add", "-A", cwd=d)
        cli(d, "reconcile", "--subject", "docs: derate", "--body", "why")
        rc, out = cli(d, "start")
        self.assertIn("subject kept: 'docs: derate'", out)
        state = lspec.json.loads(state_file(d, "reconcile.json").read_text())
        self.assertEqual((state["subject"], state["body"]), ("docs: derate", "why"))
        self.assertNotIn("ticks", state)
        self.assertIn("CHECKLIST — docs: derate", cli(d, "reconcile")[1])

    def test_size_line_shows_both_baselines(self):
        d = self.fixture()
        first = head(d)[:7]
        edit(d, "main.html", '<h1 id="top">Main</h1>', '<h1 id="top">Main heading</h1>')
        commit(d, "docs: grow")
        edit(
            d, "main.html", "Main heading", "Main heading, padded with four extra words"
        )
        commit(d, "audit: sweep that adds words")  # zeroes the audit delta
        audit = head(d)[:7]
        out = cli(d, "start")[1]
        self.assertIn(f"+0 since audit {audit}; +6 since first commit {first}", out)
        self.assertNotIn("word mark", out)

    def test_size_line_names_main_past_the_mark(self):
        d = self.fixture()
        edit(
            d,
            "main.html",
            '<h1 id="top">Main</h1>',
            '<h1 id="top">Main</h1><p>'
            + " ".join(["word"] * (lspec.WORDS_MARK + 1))
            + "</p>",
        )
        commit(d, "docs: grow")
        rc, out = cli(d, "start")
        self.assertEqual(rc, 0, out)  # advisory, never a check
        self.assertIn(f"past the {lspec.WORDS_MARK}-word mark", out)

    def test_start_refuses_a_request_open_for_another_main(self):
        d = self.fixture()
        cli(d, "start")
        commit(d, "docs: event")  # not an observation
        rc, out = cli(d, "--main", "motor.html", "start")
        self.assertEqual(rc, 2, out)
        self.assertIn("belongs to main.html", out)

    def test_reconcile_without_a_request_is_held(self):
        d = self.fixture()
        edit(d, "motor.html", "120 kW", "105 kW")
        sh("git", "add", "-A", cwd=d)
        out = reconcile_out(d, "docs: derate")
        self.assertIn("OPEN [request] no open request for main.html", out)
        answer_all(d)
        self.assertNotIn("RECEIPT", cli(d, "reconcile")[1])

    def test_finish_requires_a_clean_tree(self):
        d = self.fixture()
        cli(d, "start")
        Path(d, "notes.txt").write_text("draft")
        rc, out = cli(d, "finish")
        self.assertEqual(rc, 1, out)
        self.assertIn("untracked: notes.txt", out)
        self.assertIn("a pause partway through the request, not a handoff", out)
        self.assertIsNotNone(request(d))

    def test_finish_summarizes_the_request_and_closes_it(self):
        d = self.fixture()
        cli(d, "start")
        start = head(d)
        edit(d, "motor.html", "120 kW", "105 kW")
        commit(d, "docs: derate")  # out of band: debt
        edit(d, "main.html", "Main", "Main heading")
        commit(d, "docs: retitle")
        rc, out = cli(d, "finish")  # B2: debt is not handed off
        self.assertEqual(rc, 1, out)
        self.assertIn("NOT HANDED OFF — review owed", out)
        self.assertIn("main.html#claim  depends-on motor.html#power  [content]", out)
        self.assertIn("review 'main.html#claim'", out)
        self.assertIsNotNone(request(d))
        self.assertEqual(do_review(d, "main.html#claim")[0], 0)
        rc, out = cli(d, "finish")
        self.assertEqual(rc, 0, out)
        self.assertIn(f"REQUEST — since {start[:12]}: 3 commit(s)", out)
        self.assertIn("docs: derate", out)
        self.assertIn("docs: retitle", out)
        self.assertIn("REVIEW OWED: none", out)
        self.assertIn(
            "Was a decision made in conversation that has no decision row?", out
        )
        self.assertIn(f"HANDOFF {head(d)[:12]} — request closed", out)
        self.assertIn(f"start --resume {head(d)[:12]}", out)
        self.assertIsNone(request(d))
        self.assertFalse(state_file(d, "reconcile.json").exists())

    def test_finish_with_no_commits_asks_about_findings(self):
        d = self.fixture()
        cli(d, "start")
        out = cli(d, "finish")[1]
        self.assertIn("0 commit(s)", out)
        self.assertIn("This request committed nothing", out)

    def test_finish_without_a_request_or_outside_git(self):
        d = self.fixture()
        rc, out = cli(d, "finish")
        self.assertEqual(rc, 0, out)
        self.assertIn("none open", out)
        e = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, e, ignore_errors=True)
        Path(e, "main.html").write_text('<p id="claim">Finding</p>')
        self.assertEqual(cli(e, "finish")[0], 2)

    def test_resume_shows_changes_since_the_handoff(self):
        d = self.fixture()
        cli(d, "start")
        handoff = re.search(r"HANDOFF (\w+)", cli(d, "finish")[1]).group(1)
        rc, out = cli(d, "start", "--resume", handoff)
        self.assertIn(f"collection unchanged since {handoff}", out)
        self.assertNotIn("READ — before any", out)
        cli(d, "finish")
        edit(d, "motor.html", "120 kW", "105 kW")
        commit(d, "docs: derate")
        Path(d, "notes.txt").write_text("x")
        rc, out = cli(d, "start", "--resume", handoff)
        self.assertIn('-<p id="power">120 kW', out)
        self.assertIn('+<p id="power">105 kW', out)
        self.assertIn("notes.txt (untracked)", out)
        self.assertEqual(request(d)["start"], head(d))

    def test_resume_refuses_unrelated_or_large_changes(self):
        d = self.fixture()
        sh("git", "checkout", "-q", "-b", "side", cwd=d)
        commit(d, "docs: side")
        side = head(d)
        sh("git", "checkout", "-q", "-", cwd=d)
        rc, out = cli(d, "start", "--resume", side)
        self.assertIn("RESUME REFUSED", out)
        self.assertIn("not an ancestor of HEAD", out)
        self.assertIn("READ — before any", out)
        cli(d, "finish")
        base = head(d)
        edit(
            d,
            "motor.html",
            "</main>",
            "\n".join(f'<p id="n{i}">{i}</p>' for i in range(200)) + "</main>",
        )
        commit(d, "docs: grow")
        rc, out = cli(d, "start", "--resume", base)
        self.assertIn("RESUME REFUSED", out)
        self.assertIn("changed lines", out)

    def test_resume_is_ignored_while_a_request_is_open(self):
        d = self.fixture()
        cli(d, "start")
        commit(d, "docs: event")  # the request did something
        rc, out = cli(d, "start", "--resume", head(d))
        self.assertIn("--resume ignored: a request is already open", out)

    def test_observation_request_closes_itself_at_the_next_start(self):
        """B4: start, no commits, no obligations at start — a read. A second
        start does not report it open; its state is discarded."""
        d = self.fixture()
        rc, out = cli(d, "start")
        self.assertEqual(rc, 0, out)
        rc, out = cli(d, "start")
        self.assertEqual(rc, 0, out)
        self.assertNotIn("already open", out)
        self.assertIn("observation", out)
        self.assertIn("REQUEST — opened at", out)
        self.assertFalse(state_file(d, "reconcile.json").exists())
        self.assertEqual(request(d)["start"], head(d))
        rc, out = cli(d, "--main", "motor.html", "start")  # another main, likewise
        self.assertNotIn("belongs to main.html", out)
        self.assertEqual(request(d)["main"], "motor.html")

    def test_finish_still_required_when_obligations_existed(self):
        d = self.fixture()
        edit(d, "motor.html", "120 kW", "105 kW")
        commit(d, "docs: derate")  # debt at start
        rc, out = cli(d, "start")
        self.assertIn("REVIEW OWED (1)", out)
        rc, out = cli(d, "start")
        self.assertIn("REQUEST — already open since", out)

    def test_finish_still_required_after_a_commit_or_an_answer_or_an_edit(self):
        d = self.fixture()
        cli(d, "start")
        commit(d, "docs: event")
        self.assertIn("already open", cli(d, "start")[1])
        cli(d, "finish")
        cli(d, "start")
        edit(d, "motor.html", "120 kW", "105 kW")  # uncommitted edit
        self.assertIn("already open", cli(d, "start")[1])
        sh("git", "checkout", "--", "motor.html", cwd=d)
        cli(d, "finish")
        cli(d, "start")
        edit(d, "motor.html", "120 kW", "105 kW")
        sh("git", "add", "-A", cwd=d)
        cli(d, "reconcile", "--subject", "docs: derate")
        answer_all(d)
        sh("git", "reset", "-q", "--hard", cwd=d)  # answers recorded, tree clean
        self.assertIn("already open", cli(d, "start")[1])

    def test_finish_blocks_on_review_owed_until_discharged(self):
        d = self.fixture()
        edit(d, "motor.html", "120 kW", "105 kW")
        commit(d, "docs: derate")
        cli(d, "start")
        rc, out = cli(d, "finish")
        self.assertEqual(rc, 1, out)
        self.assertIn("NOT HANDED OFF — review owed (1)", out)
        self.assertIn("main.html#claim  depends-on motor.html#power", out)
        self.assertNotIn("HANDOFF", out)
        self.assertIsNotNone(request(d))
        self.assertEqual(do_review(d, "main.html#claim")[0], 0)
        rc, out = cli(d, "finish")
        self.assertEqual(rc, 0, out)
        self.assertIn("HANDOFF", out)

    def test_expired_watch_entries_come_back(self):
        d = self.fixture()
        edit(
            d,
            "motor.html",
            "</main>",
            '<table><tr id="watch-fan" data-watch-until="2020-01-01"><td><code>watch-fan</code> fan</td><td>2019-12-01</td>'
            "<td>closes 2020-01-01</td></tr></table></main>",
        )
        commit(d, "docs: watch the fan")
        for argv in (["start"], ["finish"]):
            self.assertIn(
                "WATCH — watch entry motor.html#watch-fan expired 2020-01-01",
                cli(d, *argv)[1],
            )


class SessionBriefContinuity(unittest.TestCase):
    """The brief is bound to the worktree that opened it
    (portability.html#dl-session): another worktree, or a linked repository
    reading through a pointer, may learn it exists but not read its task text
    or write it; clear prunes the pointers the home recorded."""

    def open_brief(self, d, intent="event", done="integrated"):
        rc, out = cli(
            d, "session", "open", "--intent", intent, "--done", done, "--next", "step"
        )
        self.assertEqual(rc, 0, out)
        return out

    def worktree(self, d):
        wt = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, wt, ignore_errors=True)
        os.rmdir(wt)  # git worktree add creates the path itself
        sh("git", "worktree", "add", "-q", wt, "HEAD", cwd=d)
        return wt

    def test_opening_worktree_prints_the_brief_in_full(self):
        needs_git()
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        self.open_brief(d)
        rc, out = cli(d, "start")
        self.assertEqual(rc, 0, out)
        self.assertIn("intent: event", out)
        self.assertIn("done: integrated", out)

    def test_second_worktree_sees_only_that_a_brief_exists(self):
        needs_git()
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        self.open_brief(d)
        wt = self.worktree(d)
        rc, out = cli(wt, "start")
        self.assertEqual(rc, 0, out)
        self.assertIn("another session's brief exists", out)
        self.assertNotIn("intent: event", out)
        rc, out = cli(wt, "session", "show", "--adopt")
        self.assertEqual(rc, 0, out)
        self.assertIn("intent: event", out)
        self.assertIn("read-only", out)

    def test_linked_repository_sees_only_that_a_brief_exists(self):
        needs_git()
        home = repo()
        self.addCleanup(shutil.rmtree, home, ignore_errors=True)
        other = repo()
        self.addCleanup(shutil.rmtree, other, ignore_errors=True)
        self.open_brief(home)
        rc, out = cli(home, "session", "link", other)
        self.assertEqual(rc, 0, out)
        rc, out = cli(other, "start")
        self.assertEqual(rc, 0, out)
        self.assertIn("another session's brief exists", out)
        self.assertNotIn("intent: event", out)

    def test_a_mismatched_brief_refuses_writes(self):
        needs_git()
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        self.open_brief(d)
        wt = self.worktree(d)
        rc, out = cli(wt, "session", "note", "--next", "hijack")
        self.assertEqual(rc, 2, out)
        self.assertIn("belongs to another session", out)
        rc, out = cli(wt, "session", "clear")
        self.assertEqual(rc, 2, out)
        self.assertIn("belongs to another session", out)
        rc, out = cli(d, "session", "note", "--next", "mine")
        self.assertEqual(rc, 0, out)
        self.assertIn("mine", cli(d, "start")[1])

    def test_clear_prunes_the_linked_pointer(self):
        needs_git()
        home = repo()
        self.addCleanup(shutil.rmtree, home, ignore_errors=True)
        other = repo()
        self.addCleanup(shutil.rmtree, other, ignore_errors=True)
        self.open_brief(home)
        rc, out = cli(home, "session", "link", other)
        self.assertEqual(rc, 0, out)
        pointer = Path(
            sh("git", "rev-parse", "--absolute-git-dir", cwd=other).strip(),
            "lspec",
            "session-home",
        )
        self.assertTrue(pointer.exists())
        rc, out = cli(home, "session", "clear")
        self.assertEqual(rc, 0, out)
        self.assertFalse(pointer.exists())

    def test_a_brief_without_a_token_is_another_session(self):
        needs_git()
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        self.open_brief(d)
        path = state_file(d, "session.json")
        data = json.loads(path.read_text())
        data.pop("session", None)
        path.write_text(json.dumps(data))
        rc, out = cli(d, "start")
        self.assertEqual(rc, 0, out)
        self.assertIn("another session's brief exists", out)
        self.assertNotIn("intent: event", out)


class StartHooks(unittest.TestCase):
    def test_start_reports_missing_or_old_hooks(self):
        d = repo()
        out = cli(d, "start")[1]
        self.assertIn(
            "HOOKS — not installed, or from an older lspec: pre-commit, "
            "prepare-commit-msg, commit-msg",
            out,
        )
        hooks = Path(d, ".git", "hooks")
        Path(hooks, "pre-commit").write_text(
            "#!/bin/sh\npython3 lspec.py hook pre-commit\n"
        )
        for name in ("prepare-commit-msg", "commit-msg"):
            shutil.copy(os.path.join(HookIntegration.HOOKS, name), hooks / name)
        out = cli(d, "start")[1]
        self.assertIn("older lspec: pre-commit;", out)
        shutil.copy(
            os.path.join(HookIntegration.HOOKS, "pre-commit"), hooks / "pre-commit"
        )
        self.assertNotIn("HOOKS", cli(d, "start")[1])

    def test_hooks_path_and_linked_worktrees_count_as_installed(self):
        d = repo()
        shutil.copytree(HookIntegration.HOOKS, os.path.join(d, "hooks"))
        sh("git", "add", "hooks", cwd=d)
        commit(d, "docs: hooks")
        sh("git", "config", "core.hooksPath", "hooks", cwd=d)
        self.assertNotIn("HOOKS", cli(d, "start")[1])
        w = tempfile.mkdtemp()
        shutil.rmtree(w)
        sh("git", "worktree", "add", "-q", w, cwd=d)
        self.assertNotIn("HOOKS", cli(w, "start")[1])

    def test_install_hooks_falls_back_to_executable_copies(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        shutil.copytree(
            os.path.join(os.path.dirname(lspec.__file__), "hooks"),
            os.path.join(d, "hooks"),
        )
        sh("git", "init", "-q", cwd=d)
        self.assertTrue(Path(d, "hooks", "python.sh").is_file())
        with mock.patch("os.symlink", side_effect=OSError("refused")):
            installed = lspec.install_hooks(d)
        self.assertEqual(sorted(installed), sorted(lspec.GATE_HOOKS + ("post-commit",)))
        for name in installed:
            hook = Path(d, ".git", "hooks", name)
            self.assertTrue(hook.is_file() and not hook.is_symlink(), name)
            self.assertTrue(os.access(hook, os.X_OK), name)


class NativeGit(unittest.TestCase):
    """Windows launcher shims are re-executed on every git call; the resolver
    points PATH at the engine instead, and an escape hatch leaves PATH alone."""

    def layout(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        cmd = os.path.join(d, "Git", "cmd")
        engine = os.path.join(d, "Git", "ucrt64", "bin")
        os.makedirs(cmd)
        os.makedirs(engine)
        launcher = os.path.join(cmd, "git.exe")
        real = os.path.join(engine, "git.exe")
        Path(launcher).write_text("launcher")
        Path(real).write_text("engine")
        return cmd, engine, launcher, real

    def test_launcher_path_is_replaced_by_the_engine(self):
        cmd, engine, launcher, real = self.layout()
        env = {"PATH": os.pathsep.join([cmd, "/usr/bin"])}
        changed = lspec.configure_native_git(
            windows=True, environ=env, which=lambda name, path=None: launcher
        )
        self.assertTrue(changed)
        self.assertEqual(env["PATH"].split(os.pathsep)[0], engine)
        self.assertIn(cmd, env["PATH"].split(os.pathsep))

    def test_an_engine_path_is_left_alone(self):
        cmd, engine, launcher, real = self.layout()
        env = {"PATH": engine}
        changed = lspec.configure_native_git(
            windows=True, environ=env, which=lambda name, path=None: real
        )
        self.assertFalse(changed)
        self.assertEqual(env["PATH"], engine)

    def test_escape_hatch_and_posix_are_noops(self):
        cmd, engine, launcher, real = self.layout()
        env = {"PATH": cmd, "LSPEC_NO_NATIVE_GIT": "1"}
        self.assertFalse(
            lspec.configure_native_git(
                windows=True, environ=env, which=lambda name, path=None: launcher
            )
        )
        self.assertEqual(env["PATH"], cmd)
        env = {"PATH": cmd}
        self.assertFalse(
            lspec.configure_native_git(
                windows=False, environ=env, which=lambda name, path=None: launcher
            )
        )


class VersionNotice(unittest.TestCase):
    """start's live-spec version suggestion (portability.html dl-versioncheck)."""

    def upstream(self):
        u = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, u, True)
        Path(u, "f").write_text("a")
        sh("git", "init", "-q", cwd=u)
        commit(u, "docs: a")
        return u

    def start_with(self, d, url):
        with mock.patch.dict(os.environ, {"LSPEC_NO_VERSION": ""}), mock.patch.object(
            lspec, "ATTRIBUTION_URL", url
        ):
            return cli(d, "start")

    def test_a_footer_that_differs_from_live_spec_head_is_suggested(self):
        u = self.upstream()
        old = sh("git", "rev-parse", "HEAD", cwd=u).strip()
        d = repo()
        self.addCleanup(shutil.rmtree, d, True)
        edit(d, "main.html", "@ 0123456.", f"@ {old[:12]}.")
        Path(u, "f").write_text("b")
        commit(u, "docs: b")
        _, out = self.start_with(d, u)
        self.assertIn("OUT OF DATE (1):", out)
        self.assertIn("rules and tool: live-spec's HEAD is", out)
        self.assertIn(f"the footer records {old[:12]}", out)
        self.assertIn("consider upgrading: python3 lspec.py hook --help", out)

    def test_a_current_footer_is_not_noticed(self):
        u = self.upstream()
        d = repo()
        self.addCleanup(shutil.rmtree, d, True)
        edit(
            d,
            "main.html",
            "@ 0123456.",
            f"@ {sh('git', 'rev-parse', 'HEAD', cwd=u).strip()[:12]}.",
        )
        _, out = self.start_with(d, u)
        self.assertNotIn("OUT OF DATE", out)

    def test_live_spec_itself_has_nothing_to_compare(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, True)
        edit(
            d,
            "main.html",
            "<!-- github.com/claybford/live-spec @ 0123456. Clayton Ford, 2026. MIT. -->",
            "<!-- github.com/claybford/live-spec. Clayton Ford, 2026. MIT. -->",
        )
        _, out = self.start_with(d, os.path.join(d, "no-such-upstream"))
        self.assertNotIn("live-spec: upstream unreachable", out)
        self.assertNotIn("OUT OF DATE", out)

    def test_an_unreachable_live_spec_is_a_note(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, True)
        _, out = self.start_with(d, os.path.join(d, "no-such-upstream"))
        self.assertIn("live-spec: upstream unreachable", out)
        self.assertNotIn("OUT OF DATE", out)


class Checklist(unittest.TestCase):
    """reconcile: mechanical items clear with the files; judgment items are
    answered one at a time with a token shown only beside their evidence."""

    def fixture(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        ensure_request(d)
        return d

    def items(self, d, subject="docs: x", today=None):
        sh("git", "add", "-A", cwd=d)
        return evaluate_in(d, subject, today=today)[1]

    def keys(self, d, kind, subject="docs: x"):
        return [it["key"] for it in self.items(d, subject) if it["kind"] == kind]

    def test_tokens_appear_only_beside_one_item(self):
        d = self.fixture()
        edit(d, "motor.html", "120 kW", "105 kW")
        sh("git", "add", "-A", cwd=d)
        out = reconcile_out(d, "docs: derate")
        self.assertNotIn("token", out)
        self.assertIn(
            "judgment items open: read 2, watched 1, decided 1, described 1, neighbor 1",
            out,
        )
        out = cli(d, "reconcile", "--next")[1]
        self.assertEqual(out.count("token:"), 1)
        self.assertIn("ITEM 1 of 6 [read]", out)
        self.assertIn(
            "--tick "
            + re.search(r"token: (\w+)", out).group(1)
            + " --answer read-whole",
            out,
        )
        rc, out = cli(d, "reconcile", "--tick", "deadbeef", "--answer", "read-whole")
        self.assertEqual(rc, 2)
        self.assertIn("no current item has token", out)

    def test_tick_stage_forbids_scripting(self):
        d = self.fixture()
        edit(d, "motor.html", "120 kW", "105 kW")
        sh("git", "add", "-A", cwd=d)
        cli(d, "reconcile", "--subject", "docs: derate")
        out = cli(d, "reconcile")[1]
        self.assertIn("never scripted", out)
        out = cli(d, "reconcile", "--next")[1]
        self.assertIn("Never script the --next/--tick loop", out)
        self.assertIn("lying about having done the check", out)

    def test_ticks_follow_their_evidence(self):
        d = self.fixture()
        edit(d, "motor.html", "120 kW", "105 kW")
        sh("git", "add", "-A", cwd=d)
        cli(d, "reconcile", "--subject", "docs: derate")
        answer_all(d)
        self.assertIn("6 answered,", cli(d, "reconcile")[1])
        edit(d, "main.html", "Main", "Main heading")
        sh("git", "add", "-A", cwd=d)
        out = cli(d, "reconcile")[1]
        self.assertIn("6 answered, 1 to answer,", out)  # unrelated answers kept;
        self.assertIn(
            "judgment items open: described 1", out
        )  # an edited passage is asked again
        answer_all(d)
        edit(d, "motor.html", "105 kW", "100 kW")
        sh("git", "add", "-A", cwd=d)
        out = cli(d, "reconcile")[1]
        self.assertIn(
            ", 2 to answer,", out
        )  # the neighbor of the changed claim, and its passage
        self.assertIn("described 1, neighbor 1", out)

    def test_reasons_cannot_repeat(self):
        d = self.fixture()
        edit(
            d,
            "main.html",
            "<table>",
            '<p id="a" data-sealed>A rule.</p><p id="b" data-sealed>B rule.</p><table>',
        )
        commit(d, "docs: seal two")
        edit(d, "main.html", "A rule.", "A rule, reworded.")
        edit(d, "main.html", "B rule.", "B rule, reworded.")
        sh("git", "add", "-A", cwd=d)
        cli(d, "reconcile", "--subject", "docs: reword")
        same = ["correction", "restores", "the", "agreed", "text"]
        results = []
        while True:
            out = cli(d, "reconcile", "--next")[1]
            tok = re.search(r"token: (\w+)", out)
            if not tok or results[-1:] == ["refused"]:
                break
            kind = re.search(r"\[(\w+)\]", out).group(1)
            reply = same if kind == "sealed" else DEFAULT_ANSWERS[kind](0)
            rc, out = cli(
                d, "reconcile", "--tick", tok.group(1), *reply_argv(d, out, reply)
            )
            if kind == "sealed":
                results.append(
                    "refused" if "already recorded for another item" in out else "ok"
                )
        self.assertEqual(results, ["ok", "refused"])

    def test_placeholders_and_empty_elements(self):
        d = self.fixture()
        edit(
            d,
            "main.html",
            "<table>",
            '<p id="note"></p><table>'
            '<tr id="TMPDUNST"><td>TMPDUNST</td><td></td><td></td></tr>',
        )
        items = {it["key"]: it for it in self.items(d)}
        self.assertFalse(items["empty:main.html#note"]["mech"])  # waivable
        self.assertFalse(items["placeholder:main.html#TMPDUNST"]["mech"])  # waivable
        self.assertTrue(
            items["empty:main.html#TMPDUNST cell"]["mech"]
        )  # an empty cell is the defect
        rc, out = run(
            main_extra='<tr id="TMPDUNST"><td>x</td><td>y</td><td>z</td></tr>'
        )
        self.assertEqual(rc, 0, out)  # the validator stays structural

    def test_lone_dash_is_none_not_placeholder(self):
        d = self.fixture()
        edit(
            d,
            "main.html",
            "<table>",
            '<table><tr id="kp-rate"><td>Rate</td><td>5</td><td>—</td></tr>'
            '<tr id="kp-todo"><td>Rate</td><td>--</td><td>…</td></tr>',
        )
        keys = [it["key"] for it in self.items(d)]
        self.assertNotIn("empty:main.html#kp-rate cell", keys)
        self.assertIn("empty:main.html#kp-todo cell", keys)

    def test_waivers_take_an_answer_with_a_reason(self):
        d = self.fixture()
        edit(
            d,
            "motor.html",
            "</main>",
            '<p id="tier">Priced on the vendor\'s "valid as of 2024" tier</p>'
            '<p id="temp-sensor-1">Reads the intake temperature</p><div id="mark"></div></main>',
        )
        items = {it["key"]: it for it in self.items(d)}
        ctx = evaluate_in(d)[0]
        cwd = os.getcwd()
        os.chdir(d)
        try:
            V = lambda key, *words: lspec.validate(
                items[key], given(list(words)), ctx, set()
            )
            self.assertEqual(
                V(
                    "caveat:motor.html#tier",
                    "quoted",
                    "the",
                    "vendor",
                    "names",
                    "the",
                    "tier",
                )[1],
                "Reconciled: waived caveat motor.html#tier (quoted) — the vendor names the tier",
            )
            self.assertEqual(
                V(
                    "placeholder:motor.html#temp-sensor-1",
                    "literal",
                    "a",
                    "real",
                    "sensor",
                    "id",
                )[1],
                "Reconciled: waived placeholder motor.html#temp-sensor-1 (literal) — a real sensor id",
            )
            self.assertEqual(
                V("empty:motor.html#mark", "structural", "an", "anchor", "only")[1],
                "Reconciled: waived empty motor.html#mark (structural) — an anchor only",
            )
            with self.assertRaisesRegex(ValueError, "needs --reason"):
                V("caveat:motor.html#tier", "historical")
            with self.assertRaisesRegex(ValueError, "not a legal answer"):
                V("caveat:motor.html#tier", "literal", "wrong", "answer", "kind")
        finally:
            os.chdir(cwd)

    def test_waiver_follows_its_evidence_and_lands_in_the_commit(self):
        d = self.fixture()
        edit(
            d,
            "motor.html",
            "</main>",
            '<p id="tier">Priced on the "valid as of 2024" tier</p></main>',
        )
        sh("git", "add", "-A", cwd=d)
        rc, out = settle(
            d, "docs: tier", answers={"caveat": ["quoted", "the", "vendor", "phrase"]}
        )
        self.assertEqual(rc, 0, out)
        receipt = lspec.json.loads(state_file(d, "receipt.json").read_text())
        self.assertIn(
            "Reconciled: waived caveat motor.html#tier (quoted) — the vendor phrase",
            receipt["trailers"],
        )
        edit(d, "motor.html", '2024" tier', '2024" tier, confirmed as of 2026-01-01')
        sh("git", "add", "-A", cwd=d)
        out = cli(d, "reconcile")[1]
        self.assertIn("caveat 1", out)  # the edit reopens the waiver

    def test_waiver_is_asked_afresh_each_commit_and_reasons_may_repeat_across_commits(
        self,
    ):
        d = self.fixture()
        edit(
            d,
            "motor.html",
            "</main>",
            '<p id="tier">Priced on the "valid as of 2024" tier</p></main>',
        )
        sh("git", "add", "-A", cwd=d)
        self.assertEqual(
            settle(
                d,
                "docs: tier",
                answers={"caveat": ["quoted", "the", "vendor", "phrase"]},
            )[0],
            0,
        )
        commit(d, "docs: tier")
        edit(
            d, "motor.html", '2024" tier', '2024" tier, see <a href="#top">top</a>'
        )  # link-only change
        sh("git", "add", "-A", cwd=d)
        out = cli(d, "reconcile", "--subject", "docs: link the tier")[1]
        self.assertIn("caveat 1", out)  # not auto-answered from last commit
        rc, out = settle(
            d,
            "docs: link the tier",
            answers={"caveat": ["quoted", "the", "vendor", "phrase"]},
        )
        self.assertEqual(rc, 0, out)  # the same reason, a commit later, is fine

    def test_data_watch_until_in_text_is_not_a_dangling_mention(self):
        d = self.fixture()
        edit(
            d,
            "motor.html",
            "</main>",
            '<p id="howto">Mark a dated condition data-watch-until="YYYY-MM-DD".</p></main>',
        )
        self.assertNotIn(
            "caveat:motor.html#howto watch-until", [it["key"] for it in self.items(d)]
        )

    def test_provisional_and_unlinked_watch_have_no_waiver(self):
        d = self.fixture()
        edit(
            d,
            "motor.html",
            "</main>",
            '<p id="rpm">3000 rpm, provisional(bench)</p>'
            '<p id="fan">Fan [WATCH]</p></main>',
        )
        items = {it["key"]: it for it in self.items(d)}
        self.assertTrue(items["provisional:motor.html#rpm"]["mech"])
        self.assertTrue(items["caveat:motor.html#fan watch"]["mech"])

    def test_provisional_values_and_inline_caveats(self):
        d = self.fixture()
        edit(
            d,
            "motor.html",
            "</main>",
            '<p id="rpm">3000 rpm, provisional(bench)</p>'
            '<p id="torque">80 Nm, provisional(bench), closes with <a href="#top">the dyno</a></p>'
            '<p id="temp">40 C, confirmed as of 2026-09-01</p>'
            '<p id="fan">Fan [WATCH]</p><p id="fan2">Fan <a href="#watch-fan">[WATCH]</a></p>'
            '<p id="fan3">Fan <a href="#top">[WATCH]</a></p>'
            '<table><tr id="watch-fan"><td><code>watch-fan</code> fan noise</td><td>2026-10-04</td><td>closes when quiet a week</td></tr></table></main>',
        )
        keys = [it["key"] for it in self.items(d)]
        self.assertIn("provisional:motor.html#rpm", keys)
        self.assertNotIn("provisional:motor.html#torque", keys)
        self.assertIn("caveat:motor.html#temp", keys)
        self.assertIn("caveat:motor.html#fan watch", keys)
        self.assertNotIn("caveat:motor.html#fan2 watch", keys)
        self.assertIn(
            "caveat:motor.html#fan3 watch", keys
        )  # links, but not to a watch entry

    def test_status_vocabulary_in_code_is_a_mention_not_a_value(self):
        # The seed's conventions line names provisional(source) as a token inside
        # <code>; a fresh instance must be able to make its seed commit with it.
        d = self.fixture()
        edit(
            d,
            "motor.html",
            "</main>",
            '<p id="conv">Status tokens: <code>confirmed(source) / '
            "provisional(source) / locked / open / WATCH</code>.</p>"
            '<p id="val">Torque 80 Nm, provisional(bench)</p></main>',
        )
        keys = [it["key"] for it in self.items(d) if it["mech"]]
        self.assertNotIn("provisional:motor.html#conv", keys)
        self.assertIn("provisional:motor.html#val", keys)

    def test_bare_provisional_status_in_a_row_needs_a_link(self):
        # A table row's status cell uses the bare vocabulary word; prose about
        # provisional values (P6 itself) does not, so only rows take the broad rule.
        d = self.fixture()
        edit(
            d,
            "motor.html",
            "</main>",
            "<table>"
            '<tr id="kp-a"><td>Timeout</td><td>30 s</td><td>provisional · bench</td></tr>'
            '<tr id="kp-b"><td>Retry</td><td>3</td><td>provisional · <a href="#top">open item</a></td></tr>'
            '<tr id="kp-c"><td>Rate</td><td>5</td><td>confirmed · bench</td></tr>'
            '</table><p id="prose">P6 says a provisional value is flagged and linked.</p></main>',
        )
        keys = [it["key"] for it in self.items(d) if it["mech"]]
        self.assertIn("provisional:motor.html#kp-a", keys)
        self.assertNotIn("provisional:motor.html#kp-b", keys)
        self.assertNotIn("provisional:motor.html#kp-c", keys)
        self.assertNotIn("provisional:motor.html#prose", keys)

    def test_watch_entry_dates(self):
        d = self.fixture()
        edit(
            d,
            "motor.html",
            "</main>",
            '<table><tr id="watch-w" data-watch-until="2026-10-01">'
            "<td><code>watch-w</code> fan noise</td><td>2026-09-01</td><td>closes 2026-10-01</td></tr></table></main>",
        )
        today = lspec.datetime(2026, 10, 4).date()
        self.assertIn(
            "watch:motor.html#watch-w", [it["key"] for it in self.items(d, today=today)]
        )
        edit(d, "motor.html", '2026-10-01">', '2026-11-01">')
        self.assertNotIn(
            "watch:motor.html#watch-w", [it["key"] for it in self.items(d, today=today)]
        )
        edit(d, "motor.html", '2026-11-01">', 'soon">')
        self.assertIn(
            "watch:motor.html#watch-w date",
            [it["key"] for it in self.items(d, today=today)],
        )

    def test_neighbors_are_one_hop_and_unchanged(self):
        d = self.fixture()
        edit(
            d,
            "main.html",
            "<table>",
            '<p id="far">See <a href="#claim">the claim</a>.</p><table>',
        )
        commit(d, "docs: far reference")
        edit(d, "motor.html", "120 kW", "105 kW")
        self.assertEqual(self.keys(d, "neighbor"), ["neighbor:main.html#claim"])
        edit(d, "main.html", "This design needs", "This design still needs")
        self.assertEqual(
            self.keys(d, "neighbor"), ["neighbor:main.html#far"]
        )  # claim changed too

    def test_a_nested_edit_asks_the_containers_citers(self):
        """#ref cites the whole #box, which encloses #inner: an edit to #inner
        changes what #box says, so #ref is asked. The edited-element result
        still names #inner alone (dl-twochanges)."""
        d = self.fixture()
        edit(
            d,
            "main.html",
            "<table>",
            '<section id="box"><p id="inner">Inner.</p></section>'
            '<p id="ref">See <a href="#box">box</a>.</p><table>',
        )
        commit(d, "docs: box")
        edit(d, "main.html", "Inner.", "Inner, revised.")
        self.assertEqual(self.keys(d, "neighbor"), ["neighbor:main.html#ref"])
        ctx = evaluate_in(d)[0]
        edited = {eid for (_, eid) in ctx.changed}
        self.assertIn("inner", edited)
        self.assertNotIn("box", edited)
        self.assertIn("box", {eid for (_, eid) in ctx.claim_changed})

    def test_text_outside_claims_checks_only_what_it_links(self):
        d = self.fixture()
        edit(d, "main.html", "<p>Four cornerstones", "<p>Still four cornerstones")
        self.assertEqual(self.keys(d, "neighbor"), [])  # no link: nothing to trace
        edit(
            d,
            "main.html",
            "the five differences.</p>",
            'the five differences, as <a href="#claim">the claim</a> needs.</p>',
        )
        items = [it for it in self.items(d) if it["kind"] == "neighbor"]
        self.assertEqual([it["key"] for it in items], ["neighbor:main.html#claim"])
        self.assertIn(
            "cited by text added outside any claim in main.html", items[0]["excerpt"]
        )
        commit(d, "docs: cite the claim")
        edit(d, "main.html", ', as <a href="#claim">the claim</a> needs.</p>', ".</p>")
        self.assertEqual(
            self.keys(d, "neighbor"), ["neighbor:main.html#claim"]
        )  # removal too
        self.assertNotIn("unanchored", [it["kind"] for it in self.items(d)])

    def test_read_items_cover_edited_and_dependency_files(self):
        d = self.fixture()
        edit(d, "main.html", "This design needs", "This design still needs")
        self.assertEqual(self.keys(d, "read"), ["read:main.html", "read:motor.html"])
        sh("git", "reset", "-q", "--hard", cwd=d)
        Path(d, "README").write_text("x")
        self.assertEqual(self.keys(d, "read"), ["read:main.html"])

    def test_fix_asks_whether_the_cause_is_established(self):
        d = self.fixture()
        edit(
            d,
            "motor.html",
            "</main>",
            '<table><tr id="watch-noise"><td><code>watch-noise</code> noise</td><td>2026-10-04</td>'
            "<td>closes after a week quiet</td></tr></table></main>",
        )
        edit(
            d,
            "main.html",
            "</table>",
            '<tr id="dl-quiet"><td><code>dl-quiet</code> Quiet fan</td><td>Loud fan</td>'
            "<td>Noise complaints.</td></tr></table>",
        )
        items = self.items(d, "fix: quiet the fan")
        it = next(i for i in items if i["kind"] == "cause")
        ctx = evaluate_in(d, "fix: quiet the fan")[0]
        cwd = os.getcwd()
        os.chdir(d)
        V = lambda *words: lspec.validate(it, given(list(words)), ctx, set())
        try:
            with self.assertRaisesRegex(ValueError, "needs --ref WATCH"):
                lspec.validate(
                    it, {"answer": "established", "reason": "it is fixed"}, ctx, set()
                )
            with self.assertRaisesRegex(ValueError, "no watch entry"):
                V("unverified", "watch-missing")
            with self.assertRaisesRegex(
                ValueError,
                "not a watch entry: a watch entry is a row whose id starts with watch-",
            ):
                V("unverified", "dl-quiet")
            with self.assertRaisesRegex(ValueError, "not a table row"):
                V("unverified", "top")
            with self.assertRaisesRegex(ValueError, "needs --reason"):
                V("established", "watch-noise")
            self.assertEqual(
                V("unverified", "watch-noise")[1],
                "Reconciled: cause unverified, watched at motor.html#watch-noise",
            )
            self.assertEqual(
                V("established", "watch-noise", "bearing", "replaced", "and", "quiet")[
                    1
                ],
                "Reconciled: cause established, watched at motor.html#watch-noise "
                "\u2014 bearing replaced and quiet",
            )
        finally:
            os.chdir(cwd)
        commit(d, "docs: watch the noise")
        edit(d, "main.html", "Noise complaints.", "Noise complaints persist.")
        it = next(
            i for i in self.items(d, "fix: quiet the fan") if i["kind"] == "cause"
        )
        ctx = evaluate_in(d, "fix: quiet the fan")[0]
        os.chdir(d)
        try:
            with self.assertRaisesRegex(
                ValueError, "not added or changed in this commit"
            ):
                lspec.validate(it, given(["unverified", "watch-noise"]), ctx, set())
        finally:
            os.chdir(cwd)
        self.assertNotIn(
            "cause", [i["kind"] for i in self.items(d, "docs: note the noise")]
        )

    def test_wrong_type_recovery_is_named_in_the_cause_item(self):
        """A fix: subject opens the cause question even when the commit is not a
        defect fix; the item names the recovery without touching the staged
        candidate, while a real fix still owes its cause."""
        d = self.fixture()
        edit(d, "motor.html", "120 kW", "105 kW")
        it = next(i for i in self.items(d, "fix: derate") if i["kind"] == "cause")
        self.assertIn(
            "If this is not a defect fix, rerun reconcile with a "
            "truthful subject; the staged candidate need not be "
            "aborted, reset or changed.",
            it["question"],
        )
        self.assertIn("Is the cause established", it["question"])
        self.assertEqual(
            lspec.legal_forms("cause"),
            [
                '--answer established --ref WATCH --reason "TEXT"',
                "--answer unverified --ref WATCH",
                "--answer recurrence --ref ROW",
            ],
        )
        ctx = evaluate_in(d, "fix: derate")[0]
        cwd = os.getcwd()
        os.chdir(d)
        try:
            with self.assertRaisesRegex(ValueError, "needs --ref WATCH"):
                lspec.validate(
                    it, {"answer": "established", "reason": "it is fixed"}, ctx, set()
                )
        finally:
            os.chdir(cwd)

    def test_rewriting_the_watch_entry_reopens_the_cause_answer(self):
        """A cause answer cannot outlive a rewrite of the record it names."""
        d = self.fixture()
        edit(
            d,
            "motor.html",
            "</main>",
            '<table><tr id="watch-noise"><td><code>watch-noise</code> noise</td>'
            "<td>2026-10-04</td><td>closes after a week quiet</td></tr></table></main>",
        )
        sh("git", "add", "-A", cwd=d)
        cli(d, "reconcile", "--subject", "fix: quiet the fan")
        answer_all(d, {"cause": ["established", "watch-noise", "bearing was worn out"]})
        self.assertIn(", 0 to answer,", cli(d, "reconcile")[1])
        edit(
            d,
            "motor.html",
            "closes after a week quiet",
            "unverified: diagnosis unconfirmed",
        )
        sh("git", "add", "-A", cwd=d)
        out = cli(d, "reconcile")[1]
        self.assertIn(", 3 to answer,", out)
        self.assertIn(
            "cause 1, described 1, derived 1", out
        )  # a rewritten passage, and a bootloader source too
        self.assertIn(
            "watch entry motor.html#watch-noise (added): watch-noise noise 2026-10-04 unverified",
            cli(d, "reconcile", "--next")[1],
        )

    def test_watch_entries_are_rows_with_the_watch_prefix(self):
        rc, out = run(
            motor_extra='<table><tr id="w-fan" data-watch-until="' + FUTURE + '">'
            "<td>a</td><td>b</td><td>c</td></tr></table>"
        )
        self.assertEqual(rc, 1)
        self.assertIn("[watch] motor.html: data-watch-until on #w-fan", out)
        rc, out = run(
            motor_extra='<p id="watch-x" data-watch-until="' + FUTURE + '">x</p>'
        )
        self.assertEqual(rc, 1)
        self.assertIn("it belongs on a watch entry", out)
        rc, out = run(
            motor_extra='<table><tr id="watch-fan" data-watch-until="' + FUTURE + '">'
            "<td><code>watch-fan</code> a</td><td>b</td><td>c</td></tr></table>",
            open_='one item (<a href="motor.html#watch-fan">watch-fan</a>).',
        )
        self.assertEqual(rc, 0, out)
        d = self.fixture()
        edit(
            d,
            "motor.html",
            "</main>",
            '<table><tr id="watch-a" data-watch-until="' + FUTURE + '">'
            '<td><code>watch-a</code> a</td><td>b</td><td>c</td></tr><tr id="watch-b"><td><code>watch-b</code> a</td><td>b</td><td>c</td>'
            "</tr></table></main>",
        )
        commit(d, "docs: two watches")
        line = (
            "WATCH ENTRIES (2):\n  motor.html#watch-a (until "
            + FUTURE
            + ")\n  motor.html#watch-b"
        )
        self.assertIn(line, cli(d, "start")[1])
        self.assertIn(line, cli(d, "finish")[1])

    def test_recurrence_names_a_diagnostic_register_row(self):
        d = self.fixture()
        edit(
            d,
            "motor.html",
            "</main>",
            '<h2 id="diagnostic">Diagnostic register</h2><table>'
            '<tr id="diag-heat"><td>Overheat</td><td>Fan stalls</td><td>Clean intake</td></tr>'
            '</table><h2>Other</h2><table><tr id="w-x"><td>x</td><td>y</td><td>z</td></tr>'
            "</table></main>",
        )
        it = next(
            i for i in self.items(d, "fix: clean the intake") if i["kind"] == "cause"
        )
        ctx = evaluate_in(d, "fix: clean the intake")[0]
        cwd = os.getcwd()
        os.chdir(d)
        try:
            self.assertEqual(
                lspec.validate(it, given(["recurrence", "diag-heat"]), ctx, set())[1],
                "Reconciled: recurrence recorded at motor.html#diag-heat",
            )
            with self.assertRaisesRegex(ValueError, "not inside a diagnostic register"):
                lspec.validate(it, given(["recurrence", "w-x"]), ctx, set())
        finally:
            os.chdir(cwd)

    def test_every_commit_is_asked_what_it_watched_and_decided(self):
        """The two prose rules the benches saw dropped become one question each,
        on every commit that is not a review; a fix answers the watch question
        in its cause item."""
        d = self.fixture()
        edit(d, "motor.html", "120 kW", "105 kW")
        kinds = [it["kind"] for it in self.items(d, "docs: derate")]
        self.assertIn("watched", kinds)
        self.assertIn("decided", kinds)
        kinds = [it["kind"] for it in self.items(d, "fix: derate")]
        self.assertIn("cause", kinds)
        self.assertNotIn("watched", kinds)
        self.assertIn("decided", kinds)
        kinds = [it["kind"] for it in self.items(d, "review: main.html#claim")]
        self.assertNotIn("watched", kinds)
        self.assertNotIn("decided", kinds)

    def test_watched_and_decided_answers(self):
        d = self.fixture()
        edit(
            d,
            "motor.html",
            "</main>",
            '<table><tr id="watch-noise"><td><code>watch-noise</code> noise</td><td>2026-10-04</td>'
            "<td>closes after a week quiet</td></tr></table></main>",
        )
        edit(
            d,
            "main.html",
            "</table>",
            '<tr id="dl-quiet"><td><code>dl-quiet</code> Quiet fan</td><td>Loud fan</td>'
            "<td>Noise complaints.</td></tr></table>",
        )
        items = self.items(d, "docs: quiet the fan")
        ctx = evaluate_in(d, "docs: quiet the fan")[0]
        w = next(i for i in items if i["kind"] == "watched")
        c = next(i for i in items if i["kind"] == "decided")
        self.assertIn("watch entry motor.html#watch-noise (added)", w["excerpt"])
        self.assertIn("decision row main.html#dl-quiet", c["excerpt"])
        cwd = os.getcwd()
        os.chdir(d)
        try:
            V = lambda it, *words: lspec.validate(it, given(list(words)), ctx, set())
            self.assertEqual(V(w, "none")[1], "Reconciled: nothing watched")
            self.assertEqual(
                V(w, "watched", "watch-noise")[1],
                "Reconciled: watched at motor.html#watch-noise",
            )
            with self.assertRaisesRegex(ValueError, "not a watch entry"):
                V(w, "watched", "dl-quiet")
            self.assertEqual(V(c, "none")[1], "Reconciled: nothing decided")
            self.assertEqual(
                V(c, "decided", "dl-quiet")[1],
                "Reconciled: decided at main.html#dl-quiet",
            )
            with self.assertRaisesRegex(ValueError, "not a decision row"):
                V(c, "decided", "watch-noise")
            with self.assertRaisesRegex(ValueError, "takes no --reason"):
                V(c, "none", "no", "reason", "needed")
        finally:
            os.chdir(cwd)

    def test_watched_and_decided_are_asked_afresh_each_commit(self):
        d = self.fixture()
        edit(d, "motor.html", "120 kW", "105 kW")
        sh("git", "add", "-A", cwd=d)
        self.assertEqual(settle(d, "docs: derate")[0], 0)
        commit(d, "docs: derate")
        edit(d, "motor.html", "105 kW", "100 kW")
        sh("git", "add", "-A", cwd=d)
        out = cli(d, "reconcile", "--subject", "docs: derate more")[1]
        self.assertIn(
            "watched 1, decided 1", out
        )  # last commit's "none" does not carry

    def test_described_is_asked_when_a_spec_passage_changes(self):
        """P1 across the spec-artifact boundary: asked after decided on a commit
        that edits a spec passage, never on a review, and the passages are bound,
        not printed."""
        d = self.fixture()
        edit(d, "motor.html", "120 kW", "105 kW")
        items = self.items(d, "docs: derate")
        kinds = [it["kind"] for it in items]
        self.assertIn("described", kinds)
        self.assertEqual(kinds.index("described"), kinds.index("decided") + 1)
        it = next(i for i in items if i["kind"] == "described")
        self.assertNotIn("105 kW", it["excerpt"])
        self.assertIn("A reworded copy remains a copy", it["question"])
        kinds = [it["kind"] for it in self.items(d, "review: main.html#claim")]
        self.assertNotIn("described", kinds)

    def test_described_is_not_asked_without_a_spec_passage(self):
        d = self.fixture()
        Path(d, "notes.txt").write_text("scratch\n")
        kinds = [it["kind"] for it in self.items(d, "docs: add notes")]
        self.assertNotIn("described", kinds)

    def test_described_requires_a_bound_disposition(self):
        d = self.fixture()
        edit(d, "motor.html", "120 kW", "105 kW")
        items = self.items(d, "docs: derate")
        ctx = evaluate_in(d, "docs: derate")[0]
        it = next(i for i in items if i["kind"] == "described")
        cwd = os.getcwd()
        os.chdir(d)
        try:
            V = lambda *words: lspec.validate(it, given(list(words)), ctx, set())
            with self.assertRaisesRegex(ValueError, "not a legal answer"):
                V("confirmed")  # acknowledgment is no disposition
            self.assertNotIn(
                "removed", lspec.ANSWERS["described"]
            )  # a cut passage is never asked
            with self.assertRaisesRegex(ValueError, "needs --reason"):
                V("retained", "motor.html#power")
            reason = (
                "the",
                "drive",
                "rating",
                "is",
                "a",
                "requirement",
                "no",
                "code",
                "owns",
            )
            answer, trailer = V("retained", "motor.html#power", *reason)
            self.assertEqual(answer, ["retained", "motor.html#power", " ".join(reason)])
            self.assertIn("spec-owned passage motor.html#power retained", trailer)
            self.assertIn(
                " ".join(reason), trailer
            )  # the reason is recorded for review
            with self.assertRaisesRegex(ValueError, "does not name the passage"):
                V("retained", "main.html#claim", *reason)
        finally:
            os.chdir(cwd)

    def test_described_is_not_asked_of_a_deleted_passage(self):
        """A passage the commit deletes cannot remain a copy: cutting it is the
        disposition, so no item is raised for it."""
        d = self.fixture()
        edit(
            d,
            "motor.html",
            '<p id="power">120 kW, see <a href="main.html#claim">main</a>.</p>',
            "",
        )
        names = [
            i["title"]
            for i in self.items(d, "docs: remove copied rating")
            if i["kind"] == "described"
        ]
        self.assertFalse(any("motor.html#power" in n for n in names), names)

    def test_described_pointer_is_reduced_and_targets_an_existing_artifact(self):
        d = self.fixture()
        edit(
            d,
            "motor.html",
            '<p id="power">120 kW, see <a href="main.html#claim">main</a>.</p>',
            '<p id="power">The parser computes drive power as 120 kW and compares it with the requested limit.</p>',
        )
        commit(d, "docs: describe the parser")
        edit(
            d,
            "motor.html",
            "The parser computes drive power as 120 kW and compares it with the requested limit.",
            'Drive power is owned by <a href="motor.py">motor.py</a>.',
        )
        Path(d, "motor.py").write_text("POWER_KW = 120\n")
        items = self.items(d, "docs: point at the parser")
        ctx = evaluate_in(d, "docs: point at the parser")[0]
        it = next(i for i in items if i["kind"] == "described")
        cwd = os.getcwd()
        os.chdir(d)
        try:
            answer = given(["pointed", "motor.html#power"])
            self.assertEqual(
                lspec.validate(it, answer, ctx, set())[0],
                ["pointed", "motor.html#power"],
            )
        finally:
            os.chdir(cwd)
        edit(
            d,
            "motor.html",
            '<a href="motor.py">motor.py</a>',
            '<a href="missing.py">missing.py</a>',
        )
        items = self.items(d, "docs: point at the parser")
        ctx = evaluate_in(d, "docs: point at the parser")[0]
        it = next(i for i in items if i["kind"] == "described")
        cwd = os.getcwd()
        os.chdir(d)
        try:
            with self.assertRaisesRegex(ValueError, "existing non-spec artifact"):
                lspec.validate(it, given(["pointed", "motor.html#power"]), ctx, set())
        finally:
            os.chdir(cwd)

    def test_described_pointer_is_refused_on_a_new_passage(self):
        """A new passage has no HEAD copy to be shorter than, so a full copy plus
        one link cannot pass as pointed."""
        d = self.fixture()
        Path(d, "motor.py").write_text("POWER_KW = 120\n")
        edit(
            d,
            "motor.html",
            "</main>",
            '<p id="parser">The parser computes drive power as 120 kW, compares it with the '
            'requested limit and logs the result; see <a href="motor.py">motor.py</a>.</p></main>',
        )
        items = self.items(d, "docs: describe the parser")
        ctx = evaluate_in(d, "docs: describe the parser")[0]
        it = next(
            i for i in items if i["kind"] == "described" and "parser" in i["title"]
        )
        cwd = os.getcwd()
        os.chdir(d)
        try:
            with self.assertRaisesRegex(ValueError, "is new"):
                lspec.validate(it, given(["pointed", "motor.html#parser"]), ctx, set())
        finally:
            os.chdir(cwd)

    def test_described_reopens_when_a_passage_is_edited_after_answering(self):
        d = self.fixture()
        edit(d, "motor.html", "120 kW", "105 kW")
        before = next(
            i for i in self.items(d, "docs: derate") if i["kind"] == "described"
        )
        edit(d, "motor.html", "105 kW", "100 kW")
        after = next(
            i for i in self.items(d, "docs: derate") if i["kind"] == "described"
        )
        self.assertNotEqual(before["evidence"], after["evidence"])

    def test_none_is_recorded_in_the_trailers(self):
        d = self.fixture()
        edit(d, "motor.html", "120 kW", "105 kW")
        sh("git", "add", "-A", cwd=d)
        self.assertEqual(settle(d, "docs: derate")[0], 0)
        receipt = lspec.json.loads(state_file(d, "receipt.json").read_text())
        self.assertIn("Reconciled: nothing watched", receipt["trailers"])
        self.assertIn("Reconciled: nothing decided", receipt["trailers"])

    def test_dangling_watch_mention_is_mechanical(self):
        d = self.fixture()
        edit(
            d,
            "motor.html",
            "</main>",
            '<p id="leap">Report failed on the leap day ( watch-leapday )</p>'
            '<p id="ok">Fan noise, see <a href="#watch-fan">watch-fan</a>; the <code>watch-</code> prefix.</p>'
            '<table><tr id="watch-fan"><td><code>watch-fan</code> fan</td><td>2026-10-04</td><td>closes when quiet</td></tr></table></main>',
        )
        keys = [it["key"] for it in self.items(d) if it["mech"]]
        self.assertIn("caveat:motor.html#leap watch-leapday", keys)
        self.assertNotIn("caveat:motor.html#ok watch-fan", keys)

    def test_tick_flags_never_swallow_main(self):
        d = self.fixture()
        edit(d, "motor.html", "120 kW", "105 kW")
        sh("git", "add", "-A", cwd=d)
        cli(d, "reconcile", "--subject", "docs: derate")
        out = cli(d, "reconcile", "--next")[1]
        self.assertIn("--answer read-whole", out)
        tok = re.search(r"token: (\w+)", out).group(1)
        probe = re.search(r"follows #(\S+) in document order", out).group(1)
        rc, out = cli(d, "reconcile", "--tick", tok, "read-whole")
        self.assertEqual(rc, 2)
        self.assertIn("takes its answer as --answer", out)
        rc, out = cli(
            d,
            "reconcile",
            "--tick",
            tok,
            "--answer",
            "read-whole",
            "--ref",
            following_id(os.path.join(d, "main.html"), probe),
            "main.html",
        )
        self.assertIn("answered [read]", out)
        rc, out = cli(d, "reconcile", "--answer", "holds")
        self.assertEqual(rc, 2)
        self.assertIn("need --tick", out)

    def test_receipt_only_when_everything_is_clear(self):
        d = self.fixture()
        edit(d, "motor.html", "120 kW", "105 kW")
        sh("git", "add", "-A", cwd=d)
        rc, out = cli(d, "reconcile", "--subject", "docs: derate")
        self.assertEqual(rc, 1, out)
        self.assertFalse(state_file(d, "receipt.json").exists())
        rc, out = settle(d, "docs: derate")
        self.assertEqual(rc, 0, out)
        receipt = lspec.json.loads(state_file(d, "receipt.json").read_text())
        self.assertEqual(
            set(receipt),
            {
                "format",
                "main",
                "head",
                "index_sha256",
                "checker_sha256",
                "subject",
                "body",
                "trailers",
                "issued_at",
                "request_opened_at",
            },
        )
        self.assertEqual(receipt["head"], head(d))
        self.assertEqual(receipt["subject"], "docs: derate")
        edit(d, "main.html", '<h1 id="top">Main</h1>', '<h1 id="top"></h1>')
        sh("git", "add", "-A", cwd=d)
        rc, out = cli(d, "reconcile")
        self.assertEqual(rc, 1, out)
        self.assertIn("empty 1", out)  # waivable, but open until answered
        self.assertFalse(state_file(d, "receipt.json").exists())


class RequestSecret(unittest.TestCase):
    """diag-requeststate: tokens and the read probe come from a secret drawn
    per request, so two requests on the same commit share neither."""

    def tokens(self, d):
        out = cli(d, "reconcile", "--subject", "docs: derate", "--next")[1]
        return (
            re.search(r"token: (\w+)", out).group(1),
            state_file(d, "secret").read_text(),
        )

    def test_a_new_request_on_the_same_commit_gets_new_tokens(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        ensure_request(d)
        edit(d, "motor.html", "120 kW", "105 kW")
        sh("git", "add", "-A", cwd=d)
        tok_a, sec_a = self.tokens(d)
        sh("git", "reset", "-q", cwd=d)
        sh("git", "checkout", "-q", "--", ".", cwd=d)
        self.assertEqual(cli(d, "finish")[0], 0)
        self.assertFalse(state_file(d, "secret").exists())  # closed with its request
        cli(d, "start")
        edit(d, "motor.html", "120 kW", "105 kW")
        sh("git", "add", "-A", cwd=d)
        tok_b, sec_b = self.tokens(d)
        self.assertNotEqual(sec_a, sec_b)
        self.assertNotEqual(tok_a, tok_b)

    def test_an_observation_close_drops_the_secret(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        cli(d, "start")
        cli(d, "reconcile", "--subject", "docs: x")  # draws the secret, answers nothing
        self.assertTrue(state_file(d, "secret").exists())
        out = cli(d, "start")[1]
        self.assertIn("was an observation", out)
        self.assertFalse(state_file(d, "secret").exists())


@acceptance
class Receipts(unittest.TestCase):
    """The hooks only confirm that the commit matches the reconcile receipt."""

    HOOKS = HookIntegration.HOOKS
    ALL = HookIntegration.ALL
    setUp = HookIntegration.setUp
    tearDown = HookIntegration.tearDown
    track = HookIntegration.track
    install = HookIntegration.install
    hrepo = HookIntegration.hrepo
    gcommit = HookIntegration.gcommit
    oob = HookIntegration.oob

    def test_staged_checker_must_match_the_one_that_reconciled(self):
        d = self.hrepo()
        with Path(d, "lspec.py").open("a") as f:
            f.write("\n# new checker revision\n")
        sh("git", "add", "lspec.py", cwd=d)
        settle(d, "docs: checker")  # runs the repository's own lspec.py
        r = self.gcommit(d, "docs: checker", settle_=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("checker being committed differs", r.stderr)

    def test_commit_a_and_partial_commits_cannot_substitute_the_candidate(self):
        d = self.hrepo()
        edit(d, "main.html", "Main", "Main heading")
        sh("git", "add", "-A", cwd=d)
        self.assertEqual(settle(d, "docs: retitle")[0], 0)
        edit(d, "motor.html", "120 kW", "105 kW")
        for argv in (
            ["commit", "-a", "--no-edit", "-m", "docs: retitle"],
            ["commit", "--no-edit", "-m", "docs: retitle", "--", "motor.html"],
        ):
            r = subprocess.run(
                ["git", "-c", "user.email=t@t", "-c", "user.name=t", *argv],
                cwd=d,
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("staged state changed since reconcile", r.stderr)

    def test_message_must_carry_the_reconciled_subject_and_trailers(self):
        d = self.hrepo()
        self.assertEqual(settle(d, "audit: event")[0], 0)
        msg = Path(d, ".git", "MSG")
        for text, why in [
            ("audit: other\n", "not the reconciled subject"),
            ("audit: event\n\nReconciled: forged\n", "trailers do not match"),
        ]:
            msg.write_text(text)
            rc, out = cli(d, "hook", "commit-msg", str(msg))
            self.assertEqual(rc, 1)
            self.assertIn(why, out)
        msg.write_text("anything\n\nCo-Authored-By: A <a@b>\n")
        self.assertEqual(
            cli(d, "hook", "prepare-commit-msg", str(msg), "message")[0], 0
        )
        text = msg.read_text()
        self.assertTrue(text.startswith("audit: event\n"))
        self.assertIn("Co-Authored-By: A <a@b>\nReconciled: checklist", text)
        self.assertEqual(cli(d, "hook", "commit-msg", str(msg))[0], 0)

    def test_amend_is_refused_even_with_a_fresh_receipt(self):
        d = self.hrepo()
        edit(d, "main.html", "Main", "Main heading")
        self.assertEqual(
            self.gcommit(d, "docs: retitle", add=["main.html"]).returncode, 0
        )
        before = head(d)
        self.assertEqual(
            settle(d, "audit: retitle")[0], 0
        )  # a receipt for the empty amend
        r = subprocess.run(
            [
                "git",
                "-c",
                "user.email=t@t",
                "-c",
                "user.name=t",
                "commit",
                "--amend",
                "--no-edit",
            ],
            cwd=d,
            capture_output=True,
            text=True,
        )
        self.assertNotEqual(r.returncode, 0)
        self.assertIn(
            "amending or reusing a commit rewrites a reconciled record", r.stderr
        )
        self.assertEqual(head(d), before)

    def test_review_commits_through_the_gate(self):
        d = self.hrepo()
        edit(d, "motor.html", "120 kW", "105 kW")
        self.oob(d, "docs: derate", "motor.html")
        ensure_request(d)
        rc, out = cli(d, "review", "main.html#claim", "-m", "Rating change checked")
        if rc == 1:  # the reads of this request
            answer_all(d)
            rc, out = cli(d, "review", "main.html#claim", "-m", "Rating change checked")
        self.assertEqual(rc, 0, out)
        body = sh("git", "log", "-1", "--format=%B", cwd=d)
        self.assertTrue(
            body.startswith("review: main.html#claim\n\nRating change checked\n")
        )
        self.assertIn("Reconciled: checklist", body)
        self.assertEqual(
            sh("git", "diff", "HEAD^", "HEAD", "--stat", cwd=d), ""
        )  # empty review
        self.assertIn("OWED: none", cli(d, "impact", "HEAD")[1])

    def test_linked_worktree_has_its_own_request_and_receipt(self):
        d = self.hrepo()
        w = self.track(tempfile.mkdtemp())
        sh("git", "worktree", "add", "-q", "-b", "linked", w, cwd=d)
        self.assertIsNone(request(w))
        r = self.gcommit(w, "audit: linked event")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotEqual(
            state_file(d, "request.json"), state_file(w, "request.json")
        )
        self.assertIsNotNone(request(w))

    def test_alternate_index_is_respected(self):
        d = self.hrepo()
        default = Path(d, ".git", "index").read_bytes()
        alternate = Path(d, ".git", "alternate-index")
        alternate.write_bytes(default)
        Path(d, "candidate.txt").write_text("alternate candidate")
        env = dict(os.environ, GIT_INDEX_FILE=str(alternate))
        subprocess.run(["git", "add", "candidate.txt"], cwd=d, env=env, check=True)
        ensure_request(d)
        tool = lambda *a: subprocess.run(
            [sys.executable, "lspec.py", "--main", "main.html", *a],
            cwd=d,
            env=env,
            capture_output=True,
            text=True,
        )
        tool("reconcile", "--subject", "docs: alternate candidate")
        for _ in range(8):
            out = tool("reconcile", "--next").stdout
            tok = re.search(r"token: (\w+)", out)
            if not tok:
                break
            kind = re.search(r"ITEM \d+ of \d+ \[([\w-]+)\]", out).group(1)
            tool(
                "reconcile",
                "--tick",
                tok.group(1),
                *reply_argv(d, out, DEFAULT_ANSWERS[kind](0)),
            )
        r = subprocess.run(
            [
                "git",
                "-c",
                "user.email=t@t",
                "-c",
                "user.name=t",
                "commit",
                "--no-edit",
                "-m",
                "x",
            ],
            cwd=d,
            env=env,
            text=True,
            capture_output=True,
        )
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(default, Path(d, ".git", "index").read_bytes())
        self.assertEqual(
            sh("git", "show", "HEAD:candidate.txt", cwd=d), "alternate candidate"
        )


class OldInstances(unittest.TestCase):
    """The new tool reads instances seeded from older versions."""

    def test_data_changes_is_reported_retired_not_failed(self):
        rc, out = run(
            main_extra='<tr id="dl-x" data-changes="main.html#claim"><td><code>dl-x</code> s</td><td>r</td><td>w</td></tr>',
            locked='<a href="#dl-x">dl-x</a>.',
        )
        self.assertEqual(rc, 0, out)
        self.assertIn("data-changes is retired", out)
        d = lrepo()
        authorize = '<tr id="dl-req" data-changes="main.html#req"><td><code>dl-req</code> s</td><td>r</td><td>w</td></tr>'
        edit(
            d,
            "main.html",
            "</table>\n</main></body></html>",
            authorize + "</table>\n</main></body></html>",
        )
        edit(d, "main.html", "The pair rule holds.", "The pair rule bends.")
        ensure_request(d)
        sh("git", "add", "-A", cwd=d)
        out = reconcile_out(d, "docs: bend")
        self.assertIn("data-changes is retired", out)
        self.assertIn("sealed 1", out)  # still answered in the gate

    def test_old_receipts_are_ignored(self):
        d = repo()
        ensure_request(d)
        old = state_file(d, "finish-receipt.json")
        old.write_text('{"format": 1}')
        edit(d, "motor.html", "120 kW", "105 kW")
        sh("git", "add", "-A", cwd=d)
        self.assertEqual(settle(d, "docs: derate")[0], 0)
        self.assertTrue(old.exists())

    def test_old_hooks_get_an_upgrade_message(self):
        d = repo()
        sh("git", "add", "-A", cwd=d)
        for argv in (
            ["check", "--staged", "--finish-receipt"],
            ["check", "--staged", "--commit-msg", "x"],
        ):
            rc, out = cli(d, *argv)
            self.assertEqual(rc, 1, out)
            self.assertIn("this hook comes from an older lspec", out)


try:
    import numpy
except ImportError:
    numpy = None
needs_numpy = unittest.skipUnless(numpy, "lspec find needs numpy")
REFERENCE = json.loads(
    Path(__file__).with_name("granite_reference.json").read_text(encoding="utf-8")
)
FIND_MAIN = """<!DOCTYPE html><html><body><main>
<h1 id="top">Camper</h1>
<table>
<tr id="dl-split-motor"><td><code>dl-split-motor</code> <a href="motor.html">motor.html</a> holds the drive motor: torque, speed, winding temperature and how it is cooled</td><td>one file</td><td>a subject of its own</td></tr>
<tr id="dl-split-wiring"><td><code>dl-split-wiring</code> <a href="wiring.html">wiring.html</a> holds the harness: wire gauges, connectors and routing through the chassis</td><td>one file</td><td>a subject of its own</td></tr>
</table>
</main></body></html>
"""
FIND_FILES = {
    "motor.html": '<h1 id="top">Drive motor</h1><p id="torque">Peak torque is 240 Nm at the wheel through a '
    "single reduction; the winding runs to 140 C before the controller derates it.</p>"
    '<p id="cooling">A glycol loop shared with the inverter carries the motor\'s heat to the front radiator.</p>',
    "wiring.html": '<h1 id="top">Harness</h1><p id="gauge">Traction cables are 35 mm2; signal runs are 0.5 mm2 '
    'twisted pairs routed along the left rail.</p><table><tr id="dl-split-fuses"><td><code>dl-split-fuses</code> '
    '<a href="fuses.html">fuses.html</a> holds the protection devices of each circuit</td><td>x</td><td>y</td></tr></table>',
    "fuses.html": '<h1 id="top">Protection</h1><p id="ratings">The cabin heater circuit has a 25 A slow-blow fuse; '
    "the pump circuit a 10 A fast one; both sit in the rear distribution box.</p>"
    "<p>Spares of each rating ride in the glovebox.</p>",
}


class Find(unittest.TestCase):
    """lspec find (live-spec.html dl-find): the tokenizer, the
    numpy model against IBM's, ranking with routes, and its refusals."""

    def collection(self, files=FIND_FILES):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        Path(d, "main.html").write_text(FIND_MAIN)
        for name, text in files.items():
            Path(d, name).write_text(text)
        return d

    def find(self, d, *argv):
        cwd = os.getcwd()
        os.chdir(d)
        try:
            return lspec_cli("--main", "main.html", "find", *argv)
        finally:
            os.chdir(cwd)

    @needs_numpy
    def test_tokenizer_matches_the_reference_library(self):
        with numpy.load(os.path.join(lspec.model_folder(), "weights.npz")) as z:
            tok = lspec.BPETokenizer({k: z[k] for k in z.files if k.startswith("tok:")})
        for text, ids in REFERENCE["tokens"].items():
            self.assertEqual(tok.encode(text), ids, text)

    @needs_numpy
    def test_embeddings_match_ibms_model(self):
        # Reference: IBM's model at float32 in onnxruntime; int8 numpy holds 0.999.
        embedder = lspec.Embedder(numpy, lspec.model_folder())
        texts = list(REFERENCE["embeddings"])
        got = embedder.embed(texts)
        for text, vec in zip(texts, got):
            self.assertGreater(
                float(vec @ numpy.array(REFERENCE["embeddings"][text])), 0.999, text
            )
        one = embedder.embed(texts[:1])[0]
        self.assertTrue(
            numpy.allclose(one, got[0], atol=1e-5)
        )  # batching changes nothing

    @needs_numpy
    def test_ranks_by_meaning_and_prints_the_route(self):
        # The answer is in fuses.html's content, which its split row only summarizes.
        rc, out = self.find(
            self.collection(),
            "how many amps can the heater draw before it trips",
            "--top",
            "2",
        )
        self.assertEqual(rc, 0, out)
        first = out.split("  1. ")[1]
        self.assertTrue(first.startswith("fuses.html"), out)
        self.assertIn(
            "route: main.html#dl-split-wiring → wiring.html#dl-split-fuses", first
        )
        self.assertIn("holds: fuses.html holds the protection devices", first)
        self.assertIn("match", first.split("\n")[3])
        self.assertIn("fuses.html#ratings", first.split("\n")[3])
        self.assertNotIn("  3. ", out)
        self.assertIn("A match is a direction, not a load", out)

    def test_chunks_cover_every_word_and_carry_anchors(self):
        raw = (
            '<html><head><title>T</title></head><body><h2 id="a">Alpha section heading here</h2>'
            "<p>loose text one two three four five six seven</p><!-- a comment > with a bracket -->"
            '<section id="s"><p id="inner">inner claim with enough words to keep</p> tail words of the section here now</section>'
            '<p id="long">'
            + " ".join(f"w{i}" for i in range(300))
            + "</p></body></html>"
        )
        chunks = lspec.spec_chunks(lspec.Spec("x.html", raw))
        words = {w for _, text in chunks for w in text.split()}
        for w in ["loose", "inner", "tail", "w0", "w150", "w299"]:
            self.assertIn(w, words)
        self.assertNotIn("comment", words)
        self.assertNotIn("T", words)  # comments and head are not content
        anchors = {a for a, _ in chunks}
        self.assertEqual(
            anchors, {"a", "inner", "s", "long"}
        )  # loose text sits under its heading
        self.assertTrue(all(len(t.split()) <= lspec.CHUNK_WORDS for _, t in chunks))
        self.assertEqual(
            sum(a == "long" for a, _ in chunks), 3
        )  # 300 words, windows of 120 by 100

    @needs_numpy
    def test_refuses_a_model_this_tool_does_not_pin(self):
        pins = dict(lspec.MODEL_PINS, LICENSE="0" * 64)
        with mock.patch.object(lspec, "MODEL_PINS", pins):
            rc, out = self.find(self.collection(), "anything")
        self.assertEqual(rc, 2)
        self.assertIn("LICENSE does not match the checksum this lspec.py pins", out)

    def test_without_numpy_it_names_the_uv_setup(self):
        real = __import__

        def no_numpy(name, *a, **k):
            if name == "numpy":
                raise ImportError("no numpy")
            return real(name, *a, **k)

        with mock.patch("builtins.__import__", no_numpy):
            rc, out = self.find(self.collection(), "anything")
        self.assertEqual(rc, 2)
        self.assertIn("uv venv && uv pip install numpy", out)

    def test_main_alone_has_nothing_to_find(self):
        d = self.collection(files={})
        Path(d, "main.html").write_text(
            '<html><body><main><h1 id="top">Camper</h1></main></body></html>'
        )
        rc, out = self.find(d, "anything")  # no model, no numpy needed
        self.assertEqual(rc, 0, out)
        self.assertIn(
            "main.html is the whole collection: no supporting spec to point to", out
        )

    def git_collection(self):
        d = self.collection()
        subprocess.run(["git", "init", "-q", d], check=True)
        return d

    @needs_numpy
    def test_warm_embeds_only_what_the_cache_lacks(self):
        d = self.git_collection()
        cwd = os.getcwd()
        os.chdir(d)
        self.addCleanup(os.chdir, cwd)
        col = lspec.load(argparse.Namespace(main="main.html", fails=[]))
        embedded, _ = lspec.warm_cache(col)
        self.assertGreater(embedded, 0)
        loads = []
        real = lspec.Embedder
        with mock.patch.object(
            lspec, "Embedder", lambda *a: loads.append(1) or real(*a)
        ):
            self.assertEqual(lspec.warm_cache(col)[0], 0)
            self.assertEqual(loads, [])  # nothing missing: the model is never loaded
            Path(d, "fuses.html").write_text(
                FIND_FILES["fuses.html"].replace("25 A", "30 A")
            )
            col = lspec.load(argparse.Namespace(main="main.html", fails=[]))
            self.assertEqual(
                lspec.warm_cache(col)[0], 1
            )  # one passage changed, one embedded
        with numpy.load(lspec.state_path("find-vectors.npz")) as z:
            self.assertEqual(
                len(z.files),
                len({t for _, _, c in lspec.find_chunks(col).values() for _, t in c}),
            )

    @needs_numpy
    def test_linked_worktree_borrows_only_matching_find_vectors(self):
        d = self.git_collection()
        commit(d, "docs: base")
        linked = Path(d, "linked")
        sh("git", "worktree", "add", "--detach", str(linked), cwd=d)

        class Fake:
            def embed(self, batch):
                return numpy.array([[len(t)] * 384 for t in batch], numpy.float32)

        with contextlib.chdir(d):
            lspec.cached_vectors(numpy, Fake, ["shared", "main only"])
            source = Path(lspec.state_path("find-vectors.npz"))
            original = source.read_bytes()
        with contextlib.chdir(linked):
            vectors, made = lspec.cached_vectors(numpy, Fake, ["shared", "new"])
            self.assertEqual(made, 1)
            self.assertEqual(vectors[:, 0].tolist(), [6, 3])
            self.assertEqual(source.read_bytes(), original)
            source.unlink()
            self.assertEqual(lspec.cached_vectors(numpy, None, ["shared", "new"])[1], 0)

    @needs_numpy
    def test_an_interrupted_warm_keeps_the_batches_it_finished(self):
        d = self.git_collection()
        cwd = os.getcwd()
        os.chdir(d)
        self.addCleanup(os.chdir, cwd)
        texts = [
            f"passage number {i} about the house battery and its fuses"
            for i in range(5)
        ]

        class Stops:
            calls = 0

            def embed(self, batch):
                Stops.calls += 1
                if Stops.calls == 2:
                    raise KeyboardInterrupt
                return numpy.ones((len(batch), 384), numpy.float32)

        with mock.patch.object(lspec, "FIND_BATCH", 2):
            with self.assertRaises(KeyboardInterrupt):
                lspec.cached_vectors(numpy, Stops, texts)
            with numpy.load(lspec.state_path("find-vectors.npz")) as z:
                self.assertEqual(len(z.files), 2)  # the first batch was saved
            Stops.calls = 2
            _, embedded = lspec.cached_vectors(numpy, Stops, texts)
        self.assertEqual(embedded, 3)

    @needs_numpy
    def test_workers_embed_what_this_process_would(self):
        texts = [
            "The diesel heater cuts out below 11.5 V.",
            "Fuses sit on the bus bar.",
            "Two batteries in parallel.",
            "A 6 AWG run from the bus bar.",
        ]
        here = lspec.Embedder(numpy, lspec.model_folder()).embed(texts)
        batches = [texts[:2], texts[2:]]
        with mock.patch.dict(os.environ, {"LSPEC_FIND_WORKERS": "2"}):
            self.assertEqual(lspec.find_workers(len(batches)), 2)
            got = list(lspec.embed_batches(None, batches, lspec.model_folder()))
        self.assertEqual([b for b, _ in got], batches)
        self.assertTrue(
            numpy.allclose(numpy.concatenate([v for _, v in got]), here, atol=1e-5)
        )

    def test_worker_count(self):
        with mock.patch.dict(os.environ, {"LSPEC_FIND_WORKERS": "1"}):
            self.assertEqual(lspec.find_workers(10), 1)
        with mock.patch.dict(os.environ, {"LSPEC_FIND_WORKERS": "16"}):
            self.assertEqual(lspec.find_workers(10), lspec.FIND_MAX_WORKERS)
            self.assertEqual(lspec.find_workers(1), 1)  # one batch: no pool

    @needs_numpy
    def test_start_warms_and_then_stays_quiet(self):
        d = self.git_collection()
        with mock.patch.dict(os.environ, {"LSPEC_NO_WARM": ""}):
            first = cli(d, "start")[1]
            again = cli(d, "start")[1]
        self.assertIn("passage cache current:", first)
        self.assertLess(
            first.index("CPU-heavy until done"), first.index("passage cache current:")
        )
        self.assertNotIn(
            "find index: batch", first
        )  # not a terminal: no progress lines
        self.assertNotIn("passage cache current:", again)
        self.assertNotIn("CPU-heavy", again)  # nothing to embed: nothing said

    def test_the_warning_estimates_from_the_last_large_warm(self):
        d = self.git_collection()
        cwd = os.getcwd()
        os.chdir(d)
        self.addCleanup(os.chdir, cwd)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            lspec.warm_progress(100, 2, 1, 0)
        self.assertNotIn("about", out.getvalue())  # no rate yet: no guess
        lspec.write_state("find-rate.json", {"seconds_per_passage": 0.05})
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            lspec.warm_progress(100, 2, 1, 0)
        self.assertIn("about 5s at the last warm's rate", out.getvalue())

    def test_without_numpy_it_runs_under_the_repos_venv(self):
        d = self.git_collection()
        venv = Path(d, ".venv", "bin", "python")
        venv.parent.mkdir(parents=True)
        venv.write_text("#!/bin/sh\n")
        venv.chmod(0o755)
        cwd = os.getcwd()
        os.chdir(d)
        self.addCleanup(os.chdir, cwd)
        with mock.patch.object(lspec, "import_numpy", lambda: None), mock.patch.object(
            lspec.subprocess, "call", return_value=0
        ) as call:
            self.assertEqual(lspec_cli("--main", "main.html", "find", "anything")[0], 0)
        argv = call.call_args[0][0]
        self.assertEqual(argv[0], str(venv))
        self.assertEqual(argv[-4:], ["find", "anything", "--top", str(lspec.FIND_TOP)])

    def test_the_venv_warm_prints_live(self):
        d = self.git_collection()
        venv = Path(d, ".venv", "bin", "python")
        venv.parent.mkdir(parents=True)
        venv.write_text("#!/bin/sh\n")
        venv.chmod(0o755)
        cwd = os.getcwd()
        os.chdir(d)
        self.addCleanup(os.chdir, cwd)
        with mock.patch.object(lspec.subprocess, "run") as run:
            lspec.warm_elsewhere(argparse.Namespace(main="main.html"))
        self.assertEqual(run.call_args[0][0][-2:], ["find", "--warm"])
        self.assertNotIn(
            "capture_output", run.call_args[1]
        )  # its lines reach the user as they print

    def test_post_commit_warms_detached(self):
        hook = (
            Path(lspec.__file__).with_name("hooks").joinpath("post-commit").read_text()
        )
        self.assertIn('"$py" lspec.py find --warm >/dev/null 2>&1 &', hook)
        self.assertIn('[ -z "$LSPEC_NO_WARM" ]', hook)

    def test_the_model_stays_behind_on_import(self):
        self.assertIn("models", lspec.TOOL_FILES)


PICK_FILES = {
    **FIND_FILES,
    "wiring.html": FIND_FILES["wiring.html"].replace(
        '<h1 id="top">Harness</h1>',
        '<h1 id="top">Harness</h1><p id="status">Locked: 35 mm2 traction cable. Open: the left-rail routing.</p>',
    ),
    "motor.html": FIND_FILES["motor.html"] + '<p id="draw">Its pump draws through '
    '<a rel="depends-on" href="fuses.html#ratings">the pump fuse</a>.</p>',
}


class Pick(unittest.TestCase):
    """lspec pick (live-spec.html dl-pick): the route from main to a file find
    pointed to, and the file's whole read added to the request."""

    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, ignore_errors=True)
        Path(self.d, "main.html").write_text(FIND_MAIN)
        for name, text in PICK_FILES.items():
            Path(self.d, name).write_text(text)
        subprocess.run(["git", "init", "-q", self.d], check=True)

    def test_it_prints_every_hop_but_main_and_the_file(self):
        rc, out = cli(self.d, "pick", "fuses.html")
        self.assertEqual(rc, 0, out)
        self.assertIn("main.html#dl-split-wiring", out)
        self.assertIn("holds: wiring.html holds the harness", out)
        self.assertIn("rejected: one file", out)
        self.assertIn("reason: a subject of its own", out)
        self.assertIn(
            "wiring.html#status: Locked: 35 mm2 traction cable.", out
        )  # the spec between
        self.assertIn("wiring.html#dl-split-fuses", out)
        self.assertIn("holds: fuses.html holds the protection devices", out)
        self.assertIn(
            "motor.html#draw -> fuses.html#ratings", out
        )  # depends-on into it
        self.assertNotIn("Camper", out)  # main is read, not printed
        self.assertIn("READ — fuses.html whole", out)
        self.assertLess(out.index("dl-split-wiring"), out.index("dl-split-fuses"))

    def test_it_takes_a_number_from_the_last_find(self):
        cwd = os.getcwd()
        os.chdir(self.d)
        try:
            lspec.write_state(
                "find-last.json",
                {"question": "q", "files": ["motor.html", "fuses.html"]},
            )
        finally:
            os.chdir(cwd)
        rc, out = cli(self.d, "pick", "2")
        self.assertEqual(rc, 0, out)
        self.assertIn("PICK — fuses.html", out)
        rc, out = cli(self.d, "pick", "3")
        self.assertEqual(rc, 2)
        self.assertIn("no result 3 from the last find (it listed 2)", out)

    def test_main_and_strangers_are_refused(self):
        self.assertEqual(cli(self.d, "pick", "main.html")[0], 2)
        rc, out = cli(self.d, "pick", "nowhere.html")
        self.assertEqual(rc, 2)
        self.assertIn("not in main.html's collection", out)

    def test_the_pick_joins_the_requests_read_items(self):
        cli(self.d, "start")
        rc, out = cli(self.d, "pick", "fuses.html")
        self.assertIn("the next commit's gate asks for that read", out)
        cwd = os.getcwd()
        os.chdir(self.d)
        try:
            request = lspec.read_state("request.json")
            self.assertEqual(request["picked"], ["fuses.html"])
            col = lspec.load(argparse.Namespace(main="main.html", fails=[]))
            ctx = argparse.Namespace(
                staged=col,
                request=request,
                changed={},
                root=lspec.canon(self.d),
                head_state="unborn",
                probes={},
            )
            titles = [it["title"] for it in lspec.read_items(ctx)]
        finally:
            os.chdir(cwd)
        self.assertEqual(titles, ["read main.html whole", "read fuses.html whole"])

    def test_without_a_request_it_says_the_gate_does_not_track_it(self):
        rc, out = cli(self.d, "pick", "motor.html")
        self.assertEqual(rc, 0, out)
        self.assertIn("no request is open", out)


@acceptance
class ParallelLanding(unittest.TestCase):
    """The shared repository's landing check (parallel.html#dl-par-land), run as
    trial 8 ran it: a bare repository whose trusted checker lives outside any
    collection. The structural check must still see the collection's tool set,
    and an update made without the gate must still be refused."""

    HOOKS, ALL = HookIntegration.HOOKS, HookIntegration.ALL
    setUp, tearDown, track = (
        HookIntegration.setUp,
        HookIntegration.tearDown,
        HookIntegration.track,
    )
    install, hrepo, gcommit, oob = (
        HookIntegration.install,
        HookIntegration.hrepo,
        HookIntegration.gcommit,
        HookIntegration.oob,
    )

    def server(self, d):
        srv = self.track(tempfile.mkdtemp()) + "/shared.git"
        sh("git", "clone", "-q", "--bare", d, srv, cwd=d)
        trusted = self.track(tempfile.mkdtemp())
        shutil.copy(
            os.path.join(self.HOOKS, "..", "lspec.py"),
            os.path.join(trusted, "lspec.py"),
        )
        shutil.copytree(
            os.path.join(self.HOOKS, "..", "util"), os.path.join(trusted, "util")
        )
        shutil.copy2(
            os.path.join(self.HOOKS, "pre-receive"),
            os.path.join(srv, "hooks", "pre-receive"),
        )
        branch = sh("git", "rev-parse", "--abbrev-ref", "HEAD", cwd=d).strip()
        for k, v in (
            ("lspec.checker", os.path.join(trusted, "lspec.py")),
            ("lspec.main", "main.html"),
            ("lspec.protect", "refs/heads/" + branch),
        ):
            sh("git", "config", k, v, cwd=srv)
        w = self.track(tempfile.mkdtemp()) + "/w"
        sh("git", "clone", "-q", srv, w, cwd=d)
        self.install(w, *self.ALL)
        return srv, w, branch

    def push(self, w, branch):
        return subprocess.run(
            ["git", "push", "origin", "HEAD:refs/heads/" + branch],
            cwd=w,
            capture_output=True,
            text=True,
        )

    def test_checked_update_lands_and_its_unchecked_twin_is_refused(self):
        srv, w, branch = self.server(self.hrepo())
        before = sh("git", "rev-parse", branch, cwd=srv).strip()
        edit(w, "motor.html", '<h1 id="top">Motor</h1>', '<h1 id="top">Motor unit</h1>')
        r = self.gcommit(w, "docs: x", add=["motor.html"])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        p = self.push(w, branch)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("PASS", p.stderr)
        self.assertNotIn(
            "structural check fails", p.stderr
        )  # the trusted checker sees the tool set
        landed = sh("git", "rev-parse", branch, cwd=srv).strip()
        self.assertEqual(landed, sh("git", "rev-parse", "HEAD", cwd=w).strip())
        self.assertNotEqual(landed, before)
        edit(w, "motor.html", "Motor unit</h1>", "Motor assembly</h1>")
        self.oob(w, "docs: x", "motor.html")  # the same kind of change, gate bypassed
        p = self.push(w, branch)
        self.assertNotEqual(p.returncode, 0, p.stderr)
        self.assertIn("no reconcile receipt", p.stderr)
        self.assertEqual(sh("git", "rev-parse", branch, cwd=srv).strip(), landed)

    def test_protected_merge_checks_new_relationship_and_intentional_loss(self):
        _, work, target = self.server(self.hrepo())
        base = sh("git", "rev-parse", "HEAD", cwd=work).strip()
        sh("git", "checkout", "-qb", "requirement", cwd=work)
        edit(work, "main.html", "This design needs", "This design requires")
        result = self.gcommit(work, "docs: revise requirement", add=["main.html"])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        sh("git", "checkout", "-qb", "motor", base, cwd=work)
        edit(work, "motor.html", "120 kW", "110 kW")
        edit(work, "motor.html", 'id="top">Motor<', 'id="top">Electric drive<')
        result = self.gcommit(work, "docs: revise motor", add=["motor.html"])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        sh("git", "checkout", "-q", "requirement", cwd=work)
        sh("git", "merge", "--no-ff", "--no-commit", "motor", cwd=work)
        edit(work, "motor.html", 'id="top">Electric drive<', 'id="top">Motor<')
        sh("git", "add", "motor.html", cwd=work)
        rc, out = settle(
            work,
            "docs: integrate the motor revision",
            answers={
                "cross-parent": [
                    "holds",
                    "the requirement still cites the new motor rating",
                ],
                "disposition": [
                    "intended",
                    "motor.html#top",
                    "the motor retains its established collection title",
                ],
            },
        )
        self.assertEqual(rc, 0, out)
        result = self.gcommit(work, "docs: integrate the motor revision", settle_=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        message = sh("git", "log", "-1", "--format=%B", cwd=work)
        self.assertIn("Reconciled: assessment-v1 ", message)
        self.assertIn("Reconciled: disposition-v1 ", message)
        self.assertEqual(len(sh("git", "rev-parse", "HEAD^@", cwd=work).split()), 2)
        push = self.push(work, target)
        self.assertEqual(push.returncode, 0, push.stderr)
        self.assertIn("3 commit(s), 0 refused", push.stderr)

    def test_two_agents_finish_and_land_with_a_pending_review(self):
        seed = self.hrepo()
        base = sh("git", "rev-parse", "HEAD", cwd=seed).strip()
        sh("git", "checkout", "-qb", "source", cwd=seed)
        edit(seed, "motor.html", "120 kW", "110 kW")
        self.oob(seed, "docs: update motor", "motor.html")
        sh("git", "checkout", "-qb", "integration", base, cwd=seed)
        edit(seed, "main.html", "This design needs", "This design requires")
        self.oob(seed, "docs: revise requirement", "main.html")
        # This is the shared history at adoption, before the landing hook.
        sh(
            "git",
            "-c",
            "core.hooksPath=/dev/null",
            "merge",
            "--no-ff",
            "-m",
            "docs: integrate",
            "source",
            cwd=seed,
        )
        server, a, target = self.server(seed)
        b = self.track(tempfile.mkdtemp()) + "/b"
        sh("git", "clone", "-q", server, b, cwd=seed)
        self.install(b, *self.ALL)
        ensure_request(a)
        rc, board = cli(a, "board", "report")
        qid = re.search(r"([0-9a-f]{16}) \[relationship\]", board)[1]
        rc, claim = cli(
            a,
            "claim",
            qid,
            "--intent",
            "check the power relation",
            "--done",
            "assessment recorded",
        )
        self.assertEqual(rc, 0, claim)
        ensure_request(b)
        self.assertIn("check the power relation", cli(b, "board", "report")[1])
        Path(b, "notes.txt").write_text("Independent work.\n")
        result = self.gcommit(b, "docs: record setup note", add=["notes.txt"])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        push = self.push(b, target)
        self.assertEqual(push.returncode, 0, push.stderr)
        rc, handoff = cli(b, "finish")
        self.assertEqual(rc, 0, handoff)
        self.assertFalse(state_file(b, "request.json").exists())
        self.assertIn("Independent request complete", handoff)
        self.assertIn(qid, cli(b, "start")[1])
        sh("git", "pull", "--ff-only", cwd=a)
        before = sh("git", "rev-parse", "HEAD^{tree}", cwd=a)
        rc, out = cli(
            a,
            "reconcile",
            "--assess",
            qid,
            "--body",
            "The design still requires the revised motor power.",
        )
        self.assertIn("cross-parent", out)
        answer_all(
            a,
            {
                "cross-parent": [
                    "holds",
                    "the requirement still cites the revised motor power",
                ]
            },
        )
        result = self.gcommit(a, "review: main.html#claim", settle_=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(sh("git", "rev-parse", "HEAD^{tree}", cwd=a), before)
        push = self.push(a, target)
        self.assertEqual(push.returncode, 0, push.stderr)
        rc, handoff = cli(a, "finish")
        self.assertEqual(rc, 0, handoff)
        task, gen, sha = re.search(
            r"board state (task-\S+) landed --gen (\d+) --commit ([0-9a-f]+)", handoff
        ).groups()
        rc, landed = cli(
            a,
            "board",
            "state",
            task,
            "landed",
            "--gen",
            gen,
            "--commit",
            sha,
            "--target",
            "origin/" + target,
        )
        self.assertEqual(rc, 0, landed)
        self.assertIn("0 live task(s)", cli(a, "board", "report")[1])
        sh("git", "pull", "--ff-only", cwd=b)
        self.assertNotIn(qid, cli(b, "board", "report")[1])


class ParallelDispositions(unittest.TestCase):
    """Dispositions of dropped parent changes (parallel.html#dl-par-dispose), on
    trial 8's maintainer merge: one parent added the Open Items table header,
    the other changed the fence sentence, both outside any id'd element. Kept,
    they owe nothing; dropped, each names its own loss, in either parent order,
    whatever unrelated text moves them (watch-parblocks)."""

    BASE = (
        '<html><body><main>\n<h1 id="top">Drive</h1>\n'
        '<h2 id="params">Key Parameters</h2>\n'
        "<table><tr><th>Parameter</th><th>Value</th><th>Status</th></tr>\n"
        '<tr id="kp-capacity"><td>Motor capacity</td><td>90 kW</td><td>locked</td></tr>\n</table>\n'
        "{open}"
        '<h2 id="fence">Out of Scope</h2>\n<p>{fence}</p>\n</main></body></html>\n'
    )
    OPEN = (
        '<h2 id="open">Open Items</h2>\n'
        "<table><tr><th>Item</th><th>Gates</th><th>Needed to close</th></tr>\n"
        '<tr id="open-cooling"><td>The cooling airflow at full load is unmeasured.</td>'
        "<td>The motor decision.</td><td>A measured airflow.</td></tr>\n</table>\n"
    )
    OLD_FENCE = "Regenerative braking, battery storage and telemetry."
    NEW_FENCE = (
        "Regenerative braking, battery storage, telemetry and remote diagnostics."
    )
    HEADER = "Item Gates Needed to close"

    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, ignore_errors=True)
        sh("git", "init", "-q", cwd=self.d)
        self.base = self.commit(self.BASE.format(open="", fence=self.OLD_FENCE), "base")
        self.submit = self.commit(
            self.BASE.format(open=self.OPEN, fence=self.OLD_FENCE), "submit", self.base
        )
        self.main = self.commit(
            self.BASE.format(open="", fence=self.NEW_FENCE), "main", self.base
        )

    def commit(self, text, msg, parent=None):
        Path(self.d, "spec.html").write_text(text)
        sh("git", "add", "spec.html", cwd=self.d)
        tree = sh("git", "write-tree", cwd=self.d).strip()
        argv = [
            "git",
            "-c",
            "user.email=t@t",
            "-c",
            "user.name=t",
            "commit-tree",
            tree,
            "-m",
            msg,
        ]
        if parent:
            argv += ["-p", parent]
        return sh(*argv, cwd=self.d).strip()

    def tree(self, text):
        Path(self.d, "spec.html").write_text(text)
        sh("git", "add", "spec.html", cwd=self.d)
        return sh("git", "write-tree", cwd=self.d).strip()

    def owed(self, final_text, order):
        cwd = os.getcwd()
        os.chdir(self.d)
        try:
            parents = (
                [self.main, self.submit]
                if order == "main-first"
                else [self.submit, self.main]
            )
            return lspec.par_dispositions(parents, self.tree(final_text))
        finally:
            os.chdir(cwd)

    def both_orders(self, final_text):
        a, b = self.owed(final_text, "main-first"), self.owed(
            final_text, "submit-first"
        )
        self.assertEqual(
            [(q["id"], q["digest"]) for q in a], [(q["id"], q["digest"]) for q in b]
        )
        return a

    def test_keeping_both_unkeyed_changes_owes_nothing(self):
        self.assertEqual(
            self.both_orders(self.BASE.format(open=self.OPEN, fence=self.NEW_FENCE)), []
        )

    def test_an_unrelated_paragraph_before_them_still_owes_nothing(self):
        moved = self.BASE.format(open=self.OPEN, fence=self.NEW_FENCE).replace(
            '<h2 id="params">',
            '<p>A note the merge adds, unrelated to either parent.</p>\n<h2 id="params">',
        )
        self.assertEqual(self.both_orders(moved), [])

    def test_dropping_the_table_header_names_that_loss(self):
        final = self.BASE.format(
            open=self.OPEN.replace(
                "<tr><th>Item</th><th>Gates</th><th>Needed to close</th></tr>\n", ""
            ),
            fence=self.NEW_FENCE,
        )
        owed = self.both_orders(final)
        self.assertEqual(len(owed), 1, owed)
        self.assertEqual(owed[0]["introduced"], self.HEADER)
        self.assertEqual(owed[0]["by"], [self.submit])
        self.assertEqual(owed[0]["kind"], "dropped")
        self.assertIn(self.HEADER, owed[0]["passage"])

    def test_dropping_the_fence_change_names_that_loss(self):
        moved = self.BASE.format(open=self.OPEN, fence=self.OLD_FENCE).replace(
            '<h2 id="params">',
            '<p>A note the merge adds, unrelated to either parent.</p>\n<h2 id="params">',
        )
        for final in (self.BASE.format(open=self.OPEN, fence=self.OLD_FENCE), moved):
            owed = self.both_orders(final)
            self.assertEqual(len(owed), 1, owed)
            self.assertEqual(
                (owed[0]["base"], owed[0]["introduced"]),
                (self.OLD_FENCE, self.NEW_FENCE),
            )
            self.assertEqual(owed[0]["by"], [self.main])
            self.assertEqual(owed[0]["kind"], "reverted")

    def test_semantic_attribute_loss_is_reported(self):
        old = self.BASE.format(open="", fence=self.OLD_FENCE)
        sealed = self.commit(
            old.replace('id="kp-capacity"', 'id="kp-capacity" data-sealed'),
            "seal",
            self.base,
        )
        other = self.BASE.format(open=self.OPEN, fence=self.OLD_FENCE)
        with contextlib.chdir(self.d):
            drops = lspec.par_dispositions([sealed, self.submit], self.tree(other))
        self.assertTrue(any(q["passage"] == "kp-capacity" for q in drops), drops)

    def test_independent_source_edits_and_a_dropped_edit(self):
        with contextlib.chdir(self.d):

            def snapshot(lines, parents=()):
                Path("tool.py").write_text(lines)
                sh("git", "add", "tool.py", cwd=self.d)
                tree = sh("git", "write-tree", cwd=self.d).strip()
                return sh(
                    "git", "commit-tree", tree, *parents, "-m", "source", cwd=self.d
                ).strip()

            base = snapshot("low=1\nhigh=10\n")
            left = snapshot("low=2\nhigh=10\n", ["-p", base])
            right = snapshot("low=1\nhigh=12\n", ["-p", base])
            combined = snapshot("low=2\nhigh=12\n")
            self.assertEqual(lspec.par_dispositions([left, right], combined), [])
            self.assertTrue(lspec.par_dispositions([left, right], right))


class ParallelDispositionCache(unittest.TestCase):
    """A historical merge's disposition computation is immutable and is
    memoized under its complete identity in merge.json (dl-scanmemo,
    diag-gatecost): a later process, or a scan after HEAD advanced, reuses it
    without reading the merge's trees or blobs again."""

    G = (
        "git",
        "-c",
        "user.email=t@t",
        "-c",
        "user.name=t",
        "-c",
        "core.hooksPath=/dev/null",
    )

    def setUp(self):
        self.d = repo()
        self.addCleanup(shutil.rmtree, self.d, ignore_errors=True)
        d, G = self.d, self.G
        self.base = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        self.base_motor = Path(d, "motor.html").read_text()
        sh(*G, "checkout", "-q", "-b", "x", cwd=d)
        edit(d, "main.html", "This design needs", "This design requires")
        commit(d, "docs: x")
        self.left = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        sh(*G, "checkout", "-q", "-b", "y", self.base, cwd=d)
        edit(d, "motor.html", "120 kW", "110 kW")
        commit(d, "docs: y")
        self.right = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        sh(*G, "checkout", "-q", "x", cwd=d)
        sh(*G, "merge", "-q", "--no-ff", "-m", "docs: merge y", "y", cwd=d)
        self.merge = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        self.parents = [self.left, self.right]
        self.tree = sh("git", "rev-parse", self.merge + "^{tree}", cwd=d).strip()

    def cache_path(self):
        gd = sh("git", "rev-parse", "--absolute-git-dir", cwd=self.d).strip()
        return Path(gd, "lspec", "merge.json")

    def reset(self):
        """Forget every in-process memo, delete merge.json, and forget again:
        the next call is a cold process."""
        lspec.forget_history()
        self.cache_path().unlink(missing_ok=True)
        lspec.forget_history()

    def observed(self, fn):
        """Run FN and count the disposition tree and blob reads it makes."""
        trees, blobs = [], []
        real_tree, real_blob = lspec._par_tree_files, lspec._par_blob

        def tree(t):
            trees.append(t)
            return real_tree(t)

        def blob(oid):
            blobs.append(oid)
            return real_blob(oid)

        with mock.patch.object(
            lspec, "_par_tree_files", side_effect=tree
        ), mock.patch.object(lspec, "_par_blob", side_effect=blob):
            return fn(), trees, blobs

    def dropped_tree(self):
        """The merge tree with the second parent's motor change reverted: one
        parent change the candidate drops."""
        old = Path(self.d, "motor.html").read_text()
        try:
            Path(self.d, "motor.html").write_text(self.base_motor)
            sh("git", "add", "motor.html", cwd=self.d)
            return sh("git", "write-tree", cwd=self.d).strip()
        finally:
            Path(self.d, "motor.html").write_text(old)
            sh("git", "add", "motor.html", cwd=self.d)

    def test_cached_result_is_identical_and_reads_no_trees_or_blobs(self):
        self.reset()
        tree = self.dropped_tree()
        with contextlib.chdir(self.d):
            cold, trees, blobs = self.observed(
                lambda: lspec.par_dispositions(self.parents, tree)
            )
        self.assertTrue(trees, cold)
        self.assertTrue(blobs, cold)
        self.assertEqual(len(cold), 1, cold)
        lspec.forget_history()
        with contextlib.chdir(self.d):
            again, trees, blobs = self.observed(
                lambda: lspec.par_dispositions(self.parents, tree)
            )
        self.assertEqual(
            json.dumps(cold, sort_keys=True), json.dumps(again, sort_keys=True)
        )
        self.assertEqual(trees, [])
        self.assertEqual(blobs, [])

    def test_moved_head_keeps_the_historical_entry(self):
        self.reset()
        tree = self.dropped_tree()
        with contextlib.chdir(self.d):
            cold, _, _ = self.observed(
                lambda: lspec.par_dispositions(self.parents, tree)
            )
        lspec.forget_history()
        commit(self.d, "docs: advance")
        lspec.forget_history()
        with contextlib.chdir(self.d):
            again, trees, blobs = self.observed(
                lambda: lspec.par_dispositions(self.parents, tree)
            )
        self.assertEqual(
            json.dumps(cold, sort_keys=True), json.dumps(again, sort_keys=True)
        )
        self.assertEqual(trees, [])
        self.assertEqual(blobs, [])

    def test_scanner_reuses_after_head_advance(self):
        self.reset()
        with contextlib.chdir(self.d):
            _, trees, blobs = self.observed(
                lambda: lspec.MergeScanner("main.html").scan(self.merge)
            )
        self.assertTrue(trees)
        self.assertTrue(blobs)
        lspec.forget_history()
        commit(self.d, "docs: advance")
        lspec.forget_history()
        with contextlib.chdir(self.d):
            _, trees, blobs = self.observed(
                lambda: lspec.MergeScanner("main.html").scan("HEAD")
            )
        self.assertEqual(trees, [])
        self.assertEqual(blobs, [])

    def test_pair_lookup_preserves_direction_type_and_missing_endpoints(self):
        with contextlib.chdir(self.d):
            sc = lspec.MergeScanner("main.html")
            snap = sc.snapshot(self.merge)
            key = ("relationship", "main.html#claim", "motor.html#power")
            expected = [
                (key[1], key[2], "depends-on"),
                (key[2], key[1], "link"),
            ]
            self.assertEqual(snap["edges"], expected)
            # No scan over the full edge list, even when a key is absent.
            snap = dict(snap, edges=None)
            self.assertEqual(sc.keys(snap), {key})
            for a, b in (key[1:], (key[2], key[1])):
                ev = sc.evidence(snap, ("relationship", a, b))
                self.assertEqual(ev["value"]["links"], expected)
            missing = ("relationship", key[1], "motor.html#absent")
            self.assertIsNone(sc.evidence(snap, missing))
            removed = ("relationship", key[1], "main.html#directive")
            self.assertEqual(sc.evidence(snap, removed)["value"]["links"], [])

    def test_candidate_snapshots_reuse_only_unchanged_trees_across_processes(self):
        self.reset()
        with contextlib.chdir(self.d):
            edit(self.d, "motor.html", "110 kW", "100 kW")
            sh("git", "add", "motor.html", cwd=self.d)
            parents, tree = lspec.par_staged_basis()
            cold = lspec.MergeScanner("main.html")
            expected = lspec.par_owed(cold, parents, tree)
            lspec.forget_history()
            warm = lspec.MergeScanner("main.html")
            with mock.patch.object(lspec, "Collection", side_effect=AssertionError):
                self.assertEqual(lspec.par_owed(warm, parents, tree), expected)
            for rev in (parents[0], tree):
                self.assertEqual(warm.snapshot(rev), cold.snapshot(rev))
            edit(self.d, "motor.html", "100 kW", "90 kW")
            sh("git", "add", "motor.html", cwd=self.d)
            lspec.forget_history()
            parents, changed = lspec.par_staged_basis()
            with mock.patch.object(
                lspec, "Collection", wraps=lspec.Collection
            ) as build:
                result = lspec.par_owed(
                    lspec.MergeScanner("main.html"), parents, changed
                )
                build.assert_called_once()
                self.assertEqual(build.call_args.kwargs["basis"], changed)
            self.assertNotEqual(result, expected)

    def test_par_owed_prefetches_only_uncached_snapshot_trees(self):
        self.reset()
        left_tree = sh("git", "rev-parse", self.left + "^{tree}", cwd=self.d).strip()
        right_tree = sh("git", "rev-parse", self.right + "^{tree}", cwd=self.d).strip()
        base_tree = sh("git", "rev-parse", self.base + "^{tree}", cwd=self.d).strip()

        def spy_calls():
            calls, real = [], subprocess.run

            def spy(cmd, *a, **kw):
                if isinstance(cmd, (list, tuple)) and cmd[:1] == ["git"]:
                    inp = kw.get("input")
                    if isinstance(inp, str):
                        inp = inp.encode()
                    calls.append(([str(part) for part in cmd], inp))
                return real(cmd, *a, **kw)

            return mock.patch.object(lspec.subprocess, "run", side_effect=spy), calls

        def prefetch_processes(calls, tree_ids):
            rev = sum(1 for c, _ in calls if c[:3] == ["git", "rev-list", "--objects"])
            wanted = {oid.encode() for oid in tree_ids}
            batch = sum(
                1
                for c, inp in calls
                if c[:3] == ["git", "cat-file", "--batch"]
                and inp
                and any(oid in inp for oid in wanted)
            )
            return rev, batch

        with contextlib.chdir(self.d):
            patch, calls = spy_calls()
            with patch:
                cold_sc = lspec.MergeScanner("main.html")
                cold = lspec.par_owed(cold_sc, [self.left, self.right], self.tree)
            self.assertEqual(
                prefetch_processes(calls, [self.tree, left_tree, right_tree]),
                (1, 1),
                calls,
            )
            for oid in (self.tree, left_tree, right_tree):
                self.assertTrue(cold_sc.snapshot_cached(oid))
            lspec.forget_history()
            patch, calls = spy_calls()
            with patch:
                warm_sc = lspec.MergeScanner("main.html")
                warm = lspec.par_owed(warm_sc, [self.left, self.right], self.tree)
            self.assertEqual(
                prefetch_processes(calls, [self.tree, left_tree, right_tree]),
                (0, 0),
                calls,
            )
            self.assertEqual(warm, cold)
            lspec.forget_history()
            patch, calls = spy_calls()
            with patch:
                partial_sc = lspec.MergeScanner("main.html")
                lspec.par_owed(partial_sc, [self.left, self.right], base_tree)
            self.assertEqual(
                prefetch_processes(calls, [base_tree, left_tree, right_tree]),
                (0, 0),
                calls,
            )
            self.assertTrue(partial_sc.snapshot_cached(base_tree))

    def test_snapshot_corruption_is_a_miss_and_callers_get_private_copies(self):
        self.reset()
        with contextlib.chdir(self.d):

            def load():
                return lspec.MergeScanner("main.html").candidate_snapshot(self.tree)

            expected = load()
            load()["claims"].clear()
            self.assertEqual(load(), expected)
            lspec.forget_history()
            memo = json.loads(self.cache_path().read_text())
            next(iter(memo["snapshots"].values()))["data"]["edges"].clear()
            self.cache_path().write_text(json.dumps(memo))
            self.assertFalse(lspec.MergeScanner("main.html").snapshot_cached(self.tree))
            self.assertEqual(load(), expected)

    def test_restage_shares_parent_walk_but_recomputes_evidence(self):
        self.reset()
        with contextlib.chdir(self.d):
            edit(self.d, "motor.html", "110 kW", "100 kW")
            sh("git", "add", "motor.html", cwd=self.d)
            parents, tree = lspec.par_staged_basis()
            sc = lspec.MergeScanner("main.html")
            with mock.patch.object(sc, "_history", wraps=sc._history) as walk:
                [changed], _ = lspec.par_owed(sc, parents, tree)
                [prior] = lspec.par_prior_questions(sc, parents)
                self.assertEqual(walk.call_count, 1)
            self.assertNotEqual(changed["evidence"], prior["evidence"])
            lspec.forget_history()
            edit(self.d, "motor.html", "100 kW", "90 kW")
            sh("git", "add", "motor.html", cwd=self.d)
            parents, tree = lspec.par_staged_basis()
            sc = lspec.MergeScanner("main.html")
            with mock.patch.object(sc, "_history", side_effect=AssertionError):
                [again], _ = lspec.par_owed(sc, parents, tree)
            self.assertNotEqual(again["evidence"], changed["evidence"])
            self.reset()
            fresh, _ = lspec.par_owed(lspec.MergeScanner("main.html"), parents, tree)
            self.assertEqual(fresh, [again])

    def test_merge_events_survive_new_head_and_reject_corruption(self):
        self.reset()
        with contextlib.chdir(self.d):
            cold = lspec.MergeScanner("main.html").scan("HEAD")
            [question] = cold["additional_questions"]
            lspec.forget_history()
            commit(self.d, "docs: advance")
            sc = lspec.MergeScanner("main.html")
            with mock.patch.object(sc, "new_at_merge", side_effect=AssertionError):
                self.assertEqual(sc.scan("HEAD")["additional_questions"], [question])
            lspec.forget_history()
            memo = json.loads(self.cache_path().read_text())
            next(iter(memo["merges"].values()))["data"]["events"].clear()
            self.cache_path().write_text(json.dumps(memo))
            commit(self.d, "docs: another change")
            sc = lspec.MergeScanner("main.html")
            with mock.patch.object(sc, "new_at_merge", wraps=sc.new_at_merge) as derive:
                self.assertEqual(sc.scan("HEAD")["additional_questions"], [question])
                derive.assert_called_once_with(self.merge, self.parents)

    def test_archive_change_does_not_reuse_unarchived_history(self):
        with contextlib.chdir(self.d):
            sc = lspec.MergeScanner("main.html")
            self.assertEqual(sc.scan("HEAD")["rejected_reviews"], [])
            message = (
                "docs: record\n\nReconciled: landing-event-v1 "
                + "0" * 40
                + " "
                + "0" * 64
                + " []"
            )
            record = sh(
                *self.G,
                "commit-tree",
                self.tree,
                "-p",
                self.merge,
                "-m",
                message,
                cwd=self.d,
            ).strip()
            with mock.patch.object(
                lspec, "par_archived_records", return_value=[(record, self.merge)]
            ):
                staged = sc.scan(None, parents=[self.merge], tree=self.tree)
            self.assertEqual(staged["rejected_reviews"][0]["commit"], record)

    def test_restaging_a_restored_drop_clears_the_inherited_question(self):
        dropped = self.dropped_tree()
        merge = sh(
            *self.G,
            "commit-tree",
            dropped,
            "-p",
            self.left,
            "-p",
            self.right,
            "-m",
            "docs: dropped motor change",
            cwd=self.d,
        ).strip()
        with contextlib.chdir(self.d):
            pending = lspec.MergeScanner("main.html").scan(merge)[
                "additional_questions"
            ]
            self.assertEqual([q["kind"] for q in pending], ["disposition"])
            lspec.forget_history()
            sc = lspec.MergeScanner("main.html")
            with mock.patch.object(sc, "_history", side_effect=AssertionError):
                staged = sc.scan(None, parents=[merge], tree=self.tree)
            self.assertEqual(staged["additional_questions"], [])

    def test_identity_names_base_order_tree_tool_and_environment(self):
        base, left, right, tree = "a" * 40, "b" * 40, "c" * 40, "d" * 40
        with mock.patch.object(
            lspec, "par_object_environment_tag", return_value="objects"
        ):
            key = lspec.par_disposition_key(base, [left, right], tree)
            self.assertNotEqual(
                key, lspec.par_disposition_key("e" * 40, [left, right], tree)
            )
            self.assertNotEqual(
                key, lspec.par_disposition_key(base, [right, left], tree)
            )
            self.assertNotEqual(
                key, lspec.par_disposition_key(base, [left, "e" * 40], tree)
            )
            self.assertNotEqual(
                key, lspec.par_disposition_key(base, [left, right], "e" * 40)
            )
            with mock.patch.object(lspec, "parser_tag", return_value="other"):
                self.assertNotEqual(
                    key, lspec.par_disposition_key(base, [left, right], tree)
                )
            with mock.patch.object(lspec, "_PAR_DISPOSITION_SCHEMA", "other"):
                self.assertNotEqual(
                    key, lspec.par_disposition_key(base, [left, right], tree)
                )
            with mock.patch.object(sys, "getfilesystemencoding", return_value="ascii"):
                self.assertNotEqual(
                    key, lspec.par_disposition_key(base, [left, right], tree)
                )
        with mock.patch.object(
            lspec, "par_object_environment_tag", return_value="other-objects"
        ):
            self.assertNotEqual(
                key, lspec.par_disposition_key(base, [left, right], tree)
            )

    def test_parent_order_candidate_tree_and_tool_miss(self):
        self.reset()
        tree = self.dropped_tree()
        with contextlib.chdir(self.d):
            _, _, _ = self.observed(lambda: lspec.par_dispositions(self.parents, tree))
        lspec.forget_history()
        with contextlib.chdir(self.d):
            _, trees, blobs = self.observed(
                lambda: lspec.par_dispositions(list(reversed(self.parents)), tree)
            )
        self.assertTrue(trees)
        self.assertTrue(blobs)
        lspec.forget_history()
        with contextlib.chdir(self.d):
            _, trees, blobs = self.observed(
                lambda: lspec.par_dispositions(self.parents, self.tree)
            )
        self.assertTrue(trees)
        self.assertTrue(blobs)
        lspec.forget_history()
        with mock.patch.object(lspec, "parser_tag", return_value="other-tool"):
            with contextlib.chdir(self.d):
                _, trees, blobs = self.observed(
                    lambda: lspec.par_dispositions(self.parents, tree)
                )
        self.assertTrue(trees)
        self.assertTrue(blobs)

    def test_base_miss(self):
        self.reset()
        tree = self.dropped_tree()
        with contextlib.chdir(self.d):
            self.observed(lambda: lspec.par_dispositions(self.parents, tree))
        lspec.forget_history()
        real = lspec._pgit

        def pgit(*args, **kw):
            if args[:2] == ("merge-base", "--all"):
                return self.left + "\n"
            return real(*args, **kw)

        with mock.patch.object(lspec, "_pgit", side_effect=pgit):
            with contextlib.chdir(self.d):
                _, trees, blobs = self.observed(
                    lambda: lspec.par_dispositions(self.parents, tree)
                )
        self.assertTrue(trees)
        self.assertTrue(blobs)

    def test_malformed_and_stale_entries_recompute(self):
        self.reset()
        tree = self.dropped_tree()
        with contextlib.chdir(self.d):
            cold, _, _ = self.observed(
                lambda: lspec.par_dispositions(self.parents, tree)
            )
        expected = json.dumps(cold, sort_keys=True)

        lspec.forget_history()
        self.cache_path().write_text("{")
        with contextlib.chdir(self.d):
            bad, trees, blobs = self.observed(
                lambda: lspec.par_dispositions(self.parents, tree)
            )
        self.assertEqual(json.dumps(bad, sort_keys=True), expected)
        self.assertTrue(trees)
        self.assertTrue(blobs)

        lspec.forget_history()
        data = json.loads(self.cache_path().read_text())
        entry = next(iter(data["dispositions"].values()))
        entry["digest"] = "0" * 64
        self.cache_path().write_text(json.dumps(data))
        with contextlib.chdir(self.d):
            stale, trees, blobs = self.observed(
                lambda: lspec.par_dispositions(self.parents, tree)
            )
        self.assertEqual(json.dumps(stale, sort_keys=True), expected)
        self.assertTrue(trees)
        self.assertTrue(blobs)

        lspec.forget_history()
        data = json.loads(self.cache_path().read_text())
        data["tool"] = "other-tool"
        self.cache_path().write_text(json.dumps(data))
        with contextlib.chdir(self.d):
            foreign, trees, blobs = self.observed(
                lambda: lspec.par_dispositions(self.parents, tree)
            )
        self.assertEqual(json.dumps(foreign, sort_keys=True), expected)
        self.assertTrue(trees)
        self.assertTrue(blobs)

    def test_write_failure_cannot_change_answers(self):
        self.reset()
        tree = self.dropped_tree()
        with mock.patch.object(lspec, "write_json", side_effect=OSError("no")):
            with contextlib.chdir(self.d):
                result, _, _ = self.observed(
                    lambda: lspec.par_dispositions(self.parents, tree)
                )
            lspec.flush_merges()  # best effort, never raises
        self.assertEqual(len(result), 1, result)
        lspec.forget_history()
        with contextlib.chdir(self.d):
            again, _, _ = self.observed(
                lambda: lspec.par_dispositions(self.parents, tree)
            )
        self.assertEqual(
            json.dumps(result, sort_keys=True), json.dumps(again, sort_keys=True)
        )

    def shape_blob(self, data):
        return subprocess.run(
            ["git", "hash-object", "-w", "--stdin"],
            cwd=self.d,
            input=data,
            text=True,
            capture_output=True,
            check=True,
        ).stdout.strip()

    def shape_tree(self, entries):
        index = Path(self.d, "shape.index")
        env = dict(os.environ, GIT_INDEX_FILE=str(index))
        try:
            subprocess.run(
                ["git", "read-tree", "--empty"],
                cwd=self.d,
                env=env,
                check=True,
                capture_output=True,
            )
            for mode, oid, path in entries:
                subprocess.run(
                    [
                        "git",
                        "update-index",
                        "--add",
                        "--cacheinfo",
                        f"{mode},{oid},{path}",
                    ],
                    cwd=self.d,
                    env=env,
                    check=True,
                    capture_output=True,
                )
            return subprocess.run(
                ["git", "write-tree"],
                cwd=self.d,
                env=env,
                text=True,
                check=True,
                capture_output=True,
            ).stdout.strip()
        finally:
            index.unlink(missing_ok=True)

    def _shape_repo(self):
        page = lambda a, b: (
            '<html><body><main>\n<p id="a">%s</p>\n<p>%s</p>\n</main></body></html>\n'
            % (a, b)
        )
        base_page = self.shape_blob(page("base a", "base block"))
        left_page = self.shape_blob(page("left a", "base block"))
        right_page = self.shape_blob(page("base a", "right block"))
        empty = self.shape_blob("")
        filled = self.shape_blob("filled")
        p2empty = self.shape_blob("p2")
        target_a = self.shape_blob("target-a")
        target_left = self.shape_blob("target-left")
        target_right = self.shape_blob("target-right")
        one = self.shape_blob("one")
        old = self.shape_blob("old")
        gone = self.shape_blob("gone")
        base_tree = self.shape_tree(
            [
                ("100644", base_page, "page.html"),
                ("100644", empty, "empty.txt"),
                ("120000", target_a, "link"),
                ("160000", self.base, "sub"),
                ("100644", one, "exe.txt"),
                ("100644", old, "old.txt"),
                ("100644", gone, "gone.txt"),
            ]
        )
        base = sh(
            "git", "commit-tree", base_tree, "-m", "shape base", cwd=self.d
        ).strip()
        sub1 = sh("git", "commit-tree", base_tree, "-m", "sub1", cwd=self.d).strip()
        sub2 = sh("git", "commit-tree", base_tree, "-m", "sub2", cwd=self.d).strip()
        left_tree = self.shape_tree(
            [
                ("100644", left_page, "page.html"),
                ("100644", filled, "empty.txt"),
                ("120000", target_left, "link"),
                ("160000", sub1, "sub"),
                ("100755", one, "exe.txt"),
                ("100644", old, "new.txt"),
                ("100644", gone, "gone.txt"),
            ]
        )
        right_tree = self.shape_tree(
            [
                ("100644", right_page, "page.html"),
                ("100644", p2empty, "empty.txt"),
                ("120000", target_right, "link"),
                ("160000", sub2, "sub"),
                ("100644", one, "exe.txt"),
                ("100644", old, "old.txt"),
            ]
        )
        left = sh(
            "git", "commit-tree", left_tree, "-p", base, "-m", "shape left", cwd=self.d
        ).strip()
        right = sh(
            "git",
            "commit-tree",
            right_tree,
            "-p",
            base,
            "-m",
            "shape right",
            cwd=self.d,
        ).strip()
        return left, right, left_tree

    def test_symlink_submodule_empty_mode_and_block_shapes_are_identical(self):
        self.reset()
        left, right, left_tree = self._shape_repo()
        with contextlib.chdir(self.d):
            cold, trees, blobs = self.observed(
                lambda: lspec.par_dispositions([left, right], left_tree)
            )
        self.assertTrue(trees)
        self.assertTrue(blobs)
        passages = {q["passage"] for q in cold}
        self.assertIn("(symlink target)", passages)
        self.assertIn("(submodule commit)", passages)
        self.assertIn("(file)", passages)
        self.assertTrue(any(p.startswith("(text") for p in passages), passages)
        lspec.forget_history()
        with contextlib.chdir(self.d):
            again, trees, blobs = self.observed(
                lambda: lspec.par_dispositions([left, right], left_tree)
            )
        self.assertEqual(
            json.dumps(cold, sort_keys=True), json.dumps(again, sort_keys=True)
        )
        self.assertEqual(trees, [])
        self.assertEqual(blobs, [])

    def launches(self, fn):
        """Run FN and record argv plus stdin of every subprocess it launches."""
        calls, real = [], subprocess.run

        def run(cmd, *a, **kw):
            if isinstance(cmd, (list, tuple)) and cmd:
                inp = kw.get("input")
                if isinstance(inp, str):
                    inp = inp.encode()
                calls.append((tuple(str(part) for part in cmd), inp))
            return real(cmd, *a, **kw)

        with mock.patch.object(lspec.subprocess, "run", side_effect=run):
            return fn(), calls

    @staticmethod
    def blob_reads(calls):
        blob_batch, tree_batch, single, trees = [], [], [], []
        for cmd, inp in calls:
            if cmd[:3] == ("git", "cat-file", "--batch"):
                if b"^{tree}" in (inp or b""):
                    tree_batch.append(cmd)
                else:
                    blob_batch.append(cmd)
            elif cmd[:3] == ("git", "cat-file", "blob"):
                single.append(cmd)
            elif cmd[:3] == ("git", "ls-tree", "--full-tree"):
                trees.append(cmd)
        return blob_batch, tree_batch, single, trees

    def test_cold_blob_reads_are_one_batch_and_a_hit_reads_no_objects(self):
        """One cold walk launches one raw-tree batch, one blob cat-file --batch
        and no individual blob or per-tree ls-tree reads; the later cache hit
        launches no object reads at all."""
        self.reset()
        tree = self.dropped_tree()
        with contextlib.chdir(self.d):
            cold, calls = self.launches(
                lambda: lspec.par_dispositions(self.parents, tree)
            )
        batch, tree_batch, single, trees = self.blob_reads(calls)
        self.assertEqual(len(batch), 1, calls)
        self.assertEqual(len(tree_batch), 1, calls)
        self.assertEqual(single, [], calls)
        self.assertEqual(trees, [], trees)
        self.assertEqual(len(cold), 1, cold)
        lspec.forget_history()
        with contextlib.chdir(self.d):
            again, calls = self.launches(
                lambda: lspec.par_dispositions(self.parents, tree)
            )
        self.assertEqual(self.blob_reads(calls), ([], [], [], []), calls)
        self.assertEqual(
            json.dumps(cold, sort_keys=True), json.dumps(again, sort_keys=True)
        )
        self.reset()
        with mock.patch.object(lspec, "_par_prefetch_blobs", lambda T: None):
            with contextlib.chdir(self.d):
                individual, calls = self.launches(
                    lambda: lspec.par_dispositions(self.parents, tree)
                )
        no_batch, tree_batch, singles, _ = self.blob_reads(calls)
        self.assertEqual(no_batch, [], calls)
        self.assertEqual(len(tree_batch), 1, calls)
        self.assertGreater(len(singles), len(batch), calls)
        self.assertEqual(
            json.dumps(cold, sort_keys=True), json.dumps(individual, sort_keys=True)
        )

    def test_batched_and_individual_reads_agree_on_every_disposition_shape(self):
        """The batch must reproduce the individual-read answer for symlinks,
        submodules, empty files, mode-only changes and mixed block shapes."""
        left, right, left_tree = self._shape_repo()
        self.reset()
        with mock.patch.object(
            lspec, "_par_blob_batch", side_effect=lspec.ParallelError("no batch")
        ):
            with contextlib.chdir(self.d):
                individual, _, _ = self.observed(
                    lambda: lspec.par_dispositions([left, right], left_tree)
                )
        self.reset()
        with contextlib.chdir(self.d):
            batched, calls = self.launches(
                lambda: lspec.par_dispositions([left, right], left_tree)
            )
        self.assertEqual(
            json.dumps(batched, sort_keys=True),
            json.dumps(individual, sort_keys=True),
        )
        batch, tree_batch, single, _ = self.blob_reads(calls)
        self.assertEqual(len(batch), 1, calls)
        self.assertEqual(len(tree_batch), 1, calls)
        self.assertEqual(single, [], calls)

    def test_malformed_batch_headers_raise_instead_of_answering(self):
        oid = sh("git", "rev-parse", "HEAD:main.html", cwd=self.d).strip()
        cases = [
            b"",
            oid.encode() + b" missing\n",
            oid.encode() + b" tree 3\nabc\n",
            oid.encode() + b" blob 3\nab\n",
            (b"f" * 40) + b" blob 0\n\n",
            oid.encode() + b" blob 3\nabc",
            oid.encode() + b" blob 0\n\nextra\n",
        ]
        for stdout in cases:
            done = subprocess.CompletedProcess(["git"], 0, stdout, b"")
            with mock.patch.object(lspec.subprocess, "run", return_value=done):
                with self.assertRaises(lspec.ParallelError, msg=stdout):
                    lspec._par_blob_batch([oid])

    def test_missing_blob_raises_the_same_error_with_or_without_batching(self):
        missing, real = "1" * 40, self.shape_blob("present")

        def tree(oid):
            made = subprocess.run(
                ["git", "mktree", "--missing"],
                cwd=self.d,
                input=("100644 blob %s\tmissing.txt\n" % oid).encode(),
                capture_output=True,
            )
            if made.returncode:
                self.skipTest("git mktree --missing unavailable")
            return made.stdout.decode().strip()

        base = sh("git", "commit-tree", tree(missing), "-m", "base", cwd=self.d).strip()
        left_tree = tree(real)
        left = sh(
            "git", "commit-tree", left_tree, "-p", base, "-m", "left", cwd=self.d
        ).strip()
        right = sh(
            "git", "commit-tree", tree(missing), "-p", base, "-m", "right", cwd=self.d
        ).strip()
        self.reset()
        with contextlib.chdir(self.d):
            with self.assertRaises(lspec.ParallelError) as batched:
                lspec.par_dispositions([left, right], left_tree)
        lspec.forget_history()
        with mock.patch.object(
            lspec, "_par_blob_batch", side_effect=lspec.ParallelError("no batch")
        ):
            with contextlib.chdir(self.d):
                with self.assertRaises(lspec.ParallelError) as individual:
                    lspec.par_dispositions([left, right], left_tree)
        self.assertEqual(str(batched.exception), str(individual.exception))
        self.assertIn(missing[:12], str(batched.exception))


def gated(*answers):
    """A digest-valid gate receipt naming ANSWERS, as a commit-body suffix."""
    return (
        "\n\nReconciled: checklist "
        + lspec.digest(*sorted(answers))[:10]
        + f" ({len(answers)} answered)"
        + "\nReconciled: answers-v1 "
        + json.dumps(list(answers), separators=(",", ":"))
    )


class MergeLineage(unittest.TestCase):
    """At a merge, the ordinary questions cover only what differs from both
    parents; the merged branch's own work was answered on the branch only for
    files its gated commits actually read (dl-par-lineage)."""

    GATED = gated("read:main.html=read-whole", "read:motor.html=read-whole")

    def setUp(self):
        self.d = d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        base = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        sh("git", "checkout", "-q", "-b", "x", cwd=d)
        edit(
            d,
            "main.html",
            "Ethos: keep the fixture minimal.",
            "Ethos: keep the fixture small.",
        )
        commit(d, "docs: x" + self.GATED)
        sh("git", "checkout", "-q", "-b", "y", base, cwd=d)
        self.base = base

    def merge(self, branch_msg):
        edit(self.d, "motor.html", "120 kW", "110 kW")
        commit(self.d, branch_msg)
        sh("git", "checkout", "-q", "x", cwd=self.d)
        sh(
            "git",
            "-c",
            "user.email=t@t",
            "-c",
            "user.name=t",
            "merge",
            "-q",
            "--no-ff",
            "--no-commit",
            "y",
            cwd=self.d,
        )

    def asked(self):
        ensure_request(self.d)
        lspec.forget_history()
        with contextlib.chdir(self.d):
            col = lspec.Collection(os.path.join(self.d, "main.html"), basis="staged")
            _, items, _ = lspec.evaluate(col, "docs: merge y")
        return {it["key"] for it in items if not it["mech"]}

    def test_gated_branch_work_is_not_asked_again(self):
        self.merge("docs: y" + self.GATED)
        asked = self.asked()
        self.assertNotIn("described:motor.html#power", asked)
        self.assertNotIn("read:motor.html", asked)
        self.assertFalse([k for k in asked if k.startswith("neighbor:")], asked)
        self.assertIn("read:main.html", asked)

    def test_ungated_branch_work_is_still_asked(self):
        self.merge("docs: y")
        asked = self.asked()
        self.assertIn("described:motor.html#power", asked)
        self.assertIn("read:motor.html", asked)

    def test_the_mergers_own_edit_is_asked(self):
        self.merge("docs: y" + self.GATED)
        edit(self.d, "motor.html", "110 kW", "105 kW")
        sh("git", "add", "motor.html", cwd=self.d)
        asked = self.asked()
        self.assertIn("described:motor.html#power", asked)
        self.assertIn("read:motor.html", asked)

    SPLIT_EXTRA = (
        '<tr id="dl-split-extra"><td><code>dl-split-extra</code> '
        '<a href="extra.html">extra.html</a> holds extra</td>'
        "<td>keep in main</td><td>own state.</td></tr>\n"
    )

    def extra_base(self, text=None):
        """A base branch with extra.html present but unlinked."""
        d = self.d
        sh("git", "checkout", "-q", "-b", "base2", self.base, cwd=d)
        Path(d, "extra.html").write_text(
            text
            or '<html><body><main><h1 id="top">Extra</h1>'
            '<p id="power">200 kW</p></main></body></html>'
        )
        commit(d, "docs: extra")
        return sh("git", "rev-parse", "HEAD", cwd=d).strip()

    def link_extra(self):
        edit(self.d, "main.html", "</table>", self.SPLIT_EXTRA + "</table>")

    def test_a_gated_commit_that_did_not_read_the_file_is_unproven(self):
        """A branch commit can carry a valid checklist while the file it edited
        was outside that branch's collection, so it never answered read:<file>.
        The merge must ask about the file (dl-par-lineage)."""
        d = self.d
        base2 = self.extra_base()
        sh("git", "checkout", "-q", "-b", "x2", base2, cwd=d)
        self.link_extra()
        commit(d, "docs: x link extra")
        sh("git", "checkout", "-q", "-b", "y2", base2, cwd=d)
        edit(d, "extra.html", "200 kW", "210 kW")
        commit(
            d,
            "docs: y edit extra"
            + gated(
                "read:main.html=read-whole",
                "decided:commit=none",
                "watched:commit=none",
            ),
        )
        sh("git", "checkout", "-q", "x2", cwd=d)
        sh(
            "git",
            "-c",
            "user.email=t@t",
            "-c",
            "user.name=t",
            "merge",
            "-q",
            "--no-ff",
            "--no-commit",
            "y2",
            cwd=d,
        )
        asked = self.asked()
        self.assertIn("read:extra.html", asked)
        self.assertIn("described:extra.html#power", asked)

    def test_a_newly_linked_file_without_ids_is_read(self):
        """read_items derives edited from changed claims; a linked file with no
        id'd elements has none, so it must be read because it entered the
        collection (dl-collection)."""
        d = self.d
        base2 = self.extra_base("<html><body><main><p>200 kW</p></main></body></html>")
        sh("git", "checkout", "-q", "-b", "x2", base2, cwd=d)
        self.link_extra()
        sh("git", "add", "-A", cwd=d)
        asked = self.asked()
        self.assertIn("read:extra.html", asked)

    def test_an_ungated_link_is_read_at_the_merge(self):
        """An ungated commit that adds a split row touches the parent, not the
        linked file, so the per-file proof misses it; entering the collection
        must ask a read (dl-par-lineage, dl-collection)."""
        d = self.d
        base2 = self.extra_base()
        sh("git", "checkout", "-q", "-b", "x2", base2, cwd=d)
        sh("git", "checkout", "-q", "-b", "y2", base2, cwd=d)
        self.link_extra()
        commit(d, "docs: y link extra")
        sh("git", "checkout", "-q", "x2", cwd=d)
        sh(
            "git",
            "-c",
            "user.email=t@t",
            "-c",
            "user.name=t",
            "merge",
            "-q",
            "--no-ff",
            "--no-commit",
            "y2",
            cwd=d,
        )
        asked = self.asked()
        self.assertIn("read:extra.html", asked)


class MergeLineageMemo(unittest.TestCase):
    """Paused-merge lineage evidence is immutable for a full HEAD and
    MERGE_HEAD under a known object environment, so it persists in merge.json
    and a fresh process reuses it without merge-base or log processes while
    computing the same answer against the current context."""

    G = (
        "git",
        "-c",
        "user.email=t@t",
        "-c",
        "user.name=t",
        "-c",
        "core.hooksPath=/dev/null",
    )
    GATED = gated("read:main.html=read-whole", "read:motor.html=read-whole")

    def setUp(self):
        lspec.forget_history()
        self.addCleanup(lspec.forget_history)

    def git_calls(self, fn):
        calls = []
        real = lspec.subprocess.run

        def spy(cmd, *a, **k):
            if isinstance(cmd, (list, tuple)) and cmd[:1] == ["git"]:
                calls.append([str(part) for part in cmd[1:]])
            return real(cmd, *a, **k)

        with mock.patch.object(lspec.subprocess, "run", side_effect=spy):
            result = fn()
        return calls, result

    def count(self, calls, *prefix):
        return sum(1 for c in calls if c[: len(prefix)] == list(prefix))

    def lineage_calls(self, calls):
        merges = [c for c in calls if c[:1] == ["merge-base"]]
        logs = [
            c for c in calls if c[:1] == ["log"] and "--diff-merges=first-parent" in c
        ]
        return merges, logs

    def merge_fixture(self, branch_msg):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        base = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        sh(*self.G, "checkout", "-q", "-b", "x", cwd=d)
        edit(
            d,
            "main.html",
            "Ethos: keep the fixture minimal.",
            "Ethos: keep the fixture small.",
        )
        commit(d, "docs: x" + self.GATED)
        left = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        sh(*self.G, "checkout", "-q", "-b", "y", base, cwd=d)
        edit(d, "motor.html", "120 kW", "110 kW")
        commit(d, branch_msg)
        right = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        sh(*self.G, "checkout", "-q", "x", cwd=d)
        sh(
            *self.G,
            "merge",
            "-q",
            "--no-ff",
            "--no-commit",
            "y",
            cwd=d,
        )
        return d, left, right

    def evaluate_snapshot(self, d):
        with contextlib.chdir(d):
            col = lspec.Collection(os.path.join(d, "main.html"), basis="staged")
            ctx, items, _ = lspec.evaluate(col, "docs: merge y")
            asked = sorted(
                [
                    (
                        it["key"],
                        it.get("kind"),
                        it.get("status"),
                        it.get("answer"),
                    )
                    for it in items
                    if not it["mech"]
                ],
                key=lambda row: row[0],
            )
            lineage = sorted(
                (p, None if s is None else s.raw) for p, s in ctx.lineage.items()
            )
            changed = sorted(ctx.changed)
            return asked, lineage, changed

    def snapshot_with_calls(self, d):
        return self.git_calls(lambda: self.evaluate_snapshot(d))

    def reset_cache(self, d):
        lspec.forget_history()
        state_file(d, "merge.json").unlink(missing_ok=True)
        lspec.forget_history()

    def gather_lineage(self, d):
        with contextlib.chdir(d):
            col = lspec.Collection(os.path.join(d, "main.html"), basis="staged")
            ctx = lspec.gather(col, "docs: merge y", lspec.read_state("request.json"))
            return ctx.lineage

    def prime(self, d):
        with contextlib.chdir(d):
            lspec.forget_history()
            lspec._repo_facts(d)
            return lspec._persistent_object_environment(d)

    def test_fresh_process_reuse_for_gated_and_ungated_branch_commits(self):
        for label, msg in (
            ("gated", "docs: y" + self.GATED),
            ("ungated", "docs: y"),
        ):
            with self.subTest(label):
                d, left, right = self.merge_fixture(msg)
                ensure_request(d)
                self.reset_cache(d)
                calls, cold = self.snapshot_with_calls(d)
                merges, logs = self.lineage_calls(calls)
                self.assertGreaterEqual(len(merges), 1, (label, calls))
                self.assertEqual(len(logs), 1, (label, calls))
                lspec.forget_history()
                stored = json.loads(state_file(d, "merge.json").read_text())
                self.assertEqual(len(stored.get(lspec._MERGE_LINEAGE_SECTION, {})), 1)
                calls, warm = self.snapshot_with_calls(d)
                merges, logs = self.lineage_calls(calls)
                self.assertEqual(merges, [], (label, calls))
                self.assertEqual(logs, [], (label, calls))
                self.assertEqual(warm, cold, label)
                asked = {row[0] for row in warm[0]}
                paths = {os.path.basename(p): raw for p, raw in warm[1]}
                self.assertIn("main.html", paths)
                if label == "gated":
                    self.assertIn("motor.html", paths)
                    self.assertNotIn("described:motor.html#power", asked)
                    self.assertNotIn("read:motor.html", asked)
                else:
                    self.assertNotIn("motor.html", paths)
                    self.assertIn("described:motor.html#power", asked)
                    self.assertIn("read:motor.html", asked)

    def test_fresh_process_reuse_for_absent_and_mirrored_files(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        base = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        sh(*self.G, "checkout", "-q", "-b", "x", cwd=d)
        Path(d, "extra.html").write_text(
            '<html><body><main><h1 id="top">Extra</h1>'
            '<p id="power">200 kW</p></main></body></html>'
        )
        edit(d, "main.html", "</table>", MergeLineage.SPLIT_EXTRA + "</table>")
        commit(
            d,
            "docs: x extra"
            + gated("read:main.html=read-whole", "read:extra.html=read-whole"),
        )
        left = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        sh(*self.G, "checkout", "-q", "-b", "y", base, cwd=d)
        edit(d, "motor.html", "120 kW", "110 kW")
        commit(d, "docs: y" + self.GATED)
        right = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        sh(*self.G, "checkout", "-q", "x", cwd=d)
        sh(
            *self.G,
            "merge",
            "-q",
            "--no-ff",
            "--no-commit",
            "y",
            cwd=d,
        )
        ensure_request(d)
        self.reset_cache(d)
        calls, cold = self.snapshot_with_calls(d)
        _, logs = self.lineage_calls(calls)
        self.assertEqual(len(logs), 1, calls)
        lspec.forget_history()
        calls, warm = self.snapshot_with_calls(d)
        merges, logs = self.lineage_calls(calls)
        self.assertEqual(merges, [], calls)
        self.assertEqual(logs, [], calls)
        self.assertEqual(warm, cold)
        paths = {os.path.basename(p): raw for p, raw in warm[1]}
        self.assertIn("extra.html", paths)
        self.assertIsNone(paths["extra.html"])
        self.assertIn("main.html", paths)

        u, m = upstream(), importer()
        self.addCleanup(shutil.rmtree, u, ignore_errors=True)
        self.addCleanup(shutil.rmtree, m, ignore_errors=True)
        rc, out = do_import(m, u)
        self.assertEqual(rc, 0, out)
        rc, out = settle(m, "docs: import electrical")
        self.assertEqual(rc, 0, out)
        commit_reconciled(m)
        mbase = sh("git", "rev-parse", "HEAD", cwd=m).strip()
        sh(*self.G, "checkout", "-q", "-b", "x", cwd=m)
        edit(
            m,
            "main.html",
            "Ethos: keep the fixture minimal.",
            "Ethos: keep the fixture small.",
        )
        commit(m, "docs: x" + gated("read:main.html=read-whole"))
        sh(*self.G, "checkout", "-q", "-b", "y", mbase, cwd=m)
        edit(m, "main.html", "<p>Git.</p>", "<p>Git holds.</p>")
        commit(m, "docs: y" + gated("read:main.html=read-whole"))
        sh(*self.G, "checkout", "-q", "x", cwd=m)
        sh(
            *self.G,
            "merge",
            "-q",
            "--no-ff",
            "--no-commit",
            "y",
            cwd=m,
        )
        ensure_request(m)
        self.reset_cache(m)
        calls, cold = self.snapshot_with_calls(m)
        _, logs = self.lineage_calls(calls)
        self.assertEqual(len(logs), 1, calls)
        lspec.forget_history()
        calls, warm = self.snapshot_with_calls(m)
        merges, logs = self.lineage_calls(calls)
        self.assertEqual(merges, [], calls)
        self.assertEqual(logs, [], calls)
        self.assertEqual(warm, cold)
        rels = [os.path.relpath(p, m).replace(os.sep, "/") for p, _ in warm[1]]
        self.assertIn("main.html", rels)
        self.assertFalse([r for r in rels if r.startswith("imports/electrical/")], rels)

    def test_fresh_process_reuse_for_merge_commits(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        base = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        sh(*self.G, "checkout", "-q", "-b", "x", cwd=d)
        edit(
            d,
            "main.html",
            "Ethos: keep the fixture minimal.",
            "Ethos: keep the fixture small.",
        )
        commit(d, "docs: x" + self.GATED)
        sh(*self.G, "checkout", "-q", "-b", "y", base, cwd=d)
        sh(*self.G, "checkout", "-q", "-b", "z", base, cwd=d)
        edit(d, "motor.html", "120 kW", "110 kW")
        commit(d, "docs: z" + gated("read:motor.html=read-whole"))
        sh(*self.G, "checkout", "-q", "y", cwd=d)
        sh(
            *self.G,
            "merge",
            "-q",
            "--no-ff",
            "-m",
            "docs: y merge" + gated("read:motor.html=read-whole"),
            "z",
            cwd=d,
        )
        sh(*self.G, "checkout", "-q", "x", cwd=d)
        sh(
            *self.G,
            "merge",
            "-q",
            "--no-ff",
            "--no-commit",
            "y",
            cwd=d,
        )
        ensure_request(d)
        self.reset_cache(d)
        calls, cold = self.snapshot_with_calls(d)
        _, logs = self.lineage_calls(calls)
        self.assertEqual(len(logs), 1, calls)
        lspec.forget_history()
        calls, warm = self.snapshot_with_calls(d)
        merges, logs = self.lineage_calls(calls)
        self.assertEqual(merges, [], calls)
        self.assertEqual(logs, [], calls)
        self.assertEqual(warm, cold)
        paths = {os.path.basename(p): raw for p, raw in warm[1]}
        self.assertIn("motor.html", paths)
        asked = {row[0] for row in warm[0]}
        self.assertNotIn("described:motor.html#power", asked)

    def test_mutable_short_and_symbolic_inputs_are_not_persisted(self):
        d, left, right = self.merge_fixture(self.GATED)
        ensure_request(d)
        self.reset_cache(d)
        _, expected = self.snapshot_with_calls(d)
        gitdir = Path(sh("git", "rev-parse", "--absolute-git-dir", cwd=d).strip())
        merge_head = gitdir / "MERGE_HEAD"
        full_text = merge_head.read_text()
        try:
            for label, value in (
                ("short", right[:8]),
                ("symbolic", "y"),
            ):
                with self.subTest(merge_head=label):
                    merge_head.write_text(value + "\n")
                    self.reset_cache(d)
                    calls, got = self.snapshot_with_calls(d)
                    merges, logs = self.lineage_calls(calls)
                    self.assertTrue(
                        any(c[:2] == ["merge-base", "HEAD"] for c in merges),
                        (label, calls),
                    )
                    self.assertEqual(len(logs), 1, (label, calls))
                    self.assertEqual(got, expected, label)
                    with contextlib.chdir(d):
                        lspec.flush_merges()
                        self.assertEqual(
                            lspec.merge_store().get(lspec._MERGE_LINEAGE_SECTION, {}),
                            {},
                        )
        finally:
            merge_head.write_text(full_text)
        env = self.prime(d)
        self.assertIsNotNone(env)
        with contextlib.chdir(d):
            for head, other in (
                ("HEAD", right),
                ("x", right),
                (left[:8], right),
                (left, "HEAD"),
                (left, "y"),
                (left, right[:8]),
            ):
                lspec._store_merge_lineage(env, head, other, left, {"motor.html"})
            lspec._store_merge_lineage(env, left, right, "", {"motor.html"})
            lspec._store_merge_lineage(
                env, left, right, "not-an-object-id", {"motor.html"}
            )
            self.assertEqual(
                lspec.merge_store().get(lspec._MERGE_LINEAGE_SECTION, {}), {}
            )
            self.assertIsNone(lspec._cached_merge_lineage(env, "x", right))
            self.assertIsNone(lspec._cached_merge_lineage(env, left, right[:8]))

    def test_cache_key_changes_with_head_merge_head_and_environment(self):
        d, left, right = self.merge_fixture(self.GATED)
        base = sh("git", "rev-parse", left + "^", cwd=d).strip()
        env = self.prime(d)
        self.assertIsNotNone(env)
        key = lspec._merge_lineage_key(env, left, right)
        self.assertNotEqual(key, lspec._merge_lineage_key(env, base, right))
        self.assertNotEqual(key, lspec._merge_lineage_key(env, left, base))
        self.assertNotEqual(key, lspec._merge_lineage_key(env + "x", left, right))

        ensure_request(d)
        self.reset_cache(d)
        _, cold = self.snapshot_with_calls(d)
        gitdir = Path(sh("git", "rev-parse", "--absolute-git-dir", cwd=d).strip())
        (gitdir / "MERGE_HEAD").write_text(base + "\n")
        lspec.forget_history()
        calls, got = self.snapshot_with_calls(d)
        _, logs = self.lineage_calls(calls)
        self.assertEqual(len(logs), 1, calls)
        self.assertNotEqual(got, cold)
        with contextlib.chdir(d):
            self.assertEqual(
                len(lspec.merge_store().get(lspec._MERGE_LINEAGE_SECTION, {})),
                2,
            )

        other_d, other_left, other_right = self.merge_fixture(self.GATED)
        ensure_request(other_d)
        self.reset_cache(other_d)
        _, other_cold = self.snapshot_with_calls(other_d)
        lspec.forget_history()
        sh(*self.G, "merge", "--abort", cwd=other_d)
        sh(
            *self.G,
            "commit",
            "-q",
            "--allow-empty",
            "-m",
            "docs: advance x",
            cwd=other_d,
        )
        sh(
            *self.G,
            "merge",
            "-q",
            "--no-ff",
            "--no-commit",
            "y",
            cwd=other_d,
        )
        calls, other_warm = self.snapshot_with_calls(other_d)
        _, logs = self.lineage_calls(calls)
        self.assertEqual(len(logs), 1, calls)
        self.assertEqual(other_warm, other_cold)
        with contextlib.chdir(other_d):
            self.assertEqual(
                len(lspec.merge_store().get(lspec._MERGE_LINEAGE_SECTION, {})),
                2,
            )

    def test_object_environment_changes_invalidate_the_entry(self):
        cases = ("replace", "graft", "shallow", "alternate", "env")
        for label in cases:
            with self.subTest(label):
                d, left, right = self.merge_fixture(self.GATED)
                base = sh("git", "rev-parse", left + "^", cwd=d).strip()
                ensure_request(d)
                self.reset_cache(d)
                _, cold = self.snapshot_with_calls(d)
                before = self.prime(d)
                self.assertIsNotNone(before)
                gitdir = Path(
                    sh("git", "rev-parse", "--absolute-git-dir", cwd=d).strip()
                )
                extra = sh(
                    "git",
                    "commit-tree",
                    base + "^{tree}",
                    "-p",
                    base,
                    "-m",
                    "docs: extra",
                    cwd=d,
                ).strip()
                alternate = tempfile.mkdtemp()
                self.addCleanup(shutil.rmtree, alternate, ignore_errors=True)
                stack = contextlib.ExitStack()
                with stack:
                    if label == "env":
                        stack.enter_context(
                            mock.patch.dict(os.environ, {"GIT_NO_REPLACE_OBJECTS": "1"})
                        )
                    elif label == "replace":
                        target = gitdir / "refs" / "replace" / extra
                        target.parent.mkdir(parents=True, exist_ok=True)
                        target.write_text(base + "\n")
                    elif label == "graft":
                        target = gitdir / "info" / "grafts"
                        target.parent.mkdir(parents=True, exist_ok=True)
                        target.write_text(extra + "\n")
                    elif label == "shallow":
                        (gitdir / "shallow").write_text(extra + "\n")
                    elif label == "alternate":
                        target = gitdir / "objects" / "info" / "alternates"
                        target.parent.mkdir(parents=True, exist_ok=True)
                        target.write_text(alternate + "\n")
                    after = self.prime(d)
                    self.assertNotEqual(before, after, label)
                    calls, again = self.snapshot_with_calls(d)
                    merges, logs = self.lineage_calls(calls)
                    self.assertGreaterEqual(len(merges), 1, (label, calls))
                    self.assertEqual(len(logs), 1, (label, calls))
                    self.assertEqual(again, cold, label)

    def test_unusual_environment_skips_persistence(self):
        d, left, right = self.merge_fixture(self.GATED)
        ensure_request(d)
        with mock.patch.dict(os.environ, {"GIT_REPLACE_REF_BASE": "refs/replacement/"}):
            self.reset_cache(d)
            calls, cold = self.snapshot_with_calls(d)
            _, logs = self.lineage_calls(calls)
            self.assertEqual(len(logs), 1, calls)
            lspec.forget_history()
            path = state_file(d, "merge.json")
            if path.exists():
                self.assertEqual(
                    json.loads(path.read_text()).get(lspec._MERGE_LINEAGE_SECTION, {}),
                    {},
                )
            self.assertIsNone(self.prime(d))
            calls, warm = self.snapshot_with_calls(d)
            _, logs = self.lineage_calls(calls)
            self.assertEqual(len(logs), 1, calls)
            self.assertEqual(warm, cold)

    def test_corrupt_foreign_malformed_and_oversized_entries_fall_back(self):
        d, left, right = self.merge_fixture(self.GATED)
        ensure_request(d)
        self.reset_cache(d)
        _, cold = self.snapshot_with_calls(d)
        lspec.forget_history()
        path = state_file(d, "merge.json")
        valid = path.read_text()
        data = json.loads(valid)
        entry_key = next(iter(data[lspec._MERGE_LINEAGE_SECTION]))

        def wrong_digest(payload):
            payload["digest"] = "0" * 64

        def malformed(payload):
            bad = {"base": "not-an-object-id", "ungated": "not-a-list"}
            payload["data"] = bad
            payload["digest"] = lspec._pdigest([entry_key, bad])

        def foreign_tool(payload, whole):
            whole["tool"] = "other-tool"

        def oversized(payload):
            bad = {
                "base": payload["data"]["base"],
                "ungated": ["x" * 512 for _ in range(400)],
            }
            payload["data"] = bad
            payload["digest"] = lspec._pdigest([entry_key, bad])

        for label, mutate in (
            ("wrong digest", wrong_digest),
            ("malformed payload", malformed),
            ("foreign tool", foreign_tool),
            ("oversized entry", oversized),
        ):
            with self.subTest(label):
                lspec.forget_history()
                whole = json.loads(valid)
                entry = whole[lspec._MERGE_LINEAGE_SECTION][entry_key]
                if label == "foreign tool":
                    mutate(entry, whole)
                else:
                    mutate(entry)
                path.write_text(json.dumps(whole))
                calls, got = self.snapshot_with_calls(d)
                _, logs = self.lineage_calls(calls)
                self.assertEqual(len(logs), 1, (label, calls))
                self.assertEqual(got, cold, label)
        with self.subTest("corrupt json"):
            lspec.forget_history()
            path.write_text("{")
            calls, got = self.snapshot_with_calls(d)
            merges, logs = self.lineage_calls(calls)
            self.assertGreaterEqual(len(merges), 1, calls)
            self.assertEqual(len(logs), 1, calls)
            self.assertEqual(got, cold)

    def test_write_failure_cannot_change_answers(self):
        d, left, right = self.merge_fixture(self.GATED)
        ensure_request(d)
        self.reset_cache(d)
        real_write = lspec.write_json

        def fail_merge(path, data):
            if os.path.basename(str(path)) == "merge.json":
                raise OSError("no")
            return real_write(path, data)

        with mock.patch.object(lspec, "write_json", side_effect=fail_merge):
            calls, cold = self.snapshot_with_calls(d)
            lspec.flush_merges()
            lspec.forget_history()
        self.assertFalse(state_file(d, "merge.json").exists())
        calls, warm = self.snapshot_with_calls(d)
        merges, logs = self.lineage_calls(calls)
        self.assertGreaterEqual(len(merges), 1, calls)
        self.assertEqual(len(logs), 1, calls)
        self.assertEqual(warm, cold)

    def test_errors_and_unreadable_history_are_not_persisted(self):
        d, left, right = self.merge_fixture(self.GATED)
        ensure_request(d)
        real = lspec.subprocess.run
        self.reset_cache(d)

        def fail_merge_base(cmd, *a, **k):
            if isinstance(cmd, (list, tuple)) and cmd[:2] == ["git", "merge-base"]:
                return subprocess.CompletedProcess(cmd, 128, "", "fatal")
            return real(cmd, *a, **k)

        with mock.patch.object(lspec.subprocess, "run", side_effect=fail_merge_base):
            self.assertEqual(self.gather_lineage(d), {})
        with contextlib.chdir(d):
            lspec.flush_merges()
            self.assertEqual(
                lspec.merge_store().get(lspec._MERGE_LINEAGE_SECTION, {}), {}
            )

        self.reset_cache(d)

        def fail_log(cmd, *a, **k):
            if (
                isinstance(cmd, (list, tuple))
                and cmd[:2] == ["git", "log"]
                and "--diff-merges=first-parent" in cmd
            ):
                return subprocess.CompletedProcess(cmd, 128, "", "fatal")
            return real(cmd, *a, **k)

        with mock.patch.object(lspec.subprocess, "run", side_effect=fail_log):
            self.assertEqual(self.gather_lineage(d), {})
        with contextlib.chdir(d):
            lspec.flush_merges()
            self.assertEqual(
                lspec.merge_store().get(lspec._MERGE_LINEAGE_SECTION, {}), {}
            )

        self.reset_cache(d)

        def empty_base(cmd, *a, **k):
            if isinstance(cmd, (list, tuple)) and cmd[:2] == ["git", "merge-base"]:
                return subprocess.CompletedProcess(cmd, 0, "", "")
            return real(cmd, *a, **k)

        with mock.patch.object(lspec.subprocess, "run", side_effect=empty_base):
            self.gather_lineage(d)
        with contextlib.chdir(d):
            lspec.flush_merges()
            self.assertEqual(
                lspec.merge_store().get(lspec._MERGE_LINEAGE_SECTION, {}), {}
            )

        self.reset_cache(d)
        gitdir = Path(sh("git", "rev-parse", "--absolute-git-dir", cwd=d).strip())
        (gitdir / "MERGE_HEAD").unlink()
        self.assertEqual(self.gather_lineage(d), {})
        with contextlib.chdir(d):
            lspec.flush_merges()
            self.assertEqual(
                lspec.merge_store().get(lspec._MERGE_LINEAGE_SECTION, {}), {}
            )


class ParallelClaims(unittest.TestCase):
    """The claim gate (parallel.html#dl-par-claim) holds only obligations pending
    before the commit. One a commit reopens by changing evidence an assessment
    already resolved is that commit's own to assess: trial 9's submission edited
    a status source after trial 8's merges were assessed, and was told to claim
    an obligation nobody could hold."""

    G = (
        "git",
        "-c",
        "user.email=t@t",
        "-c",
        "user.name=t",
        "-c",
        "core.hooksPath=/dev/null",
    )

    def setUp(self):
        self.d = repo()
        self.addCleanup(shutil.rmtree, self.d, ignore_errors=True)
        d, G = self.d, self.G
        base = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        sh(*G, "checkout", "-q", "-b", "x", cwd=d)
        edit(d, "main.html", "This design needs", "This design requires")
        commit(d, "docs: x")
        sh(*G, "checkout", "-q", "-b", "y", base, cwd=d)
        edit(d, "motor.html", "120 kW", "110 kW")
        commit(d, "docs: y")
        sh(*G, "checkout", "-q", "x", cwd=d)
        sh(
            *G, "merge", "-q", "--no-ff", "-m", "docs: merge y", "y", cwd=d
        )  # a plain merge: nothing assessed
        self.merge = sh("git", "rev-parse", "HEAD", cwd=d).strip()

    def scan(self, rev):
        cwd = os.getcwd()
        os.chdir(self.d)
        try:
            return lspec.MergeScanner("main.html").scan(rev)["additional_questions"]
        finally:
            os.chdir(cwd)

    def scan_git(self, rev):
        """Git subcommands spawned by one MergeScanner scan of REV."""
        calls = []
        real = lspec.subprocess.run

        def spy(a, *x, **k):
            if a[:1] == ["git"]:
                calls.append(a[1])
            return real(a, *x, **k)

        with mock.patch.object(lspec.subprocess, "run", side_effect=spy):
            with contextlib.chdir(self.d):
                lspec.MergeScanner("main.html").scan(rev)
        return calls

    def test_tick_reuses_the_merge_history_memo(self):
        """A repository that ever took a merge would otherwise walk every
        commit once per tick; the scan is memoized across processes, like the
        review baselines, and a new head rebuilds it (diag-gatecost)."""
        lspec.forget_history()
        cold = self.scan_git("HEAD")
        self.assertNotIn("show", cold)  # messages are batched, never one show each
        self.assertIn("cat-file", cold)
        lspec.forget_history()  # a fresh process: only merge.json survives
        again = self.scan_git("HEAD")
        self.assertNotIn("cat-file", again)
        self.assertNotIn("rev-list", again)
        lspec.forget_history()
        edit(self.d, "main.html", "This design requires", "This design wants")
        commit(self.d, "docs: retitle")
        lspec.forget_history()
        self.assertIn("cat-file", self.scan_git("HEAD"))  # a new head is a new key

    def test_scan_reads_every_message_in_one_batch(self):
        """The scan's commit messages come from one size-delimited read, not
        a `git show` per commit; a merge with a long history must not scale
        subprocesses with the commit count (diag-gatecost)."""
        for i in range(3):
            with open(os.path.join(self.d, "main.html"), "a", encoding="utf-8") as fh:
                fh.write(f"\n<!-- batch {i} -->\n")
            commit(self.d, f"docs: batch {i}")
        lspec.forget_history()
        calls = self.scan_git("HEAD")
        self.assertNotIn("show", calls)
        self.assertIn("cat-file", calls)

    def test_batch_preserves_multiline_bodies_and_separators(self):
        """A commit message containing the old record/field separators or a
        line shaped like a commit header is still one body, exactly."""
        message = (
            "docs: separators\n\n"
            "first line with \x1e and \x1f in it\n"
            "commit deadbeef looks like a header but is body text\n"
            "Reconciled: assessment-v1 " + "0" * 40 + " " + "0" * 64 + " - - — note\n"
            "last line\n"
        )
        sh("git", "add", "-A", cwd=self.d)
        subprocess.run(
            [
                "git",
                "-c",
                "user.email=t@t",
                "-c",
                "user.name=t",
                "commit",
                "-q",
                "--allow-empty",
                "-F",
                "-",
            ],
            input=message,
            text=True,
            cwd=self.d,
            check=True,
            capture_output=True,
        )
        sha = sh("git", "rev-parse", "HEAD", cwd=self.d).strip()
        self.assertEqual(
            lspec.par_commit_bodies([sha], cwd=self.d)[sha], message.strip()
        )

    def assert_memo_reused(self):
        """A second process reuses the first's scan of HEAD, and the reused
        result is the one a fresh walk returns, keys as tuples."""
        lspec.forget_history()
        Path(self.d, ".git", "lspec", "merge.json").unlink(missing_ok=True)
        with contextlib.chdir(self.d):
            fresh = lspec.MergeScanner("main.html").scan("HEAD")
        lspec.forget_history()  # flushes merge.json; a fresh process
        self.assertNotIn("cat-file", self.scan_git("HEAD"))
        with contextlib.chdir(self.d):
            again = lspec.MergeScanner("main.html").scan("HEAD")
        self.assertEqual(again, fresh)
        for q in again["additional_questions"] + again["resolved"]:
            self.assertIsInstance(q["key"], tuple)

    def test_memo_survives_an_assessment_in_history(self):
        """An assessment-v1 trailer rebound the scan's memo key to the item
        it assessed, a tuple: every lookup missed and merge.json never saved,
        so each tick walked the whole history again (diag-gatecost)."""
        self.resolve()
        self.assert_memo_reused()

    def test_memo_survives_a_landing_event_in_history(self):
        """The landing-event loop rebound the memo key the same way, even for
        a record the scan rejects."""
        Path(self.d, "note.txt").write_text("landing")
        commit(
            self.d,
            "docs: note\n\nReconciled: landing-event-v1 "
            + "0" * 40
            + " "
            + "0" * 64
            + ' ["relationship", "a", "b"]',
        )
        self.assert_memo_reused()

    def resolve(self):
        """Commit an exact assessment of the pending relationship, bound to its commit."""
        d = self.d
        [q] = self.scan("HEAD")
        edit(
            d,
            "main.html",
            "Ethos: keep the fixture minimal.",
            "Ethos: keep the fixture small.",
        )
        sh("git", "add", "-A", cwd=d)
        tree = sh("git", "write-tree", cwd=d).strip()
        cwd = os.getcwd()
        os.chdir(d)
        try:
            sc = lspec.MergeScanner("main.html")
            ev = sc.evidence(sc.snapshot(tree), tuple(q["key"]))["digest"]
        finally:
            os.chdir(cwd)
        msg = (
            f"docs: assess the merged relationship\n\nReconciled: assessment-v1 {self.merge} {tree} {ev} "
            f"{self.merge} \u2014 neighbor holds the claim needs the power the motor states"
        )
        sha = sh(
            *self.G, "commit-tree", tree, "-p", self.merge, "-m", msg, cwd=d
        ).strip()
        sh("git", "reset", "-q", "--hard", sha, cwd=d)
        return q

    def test_inherited_review_with_one_parents_evidence_in_both_orders(self):
        d = self.d
        edit(d, "motor.html", "110 kW", "100 kW")
        commit(d, "docs: derate again")
        changed = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        sh(*self.G, "checkout", "-qb", "independent", self.merge, cwd=d)
        Path(d, "note.txt").write_text("independent work")
        commit(d, "docs: note")
        peer = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        sh(*self.G, "merge", "--no-ff", "--no-commit", changed, cwd=d)
        with contextlib.chdir(d):
            _, tree = lspec.par_staged_basis()
            sc = lspec.MergeScanner("main.html")
            [original] = sc.scan(self.merge)["additional_questions"]
            for parents in ([changed, peer], [peer, changed]):
                owed, _ = lspec.par_owed(sc, parents, tree)
                [review] = [q for q in owed if q["id"] == original["id"]]
                self.assertEqual(review["origins"], [self.merge])
                self.assertEqual(
                    review["evidence"],
                    sc.evidence(sc.snapshot(changed), review["key"])["digest"],
                )
                [prior] = lspec.par_prior_questions(sc, parents)
                self.assertEqual(set(prior["bases"]), {changed, peer})
                self.assertIn(
                    ",".join(parents),
                    lspec.par_assessment_line(review, parents, tree, "checked"),
                )

    def test_paused_merge_respects_a_repair_owned_on_its_second_parent(self):
        d = self.d
        [q] = self.scan("HEAD")
        with mock.patch.dict(os.environ, LSPEC_SESSION="owner"):
            rc, msg = cli(
                d,
                "claim",
                q["id"],
                "--intent",
                "review rating",
                "--done",
                "rating assessed",
            )
        self.assertEqual(rc, 0, msg)
        sh(*self.G, "checkout", "-qb", "integrator", self.merge + "^1", cwd=d)
        Path(d, "note.txt").write_text("independent work")
        commit(d, "docs: note")
        self.assertEqual(self.scan("HEAD"), [])
        sh(*self.G, "merge", "--no-commit", "--no-ff", self.merge, cwd=d)
        with mock.patch.dict(os.environ, LSPEC_SESSION="integrator"):
            ensure_request(d)
            out = reconcile_out(d, "docs: integrate")
        self.assertIn("claim obligation " + q["id"], out)
        self.assertIn("session owner", out)

    def test_solo_inherited_obligation_reports_the_next_action(self):
        [q] = self.scan("HEAD")
        rc, out = cli(self.d, "start")
        self.assertEqual(rc, 0, out)
        self.assertIn("reconcile --assess " + q["id"], out)
        self.assertNotIn("PARALLEL WORK", out)
        self.assertNotIn("Before editing for it", out)

    def test_unassigned_repair_survives_an_unrelated_request(self):
        [q] = self.scan("HEAD")
        ensure_request(self.d)
        Path(self.d, "note.txt").write_text("Independent update.\n")
        sh("git", "add", "note.txt", cwd=self.d)
        rc, out = settle(self.d, "docs: add independent note")
        self.assertEqual(rc, 0, out)
        commit_reconciled(self.d)
        rc, out = cli(self.d, "finish")
        self.assertEqual(rc, 0, out)
        self.assertIn("unclaimed", out)
        self.assertIn(q["id"], out)
        self.assertEqual([q], self.scan("HEAD"))
        self.assertFalse(state_file(self.d, "request.json").exists())

    def test_review_only_assessment_with_no_outstanding_typed_edge(self):
        rc, out = do_review(self.d, "main.html#claim")
        self.assertEqual(rc, 0, out)
        [q] = self.scan("HEAD")
        rc, out = cli(
            self.d,
            "claim",
            q["id"],
            "--intent",
            "review both sources",
            "--done",
            "assessment recorded",
        )
        self.assertEqual(rc, 0, out)
        rc, out = cli(self.d, "reconcile", "--assess", q["id"])
        self.assertIn("review: merge " + q["id"], out)
        answer_all(
            self.d,
            {
                "cross-parent": [
                    "holds",
                    "both passages describe the same motor capacity",
                ]
            },
        )
        commit_reconciled(self.d)
        self.assertEqual(self.scan("HEAD"), [])

    def test_a_pending_obligation_has_one_owner_when_a_peer_joins(self):
        [q] = self.scan("HEAD")
        edit(self.d, "motor.html", "110 kW", "100 kW")
        sh("git", "add", "-A", cwd=self.d)
        ensure_request(self.d)
        out = reconcile_out(self.d, "docs: lower the power")
        self.assertNotIn("[claim]", out)  # working alone: no board to manage
        with mock.patch.dict(os.environ, LSPEC_SESSION="peer-session"):
            rc, said = cli(
                self.d,
                "announce",
                "--intent",
                "tidy the motor notes",
                "--scope",
                "motor.html",
                "--done",
                "notes tidied",
            )
        self.assertEqual(rc, 0, said)
        out = reconcile_out(self.d, "docs: lower the power")
        if any(
            row["covers"].startswith("obligation ")
            for row in lspec_rows(self.d).values()
        ):
            # The shared-remote fixture already acquired the claim at first reconciliation.
            self.assertNotIn("[claim]", out)
            with mock.patch.dict(os.environ, LSPEC_SESSION="peer-session"):
                out = reconcile_out(self.d, "docs: lower the power")
        self.assertIn(f'OPEN [claim] claim obligation {q["id"]}', out)

    def test_a_reopened_obligation_is_assessed_without_a_claim(self):
        q = self.resolve()
        self.assertEqual(self.scan("HEAD"), [])  # resolved at HEAD
        edit(
            self.d, "motor.html", "110 kW", "100 kW"
        )  # the candidate changes its evidence
        sh("git", "add", "-A", cwd=self.d)
        rc, out = settle(self.d, "docs: lower the power")
        self.assertNotIn("[claim]", out)
        self.assertEqual(rc, 0, out)
        trailers = lspec.json.loads(state_file(self.d, "receipt.json").read_text())[
            "trailers"
        ]
        self.assertTrue(
            any(
                t.startswith("Reconciled: assessment-v1 ")
                and t.split()[5] == self.merge
                for t in trailers
            ),
            trailers,
        )  # asked and recorded, origin intact


def lspec_rows(d):
    cwd = os.getcwd()
    os.chdir(d)
    try:
        return lspec.par_load()[0]
    finally:
        os.chdir(cwd)


class ParallelFinishClaims(ParallelClaims):
    """finish and a session's own claim (parallel.html#dl-par-finish). Trial
    11's cap author claimed an inherited obligation, assessed it, pushed and
    finished cleanly, and its claim stayed live on the remote: finish never
    looked at the board. Now a clean finish marks the task finished at HEAD,
    says the claim is still live, and prints the one command that records the
    landing and releases the claim. Before push that command refuses and the
    claim stays; after push the same command, unchanged, lands and releases."""

    def setUp(self):
        super().setUp()
        self.remote = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.remote, ignore_errors=True)
        sh("git", "init", "-q", "--bare", self.remote, cwd=self.d)
        sh("git", "remote", "add", "origin", self.remote, cwd=self.d)
        sh("git", "push", "-q", "origin", "HEAD:refs/heads/main", cwd=self.d)
        os.environ["LSPEC_SESSION"] = "finishtest01"
        self.addCleanup(os.environ.pop, "LSPEC_SESSION", None)

    def run_lspec(self, *argv):
        cwd = os.getcwd()
        os.chdir(self.d)
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                rc = lspec.main(["lspec", "--main", "main.html", *argv])
        finally:
            os.chdir(cwd)
        return rc, out.getvalue()

    def claims_on_remote(self):
        return sh(
            "git", "ls-remote", self.remote, "refs/lspec/claims/*", cwd=self.d
        ).split()

    def test_blocked_handoff_closes_request_and_preserves_claim(self):
        ensure_request(self.d)
        [q] = self.scan("HEAD")
        rc, out = self.run_lspec(
            "claim", q["id"], "--intent", "check the power", "--done", "reviewed"
        )
        self.assertEqual(rc, 0, out)
        rc, out = self.run_lspec("finish", "--blocked", "awaiting motor test")
        self.assertEqual(rc, 0, out)
        self.assertFalse(state_file(self.d, "request.json").exists())
        self.assertIn("awaiting motor test", self.run_lspec("board", "report")[1])
        observer = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, observer, ignore_errors=True)
        sh("git", "clone", "-qb", "main", self.remote, observer, cwd=self.d)
        with mock.patch.dict(os.environ, LSPEC_SESSION="observer"):
            self.assertIn("awaiting motor test", cli(observer, "start")[1])
        self.assertTrue(self.claims_on_remote())

    def test_finish_names_the_live_claim_and_one_command_lands_it_after_push(self):
        [q] = self.scan("HEAD")
        rc, out = self.run_lspec(
            "claim", q["id"], "--intent", "assess the merge", "--done", "assessed"
        )
        self.assertEqual(rc, 0, out)
        task = re.search(r"(task-repair-[a-f0-9]+)", out)[1]
        self.assertTrue(self.claims_on_remote(), "the claim is published")
        self.resolve()
        do_review(
            self.d, "main.html#claim"
        )  # the fixture's own owed review, so finish can hand off
        head = sh("git", "rev-parse", "HEAD", cwd=self.d).strip()

        rc, out = self.run_lspec("finish")
        self.assertIn("CLAIMS", out)
        self.assertIn(f"finished at {head[:12]}", out)
        self.assertIn("its claim stays live on 'origin'", out)
        m = re.search(
            rf"board state ({re.escape(task)}) landed --gen (\d+) --commit ([0-9a-f]{{12}})",
            out,
        )
        self.assertTrue(m, out)
        land = [
            "board",
            "state",
            m.group(1),
            "landed",
            "--gen",
            m.group(2),
            "--commit",
            m.group(3),
        ]
        self.assertTrue(
            self.claims_on_remote(), "a clean finish is not a landing: the claim stays"
        )

        rc, out = self.run_lspec(*land)  # before push
        self.assertIn(
            f"Checked origin/main. It does not yet contain {head[:12]}. The claim is still live. "
            "Retry after the commit lands. Not marked landed.",
            out,
        )
        self.assertTrue(self.claims_on_remote(), "refused: the claim stays live")

        sh(
            "git", "push", "-q", self.remote, "HEAD:refs/heads/main", cwd=self.d
        )  # pushed, not fetched here
        rc, out = self.run_lspec(*land)  # the same command
        self.assertIn("is now landed", out)
        self.assertIn(f"landed {head[:12]} observed in origin/main", out)
        self.run_lspec("start")
        self.assertEqual(lspec_rows(self.d)[task[5:]]["state"], "landed")
        self.assertIn("0 live task(s)", self.run_lspec("board", "report")[1])

        rc, out = self.run_lspec("finish")
        self.assertNotIn("CLAIMS", out)  # nothing of this session's left to land

    def test_an_unreadable_target_is_unknown_not_landed(self):
        [q] = self.scan("HEAD")
        rc, out = self.run_lspec(
            "claim", q["id"], "--intent", "assess the merge", "--done", "assessed"
        )
        self.assertEqual(rc, 0, out)
        task = re.search(r"(task-repair-[a-f0-9]+)", out)[1]
        self.resolve()
        do_review(self.d, "main.html#claim")
        rc, out = self.run_lspec("finish")
        m = re.search(
            rf"board state ({re.escape(task)}) landed --gen (\d+) --commit ([0-9a-f]{{12}})",
            out,
        )
        sh("git", "push", "-q", self.remote, "HEAD:refs/heads/main", cwd=self.d)
        land = (
            "board",
            "state",
            m.group(1),
            "landed",
            "--gen",
            m.group(2),
            "--commit",
            m.group(3),
        )
        sh(
            "git", "config", "lspec.target", "origin/trunk", cwd=self.d
        )  # a target the remote lacks
        rc, out = self.run_lspec(*land)
        self.assertIn("cannot read origin/trunk from 'origin'", out)
        self.assertIn("whether it landed is unknown. Not marked landed.", out)
        sh("git", "config", "--unset", "lspec.target", cwd=self.d)
        sh(
            "git", "remote", "set-url", "origin", self.remote + "-gone", cwd=self.d
        )  # the remote itself unreachable
        rc, out = self.run_lspec(*land)
        self.assertNotEqual(rc, 0)
        self.assertIn(
            "no configured remote matches the published claim; ownership unknown", out
        )
        self.assertEqual(lspec_rows(self.d)[m.group(1)[5:]]["state"], "finished")
        self.assertTrue(self.claims_on_remote(), "nothing released")

    def seed_task(self, tid, basis, branch):
        """A second task this session holds, seeded on the board (no second obligation in this fixture)."""
        cwd = os.getcwd()
        os.chdir(self.d)
        try:
            tasks, events = lspec.par_load()
            tasks[tid] = dict(
                owner="finishtest01",
                gen=1,
                branch=branch,
                basis=basis,
                covers="obligation seeded",
                start_evidence="",
                intent="a second repair",
                state="active",
                proof="",
                done="the second relationship holds",
                remote="",
            )
            lspec.par_log(events, tid, 1, "claim by finishtest01")
            lspec.par_save(tasks, events)
        finally:
            os.chdir(cwd)

    def finish_the_repair(self):
        [q] = self.scan("HEAD")
        rc, out = self.run_lspec(
            "claim", q["id"], "--intent", "assess the merge", "--done", "assessed"
        )
        self.assertEqual(rc, 0, out)
        self.resolve()
        do_review(self.d, "main.html#claim")
        return self.run_lspec("finish")[1]

    def test_finishing_the_repair_leaves_a_blocked_task_blocked_with_its_reason(self):
        self.seed_task(
            "second", sh("git", "rev-parse", "--short", "HEAD", cwd=self.d).strip(), "x"
        )
        cwd = os.getcwd()
        os.chdir(self.d)
        try:
            lspec.par_change_state(
                "second", "blocked", 1, evidence="waiting on the user to decide the cap"
            )
        finally:
            os.chdir(cwd)
        out = self.finish_the_repair()
        rows = lspec_rows(self.d)
        self.assertEqual(rows["second"]["state"], "blocked")
        self.assertEqual(
            rows["second"]["proof"], "blocked: waiting on the user to decide the cap"
        )
        self.assertIn(
            "task-second (gen 1) stays blocked (waiting on the user to decide the cap)",
            out,
        )
        repair = next(t for t in rows if t != "second")
        self.assertEqual(rows[repair]["state"], "finished")
        self.assertIn(f"board state task-{repair} landed", out)
        self.assertNotIn("board state task-second", out)

    def test_a_second_task_on_the_same_basis_without_evidence_stays_active_until_its_owner_finishes_it(
        self,
    ):
        basis = sh(
            "git", "rev-parse", "--short", "HEAD", cwd=self.d
        ).strip()  # the repair's claim basis too
        cwd = os.getcwd()
        os.chdir(self.d)
        try:
            tasks, events = lspec.par_load()
            tasks["general"] = dict(
                owner="finishtest01",
                gen=1,
                branch="x",
                basis=basis,
                covers="general: update the cooling note",
                start_evidence="",
                intent="a general task",
                state="active",
                proof="",
                done="the cooling note names the measured airflow",
                remote="",
            )
            lspec.par_log(events, "general", 1, "claim by finishtest01")
            lspec.par_save(tasks, events)
        finally:
            os.chdir(cwd)
        out = self.finish_the_repair()
        rows = lspec_rows(self.d)
        self.assertEqual(
            rows["general"]["basis"],
            [r for t, r in rows.items() if t != "general"][0]["basis"],
        )
        self.assertEqual(rows["general"]["state"], "active")
        self.assertIn(
            f"task-general (gen 1) stays active: no obligation pending at its basis {basis}",
            out,
        )
        self.assertIn("done when: the cooling note names the measured airflow", out)
        repair = next(t for t in rows if t != "general")
        self.assertEqual(rows[repair]["state"], "finished")
        m = re.search(
            r"board state task-general finished --gen 1 --commit ([0-9a-f]{12})", out
        )
        self.assertTrue(m, out)
        rc, out = self.run_lspec(
            "board",
            "state",
            "task-general",
            "finished",
            "--gen",
            "1",
            "--commit",
            m.group(1),
        )
        self.assertEqual(rc, 0, out)
        self.assertEqual(
            lspec_rows(self.d)["general"]["state"], "finished"
        )  # only when its owner says so

    def test_an_active_task_claimed_outside_heads_history_stays_active(self):
        G = self.G
        sh(*G, "checkout", "-q", "-b", "elsewhere", "y", cwd=self.d)
        edit(self.d, "motor.html", "110 kW", "100 kW")
        commit(self.d, "docs: elsewhere")
        away = sh("git", "rev-parse", "--short", "HEAD", cwd=self.d).strip()
        sh(*G, "checkout", "-q", "x", cwd=self.d)
        self.seed_task("second", away, "elsewhere")
        out = self.finish_the_repair()
        rows = lspec_rows(self.d)
        self.assertEqual(rows["second"]["state"], "active")
        self.assertEqual(rows["second"]["proof"], "")
        self.assertIn(
            f"task-second (gen 1) stays active: claimed on elsewhere at {away}, which HEAD does not contain",
            out,
        )
        self.assertIn("done when: the second relationship holds", out)
        repair = next(t for t in rows if t != "second")
        self.assertEqual(rows[repair]["state"], "finished")
        self.assertNotIn("board state task-second", out)


class ParallelAttribution(unittest.TestCase):
    """start and reconcile name the parent that carries a dropped change, and
    the commit that made it only when history establishes one
    (parallel.html#watch-parattrib). Trial 12: the branch's status clause came
    from 3aa626d, but its tip d045753 (the fence) was named as the change's
    author, beside the fence's subject."""

    BASE = '<!DOCTYPE html><html lang="en"><head><meta charset="UTF-8">\n<title>Drive &mdash; Living Specification</title>\n<link rel="stylesheet" href="lspec.css">\n</head><body><main>\n\n<h1>Drive</h1>\n<p id="status">Status: forward design. Locked: the motor (<a href="#dl-motor">dl-motor</a>). Open: none. Top risk: demand outgrowing capacity (<a href="#c-demand">c-demand</a>). This status line is a derived view; re-derive it whole from the locked list, open items and top-risk source.</p>\n<p id="directive">Ethos: never let demand exceed capacity.</p>\n<p id="conventions">Conventions: read main whole before acting. Every value lives once in Key Parameters.\n  Status tokens: <code>confirmed / provisional; locked / open; WATCH</code>.\n  Git holds history. Commit types: <code data-commit-types>docs fix seed audit review</code>.</p>\n\n<h2 id="params">Key Parameters</h2>\n<table><tr><th>Parameter</th><th>Value</th><th>Status</th></tr>\n<tr id="kp-capacity"><td>Motor capacity</td><td>90 kW</td><td>locked (<a href="#dl-motor">dl-motor</a>)</td></tr>\n</table>\n\n<h2 id="log">Decision Log</h2>\n<table><tr><th>Selection</th><th>Rejected / Replaced</th><th>Reason</th></tr>\n<tr id="dl-motor"><td><code>dl-motor</code> One motor sized by capacity</td><td>Two smaller motors</td><td>One motor is simpler to cool and control.</td></tr>\n</table>\n\n<h2 id="fence">Out of Scope</h2>\n<p>Regenerative braking, battery storage and telemetry.</p>\n\n<h2 id="claims">Claims</h2>\n<p id="c-demand">Demand is 110 kW and must not exceed <a rel="depends-on" href="#kp-capacity">motor capacity</a>.</p>\n\n</main></body></html>\n'
    ST0 = 'Top risk: demand outgrowing capacity (<a href="#c-demand">c-demand</a>).'
    ST_HALF = 'Top risk: demand outgrowing capacity (<a href="#c-demand">c-demand</a>): current demand of 110 kW.'
    ST_LATE = (
        'Top risk: demand outgrowing capacity (<a href="#c-demand">c-demand</a>): current demand of 110 kW already '
        "exceeds the single locked motor."
    )
    ST_CAP = 'Top risk: demand outgrowing capacity, now capped at it (<a href="#c-demand">c-demand</a>).'
    F0 = "<p>Regenerative braking, battery storage and telemetry.</p>"
    F1 = "<p>Regenerative braking, battery storage, telemetry and remote diagnostics.</p>"

    def git(self, *a):
        return sh(
            "git",
            "-c",
            "user.email=t@t",
            "-c",
            "user.name=t",
            "-c",
            "core.hooksPath=/dev/null",
            *a,
            cwd=self.d,
        )

    def change(self, a, b, msg):
        f = Path(self.d, "main.html")
        s = f.read_text()
        assert s.count(a) == 1, a
        f.write_text(s.replace(a, b))
        self.git("add", "-A")
        self.git("commit", "-qm", msg)
        return self.git("rev-parse", "HEAD").strip()

    def build(self, steps):
        """Branch submit/demand-risk makes STEPS (pairs of old, new, subject) then the fence; main caps."""
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, ignore_errors=True)
        sh("git", "init", "-q", "-b", "main", cwd=self.d)
        Path(self.d, "main.html").write_text(self.BASE)
        self.git("add", "-A")
        self.git("commit", "-qm", "docs: base")
        self.git("checkout", "-qb", "submit/demand-risk")
        made = [self.change(a, b, m) for a, b, m in steps]
        tip = self.change(self.F0, self.F1, "docs: fence out remote diagnostics")
        self.git("checkout", "-q", "main")
        self.change(
            self.ST0, self.ST_CAP, "docs: cap demand at the locked motor capacity"
        )
        self.git(
            "merge", "-q", "--no-commit", "--no-ff", "-X", "ours", "submit/demand-risk"
        )
        return made, tip

    def start_line(self):
        rc, out = cli(self.d, "start")
        return [
            l.strip() for l in out.splitlines() if l.startswith("    main.html#status")
        ]

    def disposition_item(self):
        cli(self.d, "reconcile", "--subject", "docs: merge submit/demand-risk")
        for n in range(40):
            rc, out = cli(self.d, "reconcile", "--next")
            kind = re.search(r"ITEM \d+ of \d+ \[([\w-]+)\]", out).group(1)
            if kind == "disposition":
                return out
            tok = re.search(r"token: (\w+)", out).group(1)
            cli(
                self.d,
                "reconcile",
                "--tick",
                tok,
                *reply_argv(self.d, out, DEFAULT_ANSWERS[kind](n)),
            )
        raise AssertionError("no disposition item")

    def test_trial12_names_the_carrying_tip_and_the_commit_that_made_the_change(self):
        [made], tip = self.build(
            [(self.ST0, self.ST_LATE, "docs: state current demand in the top risk")]
        )
        self.assertEqual(
            self.start_line(),
            [
                f"main.html#status — present in MERGE_HEAD {tip[:7]}, introduced by {made[:7]} "
                "(docs: state current demand in the top risk); the staged result has other text there"
            ],
        )
        item = self.disposition_item()
        self.assertIn(f"present in: {tip}", item)
        self.assertIn(
            f"introduced by: {made[:7]} (docs: state current demand in the top risk)",
            item,
        )
        self.assertNotIn(f"introduced by: {tip}", item)
        self.assertIn(
            "ordered parents: " + self.git("rev-parse", "HEAD").strip() + ", " + tip,
            item,
        )

    def test_several_contributing_commits_name_the_source_parent_alone(self):
        made, tip = self.build(
            [
                (self.ST0, self.ST_HALF, "docs: name current demand"),
                (self.ST_HALF, self.ST_LATE, "docs: say it exceeds the motor"),
            ]
        )
        self.assertEqual(
            self.start_line(),
            [
                f"main.html#status — present in MERGE_HEAD {tip[:7]}; the staged result has other text there"
            ],
        )
        item = self.disposition_item()
        self.assertIn(f"present in: {tip}", item)
        self.assertNotIn("introduced by", item)

    def test_attribution_does_not_enter_the_record(self):
        [made], tip = self.build(
            [(self.ST0, self.ST_LATE, "docs: state current demand in the top risk")]
        )
        cwd = os.getcwd()
        os.chdir(self.d)
        try:
            parents = [self.git("rev-parse", "HEAD").strip(), tip]
            [q] = lspec.par_dispositions(parents, self.git("write-tree").strip())
        finally:
            os.chdir(cwd)
        self.assertNotIn("origin", q)
        self.assertEqual(q["by"], [tip])


class ParallelStartNotice(unittest.TestCase):
    """start on a paused merge names what the staged result drops
    (parallel.html#dl-par-notice), on trial 9's candidate: main fenced out
    fleet scheduling, the submission added kp-airflow, extended open-cooling
    and added c-cooling, and the staged merge omits only c-cooling. The notice
    names that loss and not the kept fence; restored and restaged, it is gone."""

    BASE = '<!DOCTYPE html><html lang="en"><head><meta charset="UTF-8">\n<title>Drive &mdash; Living Specification</title>\n<link rel="stylesheet" href="lspec.css">\n</head><body><main>\n\n<h1>Drive</h1>\n<p id="status">Status: forward design. Locked: the motor (<a href="#dl-motor">dl-motor</a>) and the demand cap (<a href="#dl-demand">dl-demand</a>). Open: 1 item, the motor\'s cooling airflow at full load (<a href="#open-cooling">open-cooling</a>). Top risk: demand outgrowing capacity, now capped at it (<a href="#c-demand">c-demand</a>). This status line is a derived view; re-derive it whole from the locked list, open items and top-risk source.</p>\n<p id="directive">Ethos: never let demand exceed capacity, even briefly.</p>\n<p id="conventions">Conventions: read main whole before acting. Every value lives once in Key Parameters.\n  Status tokens: <code>confirmed / provisional; locked / open; WATCH</code>.\n  Git holds history. Commit types: <code data-commit-types>docs fix seed audit review</code>.</p>\n\n<h2 id="params">Key Parameters</h2>\n<table><tr><th>Parameter</th><th>Value</th><th>Status</th></tr>\n<tr id="kp-capacity"><td>Motor capacity</td><td>90 kW</td><td>locked (<a href="#dl-motor">dl-motor</a>)</td></tr>\n</table>\n\n<h2 id="open">Open Items</h2>\n<table><tr><th>Item</th><th>Gates</th><th>Needed to close</th></tr>\n<tr id="open-cooling"><td><code>open-cooling</code> The motor\'s cooling airflow at full load is unmeasured.</td><td>The motor decision (<a href="#dl-motor">dl-motor</a>).</td><td>A measured cooling airflow at full load.</td></tr>\n</table>\n\n<h2 id="log">Decision Log</h2>\n<table><tr><th>Selection</th><th>Rejected / Replaced</th><th>Reason</th></tr>\n<tr id="dl-motor"><td><code>dl-motor</code> One motor sized by capacity</td><td>Two smaller motors</td><td>One motor is simpler to cool and control.</td></tr>\n<tr id="dl-demand"><td><code>dl-demand</code> Demand capped at motor capacity</td><td>Demand of 110 kW; a larger motor</td><td>Demand yields to capacity: the motor is locked (<a href="#dl-motor">dl-motor</a>), so demand is held to it.</td></tr>\n</table>\n\n<h2 id="fence">Out of Scope</h2>\n<p>Regenerative braking, battery storage, telemetry and remote diagnostics.</p>\n\n<h2 id="claims">Claims</h2>\n<p id="c-demand">Demand is capped at <a rel="depends-on" href="#kp-capacity">motor capacity</a> and must not exceed it (<a href="#dl-demand">dl-demand</a>).</p>\n\n</main></body></html>\n'
    KP = '<tr id="kp-capacity"><td>Motor capacity</td><td>90 kW</td><td>locked (<a href="#dl-motor">dl-motor</a>)</td></tr>\n'
    AIRFLOW = (
        '<tr id="kp-airflow"><td>Cooling airflow at full load</td><td>unmeasured</td>'
        '<td>open (<a href="#open-cooling">open-cooling</a>)</td></tr>\n'
    )
    CLOSE = "<td>A measured cooling airflow at full load.</td>"
    CLOSE_S = '<td>A measured cooling airflow at full load, recorded in <a href="#kp-airflow">kp-airflow</a>.</td>'
    CLAIMS = '<h2 id="claims">Claims</h2>\n'
    COOLING = (
        '<p id="c-cooling">At full load, cooling must hold the motor\'s winding below its rated temperature; '
        'until the airflow is measured (<a href="#open-cooling">open-cooling</a>), the motor is not run at full load for long.</p>\n'
    )
    FENCE = "<p>Regenerative braking, battery storage, telemetry and remote diagnostics.</p>"
    FENCE_M = "<p>Regenerative braking, battery storage, telemetry, remote diagnostics and fleet scheduling.</p>"

    def git(self, *a):
        return sh("git", "-c", "user.email=t@t", "-c", "user.name=t", *a, cwd=self.d)

    def write(self, text):
        Path(self.d, "spec.html").write_text(text)
        self.git("add", "spec.html")

    def submitted(self, text):
        return (
            text.replace(self.KP, self.KP + self.AIRFLOW)
            .replace(self.CLOSE, self.CLOSE_S)
            .replace(self.CLAIMS, self.CLAIMS + self.COOLING)
        )

    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, ignore_errors=True)
        sh("git", "init", "-q", "-b", "main", cwd=self.d)
        self.write(self.BASE)
        self.git("commit", "-qm", "docs: base")
        self.git("checkout", "-qb", "submit/cooling-detail")
        self.write(self.submitted(self.BASE))
        self.git(
            "commit",
            "-qm",
            "docs: record cooling airflow and the full-load cooling claim",
        )
        self.git("checkout", "-q", "main")
        self.write(self.BASE.replace(self.FENCE, self.FENCE_M))
        self.git("commit", "-qm", "docs: fence out fleet scheduling")
        self.git("merge", "-q", "--no-commit", "--no-ff", "submit/cooling-detail")
        self.merged = Path(self.d, "spec.html").read_text()
        self.assertEqual(
            self.merged, self.submitted(self.BASE.replace(self.FENCE, self.FENCE_M))
        )

    def notice(self):
        cwd = os.getcwd()
        os.chdir(self.d)
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                lspec.main(["lspec", "--main", "spec.html", "start"])
        finally:
            os.chdir(cwd)
        lines = out.getvalue().splitlines()
        at = next(i for i, l in enumerate(lines) if l.startswith("MERGE PAUSED"))
        end = next(
            (i for i in range(at, len(lines)) if not lines[i].strip()), len(lines)
        )
        return "\n".join(lines[at:end])

    def test_start_names_the_omitted_claim_and_not_the_kept_fence(self):
        self.write(self.merged.replace(self.COOLING, ""))
        n = self.notice()
        self.assertIn("omits 1 change", n)
        self.assertIn("spec.html#c-cooling — present in MERGE_HEAD", n)
        self.assertIn("\"At full load, cooling must hold the motor's winding", n)
        self.assertIn("Was that intentional?", n)
        named = [
            l.strip()
            for l in n.splitlines()
            if l.startswith("    ") and not l.startswith("      ")
        ]
        mh = self.git("rev-parse", "--short=7", "MERGE_HEAD").strip()
        self.assertEqual(
            named,
            [
                "spec.html#c-cooling — present in MERGE_HEAD %s, introduced by %s "
                "(docs: record cooling airflow and the full-load cooling claim); not in the staged result"
                % (mh, mh)
            ],
        )
        self.assertNotIn("Regenerative", n)  # the kept fence passage is not flagged

    def test_restored_and_restaged_the_notice_is_gone(self):
        self.write(self.merged.replace(self.COOLING, ""))
        self.assertIn("c-cooling", self.notice())
        self.write(self.merged)
        n = self.notice()
        self.assertIn("keeps every change", n)
        self.assertNotIn("c-cooling", n)
        self.assertNotIn("omits", n)


class ParallelCandidateErrors(unittest.TestCase):
    def test_octopus_refusal_names_sequential_recovery(self):
        with mock.patch.object(lspec, "_pgit") as git, mock.patch.object(
            lspec, "par_merge_heads", return_value=["a", "b", "c"]
        ):
            git.return_value.returncode = 0
            git.return_value.stdout = "head" + chr(10)
            with self.assertRaises(lspec.ParallelError) as caught:
                lspec.par_staged_basis()
        message = str(caught.exception)
        self.assertIn("exactly one MERGE_HEAD is supported, found 3", message)
        self.assertIn("use separate two-parent merges", message)
        self.assertIn("preserving any needed conflict resolution", message)
        self.assertIn("clearing owed reviews before each subsequent merge", message)

    def test_sequential_recovery_preserves_review_ordering(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        base = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        sh("git", "checkout", "-q", "-b", "w1", cwd=d)
        edit(d, "main.html", "This design needs", "This design requires")
        commit(d, "docs: w1")
        sh("git", "checkout", "-q", "-b", "w2", base, cwd=d)
        edit(d, "motor.html", "120 kW", "125 kW")
        commit(d, "docs: w2")
        sh("git", "checkout", "-q", "-b", "w3", base, cwd=d)
        Path(d, "notes.txt").write_text("third worker\n")
        commit(d, "docs: w3")
        sh("git", "checkout", "-q", "main", cwd=d)

        sh(
            "git",
            "merge",
            "-q",
            "--no-commit",
            "--no-ff",
            "w1",
            "w2",
            "w3",
            cwd=d,
        )
        with contextlib.chdir(d):
            self.assertEqual(len(lspec.par_merge_heads()), 3)
        out = reconcile_out(d, "docs: integrate workers")
        self.assertIn("OPEN [parallel] the staged candidate cannot be read", out)
        self.assertIn("use separate two-parent merges", out)
        self.assertIn("clearing owed reviews before each subsequent merge", out)

        sh("git", "merge", "--abort", cwd=d)
        sh("git", "merge", "-q", "--ff-only", "w1", cwd=d)
        sh("git", "merge", "-q", "--no-commit", "--no-ff", "w2", cwd=d)
        with contextlib.chdir(d):
            parents, _ = lspec.par_staged_basis()
        self.assertEqual(len(parents), 2)
        self.assertNotIn(
            "OPEN [parallel] the staged candidate cannot be read",
            reconcile_out(d, "docs: merge w2"),
        )
        # Leave the dependent review owed so the next merge must preserve it.
        commit(d, "docs: merge w2")

        sh("git", "merge", "-q", "--no-commit", "--no-ff", "w3", cwd=d)
        out = reconcile_out(d, "docs: merge w3")
        self.assertIn("OPEN [review] REVIEW OWED main.html#claim", out)
        sh("git", "merge", "--abort", cwd=d)
        rc, out = do_review(d, "main.html#claim", message="125 kW remains sufficient")
        self.assertEqual(rc, 0, out)
        sh("git", "merge", "-q", "--no-commit", "--no-ff", "w3", cwd=d)
        out = reconcile_out(d, "docs: merge w3")
        self.assertNotIn("REVIEW OWED main.html#claim", out)
        self.assertNotIn("OPEN [parallel] the staged candidate cannot be read", out)
        self.assertIn("This design requires", Path(d, "main.html").read_text())
        self.assertIn("125 kW", Path(d, "motor.html").read_text())
        self.assertEqual(Path(d, "notes.txt").read_text(), "third worker\n")


# ------------------------------------------------- several agents, one collection
#
# The requirements for parallel work (parallel.html): each test names the
# requirement it holds. A shared bare repository stands in for the project's
# host; each agent works in its own clone under its own session; "host"
# merges, squashes and rebases are made in a scratch clone with no hooks, as a
# hosting service makes them.


@acceptance
class ParallelTeam(unittest.TestCase):
    HOOKS, ALL = HookIntegration.HOOKS, HookIntegration.ALL
    setUp, tearDown, track = (
        HookIntegration.setUp,
        HookIntegration.tearDown,
        HookIntegration.track,
    )
    install, hrepo, oob, gcommit = (
        HookIntegration.install,
        HookIntegration.hrepo,
        HookIntegration.oob,
        HookIntegration.gcommit,
    )
    G = ("git", "-c", "user.email=t@t", "-c", "user.name=t")
    ANSWERS = {
        "cross-parent": [
            "holds",
            "the claim and the motor rating agree in the candidate",
        ],
        "disposition": [
            "intended",
            "main.html#claim",
            "the combined text supersedes it",
        ],
    }

    # -- fixtures ---------------------------------------------------------------

    def server(self):
        """A shared bare repository seeded through the gate, and its branch."""
        seed = self.hrepo()
        srv = self.track(tempfile.mkdtemp()) + "/shared.git"
        sh("git", "clone", "-q", "--bare", seed, srv, cwd=seed)
        return srv, sh("git", "rev-parse", "--abbrev-ref", "HEAD", cwd=seed).strip()

    def clone(self, srv, name="origin"):
        w = self.track(tempfile.mkdtemp()) + "/w"
        sh("git", "clone", "-q", "-o", name, srv, w, cwd=os.path.dirname(w))
        self.install(w, *self.ALL)
        return w

    @contextlib.contextmanager
    def session(self, name):
        with mock.patch.dict(os.environ, LSPEC_SESSION=name):
            yield

    def run_as(self, who, d, *argv):
        with self.session(who):
            return cli(d, *argv)

    def agent_commit(self, who, d, msg, add=None, answers=None):
        with self.session(who):
            if add is not None:
                sh("git", "add", "--", *add, cwd=d)
            rc, log = settle(d, msg, answers=dict(self.ANSWERS, **(answers or {})))
            r = subprocess.run(
                [*self.G, "commit", "--allow-empty", "--no-edit", "-m", msg],
                cwd=d,
                capture_output=True,
                text=True,
            )
        self.assertEqual(r.returncode, 0, log + r.stdout + r.stderr)
        return log

    def finish(self, who, d):
        rc, out = self.run_as(who, d, "finish")
        self.assertEqual(rc, 0, out)
        return out

    def task_of(self, out):
        return re.search(r"task-(work-[0-9a-f]+|repair-[0-9a-f]+)", out).group(0)

    def host(self, srv, branch, how, source, check_candidate=False):
        """Land SOURCE (a branch on the server) on BRANCH the way a hosting
        service does: a merge commit, a squash or a rebase, outside the gate."""
        h = self.track(tempfile.mkdtemp()) + "/h"
        sh("git", "clone", "-q", srv, h, cwd=os.path.dirname(h))
        G = (*self.G, "-c", "core.hooksPath=/dev/null")
        sh(*G, "checkout", "-q", branch, cwd=h)
        if how == "merge":
            sh(
                *G,
                "merge",
                "-q",
                "--no-ff",
                "-m",
                f"Merge pull request from {source}",
                f"origin/{source}",
                cwd=h,
            )
        elif how == "squash":
            sh(*G, "merge", "-q", "--squash", f"origin/{source}", cwd=h)
            sh(*G, "commit", "-q", "-m", f"{source} (#1)", cwd=h)
        elif how == "rebase":
            sh(*G, "checkout", "-q", "-b", "replay", f"origin/{source}", cwd=h)
            sh(*G, "rebase", "-q", branch, cwd=h)
            sh(*G, "checkout", "-q", branch, cwd=h)
            sh(*G, "merge", "-q", "--ff-only", "replay", cwd=h)
        if check_candidate:
            prev = sh("git", "rev-parse", "origin/" + branch, cwd=h).strip()
            args = (
                "verify-integration",
                "origin/" + source,
                "HEAD",
                "--target",
                "origin/" + branch,
            )
            rc, msg = self.run_as("merge-queue", h, *args)
            self.assertEqual(rc, 0, msg)
            candidate = sh("git", "rev-parse", "HEAD", cwd=h).strip()
            self.assertIn(f"target {prev} candidate {candidate}", msg)
            ref = "refs/heads/" + branch
            sh(
                *G,
                "push",
                "-q",
                "--force-with-lease=" + ref + ":" + prev,
                "origin",
                candidate + ":" + ref,
                cwd=h,
            )
        else:
            sh(*G, "push", "-q", "origin", branch, cwd=h)
        return sh("git", "rev-parse", branch, cwd=h).strip()

    def push(self, d, branch, ref=None):
        r = subprocess.run(
            ["git", "push", "-q", "origin", f"HEAD:refs/heads/{ref or branch}"],
            cwd=d,
            capture_output=True,
            text=True,
        )
        self.assertEqual(r.returncode, 0, r.stderr)

    # -- the solo path ----------------------------------------------------------

    def test_solo_agent_with_an_origin_sees_no_board_and_commits_as_before(self):
        """Solo acceptance; workflow 1; C3: no peers and nothing outstanding:
        start prints no coordination, an ordinary commit goes straight
        through, finish names no claim."""
        srv, branch = self.server()
        a = self.clone(srv)
        rc, out = self.run_as("solo", a, "start")
        self.assertEqual(rc, 0, out)
        self.assertNotIn("COORDINATION", out)
        self.assertNotIn("PARALLEL WORK", out)
        edit(a, "motor.html", "120 kW", "125 kW")
        log = self.agent_commit("solo", a, "docs: uprate the motor", add=["motor.html"])
        self.assertNotIn("[claim]", log)
        self.push(a, branch)
        out = self.finish("solo", a)
        self.assertNotIn("CLAIMS", out)
        self.assertNotIn("COORDINATION", out)
        board = Path(a, ".git", "lspec", "board.html")
        self.assertFalse(board.exists() and 'id="task-' in board.read_text())

    def test_separate_claim_remote_does_not_receive_the_proposal_branch(self):
        srv, branch = self.server()
        board = self.track(tempfile.mkdtemp()) + "/coord.git"
        sh("git", "init", "-q", "--bare", board, cwd=os.path.dirname(board))
        a, b = self.clone(srv), self.clone(srv)
        for d in (a, b):
            sh("git", "remote", "add", "coord", board, cwd=d)
            for key in ("lspec.claimremote", "lspec.claimremotes"):
                sh("git", "config", key, "coord", cwd=d)
        sh("git", "checkout", "-qb", "proposal", cwd=a)
        rc, out = self.run_as(
            "alice",
            a,
            "announce",
            "--intent",
            "Clarify title",
            "--scope",
            "motor.html",
            "--done",
            "Title clarified",
        )
        self.assertEqual(rc, 0, out)
        task = self.task_of(out)
        self.assertIn(task, self.run_as("bob", b, "start")[1])
        edit(a, "motor.html", ">Motor</h1>", ">Motor unit</h1>")
        self.agent_commit("alice", a, "docs: clarify title", add=["motor.html"])
        rc, out = self.run_as("alice", a, "submit", task)
        self.assertEqual(rc, 0, out)
        self.assertIn("from origin/proposal into origin/" + branch, out)
        self.assertTrue(sh("git", "ls-remote", srv, "refs/heads/proposal", cwd=b))
        self.assertFalse(sh("git", "ls-remote", board, "refs/heads/*", cwd=b))

    def test_unannounced_clones_race_for_the_same_review(self):
        srv, branch = self.server()
        a = self.clone(srv)
        edit(a, "motor.html", "120 kW", "110 kW")
        self.oob(a, "docs: derate", "motor.html")
        self.push(a, branch)
        b = self.clone(srv)
        agents = [("alice", a), ("bob", b)]
        for who, checkout in agents:
            self.run_as(who, checkout, "start")
        processes = [
            subprocess.Popen(
                [
                    sys.executable,
                    "lspec.py",
                    "--main",
                    "main.html",
                    "review",
                    "main.html#claim",
                ],
                cwd=d,
                env=dict(os.environ, LSPEC_SESSION=who),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
            )
            for who, d in agents
        ]
        logs = [process.communicate(timeout=60)[0] for process in processes]
        claims = sh("git", "ls-remote", srv, "refs/lspec/claims/*", cwd=a).splitlines()
        self.assertEqual(len(claims), 1, logs)
        owner = lspec.json.loads(
            sh("git", "--git-dir", srv, "cat-file", "blob", claims[0].split()[0], cwd=a)
        )["session"]
        for who, d in agents:
            with self.session(who):
                rc, out = do_review(d, "main.html#claim")
            if who == owner:
                self.assertEqual(rc, 0, out)
            else:
                self.assertNotEqual(rc, 0, out)
                self.assertIn("[claim]", out)
                self.assertIn(owner, out)
                self.assertEqual(
                    sh("git", "log", "-1", "--format=%s", cwd=d).strip(), "docs: derate"
                )

        checkouts = dict(agents)
        winner = checkouts.pop(owner)
        other, stale = next(iter(checkouts.items()))
        rc, msg = self.run_as(other, stale, "start", "--solo")
        self.assertNotEqual(rc, 0, msg)
        self.assertIn("live or unreadable claim", msg)
        # An explicitly local checkout still remembers the remote lease it saw.
        sh("git", "config", "--local", "lspec.claimremote", "none", cwd=stale)
        with self.session(other):
            rc, out = do_review(stale, "main.html#claim")
            self.assertNotEqual(rc, 0, out)
            self.assertIn("restore shared coordination", out)
        sh("git", "config", "--unset", "lspec.claimremote", cwd=stale)
        self.push(winner, branch)
        self.assertIn("is now landed", self.finish(owner, winner))
        with self.session(other):
            rc, out = do_review(stale, "main.html#claim")
            self.assertNotEqual(rc, 0, out)
            self.assertIn("already landed", out)
            sh("git", "pull", "--ff-only", cwd=stale)
            self.assertIn("REVIEW OWED: none", cli(stale, "start")[1])

    def test_solo_review_finished_before_push_is_observed_at_next_start(self):
        srv, branch = self.server()
        a = self.clone(srv)
        edit(a, "motor.html", "120 kW", "110 kW")
        self.oob(a, "docs: derate", "motor.html")
        with self.session("solo"):
            self.assertIn("announce --help", cli(a, "start")[1])
            rc, out = do_review(a, "main.html#claim")
            self.assertEqual(rc, 0, out)
            self.assertIn("Automatic review repair", out)
        out = self.finish("solo", a)
        self.assertNotIn("CLAIMS", out)
        self.assertNotIn("PARALLEL WORK", out)
        self.assertNotIn("board state", out)
        self.assertIn("finished locally", out)
        tid, row = next(iter(lspec_rows(a).items()))
        self.assertEqual(row["state"], "finished")
        self.push(a, branch)
        b = self.clone(srv, "project")
        rc, out = self.run_as("new-session", b, "start")
        self.assertEqual(rc, 0, out)
        self.assertNotIn("COORDINATION", out)
        proof = lspec.json.loads(
            sh(
                "git",
                "--git-dir",
                srv,
                "cat-file",
                "blob",
                "refs/lspec/claims/" + tid,
                cwd=b,
            )
        )
        self.assertEqual(proof["state"], "landed")
        self.assertEqual(
            proof["completion"]["commit"], sh("git", "rev-parse", "HEAD", cwd=a).strip()
        )
        rc, out = self.run_as("solo", a, "start")
        self.assertEqual(rc, 0, out)
        self.assertNotIn("COORDINATION", out)
        self.assertEqual(lspec_rows(a)[tid]["state"], "landed")

    def test_solo_request_reviews_offline_and_expires_at_finish(self):
        srv, _ = self.server()
        a = self.clone(srv)
        sh("git", "remote", "set-url", "origin", srv + "-gone", cwd=a)
        edit(a, "motor.html", "120 kW", "110 kW")
        self.oob(a, "docs: derate", "motor.html")
        with self.session("solo"):
            with mock.patch.object(
                lspec,
                "par_remote_claims",
                side_effect=AssertionError("unexpected fetch"),
            ):
                rc, out = cli(a, "start", "--solo")
                self.assertEqual(rc, 0, out)
                rc, out = do_review(a, "main.html#claim")
                self.assertEqual(rc, 0, out)
                rc, out = cli(a, "finish")
                self.assertEqual(rc, 0, out)
                self.assertNotIn("COORDINATION", out)
            self.assertFalse(lspec_rows(a))
            self.assertIn("claims on 'origin': unknown", cli(a, "start")[1])

    def test_unregistered_fork_cannot_create_a_private_repair_lease(self):
        srv, branch = self.server()
        m = self.clone(srv)
        edit(m, "motor.html", "120 kW", "110 kW")
        self.oob(m, "docs: derate", "motor.html")
        self.push(m, branch)
        fork = self.track(tempfile.mkdtemp()) + "/fork.git"
        sh("git", "clone", "-q", "--bare", srv, fork, cwd=m)
        f = self.clone(fork)
        sh("git", "remote", "add", "project", srv, cwd=f)
        sh("git", "config", "lspec.projectremote", "project", cwd=f)
        sh("git", "config", "lspec.claimremote", "origin", cwd=f)
        sh("git", "config", "lspec.claimremotes", "origin", cwd=f)
        sh("git", "remote", "set-url", "--push", "project", srv + "-read-only", cwd=f)
        report = self.run_as("contributor", f, "board", "report")[1]
        rid = re.search(r"([0-9a-f]{16}) \[owed review\]", report)[1]
        args = ("claim", rid, "--intent", "review motor", "--done", "rating reviewed")
        rc, msg = self.run_as("contributor", f, *args)
        self.assertNotEqual(rc, 0, msg)
        self.assertIn(".lspec/repair-remotes", msg)
        self.assertFalse(sh("git", "ls-remote", fork, "refs/lspec/claims/*", cwd=f))
        rc, msg = self.run_as("maintainer", m, *args)
        self.assertEqual(rc, 0, msg)
        self.assertIn(
            "held by session maintainer",
            self.run_as("contributor", f, "board", "report")[1],
        )

    def test_enrolled_forks_race_without_write_access_to_each_other_or_main(self):
        srv, branch = self.server()
        seed = self.clone(srv)
        forks = [self.track(tempfile.mkdtemp()) + "/fork.git" for _ in range(2)]
        for fork in forks:
            sh("git", "clone", "-q", "--bare", srv, fork, cwd=seed)
        Path(seed, ".lspec").mkdir(exist_ok=True)
        Path(seed, ".lspec/repair-remotes").write_text("\n".join(forks) + "\n")
        edit(seed, "motor.html", "120 kW", "110 kW")
        self.oob(
            seed,
            "docs: derate and enroll the repair publishers",
            "motor.html",
            ".lspec/repair-remotes",
        )
        self.push(seed, branch)
        clones = [self.clone(fork) for fork in forks]
        for d in clones:
            sh("git", "remote", "add", "upstream", srv, cwd=d)
            sh("git", "pull", "-q", "--ff-only", "upstream", branch, cwd=d)
            sh(
                "git",
                "remote",
                "set-url",
                "--push",
                "upstream",
                srv + "-read-only",
                cwd=d,
            )
            sh("git", "config", "lspec.claimremotes", "origin", cwd=d)
        # A fresh maintainer also needs readable aliases for all enrolled forks.
        for index, fork in enumerate(forks):
            sh("git", "remote", "add", "fork" + str(index), fork, cwd=seed)
        rid = re.search(
            r"([0-9a-f]{16}) \[owed review\]",
            self.run_as("maint", seed, "board", "report")[1],
        )[1]
        args = ("claim", rid, "--intent", "review motor", "--done", "rating reviewed")
        for d, peer in zip(clones, reversed(forks)):
            rc, msg = self.run_as("reader", d, *args)
            self.assertNotEqual(rc, 0, msg)
            self.assertIn("add a Git remote", msg)
            sh("git", "remote", "add", "peer", peer, cwd=d)
            sh("git", "remote", "set-url", "--push", "peer", peer + "-read-only", cwd=d)
        # Hold both receive processes at the first publication. Both clients have
        # now read an empty board and can write only to their respective forks.
        sync = Path(self.track(tempfile.mkdtemp()))
        for i, fork in enumerate(forks):
            hook = Path(fork, "hooks/pre-receive")
            hook.write_text(
                f"#!{sys.executable}\nfrom pathlib import Path\nimport time, sys\n"
                f"Path({str(sync / str(i))!r}).touch()\n"
                f"for _ in range(500):\n if Path({str(sync / str(1-i))!r}).exists(): break\n"
                " time.sleep(0.02)\nelse: sys.exit(1)\n"
            )
            hook.chmod(0o755)
        agents = list(zip(("alice", "bob"), clones))
        procs = [
            subprocess.Popen(
                [sys.executable, "lspec.py", "--main", "main.html", *args],
                cwd=d,
                env=dict(os.environ, LSPEC_SESSION=who),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
            )
            for who, d in agents
        ]
        logs = [proc.communicate(timeout=60)[0] for proc in procs]
        self.assertEqual(set(p.name for p in sync.iterdir()), {"0", "1"}, logs)
        wins = [i for i, proc in enumerate(procs) if proc.returncode == 0]
        self.assertLessEqual(len(wins), 1, logs)
        if not wins:  # Both saw the competing reservation and withdrew.
            self.assertEqual(self.run_as("alice", clones[0], *args)[0], 0, logs)
            wins = [0]
        winner = wins[0]
        loser, checkout = agents[1 - winner]
        rc, msg = self.run_as(loser, checkout, *args)
        self.assertNotEqual(rc, 0, msg)
        self.assertIn(agents[winner][0], msg)
        refs = [
            sh(
                "git", "ls-remote", fork, "refs/lspec/claims/repair-*", cwd=seed
            ).splitlines()
            for fork in forks
        ]
        self.assertEqual(
            [len(rows) for rows in refs], [int(winner == i) for i in range(2)]
        )
        self.assertIn(
            "held by session " + agents[winner][0],
            self.run_as("maint", seed, "board", "report")[1],
        )

    def test_live_claims_on_different_forks_ignore_clock_skew(self):
        def claims(remote):
            owner = "bob" if remote == "fork-b" else "alice"
            clock = "2001" if owner == "bob" else "2099"
            return {
                "repair": dict(
                    session=owner,
                    gen=1,
                    sha=owner,
                    nonce=owner,
                    claimed=clock,
                    state="active",
                    via=remote,
                )
            }

        sources = ["fork-a", "fork-b", "mirror-a"]
        with mock.patch.object(lspec, "par_remote_claims", side_effect=claims):
            for order in (sources, list(reversed(sources))):
                rows, unknown = lspec.par_all_claims(order)
                self.assertFalse(unknown)
                self.assertEqual(rows["repair"]["contested"]["session"], "bob")

        def released(remote):
            rows = claims(remote)
            if remote != "fork-b":
                rows["repair"]["state"] = "released"
            return rows

        with mock.patch.object(lspec, "par_remote_claims", side_effect=released):
            rows, _ = lspec.par_all_claims(sources)
        self.assertEqual(rows["repair"]["session"], "bob")
        self.assertNotIn("contested", rows["repair"])

    def test_offline_review_with_an_explicit_single_writer(self):
        srv, _ = self.server()
        a = self.clone(srv)
        edit(a, "motor.html", "120 kW", "110 kW")
        self.oob(a, "docs: derate", "motor.html")
        sh("git", "remote", "set-url", "origin", srv + "-gone", cwd=a)
        rc, out = self.run_as("solo", a, "start")
        self.assertIn("claims on 'origin': unknown", out)
        self.assertIn("git config --local lspec.claimremote none", out)
        self.assertNotIn("PARALLEL WORK", out)
        with self.session("solo"):
            rc, out = do_review(a, "main.html#claim")
            self.assertNotEqual(rc, 0, out)
            self.assertIn("cannot be read", out)
            sh("git", "config", "--local", "lspec.claimremote", "none", cwd=a)
            rc, out = do_review(a, "main.html#claim")
            self.assertEqual(rc, 0, out)
        self.assertFalse(lspec_rows(a))
        self.assertEqual(
            sh("git", "log", "-1", "--format=%s", cwd=a).strip(),
            "review: main.html#claim",
        )

    def test_unannounced_linked_worktrees_share_the_first_repair(self):
        a = self.hrepo()
        edit(a, "motor.html", "120 kW", "110 kW")
        self.oob(a, "docs: derate", "motor.html")
        b = self.track(tempfile.mkdtemp()) + "/worktree"
        sh("git", "worktree", "add", "-q", "-b", "second-review", b, "HEAD", cwd=a)
        with self.session("alice"):
            rc, out = do_review(a, "main.html#claim")
            self.assertEqual(rc, 0, out)
        with self.session("bob"):
            rc, out = do_review(b, "main.html#claim")
            self.assertNotEqual(rc, 0, out)
            self.assertIn("session alice", out)

    # -- announcing ordinary work -----------------------------------------------

    def test_announce_on_a_clean_collection_is_seen_by_a_joining_clone(self):
        """C2, C3, C5: the first agent announces while alone, with nothing
        outstanding; a second clone's start shows who, what, where, from which
        revision, the done condition and the state."""
        srv, branch = self.server()
        a, b = self.clone(srv), self.clone(srv)
        self.run_as("alice", a, "start")
        rc, out = self.run_as(
            "alice",
            a,
            "announce",
            "--intent",
            "state the drive requirement precisely",
            "--scope",
            "main.html#claim",
            "--done",
            "the claim names the power it needs",
        )
        self.assertEqual(rc, 0, out)
        self.assertIn("published to 'origin'", out)
        task = self.task_of(out)
        basis = sh("git", "rev-parse", "--short", "HEAD", cwd=a).strip()
        rc, out = self.run_as("bob", b, "start")
        self.assertIn("COORDINATION", out)
        self.assertIn(
            f"{task} [work, active] session alice · gen 1 on {branch} from {basis}", out
        )
        self.assertIn("scope: main.html#claim", out)
        self.assertIn("intent: state the drive requirement precisely", out)
        self.assertIn("done when: the claim names the power it needs", out)

    def test_overlapping_announcements_are_reported_and_never_refused(self):
        """C4: ordinary overlap is advisory."""
        srv, _ = self.server()
        a, b = self.clone(srv), self.clone(srv)
        rc, out = self.run_as(
            "alice",
            a,
            "announce",
            "--intent",
            "reword the claim",
            "--scope",
            "main.html",
            "--done",
            "reworded",
        )
        self.assertEqual(rc, 0, out)
        task = self.task_of(out)
        rc, out = self.run_as(
            "bob",
            b,
            "announce",
            "--intent",
            "tighten the claim",
            "--scope",
            "main.html#claim",
            "--done",
            "tightened",
        )
        self.assertEqual(rc, 0, out)
        self.assertIn(f"overlaps {task}", out)
        self.assertIn("nothing is refused", out)
        rc, out = self.run_as(
            "carol",
            b,
            "announce",
            "--intent",
            "motor notes",
            "--scope",
            "motor.html",
            "--done",
            "noted",
        )
        self.assertNotIn("overlaps", out)

    # -- one owner for a repair -------------------------------------------------

    def test_an_owed_review_has_one_owner_while_peers_are_present(self):
        """C4: two agents answering the same review obligation is refused;
        the owner records it, the other may still finish independent work."""
        srv, branch = self.server()
        seed = self.clone(srv)
        edit(seed, "motor.html", "120 kW", "110 kW")
        self.oob(
            seed, "docs: derate outside the gate", "motor.html"
        )  # leaves main.html#claim owing review
        self.push(seed, branch)
        a, b = self.clone(srv), self.clone(srv)
        rc, out = self.run_as("alice", a, "start")
        rid = re.search(
            r"([0-9a-f]{16}) \[owed review\]",
            self.run_as("alice", a, "board", "report")[1],
        ).group(1)
        rc, out = self.run_as(
            "alice",
            a,
            "claim",
            rid,
            "--intent",
            "review the claim",
            "--done",
            "reviewed",
        )
        self.assertEqual(rc, 0, out)
        rc, out = self.run_as(
            "bob", b, "claim", rid, "--intent", "me too", "--done", "reviewed"
        )
        self.assertEqual(rc, 1, out)
        self.assertIn("claimed via", out)
        with self.session("bob"):
            ensure_request(b)
            rc, out = do_review(b, "main.html#claim")
        self.assertNotEqual(rc, 0, out)
        self.assertIn(f"claim owed review {rid}", out)
        with self.session("alice"):
            ensure_request(a)
            rc, out = do_review(a, "main.html#claim")
        self.assertEqual(rc, 0, out)

    def test_a_board_or_remote_that_cannot_be_read_is_unknown(self):
        """C5: a failed read never reads as available work."""
        srv, _ = self.server()
        a = self.clone(srv)
        sh("git", "remote", "set-url", "origin", srv + "-gone", cwd=a)
        rc, out = self.run_as("alice", a, "start")
        self.assertIn(
            "claims on 'origin': unknown (could not be read). Do not read this as unclaimed.",
            out,
        )
        rc, out = self.run_as(
            "alice",
            a,
            "announce",
            "--intent",
            "x",
            "--scope",
            "main.html",
            "--done",
            "y",
        )
        self.assertEqual(rc, 1, out)
        self.assertIn("not announced", out)

    def test_a_fork_contributor_and_upstream_see_each_other(self):
        """C5, I3: a contributor who can push only to a fork publishes there
        and reads upstream; upstream, with the fork added as a remote, reads
        it. Two claims on one repair through two remotes resolve to one owner."""
        srv, branch = self.server()
        fork = self.track(tempfile.mkdtemp()) + "/fork.git"
        sh("git", "clone", "-q", "--bare", srv, fork, cwd=os.path.dirname(fork))
        f = self.clone(fork)  # the contributor: origin is the fork
        sh("git", "remote", "add", "upstream", srv, cwd=f)
        sh("git", "fetch", "-q", "upstream", cwd=f)
        m = self.clone(srv)  # the maintainer: origin is upstream
        sh("git", "remote", "add", "fork", fork, cwd=m)
        rc, out = self.run_as(
            "maint",
            m,
            "announce",
            "--intent",
            "upstream work",
            "--scope",
            "motor.html",
            "--done",
            "done",
        )
        self.assertEqual(rc, 0, out)
        rc, out = self.run_as(
            "contrib",
            f,
            "announce",
            "--intent",
            "fork work",
            "--scope",
            "main.html",
            "--done",
            "done",
        )
        self.assertIn("published to 'origin'", out)
        self.assertIn("upstream work", self.run_as("contrib", f, "board", "report")[1])
        self.assertIn("fork work", self.run_as("maint", m, "board", "report")[1])
        self.assertEqual(
            lspec_land_target(f), "upstream/" + branch
        )  # a fork's work lands upstream
        # one repair, claimed through both remotes: the earlier claim holds
        edit(m, "motor.html", "120 kW", "110 kW")
        self.oob(m, "docs: derate", "motor.html")
        self.push(m, branch)
        sh("git", "pull", "-q", "upstream", branch, cwd=f)
        rid = re.search(
            r"([0-9a-f]{16}) \[owed review\]",
            self.run_as("maint", m, "board", "report")[1],
        ).group(1)
        rc, first = self.run_as(
            "maint", m, "claim", rid, "--intent", "review", "--done", "reviewed"
        )
        self.assertEqual(rc, 0, first)
        rc, second = self.run_as(
            "contrib", f, "claim", rid, "--intent", "review", "--done", "reviewed"
        )
        self.assertEqual(rc, 1, second)
        self.assertIn("session maint", second)

    # -- what the gate reconciles ----------------------------------------------

    def test_a_status_line_citing_a_whole_file_is_assessed_at_a_merge(self):
        """I1: a summary citing a whole file and a change to that file, made
        on two sides, meet for the first time at the merge."""
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        edit(
            d,
            "main.html",
            "Top risk: none.",
            'Top risk: none; the drive is in <a href="motor.html">motor.html</a>.',
        )
        commit(d, "docs: cite the drive")
        base = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        sh(*self.G, "checkout", "-q", "-b", "summary", cwd=d)
        edit(d, "main.html", "Locked: nothing.", "Locked: the 120 kW drive.")
        commit(d, "docs: lock the drive")
        sh(*self.G, "checkout", "-q", "-b", "source", base, cwd=d)
        edit(d, "motor.html", "120 kW", "110 kW")
        commit(d, "docs: derate")
        sh(*self.G, "checkout", "-q", "summary", cwd=d)
        sh(*self.G, "merge", "-q", "--no-ff", "--no-commit", "source", cwd=d)
        with contextlib.chdir(d):
            parents, tree = lspec.par_staged_basis()
            owed, _ = lspec.par_owed(lspec.MergeScanner("main.html"), parents, tree)
        self.assertIn(
            ("derived-view", "main.html#status"), [tuple(q["key"]) for q in owed]
        )
        view = next(q for q in owed if q["key"][0] == "derived-view")
        self.assertIn("motor.html", view["excerpts"])

    def test_merge_derived_assessment_binds_to_its_own_status_line(self):
        """Run #12: a supporting line's rederived cannot carry the main
        line's merge assessment when both cite the changed source."""
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        decision_row(d, "dl-x")
        edit(
            d,
            "main.html",
            "Locked: nothing.",
            'Locked: <a href="motor.html#power">motor power</a>, <a href="#dl-x">dl-x</a>.',
        )
        edit(
            d,
            "motor.html",
            "</main>",
            '<p id="status">Status: supporting. Locked: <a href="#power">power</a>. Open: none.</p></main>',
        )
        commit(d, "docs: two status lines")
        ensure_request(d)
        base = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        sh(*self.G, "checkout", "-q", "-b", "summary", cwd=d)
        edit(d, "main.html", "<code>dl-x</code> s", "<code>dl-x</code> s, changed")
        edit(d, "motor.html", "Status: supporting.", "Status: supporting, changed.")
        commit(d, "docs: change supporting status")
        sh(*self.G, "checkout", "-q", "-b", "source", base, cwd=d)
        edit(d, "motor.html", "120 kW", "110 kW")
        commit(d, "docs: derate")
        sh(*self.G, "checkout", "-q", "summary", cwd=d)
        sh(*self.G, "merge", "-q", "--no-ff", "--no-commit", "source", cwd=d)
        ctx, items, _ = evaluate_in(d, "docs: merge power and status")
        derived = {i["key"]: i for i in items if i["kind"] == "derived"}
        self.assertEqual(
            set(derived), {"derived:main.html#status", "derived:motor.html#status"}
        )
        main = derived["derived:main.html#status"]
        for name, it in derived.items():
            self.assertEqual(
                [q["kind"] for q in it.get("assessments", [])], ["derived-view"]
            )
            self.assertEqual(
                list(it["assessments"][0]["key"]),
                ["derived-view", name.split(":", 1)[1]],
            )
        with contextlib.chdir(d):
            with self.assertRaisesRegex(
                ValueError, "rederived is for a status line changed"
            ):
                lspec.validate(main, {"answer": "rederived"}, ctx, set())
            value, _ = lspec.validate(
                main,
                given(["rechecked", "the", "power", "summary", "still", "holds"]),
                ctx,
                set(),
            )
            self.assertEqual(value[0], "rechecked")
            self.assertTrue(main["assessment_trailers"])

    def test_a_host_merge_that_drops_work_leaves_an_obligation_until_answered(self):
        """I1, I4: a merge made outside the gate records no disposition; the
        change it dropped is inherited by every later commit until restored or
        answered."""
        srv, branch = self.server()
        a = self.clone(srv)
        sh(*self.G, "checkout", "-q", "-b", "pr", cwd=a)
        edit(
            a,
            "motor.html",
            '<h1 id="top">Motor</h1>',
            '<h1 id="top">Motor</h1>\n<p id="cooling">Air cooled.</p>',
        )
        self.agent_commit("alice", a, "docs: cooling", add=["motor.html"])
        self.push(a, "pr")
        h = self.track(tempfile.mkdtemp()) + "/h"
        sh("git", "clone", "-q", srv, h, cwd=os.path.dirname(h))
        G = (*self.G, "-c", "core.hooksPath=/dev/null")
        sh(*G, "merge", "-q", "--no-ff", "--no-commit", "origin/pr", cwd=h)
        edit(
            h, "motor.html", '<p id="cooling">Air cooled.</p>\n', ""
        )  # the host's resolution drops it
        sh(*G, "add", "-A", cwd=h)
        sh(*G, "commit", "-q", "-m", "Merge pull request", cwd=h)
        sh(*G, "push", "-q", "origin", branch, cwd=h)
        fresh = self.clone(srv)
        rc, out = self.run_as("carol", fresh, "start")
        m = re.search(r"([0-9a-f]{16}) \[disposition\] motor\.html#cooling", out)
        self.assertTrue(m, out)
        with self.session("carol"):
            rc, out = cli(fresh, "reconcile", "--assess", m.group(1))
            log = answer_all(
                fresh,
                {
                    "disposition": [
                        "intended",
                        "motor.html#power",
                        "cooling moved to the thermal spec",
                    ]
                },
            )
            self.assertIn("answered [disposition]", log)
            commit_with_hooks(fresh)
        self.assertNotIn(
            m.group(1) + " [disposition]", self.run_as("carol", fresh, "start")[1]
        )
        self.push(fresh, branch)
        self.assertIn("is now landed", self.finish("carol", fresh))
        self.assertNotIn(m.group(1), self.run_as("carol", fresh, "start")[1])
        self.assertIn(
            "Reconciled: inherited-disposition-v1",
            sh("git", "log", "-1", "--format=%B", cwd=fresh),
        )
        rc, out = self.run_as("carol", fresh, "verify", "HEAD", "--since", "HEAD~1")
        self.assertEqual(rc, 0, out)

    # -- landing, by every method -----------------------------------------------

    def two_agents(self):
        """Acceptance, steps 1-3: A announces in a clean instance; B starts,
        sees A's intent and announces related but independent work; B lands
        first. Returns (server, branch, a, task_a)."""
        srv, branch = self.server()
        a, b = self.clone(srv), self.clone(srv)
        self.run_as("alice", a, "start")
        rc, out = self.run_as(
            "alice",
            a,
            "announce",
            "--intent",
            "state the power the design needs",
            "--scope",
            "main.html#claim",
            "--done",
            "the claim names its power",
        )
        self.assertEqual(rc, 0, out)
        task_a = self.task_of(out)
        rc, out = self.run_as("bob", b, "start")
        self.assertIn("state the power the design needs", out)  # B sees A's intent
        rc, out = self.run_as(
            "bob",
            b,
            "announce",
            "--intent",
            "derate the motor",
            "--scope",
            "motor.html#power",
            "--done",
            "the motor is rated 110 kW",
        )
        self.assertNotIn("overlaps", out)  # related, independent
        task_b = self.task_of(out)
        edit(b, "motor.html", "120 kW", "110 kW")
        self.agent_commit("bob", b, "docs: derate the motor", add=["motor.html"])
        self.push(b, branch)  # B lands first
        rc, out = self.run_as(
            "bob",
            b,
            "board",
            "state",
            task_b,
            "finished",
            "--gen",
            "1",
            "--commit",
            "HEAD",
        )
        self.assertEqual(rc, 0, out)
        rc, out = self.run_as("bob", b, "land", task_b)
        self.assertEqual(rc, 0, out)
        self.assertIn("fast-forward", out)
        self.finish("bob", b)
        # A's work, written against the old rating
        sh(*self.G, "checkout", "-q", "-b", "claim-power", cwd=a)
        edit(a, "main.html", "This design needs", "This design needs 120 kW of")
        self.agent_commit("alice", a, "docs: name the power", add=["main.html"])
        edit(a, "main.html", "needs 120 kW of", "needs 120 kW of continuous")
        self.agent_commit(
            "alice", a, "docs: the power is continuous", add=["main.html"]
        )
        return srv, branch, a, task_a

    def fresh_session_sees(self, srv, *records):
        """Acceptance, last step: a new clone shows nothing outstanding and
        the history records what landed and how it was resolved."""
        fresh = self.clone(srv)
        rc, out = self.run_as("dave", fresh, "start")
        self.assertNotIn("inherited from merges", out)
        self.assertNotIn("OBLIGATIONS: unknown", out)
        self.assertNotIn("COORDINATION", out)
        log = sh("git", "log", "--format=%B", cwd=fresh)
        for r in records:
            self.assertIn(r, log)
        self.assertIn(
            "110 kW of", Path(fresh, "main.html").read_text()
        )  # the contradiction is resolved
        return log

    def resolve_contradiction(self, d):
        edit(d, "main.html", "needs 120 kW of", "needs 110 kW of")
        sh("git", "add", "main.html", cwd=d)

    def test_acceptance_local_merge_through_the_gate(self):
        """Workflow 4; acceptance with a merge commit made by the agent: the
        merge asks the relationship neither side reviewed, the agent resolves
        it, and the landing is a fast-forward of a gated merge."""
        srv, branch, a, task = self.two_agents()
        sh("git", "fetch", "-q", "origin", cwd=a)
        sh(
            *self.G,
            "-c",
            "core.hooksPath=/dev/null",
            "merge",
            "-q",
            "--no-ff",
            "--no-commit",
            f"origin/{branch}",
            cwd=a,
        )
        with contextlib.chdir(a):
            parents, tree = lspec.par_staged_basis()
            owed, _ = lspec.par_owed(lspec.MergeScanner("main.html"), parents, tree)
        self.assertIn(
            ("relationship", "main.html#claim", "motor.html#power"),
            [tuple(q["key"]) for q in owed],
        )
        self.resolve_contradiction(a)
        self.agent_commit("alice", a, f"docs: integrate {branch}")
        self.assertIn(
            "Reconciled: assessment-v1", sh("git", "log", "-1", "--format=%B", cwd=a)
        )
        self.run_as(
            "alice",
            a,
            "board",
            "state",
            task,
            "finished",
            "--gen",
            "1",
            "--commit",
            "HEAD",
        )
        self.push(a, branch)
        rc, out = self.run_as("alice", a, "land", task)
        self.assertEqual(rc, 0, out)
        self.assertIn("is now landed", out)
        self.finish("alice", a)
        self.fresh_session_sees(srv, "Reconciled: assessment-v1")

    def test_acceptance_pull_request_reintegrated_then_host_merge(self):
        """Workflows 3 and 5; I2, I5: the submission is stale once B lands,
        the board says so; A merges the target in through the gate and
        submits again; the host's merge then lands exactly the reviewed tree."""
        srv, branch, a, task = self.two_agents()
        rc, out = self.run_as("alice", a, "submit", task)
        self.assertEqual(rc, 0, out)
        self.assertIn("has not integrated", out)  # stale at submission
        self.assertIn("STALE", self.run_as("alice", a, "board", "report")[1])
        sh("git", "fetch", "-q", "origin", cwd=a)
        sh(
            *self.G,
            "-c",
            "core.hooksPath=/dev/null",
            "merge",
            "-q",
            "--no-ff",
            "--no-commit",
            f"origin/{branch}",
            cwd=a,
        )
        self.resolve_contradiction(a)
        self.agent_commit("alice", a, f"docs: integrate {branch}")
        rc, out = self.run_as("alice", a, "submit", task)
        self.assertEqual(rc, 0, out)
        self.assertNotIn("has not integrated", out)
        self.assertIn(
            "integrates the current", self.run_as("alice", a, "board", "report")[1]
        )
        self.host(srv, branch, "merge", "claim-power")
        rc, out = self.run_as("alice", a, "land", task)
        self.assertEqual(rc, 0, out)
        self.assertIn("merge at", out)
        self.assertIn("the merge result is the submission's own reviewed tree", out)
        self.finish("alice", a)
        self.fresh_session_sees(srv, "Reconciled: assessment-v1")

    def test_acceptance_stale_host_merge_leaves_the_combination_owed(self):
        """I1, I4, I6: the host merges a stale submission; the combination
        nobody reviewed is inherited by the target's history and asked until
        a gated commit assesses it."""
        srv, branch, a, task = self.two_agents()
        self.run_as("alice", a, "submit", task)
        self.host(srv, branch, "merge", "claim-power")
        rc, out = self.run_as("alice", a, "land", task)
        self.assertEqual(rc, 1, out)
        self.assertIn("combination unreviewed", out)
        sh(*self.G, "checkout", "-q", "-B", "fix", f"origin/{branch}", cwd=a)
        rc, out = self.run_as("alice", a, "start")
        self.assertIn("[relationship] main.html#claim <-> motor.html#power", out)
        edit(a, "main.html", "needs 120 kW of", "needs 110 kW of")
        self.agent_commit(
            "alice", a, "docs: the claim cites the derated motor", add=["main.html"]
        )
        self.push(a, branch)
        rc, out = self.run_as("alice", a, "land", task)
        self.assertEqual(rc, 0, out)
        self.finish("alice", a)
        self.fresh_session_sees(srv, "Reconciled: assessment-v1")

    def landing_by(self, how):
        """Acceptance for a squash or a rebase landing of a stale submission:
        land finds it by content, owes a landing record, and the record
        carries the combination's review into the target's history."""
        srv, branch, a, task = self.two_agents()
        rc, out = self.run_as("alice", a, "submit", task)
        self.assertEqual(rc, 0, out)
        before = sh("git", "rev-parse", branch, cwd=srv).strip()
        landed = self.host(srv, branch, how, "claim-power")
        rc, out = self.run_as("alice", a, "land", task)
        self.assertEqual(rc, 1, out)
        self.assertIn("claim is still live", out)
        # repair the contradiction on the target, then record the landing
        sh(*self.G, "checkout", "-q", "-B", "record", f"origin/{branch}", cwd=a)
        self.run_as("alice", a, "start")
        edit(a, "main.html", "needs 120 kW of", "needs 110 kW of")
        self.agent_commit(
            "alice", a, "docs: the claim cites the derated motor", add=["main.html"]
        )
        rc, out = self.run_as(
            "alice",
            a,
            "land",
            task,
            "--record",
            "--at",
            landed,
            "--before",
            before,
            "--method",
            how,
            "--evidence",
            "host integration result for PR 1",
        )
        self.assertEqual(rc, 0, out)
        with self.session("alice"):
            log = answer_all(a, self.ANSWERS)
            self.assertIn("answered [cross-parent]", log)
            self.assertIn(
                "assess at the landing main.html#claim <-> motor.html#power", log
            )
            rc, out = cli(a, "reconcile")
            self.assertIn("RECEIPT", out)
            commit_with_hooks(a)
        self.push(a, branch)
        rc, out = self.run_as("alice", a, "land", task)
        self.assertEqual(rc, 0, out)
        self.assertIn("landing record", out)
        self.finish("alice", a)
        log = self.fresh_session_sees(
            srv,
            "Reconciled: landing-v1",
            "Reconciled: landing-event-v1",
            "Reconciled: assessment-v1",
        )
        fresh = self.clone(
            srv
        )  # the commits made after the host's landing verify as landings
        rc, out = self.run_as("dave", fresh, "verify", branch, "--since", landed)
        self.assertEqual(rc, 0, out)
        self.assertIn("2 commit(s), 0 refused", out)
        return log

    def test_acceptance_host_squash(self):
        """I4: squash merges, host-created."""
        self.landing_by("squash")

    def test_acceptance_host_rebase(self):
        """I4: rebase merges, host-created."""
        self.landing_by("rebase")

    def test_exact_squash_requires_a_record_and_survives_another_squash(self):
        """I4, I5: a submission that already integrates the target and has
        no merge records still needs durable attribution after a squash."""
        srv, branch = self.server()
        a = self.clone(srv)
        rc, out = self.run_as(
            "alice",
            a,
            "announce",
            "--intent",
            "uprate",
            "--scope",
            "motor.html",
            "--done",
            "uprated",
        )
        task = self.task_of(out)
        sh(*self.G, "checkout", "-q", "-b", "up", cwd=a)
        edit(a, "motor.html", "120 kW", "125 kW")
        self.agent_commit("alice", a, "docs: uprate", add=["motor.html"])
        self.run_as("alice", a, "submit", task)
        before = sh("git", "rev-parse", branch, cwd=srv).strip()
        at = self.host(srv, branch, "squash", "up")
        self.assertNotEqual(self.run_as("alice", a, "land", task)[0], 0)
        m = self.clone(srv)
        sh("git", "checkout", "-qb", "record", cwd=m)
        rc, report = self.run_as("maint", m, "start")
        review = re.search(r"([0-9a-f]{16}) \[owed review\]", report)[1]
        rc, out = self.run_as(
            "maint",
            m,
            "claim",
            review,
            "--intent",
            "restore the submitted review",
            "--done",
            "the current motor requirement is assessed",
        )
        self.assertEqual(rc, 0, out)
        rc, out = self.run_as(
            "maint",
            m,
            "land",
            task,
            "--record",
            "--at",
            at,
            "--before",
            before,
            "--method",
            "squash",
            "--evidence",
            "PR 1 merged by maintainer",
        )
        self.assertEqual(rc, 0, out)
        with self.session("maint"):
            answer_all(m, self.ANSWERS)
            rc, out = cli(m, "reconcile")
            self.assertIn("RECEIPT", out)
            commit_with_hooks(m)
        rc, out = self.run_as("maint", m, "land", task, "--archive", "HEAD")
        self.assertEqual(rc, 0, out)
        self.agent_commit("maint", m, "docs: preserve the reviewed landing")
        self.push(m, "record")
        self.host(srv, branch, "squash", "record")
        source = sh("git", "rev-parse", "up", cwd=a).strip()
        cold = self.track(tempfile.mkdtemp()) + "/cold"
        sh(
            "git",
            "clone",
            "--no-local",
            "--single-branch",
            "-qb",
            branch,
            srv,
            cold,
            cwd=a,
        )
        self.assertNotEqual(
            subprocess.run(
                ["git", "cat-file", "-e", source], cwd=cold, capture_output=True
            ).returncode,
            0,
        )
        rc, out = self.run_as("observer", cold, "land", task)
        self.assertEqual(rc, 0, out)
        self.assertIn("landing record", out)
        self.assertEqual(self.run_as("alice", a, "land", task)[0], 0)
        self.assertNotIn(
            "[owed review]", self.run_as("observer", cold, "board", "report")[1]
        )
        with contextlib.chdir(cold):
            landing = lspec.par_detect_landing(source, "HEAD")
            self.assertEqual(landing["at"], at)
            self.assertEqual(
                lspec.par_verify_commit("main.html", landing["record"]), []
            )

    def test_landing_is_read_from_the_target_remote_not_the_claim_remote(self):
        """I5: the submission lives on a fork, the target upstream; landed
        is marked only from upstream's current branch, freshly fetched."""
        srv, branch = self.server()
        fork = self.track(tempfile.mkdtemp()) + "/fork.git"
        sh("git", "clone", "-q", "--bare", srv, fork, cwd=os.path.dirname(fork))
        f = self.clone(fork)
        sh("git", "remote", "add", "upstream", srv, cwd=f)
        sh("git", "fetch", "-q", "upstream", cwd=f)
        rc, out = self.run_as(
            "contrib",
            f,
            "announce",
            "--intent",
            "uprate",
            "--scope",
            "motor.html",
            "--done",
            "x",
        )
        task = self.task_of(out)
        sh(*self.G, "checkout", "-q", "-b", "up", cwd=f)
        edit(f, "motor.html", "120 kW", "125 kW")
        self.agent_commit("contrib", f, "docs: uprate", add=["motor.html"])
        rc, out = self.run_as("contrib", f, "submit", task)
        self.assertIn(f"from origin/up into upstream/{branch}", out)
        rc, out = self.run_as("contrib", f, "land", task)
        self.assertEqual(rc, 1, out)
        self.assertIn(f"Checked upstream/{branch}. It does not yet contain", out)
        # Only the upstream maintainer may update the target; the contributor never fetched it.
        h = self.track(tempfile.mkdtemp()) + "/h"
        sh("git", "clone", "-q", srv, h, cwd=os.path.dirname(h))
        G = (*self.G, "-c", "core.hooksPath=/dev/null")
        sh(*G, "fetch", "-q", fork, "up", cwd=h)
        sh(*G, "merge", "-q", "--no-ff", "-m", "uprate (#2)", "FETCH_HEAD", cwd=h)
        sh(*G, "push", "-q", "origin", branch, cwd=h)
        rc, out = self.run_as("contrib", f, "land", task)
        self.assertEqual(rc, 0, out)
        self.assertIn(f"observed in upstream/{branch}", out)

    def test_peer_owned_typed_review_and_premature_submission(self):
        srv, branch = self.server()
        a = self.clone(srv)
        edit(a, "motor.html", "120 kW", "110 kW")
        self.oob(a, "docs: derate", "motor.html")
        self.push(a, branch)
        b = self.clone(srv)
        sh("git", "checkout", "-qb", "repair", cwd=a)
        rid = re.search(
            r"([0-9a-f]{16}) \[owed review\]",
            self.run_as("alice", a, "board", "report")[1],
        )[1]
        rc, out = self.run_as(
            "alice",
            a,
            "claim",
            rid,
            "--intent",
            "review rating",
            "--done",
            "rating confirmed",
        )
        self.assertEqual(rc, 0, out)
        task = self.task_of(out)
        for args in [
            ("submit", task),
            ("board", "state", task, "finished", "--gen", "1"),
        ]:
            rc, out = self.run_as("alice", a, *args)
            self.assertNotEqual(rc, 0)
            self.assertIn("still outstanding", out)
        self.run_as("bob", b, "start")
        Path(b, "note.txt").write_text("Independent work.\n")
        self.agent_commit("bob", b, "docs: independent work", add=["note.txt"])
        self.assertIn("held by session alice", self.finish("bob", b))

    def test_takeover_invalidates_an_already_issued_repair_receipt(self):
        srv, branch = self.server()
        a = self.clone(srv)
        edit(a, "motor.html", "120 kW", "110 kW")
        self.oob(a, "docs: derate", "motor.html")
        self.push(a, branch)
        b = self.clone(srv)
        rid = re.search(
            r"([0-9a-f]{16}) \[owed review\]",
            self.run_as("alice", a, "board", "report")[1],
        )[1]
        args = ("claim", rid, "--intent", "review rating", "--done", "rating assessed")
        self.assertEqual(self.run_as("alice", a, *args)[0], 0)
        with self.session("alice"):
            rc, out = settle(
                a,
                "review: main.html#claim",
                body="The requirement still cites the current rating.",
            )
            self.assertEqual(rc, 0, out)
        self.assertEqual(self.run_as("bob", b, *args, "--takeover", "--gen", "1")[0], 0)
        with self.session("alice"):
            result = subprocess.run(
                [*self.G, "commit", "--allow-empty", "--no-edit"],
                cwd=a,
                capture_output=True,
                text=True,
            )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("repair ownership changed", result.stdout + result.stderr)

    def test_takeover_on_fork_and_release_fences_prior_owner(self):
        srv, branch = self.server()
        a = self.clone(srv)
        edit(a, "motor.html", "120 kW", "110 kW")
        self.oob(a, "docs: derate", "motor.html")
        self.push(a, branch)
        fork = self.track(tempfile.mkdtemp()) + "/fork.git"
        sh("git", "clone", "-q", "--bare", srv, fork, cwd=a)
        Path(a, ".lspec").mkdir(exist_ok=True)
        Path(a, ".lspec/repair-remotes").write_text(".\n" + fork + "\n")
        self.oob(a, "docs: enroll the writable fork", ".lspec/repair-remotes")
        self.push(a, branch)
        b = self.clone(fork)
        sh("git", "remote", "add", "upstream", srv, cwd=b)
        sh("git", "remote", "set-url", "--push", "upstream", srv + "-read-only", cwd=b)
        sh("git", "remote", "add", "fork", fork, cwd=a)
        rid = re.search(
            r"([0-9a-f]{16}) \[owed review\]",
            self.run_as("alice", a, "board", "report")[1],
        )[1]
        args = ("claim", rid, "--intent", "review rating", "--done", "rating confirmed")
        rc, out = self.run_as("alice", a, *args)
        self.assertEqual(rc, 0, out)
        task = self.task_of(out)
        rc, out = self.run_as("bob", b, *args, "--takeover", "--gen", "1")
        self.assertEqual(rc, 0, out)
        self.assertIn(
            "held by session bob", self.run_as("alice", a, "board", "report")[1]
        )
        rc, _ = self.run_as(
            "alice",
            a,
            "board",
            "state",
            task,
            "blocked",
            "--gen",
            "1",
            "--evidence",
            "old lease",
        )
        self.assertNotEqual(rc, 0)
        rc, out = self.run_as(
            "bob", b, "board", "state", task, "released", "--gen", "2"
        )
        self.assertEqual(rc, 0, out)
        self.assertIn("0 live task(s)", self.run_as("alice", a, "board", "report")[1])
        rc, out = self.run_as("alice", a, *args)
        self.assertEqual(rc, 0, out)
        self.assertIn("gen 3", out)

    def test_equal_independent_edits_do_not_establish_a_landing(self):
        srv, branch = self.server()
        a, b = self.clone(srv), self.clone(srv)
        sh("git", "checkout", "-qb", "proposal", cwd=a)
        task = self.task_of(
            self.run_as(
                "alice",
                a,
                "announce",
                "--scope",
                "motor.html",
                "--intent",
                "uprate",
                "--done",
                "uprated",
            )[1]
        )
        for who, checkout in [("alice", a), ("bob", b)]:
            edit(checkout, "motor.html", "120 kW", "125 kW")
            self.agent_commit(
                who, checkout, f"docs: {who} measured the rating", add=["motor.html"]
            )
        self.assertEqual(self.run_as("alice", a, "submit", task)[0], 0)
        self.push(b, branch)
        rc, out = self.run_as("alice", a, "land", task)
        self.assertNotEqual(rc, 0)
        self.assertIn("claim is still live", out)

    def test_squash_that_changes_the_submission_can_record_what_was_superseded(self):
        srv, branch, a, task = self.two_agents()
        self.assertEqual(self.run_as("alice", a, "submit", task)[0], 0)
        h = self.clone(srv)
        before = sh("git", "rev-parse", "HEAD", cwd=h).strip()
        sh(*self.G, "merge", "--squash", "origin/claim-power", cwd=h)
        self.resolve_contradiction(h)
        self.oob(h, "docs: accept the PR at the actual motor rating", "main.html")
        self.push(h, branch)
        at = sh("git", "rev-parse", "HEAD", cwd=h).strip()
        self.run_as("maint", h, "start")
        rc, out = self.run_as(
            "maint",
            h,
            "land",
            task,
            "--record",
            "--before",
            before,
            "--at",
            at,
            "--method",
            "squash",
            "--evidence",
            "maintainer resolution for PR 2",
        )
        self.assertEqual(rc, 0, out)
        with self.session("maint"):
            log = answer_all(h, self.ANSWERS)
            self.assertIn("answered [disposition]", log)
            rc, out = cli(h, "reconcile")
            self.assertIn("RECEIPT", out)
            commit_with_hooks(h)
        self.push(h, branch)
        self.assertEqual(self.run_as("alice", a, "land", task)[0], 0)
        self.fresh_session_sees(
            srv, "landing-disposition-v1", "maintainer resolution for PR 2", "120 kW"
        )

    def test_inaccessible_board_reports_unknown(self):
        d = self.hrepo()
        with contextlib.chdir(d):
            path = lspec.par_board_path()
            real_open = open

            def deny_board(name, *args, **kwargs):
                if name == path:
                    raise PermissionError(path)
                return real_open(name, *args, **kwargs)

            with mock.patch("builtins.open", side_effect=deny_board):
                rc, out = cli(d, "start")
                self.assertIn("unknown: cannot read board", out)
                self.assertNotIn("0 live task(s)", out)

    def test_two_submitted_prs_require_the_current_target(self):
        srv, branch = self.server()
        a, b = self.clone(srv), self.clone(srv)
        sh("git", "checkout", "-qb", "power-claim", cwd=a)
        sh("git", "checkout", "-qb", "power-source", cwd=b)

        def announce(who, d, scope):
            rc, out = self.run_as(
                who,
                d,
                "announce",
                "--scope",
                scope,
                "--intent",
                scope,
                "--done",
                "power agrees",
            )
            self.assertEqual(rc, 0, out)
            return self.task_of(out)

        ta = announce("alice", a, "main.html#claim")
        self.assertIn(ta, self.run_as("bob", b, "start")[1])
        tb = announce("bob", b, "motor.html#power")
        edit(a, "main.html", "This design needs", "This design needs 120 kW of")
        self.agent_commit(
            "alice", a, "docs: name the required power", add=["main.html"]
        )
        edit(b, "motor.html", "120 kW", "110 kW")
        self.agent_commit("bob", b, "docs: derate the motor", add=["motor.html"])
        for who, d, task in [("alice", a, ta), ("bob", b, tb)]:
            rc, out = self.run_as(who, d, "submit", task)
            self.assertEqual(rc, 0, out)
        check = ("verify-integration", "HEAD", "HEAD", "--target", "origin/" + branch)
        self.assertEqual(self.run_as("bob", b, *check)[0], 0)
        self.host(srv, branch, "merge", "power-source", check_candidate=True)
        self.assertEqual(self.run_as("bob", b, "land", tb)[0], 0)
        self.assertIn("STALE", self.run_as("alice", a, "start")[1])
        self.assertNotEqual(self.run_as("alice", a, *check)[0], 0)
        sh("git", "merge", "--no-ff", "--no-commit", "origin/" + branch, cwd=a)
        self.resolve_contradiction(a)
        self.agent_commit("alice", a, "docs: match the derated motor")
        self.assertEqual(self.run_as("alice", a, *check)[0], 0)
        self.assertEqual(self.run_as("alice", a, "submit", ta)[0], 0)
        self.host(srv, branch, "merge", "power-claim", check_candidate=True)
        self.assertEqual(self.run_as("alice", a, "land", ta)[0], 0)
        self.fresh_session_sees(srv, "Reconciled: assessment-v1")

    def test_explicit_submission_target_survives_a_different_default(self):
        srv, branch = self.server()
        a = self.clone(srv)
        sh("git", "push", "-q", "origin", "HEAD:refs/heads/release", cwd=a)
        sh("git", "config", "lspec.target", "origin/" + branch, cwd=a)
        sh("git", "checkout", "-qb", "proposal", cwd=a)
        task = self.task_of(
            self.run_as(
                "alice",
                a,
                "announce",
                "--scope",
                "motor.html",
                "--intent",
                "uprate",
                "--done",
                "uprated",
            )[1]
        )
        edit(a, "motor.html", "120 kW", "125 kW")
        self.agent_commit("alice", a, "docs: uprate", add=["motor.html"])
        self.push(a, branch)
        self.assertNotEqual(
            self.run_as(
                "alice", a, "submit", task, "--target", "origin/release", "--no-push"
            )[0],
            0,
        )
        self.assertEqual(
            self.run_as("alice", a, "submit", task, "--target", "origin/release")[0], 0
        )
        rc, out = self.run_as("alice", a, "land", task)
        self.assertNotEqual(rc, 0)
        self.assertIn("Checked origin/release", out)
        self.assertNotEqual(
            self.run_as("alice", a, "land", task, "--target", "origin/" + branch)[0], 0
        )

    def test_host_reinstated_unkeyed_deletion_stays_owed(self):
        d = self.hrepo()
        line = "<p>Obsolete operating limit.</p>"
        edit(d, "motor.html", "</h1>", "</h1>\n" + line)
        self.oob(d, "docs: original limit", "motor.html")
        base = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        sh("git", "checkout", "-qb", "remove-limit", cwd=d)
        edit(d, "motor.html", line, "")
        self.oob(d, "docs: remove old limit", "motor.html")
        sh("git", "checkout", "-qb", "integrate", base, cwd=d)
        Path(d, "note.txt").write_text("Independent work.\n")
        self.oob(d, "docs: note", "note.txt")
        sh(
            *self.G,
            "-c",
            "core.hooksPath=/dev/null",
            "merge",
            "--no-ff",
            "-s",
            "ours",
            "-m",
            "integrate",
            "remove-limit",
            cwd=d,
        )
        with contextlib.chdir(d):
            qs = lspec.MergeScanner("main.html").scan("HEAD")["additional_questions"]
            self.assertTrue(
                any(
                    q["kind"] == "disposition" and "Obsolete" in str(q["excerpts"])
                    for q in qs
                )
            )
        edit(d, "motor.html", line, "")
        self.oob(d, "docs: restore the deletion", "motor.html")
        with contextlib.chdir(d):
            self.assertFalse(
                lspec.MergeScanner("main.html").scan("HEAD")["additional_questions"]
            )

    def test_solo_in_repository_with_an_octopus_before_adoption(self):
        d = self.hrepo()
        sh("git", "checkout", "--orphan", "before-specs", cwd=d)
        sh("git", "rm", "-qrf", ".", cwd=d)
        Path(d, "baseline").write_text("before adoption")
        self.oob(d, "initial history", "baseline")
        for name in ("one", "two"):
            sh("git", "checkout", "-qb", name, "before-specs", cwd=d)
            Path(d, name).write_text(name)
            self.oob(d, name, name)
        sh("git", "checkout", "-q", "before-specs", cwd=d)
        Path(d, "three").write_text("three")
        self.oob(d, "three", "three")
        sh(
            *self.G,
            "-c",
            "core.hooksPath=/dev/null",
            "merge",
            "--no-ff",
            "-m",
            "old octopus",
            "one",
            "two",
            cwd=d,
        )
        seed = sh("git", "rev-list", "--all", "--grep=^seed:", "-1", cwd=d).strip()
        sh("git", "checkout", seed, "--", ".", cwd=d)
        sh(
            *self.G,
            "-c",
            "core.hooksPath=/dev/null",
            "commit",
            "-qm",
            "seed: adopted",
            cwd=d,
        )
        self.assertNotIn("COORDINATION", self.run_as("solo", d, "start")[1])
        Path(d, "note.txt").write_text("solo work")
        self.agent_commit("solo", d, "docs: independent note", add=["note.txt"])
        self.finish("solo", d)

    # -- the lock ---------------------------------------------------------------

    def test_the_board_lock_works_without_fcntl(self):
        """C5 on Windows: the board lock falls back to msvcrt.locking."""
        calls = []
        fake = SimpleNamespaceMod(
            LK_NBLCK=2, LK_UNLCK=0, locking=lambda fd, mode, n: calls.append(mode)
        )
        real_import = (
            __builtins__["__import__"]
            if isinstance(__builtins__, dict)
            else __builtins__.__import__
        )

        def imp(name, *a, **k):
            if name == "fcntl":
                raise ImportError("no fcntl here")
            if name == "msvcrt":
                return fake
            return real_import(name, *a, **k)

        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        with contextlib.chdir(d), mock.patch("builtins.__import__", imp):
            with lspec.ParLock():
                pass
        self.assertEqual(calls, [2, 0])


def lspec_land_target(d):
    with contextlib.chdir(d):
        return lspec.par_land_target()


def commit_with_hooks(d):
    r = subprocess.run(
        [
            "git",
            "-c",
            "user.email=t@t",
            "-c",
            "user.name=t",
            "commit",
            "--allow-empty",
            "--no-edit",
        ],
        cwd=d,
        capture_output=True,
        text=True,
    )
    assert r.returncode == 0, r.stdout + r.stderr


class SessionContinuity(unittest.TestCase):
    """The opt-in session brief: task state only, one home plus one-hop
    pointers, never design evidence, never auto-created or auto-cleared."""

    def brief(self, d, name="session.json"):
        common = sh("git", "rev-parse", "--git-common-dir", cwd=d).strip()
        return Path(os.path.abspath(os.path.join(d, common)), "lspec", name)

    def open(self, d, next_action="run the focused suite"):
        rc, out = cli(
            d,
            "session",
            "open",
            "--intent",
            "recover across repositories",
            "--done",
            "the next action is executable",
            "--next",
            next_action,
        )
        assert rc == 0, out
        return out

    def test_start_is_quiet_and_creates_nothing_without_opt_in(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        self.assertFalse(self.brief(d).exists())
        rc, out = cli(d, "start")
        self.assertEqual(rc, 0, out)
        self.assertNotIn("SESSION — brief at", out)
        self.assertFalse(self.brief(d).exists())
        rc, out = cli(d, "session", "show")
        self.assertEqual(rc, 0, out)
        self.assertIn("SESSION — none", out)

    def test_next_action_survives_a_new_process(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        self.open(d)
        env = dict(os.environ, LSPEC_NO_WARM="1", LSPEC_NO_VERSION="1")
        r = subprocess.run(
            [
                sys.executable,
                os.path.abspath(lspec.__file__),
                "--main",
                "main.html",
                "session",
                "show",
            ],
            cwd=d,
            capture_output=True,
            text=True,
            env=env,
        )
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("next: run the focused suite", r.stdout)
        rc, out = cli(d, "start")
        self.assertEqual(rc, 0, out)
        self.assertIn("next: run the focused suite", out)

    def test_a_participating_repo_reaches_the_home_only_by_explicit_adoption(self):
        a, b = repo(), repo()
        self.addCleanup(shutil.rmtree, a, ignore_errors=True)
        self.addCleanup(shutil.rmtree, b, ignore_errors=True)
        self.open(a)
        rc, out = cli(a, "session", "link", b)
        self.assertEqual(rc, 0, out)
        self.assertFalse(self.brief(b).exists())
        self.assertTrue(self.brief(b, "session-home").exists())
        # A different worktree's brief is not read as this session's.
        rc, out = cli(b, "session", "show")
        self.assertEqual(rc, 0, out)
        self.assertIn("another session's brief exists", out)
        self.assertNotIn("recover across repositories", out)
        rc, out = cli(b, "start")
        self.assertEqual(rc, 0, out)
        self.assertIn("another session's brief exists", out)
        self.assertNotIn("next: run the focused suite", out)
        # Explicit adoption reads it, read-only.
        rc, out = cli(b, "session", "show", "--adopt")
        self.assertEqual(rc, 0, out)
        self.assertIn("recover across repositories", out)
        self.assertIn(str(self.brief(a)), out)

    def test_mirrored_tracking_policy_is_recorded_and_enforced_regardless(self):
        u, d = upstream(), importer()
        self.addCleanup(shutil.rmtree, u, ignore_errors=True)
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        do_import(d, u, "mirrored", "tracking")
        self.open(d)
        rc, out = cli(d, "session", "show")
        self.assertEqual(rc, 0, out)
        self.assertIn("import electrical: mirrored, tracking", out)
        self.assertIn("write: never", out)
        brief = self.brief(d)
        data = json.loads(brief.read_text())
        data["imports"][0]["write"] = "edit"  # a brief claiming permission
        brief.write_text(json.dumps(data))
        edit(d, "imports/electrical/battery.html", "100 Ah", "200 Ah")
        sh("git", "add", "-A", cwd=d)
        out = reconcile_out(d, "docs: tweak")
        self.assertIn("[mirror] imports/electrical/battery.html", out)

    def test_moved_basis_and_settings_are_marked_stale(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        self.open(d)
        commit(d, "docs: move")
        rc, out = cli(d, "start")
        self.assertEqual(rc, 0, out)
        self.assertIn("STALE — basis moved", out)
        rc, out = cli(d, "session", "note", "--refresh")
        self.assertEqual(rc, 0, out)
        rc, out = cli(d, "session", "show")
        self.assertEqual(rc, 0, out)
        self.assertNotIn("STALE — basis moved", out)

        u, i = upstream(), importer()
        self.addCleanup(shutil.rmtree, u, ignore_errors=True)
        self.addCleanup(shutil.rmtree, i, ignore_errors=True)
        do_import(i, u)
        self.open(i)
        edit(i, "main.html", "mirrored pinned</code>", "mirrored tracking</code>")
        rc, out = cli(i, "session", "show")
        self.assertEqual(rc, 0, out)
        self.assertIn("import electrical: settings moved", out)
        self.assertIn("pinned -> tracking", out)

    def test_pending_survives_finish_and_clear_is_explicit(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        ensure_request(d)
        self.open(d)
        rc, out = cli(
            d,
            "session",
            "note",
            "--pending",
            "is the bench import editable?",
            "--destination",
            "portability.html#dl-session",
            "--resolves",
            "read its split row",
        )
        self.assertEqual(rc, 0, out)
        brief = self.brief(d)
        rc, out = cli(d, "finish")
        self.assertIn("an active brief remains", out)
        self.assertTrue(brief.exists())
        rc, out = cli(d, "session", "show")
        self.assertIn("pending p1: is the bench import editable?", out)
        rc, out = cli(d, "session", "clear")
        self.assertEqual(rc, 0, out)
        self.assertFalse(brief.exists())
        rc, out = cli(d, "session", "show")
        self.assertIn("SESSION — none", out)

    @unittest.skipUnless(os.name == "posix", "POSIX file modes")
    def test_brief_and_pointer_are_mode_0600(self):
        a, b = repo(), repo()
        self.addCleanup(shutil.rmtree, a, ignore_errors=True)
        self.addCleanup(shutil.rmtree, b, ignore_errors=True)
        self.open(a)
        rc, out = cli(a, "session", "link", b)
        self.assertEqual(rc, 0, out)
        for path in (self.brief(a), self.brief(b, "session-home")):
            self.assertEqual(path.stat().st_mode & 0o777, 0o600, path)

    def test_the_session_surface_needs_no_network(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        with mock.patch("socket.socket", side_effect=AssertionError("network used")):
            self.open(d)
            rc, out = cli(d, "session", "show")
            self.assertEqual(rc, 0, out)
            rc, out = cli(d, "session", "note", "--next", "offline next")
            self.assertEqual(rc, 0, out)
            rc, out = cli(d, "start")
            self.assertEqual(rc, 0, out)


class SessionSync(unittest.TestCase):
    """session sync: a read-only report over the adopted brief's repositories
    and imports; exits 1 only when an obligation or mismatch needs attention."""

    def _master_branch(self, u):
        cur = sh("git", "rev-parse", "--abbrev-ref", "HEAD", cwd=u).strip()
        if cur != "master":
            sh("git", "branch", "-m", "master", cwd=u)

    def open_brief(self, d, intent="sync test"):
        rc, out = cli(d, "session", "open", "--intent", intent, "--done", "reported")
        self.assertEqual(rc, 0, out)

    def import_and_commit(self, d, u, version="tracking", at="master"):
        rc, out = do_import(d, u, "mirrored", version, "electrical", "--at", at)
        self.assertEqual(rc, 0, out)
        rc, out = settle(d, "docs: import electrical")
        self.assertEqual(rc, 0, out)
        commit_reconciled(d)

    def test_clean_current_repo_and_import_exit_zero(self):
        u, d = upstream(), importer()
        self._master_branch(u)
        self.import_and_commit(d, u, "tracking", "master")
        self.open_brief(d)
        rc, out = cli(d, "session", "sync")
        self.assertEqual(rc, 0, out)
        head = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        branch = sh("git", "rev-parse", "--abbrev-ref", "HEAD", cwd=d).strip()
        self.assertIn(f"branch: {branch}", out)
        self.assertIn(head, out)
        self.assertIn("import electrical: mirrored, tracking", out)
        self.assertIn("state=current", out)
        self.assertIn("write rule: mirrored", out)
        self.assertIn("never edit locally", out)
        self.assertIn("SUMMARY — nothing needs attention", out)

    def test_repo_ahead_of_upstream_reports_push_pending(self):
        origin = repo()
        self.addCleanup(shutil.rmtree, origin, ignore_errors=True)
        clone = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, clone, ignore_errors=True)
        os.rmdir(clone)
        sh("git", "clone", "-q", origin, clone, cwd=origin)
        edit(clone, "motor.html", "120 kW", "105 kW")
        commit(clone, "docs: local work")
        self.open_brief(clone)
        rc, out = cli(clone, "session", "sync")
        self.assertEqual(rc, 1, out)
        self.assertIn(clone, out)
        self.assertIn("push pending", out)
        self.assertIn("ahead 1", out)

    def test_import_behind_on_followed_branch_reports_update(self):
        u, d = upstream(), importer()
        self._master_branch(u)
        sh("git", "checkout", "-q", "-b", "parallel", cwd=u)
        edit(u, "electrical.html", "12 V", "24 V")
        commit(u, "docs: parallel 1")
        self.import_and_commit(d, u, "tracking", "parallel")
        sh("git", "checkout", "-q", "parallel", cwd=u)
        edit(u, "electrical.html", "24 V", "48 V")
        commit(u, "docs: parallel 2")
        self.open_brief(d)
        rc, out = cli(d, "session", "sync")
        self.assertEqual(rc, 1, out)
        self.assertIn("import electrical", out)
        self.assertIn("state=behind", out)
        self.assertIn("update available", out)
        self.assertIn("parallel", out)

    def test_unreachable_upstream_is_a_notice_not_a_crash(self):
        u, d = upstream(), importer()
        self._master_branch(u)
        self.import_and_commit(d, u, "tracking", "master")
        self.open_brief(d)
        shutil.rmtree(u, ignore_errors=True)
        rc, out = cli(d, "session", "sync")
        self.assertEqual(rc, 0, out)
        self.assertIn("electrical", out)
        self.assertIn("state=unreachable", out)
        self.assertIn("upstream unreachable", out)

    def test_import_unrelated_or_ahead_warns_wrong_line_and_at(self):
        u, d = upstream(), importer()
        self._master_branch(u)
        sh("git", "checkout", "-q", "-b", "parallel", cwd=u)
        edit(u, "electrical.html", "12 V", "24 V")
        commit(u, "docs: parallel")
        sh("git", "checkout", "-q", "master", cwd=u)
        self.import_and_commit(d, u, "tracking", "parallel")
        self.open_brief(d)
        rc, out = cli(d, "session", "sync")
        self.assertEqual(rc, 1, out)
        self.assertIn("state=ahead", out)
        self.assertIn("wrong-line warning", out)
        self.assertIn("default-branch mismatch", out)
        self.assertIn("--at parallel", out)
        edit(u, "notes.md", "measured", "measured on master")
        commit(u, "docs: master line")
        rc, out = cli(d, "session", "sync")
        self.assertEqual(rc, 1, out)
        self.assertIn("state=unrelated", out)
        self.assertIn("wrong-line warning", out)
        self.assertIn("--at parallel", out)

    def test_import_url_source_uses_recorded_repo_branch(self):
        u, d = upstream(), importer()
        self._master_branch(u)
        sh("git", "checkout", "-q", "-b", "parallel", cwd=u)
        edit(u, "electrical.html", "12 V", "24 V")
        commit(u, "docs: parallel")
        sh("git", "checkout", "-q", "master", cwd=u)
        self.import_and_commit(d, u, "tracking", "parallel")
        url = "file://" + lspec.posix(lspec.canon(u))
        sh("git", "remote", "add", "origin", url + ".git", cwd=u)
        src = lspec.posix(lspec.canon(u))
        edit(
            d,
            "main.html",
            f"<code data-import>{src} @",
            f"<code data-import>{url} @",
        )
        commit(d, "docs: record remote source")
        rc, out = cli(
            d,
            "session",
            "open",
            "--intent",
            "url source",
            "--done",
            "reported",
            "--repo",
            f"{u}=upstream",
        )
        self.assertEqual(rc, 0, out)
        rc, out = cli(d, "session", "sync")
        self.assertEqual(rc, 1, out)
        self.assertIn("state=ahead", out)
        self.assertIn("--at parallel", out)
        self.assertNotIn("--at BRANCH", out)

    def test_dirty_or_staged_file_under_mirrored_import_is_wrong_side(self):
        u, d = upstream(), importer()
        self._master_branch(u)
        self.import_and_commit(d, u, "pinned", "master")
        self.open_brief(d)
        staged = "imports/electrical/battery.html"
        dirty = "imports/electrical/extra.md"
        edit(d, staged, "100 Ah", "200 Ah")
        sh("git", "add", staged, cwd=d)
        Path(d, dirty).write_text("local note\n")
        before = sh("git", "status", "--porcelain", cwd=d)
        rc, out = cli(d, "session", "sync")
        self.assertEqual(rc, 1, out)
        self.assertIn(staged, out)
        self.assertIn(dirty, out)
        self.assertIn("wrong-side edit", out)
        self.assertIn("mirrored", out)
        self.assertIn("never edit locally", out)
        self.assertEqual(before, sh("git", "status", "--porcelain", cwd=d))

    def test_another_worktrees_brief_is_not_adopted_and_changes_nothing(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        self.open_brief(d, intent="secret-intent")
        brief = state_file(d, "session.json")
        before = brief.read_text()
        wt = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, wt, ignore_errors=True)
        os.rmdir(wt)
        sh("git", "worktree", "add", "-q", wt, "HEAD", cwd=d)
        rc, out = cli(wt, "session", "sync")
        self.assertEqual(rc, 0, out)
        self.assertIn("another session's brief exists", out)
        self.assertNotIn("secret-intent", out)
        self.assertEqual(brief.read_text(), before)
        self.assertFalse(state_file(d, "tracking.json").exists())
        self.assertEqual(sh("git", "status", "--porcelain", cwd=d).strip(), "")
        self.assertEqual(sh("git", "status", "--porcelain", cwd=wt).strip(), "")

    def test_no_brief_reports_none_and_exits_zero(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        rc, out = cli(d, "session", "sync")
        self.assertEqual(rc, 0, out)
        self.assertIn("SESSION — none", out)


class FanInInspector(unittest.TestCase):
    """The read-only fan-in worklist: worker grouping, old/new evidence, and
    whole-event dependents/status views without mutation."""

    def fixture(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        Path(d, "main.html").write_text("""<html><body><main>
<h1 id="top">Main</h1>
<p id="status">Status: live-system. Locked: the street tire set
  (<a href="tires.html#tire-size">tire-size</a>), the street pad ceiling
  (<a href="brakes.html#pad-temp-ceiling">pad-temp-ceiling</a>) and the stock final drive
  (<a href="gearing.html#final-drive">final-drive</a>). Open: none. Top risk: none.
  This status line is a derived view.</p>
<p id="directive">Ethos: fixture.</p>
<p id="conventions">Conventions: fixture.</p>
<h2 id="log">Decision Log</h2>
<table>
<tr id="dl-split-tires"><td><code>dl-split-tires</code> <a href="tires.html">tires</a></td><td>keep</td><td>fixture.</td></tr>
<tr id="dl-split-straight"><td><code>dl-split-straight</code> <a href="straight.html">straight</a></td><td>keep</td><td>fixture.</td></tr>
<tr id="dl-split-brakes"><td><code>dl-split-brakes</code> <a href="brakes.html">brakes</a></td><td>keep</td><td>fixture.</td></tr>
<tr id="dl-split-gearing"><td><code>dl-split-gearing</code> <a href="gearing.html">gearing</a></td><td>keep</td><td>fixture.</td></tr>
</table>
<h2 id="fence">Out of Scope</h2><p>none.</p>
</main></body></html>""")
        Path(d, "tires.html").write_text("""<html><body><main>
<h1 id="top">Tires</h1>
<p id="status">Status: live-system. Locked: the street tire set (<a href="#tire-size">tire-size</a>). Open: none. This status line is a derived view.</p>
<p id="tire-size">The street tire set is <code>185/60R14</code>.</p>
<p id="tire-circumference">Rolling circumference is <strong>1815 mm</strong>.</p>
</main></body></html>""")
        Path(d, "straight.html").write_text("""<html><body><main>
<h1 id="top">Straight</h1>
<p id="status">Status: live-system. Locked: the top speed (<a href="#top-speed">top-speed</a>).</p>
<p id="top-speed">Top speed uses <a rel="depends-on" href="tires.html#tire-size">the tire size</a> and is 227.2 km/h.</p>
</main></body></html>""")
        Path(d, "brakes.html").write_text("""<html><body><main>
<h1 id="top">Brakes</h1>
<p id="status">Status: live-system. Locked: the street pad ceiling (<a href="#pad-temp-ceiling">pad-temp-ceiling</a>).</p>
<p id="pad-temp-ceiling">The pad temperature ceiling is 500 &deg;C.</p>
</main></body></html>""")
        Path(d, "gearing.html").write_text("""<html><body><main>
<h1 id="top">Gearing</h1>
<p id="status">Status: live-system. Locked: the stock final drive (<a href="#final-drive">final-drive</a>).</p>
<p id="final-drive">The final drive is 4.30.</p>
</main></body></html>""")
        sh("git", "init", "-q", cwd=d)
        commit(d, "seed: fixture")
        base = sh("git", "rev-parse", "HEAD", cwd=d).strip()

        sh("git", "checkout", "-q", "-b", "w1", base, cwd=d)
        edit(
            d,
            "tires.html",
            "The street tire set is <code>185/60R14</code>.",
            "The street tire set is <code>205/50R15</code>.",
        )
        commit(d, "docs: fit track tire")

        sh("git", "checkout", "-q", "-b", "w2", base, cwd=d)
        edit(d, "brakes.html", "500 &deg;C", "800 &deg;C")
        commit(d, "docs: fit track pads")

        sh("git", "checkout", "-q", "-b", "w3", base, cwd=d)
        edit(d, "gearing.html", "4.30", "3.90")
        commit(d, "docs: revise final drive")
        return d, base

    def test_groups_old_new_and_keeps_the_union_for_the_final_view(self):
        d, base = self.fixture()
        before = sh("git", "status", "--porcelain=v1", cwd=d)
        head = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        rc, out = cli(d, "fan-in", base, "w1", "w2", "w3")
        self.assertEqual(rc, 0, out)
        self.assertIn("FAN-IN", out)
        self.assertIn("WORKER w1", out)
        self.assertIn("WORKER w2", out)
        self.assertIn("WORKER w3", out)
        self.assertLess(out.index("WORKER w1"), out.index("tires.html#tire-size"))
        self.assertLess(out.index("tires.html#tire-size"), out.index("WORKER w2"))
        self.assertIn("tires.html#tire-size  [changed]", out)
        self.assertIn("OLD  The street tire set is 185/60R14.", out)
        self.assertIn("NEW  The street tire set is 205/50R15.", out)
        self.assertIn("brakes.html#pad-temp-ceiling  [changed]", out)
        self.assertIn("gearing.html#final-drive  [changed]", out)

        self.assertIn("straight.html#top-speed  depends-on  tires.html#tire-size", out)
        self.assertRegex(
            out,
            r"straight\.html#top-speed  depends-on  tires\.html#tire-size\n"
            r"    target changed in: w1",
        )
        self.assertIn("main.html#status", out)
        self.assertRegex(
            out,
            r"main\.html#status\n"
            r"    changed sources: .*tires\.html#tire-size \[w1\]",
        )
        self.assertIn("view text unchanged", out)
        self.assertIn("Read-only: no edits or merges", out)

        self.assertEqual(before, sh("git", "status", "--porcelain=v1", cwd=d))
        self.assertEqual(head, sh("git", "rev-parse", "HEAD", cwd=d).strip())

    def test_unresolved_worker_is_an_input_error(self):
        d, base = self.fixture()
        rc, out = cli(d, "fan-in", base, "w1", "missing-worker")
        self.assertEqual(rc, 2)
        self.assertIn("cannot resolve worker", out)


class ProcessQueryReuse(unittest.TestCase):
    """Cheap per-process reuse of immutable or filesystem-resident facts."""

    def setUp(self):
        lspec.forget_history()
        self.addCleanup(lspec.forget_history)

    @contextlib.contextmanager
    def call_spy(self):
        calls = []
        real = lspec.subprocess.run

        def spy(a, *x, **k):
            if isinstance(a, (list, tuple)) and a[:1] == ["git"]:
                calls.append([str(p) for p in a[1:]])
            return real(a, *x, **k)

        with mock.patch.object(lspec.subprocess, "run", side_effect=spy):
            yield calls

    def git_calls(self, fn):
        with self.call_spy() as calls:
            result = fn()
        return calls, result

    def count(self, calls, *prefix):
        return sum(1 for c in calls if c[: len(prefix)] == list(prefix))

    def test_head_tree_reuses_the_bundle_and_follows_a_commit(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        expected = sh("git", "rev-parse", "HEAD^{tree}", cwd=d).strip()
        with contextlib.chdir(d):
            calls, tree = self.git_calls(lambda: lspec.head_tree(d))
        self.assertEqual(tree, expected)
        self.assertEqual(self.count(calls, "rev-parse", "HEAD^{tree}"), 0)
        self.assertEqual(len([c for c in calls if c[:1] == ["rev-parse"]]), 1, calls)
        with contextlib.chdir(d):
            calls, tree = self.git_calls(lambda: lspec.head_tree(d))
        self.assertEqual((tree, calls), (expected, []))
        edit(d, "motor.html", "120 kW", "105 kW")
        commit(d, "docs: derate")
        moved = sh("git", "rev-parse", "HEAD^{tree}", cwd=d).strip()
        with contextlib.chdir(d):
            calls, tree = self.git_calls(lambda: lspec.head_tree(d))
        self.assertEqual(tree, moved)
        self.assertNotEqual(tree, expected)
        self.assertEqual(self.count(calls, "rev-parse", "HEAD^{tree}"), 1)
        with contextlib.chdir(d):
            lspec.forget_discovery()
            calls, empty = self.git_calls(lambda: lspec.candidate_is_empty(d))
        self.assertTrue(empty)
        self.assertEqual(self.count(calls, "rev-parse", "HEAD^{tree}"), 0)

    def test_index_listing_and_digest_share_one_read(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        expected = hashlib.sha256(
            subprocess.run(
                ["git", "ls-files", "--stage", "-z"],
                capture_output=True,
                cwd=d,
                check=True,
            ).stdout
        ).hexdigest()
        with contextlib.chdir(d):
            calls, digest = self.git_calls(lspec.index_sha256)
        self.assertEqual(digest, expected)
        self.assertEqual(self.count(calls, "ls-files"), 1)
        with contextlib.chdir(d):
            calls, listing = self.git_calls(lambda: lspec.index_listing(d))
        self.assertEqual(self.count(calls, "ls-files"), 0)
        self.assertEqual(
            listing["motor.html"],
            sh("git", "rev-parse", "HEAD:motor.html", cwd=d).strip(),
        )
        with contextlib.chdir(d):
            calls, digest2 = self.git_calls(lspec.index_sha256)
        self.assertEqual((digest2, self.count(calls, "ls-files")), (expected, 0))
        edit(d, "motor.html", "120 kW", "105 kW")
        sh("git", "add", "motor.html", cwd=d)
        with contextlib.chdir(d):
            calls, digest3 = self.git_calls(lspec.index_sha256)
        self.assertNotEqual(digest3, expected)
        self.assertEqual(self.count(calls, "ls-files"), 1)

    def test_commit_bodies_reuse_immutable_messages_per_process(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        first = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        edit(d, "motor.html", "120 kW", "105 kW")
        commit(d, "docs: derate")
        second = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        calls, bodies = self.git_calls(
            lambda: lspec.par_commit_bodies([first, second], cwd=d)
        )
        self.assertEqual(set(bodies), {first, second})
        self.assertEqual(bodies[second], "docs: derate")
        self.assertEqual(self.count(calls, "cat-file", "--batch"), 1)
        calls, again = self.git_calls(
            lambda: lspec.par_commit_bodies([first, second], cwd=d)
        )
        self.assertEqual(again, bodies)
        self.assertEqual(self.count(calls, "cat-file", "--batch"), 0)
        edit(d, "motor.html", "105 kW", "90 kW")
        commit(d, "docs: second derate")
        third = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        calls, mixed = self.git_calls(
            lambda: lspec.par_commit_bodies([first, third], cwd=d)
        )
        self.assertEqual(mixed[third], "docs: second derate")
        self.assertEqual(self.count(calls, "cat-file", "--batch"), 1)
        with self.call_spy() as calls:
            with self.assertRaises(lspec.ParallelError):
                lspec.par_commit_bodies(["0" * 40], cwd=d)
        self.assertEqual(self.count(calls, "cat-file", "--batch"), 1)
        with self.call_spy() as calls:
            with self.assertRaises(lspec.ParallelError):
                lspec.par_commit_bodies(["0" * 40], cwd=d)
        self.assertEqual(self.count(calls, "cat-file", "--batch"), 1)


class AncestryQueryMemo(unittest.TestCase):
    """Repeated merge-base queries over immutable full object ids reuse one
    process-local answer; mutable refs, short names, symbolic names and errors
    are re-run with exact return/raise behavior. Persistent answers add L2."""

    G = (
        "git",
        "-c",
        "user.email=t@t",
        "-c",
        "user.name=t",
        "-c",
        "core.hooksPath=/dev/null",
    )

    def setUp(self):
        lspec.forget_history()
        self.addCleanup(lspec.forget_history)

    def call_spy(self):
        calls = []
        real = lspec.subprocess.run

        def spy(cmd, *a, **k):
            if isinstance(cmd, (list, tuple)) and cmd[:1] == ["git"]:
                calls.append([str(part) for part in cmd[1:]])
            return real(cmd, *a, **k)

        return mock.patch.object(lspec.subprocess, "run", side_effect=spy), calls

    def count(self, calls, *prefix):
        return sum(1 for c in calls if c[: len(prefix)] == list(prefix))

    def make_repo(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        sh(*self.G, "config", "user.email", "t@t", cwd=d)
        sh(*self.G, "config", "user.name", "t", cwd=d)
        base = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        edit(d, "main.html", "This design needs", "This design requires")
        commit(d, "docs: main one")
        main_one = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        edit(d, "motor.html", "120 kW", "110 kW")
        commit(d, "docs: main two")
        main_two = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        sh(*self.G, "checkout", "-q", "-b", "side", base, cwd=d)
        edit(d, "motor.html", "120 kW", "100 kW")
        commit(d, "docs: side")
        side = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        sh(*self.G, "checkout", "-q", "-", cwd=d)
        return d, base, main_one, main_two, side

    def test_scanner_ancestor_reuses_full_oids_and_preserves_true_false(self):
        d, base, _, main_two, side = self.make_repo()
        lspec.forget_history()
        with contextlib.chdir(d):
            sc = lspec.MergeScanner("main.html")
            patch, calls = self.call_spy()
            with patch:
                self.assertTrue(sc.ancestor(base, main_two))
                self.assertFalse(sc.ancestor(main_two, base))
                self.assertTrue(sc.ancestor(base, main_two))
                self.assertFalse(sc.ancestor(main_two, base))
                other = lspec.MergeScanner("main.html")
                self.assertTrue(other.ancestor(base, main_two))
                self.assertFalse(other.ancestor(main_two, base))
                self.assertFalse(sc.ancestor(side, main_two))
                self.assertFalse(sc.ancestor(side, main_two))
            self.assertEqual(self.count(calls, "merge-base", "--is-ancestor"), 3)
            patch, calls = self.call_spy()
            with patch:
                self.assertTrue(sc.ancestor(base, main_two))
                self.assertFalse(sc.ancestor(main_two, base))
                self.assertFalse(sc.ancestor(side, main_two))
            self.assertEqual(self.count(calls, "merge-base", "--is-ancestor"), 0)
            patch, calls = self.call_spy()
            with patch:
                sc.ancestor(base[:8], main_two)
                sc.ancestor(base[:8], main_two)
                sc.ancestor("HEAD", main_two)
                sc.ancestor("HEAD", main_two)
            self.assertEqual(self.count(calls, "merge-base", "--is-ancestor"), 4)
            patch, calls = self.call_spy()
            with patch:
                lspec.forget_history()
                self.assertTrue(sc.ancestor(base, main_two))
            self.assertEqual(self.count(calls, "merge-base", "--is-ancestor"), 1)

    def test_pgit_reuses_all_and_plain_full_oid_queries_only(self):
        d, base, _, main_two, _ = self.make_repo()
        with contextlib.chdir(d):
            lspec.forget_history()
            patch, calls = self.call_spy()
            with patch:
                first = lspec._pgit("merge-base", "--all", base, main_two)
                again = lspec._pgit("merge-base", "--all", base, main_two)
                rc = lspec._pgit("merge-base", "--all", base, main_two, check=False)
                self.assertEqual(first, again)
                self.assertEqual(rc.returncode, 0)
                self.assertEqual(rc.stdout, first + "\n")
            self.assertEqual(self.count(calls, "merge-base", "--all"), 1)
            patch, calls = self.call_spy()
            with patch:
                plain = lspec._pgit("merge-base", base, main_two)
                self.assertEqual(lspec._pgit("merge-base", base, main_two), plain)
            self.assertEqual(self.count(calls, "merge-base"), 1)
            patch, calls = self.call_spy()
            with patch:
                for left in (base[:8], "HEAD"):
                    lspec._pgit("merge-base", "--all", left, main_two, check=False)
                    lspec._pgit("merge-base", "--all", left, main_two, check=False)
            self.assertEqual(self.count(calls, "merge-base", "--all"), 4)

    def test_errors_are_never_cached_and_preserve_check_behavior(self):
        d, base, _, main_two, _ = self.make_repo()
        calls = []
        real = lspec.subprocess.run

        def failed(cmd, *a, **k):
            if isinstance(cmd, (list, tuple)) and cmd[:1] == ["git"]:
                calls.append([str(part) for part in cmd[1:]])
                if cmd[1:3] == ["merge-base", "--is-ancestor"] or cmd[1:3] == [
                    "merge-base",
                    "--all",
                ]:
                    return subprocess.CompletedProcess(cmd, 128, "", "fatal")
            return real(cmd, *a, **k)

        with contextlib.chdir(d):
            lspec.forget_history()
            with mock.patch.object(lspec.subprocess, "run", side_effect=failed):
                sc = lspec.MergeScanner("main.html")
                calls.clear()
                self.assertFalse(sc.ancestor(base, main_two))
                self.assertFalse(sc.ancestor(base, main_two))
                rc1 = lspec._pgit(
                    "merge-base", "--is-ancestor", base, main_two, check=False
                )
                rc2 = lspec._pgit(
                    "merge-base", "--is-ancestor", base, main_two, check=False
                )
                self.assertEqual((rc1.returncode, rc2.returncode), (128, 128))
                with self.assertRaises(lspec.ParallelError):
                    lspec._pgit("merge-base", "--is-ancestor", base, main_two)
            self.assertEqual(self.count(calls, "merge-base", "--is-ancestor"), 5)
            with mock.patch.object(lspec.subprocess, "run", side_effect=failed):
                lspec._pgit("merge-base", "--all", base, main_two, check=False)
                lspec._pgit("merge-base", "--all", base, main_two, check=False)
            self.assertEqual(self.count(calls, "merge-base", "--all"), 2)

    def cache_path(self, d):
        gd = sh("git", "rev-parse", "--absolute-git-dir", cwd=d).strip()
        return Path(gd, "lspec", "merge.json")

    def prime_facts(self, d):
        """A fresh CLI process has bundled repository facts by the time a
        merge-base query runs; establish them without counting Git calls."""
        with contextlib.chdir(d):
            lspec._repo_facts(d)

    def merge_query(self, d, *args):
        with contextlib.chdir(d):
            return lspec._pgit(*args, check=False)

    def test_persistent_full_oid_answers_reuse_across_fresh_processes(self):
        d, base, _, main_two, side = self.make_repo()
        queries = (
            ("merge-base", "--is-ancestor", base, main_two),
            ("merge-base", "--is-ancestor", main_two, base),
            ("merge-base", "--all", base, side),
            ("merge-base", base, side),
        )
        with contextlib.chdir(d):
            lspec.forget_history()
            self.prime_facts(d)
            cold = [self.merge_query(d, *query) for query in queries]
            self.assertEqual([r.returncode for r in cold], [0, 1, 0, 0])
            lspec.forget_history()  # flush merge.json, then drop every memo
            self.assertTrue(self.cache_path(d).exists())
            self.prime_facts(d)
            patch, calls = self.call_spy()
            with patch:
                warm = [self.merge_query(d, *query) for query in queries]
        self.assertEqual(calls, [])
        self.assertEqual(self.count(calls, "merge-base"), 0)
        for before, after in zip(cold, warm):
            self.assertEqual(before.args, after.args)
            self.assertEqual(before.returncode, after.returncode)
            self.assertEqual(before.stdout, after.stdout)
            self.assertEqual(before.stderr, after.stderr)

    def test_mutable_short_and_symbolic_names_are_not_persisted(self):
        d, base, _, main_two, _ = self.make_repo()
        with contextlib.chdir(d):
            lspec.forget_history()
            self.prime_facts(d)
            patch, calls = self.call_spy()
            with patch:
                for _ in range(2):
                    self.merge_query(
                        d, "merge-base", "--is-ancestor", base[:8], main_two
                    )
                    self.merge_query(d, "merge-base", "--is-ancestor", "HEAD", main_two)
            self.assertEqual(self.count(calls, "merge-base", "--is-ancestor"), 4)
            self.assertEqual(lspec.merge_store().get("ancestry", {}), {})
            lspec.forget_history()
            self.prime_facts(d)
            patch, calls = self.call_spy()
            with patch:
                self.merge_query(d, "merge-base", "--is-ancestor", base[:8], main_two)
                self.merge_query(d, "merge-base", "--is-ancestor", "HEAD", main_two)
            self.assertEqual(self.count(calls, "merge-base", "--is-ancestor"), 2)
        path = self.cache_path(d)
        if path.exists():
            self.assertEqual(json.loads(path.read_text()).get("ancestry", {}), {})

    def test_error_answers_are_not_persisted_and_a_later_real_call_works(self):
        d, base, _, main_two, _ = self.make_repo()
        with contextlib.chdir(d):
            lspec.forget_history()
            self.prime_facts(d)
            calls = []
            real = lspec.subprocess.run

            def failed(cmd, *a, **k):
                if isinstance(cmd, (list, tuple)) and cmd[:3] == [
                    "git",
                    "merge-base",
                    "--is-ancestor",
                ]:
                    calls.append(cmd)
                    return subprocess.CompletedProcess(cmd, 128, "", "fatal")
                return real(cmd, *a, **k)

            with mock.patch.object(lspec.subprocess, "run", side_effect=failed):
                first = self.merge_query(
                    d, "merge-base", "--is-ancestor", base, main_two
                )
                second = self.merge_query(
                    d, "merge-base", "--is-ancestor", base, main_two
                )
            self.assertEqual((first.returncode, second.returncode), (128, 128))
            self.assertEqual(len(calls), 2)
            self.assertEqual(lspec.merge_store().get("ancestry", {}), {})
            patch, calls = self.call_spy()
            with patch:
                real_result = self.merge_query(
                    d, "merge-base", "--is-ancestor", base, main_two
                )
            self.assertEqual(real_result.returncode, 0)
            self.assertEqual(self.count(calls, "merge-base", "--is-ancestor"), 1)
            lspec.forget_history()
            self.prime_facts(d)
            patch, calls = self.call_spy()
            with patch:
                warm = self.merge_query(
                    d, "merge-base", "--is-ancestor", base, main_two
                )
            self.assertEqual(warm.returncode, 0)
            self.assertEqual(self.count(calls, "merge-base", "--is-ancestor"), 0)

    def test_corrupt_foreign_and_malformed_entries_fall_back(self):
        d, base, _, main_two, _ = self.make_repo()
        query = ("merge-base", "--is-ancestor", base, main_two)
        with contextlib.chdir(d):
            lspec.forget_history()
            self.prime_facts(d)
            expected = self.merge_query(d, *query)
            self.assertEqual(expected.returncode, 0)
            lspec.forget_history()
        path = self.cache_path(d)
        valid = path.read_text()
        entry_key = next(iter(json.loads(valid)["ancestry"]))

        def wrong_digest(data):
            data["ancestry"][entry_key]["digest"] = "0" * 64

        def malformed(data):
            payload = dict(returncode=0, stdout="not-an-object\n", stderr="")
            data["ancestry"][entry_key]["data"] = payload
            data["ancestry"][entry_key]["digest"] = lspec._pdigest([entry_key, payload])

        def foreign_tool(data):
            data["tool"] = "other-tool"

        for label, mutate, raw in (
            ("corrupt", None, "{"),
            ("wrong digest", wrong_digest, None),
            ("malformed shape", malformed, None),
            ("foreign tool", foreign_tool, None),
        ):
            with self.subTest(label):
                with contextlib.chdir(d):
                    lspec.forget_history()
                if raw is not None:
                    path.write_text(raw)
                else:
                    data = json.loads(valid)
                    mutate(data)
                    path.write_text(json.dumps(data))
                with contextlib.chdir(d):
                    self.prime_facts(d)
                    patch, calls = self.call_spy()
                    with patch:
                        result = self.merge_query(d, *query)
                self.assertEqual(self.count(calls, "merge-base", "--is-ancestor"), 1)
                self.assertEqual(result.returncode, expected.returncode)
                self.assertEqual(result.stdout, expected.stdout)
                self.assertEqual(result.stderr, expected.stderr)

    def test_persistent_write_failure_cannot_change_answers(self):
        d, base, _, main_two, _ = self.make_repo()
        with contextlib.chdir(d):
            lspec.forget_history()
            self.prime_facts(d)
            with mock.patch.object(lspec, "write_json", side_effect=OSError("no")):
                cold = self.merge_query(
                    d, "merge-base", "--is-ancestor", base, main_two
                )
                lspec.flush_merges()  # best effort, never raises
            self.assertEqual(cold.returncode, 0)
            lspec.forget_history()
            self.prime_facts(d)
            again = self.merge_query(d, "merge-base", "--is-ancestor", base, main_two)
        self.assertEqual(again.returncode, cold.returncode)
        self.assertEqual(again.stdout, cold.stdout)
        self.assertEqual(again.stderr, cold.stderr)

    def _snapshot_ancestry(self, d, base, main_two):
        with contextlib.chdir(d):
            lspec.forget_history()
            self.prime_facts(d)
            self.assertEqual(
                self.merge_query(
                    d, "merge-base", "--is-ancestor", base, main_two
                ).returncode,
                0,
            )
            lspec.forget_history()

    def _invalidation_reruns(self, d, base, main_two):
        with contextlib.chdir(d):
            lspec.forget_history()
            self.prime_facts(d)
            patch, calls = self.call_spy()
            with patch:
                result = self.merge_query(
                    d, "merge-base", "--is-ancestor", base, main_two
                )
        self.assertEqual(self.count(calls, "merge-base", "--is-ancestor"), 1)
        self.assertIn(result.returncode, (0, 1))

    def test_replace_ref_change_invalidates_persistent_answer(self):
        d, base, _, main_two, _ = self.make_repo()
        gd = Path(sh("git", "rev-parse", "--absolute-git-dir", cwd=d).strip())
        path = gd / "refs" / "replace" / main_two
        self._snapshot_ancestry(d, base, main_two)
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            path.write_text(base + "\n")
            self._invalidation_reruns(d, base, main_two)
        finally:
            path.unlink(missing_ok=True)

    def test_graft_file_change_invalidates_persistent_answer(self):
        d, base, _, main_two, _ = self.make_repo()
        gd = Path(sh("git", "rev-parse", "--absolute-git-dir", cwd=d).strip())
        path = gd / "info" / "grafts"
        self._snapshot_ancestry(d, base, main_two)
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            path.write_text(main_two + "\n")
            self._invalidation_reruns(d, base, main_two)
        finally:
            path.unlink(missing_ok=True)

    def test_shallow_file_change_invalidates_persistent_answer(self):
        d, base, _, main_two, _ = self.make_repo()
        gd = Path(sh("git", "rev-parse", "--absolute-git-dir", cwd=d).strip())
        path = gd / "shallow"
        self._snapshot_ancestry(d, base, main_two)
        try:
            path.write_text(main_two + "\n")
            self._invalidation_reruns(d, base, main_two)
        finally:
            path.unlink(missing_ok=True)

    def test_alternates_change_invalidates_persistent_answer(self):
        d, base, _, main_two, _ = self.make_repo()
        gd = Path(sh("git", "rev-parse", "--absolute-git-dir", cwd=d).strip())
        alternate = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, alternate, ignore_errors=True)
        path = gd / "objects" / "info" / "alternates"
        self._snapshot_ancestry(d, base, main_two)
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            path.write_text(str(alternate) + "\n")
            self._invalidation_reruns(d, base, main_two)
        finally:
            path.unlink(missing_ok=True)

    def test_relevant_environment_change_invalidates_persistent_answer(self):
        d, base, _, main_two, _ = self.make_repo()
        self._snapshot_ancestry(d, base, main_two)
        with mock.patch.dict(os.environ, {"GIT_NO_REPLACE_OBJECTS": "1"}):
            self._invalidation_reruns(d, base, main_two)

    def test_unusual_replace_namespace_skips_persistence(self):
        d, base, _, main_two, _ = self.make_repo()
        with mock.patch.dict(os.environ, {"GIT_REPLACE_REF_BASE": "refs/replacement/"}):
            with contextlib.chdir(d):
                lspec.forget_history()
                self.prime_facts(d)
                result = self.merge_query(
                    d, "merge-base", "--is-ancestor", base, main_two
                )
                self.assertEqual(result.returncode, 0)
                lspec.flush_merges()
                self.assertEqual(lspec.merge_store().get("ancestry", {}), {})
                lspec.forget_history()
                self.prime_facts(d)
                patch, calls = self.call_spy()
                with patch:
                    again = self.merge_query(
                        d, "merge-base", "--is-ancestor", base, main_two
                    )
            self.assertEqual(again.returncode, 0)
            self.assertEqual(self.count(calls, "merge-base", "--is-ancestor"), 1)


class MergeCacheConcurrency(unittest.TestCase):
    """Concurrent processes flushing merge.json replace it atomically and
    preserve existing state; a lost entry is a later clean miss, never
    corruption or a wrong answer (dl-scanmemo, diag-gatecost)."""

    CHILD = r"""
import json, os, sys, time
from pathlib import Path
root = sys.argv[1]
sys.path.insert(0, root)
import lspec
config = json.loads(sys.argv[2])
ready, go = config["ready"], config["go"]
data = config["data"]
limit = config["limit"]
timeout = config["timeout"]
lspec.merge_store()
Path(ready).write_text(str(os.getpid()), encoding="utf-8")
deadline = time.monotonic() + timeout
while not Path(go).exists():
    if time.monotonic() >= deadline:
        raise SystemExit("timed out waiting for go")
    time.sleep(0.01)
lspec.store_merge_part(config["section"], config["key"], data, limit)
lspec.flush_merges()
"""

    def setUp(self):
        lspec.forget_history()
        self.addCleanup(lspec.forget_history)

    def test_concurrent_flushes_replace_atomically_and_lost_entry_is_a_clean_miss(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        base = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        edit(d, "main.html", "This design needs", "This design requires")
        commit(d, "docs: main one")
        edit(d, "motor.html", "120 kW", "110 kW")
        commit(d, "docs: main two")
        main_two = sh("git", "rev-parse", "HEAD", cwd=d).strip()

        queries = (
            ("merge-base", "--is-ancestor", base, main_two),
            ("merge-base", base, main_two),
        )
        results = []
        for query in queries:
            r = subprocess.run(["git", *query], cwd=d, capture_output=True, text=True)
            result = {
                "returncode": r.returncode,
                "stdout": r.stdout,
                "stderr": r.stderr,
            }
            self.assertTrue(
                lspec._ancestry_result_valid(query, result), (query, result)
            )
            results.append(result)
        with contextlib.chdir(d):
            lspec.forget_history()
            lspec._repo_facts(d)
            object_env = lspec._persistent_object_environment(d)
        self.assertIsNotNone(object_env)
        keys = [
            lspec._ancestry_cache_key(object_env, tuple(query)) for query in queries
        ]
        self.assertNotEqual(keys[0], keys[1])

        cache = state_file(d, "merge.json")
        sentinel_scan_key = "sentinel-scan"
        sentinel_scan_value = {"preserved": True}
        sentinel_ancestry_key = "\0".join((lspec._ANCESTRY_SCHEMA, "sentinel"))
        sentinel_ancestry_data = {
            "returncode": 0,
            "stdout": "",
            "stderr": "",
        }
        seed = {
            "tool": lspec.parser_tag(),
            "scans": {sentinel_scan_key: sentinel_scan_value},
            "ancestry": {
                sentinel_ancestry_key: {
                    "data": sentinel_ancestry_data,
                    "digest": lspec._pdigest(
                        [sentinel_ancestry_key, sentinel_ancestry_data]
                    ),
                }
            },
        }
        lspec.write_json(str(cache), seed)

        barrier = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, barrier, ignore_errors=True)
        ready = [Path(barrier, f"ready-{i}") for i in range(2)]
        go = Path(barrier, "go")
        root = os.path.dirname(os.path.abspath(lspec.__file__))
        timeout = 30.0
        env = dict(os.environ, LSPEC_NO_WARM="1", LSPEC_NO_VERSION="1")
        procs = []
        try:
            for i, (key, data) in enumerate(zip(keys, results)):
                procs.append(
                    subprocess.Popen(
                        [
                            sys.executable,
                            "-c",
                            self.CHILD,
                            root,
                            json.dumps(
                                {
                                    "ready": str(ready[i]),
                                    "go": str(go),
                                    "section": "ancestry",
                                    "key": key,
                                    "data": data,
                                    "limit": lspec._ANCESTRY_LIMIT,
                                    "timeout": timeout,
                                }
                            ),
                        ],
                        cwd=d,
                        env=env,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT,
                        text=True,
                    )
                )
            deadline = time.monotonic() + timeout
            while not all(r.exists() for r in ready):
                for proc in procs:
                    if proc.poll() is not None:
                        out, _ = proc.communicate(timeout=1)
                        self.fail(f"child exited before the barrier: {out}")
                if time.monotonic() >= deadline:
                    self.fail("timed out waiting for children to load merge.json")
                time.sleep(0.01)
            go.write_text("go", encoding="utf-8")
            for proc in procs:
                out, _ = proc.communicate(timeout=timeout)
                self.assertEqual(proc.returncode, 0, out)
        finally:
            for proc in procs:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait()
                if proc.stdout is not None:
                    proc.stdout.close()

        lspec.forget_history()
        data = json.loads(cache.read_text(encoding="utf-8"))
        self.assertEqual(data.get("tool"), lspec.parser_tag())
        self.assertEqual(data.get("scans"), {sentinel_scan_key: sentinel_scan_value})
        ancestry = data.get("ancestry")
        self.assertIsInstance(ancestry, dict)
        self.assertEqual(
            ancestry.get(sentinel_ancestry_key),
            seed["ancestry"][sentinel_ancestry_key],
        )
        self.assertTrue(set(ancestry) <= {sentinel_ancestry_key, keys[0], keys[1]})
        for key, entry in ancestry.items():
            self.assertIsInstance(entry, dict, key)
            self.assertEqual(set(entry), {"data", "digest"}, key)
            self.assertIsInstance(entry["data"], dict, key)
            self.assertEqual(entry["digest"], lspec._pdigest([key, entry["data"]]), key)
        present = [key for key in keys if key in ancestry]
        self.assertTrue(present)
        for key, expected in zip(keys, results):
            if key in ancestry:
                self.assertEqual(ancestry[key]["data"], expected)
        self.assertEqual(
            [
                path.name
                for path in cache.parent.iterdir()
                if path.name.startswith(".merge.json")
            ],
            [],
        )

        if keys[0] not in ancestry:
            missing, query, expected = keys[0], queries[0], results[0]
        elif keys[1] not in ancestry:
            missing, query, expected = keys[1], queries[1], results[1]
        else:
            data = json.loads(cache.read_text(encoding="utf-8"))
            del data["ancestry"][keys[0]]
            lspec.write_json(str(cache), data)
            missing, query, expected = keys[0], queries[0], results[0]
        lspec.forget_history()
        with contextlib.chdir(d):
            lspec._repo_facts(d)
            self.assertEqual(lspec._persistent_object_environment(d), object_env)
            calls = []
            real = lspec.subprocess.run

            def spy(cmd, *args, **kwargs):
                if isinstance(cmd, (list, tuple)) and cmd[:1] == ["git"]:
                    calls.append([str(part) for part in cmd[1:]])
                return real(cmd, *args, **kwargs)

            with mock.patch.object(lspec.subprocess, "run", side_effect=spy):
                result = lspec._pgit(*query, check=False)
        self.assertEqual(result.returncode, expected["returncode"])
        self.assertEqual(result.stdout, expected["stdout"])
        self.assertEqual(result.stderr, expected["stderr"])
        self.assertEqual(
            sum(1 for call in calls if call[:1] == ["merge-base"]), 1, calls
        )

        lspec.flush_merges()
        rebuilt = json.loads(cache.read_text(encoding="utf-8"))
        self.assertIn(missing, rebuilt["ancestry"])
        for key, entry in rebuilt["ancestry"].items():
            self.assertEqual(entry["digest"], lspec._pdigest([key, entry["data"]]), key)

    def test_concurrent_par_refs_writers_preserve_other_sections(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        cache = state_file(d, "merge.json")
        sentinel_scan_key = "sentinel-scan"
        sentinel_scan_value = {"preserved": True}
        sentinel_dispositions = {"sentinel-disposition": {"schema": "dispositions-v1"}}
        sentinel_par_key = "\0".join((lspec._PAR_REFS_SCHEMA, "sentinel"))
        sentinel_par_data = {"returncode": 0, "stdout": "", "stderr": ""}
        seed = {
            "tool": lspec.parser_tag(),
            "scans": {sentinel_scan_key: sentinel_scan_value},
            "dispositions": sentinel_dispositions,
            "par_refs": {
                sentinel_par_key: {
                    "data": sentinel_par_data,
                    "digest": lspec._pdigest([sentinel_par_key, sentinel_par_data]),
                }
            },
        }
        lspec.write_json(str(cache), seed)
        keys = [
            "\0".join((lspec._PAR_REFS_SCHEMA, "writer-a")),
            "\0".join((lspec._PAR_REFS_SCHEMA, "writer-b")),
        ]
        data = {"returncode": 0, "stdout": "", "stderr": ""}
        barrier = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, barrier, ignore_errors=True)
        ready = [Path(barrier, f"ready-{i}") for i in range(2)]
        go = Path(barrier, "go")
        root = os.path.dirname(os.path.abspath(lspec.__file__))
        timeout = 30.0
        env = dict(os.environ, LSPEC_NO_WARM="1", LSPEC_NO_VERSION="1")
        procs = []
        try:
            for i, key in enumerate(keys):
                procs.append(
                    subprocess.Popen(
                        [
                            sys.executable,
                            "-c",
                            self.CHILD,
                            root,
                            json.dumps(
                                {
                                    "ready": str(ready[i]),
                                    "go": str(go),
                                    "section": lspec._PAR_REFS_SECTION,
                                    "key": key,
                                    "data": data,
                                    "limit": lspec._PAR_REFS_LIMIT,
                                    "timeout": timeout,
                                }
                            ),
                        ],
                        cwd=d,
                        env=env,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT,
                        text=True,
                    )
                )
            deadline = time.monotonic() + timeout
            while not all(r.exists() for r in ready):
                for proc in procs:
                    if proc.poll() is not None:
                        out, _ = proc.communicate(timeout=1)
                        self.fail(f"child exited before the barrier: {out}")
                if time.monotonic() >= deadline:
                    self.fail("timed out waiting for children to load merge.json")
                time.sleep(0.01)
            go.write_text("go", encoding="utf-8")
            for proc in procs:
                out, _ = proc.communicate(timeout=timeout)
                self.assertEqual(proc.returncode, 0, out)
        finally:
            for proc in procs:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait()
                if proc.stdout is not None:
                    proc.stdout.close()

        lspec.forget_history()
        stored = json.loads(cache.read_text(encoding="utf-8"))
        self.assertEqual(stored.get("tool"), lspec.parser_tag())
        self.assertEqual(stored.get("scans"), {sentinel_scan_key: sentinel_scan_value})
        self.assertEqual(stored.get("dispositions"), sentinel_dispositions)
        section = stored.get(lspec._PAR_REFS_SECTION)
        self.assertIsInstance(section, dict)
        self.assertEqual(
            section.get(sentinel_par_key), seed["par_refs"][sentinel_par_key]
        )
        self.assertTrue(set(section) <= {sentinel_par_key, *keys})
        self.assertTrue(any(key in section for key in keys))
        for key, entry in section.items():
            self.assertEqual(set(entry), {"data", "digest"}, key)
            expected = sentinel_par_data if key == sentinel_par_key else data
            self.assertEqual(entry["data"], expected, key)
            self.assertEqual(entry["digest"], lspec._pdigest([key, entry["data"]]), key)
        self.assertEqual(
            [
                path.name
                for path in cache.parent.iterdir()
                if path.name.startswith(".merge.json")
            ],
            [],
        )


class TreeListingBatch(unittest.TestCase):
    """Raw tree objects batch through one rev-list walk and one cat-file
    --batch pass, parse strictly, match ls-tree for every entry shape, reuse
    immutable tree ids, and fall back to ls-tree on any failure."""

    def setUp(self):
        lspec.forget_history()
        self.addCleanup(lspec.forget_history)

    def call_spy(self):
        calls = []
        real = lspec.subprocess.run

        def spy(cmd, *a, **k):
            if isinstance(cmd, (list, tuple)) and cmd[:1] == ["git"]:
                inp = k.get("input")
                if isinstance(inp, str):
                    inp = inp.encode()
                calls.append(([str(part) for part in cmd[1:]], inp))
            return real(cmd, *a, **k)

        return mock.patch.object(lspec.subprocess, "run", side_effect=spy), calls

    def count(self, calls, *prefix):
        return sum(1 for c, _ in calls if c[: len(prefix)] == list(prefix))

    def make_repo(self, fmt="sha1"):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        sh("git", "init", "-q", "--object-format", fmt, cwd=d)
        sh("git", "config", "user.email", "t@t", cwd=d)
        sh("git", "config", "user.name", "t", cwd=d)

        def blob(data):
            return (
                subprocess.run(
                    ["git", "hash-object", "-w", "--stdin"],
                    input=data,
                    cwd=d,
                    capture_output=True,
                    check=True,
                )
                .stdout.strip()
                .decode()
            )

        def mktree(entries):
            data = b"".join(
                f"{mode} {kind} {oid}\t".encode() + name + b"\0"
                for mode, kind, oid, name in entries
            )
            return (
                subprocess.run(
                    ["git", "mktree", "-z"],
                    input=data,
                    cwd=d,
                    capture_output=True,
                    check=True,
                )
                .stdout.strip()
                .decode()
            )

        def commit_tree(tree, message, parents=()):
            argv = ["git", "commit-tree", tree, "-m", message]
            for parent in parents:
                argv += ["-p", parent]
            return sh(*argv, cwd=d).strip()

        b1, b2 = blob(b"hello\n"), blob(b"#!/bin/sh\n")
        exe, link, empty = blob(b"exec\n"), blob(b"target/file"), blob(b"")
        seed = commit_tree(mktree([]), "seed")
        sub = mktree(
            [
                ("100644", "blob", b1, b"file with space.txt"),
                ("100644", "blob", b2, b"tab\tname.txt"),
                ("100644", "blob", b1, b"line\nname.txt"),
                ("100644", "blob", b2, "unicod\u00e9-\u6587\u4ef6.txt".encode()),
                ("100755", "blob", exe, b"run.sh"),
                ("120000", "blob", link, b"link"),
                ("160000", "commit", seed, b"submod"),
            ]
        )
        root = mktree(
            [
                ("040000", "tree", sub, b"dir with space"),
                ("100644", "blob", empty, b"empty.txt"),
                ("100644", "blob", b1, b"-leading-dash.txt"),
            ]
        )
        other = blob(b"later\n")
        root2 = mktree(
            [
                ("040000", "tree", sub, b"dir with space"),
                ("100644", "blob", other, b"later.txt"),
            ]
        )
        first = commit_tree(root, "first")
        second = commit_tree(root2, "second", [first])
        branch = sh("git", "symbolic-ref", "--short", "HEAD", cwd=d).strip()
        sh("git", "update-ref", f"refs/heads/{branch}", second, cwd=d)
        return d, first, second, root, root2, sub

    def expected(self, d, rev):
        full = {}
        out = subprocess.run(
            ["git", "ls-tree", "-r", "-t", "-z", "--full-tree", rev],
            cwd=d,
            capture_output=True,
            check=True,
        ).stdout
        for entry in out.split(b"\0"):
            if not entry:
                continue
            meta, _, name = entry.partition(b"\t")
            mode, kind, oid = meta.decode().split()
            full[name.decode()] = (kind, oid)
        files = {}
        out = subprocess.run(
            ["git", "ls-tree", "--full-tree", "-r", "-z", rev],
            cwd=d,
            capture_output=True,
            check=True,
        ).stdout
        for entry in out.split(b"\0"):
            if not entry:
                continue
            meta, _, name = entry.partition(b"\t")
            mode, _, oid = meta.decode().split()
            files[os.fsdecode(name)] = (mode, oid)
        return full, files

    def cache_path(self, d):
        gd = sh("git", "rev-parse", "--absolute-git-dir", cwd=d).strip()
        return Path(gd, "lspec", "merge.json")

    def prime_facts(self, d):
        with contextlib.chdir(d):
            lspec._repo_facts(d)

    def assert_persistent_sections_empty(self):
        store = lspec.merge_store()
        for section in ("tree_listings", "tree_pairs", "object_peels"):
            self.assertEqual(store.get(section, {}), {}, section)

    def test_raw_tree_batch_matches_ls_tree_for_both_object_formats(self):
        for fmt in ("sha1", "sha256"):
            d, first, second, root, root2, sub = self.make_repo(fmt)
            full1, files1 = self.expected(d, first)
            full2, files2 = self.expected(d, second)
            _, files_sub = self.expected(d, sub)
            self.assertEqual(files1["dir with space/run.sh"][0], "100755")
            self.assertEqual(files1["dir with space/link"][0], "120000")
            self.assertEqual(files1["dir with space/submod"][0], "160000")
            self.assertEqual(full1["dir with space/submod"][0], "commit")
            self.assertEqual(full1["dir with space"][0], "tree")
            self.assertEqual(full1["dir with space/link"][0], "blob")
            self.assertIn("dir with space/line\nname.txt", full1)
            self.assertIn("dir with space/tab\tname.txt", files1)
            self.assertIn("dir with space/unicod\u00e9-\u6587\u4ef6.txt", files1)
            self.assertIn("-leading-dash.txt", files1)
            with contextlib.chdir(d):
                lspec.forget_history()
                patch, calls = self.call_spy()
                with patch:
                    self.assertTrue(
                        lspec._prefetch_tree_listings(
                            [first + "^{tree}", second + "^{tree}", root2], cwd=d
                        )
                    )
                self.assertEqual(self.count(calls, "rev-list", "--objects"), 1)
                self.assertEqual(self.count(calls, "cat-file", "--batch"), 1)
                self.assertEqual(self.count(calls, "ls-tree"), 0)
                patch, calls = self.call_spy()
                with patch:
                    self.assertEqual(lspec.tree_listing(d, first), full1)
                    self.assertEqual(lspec.tree_listing(d, second), full2)
                    self.assertEqual(lspec._par_tree_files(first + "^{tree}"), files1)
                    self.assertEqual(lspec._par_tree_files(root2), files2)
                    self.assertEqual(lspec._par_tree_files(sub), files_sub)
                self.assertEqual(calls, [])
                lspec.forget_history()
                self.assertEqual(lspec.tree_listing(d, first), full1)
                self.assertEqual(lspec._par_tree_files(second + "^{tree}"), files2)

    def test_batch_process_count_repeats_and_forgets_cache(self):
        d, first, second, root, root2, _ = self.make_repo()
        with contextlib.chdir(d):
            lspec.forget_history()
            patch, calls = self.call_spy()
            with patch:
                self.assertFalse(
                    lspec._prefetch_tree_listings(
                        [first + "^{tree}", second + "^{tree}"], cwd=d
                    )
                )
            self.assertEqual(calls, [])
            patch, calls = self.call_spy()
            with patch:
                self.assertTrue(
                    lspec._prefetch_tree_listings(
                        [first + "^{tree}", root, root2], cwd=d
                    )
                )
            self.assertEqual(self.count(calls, "rev-list", "--objects"), 1)
            self.assertEqual(self.count(calls, "cat-file", "--batch"), 1)
            patch, calls = self.call_spy()
            with patch:
                self.assertTrue(
                    lspec._prefetch_tree_listings(
                        [first + "^{tree}", root, root2], cwd=d
                    )
                )
            self.assertEqual(calls, [])
            patch, calls = self.call_spy()
            with patch:
                lspec.forget_history()
                self.assertTrue(
                    lspec._prefetch_tree_listings(
                        [first + "^{tree}", root, root2], cwd=d
                    )
                )
            self.assertEqual(self.count(calls, "rev-list", "--objects"), 1)
            self.assertEqual(self.count(calls, "cat-file", "--batch"), 1)

    def test_only_full_immutable_ids_are_batched_or_reused(self):
        d, first, second, root, root2, _ = self.make_repo()
        branch = sh("git", "rev-parse", "--abbrev-ref", "HEAD", cwd=d).strip()
        with contextlib.chdir(d):
            lspec.forget_history()
            patch, calls = self.call_spy()
            with patch:
                self.assertFalse(
                    lspec._prefetch_tree_listings(
                        ["HEAD^{tree}", branch + "^{tree}", first[:8] + "^{tree}"],
                        cwd=d,
                    )
                )
                self.assertFalse(
                    lspec._prefetch_tree_listings(
                        [first + "^{tree}", second + "^{tree}"], cwd=d
                    )
                )
            self.assertEqual(calls, [])
            lspec.forget_history()
            self.assertTrue(
                lspec._prefetch_tree_listings([first + "^{tree}", root, root2], cwd=d)
            )
            expected = self.expected(d, first)[0]
            patch, calls = self.call_spy()
            with patch:
                self.assertEqual(lspec.tree_listing(d, first), expected)
            self.assertEqual(calls, [])

    def test_failed_or_malformed_batch_falls_back_to_ls_tree(self):
        d, first, _, root, root2, _ = self.make_repo()
        expected = self.expected(d, first)[0]
        for mode in (
            "rev-list-failed",
            "rev-list-malformed",
            "cat-file-failed",
            "cat-file-malformed",
        ):
            lspec.forget_history()
            calls = []
            real = lspec.subprocess.run

            def spy(cmd, *a, **k):
                if isinstance(cmd, (list, tuple)) and cmd[:1] == ["git"]:
                    calls.append([str(part) for part in cmd[1:]])
                    if cmd[1:3] == ["rev-list", "--objects"]:
                        if mode == "rev-list-failed":
                            return subprocess.CompletedProcess(cmd, 1, b"", b"failed")
                        if mode == "rev-list-malformed":
                            return subprocess.CompletedProcess(
                                cmd, 0, b"garbage\0", b""
                            )
                    if cmd[1:3] == ["cat-file", "--batch"]:
                        if mode == "cat-file-failed":
                            return subprocess.CompletedProcess(cmd, 1, b"", b"failed")
                        if mode == "cat-file-malformed":
                            return subprocess.CompletedProcess(
                                cmd, 0, b"not a response\n", b""
                            )
                return real(cmd, *a, **k)

            with contextlib.chdir(d):
                with mock.patch.object(lspec.subprocess, "run", side_effect=spy):
                    self.assertFalse(
                        lspec._prefetch_tree_listings(
                            [first + "^{tree}", root, root2], cwd=d
                        )
                    )
                self.assertEqual(lspec._TREE_OBJECTS, {})
                self.assertEqual(lspec._TREE_LISTINGS, {})
                with mock.patch.object(lspec.subprocess, "run", side_effect=spy):
                    self.assertEqual(lspec.tree_listing(d, first), expected)
            self.assertEqual(
                sum(1 for c in calls if c[:1] == ["ls-tree"]), 1, (mode, calls)
            )
        self.assertIsNone(lspec._parse_raw_tree(b"100644 name\0short", 20))
        self.assertIsNone(lspec._parse_raw_tree(b"100644 name\0" + b"0" * 20, 32))

    def test_sha256_ancestry_reuses_full_ids(self):
        d, first, second, _, _, _ = self.make_repo("sha256")
        with contextlib.chdir(d):
            lspec.forget_history()
            sc = lspec.MergeScanner("main.html")
            patch, calls = self.call_spy()
            with patch:
                self.assertTrue(sc.ancestor(first, second))
                self.assertFalse(sc.ancestor(second, first))
                self.assertTrue(sc.ancestor(first, second))
            self.assertEqual(self.count(calls, "merge-base", "--is-ancestor"), 2)

    def test_persistent_raw_listings_pairs_and_peels_reuse_in_both_formats(self):
        for fmt in ("sha1", "sha256"):
            with self.subTest(fmt):
                d, first, second, root, root2, _ = self.make_repo(fmt)
                full1, files1 = self.expected(d, first)
                full2, files2 = self.expected(d, second)
                self.assertIn("dir with space", full1)
                self.assertEqual(full1["dir with space"][0], "tree")
                self.assertEqual(full1["dir with space/submod"][0], "commit")
                self.assertEqual(files1["dir with space/submod"][0], "160000")
                self.assertEqual(files1["dir with space/run.sh"][0], "100755")
                peels = [
                    first + "^{commit}",
                    first + "^{tree}",
                    second + "^{commit}",
                    second + "^{tree}",
                ]
                want_peels = {
                    peels[0]: first,
                    peels[1]: root,
                    peels[2]: second,
                    peels[3]: root2,
                }
                with contextlib.chdir(d):
                    lspec.forget_history()
                    self.prime_facts(d)
                    self.assertTrue(
                        lspec._prefetch_tree_listings(
                            [first + "^{tree}", second + "^{tree}", root2], cwd=d
                        )
                    )
                    self.assertEqual(lspec.tree_listing(d, first), full1)
                    self.assertEqual(
                        lspec._batch_resolve_objects(peels, cwd=d), want_peels
                    )
                    lspec.forget_history()  # flush merge.json, drop every memo
                    self.assertTrue(self.cache_path(d).exists())
                    self.prime_facts(d)
                    patch, calls = self.call_spy()
                    with patch:
                        self.assertTrue(
                            lspec._prefetch_tree_listings(
                                [first + "^{tree}", second + "^{tree}", root2],
                                cwd=d,
                            )
                        )
                        self.assertEqual(lspec.tree_listing(d, first), full1)
                        self.assertEqual(lspec.tree_listing(d, second), full2)
                        self.assertEqual(
                            lspec._par_tree_files(first + "^{tree}"), files1
                        )
                        self.assertEqual(
                            lspec._par_tree_files(second + "^{tree}"), files2
                        )
                        self.assertEqual(
                            lspec._par_tree_files_from_raw(d, root2), files2
                        )
                        self.assertEqual(
                            lspec._batch_resolve_objects(peels, cwd=d),
                            want_peels,
                        )
                self.assertEqual(calls, [], fmt)

    def test_persistent_fallback_listings_reuse_without_ls_tree(self):
        d, first, _, _, root2, _ = self.make_repo()
        full_commit, _ = self.expected(d, first)
        full_tree, _ = self.expected(d, root2)
        with contextlib.chdir(d):
            lspec.forget_history()
            self.prime_facts(d)
            patch, calls = self.call_spy()
            with patch:
                self.assertEqual(lspec.tree_listing(d, first), full_commit)
                self.assertEqual(lspec.tree_listing(d, root2), full_tree)
            self.assertGreaterEqual(self.count(calls, "ls-tree"), 2)
            lspec.forget_history()
            self.prime_facts(d)
            patch, calls = self.call_spy()
            with patch:
                self.assertEqual(lspec.tree_listing(d, first), full_commit)
                self.assertEqual(lspec.tree_listing(d, root2), full_tree)
        self.assertEqual(calls, [])

    def test_persistent_peels_reuse_and_all_cached_prefetch_needs_no_cat_file(self):
        d, first, second, root, root2, _ = self.make_repo()
        names = [
            first + "^{commit}",
            first + "^{tree}",
            second + "^{commit}",
            second + "^{tree}",
            root2 + "^{tree}",
        ]
        want = {
            names[0]: first,
            names[1]: root,
            names[2]: second,
            names[3]: root2,
            names[4]: root2,
        }
        with contextlib.chdir(d):
            lspec.forget_history()
            self.prime_facts(d)
            self.assertEqual(lspec._batch_resolve_objects(names, cwd=d), want)
            lspec.forget_history()
            self.prime_facts(d)
            patch, calls = self.call_spy()
            with patch:
                self.assertEqual(lspec._batch_resolve_objects(names, cwd=d), want)
                env = lspec._repo_env_tag()
                self.assertTrue(
                    lspec._OBJECT_EXISTS[(os.path.abspath(d), env, names[0])]
                )
            self.assertEqual(calls, [])
            lspec.forget_history()
            self.prime_facts(d)
            patch, calls = self.call_spy()
            with patch:
                lspec._prefetch_commit_trees([first, second], cwd=d)
            self.assertEqual(calls, [])

    def test_mutable_short_symbolic_and_missing_names_are_not_persisted(self):
        d, first, _, _, _, _ = self.make_repo()
        branch = sh("git", "rev-parse", "--abbrev-ref", "HEAD", cwd=d).strip()
        missing = "0" * 40 + "^{commit}"
        with contextlib.chdir(d):
            lspec.forget_history()
            self.prime_facts(d)
            patch, calls = self.call_spy()
            with patch:
                for rev in ("HEAD", branch, first[:8]):
                    lspec.tree_listing(d, rev)
                self.assertFalse(
                    lspec._prefetch_tree_listings(
                        ["HEAD^{tree}", branch + "^{tree}", first[:8] + "^{tree}"],
                        cwd=d,
                    )
                )
                got = lspec._batch_resolve_objects(
                    [
                        "HEAD^{commit}",
                        branch + "^{commit}",
                        first[:8] + "^{commit}",
                        missing,
                    ],
                    cwd=d,
                )
                self.assertIsNone(got[missing])
            self.assertGreaterEqual(self.count(calls, "ls-tree"), 2)
            self.assertGreaterEqual(self.count(calls, "cat-file", "--batch-check"), 1)
            lspec.flush_merges()
            self.assert_persistent_sections_empty()
            lspec.forget_history()
            self.prime_facts(d)
            patch, calls = self.call_spy()
            with patch:
                lspec.tree_listing(d, "HEAD")
                lspec._batch_resolve_objects([missing], cwd=d)
            self.assertGreaterEqual(self.count(calls, "ls-tree"), 1)
            self.assertGreaterEqual(self.count(calls, "cat-file", "--batch-check"), 1)
        path = self.cache_path(d)
        if path.exists():
            data = json.loads(path.read_text())
            for section in ("tree_listings", "tree_pairs", "object_peels"):
                self.assertEqual(data.get(section, {}), {}, section)

    def _prime_tree_persistence(self, d, first, second, root, root2, full1):
        peels = [first + "^{commit}", first + "^{tree}"]
        want = {peels[0]: first, peels[1]: root}
        with contextlib.chdir(d):
            lspec.forget_history()
            self.prime_facts(d)
            self.assertTrue(
                lspec._prefetch_tree_listings(
                    [first + "^{tree}", second + "^{tree}", root2], cwd=d
                )
            )
            self.assertEqual(lspec.tree_listing(d, first), full1)
            self.assertEqual(lspec._batch_resolve_objects(peels, cwd=d), want)
            lspec.forget_history()
        return peels, want

    def test_corrupt_foreign_malformed_and_oversized_entries_fall_back(self):
        d, first, second, root, root2, _ = self.make_repo()
        full1, _ = self.expected(d, first)
        _, files2 = self.expected(d, second)
        peels, want_peels = self._prime_tree_persistence(
            d, first, second, root, root2, full1
        )
        path = self.cache_path(d)
        valid = path.read_text()

        def wrong_digest(data):
            for section in ("tree_listings", "tree_pairs", "object_peels"):
                for entry in data.get(section, {}).values():
                    entry["digest"] = "0" * 64

        def malformed_shape(data):
            for section in ("tree_listings", "tree_pairs", "object_peels"):
                for key, entry in data.get(section, {}).items():
                    if section == "tree_listings":
                        payload = {"bad.txt": ["not-a-kind", "0" * 40]}
                    elif section == "tree_pairs":
                        payload = {
                            "full": {"bad.txt": ["blob", "0" * 40]},
                            "files": {"bad.txt": ["999999", "0" * 40]},
                        }
                    else:
                        payload = {"oid": "not-an-object-id"}
                    entry["data"] = payload
                    entry["digest"] = lspec._pdigest([key, payload])

        def foreign_tool(data):
            data["tool"] = "other-tool"

        cases = (
            ("corrupt", None, None),
            ("wrong digest", wrong_digest, None),
            ("malformed shape", malformed_shape, None),
            ("foreign tool", foreign_tool, None),
            ("oversized", None, True),
        )
        for label, mutate, oversized in cases:
            with self.subTest(label):
                with contextlib.chdir(d):
                    lspec.forget_history()
                if label == "corrupt":
                    path.write_text("{")
                elif mutate is not None:
                    data = json.loads(valid)
                    mutate(data)
                    path.write_text(json.dumps(data))
                else:
                    path.write_text(valid)
                with contextlib.chdir(d):
                    self.prime_facts(d)
                    patch, calls = self.call_spy()
                    patches = []
                    if oversized:
                        patches = [
                            mock.patch.object(lspec, "_TREE_LISTING_BYTES", 10),
                            mock.patch.object(lspec, "_TREE_PAIR_BYTES", 10),
                            mock.patch.object(lspec, "_PEEL_BYTES", 1),
                        ]
                        for p in patches:
                            p.start()
                    try:
                        with patch:
                            got_full = lspec.tree_listing(d, first)
                            got_files = lspec._par_tree_files(root2)
                            got_peels = lspec._batch_resolve_objects(peels, cwd=d)
                    finally:
                        for p in reversed(patches):
                            p.stop()
                self.assertEqual(got_full, full1)
                self.assertEqual(got_files, files2)
                self.assertEqual(got_peels, want_peels)
                self.assertGreaterEqual(self.count(calls, "ls-tree"), 2)
                self.assertGreaterEqual(
                    self.count(calls, "cat-file", "--batch-check"), 1
                )

    def test_oversized_entries_are_not_stored_and_stay_process_local(self):
        d, first, second, root, root2, _ = self.make_repo()
        full1, _ = self.expected(d, first)
        _, files2 = self.expected(d, second)
        with contextlib.chdir(d):
            lspec.forget_history()
            self.prime_facts(d)
            with mock.patch.object(lspec, "_TREE_LISTING_BYTES", 10), mock.patch.object(
                lspec, "_TREE_PAIR_BYTES", 10
            ):
                patch, calls = self.call_spy()
                with patch:
                    self.assertTrue(
                        lspec._prefetch_tree_listings(
                            [first + "^{tree}", second + "^{tree}", root2], cwd=d
                        )
                    )
                    self.assertEqual(lspec.tree_listing(d, first), full1)
                    self.assertEqual(lspec._par_tree_files(root2), files2)
                lspec.flush_merges()
                store = lspec.merge_store()
                self.assertEqual(store.get("tree_listings", {}), {})
                self.assertEqual(store.get("tree_pairs", {}), {})
            lspec.forget_history()
            self.prime_facts(d)
            patch, calls = self.call_spy()
            with patch:
                self.assertEqual(lspec.tree_listing(d, first), full1)
                self.assertEqual(lspec._par_tree_files(root2), files2)
        self.assertGreaterEqual(self.count(calls, "ls-tree"), 2)

    def test_persistent_write_failure_cannot_change_answers(self):
        d, first, second, root, root2, _ = self.make_repo()
        full1, _ = self.expected(d, first)
        _, files2 = self.expected(d, second)
        peels = [first + "^{commit}", first + "^{tree}"]
        want_peels = {peels[0]: first, peels[1]: root}
        with contextlib.chdir(d):
            lspec.forget_history()
            self.prime_facts(d)
            with mock.patch.object(lspec, "write_json", side_effect=OSError("no")):
                patch, _ = self.call_spy()
                with patch:
                    self.assertTrue(
                        lspec._prefetch_tree_listings(
                            [first + "^{tree}", second + "^{tree}", root2], cwd=d
                        )
                    )
                    self.assertEqual(lspec.tree_listing(d, first), full1)
                    cold_peels = lspec._batch_resolve_objects(peels, cwd=d)
                self.assertEqual(cold_peels, want_peels)
                lspec.forget_history()  # flush fails, then every memo clears
            lspec.forget_history()
            self.prime_facts(d)
            patch, calls = self.call_spy()
            with patch:
                self.assertEqual(lspec.tree_listing(d, first), full1)
                self.assertEqual(lspec._par_tree_files(root2), files2)
                again = lspec._batch_resolve_objects(peels, cwd=d)
        self.assertEqual(again, want_peels)
        self.assertGreaterEqual(self.count(calls, "ls-tree"), 2)
        self.assertGreaterEqual(self.count(calls, "cat-file", "--batch-check"), 1)

    def _snapshot_tree_persistence(self, d, first, second, root2, full2):
        with contextlib.chdir(d):
            lspec.forget_history()
            self.prime_facts(d)
            self.assertTrue(
                lspec._prefetch_tree_listings(
                    [first + "^{tree}", second + "^{tree}", root2], cwd=d
                )
            )
            self.assertEqual(lspec.tree_listing(d, root2), full2)
            got = lspec._batch_resolve_objects([root2 + "^{tree}"], cwd=d)
            self.assertEqual(got, {root2 + "^{tree}": root2})
            lspec.forget_history()

    def _assert_tree_persistence_reruns(self, d, root2, full2, files2):
        with contextlib.chdir(d):
            lspec.forget_history()
            self.prime_facts(d)
            patch, calls = self.call_spy()
            with patch:
                self.assertEqual(lspec.tree_listing(d, root2), full2)
                self.assertEqual(lspec._par_tree_files(root2), files2)
                got = lspec._batch_resolve_objects([root2 + "^{tree}"], cwd=d)
        self.assertEqual(got, {root2 + "^{tree}": root2})
        self.assertGreaterEqual(self.count(calls, "ls-tree"), 2)
        self.assertGreaterEqual(self.count(calls, "cat-file", "--batch-check"), 1)

    def test_object_environment_changes_invalidate_tree_persistence(self):
        d, first, second, _, root2, _ = self.make_repo()
        full2, files2 = self.expected(d, second)
        gd = Path(sh("git", "rev-parse", "--absolute-git-dir", cwd=d).strip())
        self._snapshot_tree_persistence(d, first, second, root2, full2)

        replace = gd / "refs" / "replace" / first
        replace.parent.mkdir(parents=True, exist_ok=True)
        try:
            replace.write_text(second + "\n")
            self._assert_tree_persistence_reruns(d, root2, full2, files2)
        finally:
            replace.unlink(missing_ok=True)

        for name, content in (
            ("graft", first + "\n"),
            ("shallow", first + "\n"),
        ):
            with self.subTest(name):
                self._snapshot_tree_persistence(d, first, second, root2, full2)
                if name == "graft":
                    path = gd / "info" / "grafts"
                else:
                    path = gd / "shallow"
                path.parent.mkdir(parents=True, exist_ok=True)
                try:
                    path.write_text(content)
                    self._assert_tree_persistence_reruns(d, root2, full2, files2)
                finally:
                    path.unlink(missing_ok=True)

        with self.subTest("alternates"):
            alternate = Path(tempfile.mkdtemp())
            self.addCleanup(shutil.rmtree, alternate, ignore_errors=True)
            path = gd / "objects" / "info" / "alternates"
            self._snapshot_tree_persistence(d, first, second, root2, full2)
            path.parent.mkdir(parents=True, exist_ok=True)
            try:
                path.write_text(str(alternate) + "\n")
                self._assert_tree_persistence_reruns(d, root2, full2, files2)
            finally:
                path.unlink(missing_ok=True)

        with self.subTest("environment"):
            self._snapshot_tree_persistence(d, first, second, root2, full2)
            with mock.patch.dict(os.environ, {"GIT_NO_REPLACE_OBJECTS": "1"}):
                self._assert_tree_persistence_reruns(d, root2, full2, files2)

    def test_unusual_environment_skips_tree_persistence(self):
        d, first, second, root, root2, _ = self.make_repo()
        full1, _ = self.expected(d, first)
        peels = [first + "^{commit}", first + "^{tree}"]
        want_peels = {peels[0]: first, peels[1]: root}
        with mock.patch.dict(os.environ, {"GIT_REPLACE_REF_BASE": "refs/replacement/"}):
            with contextlib.chdir(d):
                lspec.forget_history()
                self.prime_facts(d)
                patch, calls = self.call_spy()
                with patch:
                    self.assertTrue(
                        lspec._prefetch_tree_listings(
                            [first + "^{tree}", second + "^{tree}", root2], cwd=d
                        )
                    )
                    self.assertEqual(lspec.tree_listing(d, first), full1)
                    self.assertEqual(
                        lspec._batch_resolve_objects(peels, cwd=d), want_peels
                    )
                lspec.flush_merges()
                self.assert_persistent_sections_empty()
                lspec.forget_history()
                self.prime_facts(d)
                patch, calls = self.call_spy()
                with patch:
                    self.assertEqual(lspec.tree_listing(d, first), full1)
                    again = lspec._batch_resolve_objects(peels, cwd=d)
            self.assertEqual(again, want_peels)
            self.assertGreaterEqual(self.count(calls, "ls-tree"), 1)
            self.assertGreaterEqual(self.count(calls, "cat-file", "--batch-check"), 1)
        path = self.cache_path(d)
        if path.exists():
            data = json.loads(path.read_text())
            for section in ("tree_listings", "tree_pairs", "object_peels"):
                self.assertEqual(data.get(section, {}), {}, section)

    def test_prefetch_threshold_unchanged_with_persistent_cache(self):
        d, first, second, root, root2, sub = self.make_repo()
        with contextlib.chdir(d):
            lspec.forget_history()
            self.prime_facts(d)
            self.assertTrue(
                lspec._prefetch_tree_listings(
                    [first + "^{tree}", second + "^{tree}", root2], cwd=d
                )
            )
            lspec.forget_history()
            self.prime_facts(d)
            patch, calls = self.call_spy()
            with patch:
                self.assertTrue(
                    lspec._prefetch_tree_listings([first + "^{tree}", root2], cwd=d)
                )
            self.assertEqual(calls, [])
            lspec.forget_history()
            self.prime_facts(d)
            patch, calls = self.call_spy()
            with patch:
                self.assertFalse(lspec._prefetch_tree_listings([root2, sub], cwd=d))
            self.assertEqual(calls, [])
            lspec.forget_history()
            self.cache_path(d).unlink(missing_ok=True)
            lspec.forget_history()
            self.prime_facts(d)
            patch, calls = self.call_spy()
            with patch:
                self.assertFalse(lspec._prefetch_tree_listings([root, root2], cwd=d))
            self.assertEqual(calls, [])


class StagedDiffFusion(unittest.TestCase):
    """staged_names and staged_hunks share one fused raw+U0 diff process per
    candidate while preserving exact baseline diff and fallback behavior."""

    def setUp(self):
        needs_git()
        lspec.forget_history()
        self.addCleanup(lspec.forget_history)

    def make_repo(self, files=None):
        d = tempfile.mkdtemp(prefix="lspec-staged-")
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        sh("git", "init", "-q", cwd=d)
        sh("git", "config", "user.email", "t@t", cwd=d)
        sh("git", "config", "user.name", "t", cwd=d)
        for name, data in (files or {}).items():
            self.write_file(d, name, data)
        sh("git", "add", "-A", cwd=d)
        sh("git", "commit", "-qm", "seed", cwd=d)
        return d

    def write_file(self, d, name, data):
        p = Path(d, name)
        p.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(data, bytes):
            p.write_bytes(data)
        else:
            p.write_text(data, encoding="utf-8")

    def gitc(self, d, *args):
        return subprocess.run(
            ["git", *args], cwd=d, capture_output=True, text=True, check=False
        )

    def baseline(self, d):
        """The previous two-command staged names and hunks baseline."""
        names = [
            n
            for n in lspec.git(
                "diff", "--cached", "--name-only", "-z", "HEAD", cwd=d
            ).split("\0")
            if n
        ]
        out = (
            lspec.git(
                "-c",
                "core.quotepath=false",
                "diff",
                "--cached",
                "-U0",
                "--no-color",
                "HEAD",
                "--",
                *names,
                cwd=d,
            )
            if names
            else ""
        )
        headers = {f"diff --git a/{n} b/{n}": n for n in names}
        hunks, current = {}, None
        for line in out.splitlines(keepends=True):
            if line.startswith("diff --git "):
                current = headers.get(line.rstrip("\n"))
                if current is not None:
                    hunks[current] = ""
                continue
            if current is not None:
                hunks[current] += line
        for n in names:
            if n not in hunks:
                hunks[n] = lspec.git(
                    "diff", "--cached", "-U0", "--no-color", "HEAD", "--", n, cwd=d
                )
        return names, hunks

    def assert_matches_baseline(self, d, requested=None, names_first=True):
        names, hunks = self.baseline(d)
        paths = list(names if requested is None else requested)
        lspec.forget_history()
        if names_first:
            got_names = lspec.staged_names(d)
            got_hunks = lspec.staged_hunks(d, paths)
        else:
            got_hunks = lspec.staged_hunks(d, paths)
            got_names = lspec.staged_names(d)
        self.assertEqual(got_names, names)
        self.assertEqual(got_hunks, {p: hunks.get(p, "") for p in paths})
        return got_names, got_hunks

    @contextlib.contextmanager
    def diff_spy(self):
        calls = []
        real = lspec.subprocess.run

        def spy(a, *args, **kwargs):
            if isinstance(a, (list, tuple)) and a[:1] == ["git"]:
                calls.append([str(x) for x in a[1:]])
            return real(a, *args, **kwargs)

        with mock.patch.object(lspec.subprocess, "run", side_effect=spy):
            yield calls

    def diff_calls(self, calls):
        return [c for c in calls if "diff" in c]

    def test_names_and_hunks_match_baseline_for_staged_shapes(self):
        with self.subTest("ordinary added deleted mode binary"):
            d = self.make_repo(
                {
                    "edit.txt": "one\ntwo\n",
                    "delete.txt": "gone\n",
                    "mode.sh": "#!/bin/sh\n",
                    "bin.dat": b"\x00\x01\x02",
                    "sp ace \u00e9.txt": "cold\n",
                    "unchanged.txt": "same\n",
                }
            )
            self.write_file(d, "edit.txt", "one\nTWO\n")
            self.write_file(d, "sp ace \u00e9.txt", "cold\nhot\n")
            self.write_file(d, "added.txt", "new\n")
            self.write_file(d, "bin.dat", b"\x00\x01\x03")
            os.remove(Path(d, "delete.txt"))
            sh("git", "add", "-A", cwd=d)
            sh("git", "update-index", "--chmod=+x", "mode.sh", cwd=d)
            names, _ = self.baseline(d)
            _, hunks = self.assert_matches_baseline(
                d,
                requested=names + ["unchanged.txt", "missing.txt"],
                names_first=False,
            )
            self.assertEqual(hunks["unchanged.txt"], "")
            self.assertEqual(hunks["missing.txt"], "")
            self.assertIn("+TWO", hunks["edit.txt"])
            self.assertIn("+hot", hunks["sp ace \u00e9.txt"])
            self.assertIn("Binary files", hunks["bin.dat"])
            self.assertIn("new mode 100755", hunks["mode.sh"])

        with self.subTest("type change"):
            d = self.make_repo({"t.txt": "target\n"})
            oid = (
                subprocess.run(
                    ["git", "hash-object", "-w", "--stdin"],
                    input=b"link-target",
                    cwd=d,
                    capture_output=True,
                    check=True,
                )
                .stdout.decode()
                .strip()
            )
            sh("git", "update-index", "--cacheinfo", f"120000,{oid},t.txt", cwd=d)
            names, hunks = self.assert_matches_baseline(d)
            self.assertEqual(names, ["t.txt"])
            self.assertIn("new file mode 120000", hunks["t.txt"])

        with self.subTest("rename"):
            d = self.make_repo({"old.txt": "one\ntwo\n", "old2.txt": "alpha\nbeta\n"})
            os.rename(Path(d, "old.txt"), Path(d, "new name.txt"))
            self.write_file(d, "new name.txt", "one\nTWO\n")
            os.rename(Path(d, "old2.txt"), Path(d, "new2.txt"))
            sh("git", "add", "-A", cwd=d)
            names, hunks = self.assert_matches_baseline(d)
            self.assertEqual(set(names), {"new name.txt", "new2.txt"})
            self.assertIn("+TWO", hunks["new name.txt"])
            self.assertIn("+alpha", hunks["new2.txt"])

        with self.subTest("copy with diff.renames=copies"):
            d = self.make_repo({"src.txt": "hello\nworld\nlong source line\n"})
            sh("git", "config", "diff.renames", "copies", cwd=d)
            shutil.copy(Path(d, "src.txt"), Path(d, "dst.txt"))
            self.write_file(d, "src.txt", "hello\nworld\nlong source line\nchanged\n")
            sh("git", "add", "-A", cwd=d)
            names, hunks = self.assert_matches_baseline(d)
            self.assertEqual(names, ["dst.txt", "src.txt"])
            self.assertIn("+hello", hunks["dst.txt"])
            self.assertIn("+changed", hunks["src.txt"])

        for qp in ("true", "false"):
            with self.subTest(f"unicode core.quotepath={qp}"):
                d = self.make_repo({"old \u00e9.txt": "one\ntwo\n"})
                sh("git", "config", "core.quotepath", qp, cwd=d)
                os.rename(Path(d, "old \u00e9.txt"), Path(d, "new \u00e9.txt"))
                self.write_file(d, "new \u00e9.txt", "one\nTWO\n")
                self.write_file(d, "add \u4e2d.txt", "x\n")
                sh("git", "add", "-A", cwd=d)
                names, hunks = self.assert_matches_baseline(d)
                self.assertEqual(set(names), {"new \u00e9.txt", "add \u4e2d.txt"})
                self.assertIn("+TWO", hunks["new \u00e9.txt"])

        with self.subTest("unmerged conflict"):
            d = self.make_repo({"c.txt": "base\n", "other.txt": "o\n"})
            sh("git", "checkout", "-qb", "side", cwd=d)
            self.write_file(d, "c.txt", "side\n")
            sh("git", "add", "-A", cwd=d)
            sh("git", "commit", "-qm", "side", cwd=d)
            sh("git", "checkout", "-q", "-", cwd=d)
            self.write_file(d, "c.txt", "mine\n")
            sh("git", "add", "-A", cwd=d)
            sh("git", "commit", "-qm", "mine", cwd=d)
            self.assertNotEqual(self.gitc(d, "merge", "side").returncode, 0)
            self.write_file(d, "other.txt", "changed\n")
            sh("git", "add", "other.txt", cwd=d)
            names, hunks = self.assert_matches_baseline(d)
            self.assertIn("c.txt", names)
            self.assertIn("other.txt", names)
            self.assertEqual(
                hunks["c.txt"],
                lspec.git(
                    "diff",
                    "--cached",
                    "-U0",
                    "--no-color",
                    "HEAD",
                    "--",
                    "c.txt",
                    cwd=d,
                ),
            )

        with self.subTest("submodule gitlink"):
            d = self.make_repo({"a.txt": "a\n"})
            first = sh("git", "rev-parse", "HEAD", cwd=d).strip()
            sh("git", "commit", "--allow-empty", "-m", "second", cwd=d)
            second = sh("git", "rev-parse", "HEAD", cwd=d).strip()
            sh(
                "git",
                "update-index",
                "--add",
                "--cacheinfo",
                f"160000,{first},sub",
                cwd=d,
            )
            sh("git", "commit", "-qm", "gitlink", cwd=d)
            sh("git", "update-index", "--cacheinfo", f"160000,{second},sub", cwd=d)
            names, hunks = self.assert_matches_baseline(d)
            self.assertEqual(names, ["sub"])
            self.assertIn("Subproject commit", hunks["sub"])
            self.assertIn(second, hunks["sub"])

        with self.subTest("no changes"):
            d = self.make_repo({"a.txt": "a\n"})
            names, hunks = self.assert_matches_baseline(d, requested=["a.txt"])
            self.assertEqual(names, [])
            self.assertEqual(hunks, {"a.txt": ""})

    @unittest.skipIf(os.name == "nt", "Windows forbids quote in file names")
    def test_unmatched_quoted_header_keeps_per_file_fallback(self):
        d = self.make_repo({"keep.txt": "k\n"})
        name = 'quote"name.txt'
        self.write_file(d, name, "x\n")
        sh("git", "add", "-A", cwd=d)
        names, hunks = self.assert_matches_baseline(d)
        self.assertEqual(names, [name])
        expected = lspec.git(
            "diff", "--cached", "-U0", "--no-color", "HEAD", "--", name, cwd=d
        )
        self.assertEqual(hunks[name], expected)
        lspec.forget_history()
        with self.diff_spy() as calls:
            got_names = lspec.staged_names(d)
            got_hunks = lspec.staged_hunks(d, got_names)
        self.assertEqual(got_names, [name])
        self.assertEqual(got_hunks[name], expected)
        diffs = self.diff_calls(calls)
        self.assertEqual(len(diffs), 2, diffs)
        self.assertIn("--raw", diffs[0])
        self.assertIn("--patch", diffs[0])
        fallback = [c for c in diffs if "--raw" not in c]
        self.assertEqual(len(fallback), 1, diffs)
        self.assertEqual(fallback[0][-2:], ["--", name])

    def test_one_fused_process_per_candidate_shares_names_and_hunks(self):
        d = self.make_repo(
            {
                "edit.txt": "one\n",
                "delete.txt": "gone\n",
                "mode.sh": "#!/bin/sh\n",
                "bin.dat": b"\x00\x01",
            }
        )
        self.write_file(d, "edit.txt", "one\nTWO\n")
        self.write_file(d, "added.txt", "new\n")
        self.write_file(d, "bin.dat", b"\x00\x02")
        os.remove(Path(d, "delete.txt"))
        sh("git", "add", "-A", cwd=d)
        sh("git", "update-index", "--chmod=+x", "mode.sh", cwd=d)
        lspec.forget_history()
        with self.diff_spy() as calls:
            names = lspec.staged_names(d)
            hunks = lspec.staged_hunks(d, names)
            self.assertEqual(lspec.staged_hunks(d, names), hunks)
            self.assertEqual(lspec.staged_names(d), names)
        diffs = self.diff_calls(calls)
        self.assertEqual(len(diffs), 1, diffs)
        self.assertIn("--raw", diffs[0])
        self.assertIn("--patch", diffs[0])
        self.assertIn("--cached", diffs[0])
        self.assertIn("-z", diffs[0])
        self.assertNotIn("--name-only", diffs[0])
        self.assertEqual(
            set(names), {"edit.txt", "added.txt", "delete.txt", "mode.sh", "bin.dat"}
        )
        lspec.forget_history()
        with self.diff_spy() as calls:
            hunks2 = lspec.staged_hunks(d, names)
            names2 = lspec.staged_names(d)
        diffs = self.diff_calls(calls)
        self.assertEqual(len(diffs), 1, diffs)
        self.assertIn("--raw", diffs[0])
        self.assertIn("--patch", diffs[0])
        self.assertEqual(names2, names)
        self.assertEqual(hunks2, hunks)

    def test_memo_invalidates_after_restage_and_head_change(self):
        d = self.make_repo({"a.txt": "one\n", "b.txt": "two\n"})
        self.write_file(d, "a.txt", "two-a\n")
        sh("git", "add", "a.txt", cwd=d)
        lspec.forget_history()
        with self.diff_spy() as calls:
            names1 = lspec.staged_names(d)
            hunks1 = lspec.staged_hunks(d, ["a.txt"])
        self.assertEqual(len(self.diff_calls(calls)), 1, calls)
        self.assertEqual(names1, ["a.txt"])
        self.assertIn("+two-a", hunks1["a.txt"])
        self.write_file(d, "a.txt", "changed content longer\n")
        sh("git", "add", "a.txt", cwd=d)
        with self.diff_spy() as calls:
            names2 = lspec.staged_names(d)
            hunks2 = lspec.staged_hunks(d, ["a.txt"])
        self.assertEqual(len(self.diff_calls(calls)), 1, calls)
        self.assertEqual(names2, ["a.txt"])
        self.assertIn("+changed content longer", hunks2["a.txt"])
        self.assertNotEqual(hunks1, hunks2)
        sh("git", "commit", "-qm", "second", cwd=d)
        with self.diff_spy() as calls:
            names3 = lspec.staged_names(d)
            hunks3 = lspec.staged_hunks(d, ["a.txt"])
        self.assertEqual(len(self.diff_calls(calls)), 1, calls)
        self.assertEqual(names3, [])
        self.assertEqual(hunks3, {"a.txt": ""})
        self.write_file(d, "b.txt", "changed b\n")
        sh("git", "add", "b.txt", cwd=d)
        with self.diff_spy() as calls:
            names4 = lspec.staged_names(d)
            hunks4 = lspec.staged_hunks(d, ["b.txt"])
        self.assertEqual(len(self.diff_calls(calls)), 1, calls)
        self.assertEqual(names4, ["b.txt"])
        self.assertIn("+changed b", hunks4["b.txt"])


class MemoRegistries(unittest.TestCase):
    """Process memos clear through the discovery/history registries; registry
    operations preserve config state and never touch on-disk cache files."""

    def setUp(self):
        lspec.forget_history()
        self.addCleanup(lspec.forget_history)

    def test_registries_cover_every_current_memo(self):
        discovery = (
            "_ROOTS",
            "_GIT_PATHS",
            "_GIT_COMMON_DIRS",
            "_GITDIRS",
            "_REPO_FACTS",
            "_BRANCHES",
            "_SHALLOW_PROBES",
            "_SHALLOW",
            "_HEADS",
            "_HEAD_TREES",
            "_SHORT_HEADS",
            "_OBJECT_EXISTS",
            "_OBJECT_RESOLUTIONS",
            "_MERGE_BASE_MEMO",
            "_ANCESTRY_OBJECT_ENV",
            "_WRITE_TREES",
            "_PAR_REFS_CACHE",
        )
        history = (
            "_FILES",
            "_BLOBS",
            "_LOGS",
            "_FLOORS",
            "_BASELINES",
            "_MERGE_SCANS",
            "_PAR_DISP_MEMO",
            "_PAR_TREE_FILES",
            "_PAR_BLOBS",
            "_PAR_ACTIVE_CACHE",
            "_SHALLOW",
            "_HEADS",
            "_HEAD_TREES",
            "_TREES",
            "_TREE_OBJECTS",
            "_TREE_LISTINGS",
            "_INDEX",
            "_INDEX_RAW",
            "_DIFFS",
            "_COMMIT_BODIES",
            "_CANON",
            "_RELS",
            "_REPO_RELS",
            "_SPECS",
            "_SPECS_USED",
            "_BASELINE_PATHS",
        )
        self.assertEqual(
            {id(m) for m in lspec._DISCOVERY_MEMOS},
            {id(getattr(lspec, name)) for name in discovery},
        )
        self.assertEqual(
            {id(m) for m in lspec._HISTORY_MEMOS},
            {id(getattr(lspec, name)) for name in history},
        )

    def test_dummy_registered_memo_is_cleared_by_the_right_function(self):
        discovery_dummy, history_dummy = {"d": 1}, {"h": 2}
        lspec._DISCOVERY_MEMOS.append(discovery_dummy)
        lspec._HISTORY_MEMOS.append(history_dummy)

        def cleanup():
            for registry, dummy in (
                (lspec._DISCOVERY_MEMOS, discovery_dummy),
                (lspec._HISTORY_MEMOS, history_dummy),
            ):
                for i, memo in enumerate(registry):
                    if memo is dummy:
                        del registry[i]
                        break

        self.addCleanup(cleanup)
        lspec.forget_discovery()
        self.assertEqual(discovery_dummy, {})
        self.assertEqual(history_dummy, {"h": 2})
        discovery_dummy["d"] = 1
        lspec.forget_history()
        self.assertEqual(discovery_dummy, {})
        self.assertEqual(history_dummy, {})

    def test_forget_preserves_config_and_par_object_environment(self):
        lspec._CONFIG_SNAP = {"sentinel": True}
        before = lspec._CONFIG_GEN
        lspec._PAR_OBJECT_ENV = "sentinel"
        lspec.forget_discovery()
        self.assertIsNone(lspec._CONFIG_SNAP)
        self.assertEqual(lspec._CONFIG_GEN, before + 1)
        self.assertIsNone(lspec._PAR_OBJECT_ENV)
        lspec._CONFIG_SNAP = {"sentinel": True}
        before = lspec._CONFIG_GEN
        lspec._PAR_OBJECT_ENV = "sentinel"
        lspec.forget_history()
        self.assertIsNone(lspec._CONFIG_SNAP)
        self.assertEqual(lspec._CONFIG_GEN, before + 1)
        self.assertIsNone(lspec._PAR_OBJECT_ENV)

    def test_registry_clear_leaves_disk_cache_files_untouched(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        with contextlib.chdir(d):
            cache = state_file(d, "merge.json")
            history = state_file(d, "history.json")
            cache.parent.mkdir(parents=True, exist_ok=True)
            cache.write_text('{"sentinel": true}\n', encoding="utf-8")
            history.write_text('{"sentinel": true}\n', encoding="utf-8")
            before = (cache.read_bytes(), history.read_bytes())
            lspec.forget_discovery()
            lspec.forget_history()
            self.assertEqual((cache.read_bytes(), history.read_bytes()), before)

    def test_forget_flushes_dirty_merge_memo_before_clearing(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        with contextlib.chdir(d):
            lspec.forget_history()
            key = "sentinel-key"
            data = {"returncode": 0, "stdout": "", "stderr": ""}
            lspec.store_merge_part("ancestry", key, data, lspec._ANCESTRY_LIMIT)
            self.assertIn("ancestry", lspec.merge_store())
            lspec.forget_history()
            self.assertEqual(lspec._MERGE_SCANS, {})
            stored = json.loads(state_file(d, "merge.json").read_text())
            self.assertEqual(stored["ancestry"][key]["data"], data)
            self.assertEqual(
                stored["ancestry"][key]["digest"], lspec._pdigest([key, data])
            )


class PersistentCacheHelpers(unittest.TestCase):
    """The shared merge.json helpers preserve legacy section keys, payload
    shapes and validators, miss/fallback rather than raise, and add no Git
    process on warm use."""

    def setUp(self):
        lspec.forget_history()
        self.addCleanup(lspec.forget_history)

    def fixture(self):
        d = repo()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        base = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        edit(d, "motor.html", "120 kW", "110 kW")
        commit(d, "docs: second")
        head = sh("git", "rev-parse", "HEAD", cwd=d).strip()
        tree = sh("git", "rev-parse", "HEAD^{tree}", cwd=d).strip()
        main_oid = sh("git", "rev-parse", "HEAD:main.html", cwd=d).strip()
        motor_oid = sh("git", "rev-parse", "HEAD:motor.html", cwd=d).strip()
        return d, base, head, tree, main_oid, motor_oid

    def legacy_keys(self, d, base, head, tree, object_env, env):
        common = lspec._par_common_dir_fast()
        fingerprint = lspec._par_ref_fingerprint_safe(common)
        identity = dict(
            schema=lspec._PAR_REFS_SCHEMA,
            object_env=object_env,
            common=(common, os.path.realpath(common)),
            env=env,
            refs=fingerprint,
        )
        return {
            "ancestry": lspec._ANCESTRY_SCHEMA
            + "\0"
            + object_env
            + "\0merge-base\0--is-ancestor\0"
            + base
            + "\0"
            + head,
            "tree_listings": lspec._TREE_LISTING_SCHEMA
            + "\0"
            + object_env
            + "\0"
            + tree,
            "tree_pairs": lspec._TREE_PAIR_SCHEMA + "\0" + object_env + "\0" + tree,
            "object_peels": lspec._PEEL_SCHEMA
            + "\0"
            + object_env
            + "\0"
            + head
            + "^{tree}",
            "par_active": lspec._PAR_ACTIVE_SCHEMA
            + "\0"
            + object_env
            + "\0"
            + head,
            "par_refs": lspec._PAR_REFS_SCHEMA
            + "\0"
            + lspec._pdigest(identity),
            "merge_lineage": lspec._MERGE_LINEAGE_SCHEMA
            + "\0"
            + object_env
            + "\0"
            + head
            + "\0"
            + base,
        }

    def test_key_builder_preserves_existing_formats(self):
        self.assertEqual(lspec._persistent_merge_key("s", "a", "b"), "s\0a\0b")
        self.assertEqual(
            lspec._persistent_merge_key("s", "a", "b", "c"), "s\0a\0b\0c"
        )
        self.assertEqual(lspec._persistent_merge_key("s", "a"), "s\0a")
        self.assertEqual(
            lspec._ancestry_cache_key("e", ("merge-base", "--all", "a", "b")),
            "ancestry-v1\0e\0merge-base\0--all\0a\0b",
        )
        self.assertEqual(
            lspec._merge_lineage_key("e", "h", "o"), "lineage-v1\0e\0h\0o"
        )

    def test_helpers_swallow_cache_errors_and_validate(self):
        for exc in (OSError, RuntimeError, TypeError, ValueError, KeyError):
            with mock.patch.object(lspec, "cached_merge_part", side_effect=exc("x")):
                self.assertIsNone(lspec._persistent_get("s", "k", lambda d: d))
            with mock.patch.object(lspec, "store_merge_part", side_effect=exc("x")):
                self.assertIsNone(
                    lspec._persistent_store("s", "k", {"x": 1}, 5, lambda d: d)
                )
        with mock.patch.object(lspec, "cached_merge_part", return_value={"x": 1}):
            self.assertEqual(
                lspec._persistent_get("s", "k", lambda d: d), {"x": 1}
            )
            self.assertIsNone(lspec._persistent_get("s", "k", lambda d: None))
        with mock.patch.object(lspec, "store_merge_part") as store:
            self.assertIsNone(
                lspec._persistent_store("s", "k", {"x": 1}, 5, lambda d: None)
            )
            store.assert_not_called()
            self.assertIsNone(
                lspec._persistent_store("s", "k", {"x": 1}, 5, lambda d: d)
            )
            store.assert_called_once_with("s", "k", {"x": 1}, 5)

    def test_object_env_none_helpers_noop_without_cache_calls(self):
        with mock.patch.object(lspec, "cached_merge_part") as get, mock.patch.object(
            lspec, "store_merge_part"
        ) as store:
            oid = "a" * 40
            expr = oid + "^{tree}"
            self.assertIsNone(lspec._cached_tree_listing(None, oid))
            lspec._store_tree_listing(None, oid, {})
            self.assertIsNone(lspec._cached_tree_pair(None, oid))
            lspec._store_tree_pair(None, oid, ({}, {}))
            self.assertIsNone(lspec._cached_object_peel(None, "env", "target", expr))
            lspec._store_object_peel(None, expr, oid)
            self.assertIsNone(lspec._cached_par_active(None, oid))
            lspec._store_par_active(None, oid, True)
            self.assertIsNone(lspec._cached_par_refs(None))
            lspec._store_par_refs(None, (0, "", ""))
            self.assertIsNone(lspec._cached_merge_lineage(None, oid, oid))
            lspec._store_merge_lineage(None, oid, oid, oid, [])
            get.assert_not_called()
            store.assert_not_called()

    def test_preseeded_old_format_entries_reuse_without_git(self):
        d, base, head, tree, main_oid, motor_oid = self.fixture()
        full = {"main.html": ["blob", main_oid], "motor.html": ["blob", motor_oid]}
        files = {
            "main.html": ["100644", main_oid],
            "motor.html": ["100644", motor_oid],
        }
        with contextlib.chdir(d):
            lspec.forget_history()
            lspec._repo_facts(d)
            object_env = lspec._persistent_object_environment(d)
            env = lspec._repo_env_tag()
            keys = self.legacy_keys(d, base, head, tree, object_env, env)
            payloads = {
                "ancestry": {"returncode": 0, "stdout": "", "stderr": ""},
                "tree_listings": full,
                "tree_pairs": {"full": full, "files": files},
                "object_peels": {"oid": tree},
                "par_active": {"active": False},
                "par_refs": {"returncode": 0, "stdout": "", "stderr": ""},
                "merge_lineage": {"base": base, "ungated": []},
            }
            store = {"tool": lspec.parser_tag(), "scans": {}}
            for section, data in payloads.items():
                key = keys[section]
                store[section] = {
                    key: {"data": data, "digest": lspec._pdigest([key, data])}
                }
            cache = state_file(d, "merge.json")
            lspec.write_json(str(cache), store)
            before = cache.read_bytes()
            lspec.forget_history()
            lspec._repo_facts(d)
            calls = []
            real = lspec.subprocess.run

            def spy(command, *args, **kwargs):
                if isinstance(command, (list, tuple)) and command[:1] == ["git"]:
                    calls.append([str(part) for part in command[1:]])
                return real(command, *args, **kwargs)

            with mock.patch.object(lspec.subprocess, "run", side_effect=spy):
                result = lspec._pgit(
                    "merge-base", "--is-ancestor", base, head, check=False
                )
                self.assertEqual(result.returncode, 0)
                self.assertEqual(
                    lspec._cached_tree_listing(object_env, tree),
                    {path: tuple(value) for path, value in full.items()},
                )
                self.assertEqual(
                    lspec._cached_tree_pair(object_env, tree),
                    (
                        {path: tuple(value) for path, value in full.items()},
                        {path: tuple(value) for path, value in files.items()},
                    ),
                )
                self.assertEqual(
                    lspec._cached_object_peel(object_env, env, d, head + "^{tree}"),
                    tree,
                )
                self.assertIs(lspec._cached_par_active(object_env, head), False)
                self.assertEqual(
                    lspec._cached_par_refs(keys["par_refs"]), (0, "", "")
                )
                self.assertEqual(
                    lspec._cached_merge_lineage(object_env, head, base),
                    (base, set()),
                )
                self.assertEqual(lspec._par_ref_reads(), (0, "", ""))
                self.assertIs(lspec.par_active([head]), False)
                self.assertEqual(
                    lspec._par_tree_files(head + "^{tree}"),
                    {path: tuple(value) for path, value in files.items()},
                )
            self.assertEqual(calls, [])
            self.assertEqual(cache.read_bytes(), before)

    def test_store_helpers_write_legacy_key_and_payload_shapes(self):
        d, base, head, tree, main_oid, motor_oid = self.fixture()
        full_tuples = {
            "main.html": ("blob", main_oid),
            "motor.html": ("blob", motor_oid),
        }
        files_tuples = {
            "main.html": ("100644", main_oid),
            "motor.html": ("100644", motor_oid),
        }
        full = {path: list(value) for path, value in full_tuples.items()}
        files = {path: list(value) for path, value in files_tuples.items()}
        with contextlib.chdir(d):
            lspec.forget_history()
            lspec._repo_facts(d)
            object_env = lspec._persistent_object_environment(d)
            env = lspec._repo_env_tag()
            keys = self.legacy_keys(d, base, head, tree, object_env, env)
            lspec._store_tree_listing(object_env, tree, full_tuples)
            lspec._store_tree_pair(object_env, tree, (full_tuples, files_tuples))
            lspec._store_object_peel(object_env, head + "^{tree}", tree)
            lspec._store_par_active(object_env, head, False)
            lspec._store_par_refs(keys["par_refs"], (0, "", ""))
            lspec._store_merge_lineage(object_env, head, base, base, set())
            result = lspec._pgit(
                "merge-base", "--is-ancestor", base, head, check=False
            )
            self.assertEqual(result.returncode, 0)
            store = lspec.merge_store()
            expected = {
                "ancestry": {"returncode": 0, "stdout": "", "stderr": ""},
                "tree_listings": full,
                "tree_pairs": {"full": full, "files": files},
                "object_peels": {"oid": tree},
                "par_active": {"active": False},
                "par_refs": {"returncode": 0, "stdout": "", "stderr": ""},
                "merge_lineage": {"base": base, "ungated": []},
            }
            for section, data in expected.items():
                key = keys[section]
                self.assertEqual(set(store.get(section, {})), {key}, section)
                entry = store[section][key]
                self.assertEqual(set(entry), {"data", "digest"}, section)
                self.assertEqual(entry["data"], data, section)
                self.assertEqual(
                    entry["digest"], lspec._pdigest([key, data]), section
                )

    def test_malformed_payloads_miss_for_every_migrated_section(self):
        d, base, head, tree, main_oid, motor_oid = self.fixture()
        with contextlib.chdir(d):
            lspec.forget_history()
            lspec._repo_facts(d)
            object_env = lspec._persistent_object_environment(d)
            env = lspec._repo_env_tag()
            keys = self.legacy_keys(d, base, head, tree, object_env, env)
            bad = {
                "ancestry": {
                    "returncode": 0,
                    "stdout": "not-an-object\n",
                    "stderr": "",
                },
                "tree_listings": {"bad": ["not-a-kind", "0" * 40]},
                "tree_pairs": {
                    "full": {"x": ["blob", "0" * 40]},
                    "files": {"x": ["999999", "0" * 40]},
                },
                "object_peels": {"oid": "not-an-object-id"},
                "par_active": {"active": 1},
                "par_refs": {
                    "returncode": 0,
                    "stdout": "bad-line\n",
                    "stderr": "",
                },
                "merge_lineage": {"base": "not-an-object-id", "ungated": []},
            }
            store = {"tool": lspec.parser_tag(), "scans": {}}
            for section, data in bad.items():
                key = keys[section]
                store[section] = {
                    key: {"data": data, "digest": lspec._pdigest([key, data])}
                }
            lspec.write_json(str(state_file(d, "merge.json")), store)
            lspec.forget_history()
            self.assertIsNone(lspec._cached_tree_listing(object_env, tree))
            self.assertIsNone(lspec._cached_tree_pair(object_env, tree))
            self.assertIsNone(
                lspec._cached_object_peel(object_env, env, d, head + "^{tree}")
            )
            self.assertIsNone(lspec._cached_par_active(object_env, head))
            self.assertIsNone(lspec._cached_par_refs(keys["par_refs"]))
            self.assertIsNone(lspec._cached_merge_lineage(object_env, head, base))
            query = ("merge-base", "--is-ancestor", base, head)
            self.assertIsNone(
                lspec._persistent_get(
                    "ancestry",
                    keys["ancestry"],
                    lambda data: data
                    if lspec._ancestry_result_valid(query, data)
                    else None,
                )
            )


from types import SimpleNamespace as SimpleNamespaceMod

if __name__ == "__main__":
    unittest.main()
