#!/usr/bin/env python3
# MIT License
#
# Copyright (c) 2026 Clayton Ford
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
"""lspec — maintenance automation for a Living Specification. Stdlib only.

The active spec carries the session's operating rules. live-spec.html defines
the methodology and seed; README.md documents installation and tool workflows.
Use `lspec --help` and `lspec COMMAND --help` for commands and options.

Exit status: 0 = pass, 1 = failed check or open checklist, 2 = unreadable
input, unavailable required evidence, bad target, or refused operation.
Reporting review debt does not itself fail start, finish, impact, or
neighbors. Mechanical checks cannot establish semantic correctness or review
adequacy; reconcile records that an answer was given, not that it was right.

One file by design: the hooks run the staged copy and instances carry their
own. Inside, the sections are layers — parsing (Spec), git history (trees,
review events, baselines), collection (the split-row graph), checks
(structure), obligations (review debt), the commit gate (reconcile: one
function per question), the cli surface, the verbs and main — and no
function runs past a hundred lines, so a gate's stage can be tested alone.

Implementation details beyond the seed's operating rules:

* Review baselines belong to typed edges: dependent id plus target address.
  Unrelated occurrences of an href do not reset introduction; upgrading a
  plain link to depends-on introduces the edge at that commit. Comparison
  uses normalized target text in committed trees: block and cell boundaries
  separate words, inline tags join them. A review event is a `review:`
  subject naming the claim or a `Reconciled: reviewed PATH#ID` trailer, which
  the gate writes when a dependent's neighbor item is answered `holds` at the
  commit changing its target. A cross-scope dependent outside the session's
  live announced scope or claimed repair answers `deferred --reason`, recorded
  as `Reconciled: neighbor PATH#ID deferred — REASON` and never as a review.

* The lineage floor is the newest commit whose subject types seed: and
  touches the dependent file. Edges present at that floor start there.
  Body lines and maintenance commit types do not establish seed boundaries.

* A target renamed under identical text (the address changed, the edge
  repaired in the same commit) is not traced: the edge's baseline becomes
  UNKNOWN until a review: commit names the claim, as `mv` says. Unavailable
  trees and unestablished shallow-history baselines yield UNKNOWN rather
  than clearance.

* data-specimen pre blocks are decoded once and checked independently as
  single-file specimens. Local links must use #fragment, even with
  rel="external"; remote URLs are allowed. Ordinary pre blocks are examples.
  data-literal declares literal readiness-marker mentions; ordinary quoting
  does not exempt them. --template skips the unresolved-marker gate.

* State lives in Git metadata (per worktree) under lspec/: request.json
  (MAIN and the request's start commit), reconcile.json (subject, body and
  answers keyed by item and evidence), receipt.json, a random secret drawn
  per request (rotated whenever a request opens or closes, so no token or
  read probe is the same in two requests: diag-requeststate), and
  handoff.json (the head and session floor `finish` closed at, read only by
  `start --resume`, which carries the floor forward so a follow-up cannot
  confirm its own sealed correction), and
  history.json (review baselines memoized under the HEAD and tool they were
  derived from; stale under any other, deletable at any time), merge.json
  (merge events, histories and candidate scans cached separately under the
  tool and their Git inputs; deletable) and specs.marshal (parsed files by blob, under
  the parser that wrote them; deletable).
  A receipt names the request that earned it (its opened_at); once a
  different request is open the hooks refuse it, so a session never commits
  on another session's answers.
  `start --adopt --reason TEXT` takes over an open request: start commit,
  candidate and subject kept; ticks, probes, receipt and secret dropped;
  adopted_from, adopt_reason and adopted_head recorded; the receipt of the
  first commit after adoption carries `Reconciled: adopted request SHA`.
  Tokens are an HMAC of item and evidence under that secret; a shell can
  forge one, which is deliberate circumvention, like bypassing hooks.

* A sealed change is a decision change (a dl- row added, or its cells
  changed, in the same commit) or a correction with a stated reason, carried
  in a Reconciled: trailer: `correction NAME per ROW` names the existing
  decision row the text restores; `correction NAME (awaiting confirmation)`
  is pending until a later request's commit carries `confirmed NAME`, a
  `decision NAME by ROW`, or a correction per a row. Trailers of the old form
  (`correction NAME — reason`) predate the rule and are neither. data-changes
  attributes from older instances are reported as retired and otherwise
  ignored.

* Count checks recognize digits and number words, but matching cardinality
  cannot establish item identity or completeness. Change reports also detect
  reference source-id changes against their comparison basis.
"""

import argparse
import atexit
import base64
import binascii
import contextlib
import hashlib
import hmac
import html
import io
import json
import locale
import marshal
import os
import posixpath
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unicodedata
import uuid
import zipfile
from bisect import bisect_left
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from types import SimpleNamespace

CELL_WORD_CAP = 40
WORDS_MARK = 8000  # start names main past this size; advisory, never a check
WATCH_PREFIX = "watch-"  # a watch entry is a table row whose id starts with this
# Word numerals resolve through ninety-nine and round hundreds (spaced or
# hyphenated composites): units to twenty, tens, tens-units, "hundred".
NUM = (
    "zero one two three four five six seven eight nine ten eleven twelve "
    "thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty"
).split()
TENS = "thirty forty fifty sixty seventy eighty ninety".split()
WORD2NUM = {w: i for i, w in enumerate(NUM)}
WORD2NUM.update({f"twenty-{NUM[i]}": 20 + i for i in range(1, 10)})
WORD2NUM.update({t: 30 + 10 * i for i, t in enumerate(TENS)})
WORD2NUM.update(
    {f"{t}-{NUM[u]}": 30 + 10 * i + u for i, t in enumerate(TENS) for u in range(1, 10)}
)
WORD2NUM.update({"hundred": 100})
TENS_WORDS = {"twenty", *TENS}
VOID = {"br", "hr", "meta", "link", "img", "input", "col", "wbr", "source"}
# The typed relations: depends-on (the claim owes review when its target
# changes) and resolves (an answer to an imported slot, reviewed the same way;
# portability.html dl-slots). Everything else a link carries is navigation.
DEP_RELS = ("depends-on", "resolves")


def is_dep(link):
    return link["rel"] in DEP_RELS


# =============================================================== parsing


class Spec(HTMLParser):
    """One HTML file: ids, element spans, links with their nearest id'd
    ancestor, and decision-log rows. <pre> is skipped (the seed skeleton)."""

    def __init__(self, path, text=None):
        super().__init__(convert_charrefs=False)
        self.path = path
        if text is None:
            with open(path, encoding="utf-8") as fh:
                text = fh.read()
        self.raw = text
        self.body = re.sub(r"<pre[^>]*>.*?</pre>", "", self.raw, flags=re.S)
        self.ids, self.links, self.elems, self.tags = [], [], {}, {}
        self.count_decls = []  # (data-count value, start offset, tag)
        self.bad_deps = []  # (start offset, tag): rel="depends-on" off <a href>
        self.sealed = []  # ids of elements carrying data-sealed
        self.bad_sealed = []  # start offsets: data-sealed on an element with no id
        self.watches = []  # (id or None, data-watch-until value, tag)
        self.retired_changes = 0  # data-changes attributes (retired ledger)
        self.embeds = []  # <img>: {"src", "alt", "src" parent id, "off"}
        self._stack, self._pre = [], 0
        self._spans = {}  # start offset -> end offset, every element
        self._lines = [0]
        for i, ch in enumerate(self.raw):
            if ch == "\n":
                self._lines.append(i + 1)
        self.feed(self.raw)
        self.close()

    def _off(self):
        line, col = self.getpos()
        return self._lines[line - 1] + col

    def handle_starttag(self, tag, attrs):
        if tag == "pre":
            self._pre += 1
        if self._pre:
            return
        a = dict(attrs)
        if a.get("rel") in DEP_RELS and (tag != "a" or not a.get("href")):
            self.bad_deps.append((self._off(), tag))
        eid = a.get("id")
        if eid:
            self.ids.append(eid)
            self.tags[eid] = tag
        if a.get("data-count"):
            self.count_decls.append((a["data-count"], self._off(), tag))
        if "data-sealed" in a:
            if eid:
                self.sealed.append(eid)
            else:
                self.bad_sealed.append(self._off())
        if "data-watch-until" in a:
            self.watches.append((eid, a["data-watch-until"] or "", tag))
        if "data-changes" in a:
            self.retired_changes += 1
        parent = self._stack[-1][1] if self._stack else None
        if tag in VOID:
            if eid and eid not in self.elems:
                start = self._off()
                self.elems[eid] = (start, self.raw.find(">", start) + 1)
            if tag == "img":
                self.embeds.append(
                    {
                        "src": a.get("src") or "",
                        "alt": a.get("alt") or "",
                        "parent": eid or parent,
                        "off": self._off(),
                    }
                )
            return
        self._stack.append((tag, eid or parent, eid, self._off()))
        if tag == "a" and a.get("href"):
            self.links.append(
                {
                    "href": a["href"],
                    "rel": a.get("rel"),
                    "src": parent,
                    "off": self._off(),
                }
            )

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in VOID and not self._pre:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        if tag == "pre":
            self._pre -= 1
            return
        if self._pre or tag in VOID:
            return
        for i in range(len(self._stack) - 1, -1, -1):
            if self._stack[i][0] == tag:
                for _, _, eid, start in self._stack[i:]:
                    end = self.raw.find(">", self._off()) + 1
                    if eid and eid not in self.elems:
                        self.elems[eid] = (start, end)
                    self._spans[start] = end
                del self._stack[i:]
                break

    # ---- cached form
    FIELDS = (
        "raw",
        "body",
        "ids",
        "links",
        "elems",
        "tags",
        "count_decls",
        "bad_deps",
        "sealed",
        "bad_sealed",
        "watches",
        "retired_changes",
        "embeds",
        "_spans",
        "_lines",
    )

    def fields(self):
        """Everything a parse produced, as plain data (marshal-safe)."""
        return {f: getattr(self, f) for f in self.FIELDS}

    @classmethod
    def from_fields(cls, path, fields):
        """A Spec with PATH and a prior parse's FIELDS: no parsing, and the
        parser's own transient state is not restored (nothing reads it)."""
        spec = cls.__new__(cls)
        spec.path = path
        spec._stack, spec._pre = [], 0
        for f in cls.FIELDS:
            setattr(spec, f, fields[f])
        return spec

    # ---- element access
    def element(self, eid):
        s, e = self.elems[eid]
        return self.raw[s:e]

    def text(self, eid):
        return claim_text(self.element(eid)) if eid in self.elems else None

    def links_in(self, eid):
        # Parser order is source order. Locate the span without scanning the
        # entire file for every claim in a merge snapshot.
        s, e = self.elems[eid]
        if not hasattr(self, "_link_offsets"):
            self._link_offsets = [link["off"] for link in self.links]
        offsets = self._link_offsets
        return self.links[bisect_left(offsets, s) : bisect_left(offsets, e)]

    def own_links(self, eid):
        """Links attributed to EID by the parser, in source order."""
        if not hasattr(self, "_own_links"):
            self._own_links = {}
            for link in self.links:
                self._own_links.setdefault(link["src"], []).append(link)
        return self._own_links.get(eid, ())

    def struct(self, eid, own=False):
        """The claim's cited structure in document order: every link's
        destination and rel, every image's src and alt. Position is kept, so
        two links swapping destinations under identical labels still differ.
        own=True keeps only what this id'd element carries itself."""
        s, e = self.elems[eid]
        toks = [
            (
                l["off"],
                "a:"
                + self.dest(l["href"])
                + (" rel=" + l["rel"] if l["rel"] else "")
                + " "
                + repr(self.label(l)),
            )
            for l in (self.own_links(eid) if own else self.links_in(eid))
        ]
        toks += [
            (
                m["off"],
                "img:" + m["src"].strip() + (" alt=" + m["alt"] if m["alt"] else ""),
            )
            for m in self.embeds
            if (m["parent"] == eid if own else s <= m["off"] < e)
        ]
        return tuple(t for _, t in sorted(toks))

    def label(self, link):
        """The words a link anchors: part of what the citation claims."""
        end = self._spans.get(link["off"])
        return claim_text(self.raw[link["off"] : end]) if end else ""

    def dest(self, href):
        """Where HREF points, independent of how it is spelled: an internal
        destination as a repo-relative address, so a file move that rewrites
        relative paths changes no claim; an external one as written."""
        tp, fr = resolve(self.path, href)
        if tp is None and fr is None:
            return href.strip()
        tp = tp or canon(self.path)
        try:
            tp = repo_rel(tp)
        except (RuntimeError, OSError):
            pass
        return f"{tp}#{fr}"

    def sig(self, eid):
        """What a claim says, for every comparison that decides whether it
        changed: its rendered text plus struct(). Git keeps the ordered HTML;
        this is only how two versions of it are compared. Cosmetic markup
        (whitespace, <em>, attribute order) is not part of it."""
        return (self.text(eid), self.struct(eid)) if eid in self.elems else None

    def rows(self, prefix="dl-"):
        """Decision-log rows from the parser's element spans, so attribute
        order and extra attributes on <tr>/<td> cannot hide a row."""
        out = [
            (s, eid, self.raw[s:e])
            for eid, (s, e) in self.elems.items()
            if self.tags.get(eid) == "tr" and eid.startswith(prefix)
        ]
        return [(eid, row) for _, eid, row in sorted(out)]


def norm(fragment, sep=" "):
    return " ".join(html.unescape(re.sub(r"<[^>]+>", sep, fragment)).split())


# Block and cell boundaries separate text; inline tags join it, so that
# <td>1</td><td>23</td> and <td>12</td><td>3</td>, or <p>a</p><p>b</p> and
# <p>ab</p>, never compare equal while a<em>b</em> still reads as "ab".
BLOCK_TAGS = (
    "address article aside blockquote br caption dd details div dl dt "
    "fieldset figcaption figure footer form h1 h2 h3 h4 h5 h6 header "
    "hgroup hr legend li main nav ol p pre section summary table tbody "
    "td tfoot th thead tr ul"
).split()
BLOCK_RE = re.compile(r"</?(?:%s)\b[^>]*>" % "|".join(BLOCK_TAGS), re.I)


def claim_text(fragment):
    """Normalized rendered text used for every claim comparison."""
    return norm(BLOCK_RE.sub(" ", fragment), sep="")


def sig_key(sig):
    """A signature as one string, for evidence digests."""
    if sig is None:
        return ""
    text, struct = sig
    return "\0".join([text or "", *struct])


def sig_views(before, after):
    """(was, now) excerpts for a change between two signatures: the rendered
    text when it differs, else the cited structure, so a review never sees
    identical evidence for a change the tool reported."""
    bt, bs = before if before else (None, ())
    at, as_ = after if after else (None, ())
    if bs == as_:
        return bt, at
    # cited structure differs: show what left and what arrived; a pure
    # reorder (the same citations in a different order) shows both lists whole
    gone = [b for b in bs if b not in as_] or list(bs)
    came = [a for a in as_ if a not in bs] or list(as_)
    return (
        f"{bt} [{', '.join(gone)}]" if before else None,
        f"{at} [{', '.join(came)}]" if after else None,
    )


LABEL_RE = re.compile(r"^\s*<code>((?:dl|watch)-[^<]+)</code>")
ROW_ID_TEXT = re.compile(r"(?:dl|watch)-[A-Za-z0-9_.:-]+")


def row_label(cell):
    """The row-name label opening a first cell (<code>dl-x</code>), or None."""
    m = LABEL_RE.match(cell)
    return m.group(1) if m else None


def words(cell):
    """Word count of a cell; a row-name label is the row's name, not content."""
    return len(norm(LABEL_RE.sub("", cell, count=1)).split())


def is_external(path):
    return path.startswith(("http:", "https:", "mailto:"))


def resolve(from_path, href):
    """-> (abs target path, fragment) or (None, frag) for same-file, or
    (None, None) for external."""
    path, _, frag = href.partition("#")
    if is_external(path):
        return None, None
    if not path:
        return None, frag
    return canon(os.path.join(os.path.dirname(from_path), path)), frag


_CANON = {}  # (cwd, path) -> canonical path; realpath is slow on Windows
_RELS = {}  # (cwd, path) -> rel(path)
_REPO_RELS = {}  # (cwd, root, path) -> repo_rel(path)


def canon(path):
    """Canonical absolute path for use as a dictionary key. realpath resolves
    symlinks and Windows 8.3 short names; normpath fixes separators. Every
    path compared against another goes through here, never through
    os.path.abspath alone. Memoized per cwd: a link resolution asks tens of
    thousands of times per checklist, and realpath is a system call."""
    key = (os.getcwd(), path)
    out = _CANON.get(key)
    if out is None:
        out = _CANON[key] = os.path.normpath(os.path.realpath(os.path.abspath(path)))
    return out


def addr(path, frag):
    r = rel(path)
    return f"{r}#{frag}" if frag else r


# ====================================================== subprocess trace

TRACE_ENV = "LSPEC_SUBPROCESS_TRACE"
TRACE_SCHEMA = "lspec-subprocess-trace-v1"
_TRACE_STATE = {"installed": False}
_TRACE_FILE = {"dir": None, "path": None}
_TRACE_URL = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)[^/@\s]+@")


def _trace_enabled():
    """True only when the opt-in destination is set to a non-empty value."""
    try:
        return bool((os.environ.get(TRACE_ENV) or "").strip())
    except Exception:
        return False


def _trace_text(value):
    try:
        return os.fsdecode(value) if isinstance(value, bytes) else str(value)
    except Exception:
        return ""


def _trace_scrub(text):
    """Drop URL userinfo (a credential can ride an import/fetch source);
    leave every other argument, including its path, as it was passed."""
    try:
        return _TRACE_URL.sub(r"\1***@", text)
    except Exception:
        return text


def _trace_command(popenargs, kwargs):
    try:
        return popenargs[0] if popenargs else kwargs.get("args")
    except Exception:
        return None


def _trace_argv(cmd):
    try:
        if cmd is None:
            return None
        if isinstance(cmd, (list, tuple)):
            return [_trace_scrub(_trace_text(part)) for part in cmd]
        return _trace_scrub(_trace_text(cmd))
    except Exception:
        return None


def _trace_cwd(kwargs):
    try:
        cwd = kwargs.get("cwd")
        if cwd is None:
            return os.getcwd()
        return os.path.abspath(_trace_text(os.fspath(cwd)))
    except Exception:
        return None


def _trace_classify(path):
    """Name what a resolved executable is, from either separator convention.

    Windows ships a PATH launcher at ``Git\\cmd\\git.exe`` that re-executes a
    real Git under ``Git\\<arch>\\bin\\git.exe``; a report must tell them apart
    rather than call the launcher the child. Everything that is not the launcher
    (or a script shim) is reported as a real binary."""
    try:
        if not path:
            return "unresolved"
        parts = [
            part for part in _trace_text(path).replace("\\", "/").split("/") if part
        ]
        if not parts:
            return "unresolved"
        name = parts[-1].lower()
        parent = parts[-2].lower() if len(parts) > 1 else ""
        stem, ext = name, ""
        for candidate in (".exe", ".cmd", ".bat", ".ps1", ".com"):
            if name.endswith(candidate):
                stem, ext = name[: -len(candidate)], candidate
                break
        if stem != "git":
            return "other"
        if parent == "cmd" or ext in (".cmd", ".bat", ".ps1"):
            return "git-launcher"
        return "git-binary"
    except Exception:
        return "unresolved"


def _trace_resolve(cmd, cwd, shell):
    """-> (absolute executable path or None, classification). Resolves the
    program the call actually starts (the ``which`` hit), not a guessed child."""
    try:
        if shell:
            return None, "shell"
        if isinstance(cmd, (list, tuple)):
            program = _trace_text(cmd[0]) if cmd else ""
        elif isinstance(cmd, (str, bytes)):
            program = _trace_text(cmd)
        else:
            return None, "unresolved"
        if not program:
            return None, "unresolved"
        separated = os.sep in program or bool(os.altsep and os.altsep in program)
        if os.path.isabs(program) or separated:
            base = (
                program
                if os.path.isabs(program)
                else os.path.join(cwd or os.getcwd(), program)
            )
            path = os.path.abspath(base)
            return path, _trace_classify(path)
        found = shutil.which(program)
        if found:
            path = os.path.abspath(found)
            return path, _trace_classify(path)
        return None, "unresolved"
    except Exception:
        return None, "unresolved"


def _trace_path():
    """One append destination per process, so overlapping hook/CLI processes
    cannot interleave a record; a change of destination restarts the file."""
    try:
        dest = os.environ.get(TRACE_ENV)
        if not (dest or "").strip():
            return None
        directory = os.path.abspath(_trace_text(dest).strip())
        if _TRACE_FILE["dir"] != directory or not _TRACE_FILE["path"]:
            os.makedirs(directory, exist_ok=True)
            _TRACE_FILE["dir"] = directory
            _TRACE_FILE["path"] = os.path.join(
                directory,
                "lspec-subprocess-%d-%s.jsonl" % (os.getpid(), uuid.uuid4().hex),
            )
        return _TRACE_FILE["path"]
    except Exception:
        _TRACE_FILE["dir"] = None
        _TRACE_FILE["path"] = None
        return None


def _trace_append(record):
    """Append one JSON line with a single write; any failure is swallowed."""
    try:
        path = _trace_path()
        if not path:
            return
        line = json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n"
        data = line.encode("utf-8")
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            os.write(fd, data)
        finally:
            os.close(fd)
    except Exception:
        pass


def _trace_record(frame, popenargs, kwargs, elapsed, returncode, error):
    """Build and append one record; never let bookkeeping reach the caller."""
    try:
        cmd = _trace_command(popenargs, kwargs)
        cwd = _trace_cwd(kwargs)
        resolved, kind = _trace_resolve(cmd, cwd, bool(kwargs.get("shell")))
        _trace_append(
            {
                "schema": TRACE_SCHEMA,
                "time": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
                "process": os.getpid(),
                "call_function": frame.f_code.co_name if frame is not None else None,
                "call_line": frame.f_lineno if frame is not None else None,
                "call_file": (
                    os.path.basename(frame.f_code.co_filename)
                    if frame is not None
                    else None
                ),
                "argv": _trace_argv(cmd),
                "resolved": resolved,
                "kind": kind,
                "cwd": cwd,
                "wall_seconds": round(elapsed, 6),
                "returncode": returncode,
                "error": error,
            }
        )
    except Exception:
        pass


def _trace_install():
    """Wrap subprocess.run and subprocess.call once, so every direct use and
    every helper (git(), _pgit(), the Parallel* classes) is covered. Installed
    only when tracing is enabled; each wrapper still checks the flag per call
    and reproduces the original result, exception and streams exactly."""
    if _TRACE_STATE["installed"]:
        return

    def traced(original, is_call):
        def wrapper(*popenargs, **kwargs):
            if not _trace_enabled():
                return original(*popenargs, **kwargs)
            try:
                frame = sys._getframe(1)
            except Exception:
                frame = None
            started = time.perf_counter()
            result = None
            failed = None
            try:
                result = original(*popenargs, **kwargs)
                return result
            except BaseException as exc:
                failed = type(exc).__name__
                raise
            finally:
                try:
                    if failed is None:
                        if is_call:
                            code = result if isinstance(result, int) else None
                        else:
                            code = getattr(result, "returncode", None)
                    else:
                        code = None
                    _trace_record(
                        frame,
                        popenargs,
                        kwargs,
                        time.perf_counter() - started,
                        code,
                        failed,
                    )
                except Exception:
                    pass

        return wrapper

    subprocess.run = traced(subprocess.run, False)
    subprocess.call = traced(subprocess.call, True)
    _TRACE_STATE["installed"] = True


# =================================================================== git

_GIT_MUTATING_COMMANDS = frozenset(
    (
        "add",
        "apply",
        "branch",
        "checkout",
        "clean",
        "clone",
        "commit",
        "config",
        "fetch",
        "init",
        "merge",
        "mv",
        "pull",
        "push",
        "read-tree",
        "rebase",
        "reset",
        "restore",
        "rm",
        "stash",
        "switch",
        "tag",
        "update-ref",
        "worktree",
    )
)


def git(*args, check=True, cwd=None):
    r = subprocess.run(
        ["git", *args], capture_output=True, text=True, cwd=cwd, check=False
    )
    if args and args[0] in _GIT_MUTATING_COMMANDS:
        forget_status()
        _MUTABLE_RESOLUTIONS.clear()
    if check and r.returncode:
        raise RuntimeError(r.stderr.strip() or f"git {' '.join(args)} failed")
    return r.stdout


# ---- per-process repository discovery memo -------------------------------
# Root, git dir, git paths, HEAD's branch, config values and configured remote
# names are read-only facts about one checkout at one effective cwd and
# environment. Each is memoized per process under those inputs. The files Git
# rewrites when an answer moves — HEAD and its ref plus packed-refs (the ref
# files in the common dir), shallow, and the config files Git reports — are
# fingerprinted, so a process that chdirs, edits .git/config, changes a
# relevant environment variable or rewrites a ref sees a fresh answer. Config
# values are not memoized at all when an include/includeIf directive appears,
# because a conditional include can become active without any watched file
# changing. MERGE_HEAD, network reads, the push remote and board/claim
# ownership are read fresh, never memoized here. forget_discovery() clears the
# whole layer; forget_history() calls it.

_DISCOVERY_ENV = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_COMMON_DIR",
    "GIT_INDEX_FILE",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_NAMESPACE",
    "GIT_CEILING_DIRECTORIES",
    "GIT_DISCOVERY_ACROSS_FILESYSTEM",
    "GIT_CONFIG_GLOBAL",
    "GIT_CONFIG_SYSTEM",
    "GIT_CONFIG_NOSYSTEM",
    "GIT_CONFIG_COUNT",
    "GIT_CONFIG_PARAMETERS",
    "GIT_NO_REPLACE_OBJECTS",
    "GIT_REPLACE_REF_BASE",
    "HOME",
    "USERPROFILE",
    "HOMEDRIVE",
    "HOMEPATH",
    "XDG_CONFIG_HOME",
)


def _repo_env_tag():
    """The environment Git discovery and config reads depend on, including any
    numbered command config. Git reads exactly GIT_CONFIG_COUNT pairs. Avoid
    enumerating unrelated variables on every repo_root() call."""
    env = os.environ
    values = tuple(map(env.get, _DISCOVERY_ENV))
    count = env.get("GIT_CONFIG_COUNT")
    if not count:
        return values
    if count.isdecimal() and len(count) < 10 and int(count) <= len(env):
        return values + tuple(
            (env.get(f"GIT_CONFIG_KEY_{i}"), env.get(f"GIT_CONFIG_VALUE_{i}"))
            for i in range(int(count))
        )
    # An unusual or invalid count must not cause an unbounded allocation.
    return values + tuple(
        sorted(
            (name, value)
            for name, value in env.items()
            if name.startswith(("GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_"))
        )
    )


def _stat_fp(path):
    try:
        st = os.stat(path)
        return (st.st_mtime_ns, st.st_size, st.st_ino)
    except OSError:
        return None


_GIT_PATHS = {}  # (cwd, env, name) -> (returncode, stdout, stderr)
_STATUS_MEMO = {}  # (root, env) -> status snapshot under its state fingerprint
_GIT_COMMON_DIRS = {}  # (cwd, env) -> absolute common dir
_GITDIRS = {}  # (absolute target, env) -> absolute git dir
_ROOTS = {}  # (cwd, repository env) -> repo root; a found root stays found
_REPO_FACTS = {}  # (absolute target, env) -> bundled repository facts
_CONFIG_SNAP = None  # {cwd, env, gen, files, values, remotes}
_CONFIG_GEN = 0
_BRANCHES = {}  # (root, env, HEAD fingerprint) -> branch name
_SHALLOW_PROBES = {}  # (shallow path, env, file fingerprint) -> probe result
_OBJECT_EXISTS = {}  # (cwd, env, object name) -> True (hits only)
_OBJECT_RESOLUTIONS = {}  # (cwd, env, immutable peel expression) -> oid (hits only)
_MUTABLE_RESOLUTIONS = {}  # (target, env, ref fingerprint, rev-parse args) -> (rc, out, err): successful full-oid hits only


def _git_path_raw(name, cwd=None):
    """One resolved `--git-path NAME` as (returncode, stdout, stderr), memoized
    per cwd, environment and current config generation. A failed resolution or
    an unreadable config listing is never cached. The hooks path is reused from
    the bundled repository facts while the same config files are unchanged; a
    bare, unborn or partial discovery falls back to the single-purpose query."""
    gen = _config_generation()
    target = os.path.abspath(cwd) if cwd else os.getcwd()
    env = _repo_env_tag()
    key = (target, env, name, gen)
    cached = _GIT_PATHS.get(key)
    if cached is None or cached[0] != 0:
        snap = _CONFIG_SNAP if gen is not None else None
        facts = _REPO_FACTS.get((target, env))
        if (
            name == "hooks"
            and isinstance(snap, dict)
            and "files" in snap
            and facts is not None
            and facts.get("hooks")
            and facts.get("hooks_config_fp") is not None
            and facts.get("hooks_config_fp") == tuple(snap["files"])
        ):
            cached = (0, facts["hooks"] + "\n", "")
            _GIT_PATHS[key] = cached
            return cached
        r = subprocess.run(
            ["git", "rev-parse", "--path-format=absolute", "--git-path", name],
            capture_output=True,
            text=True,
            cwd=cwd,
        )
        cached = (r.returncode, r.stdout, r.stderr)
        if r.returncode == 0 and gen is not None:
            _GIT_PATHS[key] = cached
    return cached


def git_abs_path(name):
    """Absolute git path NAME with git()'s exception behavior."""
    rc, out, err = _git_path_raw(name)
    if rc:
        raise RuntimeError(err.strip() or f"git rev-parse --git-path {name} failed")
    return out.strip()


def _par_common_dir():
    """The common git dir (shared by linked worktrees), memoized per cwd,
    environment and current config generation; resolved absolutely like the
    call sites that join paths. The bundled repository facts supply it when
    they cover this cwd and environment."""
    gen = _config_generation()
    cwd, env = os.getcwd(), _repo_env_tag()
    key = (cwd, env, gen)
    cached = _GIT_COMMON_DIRS.get(key)
    if cached is not None:
        return cached
    facts = _repo_facts(cwd)
    if facts is not None:
        cached = facts["common"]
        _GIT_COMMON_DIRS[key] = cached
        return cached
    r = subprocess.run(
        ["git", "rev-parse", "--git-common-dir"], capture_output=True, text=True
    )
    if r.returncode:
        raise ParallelError(r.stderr.strip() or "git rev-parse --git-common-dir failed")
    cached = os.path.abspath(r.stdout.strip())
    _GIT_COMMON_DIRS[key] = cached
    return cached


def _shallow_probe():
    """`git rev-parse --is-shallow-repository` as (returncode, stdout, stderr),
    reused while the shallow file is unchanged. The boundary file is what moves
    when a fetch completes the history; a failed probe is never cached. A
    bundled repository-facts reply seeds the probe at its shallow file's
    fingerprint, so a later fetch or unshallow still re-probes."""
    env = _repo_env_tag()
    try:
        # shallow is per-repository (in the common dir), not per-worktree.
        if os.environ.get("GIT_COMMON_DIR"):
            common = _par_common_dir()
        else:
            common = session_common_dir()
        facts = _REPO_FACTS.get((os.getcwd(), env))
        path = (
            facts["shallow_path"]
            if facts is not None
            else os.path.join(common, "shallow")
        )
    except (AttributeError, OSError, RuntimeError, ParallelError) as exc:
        return 1, "", str(exc)
    key = (path, env, _stat_fp(path))
    cached = _SHALLOW_PROBES.get(key)
    if cached is not None:
        return cached
    r = subprocess.run(
        ["git", "rev-parse", "--is-shallow-repository"],
        capture_output=True,
        text=True,
    )
    cached = (r.returncode, r.stdout, r.stderr)
    if r.returncode == 0:
        _SHALLOW_PROBES[key] = cached
    return cached


def par_is_shallow():
    """`true`/`false` with _pgit()'s exception behavior."""
    rc, out, err = _shallow_probe()
    if rc:
        raise ParallelError(
            err.strip() or "git rev-parse --is-shallow-repository failed"
        )
    return out.strip()


def _object_exists(name):
    """True when NAME is present in the object database. A successful check is
    reused for the process (object presence is immutable); a miss is re-read,
    so a fetch or commit that makes it appear is seen."""
    key = (os.getcwd(), _repo_env_tag(), name)
    if _OBJECT_EXISTS.get(key):
        return True
    r = subprocess.run(["git", "cat-file", "-e", name], capture_output=True)
    if r.returncode == 0:
        _OBJECT_EXISTS[key] = True
        return True
    return False


def _objects_exist(names):
    """{name: bool} for a known set of object names through one `git cat-file
    --batch-check` pass, parsing `<oid> <type> <size>` as present and `<name>
    missing` as absent. True hits reuse/populate _OBJECT_EXISTS; misses are not
    cached, so a fetch that makes one appear is seen. A failed or unreadable
    batch falls back to the prior per-name checks, preserving results/errors."""
    order = list(dict.fromkeys(names))
    if not order:
        return {}
    cwd, env = os.getcwd(), _repo_env_tag()
    result, unresolved = {}, []
    for name in order:
        if _OBJECT_EXISTS.get((cwd, env, name)):
            result[name] = True
        else:
            unresolved.append(name)
    if not unresolved:
        return result
    batchable = [name for name in unresolved if name and "\n" not in name]
    direct = [name for name in unresolved if not (name and "\n" not in name)]
    if batchable:
        try:
            r = subprocess.run(
                ["git", "cat-file", "--batch-check"],
                input=("\n".join(batchable) + "\n").encode("utf-8", "surrogateescape"),
                capture_output=True,
            )
        except OSError:
            r = None
        found = None
        if r is not None and r.returncode == 0:
            lines = r.stdout.splitlines()
            if len(lines) == len(batchable):
                found = {}
                for name, line in zip(batchable, lines):
                    if line.endswith(b" missing"):
                        found[name] = False
                        continue
                    parts = line.split()
                    if (
                        len(parts) == 3
                        and len(parts[0]) in (40, 64)
                        and all(c in b"0123456789abcdef" for c in parts[0])
                        and parts[1]
                        and parts[2].isdigit()
                    ):
                        found[name] = True
                    else:
                        found = None
                        break
        if found is None:
            for name in batchable:
                result[name] = _object_exists(name)
        else:
            for name in batchable:
                hit = found[name]
                result[name] = hit
                if hit:
                    _OBJECT_EXISTS[(cwd, env, name)] = True
    for name in direct:
        result[name] = _object_exists(name)
    return result


_FULL_OID_RE = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
_IMMUTABLE_PEEL_RE = re.compile(
    r"(?:[0-9a-f]{40}|[0-9a-f]{64})(?:\^\{commit\}|\^\{tree\})"
)
_MERGE_BASE_MEMO = {}  # (cwd, env, args) -> (rc, stdout, stderr): full OIDs only
_ANCESTRY_OBJECT_ENV = {}  # (cwd, env) -> persistent ancestry identity

_ANCESTRY_SCHEMA = "ancestry-v1"
_ANCESTRY_LIMIT = 256
_ANCESTRY_ALTERNATE_DEPTH = 8
_ANCESTRY_ALTERNATE_LIMIT = 32
_TREE_LISTING_SCHEMA = "tree-listing-v1"
_TREE_LISTING_LIMIT = 64
_TREE_LISTING_BYTES = 256 * 1024
_TREE_PAIR_SCHEMA = "tree-pair-v1"
_TREE_PAIR_LIMIT = 64
_TREE_PAIR_BYTES = 512 * 1024
_PEEL_SCHEMA = "peel-v1"
_PEEL_LIMIT = 512
_PEEL_BYTES = 8 * 1024
_MERGE_LINEAGE_SECTION = "merge_lineage"
_MERGE_LINEAGE_SCHEMA = "lineage-v1"
_MERGE_LINEAGE_LIMIT = 128
_MERGE_LINEAGE_BYTES = 128 * 1024
_INDEX_RAW_SECTION = "index_raw"
_INDEX_RAW_SCHEMA = "index-raw-v1"
_INDEX_RAW_LIMIT = 16
_INDEX_RAW_BYTES = 768 * 1024
_INDEX_RAW_RAW_BYTES = 512 * 1024
_WRITE_TREE_SECTION = "write_trees"
_WRITE_TREE_SCHEMA = "write-tree-v1"
_WRITE_TREE_LIMIT = 64
_WRITE_TREE_BYTES = 1024


class _AncestryIdentityUnknown(Exception):
    """The object environment cannot be identified safely; persistent
    ancestry answers are skipped for this query."""


def _merge_base_args_cacheable(args):
    """True only for a merge-base query whose operands are all immutable
    full 40/64-hex object ids; mutable refs, short names and symbolic names
    are never cached."""
    if not args or args[0] != "merge-base":
        return False
    if len(args) == 4 and args[1] in ("--is-ancestor", "--all"):
        operands = args[2:]
    elif len(args) == 3 and not args[1].startswith("-"):
        operands = args[1:]
    else:
        return False
    return all(
        isinstance(value, str) and _FULL_OID_RE.fullmatch(value) for value in operands
    )


def _ancestry_result_valid(args, result):
    """True only for a definitive, well-formed merge-base answer. Errors,
    missing objects, empty output and any output that is not one full object
    id (or a list of them for --all) are never stored; stderr must be empty so
    a warning is re-run rather than replayed from another process."""
    if not isinstance(result, dict):
        return False
    rc = result.get("returncode")
    out = result.get("stdout")
    err = result.get("stderr")
    if not isinstance(rc, int) or not isinstance(out, str) or not isinstance(err, str):
        return False
    if err:
        return False
    if args[1] == "--is-ancestor":
        return rc in (0, 1) and out == ""
    if rc != 0:
        return False
    lines = out.splitlines()
    if not lines:
        return False
    if args[1] == "--all":
        return all(_FULL_OID_RE.fullmatch(line) for line in lines)
    return len(args) == 3 and len(lines) == 1 and bool(_FULL_OID_RE.fullmatch(lines[0]))


def _ancestry_file_fp(path):
    """A strong identity for PATH: its bytes' sha256, None when absent. An
    existing but unreadable file is not guessed at."""
    try:
        return file_sha256(path)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise _AncestryIdentityUnknown(str(exc)) from exc


def _ancestry_replace_identity(common):
    """The effective replace-ref state: the namespace, whether replacements
    are disabled, loose refs and packed-refs. A namespace other than the
    default is refused rather than guessed at; refs/replace and packed-refs
    are read directly, so this adds no Git process."""
    base = os.environ.get("GIT_REPLACE_REF_BASE")
    if base is not None:
        base = base.strip().rstrip("/")
        if base != "refs/replace":
            raise _AncestryIdentityUnknown("unusual replace-ref namespace")
    disabled = "GIT_NO_REPLACE_OBJECTS" in os.environ
    if disabled:
        return dict(disabled=True)
    parts = []
    root = os.path.join(common, "refs", "replace")
    if os.path.lexists(root) and not os.path.isdir(root):
        raise _AncestryIdentityUnknown("replace refs path is not a directory")
    if os.path.isdir(root):

        def _ref_walk_error(exc):
            raise _AncestryIdentityUnknown(str(exc))

        try:
            for here, dirs, files in os.walk(root, onerror=_ref_walk_error):
                dirs.sort()
                files.sort()
                for name in files:
                    path = os.path.join(here, name)
                    try:
                        with open(path, "rb") as f:
                            data = f.read()
                    except FileNotFoundError:
                        continue
                    except OSError as exc:
                        raise _AncestryIdentityUnknown(str(exc)) from exc
                    text = data.decode("ascii", "surrogateescape").strip()
                    if not _FULL_OID_RE.fullmatch(text):
                        raise _AncestryIdentityUnknown("non-object replace ref")
                    parts.append(
                        (
                            os.path.relpath(path, root),
                            f"{_stat_fp(path)}",
                            hashlib.sha256(data).hexdigest(),
                        )
                    )
        except OSError as exc:
            raise _AncestryIdentityUnknown(str(exc)) from exc
    packed = _ancestry_file_fp(os.path.join(common, "packed-refs"))
    return dict(disabled=False, loose=tuple(parts), packed=packed)


def _ancestry_object_dir(path, depth, seen):
    """The identity of one object directory and, recursively and within a
    bound, every alternate it names. Cycles stop at the first repeat; the
    walk is bounded so an unusual chain is refused, not followed forever."""
    real = os.path.realpath(path)
    if real in seen:
        return dict(path=path, real=real, cycle=True)
    if depth > _ANCESTRY_ALTERNATE_DEPTH or len(seen) >= _ANCESTRY_ALTERNATE_LIMIT:
        raise _AncestryIdentityUnknown("alternate object-directory walk too large")
    seen.add(real)
    info = os.path.join(path, "info", "alternates")
    fp = _ancestry_file_fp(info)
    entries = []
    if fp is not None:
        try:
            with open(info, encoding="utf-8", errors="surrogateescape") as f:
                lines = f.read().splitlines()
        except OSError as exc:
            raise _AncestryIdentityUnknown(str(exc)) from exc
        for line in lines:
            line = line.strip()
            if not line:
                continue
            if line.startswith('"'):
                # Git's C-style quoting is not worth guessing at: an
                # alternate we cannot resolve safely is refused.
                raise _AncestryIdentityUnknown("quoted alternates path")
            target = line
            if not os.path.isabs(target):
                target = os.path.join(path, target)
            entries.append(_ancestry_object_dir(target, depth + 1, seen))
    return dict(
        path=path,
        real=real,
        directory=os.path.isdir(path),
        alternates=fp,
        entries=entries,
    )


def _ancestry_object_identity(common, cwd):
    """GIT_OBJECT_DIRECTORY, GIT_ALTERNATE_OBJECT_DIRECTORIES and every
    objects/info/alternates reachable from them, read without a Git process."""
    objdir = os.environ.get("GIT_OBJECT_DIRECTORY")
    root = (
        os.path.abspath(os.path.join(cwd, objdir))
        if objdir
        else os.path.join(common, "objects")
    )
    seen = set()
    primary = _ancestry_object_dir(root, 0, seen)
    alternates = []
    for entry in os.environ.get("GIT_ALTERNATE_OBJECT_DIRECTORIES", "").split(
        os.pathsep
    ):
        entry = entry.strip()
        if entry:
            alternates.append(
                _ancestry_object_dir(os.path.abspath(os.path.join(cwd, entry)), 0, seen)
            )
    return dict(primary=primary, alternates=alternates)


def _ancestry_object_environment(target, shared=True):
    """The identity a persistent immutable object-store answer is valid under,
    or None when it cannot be established safely. In shared scope (the default)
    the identity names only the common repository and object store, so linked
    worktrees of one repository agree while dirty worktree paths are excluded.
    Uses only bundled repo facts, direct file reads, stat and shutil.which: the
    ordinary cacheable path never adds a Git process."""
    env = _repo_env_tag()
    facts = _REPO_FACTS.get((target, env))
    if facts is None:
        root = _ROOTS.get((target, env))
        if root is not None:
            facts = _REPO_FACTS.get((os.path.abspath(root), env))
    if facts is None or not facts.get("object_format") or not facts.get("common"):
        return None
    if os.environ.get("GIT_NAMESPACE"):
        return None
    git_bin = shutil.which("git")
    if not git_bin:
        return None
    try:
        common = os.path.abspath(facts["common"])
        git_real = os.path.realpath(git_bin)
        shallow_path = os.environ.get("GIT_SHALLOW_FILE")
        shallow_path = (
            os.path.abspath(os.path.join(target, shallow_path))
            if shallow_path
            else facts.get("shallow_path") or os.path.join(common, "shallow")
        )
        env_graft = os.environ.get("GIT_GRAFT_FILE")
        env_graft_fp = (
            _ancestry_file_fp(os.path.abspath(os.path.join(target, env_graft)))
            if env_graft
            else None
        )
        grafts = (
            _ancestry_file_fp(os.path.join(facts["gitdir"], "info", "grafts")),
            _ancestry_file_fp(os.path.join(common, "info", "grafts")),
            env_graft_fp,
        )
        identity = dict(
            schema=_ANCESTRY_SCHEMA,
            platform=sys.platform,
            common=(
                common,
                os.path.realpath(common),
            ),
            format=facts["object_format"],
            replace=_ancestry_replace_identity(common),
            grafts=grafts,
            shallow=(
                facts.get("shallow"),
                _ancestry_file_fp(shallow_path),
            ),
            objects=_ancestry_object_identity(common, target),
            git=(git_bin, _stat_fp(git_bin), git_real, _stat_fp(git_real)),
            env=env,
            extra=(
                os.environ.get("GIT_EXEC_PATH"),
                os.environ.get("GIT_CONFIG"),
                os.environ.get("GIT_GRAFT_FILE"),
                os.environ.get("GIT_REPLACE_REF_BASE"),
                os.environ.get("GIT_SHALLOW_FILE"),
            ),
        )
        if not shared:
            identity["root"] = (facts["root"], os.path.realpath(facts["root"]))
            identity["gitdir"] = (
                facts["gitdir"],
                os.path.realpath(facts["gitdir"]),
            )
        return _pdigest(identity)
    except (
        _AncestryIdentityUnknown,
        OSError,
        ValueError,
        TypeError,
        KeyError,
        UnicodeError,
    ):
        return None


def _ancestry_cache_key(object_env, args):
    return _persistent_merge_key(_ANCESTRY_SCHEMA, object_env, *args)


def _persistent_object_environment(target, shared=True):
    """The object-environment identity for persistently caching answers
    read or written through the current checkout's merge.json, or None when
    TARGET is not this process's cwd or the identity cannot be established
    safely. Shared scope (the default) is identical across linked worktrees of
    one repository; shared=False keeps the checkout's own git/root paths for
    worktree-local sections such as ref reads. Reuses slice 1's identity and
    its memo; no new Git process."""
    target = os.path.abspath(target) if target else os.path.abspath(os.getcwd())
    if target != os.path.abspath(os.getcwd()):
        return None
    env = _repo_env_tag()
    key = (target, env, shared)
    object_env = _ANCESTRY_OBJECT_ENV.get(key)
    if object_env is None:
        try:
            object_env = _ancestry_object_environment(target, shared=shared)
        except Exception:
            # A cache identity must never break the query it describes.
            object_env = None
        if object_env is not None:
            _ANCESTRY_OBJECT_ENV[key] = object_env
    return object_env


def _merge_base_run(args, cwd=None):
    """Run a cacheable merge-base query once per process for the same cwd,
    repository environment and immutable operands. Only definitive answers are
    cached: 0 or 1 for --is-ancestor, 0 for --all and plain merge-base; errors
    are re-run and preserve their original result and stderr. L1 is this
    process; L2 is the bounded ancestry section of merge.json, valid under the
    full object-environment identity and skipped when that identity cannot be
    established without a Git process."""
    if not _merge_base_args_cacheable(args):
        return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    target = os.path.abspath(cwd) if cwd else os.getcwd()
    env = _repo_env_tag()
    key = (target, env, tuple(args))
    cached = _MERGE_BASE_MEMO.get(key)
    if cached is not None:
        return subprocess.CompletedProcess(
            ["git", *args], cached[0], cached[1], cached[2]
        )
    # merge.json lives under the current checkout's git dir; reading it
    # through another cwd could add a discovery process.
    object_env = _persistent_object_environment(target)
    persist_key = (
        _ancestry_cache_key(object_env, tuple(args)) if object_env is not None else None
    )

    def valid_ancestry(data):
        return data if _ancestry_result_valid(args, data) else None

    if persist_key is not None:
        data = _persistent_get("ancestry", persist_key, valid_ancestry)
        if data is not None:
            result = (data["returncode"], data["stdout"], data["stderr"])
            _MERGE_BASE_MEMO[key] = result
            return subprocess.CompletedProcess(["git", *args], *result)
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    data = dict(returncode=r.returncode, stdout=r.stdout, stderr=r.stderr)
    definitive = _ancestry_result_valid(args, data)
    if definitive:
        _MERGE_BASE_MEMO[key] = (r.returncode, r.stdout, r.stderr)
        if persist_key is not None:
            _persistent_store(
                "ancestry", persist_key, data, _ANCESTRY_LIMIT, valid_ancestry
            )
    return r


def _batch_resolve_objects(names, cwd=None):
    """{name: oid or None} for NAMES through one `git cat-file --batch-check`
    pass, strictly parsing `<oid> <type> <size>` and `<name> missing`. Returns
    None when the batch fails or is unreadable, so callers keep their prior
    single-object behavior. Hits for full immutable object-id commit/tree peels
    are reused for the process and recorded as object presence; misses are
    never cached, so a later fetch becomes visible."""
    order = list(dict.fromkeys(names))
    if not order:
        return {}
    target = os.path.abspath(cwd) if cwd else os.getcwd()
    env = _repo_env_tag()
    result, todo = {}, []
    object_env = None
    env_ready = False
    for name in order:
        key = (target, env, name)
        if _IMMUTABLE_PEEL_RE.fullmatch(name):
            if key in _OBJECT_RESOLUTIONS:
                result[name] = _OBJECT_RESOLUTIONS[key]
                continue
            if not env_ready:
                object_env = _persistent_object_environment(target)
                env_ready = True
            oid = _cached_object_peel(object_env, env, target, name)
            if oid is not None:
                result[name] = oid
                continue
        todo.append(name)
    if not todo:
        return result
    if any(not name or "\n" in name for name in todo):
        return None
    try:
        r = subprocess.run(
            ["git", "cat-file", "--batch-check"],
            cwd=cwd,
            input=("\n".join(todo) + "\n").encode("utf-8", "surrogateescape"),
            capture_output=True,
        )
    except OSError:
        return None
    if r.returncode:
        return None
    lines = r.stdout.split(b"\n")
    if lines and lines[-1] == b"":
        lines.pop()
    if len(lines) != len(todo):
        return None
    parsed = {}
    for name, line in zip(todo, lines):
        encoded = name.encode("utf-8", "surrogateescape")
        if line == encoded + b" missing":
            parsed[name] = None
            continue
        parts = line.split()
        if len(parts) != 3:
            return None
        oid, kind, size = parts
        if not (
            len(oid) in (40, 64)
            and all(c in b"0123456789abcdef" for c in oid)
            and kind in (b"commit", b"tree", b"blob", b"tag")
            and size.isdigit()
        ):
            return None
        if name.endswith("^{commit}") and kind != b"commit":
            return None
        if name.endswith("^{tree}") and kind != b"tree":
            return None
        parsed[name] = oid.decode("ascii")
    result.update(parsed)
    for name, oid in parsed.items():
        if oid is not None and _IMMUTABLE_PEEL_RE.fullmatch(name):
            key = (target, env, name)
            _OBJECT_RESOLUTIONS[key] = oid
            _OBJECT_EXISTS[key] = True
            if not env_ready:
                object_env = _persistent_object_environment(target)
                env_ready = True
            _store_object_peel(object_env, name, oid)
    return result


def _must_resolve_objects(names, cwd=None):
    """Resolved ids for NAMES, or None when any name cannot be resolved in
    the batch; callers then keep their prior exact git fallback."""
    got = _batch_resolve_objects(names, cwd=cwd)
    if got is None:
        return None
    values = [got.get(name) for name in names]
    return values if all(value is not None for value in values) else None


def _prefetch_commit_trees(refs, cwd=None):
    """Warm immutable commit/tree peels for full object ids in one batch so
    later loop iterations and helpers reuse them without another process."""
    exprs = []
    for ref in dict.fromkeys(refs):
        if _FULL_OID_RE.fullmatch(ref):
            exprs.extend((ref + "^{commit}", ref + "^{tree}"))
    if exprs:
        _batch_resolve_objects(exprs, cwd=cwd)


def _git_geometry(target):
    """One rev-parse query for TARGET's worktree top level, absolute git dir
    and common dir, shallow state, object format, hooks path and, when HEAD
    resolves, HEAD's commit, tree and abbreviated name. An ordinary checkout
    answers every fact in one process; a bare repository has no top level and
    an unborn HEAD cannot resolve, so the combined query fails and callers
    fall back to the single-purpose answers they need."""
    return git(
        "rev-parse",
        "--is-shallow-repository",
        "--path-format=absolute",
        "--show-toplevel",
        "--absolute-git-dir",
        "--git-common-dir",
        "--show-object-format",
        "--git-path",
        "hooks",
        "HEAD^{commit}",
        "HEAD^{tree}",
        "--short",
        "HEAD",
        cwd=target,
    )


_FACTS_HEAD_RE = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
_FACTS_SHORT_RE = re.compile(r"[0-9a-f]{4,64}")


def _geometry_facts(out):
    """Parsed bundled facts, or None unless the query printed every expected
    line with a usable value. Partial output is never accepted as success."""
    lines = out.splitlines()
    if len(lines) != 9:
        return None
    shallow, root, gitdir, common, objfmt, hooks, head, tree, short = (
        line.strip() for line in lines
    )
    if shallow not in ("true", "false"):
        return None
    if not all((root, gitdir, common, objfmt, hooks)):
        return None
    if not (
        _FACTS_HEAD_RE.fullmatch(head)
        and _FACTS_HEAD_RE.fullmatch(tree)
        and _FACTS_SHORT_RE.fullmatch(short)
        and head.startswith(short)
    ):
        return None
    return {
        "root": root,
        "gitdir": gitdir,
        "common": common,
        "shallow_path": os.path.join(common, "shallow"),
        "shallow": shallow,
        "object_format": objfmt,
        "hooks": hooks,
        "head": head,
        "head_tree": tree,
        "short": short,
    }


def _geometry_pair(out):
    """(root, gitdir) from a successful combined query's output, or None when
    it did not print the expected shape."""
    facts = _geometry_facts(out)
    if facts is not None:
        return facts["root"], facts["gitdir"]
    lines = out.splitlines()
    if len(lines) != 2:
        return None
    root, gitdir = lines[0].strip(), lines[1].strip()
    return (root, gitdir) if root and gitdir else None


def _remember_repo_facts(target, env, facts):
    """Share one bundle across the target and worktree-root keys and seed the
    existing memos it replaces. The shallow probe is keyed by the shallow
    file's fingerprint, so a later fetch or unshallow still re-probes; the HEAD
    fact carries its ref-file fingerprint and is only reused while it matches."""
    keys = [(target, env)]
    root = facts["root"]
    if root:
        root_key = (os.path.abspath(root), env)
        if root_key != keys[0]:
            keys.append(root_key)
    for key in keys:
        _REPO_FACTS[key] = facts
        _GITDIRS[key] = facts["gitdir"]
        if root:
            _ROOTS[key] = root
    shallow_path = facts["shallow_path"]
    _SHALLOW_PROBES[(shallow_path, env, _stat_fp(shallow_path))] = (
        0,
        facts["shallow"] + "\n",
        "",
    )


def _repo_facts(target):
    """Bundled repository facts for TARGET, memoized per absolute target and
    environment. Only a complete, successful bundle is cached; a failure or
    partial output is never parsed as success and callers fall back to their
    single-purpose queries. Facts are stored for the target and, when
    different, its worktree root so root-or-cwd callers share one entry."""
    target = os.path.abspath(target) if target else os.getcwd()
    env = _repo_env_tag()
    key = (target, env)
    facts = _REPO_FACTS.get(key)
    if facts is not None:
        return facts
    try:
        out = _git_geometry(target)
    except RuntimeError:
        return None
    facts = _geometry_facts(out)
    if facts is None:
        return None
    if not os.path.isabs(facts["common"]):
        facts["common"] = os.path.abspath(os.path.join(target, facts["common"]))
        facts["shallow_path"] = os.path.join(facts["common"], "shallow")
    if not os.path.isabs(facts["shallow_path"]):
        facts["shallow_path"] = os.path.abspath(
            os.path.join(target, facts["shallow_path"])
        )
    try:
        facts["head_fp"] = _head_fingerprint(facts["gitdir"])
    except (OSError, RuntimeError):
        facts["head_fp"] = None
    facts["hooks_config_fp"] = _config_watch_fingerprint(
        facts["gitdir"], facts["common"]
    )
    _remember_repo_facts(target, env, facts)
    return facts


def git_dir_for(path=None):
    """The absolute git dir for PATH (default: the current directory), memoized
    per absolute target and environment. Callers pass a repo root or a cwd, so
    the two conventions share one entry when they name the same directory. A
    successful bundled query also fills every repository-fact memo for that
    target and its root, since Git resolved all answers from the one
    directory."""
    target = os.path.abspath(path) if path else os.getcwd()
    env = _repo_env_tag()
    key = (target, env)
    gitdir = _GITDIRS.get(key)
    if gitdir is not None:
        return gitdir
    facts = _repo_facts(target)
    if facts is not None:
        return facts["gitdir"]
    # A bare repository fails the bundled query (there is no work tree); its
    # git dir still resolves. A non-repository fails here exactly as the
    # original single-command query did.
    gitdir = git("rev-parse", "--absolute-git-dir", cwd=target).strip()
    _GITDIRS[key] = gitdir
    return gitdir


def _config_watch_paths(origins=(), gitdir=None, common=None):
    """Every config file whose edit could change a read: the origins Git
    reported, the local and worktree config paths (even when absent), and the
    default global and system files. Missing files are watched too, so creating
    one invalidates the snapshot. GITDIR and COMMON let bundled repository
    facts name the local paths without another Git process."""
    paths = set(origins)
    if gitdir is None:
        try:
            gitdir = git_dir_for()
        except (OSError, RuntimeError):
            gitdir = None
    if gitdir:
        if common is None:
            common = session_common_dir()
        # The common config names every worktree's values; config.worktree is
        # the per-worktree file Git reads when extensions.worktreeConfig is on.
        paths.add(os.path.join(gitdir, "config.worktree"))
        paths.add(os.path.join(common, "config"))
    home = os.path.expanduser("~")
    xdg = os.environ.get("XDG_CONFIG_HOME") or os.path.join(home, ".config")
    paths.update(
        (
            os.environ.get("GIT_CONFIG_GLOBAL") or os.path.join(home, ".gitconfig"),
            os.path.join(xdg, "git", "config"),
            os.environ.get("GIT_CONFIG_SYSTEM") or "/etc/gitconfig",
        )
    )
    return sorted(p for p in (os.path.abspath(p) for p in paths if p))


def _config_watch_fingerprint(gitdir, common):
    """The stat fingerprint of the config files Git could read for GITDIR and
    COMMON, computed without spawning Git. None when the paths cannot be named."""
    try:
        return tuple(
            (p, _stat_fp(p)) for p in _config_watch_paths((), gitdir, common)
        )
    except (OSError, RuntimeError, TypeError, ValueError):
        return None


def _config_key(key):
    """Git config's key identity: section and variable names are
    case-insensitive, the subsection between them is case-sensitive."""
    section, sep, rest = key.partition(".")
    if not sep:
        return section.lower(), "", ""
    if "." in rest:
        subsection, _, variable = rest.rpartition(".")
        return section.lower(), subsection, variable.lower()
    return section.lower(), "", rest.lower()


_CONFIG_SNAPSHOT_SECTION = "config_snapshot"
_CONFIG_SNAPSHOT_SCHEMA = "config-snapshot-v1"
_CONFIG_SNAPSHOT_LIMIT = 16
_CONFIG_SNAPSHOT_BYTES = 512 * 1024
_CONFIG_SNAPSHOT_MAX_FILES = 256


def _config_cache_ready(target, env):
    """True when existing discovery already names this checkout's git dir, so
    reading or writing merge.json adds no Git process. Never discovers."""
    if (target, env) not in _GITDIRS and (target, env) not in _REPO_FACTS:
        return False
    try:
        return bool(git_dir_for(target))
    except (OSError, RuntimeError):
        return False


def _config_env_payload(env):
    return [list(x) if isinstance(x, tuple) else x for x in env]


def _config_env_from_payload(raw):
    if not isinstance(raw, list):
        return None
    out = []
    for item in raw:
        if item is None or isinstance(item, str):
            out.append(item)
        elif isinstance(item, list) and len(item) == 2 and all(
            x is None or isinstance(x, str) for x in item
        ):
            out.append(tuple(item))
        else:
            return None
    return tuple(out)


def _config_snapshot_key(cwd, env):
    return _persistent_merge_key(
        _CONFIG_SNAPSHOT_SCHEMA, _pdigest([cwd, _config_env_payload(env)])
    )


def _valid_config_snapshot_payload(data, cwd, env, required_paths=None):
    """The validated config snapshot, or None. Requires the complete shape,
    matching cwd/env identity, every watched file still at its recorded stat
    fingerprint and no include/includeIf entry."""
    if not isinstance(data, dict) or set(data) != {
        "cwd",
        "env",
        "files",
        "values",
        "remotes",
    }:
        return None
    if data.get("cwd") != cwd:
        return None
    stored_env = _config_env_from_payload(data.get("env"))
    if stored_env is None or stored_env != env:
        return None
    try:
        if _merge_payload_size(data) > _CONFIG_SNAPSHOT_BYTES:
            return None
    except (TypeError, ValueError):
        return None
    files = data.get("files")
    if (
        not isinstance(files, list)
        or not files
        or len(files) > _CONFIG_SNAPSHOT_MAX_FILES
    ):
        return None
    out_files = []
    seen_paths = set()
    for item in files:
        if not isinstance(item, (list, tuple)) or len(item) != 2:
            return None
        path, fp = item
        if (
            not isinstance(path, str)
            or not path
            or not os.path.isabs(path)
            or path in seen_paths
        ):
            return None
        seen_paths.add(path)
        if fp is None:
            norm_fp = None
        elif isinstance(fp, (list, tuple)) and len(fp) == 3 and all(
            type(x) is int for x in fp
        ):
            norm_fp = tuple(fp)
        else:
            return None
        if _stat_fp(path) != norm_fp:
            return None
        out_files.append((path, norm_fp))
    if required_paths is not None and not set(required_paths) <= seen_paths:
        return None
    values = data.get("values")
    if not isinstance(values, list):
        return None
    parsed_values = {}
    for item in values:
        if not isinstance(item, (list, tuple)) or len(item) != 4:
            return None
        section, subsection, variable, value = item
        if not all(isinstance(x, str) for x in item):
            return None
        if section != section.lower() or variable != variable.lower():
            return None
        if section.lower() in ("include", "includeif"):
            return None
        key = (section, subsection, variable)
        if key in parsed_values:
            return None
        parsed_values[key] = value
    remotes = data.get("remotes")
    if remotes is None:
        parsed_remotes = None
    elif isinstance(remotes, list) and all(
        isinstance(r, str) and r for r in remotes
    ):
        if remotes != sorted(set(remotes)):
            return None
        parsed_remotes = list(remotes)
    else:
        return None
    return {
        "cwd": cwd,
        "env": env,
        "files": out_files,
        "values": parsed_values,
        "remotes": parsed_remotes,
    }


def _config_required_watch_paths():
    """The default watched config paths, named from existing discovery only."""
    try:
        return set(_config_watch_paths(()))
    except (OSError, RuntimeError, TypeError, ValueError):
        return None


def _load_persisted_config_snapshot(cwd, env):
    """The validated persisted snapshot for CWD/ENV, or None; never adds a Git
    process (it only reads merge.json when discovery already knows the git dir)."""
    if not _config_cache_ready(cwd, env):
        return None
    required = _config_required_watch_paths()
    if required is None:
        return None
    return _persistent_get(
        _CONFIG_SNAPSHOT_SECTION,
        _config_snapshot_key(cwd, env),
        lambda data: _valid_config_snapshot_payload(data, cwd, env, required),
    )


def _store_persisted_config_snapshot(snap):
    """Best-effort persisted copy of a complete, non-include SNAP."""
    try:
        cwd, env = snap["cwd"], snap["env"]
        if not _config_cache_ready(cwd, env):
            return
        values = []
        for (section, subsection, variable), value in sorted(
            snap["values"].items()
        ):
            if section in ("include", "includeif"):
                return
            if not isinstance(value, str):
                return
            values.append([section, subsection, variable, value])
        files = [
            [path, None if fp is None else list(fp)]
            for path, fp in snap["files"]
        ]
        data = {
            "cwd": cwd,
            "env": _config_env_payload(env),
            "files": files,
            "values": values,
            "remotes": snap.get("remotes"),
        }
        required = _config_required_watch_paths()
        _persistent_store(
            _CONFIG_SNAPSHOT_SECTION,
            _config_snapshot_key(cwd, env),
            data,
            _CONFIG_SNAPSHOT_LIMIT,
            lambda payload: _valid_config_snapshot_payload(
                payload, cwd, env, required
            ),
        )
    except (OSError, RuntimeError, TypeError, ValueError, KeyError):
        pass


def _config_snapshot():
    """{values, files, env, gen} from one `git config --list --show-origin
    --null`, or None when the listing cannot be parsed or carries an
    include/includeIf directive. Rebuilt when the cwd, the discovery
    environment or any watched config file changes. Last value wins, as
    `git config --get` returns it; both an empty value and a valueless record
    read as `""`. An include can become active, or gain a value, without any
    watched file changing, so such a listing is never memoized: config_get
    falls back to `git config --get`."""
    global _CONFIG_SNAP, _CONFIG_GEN
    cwd, env = os.getcwd(), _repo_env_tag()
    snap = _CONFIG_SNAP
    if (
        snap is not None
        and snap["cwd"] == cwd
        and snap["env"] == env
        and all(_stat_fp(p) == fp for p, fp in snap["files"])
    ):
        return snap
    _CONFIG_SNAP = None
    cached = _load_persisted_config_snapshot(cwd, env)
    if cached is not None:
        _CONFIG_GEN += 1
        cached["gen"] = _CONFIG_GEN
        _CONFIG_SNAP = cached
        return _CONFIG_SNAP
    try:
        r = subprocess.run(
            ["git", "config", "--list", "--show-origin", "--null"],
            capture_output=True,
        )
    except OSError:
        return None
    if r.returncode:
        return None
    # Config values are raw bytes; decode without a locale failure on a value
    # this read does not use.
    items = r.stdout.decode("utf-8", "surrogateescape").split("\0")
    if len(items) < 2 or items[-1] != "":
        return None  # an unfamiliar shape: never memoize a guess
    values, origins = {}, set()
    includes = False
    remotes = set()
    remotes_ok = True
    for i in range(0, len(items) - 1, 2):
        origin, record = items[i], items[i + 1]
        if not origin.startswith(
            ("file:", "command line:", "standard input:", "blob:")
        ):
            return None
        key, sep, value = record.partition("\n")
        if not key:
            return None
        norm = _config_key(key)
        values[norm] = value if sep else ""
        includes = includes or norm[0] in ("include", "includeif")
        if origin.startswith("file:") and origin[5:]:
            origins.add(os.path.abspath(origin[5:]))
        # `git remote` lists every non-empty remote subsection that carries at
        # least one variable (even a URL-less or unknown one). A section key
        # such as remote.pushDefault has no subsection; an empty subsection is
        # unusual enough that _par_remotes falls back to git itself.
        if key.startswith("remote."):
            rest = key[len("remote.") :]
            if "." in rest:
                name, _, variable = rest.rpartition(".")
                if name and variable:
                    remotes.add(name)
                else:
                    remotes_ok = False
    if includes:
        return None
    _CONFIG_GEN += 1
    _CONFIG_SNAP = dict(
        cwd=cwd,
        env=env,
        gen=_CONFIG_GEN,
        files=[(p, _stat_fp(p)) for p in _config_watch_paths(origins)],
        values=values,
        remotes=sorted(remotes) if remotes_ok else None,
    )
    _store_persisted_config_snapshot(_CONFIG_SNAP)
    return _CONFIG_SNAP


def config_get(key):
    """One string-valued config key (the last value), stripped as every call
    site already stripped `git config --get`. A listing this process cannot
    read falls back to the exact command."""
    snap = _config_snapshot()
    if snap is not None:
        return snap["values"].get(_config_key(key), "").strip()
    r = subprocess.run(["git", "config", "--get", key], capture_output=True, text=True)
    return r.stdout.strip()


def _config_generation():
    """The current config snapshot's generation, or None when the listing is
    unreadable (callers must then not memoize a config-derived path)."""
    snap = _config_snapshot()
    return None if snap is None else snap["gen"]


def forget_status():
    """Drop the per-process status snapshot (lspec writes and git mutations;
    forget_discovery clears it through the registry as well)."""
    _STATUS_MEMO.clear()


def forget_discovery():
    """Drop every repository-discovery memo (tests and commands that rewrite
    the checkout). Called by forget_history and by a copy that creates one."""
    global _CONFIG_SNAP, _CONFIG_GEN, _PAR_OBJECT_ENV
    _CONFIG_SNAP = None
    _CONFIG_GEN += 1
    _PAR_OBJECT_ENV = None
    for memo in _DISCOVERY_MEMOS:
        memo.clear()


def repo_root():
    """The checkout's top level for the current directory, or None. Memoized
    per effective cwd and repository environment for found roots only (a later
    `git init` is still seen): nearly every git-reading helper asks, and one
    command asked eighty times. A successful bundled query also fills every
    repository-fact memo for that target and its root; a bare repository or
    non-repository still returns None as before."""
    cwd = os.getcwd()
    env = _repo_env_tag()
    key = (cwd, env)
    root = _ROOTS.get(key)
    if root is not None:
        return root
    try:
        facts = _repo_facts(cwd)
    except OSError:
        return None
    if facts is not None:
        return facts["root"]
    # A partial or failed bundle (unborn HEAD, bare, non-repository or an
    # unexpected shape) falls back to the single-purpose query.
    try:
        root = git("rev-parse", "--show-toplevel").strip()
    except (RuntimeError, OSError):
        return None
    _ROOTS[key] = root
    return root


def posix(path):
    """Forward-slash form for git arguments, commit messages and href values.
    Filesystem calls keep OS-native paths; anything written to git or HTML
    must not carry backslashes on Windows."""
    return path.replace(os.sep, "/") if os.sep != "/" else path


def rel(path):
    """Display / pathspec form: relative to cwd, forward slashes. Both sides
    canonical, or a short-name or symlinked cwd yields an absolute mess."""
    key = (os.getcwd(), path)
    out = _RELS.get(key)
    if out is None:
        out = _RELS[key] = posix(os.path.relpath(canon(path), canon(os.getcwd())))
    return out


def repo_rel(path):
    """Path relative to the repo root, forward slashes. Both sides go through
    realpath: on Windows os.getcwd() can return the 8.3 short form while git
    reports the long form, and relpath between the two is wrong."""
    root = repo_root()
    if root is None:
        raise HistoryUnavailable("not a git checkout")
    key = (os.getcwd(), root, path)
    out = _REPO_RELS.get(key)
    if out is None:
        out = _REPO_RELS[key] = posix(os.path.relpath(canon(path), canon(root)))
    return out


def subject_type(subject, type_):
    """The typed payload iff the SUBJECT line itself carries `type:`; a body
    line can never type a commit (assessment bodies are free-form)."""
    prefix = type_ + ":"
    return subject[len(prefix) :].strip() if subject.startswith(prefix) else None


REVIEWED_RE = re.compile(r"^Reconciled: reviewed (.+?)\s*$", re.M)


def reviewed_claims(subject, body=""):
    """-> {name: how} of dependent claims a commit records as reviewed: a
    `review:` subject naming them ("review"), or `Reconciled: reviewed NAME`
    trailers written when the gate's neighbor check confirmed a dependent
    unchanged at the commit that changed its target ("reviewed")."""
    out = {}
    for m in REVIEWED_RE.finditer(body or ""):
        for n in m.group(1).split(","):
            if n.strip():
                out[n.strip()] = "reviewed"
    claims = subject_type(subject, "review")
    if claims is not None and not re.fullmatch(
        r"(?:merge [0-9a-f]{16}|landing task-[^\s,]+)", claims
    ):
        for n in claims.split(","):
            if n.strip():
                out[n.strip()] = "review"
    return out


def pending_corrections(root, before=None):
    """[(name, sha, reason)] of sealed corrections recorded without a decision
    row and not yet confirmed, superseded or decided by a later commit. With
    BEFORE (a commit), only corrections at or before it count: a session does
    not confirm its own correction."""
    return [
        (name, sha, reason)
        for name, sha, reason in correction_log(root)
        if before is None or sha == before or is_ancestor(root, sha, before)
    ]


def is_ancestor(root, sha, of):
    """SHA is an ancestor of OF: a fact of history, memoized beside the
    review baselines under the HEAD and tool, so a gate run after start
    spawns no history walk for it (diag-gatecost)."""
    head = commit_sha("HEAD", root)
    try:
        boundaries = shallow_boundaries(root)
    except (RuntimeError, OSError):
        boundaries = None
    store = (
        baseline_store(root, head, boundaries)
        if head and boundaries is not None
        else None
    )
    key = f"\0ancestor\0{sha}\0{of}"
    if store is not None and key in store:
        return bool(store[key])
    got = (
        subprocess.run(
            ["git", "merge-base", "--is-ancestor", sha, of],
            cwd=root,
            check=False,
            capture_output=True,
        ).returncode
        == 0
    )
    if store is not None:
        store[key] = got
        save_baselines(root, head, boundaries)
    return got


def correction_log(root):
    """[(name, sha, reason)] of unsettled sealed corrections, newest first:
    one walk of the log per HEAD, memoized beside the review baselines in
    lspec/history.json under the HEAD and tool it was derived from, so a
    review: reconcile after start walks no log (diag-gatecost)."""
    head = commit_sha("HEAD", root)
    try:
        boundaries = shallow_boundaries(root)
    except (RuntimeError, OSError):
        boundaries = None
    store = (
        baseline_store(root, head, boundaries)
        if head and boundaries is not None
        else None
    )
    key = "\0corrections"
    if store is not None and key in store:
        return [tuple(r) for r in store[key]]
    settled, out = set(), []
    for rec in git("log", "--format=%H%x1f%b%x1e", cwd=root).split("\x1e"):
        if not rec.strip():
            continue
        sha, _, body = rec.strip("\n").partition("\x1f")
        sha = sha.strip()
        for m in CONFIRMED_RE.finditer(body):
            settled.add(m.group(1) or m.group(2))
        for m in CORRECTION_RE.finditer(body):
            name, row, reason = m.groups()
            if row:
                settled.add(name)
            elif name not in settled:
                settled.add(name)
                out.append((name, sha, reason))
    if store is not None:
        store[key] = [list(r) for r in out]
        save_baselines(root, head, boundaries)
    return out


def review_log(root, revision="HEAD"):
    """[(sha, {name: how})] for every commit recording a review, newest first."""
    head = commit_sha(revision, root)
    if head and (root, head) in _LOGS:
        return _LOGS[(root, head)]
    archived = {}
    if head:
        for record, parent in par_archived_records(head, [head]):
            body = _pgit("show", "-s", "--format=%B", record)
            subject, _, trailers = body.partition("\n")
            archived.setdefault(parent, {}).update(reviewed_claims(subject, trailers))
    out = []
    for rec in git("log", "--format=%H%x1f%s%x1f%b%x1e", revision, cwd=root).split(
        "\x1e"
    ):
        if not rec.strip():
            continue
        sha, _, rest = rec.strip("\n").partition("\x1f")
        subject, _, body = rest.partition("\x1f")
        named = {**reviewed_claims(subject, body), **archived.get(sha.strip(), {})}
        if named:
            out.append((sha.strip(), named))
    if head:
        _LOGS[(root, head)] = out
    return out


class HistoryUnavailable(RuntimeError):
    """Required git evidence could not be read; never equivalent to absence."""


class HistoryIncomplete(HistoryUnavailable):
    """History is truncated (a shallow clone): fetching completes it. Reported
    once, as a condition with its fetch command, never as per-edge
    obligations — rows a cold agent would "clear" with spurious reviews."""


def _relabel_history_error(exc, commit, label):
    """Keep the caller's basis label in a history error raised for COMMIT."""
    if commit == label or not isinstance(exc, HistoryUnavailable):
        return exc
    msg = str(exc)
    if commit not in msg:
        return exc
    return type(exc)(msg.replace(commit, label, 1))


# ---- history memo
# A file at a commit, the review log, a lineage floor and a review baseline
# are functions of committed history alone. In one process they are memoized
# under the commit's sha; a baseline is also kept in lspec/history.json keyed
# by HEAD and the shallow boundary, so the two or three evaluations behind
# each checklist answer do not each re-walk the log for every edge. It is
# transaction state (dl-state): authoritative about nothing, and deleting
# it costs one recomputation.

_SHA_RE = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
_FILES = {}  # (root, sha, repo path) -> Spec or None
_BLOBS = {}  # (root, blob oid, repo path) -> Spec: one parse per blob
_LOGS = {}  # (root, head) -> review_log
_FLOORS = {}  # (root, head, repo path) -> lineage floor
_BASELINES = {}  # (root, head, boundaries) -> {key: entry}; mirrors history.json


def forget_history():
    """Drop every in-process memo (tests and tools that rewrite history);
    the parse cache is written out first, as at process exit."""
    global _PAR_OBJECT_ENV
    _PAR_OBJECT_ENV = None
    forget_discovery()
    flush_specs()
    flush_baselines()
    flush_merges()
    _BASELINES_DIRTY.clear()
    for memo in _HISTORY_MEMOS:
        memo.clear()


_PARSER_TAG = None


def parser_tag():
    """Names the parser: this file's hash and the interpreter's version. A
    cached parse is reused only under the tag that wrote it."""
    global _PARSER_TAG
    if _PARSER_TAG is None:
        # A hook can execute HEAD:lspec.py with no __file__; its working
        # repository root is then the tool's directory for this read, as
        # required_tooling does.
        tool = globals().get("__file__") or os.path.abspath("lspec.py")
        _PARSER_TAG = (
            file_sha256(tool)[:16] + "-" + f"{sys.version_info[0]}{sys.version_info[1]}"
        )
    return _PARSER_TAG


_SPECS = {}  # git dir -> {"tag": parser tag, "entries": {oid: fields}}
_SPECS_DIRTY = set()  # git dirs with entries to write
_SPECS_USED = {}  # git dir -> oids read or written this process


def spec_cache_path():
    return state_path("specs.marshal")


def spec_store():
    """The parse cache of the current checkout, loaded once per process
    from one file: on Windows each file open costs milliseconds, so one
    file holds every entry. A file written under another parser tag, or
    unreadable, starts empty. Only the blobs a collection build reads go
    in (prefetch_blobs); the history walk's reads are memoized elsewhere
    and would only swell the file."""
    path = spec_cache_path()
    store = _SPECS.get(path)
    if store is None:
        store = {"tag": parser_tag(), "entries": {}}
        try:
            with open(path, "rb") as fh:
                data = marshal.load(fh)
            if (
                isinstance(data, dict)
                and data.get("tag") == parser_tag()
                and isinstance(data.get("entries"), dict)
            ):
                store = data
        except (OSError, ValueError, EOFError, TypeError):
            pass
        _SPECS[path] = store
    return store


def cached_spec(root, oid, path):
    """The Spec for blob OID from the parse cache, or None. A blob is
    content-addressed and the parser is named in the file, so a hit is the
    parse this lspec would produce."""
    fields = spec_store()["entries"].get(oid)
    if not isinstance(fields, dict) or set(fields) != set(Spec.FIELDS):
        return None
    _SPECS_USED.setdefault(spec_cache_path(), set()).add(oid)
    return Spec.from_fields(path, fields)


def store_spec(root, oid, spec):
    """Record SPEC's parse for OID; written out by flush_specs."""
    spec_store()["entries"][oid] = spec.fields()
    _SPECS_USED.setdefault(spec_cache_path(), set()).add(oid)
    _SPECS_DIRTY.add(spec_cache_path())


def flush_specs():
    """Write each parse cache this process added to. Entries no run has
    used are pruned once they outnumber the used ones, so the file tracks
    the checkout's current content rather than everything ever parsed.
    Best effort: the cache is a memo, so a failed write costs a parse next
    time, never a wrong answer. Runs at exit and before the memos drop."""
    for path in list(_SPECS_DIRTY):
        store, used = _SPECS.get(path), _SPECS_USED.get(path, set())
        if store is None:
            continue
        entries = store["entries"]
        if len(entries) > 2 * len(used) + 64:
            store["entries"] = {k: v for k, v in entries.items() if k in used}
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            stale = os.path.join(
                os.path.dirname(path), "specs"
            )  # an earlier per-blob layout
            if os.path.isdir(stale):
                shutil.rmtree(stale, ignore_errors=True)
            fd, tmp = tempfile.mkstemp(prefix=".specs", dir=os.path.dirname(path))
            try:
                with os.fdopen(fd, "wb") as fh:
                    marshal.dump(store, fh)
                os.replace(tmp, path)
            finally:
                with contextlib.suppress(OSError):
                    os.unlink(tmp)
            _SPECS_DIRTY.discard(path)
        except (OSError, ValueError, RuntimeError):
            pass


atexit.register(flush_specs)


def parsed_blob(root, oid, path, keep=False):
    """Spec parsed from blob OID, once per process: a blob is immutable, so
    the same content at HEAD and in the index is one parse. KEEP records
    the parse in the checkout's cache for later invocations — set for the
    candidate's own content (HEAD, the index), not for the history walk."""
    key = (root, oid, repo_rel(path))
    spec = _BLOBS.get(key)
    if spec is None:
        spec = cached_spec(root, oid, path)
        if spec is None:
            spec = Spec(path, git("cat-file", "blob", oid, cwd=root))
            if keep:
                store_spec(root, oid, spec)
        _BLOBS[key] = spec
    return spec


_HEADS = {}  # (root, repository env) -> (ref-file fingerprint, sha)
_HEAD_TREES = {}  # (root, repository env) -> (ref-file fingerprint, tree)


def _common_dir_for_git_dir(gitdir):
    """The common git dir for GITDIR. A linked worktree names it in its
    `commondir` file; a plain repository is its own. GIT_COMMON_DIR overrides
    it, as Git's own resolution does."""
    override = os.environ.get("GIT_COMMON_DIR")
    if override:
        return os.path.abspath(override)
    marker = os.path.join(gitdir, "commondir")
    if os.path.isfile(marker):
        with open(marker, encoding="utf-8") as f:
            target = f.read().strip()
        if target:
            return os.path.abspath(os.path.join(gitdir, target))
    return gitdir


def _head_fingerprint(gitdir):
    """What git rewrites when HEAD moves: HEAD's own text (per worktree), plus
    the stats of the ref and packed-refs files it names (missing files are part
    of the print). A linked worktree keeps HEAD in its own git dir but the
    branch ref it names in the shared common dir."""
    with open(os.path.join(gitdir, "HEAD"), encoding="utf-8") as f:
        head = f.read().strip()
    common = _common_dir_for_git_dir(gitdir)
    watched = [os.path.join(common, "packed-refs")]
    if head.startswith("ref: "):
        ref = head[5:]
        # These ref namespaces are per worktree; every other ref is shared.
        base = (
            gitdir
            if ref.startswith(("refs/bisect/", "refs/worktree/", "refs/rewritten/"))
            else common
        )
        watched.append(os.path.join(base, ref))
    return head, tuple(_stat_fp(w) for w in watched)


def _fast_git_dirs_for(target):
    """Best-effort (gitdir, common) for TARGET without spawning Git: bundled
    facts or cached dirs first, else a cheap .git pointer walk. None when the
    layout cannot be named without discovery, so callers skip memoizing."""
    target = os.path.abspath(target) if target else os.getcwd()
    env = _repo_env_tag()
    facts = _REPO_FACTS.get((target, env))
    if facts is None:
        root = _ROOTS.get((target, env))
        if root:
            facts = _REPO_FACTS.get((os.path.abspath(root), env))
    if facts is not None and facts.get("gitdir") and facts.get("common"):
        return facts["gitdir"], facts["common"]
    gitdir = _GITDIRS.get((target, env))
    if gitdir and os.path.isdir(gitdir):
        return gitdir, _common_dir_for_git_dir(gitdir)
    try:
        env_dir = os.environ.get("GIT_DIR")
        if env_dir:
            d = os.path.abspath(os.path.join(target, env_dir))
        else:
            cur, d = target, None
            while True:
                candidate = os.path.join(cur, ".git")
                if os.path.isdir(candidate):
                    d = candidate
                    break
                if os.path.isfile(candidate):
                    with open(candidate, encoding="utf-8") as f:
                        line = f.read().strip()
                    if not line.startswith("gitdir:"):
                        return None
                    d = os.path.abspath(
                        os.path.join(cur, line[len("gitdir:") :].strip())
                    )
                    break
                parent = os.path.dirname(cur)
                if parent == cur:
                    return None
                cur = parent
        if not d or not os.path.isdir(d):
            return None
        override = os.environ.get("GIT_COMMON_DIR")
        common = (
            os.path.abspath(os.path.join(target, override))
            if override
            else _common_dir_for_git_dir(d)
        )
        return d, common
    except (OSError, UnicodeError, ValueError):
        return None


def _resolution_fingerprint(target):
    """What a per-process mutable-name resolution depends on: HEAD and its
    branch ref, packed-refs, and every loose ref file. Reading these is a few
    filesystem stats, never a Git process; an unreadable or reftable-backed
    layout returns None so the caller does not memoize that answer."""
    try:
        dirs = _fast_git_dirs_for(target)
        if dirs is None:
            return None
        gitdir, common = dirs
        if os.path.lexists(os.path.join(common, "reftable")):
            return None
        head_fp = _head_fingerprint(gitdir)
        refs_parts = []
        for base in dict.fromkeys((common, gitdir)):
            root = os.path.join(base, "refs")
            entries = []
            if os.path.lexists(root):
                if not os.path.isdir(root):
                    return None
                for here, dirs_, files in os.walk(root):
                    dirs_.sort()
                    files.sort()
                    for name in files:
                        path = os.path.join(here, name)
                        entries.append(
                            (os.path.relpath(path, root), _stat_fp(path))
                        )
            refs_parts.append((base, tuple(entries)))
        return (
            head_fp,
            tuple(refs_parts),
            _stat_fp(os.path.join(common, "packed-refs")),
        )
    except (OSError, RuntimeError, ValueError, TypeError):
        return None


def _verify_expression(args):
    """The expression of a recognized `rev-parse --verify` form, or None so
    the caller runs the exact original command instead."""
    if not args or args[0] != "--verify":
        return None
    if len(args) == 2 and args[1] and not args[1].startswith("-"):
        return args[1]
    if (
        len(args) == 3
        and args[1] in ("--quiet", "-q", "--end-of-options")
        and args[2]
    ):
        return args[2]
    return None


def _remember_commit_peel(target, env, oid):
    """Record an immutable full commit id's own ^{commit} peel in the existing
    process map, so later full-oid resolution never repeats Git. Never stored
    persistently and cleared with the discovery memos."""
    if not isinstance(oid, str) or not _FULL_OID_RE.fullmatch(oid):
        return
    expr = oid + "^{commit}"
    if _IMMUTABLE_PEEL_RE.fullmatch(expr):
        key = (target, env, expr)
        _OBJECT_RESOLUTIONS[key] = oid
        _OBJECT_EXISTS[key] = True


def _rev_parse_verify_result(args, cwd=None):
    """`git rev-parse ARGS` for a recognized --verify form, preserving the
    exact CompletedProcess result. Full immutable OID commit/tree peels reuse
    _batch_resolve_objects and _OBJECT_RESOLUTIONS; mutable names, branches
    and short hex names are memoized per process under the repository ref
    fingerprint (never persisted). Only successful, single full-oid answers
    are memoized; misses, errors and malformed output always re-run Git."""
    args = tuple(args)
    expr = _verify_expression(args)
    argv = ["git", "rev-parse", *args]
    if expr is not None and _IMMUTABLE_PEEL_RE.fullmatch(expr):
        got = _batch_resolve_objects([expr], cwd=cwd)
        if got is not None and got.get(expr) is not None:
            return subprocess.CompletedProcess(argv, 0, got[expr] + "\n", "")
    target = os.path.abspath(cwd) if cwd else os.getcwd()
    env = _repo_env_tag()
    fp = _resolution_fingerprint(target) if expr is not None else None
    key = (target, env, fp, args) if fp is not None else None
    if key is not None:
        cached = _MUTABLE_RESOLUTIONS.get(key)
        if cached is not None:
            return subprocess.CompletedProcess(argv, *cached)
    kwargs = {"capture_output": True, "text": True}
    if cwd is not None:
        kwargs["cwd"] = cwd
    r = subprocess.run(["git", "rev-parse", *args], **kwargs)
    if key is not None and r.returncode == 0:
        out = r.stdout.strip()
        if (
            _FULL_OID_RE.fullmatch(out)
            and len(r.stdout.splitlines()) == 1
        ):
            cached = (r.returncode, r.stdout, r.stderr)
            _MUTABLE_RESOLUTIONS[key] = cached
            if expr.endswith("^{commit}"):
                _remember_commit_peel(target, env, out)
            return subprocess.CompletedProcess(argv, *cached)
    return r


def _resolve_commit_oid(expr, cwd=None):
    """Full commit oid for commit expression EXPR, or None when it does not
    resolve. Full immutable peels use the object batch/memo; mutable names use
    the per-process verify memo. A miss is never cached."""
    if not isinstance(expr, str) or not expr:
        return None
    target = os.path.abspath(cwd) if cwd else os.getcwd()
    env = _repo_env_tag()
    if _IMMUTABLE_PEEL_RE.fullmatch(expr):
        cached = _OBJECT_RESOLUTIONS.get((target, env, expr))
        if cached is not None:
            return cached
    if expr == "HEAD^{commit}":
        try:
            oid = head_commit(cwd if cwd is not None else os.getcwd())
        except (RuntimeError, OSError):
            oid = None
        if oid is not None and _FULL_OID_RE.fullmatch(oid):
            _remember_commit_peel(target, env, oid)
            return oid
    r = _rev_parse_verify_result(("--verify", "--quiet", expr), cwd=cwd)
    # Warnings (ambiguous refs) keep the exact original Git path.
    if r.returncode or r.stderr:
        return None
    oid = r.stdout.strip()
    if not _FULL_OID_RE.fullmatch(oid):
        return None
    if expr.endswith("^{commit}"):
        _remember_commit_peel(target, env, oid)
    return oid


def _same_commit_endpoints(a, b, cwd=None):
    """True only when both rev-list endpoints resolve to the same existing
    full commit id; unresolvable or missing operands fall back to Git."""
    if not isinstance(a, str) or not isinstance(b, str) or not a or not b:
        return False
    a_full = bool(_FULL_OID_RE.fullmatch(a))
    b_full = bool(_FULL_OID_RE.fullmatch(b))
    expr_a = a if a.endswith("^{commit}") else a + "^{commit}"
    expr_b = b if b.endswith("^{commit}") else b + "^{commit}"
    oid_a = a if a_full else _resolve_commit_oid(expr_a, cwd=cwd)
    oid_b = b if b_full else _resolve_commit_oid(expr_b, cwd=cwd)
    if oid_a is None or oid_b is None or oid_a != oid_b:
        return False
    if a_full and b_full:
        return _resolve_commit_oid(oid_a + "^{commit}", cwd=cwd) == oid_a
    return True


def _merge_base_is_ancestor(a, b, cwd=None, check=False):
    """`git merge-base --is-ancestor A B` through _merge_base_run. Operands
    that resolve to full commit ids route through the process/persistent
    ancestry cache; two operands resolving to the same existing commit return
    exit 0 without Git. Unresolvable operands fall back to the exact original
    command, preserving missing-object and invalid-operand errors."""
    args = ("merge-base", "--is-ancestor", a, b)
    result = None
    if isinstance(a, str) and isinstance(b, str) and a and b:
        a_full = bool(_FULL_OID_RE.fullmatch(a))
        b_full = bool(_FULL_OID_RE.fullmatch(b))
        expr_a = a if a.endswith("^{commit}") else a + "^{commit}"
        expr_b = b if b.endswith("^{commit}") else b + "^{commit}"
        oid_a = a if a_full else _resolve_commit_oid(expr_a, cwd=cwd)
        oid_b = b if b_full else _resolve_commit_oid(expr_b, cwd=cwd)
        if oid_a is not None and oid_b is not None:
            if oid_a == oid_b:
                if not (a_full and b_full) or (
                    _resolve_commit_oid(oid_a + "^{commit}", cwd=cwd) == oid_a
                ):
                    result = subprocess.CompletedProcess(["git", *args], 0, "", "")
            else:
                result = _merge_base_run(
                    ("merge-base", "--is-ancestor", oid_a, oid_b), cwd=cwd
                )
    if result is None:
        kwargs = {"capture_output": True, "text": True}
        if cwd is not None:
            kwargs["cwd"] = cwd
        result = subprocess.run(["git", *args], **kwargs)
    if check and result.returncode:
        raise ParallelError(
            result.stderr.strip() or f"git {' '.join(args)} failed"
        )
    return result.stdout.strip() if check else result


def head_commit(root):
    """HEAD's full sha, or None when unborn or unreadable. Reused from the
    bundled repository facts while the files git writes on every ref update
    (HEAD, its branch ref, packed-refs) are unchanged; otherwise resolved by
    git once per process as before, so a memo lookup costs a few stats rather
    than a subprocess."""
    env = _repo_env_tag()
    key = (root if root is not None else os.getcwd(), env)
    try:
        fp = _head_fingerprint(git_dir_for(root))
    except (OSError, RuntimeError):
        return commit_sha("HEAD", root, _resolve=True)
    cached = _HEADS.get(key)
    if cached and cached[0] == fp:
        return cached[1]
    target = os.path.abspath(root) if root else os.getcwd()
    facts = _REPO_FACTS.get((target, env))
    if facts is not None and facts.get("head_fp") == fp and facts.get("head"):
        sha = facts["head"]
        _HEADS[key] = (fp, sha)
        return sha
    sha = commit_sha("HEAD", root, _resolve=True)
    _HEADS[key] = (fp, sha)
    return sha


def head_tree(root):
    """HEAD's tree id, reused from the bundled repository facts while the
    files git rewrites on every ref update are unchanged; otherwise resolved by
    git once per process, as `git rev-parse HEAD^{tree}` always was."""
    env = _repo_env_tag()
    key = (root if root is not None else os.getcwd(), env)
    try:
        fp = _head_fingerprint(git_dir_for(root))
    except (OSError, RuntimeError):
        return git("rev-parse", "HEAD^{tree}", cwd=root).strip()
    cached = _HEAD_TREES.get(key)
    if cached and cached[0] == fp:
        return cached[1]
    target = os.path.abspath(root) if root else os.getcwd()
    facts = _REPO_FACTS.get((target, env))
    if facts is not None and facts.get("head_fp") == fp and facts.get("head_tree"):
        tree = facts["head_tree"]
        _HEAD_TREES[key] = (fp, tree)
        return tree
    tree = git("rev-parse", "HEAD^{tree}", cwd=root).strip()
    _HEAD_TREES[key] = (fp, tree)
    return tree


def commit_sha(commit, root, _resolve=False):
    """COMMIT resolved to its full sha, or None when it does not name one.
    A full 40-character hexadecimal object name is immutable and returned as
    is. A shorter hexadecimal name can also be a moving ref name, and symbolic
    names (HEAD, branches, @{...}) move too, so each successful resolution is
    memoized per process under the repository ref fingerprint; none of these
    mutable names is ever persisted. A miss is never cached: unknown stays
    unknown."""
    if _SHA_RE.fullmatch(commit):
        return commit
    if commit == "HEAD" and not _resolve:
        return head_commit(root)
    try:
        r = _rev_parse_verify_result(
            ("--verify", "--quiet", f"{commit}^{{commit}}"), cwd=root
        )
    except OSError:
        return None
    if r.returncode:
        return None
    sha = r.stdout.strip() or None
    if sha is not None and _FULL_OID_RE.fullmatch(sha):
        target = os.path.abspath(root) if root else os.getcwd()
        _remember_commit_peel(target, _repo_env_tag(), sha)
    return sha


def _basis_read_ref(basis, root):
    """The commit to read BASIS from within one call or snapshot. A commit ref
    is resolved once to its full sha so later reads and baseline lookups do not
    repeat `rev-parse`; 'worktree'/'staged' and an unresolved ref keep their
    original value, and callers keep the original basis label in messages."""
    if root is None or basis in ("worktree", "staged"):
        return basis
    resolved = commit_sha(basis, root)
    return resolved if resolved is not None else basis


_TREES = {}  # (root, sha) -> {repo path: (kind, oid)}: one ls-tree per tree
_INDEX = {}  # root -> (index fingerprint, {repo path: oid}): one ls-files per index
_INDEX_RAW = {}  # (root, index fingerprint) -> raw `ls-files -s -z` bytes
_COMMIT_BODIES = {}  # (absolute cwd, sha) -> commit message body
_WRITE_TREES = {}  # (target, env, index path, index fingerprint) -> tree id
_TREE_OBJECTS = {}  # (cache base, env, tree oid) -> parsed raw tree entries
_TREE_LISTINGS = {}  # (cache base, env, tree oid) -> (full listing, file listing)
_TREE_MODE_RE = re.compile(rb"[0-7]{1,6}")
_RAW_TREE_OID_RE = re.compile(rb"(?:[0-9a-f]{40}|[0-9a-f]{64})")


def _tree_cache_base(root=None):
    target = root if root is not None else os.getcwd()
    return os.path.realpath(os.path.abspath(target))


def _git_text_decode(data):
    encoding = (
        locale.getencoding()
        if hasattr(locale, "getencoding")
        else locale.getpreferredencoding(False)
    )
    return data.decode(encoding)


def _immutable_tree_spec(spec):
    """A full 40/64-hex tree id or its commit/tree peel expression only."""
    if not isinstance(spec, str):
        return False
    if spec.endswith("^{tree}"):
        return bool(_FULL_OID_RE.fullmatch(spec[:-7]))
    return bool(_FULL_OID_RE.fullmatch(spec))


def _parse_raw_tree(raw, oid_len):
    """Parse one raw Git tree object strictly; None for malformed bytes.
    Returns entries as (ls-tree mode text, kind, name bytes, oid hex), with
    modes normalized and kinds matching `git ls-tree` (blob/commit/tree)."""
    if oid_len not in (20, 32):
        return None
    entries, pos, size = [], 0, len(raw)
    while pos < size:
        space = raw.find(b" ", pos)
        if space <= pos:
            return None
        mode_raw = raw[pos:space]
        if not _TREE_MODE_RE.fullmatch(mode_raw):
            return None
        mode_int = int(mode_raw, 8)
        if mode_int > 0o177777:
            return None
        nul = raw.find(b"\0", space + 1)
        if nul <= space + 1:
            return None
        name = raw[space + 1 : nul]
        if b"/" in name:
            return None
        pos = nul + 1
        end = pos + oid_len
        if end > size:
            return None
        oid = raw[pos:end].hex()
        pos = end
        if (mode_int & 0o170000) == 0o040000:
            kind = "tree"
        elif mode_int == 0o160000:
            kind = "commit"
        else:
            kind = "blob"
        entries.append((f"{mode_int:06o}", kind, name, oid))
    return entries


def _tree_listing_pair(base, env, tree_oid, extra=None):
    """(full -r -t listing, file -r listing) for TREE_OID from cached raw
    tree objects, or None when a needed tree object or path decode is missing."""
    full, files, active = {}, {}, set()

    def walk(oid, prefix):
        entries = (
            extra[oid]
            if extra is not None and oid in extra
            else _TREE_OBJECTS.get((base, env, oid))
        )
        if entries is None:
            raise KeyError(oid)
        if oid in active:
            raise ValueError("tree cycle")
        active.add(oid)
        try:
            for mode, kind, name, child in entries:
                path = name if not prefix else prefix + b"/" + name
                if kind == "tree":
                    full[_git_text_decode(path)] = ("tree", child)
                    walk(child, path)
                else:
                    full[_git_text_decode(path)] = (kind, child)
                    files[os.fsdecode(path)] = (mode, child)
        finally:
            active.remove(oid)

    try:
        walk(tree_oid, b"")
    except (KeyError, UnicodeDecodeError, RecursionError, ValueError):
        return None
    return full, files


def _tree_listing_from_raw(root, sha):
    """Cached full listing for a full tree id or a commit whose immutable
    peel was warmed, built from raw tree objects; None on miss."""
    if not isinstance(sha, str) or not _FULL_OID_RE.fullmatch(sha):
        return None
    base, env = _tree_cache_base(root), _repo_env_tag()
    target = os.path.abspath(root) if root else os.path.abspath(os.getcwd())
    object_env = _persistent_object_environment(target)

    def find(tree_oid):
        key = (base, env, tree_oid)
        pair = _TREE_LISTINGS.get(key)
        if pair is None:
            pair = _cached_tree_pair(object_env, tree_oid)
            if pair is not None:
                _TREE_LISTINGS[key] = pair
        if pair is not None:
            return pair[0]
        if (base, env, tree_oid) in _TREE_OBJECTS:
            pair = _tree_listing_pair(base, env, tree_oid)
            if pair is not None:
                _remember_tree_pair(object_env, base, env, tree_oid, pair)
                return pair[0]
        return None

    listing = find(sha)
    if listing is not None:
        return listing
    for lookup in dict.fromkeys((target, base)):
        tree_oid = _OBJECT_RESOLUTIONS.get((lookup, env, sha + "^{tree}"))
        if tree_oid:
            listing = find(tree_oid)
            if listing is not None:
                return listing
    tree_oid = _cached_object_peel(object_env, env, target, sha + "^{tree}")
    if tree_oid:
        listing = find(tree_oid)
        if listing is not None:
            return listing
    return None


def _prefetch_tree_listings(specs, cwd=None):
    """Warm full and file listings for at least three uncached immutable tree
    specs with one `rev-list --objects --filter=object:type=tree` walk and one
    `cat-file --batch` pass. Responses are parsed strictly; any failure or
    malformed response leaves caches unchanged so callers keep the exact
    `ls-tree` fallback. Only full 40/64-hex tree ids and their ^{tree} peels are
    accepted; mutable refs, short names and symbolic names are never batched.
    """
    order = list(dict.fromkeys(spec for spec in specs if spec))
    if not order or any(not _immutable_tree_spec(spec) for spec in order):
        return False
    target = os.path.abspath(cwd) if cwd else os.getcwd()
    env = _repo_env_tag()
    base = _tree_cache_base(target)
    object_env = _persistent_object_environment(target)
    todo = []
    for spec in order:
        tree_oid = None
        if _FULL_OID_RE.fullmatch(spec):
            tree_oid = spec
        elif _immutable_tree_spec(spec):
            for lookup in dict.fromkeys((target, base)):
                tree_oid = _OBJECT_RESOLUTIONS.get((lookup, env, spec))
                if tree_oid:
                    break
            if tree_oid is None:
                tree_oid = _cached_object_peel(object_env, env, target, spec)
        if tree_oid is not None:
            key = (base, env, tree_oid)
            if key in _TREE_LISTINGS:
                continue
            if key in _TREE_OBJECTS:
                pair = _tree_listing_pair(base, env, tree_oid)
                if pair is not None:
                    _remember_tree_pair(object_env, base, env, tree_oid, pair)
                    continue
            pair = _cached_tree_pair(object_env, tree_oid)
            if pair is not None:
                _TREE_LISTINGS[key] = pair
                continue
        todo.append(spec)
    if not todo:
        return True
    if len(todo) < 3:
        return False
    try:
        r = subprocess.run(
            [
                "git",
                "rev-list",
                "--objects",
                "--no-walk",
                "--filter=object:type=tree",
                "-z",
                *todo,
            ],
            cwd=cwd,
            capture_output=True,
            check=False,
        )
    except OSError:
        return False
    if r.returncode:
        return False
    tokens = r.stdout.split(b"\0")
    if tokens and tokens[-1] == b"":
        tokens.pop()
    rev_oids, root_oids = set(), set()
    i = 0
    while i < len(tokens):
        token = tokens[i]
        i += 1
        if not _RAW_TREE_OID_RE.fullmatch(token):
            return False
        oid = token.decode("ascii")
        rev_oids.add(oid)
        if i < len(tokens) and tokens[i].startswith(b"path="):
            i += 1
        else:
            root_oids.add(oid)
    if not rev_oids:
        return False
    inputs = list(todo)
    for oid in sorted(rev_oids - root_oids):
        if oid not in inputs and (base, env, oid) not in _TREE_OBJECTS:
            inputs.append(oid)
    try:
        c = subprocess.run(
            ["git", "cat-file", "--batch"],
            cwd=cwd,
            input="".join(name + "\n" for name in inputs).encode("ascii"),
            capture_output=True,
            check=False,
        )
    except OSError:
        return False
    if c.returncode:
        return False
    out, pos, parsed, spec_roots = c.stdout, 0, {}, {}
    for idx, name in enumerate(inputs):
        nl = out.find(b"\n", pos)
        if nl < 0:
            return False
        header = out[pos:nl].split(b" ")
        pos = nl + 1
        if len(header) != 3:
            return False
        oid_b, kind_b, size_b = header
        if (
            kind_b != b"tree"
            or not _RAW_TREE_OID_RE.fullmatch(oid_b)
            or not size_b.isdigit()
        ):
            return False
        end = pos + int(size_b)
        if end >= len(out) or out[end : end + 1] != b"\n":
            return False
        oid = oid_b.decode("ascii")
        if idx < len(todo):
            if _FULL_OID_RE.fullmatch(name) and oid != name:
                return False
            spec_roots[name] = oid
        elif oid != name:
            return False
        entries = _parse_raw_tree(out[pos:end], len(oid) // 2)
        if entries is None:
            return False
        if any(
            len(child) != len(oid) for _, kind, _, child in entries if kind == "tree"
        ):
            return False
        parsed[oid] = entries
        pos = end + 1
    if pos != len(out):
        return False
    listings, built = {}, {}
    for root_oid in spec_roots.values():
        if root_oid not in built:
            built[root_oid] = _tree_listing_pair(base, env, root_oid, parsed)
        pair = built[root_oid]
        if pair is None:
            return False
        listings[root_oid] = pair
    for oid, entries in parsed.items():
        _TREE_OBJECTS[(base, env, oid)] = entries
    for oid, pair in listings.items():
        _remember_tree_pair(object_env, base, env, oid, pair)
    for spec, root_oid in spec_roots.items():
        if spec.endswith("^{tree}") and _FULL_OID_RE.fullmatch(spec[:-7]):
            for lookup in dict.fromkeys((target, base)):
                _OBJECT_RESOLUTIONS[(lookup, env, spec)] = root_oid
                _OBJECT_EXISTS[(lookup, env, spec)] = True
            _store_object_peel(object_env, spec, root_oid)
    return True


def tree_listing(root, commit):
    """Every entry of COMMIT's tree, from one `git ls-tree -r -t`; trees and
    submodule commits are kept so a non-file path is told from an absent one."""
    sha = commit_sha(commit, root)
    key = (root, sha)
    if sha and key in _TREES:
        return _TREES[key]
    persistable = (
        isinstance(commit, str)
        and bool(_FULL_OID_RE.fullmatch(commit))
        and sha == commit
    )
    object_env = _persistent_object_environment(root) if persistable else None
    if sha:
        cached = _tree_listing_from_raw(root, sha)
        if cached is not None:
            listing = dict(cached)
            _TREES[key] = listing
            if object_env is not None:
                _store_tree_listing(object_env, sha, listing)
            return listing
    if sha and object_env is not None:
        cached = _cached_tree_listing(object_env, sha)
        if cached is not None:
            _TREES[key] = cached
            return cached
    listing = {}
    for entry in git(
        "ls-tree", "-r", "-t", "-z", "--full-tree", commit, cwd=root
    ).split("\0"):
        if not entry:
            continue
        header, _, name = entry.partition("\t")
        mode, kind, oid = header.split()
        listing[name] = (kind, oid)
    if sha:
        _TREES[key] = listing
        if object_env is not None:
            _store_tree_listing(object_env, sha, listing)
    return listing


def _index_file_path(target):
    """The exact index file path for TARGET: GIT_INDEX_FILE as Git resolves
    it (relative to TARGET when relative), or the git dir's index otherwise.
    None when GIT_INDEX_FILE is set but empty."""
    value = os.environ.get("GIT_INDEX_FILE")
    if value is not None:
        if not value:
            return None
        return os.path.abspath(os.path.join(target, value))
    return os.path.abspath(os.path.join(git_dir_for(target), "index"))


def _write_tree_key(target):
    """Memo key and index fingerprint for a `git write-tree` run at TARGET,
    naming the actual index path (GIT_INDEX_FILE and linked worktrees included).
    GIT_INDEX_FILE is used directly, relative to TARGET, and otherwise the
    memoized git_dir_for() names the index without another `--git-path index`
    or config discovery; an unresolvable path yields fingerprint None, so the
    caller runs git without caching."""
    env = _repo_env_tag()
    try:
        index = _index_file_path(target)
    except (OSError, RuntimeError):
        return (target, env, None, None), None
    if index is None:
        return (target, env, None, None), None
    fingerprint = _stat_fp(index)
    return (target, env, index, fingerprint), fingerprint


def write_tree_cached(target, run):
    """A successful `git write-tree` result for TARGET, memoized per process
    under the target, repository environment and actual index path and
    fingerprint. RUN performs the git call with its caller's exception behavior;
    a failure is never cached. L2 is the bounded write_trees section of
    merge.json under the persistent object-environment identity, exact index
    path and index fingerprint. `git write-tree` can refresh the index
    cache-tree on a first call, changing the fingerprint; the successful tree
    is stored under both the pre-call and the observed post-call fingerprint so
    a following process with the refreshed index reuses it."""
    target = os.path.abspath(target) if target else os.getcwd()
    key, fingerprint = _write_tree_key(target)
    cached = _WRITE_TREES.get(key)
    if cached is not None and fingerprint is not None:
        return cached
    index_path, env = key[2], key[1]
    object_env = None
    if fingerprint is not None and index_path is not None:
        object_env = _persistent_object_environment(target)
        if object_env is not None:
            persisted = _cached_write_tree(object_env, index_path, fingerprint)
            if persisted is not None:
                _WRITE_TREES[key] = persisted
                return persisted
    tree = run().strip()
    if fingerprint is None or index_path is None:
        return tree
    if not _FULL_OID_RE.fullmatch(tree):
        return tree
    _WRITE_TREES[key] = tree
    if object_env is not None:
        _store_write_tree(object_env, index_path, fingerprint, tree)
    post_fingerprint = _stat_fp(index_path)
    if post_fingerprint is not None and post_fingerprint != fingerprint:
        post_key = (target, env, index_path, post_fingerprint)
        _WRITE_TREES[post_key] = tree
        if object_env is not None:
            _store_write_tree(object_env, index_path, post_fingerprint, tree)
    return tree


def index_bytes(root):
    """The index stage entries as `git ls-files -s -z --full-name` prints
    them, read once per index file (identity from its stat) and shared by the
    parsed listing and the receipt digest. L2 is the bounded index_raw section
    of merge.json, keyed by the persistent object-environment identity, exact
    index path and index fingerprint; a successful read is stored only when the
    index fingerprint is unchanged before and after Git reads it. Returns (raw
    bytes, fingerprint)."""
    target = os.path.abspath(root) if root else os.getcwd()
    index = _index_file_path(target)
    fingerprint = _stat_fp(index) if index is not None else None
    memo_key = (target, index, fingerprint)
    if fingerprint is not None:
        cached = _INDEX_RAW.get(memo_key)
        if cached is not None:
            return cached, fingerprint
    object_env = None
    if fingerprint is not None and index is not None:
        object_env = _persistent_object_environment(target)
        if object_env is not None:
            persisted = _cached_index_raw(object_env, index, fingerprint)
            if persisted is not None:
                _INDEX_RAW[memo_key] = persisted
                return persisted, fingerprint
    r = subprocess.run(
        ["git", "ls-files", "-s", "-z", "--full-name"],
        capture_output=True,
        env=dict(os.environ, GIT_OPTIONAL_LOCKS="0"),
        cwd=root,
    )
    if r.returncode:
        raise RuntimeError(
            r.stderr.decode(errors="replace").strip() or "cannot read the index"
        )
    if fingerprint is not None and index is not None:
        if _stat_fp(index) == fingerprint:
            _INDEX_RAW[memo_key] = r.stdout
            if object_env is not None:
                _store_index_raw(object_env, index, fingerprint, r.stdout)
    return r.stdout, fingerprint


def index_listing(root):
    """Stage-0 entries of the index, from one `git ls-files -s`, re-read when
    the index file changes (git rewrites it on every add)."""
    raw, fingerprint = index_bytes(root)
    cached = _INDEX.get(root)
    if cached and cached[0] == fingerprint and fingerprint is not None:
        return cached[1]
    listing = {}
    for entry in io.TextIOWrapper(io.BytesIO(raw)).read().split("\0"):
        if not entry:
            continue
        meta, _, name = entry.partition("\t")
        mode, oid, stage = meta.split()
        if stage == "0":
            listing[name] = oid
    _INDEX[root] = (fingerprint, listing)
    return listing


def prefetch_blobs(root, wanted):
    """Parse every (oid, path) in WANTED not yet parsed, reading the blobs
    through one `git cat-file --batch`, or reusing raw bytes already read for
    the same repository and object environment by the parallel disposition
    path. Decoded as git() decodes: the platform text codec with universal
    newlines, so a spec's text is the same bytes-to-str whichever path read it."""
    base = _blob_cache_base(root)
    todo = []
    for oid, path in wanted:
        key = (root, oid, repo_rel(path))
        if key in _BLOBS:
            continue
        spec = cached_spec(root, oid, path)
        if spec is not None:
            _BLOBS[key] = spec
            continue
        raw = _PAR_BLOBS.get(_blob_cache_key(base, oid))
        if raw is not None:
            text = io.TextIOWrapper(io.BytesIO(raw)).read()
            spec = _BLOBS[key] = Spec(path, text)
            store_spec(root, oid, spec)
            continue
        todo.append((oid, path))
    if not todo:
        return
    r = subprocess.run(
        ["git", "cat-file", "--batch"],
        cwd=root,
        check=False,
        input="".join(oid + "\n" for oid, _ in todo).encode("ascii"),
        capture_output=True,
    )
    if r.returncode:
        raise RuntimeError(
            r.stderr.decode(errors="replace").strip() or "git cat-file --batch failed"
        )
    out, pos = r.stdout, 0
    for oid, path in todo:
        nl = out.index(b"\n", pos)
        header = out[pos:nl].decode("ascii").split()
        pos = nl + 1
        if len(header) < 3:
            raise RuntimeError(f"cannot read blob {oid}: {' '.join(header)}")
        size = int(header[2])
        data = out[pos : pos + size]
        text = io.TextIOWrapper(io.BytesIO(data)).read()
        pos += size + 1
        if len(data) == size:
            _PAR_BLOBS[_blob_cache_key(base, oid)] = data
        spec = _BLOBS[(root, oid, repo_rel(path))] = Spec(path, text)
        store_spec(root, oid, spec)


_DIFFS = (
    {}
)  # (root, index fingerprint, head) -> {"names": [...], "hunks": {path: text}}


def _candidate_key(root):
    index_listing(root)  # refresh the index fingerprint
    return (root, _INDEX[root][0], head_commit(root))


def _parse_staged_fused(out):
    """Split combined `git diff --cached --raw -z --patch` output into the
    name-only paths (raw rename/copy destinations), the patch text and each
    rename/copy destination's source path."""
    if not out:
        return [], "", {}
    raw, sep, patch = out.partition("\0\0")
    if not sep:
        raw, patch = out, ""
    tokens = raw.split("\0") if raw else []
    names, renames = [], {}
    i = 0
    while i < len(tokens):
        head = tokens[i]
        i += 1
        if not head:
            continue
        status = head.split()[-1]
        if status[:1] in ("R", "C"):
            old, new = tokens[i], tokens[i + 1]
            i += 2
            names.append(new)
            renames[new] = old
        else:
            names.append(tokens[i])
            i += 1
    return names, patch, renames


def _staged_query(root):
    """One combined raw+U0 patch git diff per candidate (index, HEAD) in a
    process. The patch is parsed lazily so a names-only caller launches no
    fallback, while a later hunks caller reuses this output."""
    key = _candidate_key(root)
    memo = _DIFFS.setdefault(key, {})
    if "names" not in memo:
        out = git(
            "-c",
            "core.quotepath=false",
            "diff",
            "--cached",
            "--raw",
            "-z",
            "--patch",
            "-U0",
            "--no-color",
            "HEAD",
            cwd=root,
        )
        names, patch, renames = _parse_staged_fused(out)
        memo["names"] = names
        memo["patch"] = patch
        memo["renames"] = renames
    return memo


def _staged_hunks(root, memo):
    """Per-file U0 diff text from the fused patch, with the existing per-file
    fallback for unmatched headers; memoized per candidate."""
    if "hunks" in memo:
        return memo["hunks"]
    names = memo["names"]
    patch = memo.get("patch", "")
    renames = memo.get("renames", {})
    headers = {f"diff --git a/{n} b/{n}": n for n in names if not n.startswith(":")}
    hunks, current, patch_headers = {}, None, []
    for line in patch.splitlines(keepends=True):
        if line.startswith("diff --git "):
            header = line.rstrip("\n")
            patch_headers.append(header)
            current = headers.get(header)  # a quoted name: unmatched
            if current is not None:
                hunks[current] = ""
            continue
        if current is not None:
            hunks[current] += line
    name_set = set(names)
    # The baseline whole-repo pathspec holds only name-only destinations, so
    # when a rename/copy source is absent Git describes the destination as a
    # new file whose header matches. Reproduce those in one bounded diff.
    rename_only = []
    for n in names:  # unmatched headers: read that file alone
        if n in hunks:
            continue
        old = renames.get(n)
        if old is not None and old not in name_set and not n.startswith(":"):
            if any(
                h.startswith("diff --git ") and h.endswith(" b/" + n)
                for h in patch_headers
            ):
                rename_only.append(n)
                continue
        hunks[n] = git(
            "diff", "--cached", "-U0", "--no-color", "HEAD", "--", n, cwd=root
        )
    if rename_only:
        out = git(
            "-c",
            "core.quotepath=false",
            "diff",
            "--cached",
            "-U0",
            "--no-color",
            "HEAD",
            "--",
            *rename_only,
            cwd=root,
        )
        new_headers = {f"diff --git a/{n} b/{n}": n for n in rename_only}
        current = None
        for line in out.splitlines(keepends=True):
            if line.startswith("diff --git "):
                current = new_headers.get(line.rstrip("\n"))
                if current is not None:
                    hunks[current] = ""
                continue
            if current is not None:
                hunks[current] += line
        for n in rename_only:
            if n not in hunks:
                hunks[n] = git(
                    "diff", "--cached", "-U0", "--no-color", "HEAD", "--", n, cwd=root
                )
    memo["hunks"] = hunks
    memo.pop("patch", None)
    memo.pop("renames", None)
    return hunks


def staged_names(root):
    """Repo-relative paths the index changes against HEAD, listed once per
    (index, HEAD) in a process."""
    return list(_staged_query(root)["names"])


def staged_hunks(root, paths):
    """{repo path: unified diff (-U0) of the index against HEAD} for PATHS,
    produced from the one combined diff per (index, HEAD) and split per file; a
    path without changes maps to ""."""
    hunks = _staged_hunks(root, _staged_query(root))
    return {p: hunks.get(p, "") for p in paths}


def file_at(commit, path):
    """Spec at COMMIT, None for proven absence; raise for unavailable evidence."""
    root = repo_root()
    if root is None:
        raise HistoryUnavailable("not a git checkout")
    sha = commit_sha(commit, root)
    key = (root, sha, repo_rel(path))
    if sha and key in _FILES:
        return _FILES[key]
    try:
        # The tree listing establishes absence separately from a failed object read.
        entry = tree_listing(root, commit).get(repo_rel(path))
        if entry is None:
            spec = None
        else:
            kind, oid = entry
            if kind != "blob":
                raise HistoryUnavailable(f"{commit}:{repo_rel(path)} is not a file")
            spec = parsed_blob(
                root, oid, path, keep=sha is not None and sha == head_commit(root)
            )
    except HistoryUnavailable:
        raise
    except (RuntimeError, OSError) as e:
        raise HistoryUnavailable(f"cannot read {commit}:{repo_rel(path)}: {e}") from e
    if sha:
        _FILES[key] = spec
    return spec


def file_staged(path):
    """Spec as staged in the index (stage 0), None if absent from it."""
    root = repo_root()
    if root is None:
        raise HistoryUnavailable("not a git checkout")
    try:
        oid = index_listing(root).get(repo_rel(path))
        if oid is None:
            return None
        return parsed_blob(root, oid, path, keep=True)
    except (RuntimeError, OSError) as e:
        raise HistoryUnavailable(f"cannot read staged {repo_rel(path)}: {e}") from e


def spec_at_basis(path, basis, label=None):
    """Spec at BASIS: a commit ref, or 'staged' for the index (hook basis).
    LABEL, when given, keeps the caller's basis name in errors."""
    if basis == "staged":
        return file_staged(path)
    try:
        return file_at(basis, path)
    except HistoryUnavailable as e:
        relabeled = _relabel_history_error(e, basis, basis if label is None else label)
        if relabeled is e:
            raise
        raise relabeled from e


def exists_at(path, basis):
    """Existence of PATH at BASIS ('staged' or a commit ref) from index/tree
    metadata alone — no blob read, so a binary link target cannot crash the
    check. Contents are parsed only when they are actually needed."""
    root = repo_root()
    if root is None:
        raise HistoryUnavailable("not a git checkout")
    rr = repo_rel(path)
    if basis == "staged":
        return rr in index_listing(root)
    entry = tree_listing(root, basis).get(rr)
    return entry is not None and entry[0] == "blob"


_SHORT_HEADS = {}  # (root/cwd, repository env, HEAD fingerprint) -> short sha


def short_head(root=None):
    """HEAD abbreviated as `git rev-parse --short HEAD` names it, memoized per
    process under HEAD's fingerprint and reused from the bundled repository
    facts while that fingerprint matches. A failed read is not cached."""
    env = _repo_env_tag()
    base = root if root is not None else os.getcwd()
    try:
        fp = _head_fingerprint(git_dir_for(root))
    except (OSError, RuntimeError):
        fp = None
    key = (base, env, fp)
    if fp is not None and key in _SHORT_HEADS:
        return _SHORT_HEADS[key]
    if fp is not None:
        target = os.path.abspath(root) if root else os.getcwd()
        facts = _REPO_FACTS.get((target, env))
        if facts is not None and facts.get("head_fp") == fp and facts.get("short"):
            short = facts["short"]
            _SHORT_HEADS[key] = short
            return short
    head = git("rev-parse", "--short", "HEAD", cwd=root).strip()
    if fp is not None:
        _SHORT_HEADS[key] = head
    return head


def _status_git_info(root):
    """(gitdir, common) for ROOT's status fingerprint without a Git process:
    existing discovery facts first, then the worktree's own .git entry. None
    when no safe answer is available (callers keep their direct status query)."""
    target = os.path.abspath(root)
    env = _repo_env_tag()
    facts = _REPO_FACTS.get((target, env))
    if facts is not None and facts.get("gitdir") and facts.get("common"):
        return facts["gitdir"], facts["common"]
    gitdir = _GITDIRS.get((target, env))
    if gitdir:
        return gitdir, _common_dir_for_git_dir(gitdir)
    env_gitdir = os.environ.get("GIT_DIR")
    if env_gitdir:
        if not os.path.isabs(env_gitdir):
            return None
        gitdir = os.path.abspath(env_gitdir)
        return gitdir, _common_dir_for_git_dir(gitdir)
    dotgit = os.path.join(target, ".git")
    if os.path.isdir(dotgit):
        gitdir = os.path.abspath(dotgit)
    elif os.path.isfile(dotgit):
        try:
            with open(dotgit, encoding="utf-8") as f:
                marker = f.read().strip()
        except OSError:
            return None
        if not marker.startswith("gitdir:"):
            return None
        value = marker[len("gitdir:") :].strip()
        if not value:
            return None
        gitdir = os.path.abspath(os.path.join(target, value))
    else:
        return None
    return gitdir, _common_dir_for_git_dir(gitdir)


def _status_fingerprint(root):
    """What a status snapshot is valid under: env, HEAD, index stat and
    watched config files. None when any piece cannot be named without a Git
    process (callers then query directly). Worktree changes are covered by
    explicit forget_status() calls from lspec writes and git mutations."""
    target = os.path.abspath(root)
    cwd = os.path.abspath(os.getcwd())
    for name in ("GIT_DIR", "GIT_COMMON_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
        value = os.environ.get(name)
        if value and not os.path.isabs(value) and cwd != target:
            return None
    info = _status_git_info(target)
    if info is None:
        return None
    gitdir, common = info
    try:
        head_fp = _head_fingerprint(gitdir)
    except (OSError, RuntimeError):
        return None
    env_index = os.environ.get("GIT_INDEX_FILE")
    if env_index is not None:
        if not env_index:
            return None
        if os.path.isabs(env_index):
            index = os.path.abspath(env_index)
        else:
            if cwd != target:
                return None
            index = os.path.abspath(os.path.join(target, env_index))
    else:
        index = os.path.join(gitdir, "index")
    config_fp = _config_watch_fingerprint(gitdir, common)
    if config_fp is None:
        return None
    return (_repo_env_tag(), head_fp, index, _stat_fp(index), config_fp)


def _parse_status_z(out):
    """Raw porcelain v1 -z entries as (x, y, path, old-or-None)."""
    tokens = out.split("\0")
    raw = []
    i = 0
    while i < len(tokens):
        entry = tokens[i]
        i += 1
        if not entry:
            continue
        x = entry[0]
        y = entry[1] if len(entry) > 1 else " "
        path = entry[3:] if len(entry) > 3 else ""
        old = None
        if (x in "RC" or y in "RC") and i < len(tokens):
            old = tokens[i]
            i += 1
        raw.append((x, y, path, old))
    return raw


def _status_changes(raw):
    """working_changes() view from parsed raw entries, preserving exactly the
    old parser's category/order/original-path semantics."""
    changes = []
    for x, y, path, old in raw:
        if x == "?":
            changes.append(("untracked", path, None))
            continue
        if x != " ":
            changes.append(("staged", path, old))
        if y != " ":
            changes.append(("unstaged", path, old))
    return changes


def _status_untracked_hidden():
    """True/False when the existing in-process config snapshot can answer
    whether status.showUntrackedFiles=no withholds untracked entries from the
    default status view; None when no current snapshot is available so callers
    fall back to the direct git status query instead of starting a config
    process. The explicit --untracked-files=all view keeps untracked entries."""
    snap = _CONFIG_SNAP
    if snap is None:
        return None
    try:
        if (
            snap.get("cwd") != os.getcwd()
            or snap.get("env") != _repo_env_tag()
            or not all(
                _stat_fp(path) == fp for path, fp in snap.get("files", ())
            )
        ):
            return None
        value = snap["values"].get(_config_key("status.showUntrackedFiles"), "")
    except (OSError, RuntimeError, TypeError, KeyError, AttributeError):
        return None
    if not isinstance(value, str):
        return None
    return value.strip().lower() == "no"


def _status_dirty(raw):
    if not raw:
        return False
    if any(x != "?" for x, _, _, _ in raw):
        return True
    hidden = _status_untracked_hidden()
    if hidden is None:
        return None
    return not hidden


def _status_run(args, cwd=None, check=True):
    """Run a read-only status query without letting Git write back the index
    read-only; the arguments and output match git() exactly."""
    r = subprocess.run(
        ["git", "status", *args],
        capture_output=True,
        text=True,
        env=dict(os.environ, GIT_OPTIONAL_LOCKS="0"),
        cwd=cwd,
        check=False,
    )
    if check and r.returncode:
        raise RuntimeError(r.stderr.strip() or f"git status {' '.join(args)} failed")
    return r.stdout


def _status_snapshot(root):
    """One repo-wide `status --porcelain=v1 --untracked-files=all -z` per root,
    env and state fingerprint; None when a safe fingerprint cannot be built so
    callers keep their direct query. Explicit invalidation after lspec writes,
    git mutations and forget_discovery/history clears it, as do HEAD, index,
    config or environment changes."""
    target = os.path.abspath(root) if root else os.path.abspath(os.getcwd())
    env = _repo_env_tag()
    key = (target, env)
    fp = _status_fingerprint(target)
    if fp is None:
        return None
    cached = _STATUS_MEMO.get(key)
    if cached is not None and cached.get("fp") == fp:
        return cached
    out = _status_run(
        ("--porcelain=v1", "--untracked-files=all", "-z"), cwd=root
    )
    raw = _parse_status_z(out)
    post = _status_fingerprint(target)
    if post == fp:
        _STATUS_MEMO[key] = {"fp": fp, "raw": raw}
    else:
        _STATUS_MEMO.pop(key, None)
    return {"fp": fp, "raw": raw}


def _scoped_status_paths(raw, root, rels):
    """Root-relative paths the scoped porcelain query would report for RELS,
    derived from RAW; None when an exact derivation is unsafe (then callers run
    the scoped query)."""
    if not rels:
        return None
    if any("C" in (x + y) for x, y, _, _ in raw):
        return None
    cwd_abs = os.path.abspath(os.getcwd())
    root_abs = os.path.abspath(root)
    targets = []
    for rel_path in rels:
        if not isinstance(rel_path, str) or not rel_path:
            return None
        if (
            rel_path.startswith(":")
            or any(ch in rel_path for ch in "*?[\\\0\n")
            or os.path.isabs(rel_path)
            or rel_path in (".", "..")
            or rel_path.startswith("../")
        ):
            return None
        abs_target = os.path.normpath(
            os.path.join(cwd_abs, rel_path.replace("/", os.sep))
        )
        if os.path.isdir(abs_target):
            return None
        try:
            rel_root = os.path.relpath(abs_target, root_abs)
        except ValueError:
            return None
        if rel_root in (".", os.pardir) or rel_root.startswith(os.pardir + os.sep):
            return None
        targets.append(rel_root.replace(os.sep, "/"))

    def matches(path):
        return any(path == t or path.startswith(t + "/") for t in targets)

    hide_untracked = None
    out = set()
    for x, y, path, old in raw:
        if x == "?":
            if not matches(path):
                continue
            if hide_untracked is None:
                hide_untracked = _status_untracked_hidden()
                if hide_untracked is None:
                    return None
            if hide_untracked:
                continue
            out.add(path)
            continue
        if matches(path):
            out.add(path)
        if "R" in (x, y) and old and matches(old):
            out.add(old)
    return out


def stamp(staged=False):
    root = repo_root()
    if root is None:
        return "basis: not a git checkout", False
    try:
        head = short_head(root)
    except (RuntimeError, OSError):
        return "basis: no commits yet", False
    try:
        if staged:
            # The hook checks the staged tree itself; "differs from HEAD" is
            # the commit's whole point, so the uncommitted flag would cry wolf.
            return f"basis {head} (staged tree)", False
        # Repo-wide: unfinished implementation work anywhere is part of the
        # basis story. Dependency-dirty tracking stays collection-scoped
        # (uncommitted()); an unrelated dirty file never manufactures debt.
        snap = _status_snapshot(root)
        dirty = None
        if snap is not None:
            dirty = _status_dirty(snap["raw"])
        if dirty is None:
            dirty = bool(_status_run(("--porcelain",)).strip())
        return f"basis {head}" + (" + uncommitted changes" if dirty else ""), dirty
    except (RuntimeError, OSError):
        return f"basis {head}", False


def require_commit(base):
    """BASE must name a real commit, or diffs silently become all-ADDED noise."""
    try:
        r = _rev_parse_verify_result(
            ("--verify", "--quiet", f"{base}^{{commit}}")
        )
        return r.returncode == 0
    except OSError:
        return False


def uncommitted(rels):
    """-> (stamp line, set of canonical paths with uncommitted changes).
    The stamp is repo-wide; the path set is scoped to RELS (collection files)
    so only a dirty collection file can flag dependency debt. Porcelain paths
    are repo-root-relative; resolve them against the root so running from a
    subdirectory flags the same paths."""
    line, dirty = stamp()
    paths = set()
    if dirty:
        root = repo_root() or os.getcwd()
        snap = _status_snapshot(root)
        derived = (
            _scoped_status_paths(snap["raw"], root, rels)
            if snap is not None
            else None
        )
        if derived is not None:
            for path in derived:
                paths.add(canon(os.path.join(root, path)))
        else:
            entries = iter(
                _status_run(
                    ("--porcelain=v1", "-z", "--", *rels), check=False
                ).split("\0")
            )
            for entry in entries:
                if not entry:
                    continue
                paths.add(canon(os.path.join(root, entry[3:])))
                if "R" in entry[:2] or "C" in entry[:2]:
                    old = next(entries, "")
                    if old:
                        paths.add(canon(os.path.join(root, old)))
    return line, paths


_SHALLOW = {}  # root -> (shallow file path, fingerprint, boundaries)


def shallow_boundaries(root):
    """The shallow-clone boundary commits (grafted roots), empty when complete.
    Git keeps them in the `shallow` file; its path comes from the bundled
    repository facts when available and is otherwise asked once per process,
    and the set is re-read only when that file's fingerprint changes."""
    cached = _SHALLOW.get(root)
    if cached is None:
        target = os.path.abspath(root) if root else os.getcwd()
        facts = _repo_facts(target)
        if facts is not None:
            shallow_path = facts["shallow_path"]
        else:
            shallow_path = git("rev-parse", "--git-path", "shallow", cwd=root).strip()
            if not os.path.isabs(shallow_path):
                shallow_path = os.path.join(root, shallow_path)
        cached = (shallow_path, object(), set())
    shallow_path, fingerprint, boundaries = cached
    try:
        st = os.stat(shallow_path)
        now = (st.st_mtime_ns, st.st_size)
    except FileNotFoundError:
        now = None
    if now != fingerprint:
        if now is None:
            boundaries = set()
        else:
            with open(shallow_path, encoding="ascii") as fh:
                boundaries = set(fh.read().split())
        _SHALLOW[root] = (shallow_path, now, boundaries)
    return set(boundaries)


def lineage_floor(root, a_path, revision="HEAD"):
    """The newest commit whose SUBJECT types `seed:` and touches A_PATH — a
    deliberate lineage boundary, so a re-instantiation under a reused filename
    inherits neither a prior lineage's introductions nor its reviews. A body
    line can never type a commit. None when the lineage has no seed."""
    head = commit_sha(revision, root)
    key = (root, head, repo_rel(a_path))
    if head and key in _FLOORS:
        return _FLOORS[key]
    floor = None
    for line in git(
        "log", "--format=%H%x00%s", revision, "--", repo_rel(a_path), cwd=root
    ).splitlines():
        sha, _, subject = line.partition("\x00")
        if subject_type(subject, "seed") is not None:
            floor = sha
            break
    if head:
        _FLOORS[key] = floor
    return floor


def recorded_review(root, name, floor, boundaries, revision="HEAD"):
    """-> (sha, how) of the newest review event naming NAME in this lineage,
    or None. Raises HistoryIncomplete when a shallow boundary after the
    candidate could hide a newer review."""
    for sha, named in review_log(root, revision):
        if name not in named:
            continue
        if floor and sha != floor:
            if (
                isinstance(sha, str)
                and isinstance(floor, str)
                and _FULL_OID_RE.fullmatch(sha)
                and _FULL_OID_RE.fullmatch(floor)
            ):
                ancestor = _merge_base_run(
                    ("merge-base", "--is-ancestor", sha, floor), cwd=root
                )
            else:
                ancestor = subprocess.run(
                    ["git", "merge-base", "--is-ancestor", sha, floor],
                    cwd=root,
                    check=False,
                )
            if ancestor.returncode == 0:
                continue  # a prior lineage's review: not a baseline
        after = (
            set()
            if _same_commit_endpoints(revision, sha, cwd=root)
            else set(git("rev-list", revision, "^" + sha, cwd=root).split())
        )
        if boundaries & after:
            raise HistoryIncomplete("shallow clone")
        return sha, named[name]
    return None


def has_edge(spec, src, hrefs):
    """The edge itself: element SRC carrying a depends-on link to one of HREFS."""
    return spec is not None and any(
        is_dep(l) and l["src"] == src and l["href"] in hrefs for l in spec.links
    )


def target_text_at(commit, a_path, link_href):
    """Target claim signature at COMMIT, None when the target is absent."""
    tp, fr = resolve(a_path, link_href)
    if fr is None:
        return None
    tspec = file_at(commit, tp or a_path)
    return tspec.sig(fr) if tspec is not None and fr in tspec.elems else None


def edge_introduction(root, a_path, src, href, floor, revision="HEAD"):
    """The commit that introduced the edge SRC -> HREF in A_PATH, searching
    forward from the lineage floor. Introduction is keyed to the edge itself
    — the dependent claim's id plus its typed target — so an unrelated link
    sharing the href cannot move another claim's baseline. A re-point to a
    target with different text is a birth. The same text under a new address
    (a rename repaired in the same commit, or a switch between twins) is not
    followed: it raises UNKNOWN, and a review: commit records the baseline.
    108 bench sessions never exercised the tracing this replaced."""
    floor_spec = file_at(floor, a_path) if floor else None
    if has_edge(floor_spec, src, {href}):
        return floor  # present at the seed boundary: starts there
    args = ["log", "--format=%H", "--reverse"]
    args.append(f"{floor}..{revision}" if floor else revision)
    args += ["--", repo_rel(a_path)]
    for sha in git(*args, cwd=root).split():
        if not has_edge(file_at(sha, a_path), src, {href}):
            continue
        # Root is parent metadata: zero parents. A declared but unreadable
        # parent raises — unavailable evidence, never a root.
        parents = git("rev-list", "--parents", "-n", "1", sha, cwd=root).split()[1:]
        parent = file_at(parents[0], a_path) if parents else None
        pedges = [
            l for l in (parent.links if parent else []) if is_dep(l) and l["src"] == src
        ]
        if any(l["href"] == href for l in pedges):
            continue  # the edge already existed
        new_text = target_text_at(sha, a_path, href)
        still = {
            l["href"]
            for l in file_at(sha, a_path).links
            if is_dep(l) and l["src"] == src
        }
        for l in pedges:
            if l["href"] in still:
                continue  # that edge survives: this one is a birth
            if (
                new_text is not None
                and target_text_at(parents[0], a_path, l["href"]) == new_text
            ):
                raise HistoryUnavailable(
                    f"{l['href']} -> {href} at {sha[:7]}: the target's address changed "
                    "under identical text (rename or re-point); record a review"
                )
        return sha
    raise HistoryUnavailable("committed link has no established introduction baseline")


def review_baseline(a_path, src, href, revision="HEAD", label=None):
    """-> (commit, provenance) the edge SRC -> HREF in A_PATH is compared
    against: the newest review event naming the claim ("review" or
    "reviewed"), else the edge's introduction ("introduced"); (None,
    "uncommitted") for an edge HEAD does not carry. Raises HistoryUnavailable
    (HistoryIncomplete for a shallow clone) when history cannot establish it.
    REVISION may be a resolved sha; LABEL keeps the caller's basis name in
    errors."""
    root = repo_root()
    if root is None:
        raise HistoryUnavailable("not a git checkout")
    try:
        boundaries = shallow_boundaries(root)
    except (RuntimeError, OSError) as e:
        raise HistoryUnavailable(str(e)) from e
    head = commit_sha(revision, root)
    store = baseline_store(root, head, boundaries) if head else None
    key = f"{repo_rel(a_path)}\0{src}\0{href}"
    if store is not None and key in store:
        return tuple(store[key])
    display = revision if label is None else label
    try:
        result = _review_baseline(root, a_path, src, href, boundaries, revision)
    except HistoryUnavailable as e:
        relabeled = _relabel_history_error(e, revision, display)
        if relabeled is e:
            raise
        raise relabeled from e
    # Only an established baseline is kept: an unavailable one may be
    # transient, and stale failure under the same HEAD would be sticky.
    if store is not None:
        store[key] = list(result)
        save_baselines(root, head, boundaries)
    return result


_BASELINES_DIRTY = set()  # keys with baselines to write
_BASELINE_PATHS = {}  # key -> the history.json it was loaded from


def baseline_store(root, head, boundaries):
    """The baseline memo for ROOT at HEAD with these shallow BOUNDARIES,
    loaded from lspec/history.json when that file was written for the same
    head, boundary and tool: a baseline is a function of history and of
    this file's derivation of it (how a review is read, a lineage floored,
    an edge's birth found), so the parser tag names the writer, as for
    specs.marshal. Any other file is stale and starts empty."""
    key = (root, head, tuple(sorted(boundaries)))
    if key not in _BASELINES:
        data = read_state("history.json") or {}
        fresh = (
            data.get("head") == head
            and data.get("shallow") == list(key[2])
            and data.get("tool") == parser_tag()
            and isinstance(data.get("baselines"), dict)
        )
        _BASELINES[key] = dict(data["baselines"]) if fresh else {}
        _BASELINE_PATHS[key] = state_path("history.json")
    return _BASELINES[key]


def save_baselines(root, head, boundaries):
    """Mark the memo for writing; flush_baselines writes it once."""
    _BASELINES_DIRTY.add((root, head, tuple(sorted(boundaries))))


def flush_baselines():
    """Write each baseline memo this process added to, once, rather than
    once per edge derived. Best effort, like the parse cache: a failed
    write costs a walk next time. Runs at exit and before the memos drop."""
    for key in list(_BASELINES_DIRTY):
        store = _BASELINES.get(key)
        if store is None:
            _BASELINES_DIRTY.discard(key)
            continue
        root, head, shallow = key
        try:
            write_json(
                _BASELINE_PATHS[key],
                {
                    "head": head,
                    "shallow": list(shallow),
                    "tool": parser_tag(),
                    "baselines": store,
                },
            )
            _BASELINES_DIRTY.discard(key)
        except (OSError, RuntimeError, KeyError):
            pass


atexit.register(flush_baselines)


# ---- parallel merge-history memo
# A merge scan walks every commit reachable from its heads and reads each
# commit's message, so a repository that ever took a merge pays that walk on
# every gate run once parallel work is active (par_active). The walk is a
# function of the commits it reads and this file's reading of them, not of an
# answer: memoize it so each --tick, every one its own process, reuses what
# start derived instead of spawning a git process per commit (diag-gatecost).
# Transaction state (dl-state), deletable, and stale under another tool.

_MERGE_SCANS = {}  # normalized path -> {"tool":..., "scans": {key: result}}
_MERGE_DIRTY = set()

# Only object-store-derived, immutable sections may be shared across linked
# worktrees of one repository. Index, write-tree, config, ref, disposition and
# merge-scan state stays in the per-worktree local store.
_SHARED_MERGE_SECTIONS = frozenset(
    (
        "tree_listings",
        "tree_pairs",
        "object_peels",
        "ancestry",
        "par_active",
    )
)


def _merge_cache_key(path):
    return os.path.abspath(os.path.normpath(path))


def merge_cache_path():
    return _merge_cache_key(state_path("merge.json"))


def shared_merge_cache_path():
    """The shared merge store under the repository's common git dir, read from
    bundled repository facts without adding a Git process; None when the facts
    do not name a common dir."""
    target = os.path.abspath(os.getcwd())
    env = _repo_env_tag()
    facts = _REPO_FACTS.get((target, env))
    if facts is None:
        root = _ROOTS.get((target, env))
        if root is not None:
            facts = _REPO_FACTS.get((os.path.abspath(root), env))
    if facts is None or not facts.get("common"):
        return None
    return _merge_cache_key(
        os.path.join(os.path.abspath(facts["common"]), "lspec", "merge.json")
    )


def _merge_section_path(section):
    """The store path for SECTION: the common-dir shared store for immutable
    object-store sections, the checkout's local store otherwise. When bundled
    facts are absent the ordinary local-path discovery runs once, as before,
    and the shared path is checked again."""
    if section in _SHARED_MERGE_SECTIONS:
        path = shared_merge_cache_path()
        if path is not None:
            return path
        local = merge_cache_path()
        path = shared_merge_cache_path()
        return path if path is not None else local
    return merge_cache_path()


def _merge_store_at(path):
    """The one in-process store object for PATH. Local and shared paths that
    resolve to the same file (the main worktree's git dir is its common dir)
    therefore share one object, so flushing one cannot clobber sections loaded
    through the other."""
    path = _merge_cache_key(path)
    store = _MERGE_SCANS.get(path)
    if store is None:
        store = {"tool": parser_tag(), "scans": {}}
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            if (
                isinstance(data, dict)
                and data.get("tool") == parser_tag()
                and isinstance(data.get("scans", {}), dict)
            ):
                data.setdefault("scans", {})
                store = data
        except (OSError, ValueError):
            pass
        _MERGE_SCANS[path] = store
    return store


def merge_store():
    """The merge-history memo of the current checkout, loaded once per
    process. A file written under another tool starts empty; the scan key
    names the head and roots it was derived from."""
    return _merge_store_at(merge_cache_path())


def merge_key(main, head, roots):
    return "\0".join((main, par_object_environment_tag(), head, *roots))


def _merge_entries(section):
    path = _merge_section_path(section)
    store = _merge_store_at(path)
    entries = store.get(section)
    if not isinstance(entries, dict):
        entries = store[section] = {}
    return entries, path


def _verified_merge_entry(entries, key):
    entry = entries.get(key)
    if isinstance(entry, dict) and isinstance(entry.get("data"), dict):
        if entry.get("digest") == _pdigest([key, entry["data"]]):
            return entry
    return None


def store_merge_part(section, key, data, limit):
    """Record DATA for SECTION/KEY, replacing any entry that did not verify.
    Bounded to LIMIT entries; dropping one costs a rebuild, never an answer."""
    entries, path = _merge_entries(section)
    entries[key] = dict(data=data, digest=_pdigest([key, data]))
    while len(entries) > limit:
        entries.pop(next(iter(entries)))
    _MERGE_DIRTY.add(path)
    return data


def merge_part(section, key, limit, build):
    """Cache a JSON history fragment independently of the candidate. Verify
    the payload before reuse: losing an event could hide an obligation."""
    entries, _ = _merge_entries(section)
    entry = _verified_merge_entry(entries, key)
    if entry is not None:
        # Keep a parent used in this walk when adding the staged tree.
        entries[key] = entries.pop(key)
        return entry["data"]
    return store_merge_part(section, key, build(), limit)


def cached_merge_part(section, key):
    """The verified payload merge_part would reuse for KEY, else None."""
    entries = _merge_store_at(_merge_section_path(section)).get(section)
    if not isinstance(entries, dict):
        return None
    entry = _verified_merge_entry(entries, key)
    return entry["data"] if entry is not None else None


_TREE_LISTING_KINDS = frozenset(("blob", "tree", "commit"))
_TREE_MODE_TEXT_RE = re.compile(r"[0-7]{6}")


# Every process memo declares its layer, its clear registry
# (_DISCOVERY_MEMOS or _HISTORY_MEMOS), schema/key identity, hit policy,
# validator and bounds, invalidation path, fallback, and the process-count
# test that protects it. Every persistent merge.json section declares its
# layer, schema/key identity built by _persistent_merge_key, hit policy
# (definitive answers only), section validator and bounds, invalidation path
# (forget_history flushes then clears), best-effort fallback on unavailable
# or malformed storage, and a warm fresh-process zero-subprocess test.
_CACHE_ERROR_EXCEPTIONS = (OSError, RuntimeError, TypeError, ValueError, KeyError)


def _persistent_merge_key(schema, *parts):
    return "\0".join((schema, *parts))


def _persistent_get(section, key, validate):
    """Read and validate SECTION/KEY from merge.json, or return None on a
    miss, corrupt entry or unavailable cache. Never raises for cache errors."""
    try:
        data = cached_merge_part(section, key)
    except _CACHE_ERROR_EXCEPTIONS:
        return None
    if data is None:
        return None
    try:
        return validate(data)
    except _CACHE_ERROR_EXCEPTIONS:
        return None


def _persistent_store(section, key, data, limit, validate):
    """Validate DATA and record it for SECTION/KEY, best effort. An invalid
    payload or unavailable cache leaves the memo unchanged."""
    try:
        if validate(data) is None:
            return
        store_merge_part(section, key, data, limit)
    except _CACHE_ERROR_EXCEPTIONS:
        pass


def _merge_payload_size(data):
    return len(
        json.dumps(
            data, sort_keys=True, ensure_ascii=False, separators=(",", ":")
        ).encode("utf-8")
    )


def _valid_tree_entry_map(data, modes=False):
    """Strict path -> [kind or mode, oid] map as stored in merge.json, or
    None when any key, kind/mode or object id is malformed."""
    if not isinstance(data, dict):
        return None
    out = {}
    for path, value in data.items():
        if not isinstance(path, str) or not path or "\0" in path:
            return None
        if not isinstance(value, (list, tuple)) or len(value) != 2:
            return None
        first, oid = value
        if not isinstance(first, str) or not isinstance(oid, str):
            return None
        if not _FULL_OID_RE.fullmatch(oid):
            return None
        if modes:
            if not _TREE_MODE_TEXT_RE.fullmatch(first):
                return None
            mode = int(first, 8)
            if (mode & 0o170000) not in (0o100000, 0o120000, 0o160000):
                return None
        elif first not in _TREE_LISTING_KINDS:
            return None
        out[path] = (first, oid)
    return out


def _valid_tree_listing_payload(data):
    if not isinstance(data, dict):
        return None
    try:
        if _merge_payload_size(data) > _TREE_LISTING_BYTES:
            return None
    except (TypeError, ValueError):
        return None
    return _valid_tree_entry_map(data)


def _valid_tree_pair_payload(data):
    if not isinstance(data, dict) or set(data) != {"full", "files"}:
        return None
    try:
        if _merge_payload_size(data) > _TREE_PAIR_BYTES:
            return None
    except (TypeError, ValueError):
        return None
    full = _valid_tree_entry_map(data["full"])
    files = _valid_tree_entry_map(data["files"], modes=True)
    if full is None or files is None:
        return None
    for path, (mode, oid) in files.items():
        entry = full.get(path)
        if entry is None:
            return None
        kind, full_oid = entry
        if full_oid != oid:
            return None
        if (kind == "commit") != (int(mode, 8) == 0o160000):
            return None
    for path, (kind, _) in full.items():
        if kind == "tree":
            if path in files:
                return None
        elif path not in files:
            return None
    return full, files


def _valid_peel_payload(data, expr):
    if not isinstance(data, dict) or set(data) != {"oid"}:
        return None
    oid = data["oid"]
    if not isinstance(oid, str) or not _FULL_OID_RE.fullmatch(oid):
        return None
    operand = expr.rsplit("^{", 1)[0]
    if len(oid) != len(operand):
        return None
    try:
        if _merge_payload_size(data) > _PEEL_BYTES:
            return None
    except (TypeError, ValueError):
        return None
    return oid


def _cached_tree_listing(object_env, oid):
    if object_env is None:
        return None
    return _persistent_get(
        "tree_listings",
        _persistent_merge_key(_TREE_LISTING_SCHEMA, object_env, oid),
        _valid_tree_listing_payload,
    )


def _store_tree_listing(object_env, oid, listing):
    if object_env is None or not isinstance(listing, dict):
        return
    try:
        data = {path: [kind, child] for path, (kind, child) in listing.items()}
    except _CACHE_ERROR_EXCEPTIONS:
        return
    _persistent_store(
        "tree_listings",
        _persistent_merge_key(_TREE_LISTING_SCHEMA, object_env, oid),
        data,
        _TREE_LISTING_LIMIT,
        _valid_tree_listing_payload,
    )


def _cached_tree_pair(object_env, tree_oid):
    if object_env is None:
        return None
    return _persistent_get(
        "tree_pairs",
        _persistent_merge_key(_TREE_PAIR_SCHEMA, object_env, tree_oid),
        _valid_tree_pair_payload,
    )


def _store_tree_pair(object_env, tree_oid, pair):
    if object_env is None or not isinstance(pair, tuple) or len(pair) != 2:
        return
    full, files = pair
    if not isinstance(full, dict) or not isinstance(files, dict):
        return
    try:
        data = {
            "full": {path: [kind, child] for path, (kind, child) in full.items()},
            "files": {path: [mode, child] for path, (mode, child) in files.items()},
        }
    except _CACHE_ERROR_EXCEPTIONS:
        return
    _persistent_store(
        "tree_pairs",
        _persistent_merge_key(_TREE_PAIR_SCHEMA, object_env, tree_oid),
        data,
        _TREE_PAIR_LIMIT,
        _valid_tree_pair_payload,
    )


def _remember_tree_pair(object_env, base, env, tree_oid, pair, persist=True):
    _TREE_LISTINGS[(base, env, tree_oid)] = pair
    if persist and object_env is not None:
        _store_tree_pair(object_env, tree_oid, pair)
        _store_tree_listing(object_env, tree_oid, pair[0])


def _cached_object_peel(object_env, env, target, expr):
    if (
        object_env is None
        or not isinstance(expr, str)
        or not _IMMUTABLE_PEEL_RE.fullmatch(expr)
    ):
        return None
    oid = _persistent_get(
        "object_peels",
        _persistent_merge_key(_PEEL_SCHEMA, object_env, expr),
        lambda data: _valid_peel_payload(data, expr),
    )
    if oid is None:
        return None
    for lookup in dict.fromkeys((target, _tree_cache_base(target))):
        _OBJECT_RESOLUTIONS[(lookup, env, expr)] = oid
        _OBJECT_EXISTS[(lookup, env, expr)] = True
    return oid


def _store_object_peel(object_env, expr, oid):
    if (
        object_env is None
        or not isinstance(expr, str)
        or not _IMMUTABLE_PEEL_RE.fullmatch(expr)
        or not isinstance(oid, str)
        or not _FULL_OID_RE.fullmatch(oid)
    ):
        return
    if len(oid) != len(expr.rsplit("^{", 1)[0]):
        return
    data = {"oid": oid}
    _persistent_store(
        "object_peels",
        _persistent_merge_key(_PEEL_SCHEMA, object_env, expr),
        data,
        _PEEL_LIMIT,
        lambda data: _valid_peel_payload(data, expr),
    )


def _merge_lineage_key(object_env, head, other):
    return _persistent_merge_key(_MERGE_LINEAGE_SCHEMA, object_env, head, other)


def _valid_merge_lineage_payload(data):
    """The stored {base, ungated} lineage evidence for the exact shape, else
    None; never guesses at another type, an extra field or an oversized
    payload."""
    if not isinstance(data, dict) or set(data) != {"base", "ungated"}:
        return None
    base = data["base"]
    ungated = data["ungated"]
    if (
        not isinstance(base, str)
        or not _FULL_OID_RE.fullmatch(base)
        or not isinstance(ungated, list)
    ):
        return None
    paths = []
    for path in ungated:
        if not isinstance(path, str) or not path or "\0" in path:
            return None
        paths.append(path)
    try:
        if _merge_payload_size(data) > _MERGE_LINEAGE_BYTES:
            return None
    except (TypeError, ValueError):
        return None
    return base, set(paths)


def _cached_merge_lineage(object_env, head, other):
    if (
        object_env is None
        or not isinstance(head, str)
        or not isinstance(other, str)
        or not _FULL_OID_RE.fullmatch(head)
        or not _FULL_OID_RE.fullmatch(other)
    ):
        return None
    return _persistent_get(
        _MERGE_LINEAGE_SECTION,
        _merge_lineage_key(object_env, head, other),
        _valid_merge_lineage_payload,
    )


def _store_merge_lineage(object_env, head, other, base, ungated):
    if (
        object_env is None
        or not isinstance(head, str)
        or not isinstance(other, str)
        or not _FULL_OID_RE.fullmatch(head)
        or not _FULL_OID_RE.fullmatch(other)
        or not isinstance(base, str)
        or not _FULL_OID_RE.fullmatch(base)
        or not isinstance(ungated, (set, frozenset, list, tuple))
    ):
        return
    paths = []
    for path in ungated:
        if not isinstance(path, str) or not path or "\0" in path:
            return
        paths.append(path)
    data = {"base": base, "ungated": sorted(set(paths))}
    _persistent_store(
        _MERGE_LINEAGE_SECTION,
        _merge_lineage_key(object_env, head, other),
        data,
        _MERGE_LINEAGE_LIMIT,
        _valid_merge_lineage_payload,
    )


def cached_merge_scan(key):
    return merge_store()["scans"].get(key)


_INDEX_ENTRY_MODE_RE = re.compile(rb"[0-7]{6}")
_INDEX_ENTRY_OID_RE = re.compile(rb"[0-9a-f]{40}|[0-9a-f]{64}")
_INDEX_ENTRY_STAGES = frozenset((b"0", b"1", b"2", b"3"))


def _stat_fingerprint_tag(fingerprint):
    if fingerprint is None:
        return "none"
    return ":".join(str(part) for part in fingerprint)


def _index_raw_key(object_env, index_path, fingerprint):
    return _persistent_merge_key(
        _INDEX_RAW_SCHEMA,
        object_env,
        index_path,
        _stat_fingerprint_tag(fingerprint),
    )


def _valid_index_raw_bytes(raw):
    if len(raw) > _INDEX_RAW_RAW_BYTES:
        return None
    if raw == b"":
        return raw
    if not raw.endswith(b"\0"):
        return None
    for entry in raw[:-1].split(b"\0"):
        if not entry:
            return None
        meta, sep, path = entry.partition(b"\t")
        if not sep or not path:
            return None
        parts = meta.split(b" ")
        if len(parts) != 3:
            return None
        mode, oid, stage = parts
        if not _INDEX_ENTRY_MODE_RE.fullmatch(mode):
            return None
        mode_int = int(mode, 8)
        if (mode_int & 0o170000) not in (0o100000, 0o120000, 0o160000):
            return None
        if not _INDEX_ENTRY_OID_RE.fullmatch(oid):
            return None
        if stage not in _INDEX_ENTRY_STAGES:
            return None
    return raw


def _valid_index_raw_payload(data):
    if not isinstance(data, dict) or set(data) != {"b64"}:
        return None
    text = data["b64"]
    if not isinstance(text, str):
        return None
    if len(text) > ((_INDEX_RAW_RAW_BYTES + 2) // 3) * 4:
        return None
    try:
        if _merge_payload_size(data) > _INDEX_RAW_BYTES:
            return None
        encoded = text.encode("ascii")
    except (TypeError, ValueError):
        return None
    try:
        raw = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError):
        return None
    if base64.b64encode(raw).decode("ascii") != text:
        return None
    return _valid_index_raw_bytes(raw)


def _cached_index_raw(object_env, index_path, fingerprint):
    if object_env is None or index_path is None or fingerprint is None:
        return None
    return _persistent_get(
        _INDEX_RAW_SECTION,
        _index_raw_key(object_env, index_path, fingerprint),
        _valid_index_raw_payload,
    )


def _store_index_raw(object_env, index_path, fingerprint, raw):
    if (
        object_env is None
        or index_path is None
        or fingerprint is None
        or not isinstance(raw, bytes)
    ):
        return
    data = {"b64": base64.b64encode(raw).decode("ascii")}
    _persistent_store(
        _INDEX_RAW_SECTION,
        _index_raw_key(object_env, index_path, fingerprint),
        data,
        _INDEX_RAW_LIMIT,
        _valid_index_raw_payload,
    )


def _write_tree_persistent_key(object_env, index_path, fingerprint):
    return _persistent_merge_key(
        _WRITE_TREE_SCHEMA,
        object_env,
        index_path,
        _stat_fingerprint_tag(fingerprint),
    )


def _valid_write_tree_payload(data):
    if not isinstance(data, dict) or set(data) != {"oid"}:
        return None
    oid = data["oid"]
    if not isinstance(oid, str) or not _FULL_OID_RE.fullmatch(oid):
        return None
    try:
        if _merge_payload_size(data) > _WRITE_TREE_BYTES:
            return None
    except (TypeError, ValueError):
        return None
    return oid


def _cached_write_tree(object_env, index_path, fingerprint):
    if object_env is None or index_path is None or fingerprint is None:
        return None
    return _persistent_get(
        _WRITE_TREE_SECTION,
        _write_tree_persistent_key(object_env, index_path, fingerprint),
        _valid_write_tree_payload,
    )


def _store_write_tree(object_env, index_path, fingerprint, oid):
    if (
        object_env is None
        or index_path is None
        or fingerprint is None
        or not isinstance(oid, str)
        or not _FULL_OID_RE.fullmatch(oid)
    ):
        return
    _persistent_store(
        _WRITE_TREE_SECTION,
        _write_tree_persistent_key(object_env, index_path, fingerprint),
        {"oid": oid},
        _WRITE_TREE_LIMIT,
        _valid_write_tree_payload,
    )


def merge_scan_view(result):
    """The scan result as callers see it, whether walked now or read from
    merge.json: a private copy, through JSON either way, with each item key a
    tuple again. A hit and a fresh walk are then indistinguishable, and a
    caller's edit cannot reach the memo."""
    view = json.loads(json.dumps(result))
    for item in view["additional_questions"] + view["resolved"]:
        item["key"] = tuple(item["key"])
    return view


def store_merge_scan(key, result):
    """Record RESULT for KEY; written out by flush_merges. Old heads are
    useless after a commit, so keep only the most recent scans. A key that
    is not merge_key's string would never be looked up again and could not
    be written: refuse it here, where the caller is, not at exit."""
    if not isinstance(key, str):
        raise TypeError(f"merge scan memo key must be a str, not {type(key).__name__}")
    scans = merge_store()["scans"]
    scans[key] = result
    while len(scans) > 8:
        scans.pop(next(iter(scans)))
    _MERGE_DIRTY.add(merge_cache_path())


def flush_merges():
    """Write each merge-history memo this process added to, once. Best
    effort, like the other caches: a failed write costs a walk next time."""
    for path in list(_MERGE_DIRTY):
        store = _MERGE_SCANS.get(path)
        if store is None:
            _MERGE_DIRTY.discard(path)
            continue
        try:
            write_json(path, store)
            _MERGE_DIRTY.discard(path)
        except (OSError, RuntimeError, KeyError, TypeError, ValueError):
            pass


atexit.register(flush_merges)


def _review_baseline(root, a_path, src, href, boundaries, revision):
    name = f"{repo_rel(a_path)}#{src}"
    try:
        floor = lineage_floor(root, a_path, revision)
        reviewed = recorded_review(root, name, floor, boundaries, revision)
        if reviewed:
            return reviewed
        if not has_edge(file_at(revision, a_path), src, {href}):
            return None, "uncommitted"
        if boundaries:
            raise HistoryIncomplete("shallow clone")
        return edge_introduction(root, a_path, src, href, floor, revision), "introduced"
    except HistoryUnavailable:
        raise
    except (RuntimeError, OSError) as e:
        raise HistoryUnavailable(str(e)) from e


def head_status():
    """HEAD state: "ok", "unborn" (HEAD is a symref to a branch with no
    commits — the first-commit state), or "broken" (HEAD unresolvable any
    other way: unavailable or damaged evidence, never assumed unborn)."""
    root = repo_root()
    if root is not None and head_commit(root):
        return "ok"
    try:
        # Read the symref with its own return code: a failed read is broken
        # evidence, not an unborn branch. Only a resolvable symref naming a
        # branch that has no commits is unborn.
        r = subprocess.run(
            ["git", "symbolic-ref", "-q", "HEAD"],
            capture_output=True,
            text=True,
            check=False,
        )
        ref = r.stdout.strip()
        if r.returncode != 0 or not ref:
            return "broken"
        try:
            git("show-ref", "--verify", "--quiet", ref)
            return "broken"  # the branch exists but HEAD did not resolve
        except (RuntimeError, OSError):
            return "unborn"
    except (RuntimeError, OSError):
        return "broken"


def head_sha():
    return head_commit(repo_root()) if head_status() == "ok" else None


# ============================================================ collection

IMPORT_RE = re.compile(
    r"<code\b(?=[^>]*\bdata-import(?:[\s=>]))[^>]*>(.*?)</code>", re.S
)
IMPORT_DECL = re.compile(
    r"^(.+?) @ ([0-9a-f]{7,40}) (mirrored|melded) (pinned|tracking)$", re.S
)


def import_decl(row):
    """The import declaration of a split row — {source, rev, edits, version}
    from its one <code data-import> element — or None for a plain split row;
    a string names a malformed declaration."""
    found = [
        html.unescape(re.sub(r"<[^>]+>", "", m.group(1))).strip()
        for m in IMPORT_RE.finditer(row)
    ]
    if not found:
        return None
    if len(found) > 1:
        return "more than one data-import declaration"
    m = IMPORT_DECL.match(found[0])
    if not m:
        return (
            f"malformed data-import {found[0]!r}: the form is "
            "SOURCE @ REV mirrored|melded pinned|tracking"
        )
    return {
        "source": m.group(1),
        "rev": m.group(2),
        "edits": m.group(3),
        "version": m.group(4),
    }


class Collection:
    def __init__(self, main, basis="worktree"):
        self.main = canon(main)
        self.basis = basis  # 'worktree', 'staged', or a commit ref
        self._read_basis = (
            basis
            if basis in ("worktree", "staged")
            else _basis_read_ref(basis, repo_root())
        )
        self.specs, self.parents, self.fails, self.orphans, self.disconnected = (
            {},
            {},
            [],
            set(),
            [],
        )
        self.fyi = []  # defects wholly inside mirrored imports: upstream's to fix
        # The subset of fails that are files this basis could not read: the
        # only ones that leave a baseline incomplete (head_collection).
        self.read_fails = []
        self.imports = (
            {}
        )  # name -> {source, rev, edits, version, dir, entry, row: (path, rid)}
        self._build()

    # ---- imports
    def import_chain(self, path):
        """Import records enclosing PATH, outermost first ([] for the
        importer's own files). A nested import is its component's relationship:
        every enclosing record is on the chain."""
        p = canon(path)
        chain = [
            rec for rec in self.imports.values() if p.startswith(rec["dir"] + os.sep)
        ]
        return sorted(chain, key=lambda rec: len(rec["dir"]))

    def mirrored(self, path):
        """PATH is mirrored content: bytes this repository never edits, whose
        obligations are upstream's (portability.html participation). Any mirrored
        import on the chain makes it so; melded all the way down is owned."""
        return any(rec["edits"] == "mirrored" for rec in self.import_chain(path))

    def imported(self, path):
        return bool(self.import_chain(path))

    def _record_import(self, p, rid, row, child):
        """Register the import a split row declares; None for a plain row."""
        decl = import_decl(row)
        if isinstance(decl, str):
            self.fails.append(f"[import] {rid} in {rel(p)}: {decl}")
            return
        base = canon(os.path.join(os.path.dirname(p), IMPORTS_DIR))
        inside = child.startswith(base + os.sep)
        if decl is None:
            if inside and not self.imported(p):
                self.fails.append(
                    f"[import] {rid} in {rel(p)} reaches {rel(child)} by a plain split "
                    f"row; an import declares <code data-import>SOURCE @ REV "
                    f"mirrored|melded pinned|tracking</code> in the row"
                )
            return
        if not inside:
            self.fails.append(
                f"[import] {rid} in {rel(p)}: an imported unit lives under "
                f"{IMPORTS_DIR}/<name>/ beside the importing file, not at {rel(child)}"
            )
            return
        name = child[len(base) + 1 :].split(os.sep)[0]
        key = (
            name
            if p == self.main or not self.imported(p)
            else "/".join(r["name"] for r in self.import_chain(p)) + "/" + name
        )
        self.imports[key] = {
            **decl,
            "name": name,
            "dir": os.path.join(base, name),
            "entry": child,
            "row": (p, rid),
            "nested": self.imported(p),
        }

    def _read(self, p):
        """-> (Spec|None, error|None). None spec = absent at this basis."""
        if self.basis == "worktree":
            try:
                return Spec(p), None
            except OSError as e:
                return None, f"[collection] cannot read {rel(p)}: {e}"
        try:
            return spec_at_basis(p, self._read_basis, label=self.basis), None
        except HistoryUnavailable as e:
            return None, f"[collection] cannot read {rel(p)} at {self.basis}: {e}"

    def _exists(self, p):
        if self.basis == "worktree":
            return os.path.exists(p)
        return exists_at(p, self._read_basis)

    def _prefetch(self):
        """Read every HTML blob of this basis not yet parsed in one git call."""
        if self.basis == "worktree":
            return
        root = repo_root()
        if root is None:
            return
        try:
            if self._read_basis == "staged":
                listing = {n: oid for n, oid in index_listing(root).items()}
            else:
                listing = {
                    n: oid
                    for n, (kind, oid) in tree_listing(root, self._read_basis).items()
                    if kind == "blob"
                }
            under = repo_rel(os.path.dirname(self.main))
            prefix = "" if under in ("", ".") else under.rstrip("/") + "/"
            prefetch_blobs(
                root,
                [
                    (oid, canon(os.path.join(root, n)))
                    for n, oid in listing.items()
                    if n.endswith(".html") and n.startswith(prefix)
                ],
            )
        except (RuntimeError, OSError):
            pass  # per-file reads report their own failures

    def _build(self):
        self._prefetch()
        queue = [self.main]
        self.parents[self.main] = (None, "main")
        while queue:
            p = queue.pop(0)
            if p in self.specs:
                continue
            s, err = self._read(p)
            if err:
                self.fails.append(err)
                self.read_fails.append(err)
                continue
            if s is None:
                continue  # main/file absent at this basis: empty collection
            self.specs[p] = s
            for rid, row in s.rows("dl-split-"):
                tds = re.findall(r"<td\b[^>]*>(.*?)</td>", row, re.S)
                files = (
                    re.findall(r'href="([^"#]+\.html)(?:#[^"]*)?"', tds[0])
                    if tds
                    else []
                )
                sink = self.fyi if self.mirrored(p) else self.fails
                if len(files) != 1:
                    sink.append(
                        f"[split] {rid} in {rel(p)}: selection "
                        f"cell must link exactly one file (found {len(files)})"
                    )
                    continue
                child = canon(os.path.join(os.path.dirname(p), files[0]))
                if child in self.parents:
                    sink.append(
                        f"[split] {rel(child)} justified twice "
                        f"({self.parents[child][1]}, {rid}) — one parent per file"
                    )
                    continue
                if not self._exists(child):
                    (self.fyi if self.mirrored(p) else self.fails).append(
                        f"[split] {rid} in {rel(p)} links {files[0]}, which does not exist (ghost row)"
                    )
                    continue
                self._record_import(p, rid, row, child)
                self.parents[child] = (p, rid)
                queue.append(child)
        for p, s in self.specs.items():
            for l in s.links:
                if l["rel"] == "external":  # declared outside this collection
                    continue
                tgt, _ = resolve(p, l["href"])
                if (
                    tgt
                    and tgt not in self.specs
                    and self._exists(tgt)
                    and tgt.endswith(".html")
                ):
                    self.orphans.add(tgt)
        for o in sorted(self.orphans):
            # An orphan inside a mirrored import is upstream's defect (FYI);
            # one the importer's own files link is the importer's.
            linked_by_owned = any(
                not self.mirrored(p)
                and any(
                    resolve(p, l["href"])[0] == o
                    for l in s.links
                    if l["rel"] != "external"
                )
                for p, s in self.specs.items()
            )
            (
                self.fails if linked_by_owned or not self.mirrored(o) else self.fyi
            ).append(
                f"[split] {rel(o)} is linked from the collection but has no split row (orphan)"
            )
        root = os.path.dirname(self.main)
        stray = [
            fp
            for fp in html_files(root, self._read_basis)
            if fp not in self.specs and fp not in self.orphans
        ]
        # One operating main per repository (portability.html dl-onemain): a stray
        # file declaring its own commit vocabulary outside imports/ is a second
        # operating main, refused. Under imports/ it is imported content — a
        # mirrored main's declarations are inert there (dl-importdir). Nothing
        # recurses into another file's collection: two mains in one directory
        # once built each other without end (watch-twomains).
        self.disconnected = []
        for fp in stray:
            if under_imports(fp, root):
                self.disconnected.append(fp)
                continue
            s, err = self._read(fp)
            if s is not None and not err and commit_type_decls(s):
                self.fails.append(
                    f"[collection] {rel(fp)} declares its own commit vocabulary: "
                    f"a second operating main — one operating main per repository; "
                    f"remove it (a hand-copied methodology: the instance carries its "
                    f"own rules and tool), or import another repository's main under "
                    f"{IMPORTS_DIR}/"
                )
            else:
                self.disconnected.append(fp)

    # ---- addressing
    def parse_target(self, target):
        path, _, frag = target.partition("#")
        p = canon(path) if path else self.main
        if p not in self.specs:
            raise ValueError(f"{rel(p)} is not in the collection")
        if frag and frag not in self.specs[p].elems:
            raise ValueError(f"no element with id {frag!r} in {rel(p)}")
        return p, frag

    def edges(self):
        """Every resolved internal link: (from_path, link, to_path, frag)."""
        for p, s in self.specs.items():
            for l in s.links:
                tgt, frag = resolve(p, l["href"])
                if frag is None and tgt is None:
                    continue
                yield p, l, (tgt or p), frag

    def inbound(self, path, frag):
        return [(fp, l) for fp, l, tp, fr in self.edges() if tp == path and fr == frag]

    def dependents(self, path, frag):
        return [(fp, l) for fp, l in self.inbound(path, frag) if is_dep(l)]

    def depends_on_edges(self):
        for fp, l, tp, fr in self.edges():
            if is_dep(l):
                yield fp, l, tp, fr


IMPORTS_DIR = (
    "imports"  # imported units live under imports/<name>/ beside main (dl-importdir)
)


def under_imports(path, root):
    """PATH lies under ROOT's imports/ folder: imported content, never an
    operating main of this repository."""
    base = canon(os.path.join(root, IMPORTS_DIR))
    return canon(path).startswith(base + os.sep)


def _parse_index_cached_paths(data):
    """Every cached path in one Git index file, one per entry in index order
    (conflict stages included), or None when the format cannot be read safely
    (split or sparse index, unknown version, malformed or checksum mismatch)."""
    if len(data) < 12 or data[:4] != b"DIRC":
        return None
    version = int.from_bytes(data[4:8], "big")
    count = int.from_bytes(data[8:12], "big")
    if version not in (2, 3, 4):
        return None
    for oid_len in (20, 32):
        digest = hashlib.sha256 if oid_len == 32 else hashlib.sha1
        end = len(data) - oid_len
        if end < 12 or digest(data[:end]).digest() != data[end:]:
            continue
        pos, names, prev = 12, [], b""
        ok = True
        for _ in range(count):
            start = pos
            if pos + 40 + oid_len + 2 > end:
                ok = False
                break
            mode = int.from_bytes(data[pos + 24 : pos + 28], "big")
            if (mode & 0o170000) == 0o040000:
                ok = False  # sparse directory entry: full names unavailable
                break
            pos += 40 + oid_len
            flags = int.from_bytes(data[pos : pos + 2], "big")
            pos += 2
            header = 40 + oid_len + 2
            if flags & 0x4000:
                if version < 3 or pos + 2 > end:
                    ok = False
                    break
                pos += 2
                header += 2
            if version == 4:
                if pos >= end:
                    ok = False
                    break
                c = data[pos]
                pos += 1
                strip = c & 0x7F
                while c & 0x80:
                    if pos >= end:
                        ok = False
                        break
                    c = data[pos]
                    pos += 1
                    strip = ((strip + 1) << 7) | (c & 0x7F)
                if not ok or strip > len(prev):
                    ok = False
                    break
                nul = data.find(b"\0", pos, end)
                if nul < 0:
                    ok = False
                    break
                name = prev[: len(prev) - strip] + data[pos:nul]
                prev = name
                pos = nul + 1
            else:
                nlen = flags & 0x0FFF
                if nlen < 0x0FFF:
                    if pos + nlen >= end or data[pos + nlen] != 0:
                        ok = False
                        break
                    name = data[pos : pos + nlen]
                else:
                    nul = data.find(b"\0", pos, end)
                    if nul < 0:
                        ok = False
                        break
                    name = data[pos:nul]
                total = header + len(name) + 1
                nxt = start + ((total + 7) // 8) * 8
                if nxt > end or any(data[start + total : nxt]):
                    ok = False
                    break
                pos = nxt
            if not name or b"\0" in name:
                ok = False
                break
            names.append(name)
        if not ok or pos > end:
            continue
        while pos < end:
            if pos + 8 > end:
                ok = False
                break
            sig = data[pos : pos + 4]
            size = int.from_bytes(data[pos + 4 : pos + 8], "big")
            pos += 8
            if sig in (b"link", b"sdir") or pos + size > end:
                ok = False
                break
            pos += size
        if ok and pos == end:
            return names
    return None


def _index_cached_names(top):
    """Repo-root-relative cached names read from the index file without a Git
    process, or None when the location or format is unsupported so callers
    keep the ls-files query."""
    try:
        info = _status_git_info(os.path.abspath(top))
        if info is None:
            return None
        gitdir, _ = info
        cwd = os.path.abspath(os.getcwd())
        env_index = os.environ.get("GIT_INDEX_FILE")
        if env_index is not None:
            if not env_index:
                return None
            index = (
                os.path.abspath(env_index)
                if os.path.isabs(env_index)
                else os.path.abspath(os.path.join(cwd, env_index))
            )
        else:
            index = os.path.join(gitdir, "index")
        fingerprint = _stat_fp(index)
        if fingerprint is None:
            return None
        with open(index, "rb") as f:
            data = f.read()
        if _stat_fp(index) != fingerprint:
            return None
        paths = _parse_index_cached_paths(data)
        if paths is None:
            return None
        return [_git_text_decode(path) for path in paths]
    except (OSError, UnicodeDecodeError, RuntimeError, ValueError):
        return None


def _worktree_html_names(root, top):
    """Names of .html under ROOT from cached index names plus the untracked
    entries of the repo-wide status snapshot, or None when either is unsafe
    and callers keep the ls-files query."""
    try:
        target = os.path.abspath(
            root if os.path.isabs(root) else os.path.join(os.getcwd(), root)
        )
        rel_native = os.path.relpath(canon(target), canon(top))
    except (OSError, ValueError):
        return None
    if (
        rel_native == os.pardir
        or rel_native.startswith(os.pardir + os.sep)
        or os.path.isabs(rel_native)
    ):
        return None
    rel_root = posix(rel_native)
    prefix = "" if rel_root in ("", ".") else rel_root.rstrip("/") + "/"
    exact = None if not prefix else rel_root

    def selected(name):
        return not prefix or name == exact or name.startswith(prefix)

    names = _index_cached_names(top)
    if names is None:
        return None
    try:
        snap = _status_snapshot(top)
    except (OSError, RuntimeError):
        return None
    if snap is None:
        return None
    out = [name for name in names if selected(name) and name.endswith(".html")]
    out.extend(
        path
        for x, _, path, _ in snap["raw"]
        if x == "?" and selected(path) and path.endswith(".html")
    )
    return out


def html_files(root, basis="worktree"):
    """All .html under root, at BASIS ('worktree', 'staged', or a commit ref).
    Worktree: tracked plus untracked files that .gitignore does not exclude
    (nested repos are skipped by git itself); outside git, a plain walk
    skipping dot-directories. Staged/commit: the index / that tree."""
    if basis != "worktree":
        top = repo_root()
        if top is None:
            return []
        under = repo_rel(root)
        prefix = "" if under in ("", ".") else under.rstrip("/") + "/"
        try:
            if basis == "staged":
                names = index_listing(top)
            else:
                names = [
                    n
                    for n, (kind, _) in tree_listing(top, basis).items()
                    if kind == "blob"
                ]
        except (RuntimeError, OSError):
            return []
        return sorted(
            canon(os.path.join(top, y))
            for y in names
            if y.endswith(".html") and y.startswith(prefix)
        )
    top = repo_root()
    if top is not None:
        names = _worktree_html_names(root, top)
        if names is not None:
            return sorted(canon(os.path.join(top, y)) for y in names)
    r = subprocess.run(
        [
            "git",
            "ls-files",
            "--cached",
            "--others",
            "--exclude-standard",
            "--full-name",
            "-z",
            "--",
            root,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if r.returncode == 0:
        top = repo_root()
        if top is not None:
            return sorted(
                canon(os.path.join(top, y))
                for y in r.stdout.split("\0")
                if y and y.endswith(".html")
            )
    out = []
    for d, dirs, files in os.walk(root):
        dirs[:] = [x for x in dirs if not x.startswith(".")]
        out += [canon(os.path.join(d, f)) for f in files if f.endswith(".html")]
    return sorted(out)


# ================================================================ checks


def derive(spec):
    """Count checksums declared in the document (P4): data-count on the
    enumeration. 'noun' counts the element's direct <li>/<tr> children;
    'prefix=noun' counts ids of the form prefix+digits in the file.
    Several declarations are space-separated. -> dict noun -> count."""
    facts = {}
    spec.count_groups = []
    spec.count_errors = []
    for decl, start, tag in spec.count_decls:
        for part in decl.split():
            if not re.fullmatch(r"(?:[\w.:-]+=)?[A-Za-z][\w-]*", part):
                spec.count_errors.append(
                    f"bad data-count declaration {part!r} "
                    f'(forms: "noun" on a list, "prefix=noun" for an id series)'
                )
                continue
            prefix, eq, noun = part.partition("=")
            if eq:
                n = len(
                    {
                        i
                        for i in set(spec.ids)
                        if re.fullmatch(re.escape(prefix) + r"\d+", i)
                    }
                )
            else:
                noun = prefix
                n = _direct_children(spec.raw, start, spec._spans.get(start, start))
            noun = noun.lower()
            spec.count_groups.append(([noun], n))
            facts[noun] = n
    return facts


def _direct_children(raw, start, end, kinds=("li", "tr")):
    depth, n = 0, 0
    for m in re.finditer(r"<(/?)(\w+)[^>]*?(/?)>", raw[start:end]):
        closing, tag, selfclose = m.group(1), m.group(2).lower(), m.group(3)
        if tag in VOID or selfclose:
            continue
        if not closing:
            depth += 1
            if depth == 2 and tag in kinds:
                n += 1
        else:
            depth -= 1
    return n


NUMTOK = r"([A-Za-z]+(?:-[A-Za-z]+)?|[0-9]+)"


def _numval(far, near):
    """-> (value, token) of a one- or two-token numeral before a noun, else
    (None, None). Tens-unit composites resolve spaced ('thirty one') or
    hyphenated ('thirty-one'); units before 'hundred' multiply ('one hundred')."""
    if near.isdecimal():
        return int(near), near
    if far.isdecimal() and not near:
        return int(far), far
    if near in WORD2NUM:
        if near == "hundred" and 0 < WORD2NUM.get(far, 0) < 10:
            return WORD2NUM[far] * 100, f"{far} {near}"
        if far in TENS_WORDS and 0 < WORD2NUM[near] < 10:
            return WORD2NUM[far] + WORD2NUM[near], f"{far} {near}"
        return WORD2NUM[near], near
    if far in WORD2NUM:
        return WORD2NUM[far], far
    return None, None


def count_checksums(spec, facts, fails, where):
    for e in getattr(spec, "count_errors", []):
        fails.append(f"[count] {where}: {e}")
    plan = sorted(facts.items(), key=lambda kv: -len(kv[0]))  # longest noun first
    for noun, n in plan:
        seen = False
        for m in re.finditer(
            rf"(?<![\w.+-]){NUMTOK}\s+(?:{NUMTOK}\s+)?{re.escape(noun)}\b",
            spec.body,
            re.I,
        ):
            far, near = m.group(1).lower(), (m.group(2) or "").lower()
            val, tok = _numval(far, near)
            if val is not None:
                seen = True
                if val != n:
                    fails.append(
                        f'[count] {where}: "{tok} {noun}" contradicts enumeration (= {n})'
                    )
        if n and not seen:
            fails.append(
                f'[count] {where}: no numeric "{noun}" claim to check against '
                f"its enumeration (= {n})"
            )


def volatile_ordinals(spec, collection_paths=()):
    """Count §N / &sect;N in prose. A §N addresses *this collection* only when
    it is bare or inside a link into the collection; inside a link to anything
    else (http, a .md, a sibling collection) or inside <cite> it is a citation
    of an external document and exempt (dl-novolatile)."""

    def leaving(m):
        href = m.group(1)
        tgt, frag = resolve(spec.path, href)
        if tgt is None and frag is None:
            return " "  # external scheme
        if tgt is None or tgt in collection_paths:
            return m.group(0)  # into this collection: keep
        return " "  # local file outside it

    body = re.sub(
        r'<a\s+[^>]*href="([^"]*)"[^>]*>.*?</a>', leaving, spec.body, flags=re.S
    )
    body = re.sub(r"<cite\b[^>]*>.*?</cite>", " ", body, flags=re.S)
    return len(re.findall(r"(?:&sect;|&#167;|§)\s*\d", body))


COMMIT_TYPES_RE = re.compile(
    r"<code\b(?=[^>]*\bdata-commit-types(?:[\s=>]))[^>]*>(.*?)</code>", re.S
)
RESERVED_TYPES = (
    "seed",
    "audit",
    "review",
)  # the tool assigns these operational meanings


def commit_type_decls(spec):
    """Texts of a file's data-commit-types declarations (element content is
    the whitespace-separated vocabulary; the attribute carries no list)."""
    return [norm(m.group(1)) for m in COMMIT_TYPES_RE.finditer(spec.body)]


def commit_types(col, fails):
    """Validate the collection's commit-vocabulary declarations and return
    main's vocabulary (list of types) or None when undeclared. Main's single
    declaration governs; malformed, empty, duplicate, misplaced, or
    conflicting declarations fail."""
    main_path = getattr(col, "main", None) or next(iter(col.specs), None)
    decls = {}
    for p, s in col.specs.items():
        ds = commit_type_decls(s)
        if len(ds) > 1:
            fails.append(
                f"[commit-types] {rel(p)}: multiple data-commit-types declarations"
            )
        if ds:
            decls[p] = ds[0]
    types = None
    imported = getattr(col, "imported", lambda p: False)
    for p, text in decls.items():
        if p != main_path:
            if imported(p):
                continue  # an imported main's declaration is inert here (dl-operate)
            fails.append(
                f"[commit-types] {rel(p)}: the declaration belongs in main "
                f"({rel(main_path)}), which governs the collection"
            )
            continue
        types = text.split()
        if not types:
            fails.append(f"[commit-types] {rel(p)}: empty declaration")
        bad = [t for t in types if not re.fullmatch(r"[a-z][a-z0-9-]*", t)]
        if bad:
            fails.append(
                f"[commit-types] {rel(p)}: malformed type(s): {', '.join(bad)}"
            )
        dup = sorted({t for t in types if types.count(t) > 1})
        if dup:
            fails.append(
                f"[commit-types] {rel(p)}: duplicate type(s): {', '.join(dup)}"
            )
        missing = [t for t in RESERVED_TYPES if t not in types]
        if missing:
            fails.append(
                f"[commit-types] {rel(p)}: reserved type(s) {', '.join(missing)} "
                f"are required (the tool assigns them operational meanings)"
            )
    return types


def marker_visible(raw):
    """Text the [ADAPT] gate scans: everything except declared template
    content — <pre data-specimen> blocks and <code data-literal> mentions.
    An ordinary <pre> or <code> hides nothing: quoting a marker in markup
    does not turn an unresolved slot into a mention."""
    visible = re.sub(
        r'<pre\b[^>]*data-specimen="[^"]*"[^>]*>.*?</pre>', " ", raw, flags=re.S
    )
    return re.sub(
        r"<code\b[^>]*\bdata-literal\b[^>]*>.*?</code>", " ", visible, flags=re.S
    )


MARKER_RE = re.compile(r"\[(?:ADAPT|PROJECT)")


def own_visible(spec, eid):
    """The element's markup minus id'd descendants, declared specimens and
    literal mentions: where a slot's marker counts."""
    s, e = spec.elems[eid]
    inner = sorted(
        v for i, v in spec.elems.items() if i != eid and s < v[0] and v[1] <= e
    )
    pieces, pos = [], s
    for a, b in inner:
        if a < pos:
            continue
        pieces.append(spec.raw[pos:a])
        pos = b
    pieces.append(spec.raw[pos:e])
    return marker_visible(" ".join(pieces))


def slot_is_ours(col, p):
    """Mirrored file P's slots are this collection's to answer when the
    innermost import holding P is declared in a file we own. A component's
    own nested import is answered in the component's files (dl-nested): charging it
    to the outer importer would force a second answer or an override."""
    chain = col.import_chain(p)
    return bool(chain) and not col.mirrored(chain[-1]["row"][0])


def slots(col, ours=True):
    """Slots of the collection's mirrored imports (portability.html dl-slots): the
    id'd elements whose own text carries an [ADAPT]/[PROJECT] marker, each one
    address the importer answers. OURS=False gives the slots of components'
    nested imports instead. -> ({(path, id): markers}, [files with a marker
    outside any id'd element: unaddressable, upstream's])."""
    out, stray = {}, []
    for p, s in col.specs.items():
        if not col.mirrored(p) or slot_is_ours(col, p) != ours:
            continue
        n = 0
        for eid in s.elems:
            k = len(MARKER_RE.findall(own_visible(s, eid)))
            if k:
                out[(p, eid)] = k
                n += k
        if len(MARKER_RE.findall(marker_visible(s.raw))) > n:
            stray.append(p)
    return out, stray


def slot_dispositions(col):
    """What the importer's own files say about each slot: answers (claims
    carrying rel="resolves" to it, a does-not-apply answer included) and open
    items (rows id'd open-… linking it). -> (answers, opens), each
    {(path, id): [(path, claim id)]}."""
    answers, opens = {}, {}
    for p, s in col.specs.items():
        if col.mirrored(p):
            continue
        for l in s.links:
            tp, fr = resolve(p, l["href"])
            tp = tp or p
            if not fr:
                continue
            if l["rel"] == "resolves":
                who = answers.setdefault((tp, fr), [])
                if (p, l["src"]) not in who or l["src"] is None:
                    who.append((p, l["src"]))  # one claim linking twice is one answer
            elif (
                l["src"]
                and s.tags.get(l["src"]) == "tr"
                and l["src"].startswith("open-")
            ):
                who = opens.setdefault((tp, fr), [])
                if (p, l["src"]) not in who:
                    who.append((p, l["src"]))
    return answers, opens


def resolves_when(spec, rid):
    """The open row's last cell, what resolves it ('' when empty or TBD)."""
    tds = re.findall(r"<td\b[^>]*>(.*?)</td>", spec.element(rid), re.S)
    text = norm(tds[-1]) if len(tds) >= 2 else ""
    return "" if text.upper() in ("", "TBD", "TODO", "?") else text


def slot_failures(col):
    """The slot gate: every mirrored slot has one disposition in the
    importer's own content; an answer names a slot that exists and is
    mirrored; a slot is answered once (one value, one home)."""
    fails = []
    found, stray = slots(col)
    theirs, _ = slots(col, ours=False)
    answers, opens = slot_dispositions(col)
    for key, who in list(opens.items()):
        good = [w for w in who if resolves_when(col.specs[w[0]], w[1])]
        for w in who:
            if w not in good and key in found:
                fails.append(
                    f"[slot] {addr(*w)} opens {addr(*key)} but states nothing in its last "
                    "cell: an open item says what resolves it (P6)"
                )
        if good:
            opens[key] = good
        else:
            del opens[key]
    for p in stray:
        col.fyi.append(
            f"[slot] {rel(p)}: an [ADAPT] marker outside any id'd element cannot be "
            "answered — upstream's to address"
        )
    for (tp, fr), who in sorted(answers.items()):
        named = [
            w for w in who if w[1]
        ]  # an unnamed answer is the typed-edge check's failure
        if tp not in col.specs or fr not in col.specs[tp].elems:
            continue  # the anchor check reports a missing target
        if not col.mirrored(tp):
            fails.append(
                f"[slot] {addr(*who[0])} resolves {addr(tp, fr)}, which is not mirrored "
                "content: a melded or own slot is filled in place"
            )
        elif (tp, fr) in theirs:
            fails.append(
                f"[slot] {addr(*who[0])} resolves {addr(tp, fr)}, a slot of a component's own "
                "import: the component answers it, and an answer here is a second home or an "
                "override — depend on the component's answer instead"
            )
        elif (tp, fr) not in found:
            fails.append(
                f"[slot] {addr(*who[0])} resolves {addr(tp, fr)}, which holds no slot — "
                "filled or removed upstream: delete the answer, re-home the value with "
                "its own provenance, or import melded and edit"
            )
        if len(named) > 1:
            fails.append(
                f"[slot] {addr(tp, fr)} is answered twice ({', '.join(addr(*w) for w in named)}): "
                "one value, one home"
            )
    for tp, fr in sorted(found):
        if (tp, fr) not in answers and (tp, fr) not in opens:
            fails.append(
                f"[slot] {addr(tp, fr)} has no disposition: answer it (a parameter row "
                'carrying rel="resolves" to it, with the reason when it does not apply) '
                "or open an item (a row id'd open-… linking it, stating what resolves it)"
            )
    return fails


def slots_report(col):
    """start: every slot of the mirrored imports and its disposition."""
    found, _ = slots(col)
    if not found:
        return
    answers, opens = slot_dispositions(col)
    print()
    print(
        f"{title('SLOTS')} ({len(found)}) — [ADAPT] choices in mirrored imports, answered here:"
    )
    for tp, fr in sorted(found):
        if (tp, fr) in answers:
            how = "answered by " + ", ".join(addr(*w) for w in answers[(tp, fr)])
        elif (tp, fr) in opens:
            how = "open at " + ", ".join(addr(*w) for w in opens[(tp, fr)])
        else:
            how = (
                status("OPEN")
                + " no disposition: the gate refuses the commit until one exists"
            )
        print(f"  {addr(tp, fr)}: {how}")


# The footer every main carries (portability.html version record): source,
# then " @ COMMIT" in a copy, then attribution and license as this revision
# states them. A year change here travels with the upgrade that brings it.
ATTRIBUTION_SOURCE = "github.com/claybford/live-spec"
ATTRIBUTION_URL = "https://" + ATTRIBUTION_SOURCE
ATTRIBUTION = "Clayton Ford, 2026. MIT."
FOOTER_RE = re.compile(
    re.escape(ATTRIBUTION_SOURCE)
    + r"(?: @ (?:[0-9a-f]{7,40}|\[ADAPT:[^\]]*\]))?\. "
    + re.escape(ATTRIBUTION)
)


def attribution_failure(path, raw):
    """A main whose last line does not carry the attribution and license."""
    foot = footer_comment(raw)
    if foot and FOOTER_RE.search(foot):
        return None
    return (
        f"[attribution] {rel(path)}: main's last line must be the footer comment "
        f"<!-- {ATTRIBUTION_SOURCE} @ COMMIT. {ATTRIBUTION} --> (COMMIT: the live-spec commit "
        f'this copy came from; the source itself omits " @ COMMIT"); attribution and license '
        f"travel with every copy (live-spec.html#dl-attribution)"
    )


def tool_root():
    """The directory holding this instance's tool set (util/, models/, hooks/).
    A hook may load a bytecode-cached copy under .git; LSPEC_TOOL_ROOT names
    the repository root so __file__-relative lookups still resolve there."""
    return os.environ.get("LSPEC_TOOL_ROOT") or os.path.dirname(
        os.path.abspath(globals().get("__file__") or "lspec.py")
    )


def required_tooling():
    """The instance's required files, directories and Python libraries, from
    util/required.json beside this tool: one declaration for checks, copies,
    imports and the one-command seeder. None means the set is not carried."""
    # A hook executes HEAD:lspec.py with no __file__; its working repository
    # root is then the tool's directory for this read.
    path = os.path.join(tool_root(), "util", "required.json")
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    if (
        not isinstance(data.get("files"), list)
        or not isinstance(data.get("directories"), list)
        or not isinstance(data.get("python_libraries"), dict)
    ):
        return None
    return data


REQUIRED_TOOLING = required_tooling()
TOOLSET_FILES = tuple(
    name for name in (REQUIRED_TOOLING or {}).get("files", []) if name != "lspec.py"
)


def toolset_failures(col):
    """An instance that carries lspec.py carries the rest of the tool set at
    the same revision: the stylesheet, the launchers, the line-ending
    attributes, the gate hook sources and find's model (the seed's tooling
    paragraph; dl-rule-locality, dl-substrate). Judged against the selected
    basis, beside main; a bare template, with no lspec.py, is not an instance
    yet."""
    root = os.path.dirname(col.main)
    at = col._exists if hasattr(col, "_exists") else os.path.exists
    if not at(os.path.join(root, "lspec.py")):
        return []
    hint = (
        "the instance carries the whole tool set at one revision; copy it from "
        "the same live-spec commit (python3 lspec.py hook --help)"
    )
    if REQUIRED_TOOLING is None:
        return [f"[toolset] util/required.json is missing beside lspec.py — {hint}"]
    out = []
    for name in TOOLSET_FILES:
        if not at(os.path.join(root, name)):
            out.append(f"[toolset] {name} is missing beside lspec.py — {hint}")
    for name in GATE_HOOKS + ("post-commit",):
        if not at(os.path.join(root, "hooks", name)):
            out.append(f"[toolset] hooks/{name} is missing — {hint}")
    # The four hooks source this selector; it is carried with the hook set.
    if not at(os.path.join(root, "hooks", "python.sh")):
        out.append(f"[toolset] hooks/python.sh is missing — {hint}")
    for name in MODEL_PINS:
        if not at(os.path.join(root, MODEL_DIR, name)):
            out.append(
                f"[toolset] {posix(os.path.join(MODEL_DIR, name))} is missing — "
                "find's model travels with the tool; copy it from the same live-spec commit"
            )
    return out


# The seed's core parts (dl-seedcore): (id, shape, label, level). "required"
# fails an operating main without it; "advised" is a note; "seed" is only
# supplied at graduation. Open items are found by prefix, so "open" is never
# required. A spec holding decision rows, main or supporting, keeps them in
# its "log" section beside a "fence".
SEED_CORE = (
    ("status", "p", "bootloader", "required"),
    ("directive", "p", "prime directive", "required"),
    ("conventions", "p", "operating conventions", "required"),
    ("params", "heading", "Key Parameters section", "advised"),
    ("open", "heading", "Open Items section", "seed"),
    ("log", "heading", "Decision Log section", "required"),
    ("fence", "heading", "Out of Scope section", "required"),
    ("record", "heading", "Record section", "advised"),
)
DECISION_PARTS = ("log", "fence")


def seed_shape_failures(col, path, spec):
    """The operating main carries the parts the gate and the method depend on,
    at their stable ids (dl-seedcore). Imported mains have their own roles."""
    out = []
    for eid, _, label, level in SEED_CORE:
        if level == "required" and eid not in spec.elems:
            out.append(
                f"[seed-shape] {rel(path)}: main lacks id={eid} for the {label}; "
                f"add the id to the existing part, or restore it from the seed "
                "(live-spec.html#dl-seedcore)"
            )
    return out


def decision_shape_failures(path, spec, is_main):
    """A spec holding decision rows keeps them in its decision log beside a
    scope fence (dl-seedcore); a spec with none needs neither, unless main."""
    rows = spec.rows()
    if not rows:
        return []
    out = []
    if not is_main:
        for eid in DECISION_PARTS:
            if eid not in spec.elems:
                label = "Decision Log" if eid == "log" else "Out of Scope"
                out.append(
                    f"[seed-shape] {rel(path)}: holds decision rows but no id={eid} "
                    f"for its {label} section; add the id to its heading "
                    "(live-spec.html#dl-seedcore)"
                )
    if "log" in spec.elems:
        a, b = section_span(spec, "log")
        stray = [eid for eid, _ in rows if not a <= spec.elems[eid][0] < b]
        if stray:
            out.append(
                f"[seed-shape] {rel(path)}: decision row(s) outside the id=log section: "
                + ", ".join(stray)
                + "; move them into the decision log (live-spec.html#dl-seedcore)"
            )
    return out


def structure_notes(col):
    """Advisory notes, never failures: the advised seed parts main lacks."""
    main = getattr(col, "main", None)
    imported = getattr(col, "imported", lambda p: False)
    if main not in col.specs or imported(main):
        return []
    spec = col.specs[main]
    return [
        f"{rel(main)} has no id={eid} ({label}); the seed carries one — advised, "
        "not required (live-spec.html#dl-seedcore)"
        for eid, _, label, level in SEED_CORE
        if level == "advised" and eid not in spec.elems
    ]


def check_structure(col, specimens=True, markers=True):
    """Structural failures of the collection. A defect wholly inside a
    mirrored import is upstream's to fix: it goes to col.fyi, not the result
    (portability.html participation); a melded import's defects are the importer's."""
    fails = list(col.fails)
    mirrored = getattr(col, "mirrored", lambda p: False)
    imported = getattr(col, "imported", lambda p: False)
    commit_types(col, fails)
    main = getattr(col, "main", None)
    if main is not None:
        fails += toolset_failures(col)
    if main in col.specs and (
        failure := attribution_failure(main, col.specs[main].raw)
    ):
        fails.append(failure)
    if hasattr(col, "imports") and col.imports:
        fails += slot_failures(col)
    for p, s in col.specs.items():
        if imported(p) and not mirrored(p):
            parts = [label for label, _, _ in operating_spans(s.raw)]
            if parts:
                rec = col.import_chain(p)[-1]
                fails.append(
                    f"[demote] {rel(p)}: melded content still carries operating parts "
                    f"({', '.join(parts)}) — a melded main is demoted in place: remove them, "
                    f"or let the tool: lspec import --update {rec['name']} --edits melded "
                    f"(from mirrored)"
                )
    for p, s in col.specs.items():
        if mirrored(p):
            continue
        if p == main and not imported(p):
            fails += seed_shape_failures(col, p, s)
        fails += decision_shape_failures(p, s, p == main and not imported(p))
        fails += closed_row_failures(p, s)
    for p, s in col.specs.items():
        r = rel(p)
        own = fails
        if mirrored(p):
            fails = col.fyi  # this file's defects are FYI; restored below
        idset = set(s.ids)
        for i in sorted(idset):
            if s.ids.count(i) > 1:
                fails.append(f"[dup-id] {r}: id={i!r} defined {s.ids.count(i)}x")
        for l in s.links:
            tgt, frag = resolve(p, l["href"])
            if tgt is None and frag is None:
                continue
            if tgt is None:
                if frag and frag not in idset:
                    fails.append(f"[anchor] {r}: href=#{frag} has no matching id")
            elif tgt not in col.specs:
                # Existence is checked against the selected basis (the index
                # under --staged), never the working tree: a staged link to
                # an untracked file fails, an unstaged deletion cannot.
                exists = (
                    col._exists(tgt) if hasattr(col, "_exists") else os.path.exists(tgt)
                )
                if not exists:
                    fails.append(
                        f"[anchor] {r}: href={l['href']} — file not in collection"
                    )
            elif frag and frag not in col.specs[tgt].elems:
                fails.append(
                    f"[anchor] {r}: href={l['href']} — no id {frag!r} in " f"{rel(tgt)}"
                )
            if is_dep(l) and l["src"] is None:
                fails.append(
                    f"[{l['rel']}] {r}: link to {l['href']} has no id'd ancestor "
                    f"— the {'answer' if l['rel'] == 'resolves' else 'dependent claim'} cannot be named"
                )
        for off, tag in getattr(s, "bad_deps", []):
            fails.append(
                f'[depends-on] {r}: rel="depends-on" on <{tag}>: '
                f"only <a href> carries an obligation"
            )
        for eid, _, tag in getattr(s, "watches", []):
            if tag != "tr" or not (eid or "").startswith(WATCH_PREFIX):
                fails.append(
                    f"[watch] {r}: data-watch-until on "
                    f"{'#' + eid if eid else 'an element with no id'}: it belongs on a "
                    f"watch entry, a table row whose id starts with {WATCH_PREFIX}"
                )
        for off in s.bad_sealed:
            fails.append(
                f"[sealed] {r}: data-sealed on an element with no id — "
                f"protection needs a stable anchor on the complete claim"
            )
        if re.search(r"^(?:<<<<<<< |=======$|>>>>>>> )", s.raw, re.M):
            fails.append(f"[merge] {r}: unresolved conflict markers")
        if markers and not mirrored(p):  # a mirrored import's markers are slots
            found = re.findall(r"\[(?:ADAPT|PROJECT)", marker_visible(s.raw))
            if found:
                fails.append(
                    f"[adapt] {r}: {len(found)} unresolved [ADAPT]/[PROJECT] "
                    f"marker(s) — an instance commits only readiness-green; "
                    f"validate a template with lspec check --template, and "
                    f"declare a mention <code data-literal>"
                )
        count_checksums(s, derive(s), fails, r)
        for rid, row in s.rows():
            tds = re.findall(r"<td\b[^>]*>(.*?)</td>", row, re.S)
            for index, cell in enumerate(tds):
                label = (
                    ("selection", "rejected/replaced", "reason")[index]
                    if index < 3
                    else f"cell {index + 1}"
                )
                if words(cell) > CELL_WORD_CAP:
                    fails.append(
                        f"[cell] {r}: {rid} {label} {words(cell)} words > {CELL_WORD_CAP}"
                    )
        # A row shows its own id: the first cell of every dl- and watch- row
        # opens with <code>ID</code>, the visible name references cite. The
        # label is a restatement of the id, so it is checked (dl-rowname).
        for rid, row in s.rows() + s.rows(WATCH_PREFIX):
            tds = re.findall(r"<td\b[^>]*>(.*?)</td>", row, re.S)
            got = row_label(tds[0]) if tds else None
            if got != rid:
                fails.append(
                    f"[label] {r}: {rid} first cell opens with "
                    f"{'<code>' + got + '</code>' if got else 'no label'}; "
                    f"a row shows its own id: <code>{rid}</code>"
                )
        # A reference cites the row's id as its link text (dl-rowname), so a
        # link whose text is a row id names its own target: text naming
        # another id is a stale label, typically left by a rename.
        for link in s.links:
            text = s.label(link).strip()
            if ROW_ID_TEXT.fullmatch(text):
                frag = link["href"].partition("#")[2]
                if frag != text:
                    fails.append(
                        f"[linkid] {r}: a link reads {text} but points at "
                        f"{link['href']!r}; a reference cites its target's id "
                        f"as link text (dl-rowname)"
                    )
        n = volatile_ordinals(s, col.specs)
        if n:
            fails.append(
                f"[ordinal] {r}: {n} volatile section reference(s) "
                f"(a §N citing an outside document belongs inside its link or <cite>)"
            )
        if specimens:
            for match in re.finditer(
                r'<pre\b[^>]*data-specimen="([^"]+)"[^>]*>(.*?)</pre>', s.raw, re.S
            ):
                specimen = Spec(p, html.unescape(match[2]))
                if match[1] == "seed" and (
                    failure := attribution_failure(p, specimen.raw)
                ):
                    fails.append(f"[specimen seed] {failure}")
                local_links = [
                    link
                    for link in specimen.links
                    if link["href"].partition("#")[0] and not is_external(link["href"])
                ]
                for link in local_links:
                    fails.append(
                        f"[specimen {match[1]}] [anchor] {r}: "
                        f"href={link['href']} — single-file specimens require "
                        "#fragment links for local claims, not file paths"
                    )
                # Never resolve a forbidden local link against the enclosing tree.
                specimen.links = [
                    link for link in specimen.links if link not in local_links
                ]
                embedded = SimpleNamespace(fails=[], fyi=[], specs={p: specimen})
                for failure in check_structure(
                    embedded, specimens=False, markers=False
                ):
                    fails.append(f"[specimen {match[1]}] {failure}")
        fails = own
    if markers and main is not None:
        fails += derived_status_failures(col)
    return fails


# ================================================= change classification


def classify(cur, base):
    """Per-id status between two Spec versions of one file.
    -> dict id -> ('unchanged'|'changed'|'moved'|'added'|'removed', detail)"""
    out = {}
    if base is None:
        return {i: ("added", None) for i in cur.elems}
    base_by_text = {}
    for i in base.elems:
        base_by_text.setdefault((base.tags.get(i), base.sig(i)), []).append(i)
    claimed = set()
    for i in cur.elems:
        if i in base.elems:
            out[i] = (
                ("unchanged", None)
                if cur.sig(i) == base.sig(i)
                else ("changed", sig_views(base.sig(i), cur.sig(i)))
            )
        else:
            cands = [
                b
                for b in base_by_text.get((cur.tags.get(i), cur.sig(i)), [])
                if b not in cur.elems and b not in claimed
            ]
            if cands:
                claimed.add(cands[0])
                out[i] = ("moved", cands[0])
            else:
                out[i] = ("added", None)
    for b in base.elems:
        if b not in cur.elems and b not in claimed:
            out[b] = ("removed", None)
    return out


def shorten(s, n=70):
    return s if s is None or len(s) <= n else s[: n - 1] + "…"


# =========================================================== obligations
# Review debt derived from typed edges and git history: what is owed, why,
# and what retires it. Nothing here writes state.


def target_dirty(path, frag, cache):
    """Compare claim existence/text in HEAD, index and worktree independently.
    A staged edit hidden by a worktree revert still counts; unrelated rows do not.
    """
    if path not in cache:
        try:
            try:
                working = Spec(path)
            except FileNotFoundError:
                working = None
            cache[path] = (file_at("HEAD", path), file_staged(path), working)
        except (HistoryUnavailable, OSError):
            return True  # unavailable evidence must not imply a clean target
    values = [
        (frag in spec.elems, spec.sig(frag)) if spec else (False, None)
        for spec in cache[path]
    ]
    return any(value != values[0] for value in values[1:])


def owed_reviews(col, dirty_paths=None, basis="HEAD", pending_seeds=()):
    """-> list of dicts: dependent (path,src), target (path,frag), kind,
    baseline, note. Unknown history is reported separately from new links.
    basis is the tree the target text is read from: a commit ref (default
    HEAD) or 'staged' for the index (the commit-msg gate's candidate).
    pending_seeds are canonical dependent-file paths whose lineage a pending
    `seed:` commit re-instantiates: its boundary discards their prior
    obligations, so edges from those files are not computed at all."""
    owed = []
    root = repo_root()
    if root is None:
        return [
            {
                "dependent": (fp, l["src"]),
                "target": (tp, fr),
                "kind": "unknown",
                "baseline": None,
                "note": "not a git checkout",
            }
            for fp, l, tp, fr in col.depends_on_edges()
        ]
    if head_status() == "unborn":
        # No committed state: nothing is owed against, and nothing is unknown.
        return [
            {
                "dependent": (fp, l["src"]),
                "target": (tp, fr),
                "kind": "unknown",
                "baseline": None,
                "note": "no commits yet",
                "incomplete": "no commits yet",
            }
            for fp, l, tp, fr in col.depends_on_edges()
            if l["src"] is not None
        ]
    read_basis = _basis_read_ref(basis, root)
    cache, seen, dirty_cache = {}, {}, {}
    mirrored = getattr(col, "mirrored", lambda p: False)
    for fp, l, tp, fr in col.depends_on_edges():
        if l["src"] is None or mirrored(fp):
            continue
        if fp in pending_seeds:
            continue
        pair = (fp, l["src"], tp, fr)
        try:
            base, how = review_baseline(
                fp,
                l["src"],
                l["href"],
                "HEAD" if basis == "staged" else read_basis,
                label="HEAD" if basis == "staged" else basis,
            )
            rec = {
                "dependent": (fp, l["src"]),
                "target": (tp, fr),
                "baseline": base,
                "how": how,
            }
            if base is None:
                rec.update(kind="new", note="link not yet committed")
                owed.append(rec)
                seen[pair] = rec
            else:
                key = (base, tp)
                if key not in cache:
                    cache[key] = file_at(base, tp)
                bkey = (basis, tp)
                if bkey not in cache:
                    cache[bkey] = spec_at_basis(tp, read_basis, label=basis)
                bspec, hspec = cache[key], cache[bkey]
                if hspec is None or fr not in hspec.elems:
                    rec.update(kind="removed", note=f"{addr(tp, fr)} not at {basis}")
                    owed.append(rec)
                    seen[pair] = rec
                    continue
                btext = bspec.sig(fr) if bspec else None
                htext = hspec.sig(fr)
                if btext is None:
                    # id absent at baseline: renamed or new -> address-only if some element had this text
                    same = [
                        i
                        for i in (bspec.elems if bspec else [])
                        if bspec.sig(i) == htext
                    ]
                    rec.update(
                        kind="address",
                        note=f"id absent at baseline"
                        + (f" (text matches former {same[0]!r})" if same else ""),
                    )
                    owed.append(rec)
                    seen[pair] = rec
                elif btext != htext:
                    rec.update(kind="content", note=sig_views(btext, htext))
                    owed.append(rec)
                    seen[pair] = rec
                # moved source: same href in baseline file under a different source id —
                # reported only when the pair owes nothing else (one line per obligation)
                source_key = (base, fp)
                if source_key not in cache:
                    cache[source_key] = file_at(base, fp)
                bfp = cache[source_key]
                if bfp and pair not in seen:
                    prior = [
                        x["src"]
                        for x in bfp.links
                        if x["href"] == l["href"] and is_dep(x) and x["src"]
                    ]
                    if prior and l["src"] not in prior:
                        rec = {
                            "dependent": (fp, l["src"]),
                            "target": (tp, fr),
                            "baseline": base,
                            "how": how,
                            "kind": "source-moved",
                            "note": f"claim was {prior[0]!r} at baseline",
                        }
                        owed.append(rec)
                        seen[pair] = rec
        except HistoryUnavailable as e:
            # Incomplete evidence supersedes any earlier classification of this pair.
            if pair in seen:
                owed.remove(seen.pop(pair))
            rec = {
                "dependent": (fp, l["src"]),
                "target": (tp, fr),
                "baseline": None,
                "kind": "unknown",
                "note": str(e),
            }
            if isinstance(e, HistoryIncomplete):
                rec["incomplete"] = str(e)
            if dirty_paths and tp in dirty_paths:
                rec["dirty"] = True
            owed.append(rec)
            seen[pair] = rec
            continue
        if dirty_paths and tp in dirty_paths and target_dirty(tp, fr, dirty_cache):
            if pair in seen:
                seen[pair]["dirty"] = True
            else:
                rec = {
                    "dependent": (fp, l["src"]),
                    "target": (tp, fr),
                    "baseline": base,
                    "how": how,
                    "kind": "uncommitted",
                    "note": "target has uncommitted changes; nothing clears until committed",
                }
                owed.append(rec)
                seen[pair] = rec
    return owed


FETCH_HINT = "git fetch --unshallow (or --deepen=N) and rerun"


def incomplete_line(owed, prefix="REVIEW"):
    """The one line an incomplete history gets, or None. Shallow: a condition
    naming the fetch, with no rows beneath it (nothing is owed, nothing is
    cleared). Unborn: nothing is owed yet. Rows that fetching cannot cure —
    a rename under identical text — are not here; they keep their rows."""
    rows = [r for r in owed if r.get("incomplete")]
    if not rows:
        return None
    if rows[0]["incomplete"] == "no commits yet":
        return (
            f"{title(prefix + ' OWED')}: none yet — no commits; "
            "obligations begin at the first commit"
        )
    dirty = sum(1 for r in rows if r.get("dirty"))
    return (
        f"{prefix} CLEARANCE UNKNOWN — shallow clone: {len(rows)} depends-on edge(s) "
        f"not evaluated; nothing is owed or cleared until history is complete: {FETCH_HINT}"
        + (f"; {dirty} target(s) have uncommitted changes" if dirty else "")
    )


# A value: a number followed by a unit-like word ("88 mm", "120 kW", "40 words").
LITERAL_RE = re.compile(
    r"(?<![\w.,/-])(\d+(?:[.,]\d+)?)\s?([A-Za-z%°µ][A-Za-z%°µ/]*)\b"
)
CONTAINERS = {
    "html",
    "body",
    "main",
    "nav",
    "section",
    "article",
    "table",
    "tbody",
    "thead",
    "ul",
    "ol",
    "div",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
}


def shared_literals(col):
    """Advisory (B3): claims with no depends-on edge in or out whose own text
    states the same number-with-unit literal as another such claim. A real
    dependency that was never encoded is the failure one-hop reconciliation
    cannot catch; sharing a value is the cheapest surface it leaves. Count
    nouns are excluded (they are wired as count checksums). -> [(literal,
    [(path, id), ...])], never an obligation."""
    edged = set()
    for fp, l, tp, fr in col.depends_on_edges():
        edged.add((fp, l["src"]))
        edged.add((tp, fr))
    counted = set()
    for s in col.specs.values():
        counted |= set(derive(s))
    by_literal = {}
    for p, s in col.specs.items():
        for eid in s.elems:
            if (p, eid) in edged or s.tags.get(eid) in CONTAINERS:
                continue
            own, _ = own_parts(s, eid)
            for m in LITERAL_RE.finditer(own):
                unit = m.group(2).lower()
                if unit in counted or unit.rstrip("s") in counted:
                    continue
                by_literal.setdefault(f"{m.group(1)} {unit}", set()).add((p, eid))
    return sorted(
        (lit, sorted(claims)) for lit, claims in by_literal.items() if len(claims) > 1
    )


def print_shared_literals(col):
    pairs = shared_literals(col)
    if not pairs:
        return
    print()
    print(
        f"{status('ADVISORY')} — edgeless claims sharing a literal ({len(pairs)}); a shared value may be "
        "an unencoded dependency, or a copy:"
    )
    for lit, claims in pairs:
        print(f"  {lit!r}: " + ", ".join(addr(*c) for c in claims))


def print_owed(owed, prefix="REVIEW", col=None):
    line = incomplete_line(owed, prefix)
    if line:
        print(line)
    owed = [r for r in owed if not r.get("incomplete")]
    if not owed:
        if not line:
            print(
                f"{title(prefix + ' OWED')}: {paint('none', 'green')}"
            )  # nothing owed: no alarm
        return
    print(
        paint(f"{prefix} OWED ({len(owed)})", "bold", "yellow")
    )  # debt: the whole line alarms
    if any(r["kind"] == "unknown" for r in owed):
        hint = command(col, "review", "CLAIM") if col else "lspec review CLAIM"
        print(
            f"  CLEARANCE {status('UNKNOWN')}: the available history is ambiguous about these edges; "
            f"review each against committed state and record it with {cmd(hint)}."
        )
    for r in owed:
        d, t = r["dependent"], r["target"]
        line = f"  {addr(*d)}  depends-on {addr(*t)}  {paint('[' + r['kind'] + ']', 'yellow')}"
        if r.get("dirty"):
            line += "  [target has uncommitted changes; nothing clears until committed]"
        if col:
            line += load_hint(col, d[0], t[0])
        if r["kind"] == "content":
            b, h = r["note"]
            print(line)
            print(f"    {shorten(b)}\n    → {shorten(h)}")
        else:
            print(line + (f"  {r['note']}" if r.get("note") else ""))
        if r.get("baseline"):
            print(paint(f"    baseline {r['baseline'][:7]} ({r['how']})", "grey"))


def head_edges(col, root):
    """Depends-on edges as of HEAD: (fp, link, tp, fr). Files identical in
    HEAD and the index contribute the collection's own edges; changed or
    deleted files are read from their HEAD trees, so an obligation a staged
    deletion would remove is still visible to the gate."""
    files = set(col.specs)
    for n in staged_names(root):
        if n.endswith(".html"):
            files.add(canon(os.path.join(root, n)))
    edges = []
    for p in sorted(files):
        s = file_at("HEAD", p)  # None: the file is new in this commit
        if s is None or col.mirrored(p):
            continue
        for l in s.links:
            if not is_dep(l) or l["src"] is None:
                continue
            tgt, fr = resolve(p, l["href"])
            if tgt is None and fr is None:
                continue
            edges.append((p, l, tgt or p, fr))
    return edges


def subject_claims(subject):
    """-> (named review claims, is_seed) from a commit subject. The parse
    matches review_baseline's exactly; body lines never type a commit."""
    review = subject_type(subject, "review")
    named = {c.strip() for c in review.split(",")} if review is not None else set()
    return named, subject_type(subject, "seed") is not None


def disappear_cause(r, col):
    """Why a HEAD obligation has no candidate counterpart. -> (cause, blocks).
    Proven claim deletion or reversion retires the debt. A removed dependency
    of a surviving claim needs a recorded review; unavailable evidence blocks."""
    fp, src = r["dependent"]
    tp, fr = r["target"]
    try:
        s = col.specs.get(fp)
        if s is None:
            return "dependent file removed", False
        if src not in s.elems:
            return "claim deleted", False
        if r["kind"] == "unknown":
            return f"clearance cannot be established ({r['note']})", True
        links = [l for l in s.links_in(src) if is_dep(l)]
        if not any(
            (resolve(fp, l["href"])[0] or fp, resolve(fp, l["href"])[1]) == (tp, fr)
            for l in links
        ):
            return "dependency removed; record a review of the surviving claim", True
        # The link stands, so the obligation left only if the target's staged
        # text equals the baseline text; anything less established blocks.
        base = r.get("baseline")
        if base is None:
            return "clearance cannot be established (no baseline tree)", True
        bspec = file_at(base, tp)
        staged = spec_at_basis(tp, "staged")
        if (
            bspec is None
            or fr not in bspec.elems
            or staged is None
            or fr not in staged.elems
        ):
            return "clearance cannot be established (target id absent at a tree)", True
        if bspec.sig(fr) == staged.sig(fr):
            return "content reverted to baseline", False
        return "clearance cannot be established (text differs without a baseline)", True
    except HistoryUnavailable as e:
        return f"clearance cannot be established ({e})", True


def renamed_from(root, new_abs):
    """The repo-relative OLD path if the staged diff renames something onto
    new_abs, else None. Lets the gate recover the baseline collection across
    a main rename instead of treating the old tree as absent."""
    out = git(
        "diff",
        "--cached",
        "--find-renames",
        "--name-status",
        "-z",
        "HEAD",
        cwd=root,
        check=False,
    )
    parts = out.split("\0")
    i = 0
    while i < len(parts):
        e = parts[i]
        i += 1
        if not e:
            continue
        if e[0] in "RC":
            if i + 1 > len(parts):
                break
            old, new = parts[i], parts[i + 1]
            i += 2
            if canon(os.path.join(root, new)) == new_abs:
                return old
    return None


def head_collection(col):
    """MAIN's collection at HEAD, following a staged rename of main. Raises
    HistoryUnavailable when the baseline cannot be read completely. HEAD's
    own findings (a second operating main, an orphan, a ghost row) leave it
    readable: they are judged on the staged candidate, which is how a commit
    repairs a HEAD that predates a rule (watch-headrule)."""
    head = Collection(rel(col.main), basis="HEAD")
    if col.main not in head.specs:
        old = renamed_from(repo_root(), col.main)
        if old:
            head = Collection(old, basis="HEAD")
    if head.read_fails:
        raise HistoryUnavailable("; ".join(head.read_fails))
    return head


def within(spec, inner, outer):
    """INNER's element lies inside OUTER's in SPEC (a nested claim)."""
    if inner not in spec.elems or outer not in spec.elems:
        return False
    s, e = spec.elems[outer]
    a, b = spec.elems[inner]
    return s <= a and b <= e


def review_offenders(named, changed, head_specs, staged_specs, retired):
    """Claims a review: commit changes without naming them. A review changes
    the claims it names (and claims nested in them); the one other change it
    may carry is the deletion of a target whose edge from a named claim it
    retires. Anything else rode in under the wrong type. -> [(name, kind)]"""
    by_file = {}
    for n in named:
        f, _, i = n.partition("#")
        by_file.setdefault(f, []).append(i)
    retired_targets = {
        (tp, fr) for fp, l, tp, fr in retired if f"{repo_rel(fp)}#{l['src']}" in named
    }
    out = []
    for (p, eid), kind in sorted(changed.items()):
        r = repo_rel(p)
        if eid in by_file.get(r, []):
            continue
        spec = head_specs.get(p) if kind == "removed" else staged_specs.get(p)
        if spec is not None and any(within(spec, eid, o) for o in by_file.get(r, [])):
            continue
        if kind == "removed" and (p, eid) in retired_targets:
            continue
        out.append((f"{r}#{eid}", kind))
    return out


def retired_dependencies(col):
    """HEAD edges removed or redirected while their source claim survives.
    Compare edges, not outstanding debt: removing a target and edge together
    must still record a disposition. Deleted sources need no review.
    """
    if head_status() == "unborn":
        return []
    head = head_collection(col)
    current = {(fp, l["src"], tp, fr) for fp, l, tp, fr in col.depends_on_edges()}
    return [
        (fp, l, tp, fr)
        for fp, l, tp, fr in head.depends_on_edges()
        if l["src"] is not None
        and fp in col.specs
        and l["src"] in col.specs[fp].elems
        and not col.mirrored(fp)
        and (fp, l["src"], tp, fr) not in current
    ]


# =================================================================== cli
# Shared surface of the verbs: loading MAIN, runnable hints, reports.

# ---- presentation
# Color is a layer over the words, never the words: every status is a word
# (PASS, FAIL, OPEN) that survives a pipe, a log, or a terminal that renders
# the codes away before an agent reads the text. Codes are emitted only when
# the stream is a terminal (or --color=always); an agent harness that captures
# output through a pipe never sees one, whatever TERM or FORCE_COLOR it sets.
# SGR 2 (dim) is absent on purpose: Windows' console does not list it.

_COLOR = False  # stdout's decision for this run
_COLOR_MODE = "auto"  # the --color flag, so another stream can decide for itself
_SGR = {
    "bold": "1",
    "red": "31",
    "green": "32",
    "yellow": "33",
    "blue": "34",
    "magenta": "35",
    "cyan": "36",
    "grey": "90",
}
_TONE = {
    "PASS": "green",
    "RECEIPT": "green",
    "HANDOFF": "green",
    "FYI": "grey",
    "FAIL": "red",
    "UNKNOWN": "red",
    "OPEN": "yellow",
    "REOPENED": "yellow",
    "OWED": "yellow",
    "UNCOMMITTED": "yellow",
    "WATCH": "magenta",
    "SEALED": "magenta",
    "ADVISORY": "grey",
    "note": "grey",
}


def color_enabled(mode, stream):
    """--color never/always decide outright (a flag outranks the environment,
    per no-color.org); then NO_COLOR when set non-empty, TERM=dumb, and a
    stream that is not a terminal each veto. TERM alone never enables."""
    if mode == "never":
        return False
    if mode == "always":
        return True
    if os.environ.get("NO_COLOR") or os.environ.get("TERM") == "dumb":
        return False
    try:
        return os.isatty(stream.fileno())
    except (AttributeError, OSError, ValueError):
        return False


def configure_output_encoding(windows=None):
    """Windows encodes redirected stdout and stderr with the legacy locale
    (cp1252), so a report carrying Unicode (an owed-review arrow) raises
    UnicodeEncodeError and aborts the command. Make real, non-console text
    streams UTF-8. A console already speaks UTF-8 through the Windows console
    API, and an in-process stream (StringIO) is not a TextIOWrapper; both are
    left alone. POSIX behavior is unchanged."""
    if windows is None:
        windows = os.name == "nt"
    if not windows:
        return
    for stream in (sys.stdout, sys.stderr):
        if not isinstance(stream, io.TextIOWrapper) or stream.isatty():
            continue
        if (stream.encoding or "").lower().replace("-", "") == "utf8":
            continue
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass


def _native_git_binary(git_path):
    """The real Git engine beside a Windows launcher, or None.

    Git for Windows puts small shims at `<root>\\cmd\\git.exe` and
    `<root>\\bin\\git.exe`; each re-execs the engine in `<root>\\ucrt64\\bin`
    (newer installs) or `<root>\\mingw64\\bin` (older ones) on every call. A
    gate trace of one fan-in measured 6,559 launcher calls against 403 direct
    engine calls. An engine path is returned unchanged (None here)."""
    if not git_path:
        return None
    here = os.path.dirname(os.path.abspath(git_path))
    root = os.path.dirname(here)
    for engine in ("ucrt64", "mingw64"):
        candidate = os.path.join(root, engine, "bin", "git.exe")
        if not os.path.isfile(candidate):
            continue
        try:
            if os.path.samefile(candidate, git_path):
                return None
        except OSError:
            pass
        return candidate
    return None


def configure_native_git(windows=None, environ=None, which=None):
    """On Windows, make `git` resolve to Git for Windows' engine, not its
    launcher shim. Prepending the engine's directory to PATH covers every
    subprocess call site, including ones added later; only the directory is
    added, so no other program is shadowed. `LSPEC_NO_NATIVE_GIT=1` disables
    the rewrite (tests and A/B measurement), a non-launcher PATH is left
    alone, and POSIX behavior is unchanged. Returns True when PATH changed."""
    if windows is None:
        windows = os.name == "nt"
    if not windows:
        return False
    env = os.environ if environ is None else environ
    if env.get("LSPEC_NO_NATIVE_GIT"):
        return False
    which = shutil.which if which is None else which
    path = env.get("PATH", "")
    try:
        resolved = which("git", path=path)
    except (OSError, TypeError):
        return False
    engine = _native_git_binary(resolved)
    if engine is None:
        return False
    engine_dir = os.path.dirname(engine)
    parts = [p for p in path.split(os.pathsep) if p]
    for part in parts:
        try:
            if os.path.samefile(part, engine_dir):
                return False
        except OSError:
            if os.path.normcase(os.path.abspath(part)) == os.path.normcase(
                os.path.abspath(engine_dir)
            ):
                return False
    env["PATH"] = os.pathsep.join([engine_dir] + parts)
    return True


def paint(text, *styles, stream=None):
    """STREAM names a stream other than stdout (stderr); it decides for itself."""
    on = _COLOR if stream is None else color_enabled(_COLOR_MODE, stream)
    if not on or not styles:
        return str(text)
    return "".join(f"\x1b[{_SGR[s]}m" for s in styles) + str(text) + "\x1b[0m"


def title(text):
    """A section title: bold and blue, the words unchanged. Blue is the one
    basic hue no status uses, so a title never reads as a verdict."""
    return paint(text, "bold", "blue")


def status(word):
    """A status word in its tone; an unknown word is left plain."""
    tone = _TONE.get(word)
    return paint(word, tone) if tone else str(word)


def cmd(text):
    """A runnable hint: cyan, never wrapped, never prefixed."""
    return paint(text, "cyan")


CHANGE_TAG = re.compile(r"\((?:added|changed|removed)\)")
EVIDENCE_ADDR = re.compile(r"[\w./-]+#[\w.-]+")
TRUNCATED = re.compile(r"^(\s*)(.*?)(\[\+\d+ chars: )(.*)\]$")
EVIDENCE_KINDS = ("decision row", "watch entry", "sealed claim", "linked source")
MISSING_LINK = "missing — the link does not resolve"


def style_inline(text):
    """Colour an evidence line's generated tokens: change tags yellow,
    addresses bold, a broken link red. Free text passes through."""
    text = CHANGE_TAG.sub(lambda m: paint(m.group(0), "yellow"), text)
    text = EVIDENCE_ADDR.sub(lambda m: paint(m.group(0), "bold"), text)
    if MISSING_LINK in text:
        text = text.replace(MISSING_LINK, paint(MISSING_LINK, "red"))
    return text


def evidence_line(line):
    """An evidence line, coloured by its generated shape; the words never
    change. The derived view, sealed excerpts and row lists all route here."""
    m = re.match(r"^(\s*)(was|now):(.*)$", line)
    if m:
        tone = "grey" if m.group(2) == "was" else "bold"
        return m.group(1) + paint(m.group(2) + ":", tone) + style_inline(m.group(3))
    if line.startswith("bootloader "):
        return (
            paint("bootloader", "bold", "blue")
            + " "
            + style_inline(line[len("bootloader ") :])
        )
    if line.startswith(
        (
            "every source the status line links",
            "sources a changed or removed clause linked",
        )
    ):
        return title(line)
    if line.startswith("the status line links changed source(s):"):
        lead, _, rest = line.partition(":")
        return paint(lead + ":", "yellow") + style_inline(rest)
    prefix = ""
    for kind in EVIDENCE_KINDS:
        if line.startswith(kind + " "):
            prefix = paint(kind, "grey")
            line = line[len(kind) :]
            break
    m = TRUNCATED.match(line)
    if m:
        return (
            prefix
            + m.group(1)
            + style_inline(m.group(2))
            + paint(m.group(3), "grey")
            + cmd(m.group(4))
            + paint("]", "grey")
        )
    return prefix + style_inline(line)


def deliver(path, raw):
    """Print a spec whole between header and end lines (show FILE)."""
    r = rel(path)
    print(f"==== {r} — {len(raw.splitlines())} lines ====")
    print(raw)
    print(f"==== end {r} ====")


def command(col, verb, *args):
    """Runnable hints retain MAIN and quote paths; no persistent session state."""
    return shlex.join(["python3", "lspec.py", "--main", rel(col.main), verb, *args])


def load_hint(col, *paths):
    """Suffix naming every non-main file the line touches, so a crossing tells
    the agent to read that file whole at the moment it would otherwise skim."""
    seen = [p for i, p in enumerate(paths) if p != col.main and p not in paths[:i]]
    return "".join(f"  (read whole: {rel(p)})" for p in seen)


def default_main():
    """The open request's MAIN, else live-spec.html when present."""
    if repo_root() is not None:
        request = read_state("request.json")
        if request and request.get("main"):
            return os.path.join(repo_root(), request["main"])
    return "live-spec.html" if os.path.exists("live-spec.html") else None


def load(args, basis="worktree"):
    main = args.main or default_main()
    if basis == "worktree":
        if main is None or not os.path.exists(main):
            print("lspec: no MAIN (pass --main PATH)", file=sys.stderr)
            sys.exit(2)
    else:
        if main is None or repo_root() is None:
            print("lspec: --staged requires a git checkout and MAIN", file=sys.stderr)
            sys.exit(2)
        if spec_at_basis(main, "staged") is None:
            print(
                f"lspec: {main} is not in the index (nothing staged to check)",
                file=sys.stderr,
            )
            sys.exit(2)
    return Collection(main, basis=basis)


def row_decision(row):
    """Decision-cell text only: attributes and presentation are not a decision."""
    return tuple(norm(cell) for cell in re.findall(r"<td\b[^>]*>(.*?)</td>", row, re.S))


# ============================================================ commit gate
# reconcile runs every check against the staged candidate and lists what is
# open. Mechanical items clear when the files are fixed. Judgment items are
# answered one at a time, each with a token shown only beside its evidence;
# a tick holds while its item's evidence is unchanged. A cleared checklist
# issues a receipt bound to HEAD, the index, the checker, the subject and the
# answers; the hooks only confirm that the commit matches it.

SUBJECT_MAX = 72
PLACEHOLDER_ID = re.compile(r"(?:tmp|temp|placeholder|todo|xxx)(?:[-_\d]|$)", re.I)
# A lone dash is the ordinary idiom for "none" in a cell and is not a placeholder;
# a run of dashes, dots or an ellipsis is.
PLACEHOLDER_TEXT = re.compile(
    r"(?:(?:TMP|TEMP|TODO|TBD|FIXME|XXX|PLACEHOLDER)[A-Z0-9_-]*" r"|[.?…]+|[–—-]{2,})"
)
PROVISIONAL_RE = re.compile(r"\bprovisional\s*\(", re.I)
# In a table row a bare status word is a status token (the seed's own vocabulary),
# so the row must link the open item that closes it; in prose only the token
# form provisional(source) counts, or P6's own discussion would trip the check.
PROVISIONAL_ROW_RE = re.compile(r"\bprovisional\b", re.I)
CAVEAT_RE = re.compile(
    r"\bas[ -](?:of|at)\s+(?:\d{4}|\d{1,2}[/.-]\d"
    r"|(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+\d)",
    re.I,
)
EMPTY_CHECKED = set(BLOCK_TAGS) - {"br", "hr", "td", "th"}
TRAILER_RE = re.compile(r"^[A-Za-z][A-Za-z0-9-]*: \S")
# Legal answers per item kind: answer -> (needs --ref, needs --reason).
ANSWERS = {
    "read": {"read-whole": (False, False)},
    "neighbor": {"holds": (False, False), "deferred": (False, True)},
    "sealed": {"decision": (True, False), "correction": (False, True)},
    "confirm": {"confirmed": (False, True)},
    "reseed": {"reseed": (False, True)},
    "derived": {
        "rederived": (False, False),
        "rechecked": (False, True),
        "consistent": (False, True),
        "unaffected": (False, True),
        "deferred": (True, True),
    },
    "removed": {"replaced": (True, False), "retired": (False, True)},
    "cause": {
        "established": (True, True),
        "unverified": (True, False),
        "recurrence": (True, False),
    },
    "watched": {"watched": (True, False), "none": (False, False)},
    "cross-parent": {"holds": (False, True)},
    "disposition": {"intended": (True, True)},
    "decided": {"decided": (True, False), "none": (False, False)},
    "described": {
        "pointed": (True, False),
        "retained": (True, True),
    },
    "import": {"adopted": (False, True), "updated": (False, False)},
    "inherit": {
        "keep": (False, False),
        "modify": (False, True),
        "reopen": (True, False),
        "delete": (False, True),
    },
    # Waivers: a check that infers a defect from a surface form can be wrong
    # about the claim, so it takes an answer with a reason, recorded in the
    # trailer. Where the form is the defect (an empty cell, an unlinked
    # [WATCH], a provisional value with no link) there is nothing to waive.
    "caveat": {"quoted": (False, True), "historical": (False, True)},
    "placeholder": {"literal": (False, True)},
    "empty": {"structural": (False, True)},
}
REF_NAMES = {
    "read-whole": "ID",
    "decision": "ROW",
    "replaced": "ROW",
    "established": "WATCH",
    "reopen": "ROW",
    "unverified": "WATCH",
    "recurrence": "ROW",
    "watched": "WATCH",
    "decided": "ROW",
    "pointed": "PASSAGE",
    "retained": "PASSAGE",
    "deferred": "ROW",
    "correction": "ROW",
    "intended": "ID",
}
# A correction names the decision row it restores, or is held for a later
# session's confirmation: --ref is optional, and the two forms differ in effect.
REF_OPTIONAL = {"correction"}
WAIVABLE = ("caveat", "placeholder", "empty")
VIEW_SOURCE_CAP = 400  # chars of a linked source shown on the view item when no clause under test links it
QUESTION_ORDER = (
    "read",
    "reseed",
    "caveat",
    "placeholder",
    "empty",
    "sealed",
    "confirm",
    "removed",
    "cause",
    "watched",
    "decided",
    "described",
    "import",
    "inherit",
    "derived",
    "neighbor",
)
# Sealed records in commit trailers, newest first decides a claim's state.
CORRECTION_RE = re.compile(
    r"^Reconciled: correction (\S+) (?:per (\S+)|\(awaiting confirmation\))"
    r" \u2014 (.*)$",
    re.M,
)
CONFIRMED_RE = re.compile(
    r"^Reconciled: (?:confirmed (\S+) \u2014 .*|decision (\S+) by \S+)$", re.M
)
HUNK_RE = re.compile(r"^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@")


class GateContext(SimpleNamespace):
    """Everything one checklist computation read: staged and HEAD collections,
    changed claims, the request and the subject."""


def own_parts(spec, eid):
    """A claim's own text and cited structure (links and images, in order),
    excluding id'd descendants: a container whose only change is inside a
    nested claim has not itself changed."""
    s, e = spec.elems[eid]
    inner = sorted(
        v for i, v in spec.elems.items() if i != eid and s < v[0] and v[1] <= e
    )
    pieces, pos = [], s
    for a, b in inner:
        if a < pos:
            continue
        pieces.append(spec.raw[pos:a])
        pos = b
    pieces.append(spec.raw[pos:e])
    links = [(l["href"], l["rel"] or "") for l in spec.own_links(eid)]
    # <code> is a mention, not a stated value: the seed's status line names the
    # provisional token without stating a provisional value.
    own = re.sub(r"<code\b[^>]*>.*?</code>", " ", " ".join(pieces), flags=re.S)
    return claim_text(own), links


def changed_claims(head_specs, staged_specs):
    """{(path, id): kind} for ids added, changed (own text or links) or
    removed between HEAD and the staged candidate."""
    out = {}
    for p in set(head_specs) | set(staged_specs):
        hs, ss = head_specs.get(p), staged_specs.get(p)
        if hs is ss:
            continue  # parsed_blob interns the same path and blob across bases
        for eid in (ss.elems if ss else {}):
            if hs is None or eid not in hs.elems:
                out[(p, eid)] = "added"
            elif own_parts(hs, eid)[0] != own_parts(ss, eid)[0] or hs.struct(
                eid, own=True
            ) != ss.struct(eid, own=True):
                out[(p, eid)] = "changed"
        for eid in (hs.elems if hs else {}):
            if ss is None or eid not in ss.elems:
                out[(p, eid)] = "removed"
    return out


def id_parents(spec):
    """{id: nearest id'd ancestor or None}, from the parser's element spans."""
    out, stack = {}, []
    for eid, (lo, hi) in sorted(
        spec.elems.items(), key=lambda kv: (kv[1][0], -kv[1][1])
    ):
        while stack and not (stack[-1][1] <= lo < stack[-1][2] and hi <= stack[-1][2]):
            stack.pop()
        out[eid] = stack[-1][0] if stack else None
        stack.append((eid, lo, hi))
    return out


def claims_now_differ(head_specs, staged_specs, edited):
    """{(path, id): kind} for claims that now say something else: every
    element EDITED (changed_claims: which element was edited), plus each
    id'd ancestor whose whole signature differs of an element edited, or
    moved to another container (both its old and new containers), nested
    edits included. A claim's citers and dependents are answered on this
    result; what a commit edited stays answered on EDITED (dl-twochanges).
    Only ancestors of edited or moved elements are compared, so the cost
    follows the edit, not the collection."""
    out = dict(edited)
    for p in set(head_specs) & set(staged_specs):
        hs, ss = head_specs[p], staged_specs[p]
        moved = []
        hp = id_parents(hs) if hs.raw != ss.raw else {}
        sp = id_parents(ss) if hp else {}
        for eid in hp.keys() & sp.keys():
            if hp[eid] != sp[eid]:
                moved += [(hs, eid), (ss, eid)]
        starts = [
            (ss if kind != "removed" else hs, eid)
            for (q, eid), kind in edited.items()
            if q == p
        ]
        for spec, eid in starts + moved:
            if eid not in spec.elems:
                continue
            lo, hi = spec.elems[eid]
            for aid, (a, b) in spec.elems.items():
                if aid == eid or (p, aid) in out or not (a <= lo and hi <= b):
                    continue
                if aid in hs.elems and aid in ss.elems and hs.sig(aid) != ss.sig(aid):
                    out[(p, aid)] = "changed"
    return out


def changed_rows(ctx):
    """Decision rows added or with changed cells in this commit: {rid: path}."""
    out = {}
    for p, s in ctx.staged.specs.items():
        if ctx.staged.mirrored(p):
            continue
        old = dict(ctx.head_specs[p].rows()) if p in ctx.head_specs else {}
        lineage = getattr(ctx, "lineage", None) or {}
        branch = dict(lineage[p].rows()) if lineage.get(p) is not None else {}
        for rid, row in s.rows():
            if rid not in old or row_decision(old[rid]) != row_decision(row):
                if (
                    p in lineage
                    and rid in branch
                    and row_decision(branch[rid]) == row_decision(row)
                ):
                    continue  # the merged branch's row, answered there
                out[rid] = p
    return out


def find_id(ctx, ident):
    """Resolve 'id' or 'path#id' in the staged collection -> (path, id) or None."""
    path, sep, frag = ident.partition("#")
    if not sep:
        path, frag = "", ident
    for p, s in ctx.staged.specs.items():
        if frag in s.elems and (not path or canon(path) == p or repo_rel(p) == path):
            return p, frag
    return None


def item(kind, key, title, mech, evidence="", excerpt="", question="", detail=""):
    return {
        "kind": kind,
        "key": f"{kind}:{key}",
        "title": title,
        "mech": mech,
        "evidence": evidence,
        "excerpt": excerpt,
        "question": question,
        "detail": detail,
    }


def change_window(before, after, width=240):
    """(before, after) excerpts starting just ahead of their first difference,
    so the evidence shows what changed rather than an unchanged opening."""
    before, after = before or "", after or ""
    i = 0
    while i < min(len(before), len(after)) and before[i] == after[i]:
        i += 1
    start = max(0, i - 60)
    lead = "\u2026" if start else ""
    return lead + shorten(before[start:], width), lead + shorten(after[start:], width)


def sealed_excerpt(before, after):
    if not after:
        return f"was: {shorten(before, 300)}\nnow: (absent)"
    was, now = change_window(before, after, 300)
    return f"was: {was}\nnow: {now}"


def digest(*parts):
    return hashlib.sha256("\0".join(parts).encode()).hexdigest()


def gather(col, subject, request):
    """Read the candidate once: staged and HEAD collections, changed claims."""
    root = repo_root()
    ctx = GateContext(
        staged=col,
        subject=subject or "",
        request=request,
        root=root,
        head_state=head_status(),
        head_specs={},
        head=None,
        notes=[],
        baseline_error=None,
    )
    if ctx.head_state == "ok":
        try:
            ctx.head = head_collection(col)
            ctx.head_specs = dict(ctx.head.specs)
        except HistoryUnavailable as e:
            ctx.baseline_error = str(e)
        # Files that left the collection keep their HEAD claims in view.
        for n in staged_names(root):
            p = canon(os.path.join(root, n))
            if n.endswith(".html") and p not in ctx.head_specs and p in col.specs:
                try:
                    s = file_at("HEAD", p)
                except HistoryUnavailable:
                    s = None
                if s is not None:
                    ctx.head_specs[p] = s
    ctx.changed = changed_claims(ctx.head_specs, col.specs)
    ctx.claim_changed = claims_now_differ(ctx.head_specs, col.specs, ctx.changed)
    ctx.lineage = merge_lineage(ctx)
    if ctx.lineage:
        # At a merge, what the staged result shares with the merged branch
        # was answered on that branch: only what differs from both parents
        # is this commit's own change (dl-par-lineage).
        mine = set(ctx.lineage)
        other = {p: s for p, s in ctx.lineage.items() if s is not None}
        staged = {p: s for p, s in col.specs.items() if p in mine}
        vs_other = changed_claims(other, staged)
        differ_other = claims_now_differ(other, staged, vs_other)
        ctx.changed = {
            k: v for k, v in ctx.changed.items() if k[0] not in mine or k in vs_other
        }
        ctx.claim_changed = {
            k: v
            for k, v in ctx.claim_changed.items()
            if k[0] not in mine or k in differ_other
        }
    ctx.rows = changed_rows(ctx)
    return ctx


def merge_lineage(ctx):
    """At a paused merge of one MERGE_HEAD: {path: spec at MERGE_HEAD, None
    when absent there} for each spec whose history on the merged branch
    went through the gate, else {}. A branch commit counts only for the files
    it actually evaluated: a non-merge commit must carry a digest-valid
    answers trailer naming read:<repo-relative path> for each file it touched;
    otherwise the file is left out, so the merge asks about it as if the
    branch had never answered (dl-par-lineage). A merge commit is exempt from
    the per-file proof: a file it carries came from an origin commit in the
    same range, and a file it resolves itself is written and carries read:."""
    if ctx.head_state != "ok" or ctx.baseline_error or ctx.root is None:
        return {}
    head = None
    object_env = None
    cacheable = False
    ungated = None
    try:
        heads = par_merge_heads()
        if not heads or len(heads) != 1:
            return {}
        other = heads[0]
        head = commit_sha("HEAD", ctx.root)
        cacheable = (
            isinstance(head, str)
            and isinstance(other, str)
            and bool(_FULL_OID_RE.fullmatch(head))
            and bool(_FULL_OID_RE.fullmatch(other))
        )
        if cacheable:
            object_env = _persistent_object_environment(ctx.root)
            evidence = _cached_merge_lineage(object_env, head, other)
            if evidence is not None:
                base, ungated = evidence
        if ungated is None:
            if cacheable:
                result = _merge_base_run(("merge-base", head, other), cwd=ctx.root)
                base = result.stdout.strip()
                if result.returncode != 0 or not _FULL_OID_RE.fullmatch(base):
                    base = git("merge-base", "HEAD", other, cwd=ctx.root).strip()
            else:
                base = git("merge-base", "HEAD", other, cwd=ctx.root).strip()
            log = git(
                "log",
                "--diff-merges=first-parent",
                "--name-only",
                "--format=%x1e%P%x1f%B%x1f",
                f"{base}..{other}",
                cwd=ctx.root,
            )
    except (RuntimeError, ParallelError):
        return {}
    if ungated is None:
        ungated = set()
        for record in log.split("\x1e")[1:]:
            parents, _, rest = record.partition("\x1f")
            body, _, names = rest.partition("\x1f")
            touched = [n for n in names.split() if n]
            check = re.search(
                r"^Reconciled: checklist ([0-9a-f]{10}) \((\d+) answered\)$",
                body,
                re.M,
            )
            answers = None
            records = re.findall(r"^Reconciled: answers-v1 (.*)$", body, re.M)
            if check and len(records) == 1:
                try:
                    parsed = json.loads(records[0])
                except ValueError:
                    parsed = None
                if (
                    isinstance(parsed, list)
                    and all(isinstance(a, str) for a in parsed)
                    and digest(*sorted(parsed))[:10] == check.group(1)
                    and str(len(parsed)) == check.group(2)
                ):
                    answers = {a.split("=", 1)[0] for a in parsed}
            if answers is None:
                ungated.update(touched)
                continue
            if len(parents.split()) > 1:
                continue  # carried files are proven by their origin commits
            for name in touched:
                if f"read:{name}" not in answers:
                    ungated.add(name)
        if (
            cacheable
            and object_env is not None
            and isinstance(base, str)
            and _FULL_OID_RE.fullmatch(base)
        ):
            _store_merge_lineage(object_env, head, other, base, ungated)
    out = {}
    for p in set(ctx.head_specs) | set(ctx.staged.specs):
        if repo_rel(p) in ungated or ctx.staged.mirrored(p):
            continue
        try:
            out[p] = file_at(other, p)
        except HistoryUnavailable:
            continue
    return out


def lineage_text(ctx, p):
    """The merged branch's lines of P, or None when P is not lineage."""
    if p not in (getattr(ctx, "lineage", None) or {}):
        return None
    spec = ctx.lineage[p]
    return set(spec.raw.splitlines()) if spec is not None else set()


def request_items(ctx):
    """No open request for MAIN: start first, then read."""
    col = ctx.staged
    main_rel = repo_rel(col.main)
    if ctx.request is None or ctx.request.get("main") != main_rel:
        return [
            item(
                "request",
                "open",
                "no open request for " + main_rel,
                True,
                detail="run " + command(col, "start") + " and read every governing "
                "spec whole before committing",
            )
        ]
    return []


def candidate_is_empty(root):
    """True when the index tree equals HEAD's: a commit would change no file."""
    try:
        return write_tree_cached(
            root, lambda: git("write-tree", cwd=root)
        ) == head_tree(root)
    except RuntimeError:
        return False


def merge_ancestry(root):
    """How a paused merge relates its two sides, from git's own answers:
    "divergent" only when `git merge-base --is-ancestor` answers exactly 1 in
    both directions, "related" when either answers 0, "none" without a single
    MERGE_HEAD, and "unknown" for anything else (nothing is assumed)."""
    try:
        gd = git_dir_for(root)
        path = os.path.join(gd, "MERGE_HEAD")
        if not os.path.exists(path):
            return "none", ""
        with open(path) as f:
            heads = f.read().split()
        if len(heads) != 1:
            return "none", f"{len(heads)} merge heads"
        head = git("rev-parse", "--verify", "HEAD^{commit}", cwd=root).strip()
    except (RuntimeError, OSError) as e:
        return "unknown", str(e) or type(e).__name__
    codes = []
    for a, b in ((head, heads[0]), (heads[0], head)):
        r = subprocess.run(
            ["git", "merge-base", "--is-ancestor", a, b],
            cwd=root,
            capture_output=True,
            text=True,
        )
        if r.returncode not in (0, 1):
            return "unknown", (
                f"git merge-base --is-ancestor {a[:12]} {b[:12]} exited {r.returncode}: "
                f"{r.stderr.strip()[:200]}"
            )
        codes.append(r.returncode)
    return ("related", "") if 0 in codes else ("divergent", "")


def session_floor(request):
    """The commit a session's work began at: the request's start, or, for a
    request opened with start --resume, the start of the request it resumes
    (carried forward through every resume). A correction committed after it
    is this session's own and is not confirmable here (dl-seal,
    watch-resumeconfirm)."""
    request = request or {}
    return request.get("floor") or request.get("start")


def awaiting_confirmation(root, request):
    """Names of sealed corrections a previous request left awaiting a later
    session's review: confirmation (dl-seal)."""
    start = session_floor(request)
    if not start or head_status() != "ok":
        return set()
    return {name for name, _, _ in pending_corrections(root, start)}


def subject_items(ctx):
    """The subject's vocabulary and shape: a declared `type:`, one transition,
    at most SUBJECT_MAX characters (a review: lists its claims)."""
    col, subject = ctx.staged, ctx.subject
    main = col.specs.get(col.main)
    decls = commit_type_decls(main) if main else []
    if not subject:
        return [
            item(
                "subject",
                "missing",
                "no subject",
                True,
                detail="run "
                + command(col, "reconcile", "--subject", "type: transition"),
            )
        ]
    out = []
    prefix, sep, rest = subject.partition(":")
    if len(decls) != 1:
        ctx.notes.append(
            "commit vocabulary not enforced (no single data-commit-types "
            "declaration in main)"
        )
    elif not sep or not prefix.strip():
        out.append(
            item(
                "subject",
                "type",
                f"subject {subject!r} has no `type:` prefix",
                True,
                detail="declared types: " + decls[0],
            )
        )
    elif prefix.strip() not in decls[0].split():
        out.append(
            item(
                "subject",
                "type",
                f"type {prefix.strip()!r} is not declared",
                True,
                detail="declared types: " + decls[0],
            )
        )
    if subject_type(subject, "review") is None and len(subject) > SUBJECT_MAX:
        out.append(
            item(
                "subject",
                "long",
                f"subject is {len(subject)} characters " f"(> {SUBJECT_MAX})",
                True,
                detail="one transition per subject; rationale lives in the spec",
            )
        )
    if ";" in subject:
        out.append(
            item(
                "subject",
                "chain",
                "subject chains clauses with ';'",
                True,
                detail="one transition per commit; split the commit",
            )
        )
    if (
        ctx.head_state == "ok"
        and subject_type(subject, "audit") is None
        and subject_type(subject, "review") is None
        and candidate_is_empty(ctx.root)
    ):
        ancestry, why = merge_ancestry(ctx.root)
        if ancestry == "unknown":
            out.append(
                item(
                    "subject",
                    "ancestry",
                    f"empty candidate under {prefix.strip()!r} during a merge "
                    "whose ancestry could not be established",
                    True,
                    detail=f"{why}; a merge of divergent histories may be empty against its "
                    "first parent, but only when git confirms neither side is an ancestor of the other",
                )
            )
        elif ancestry != "divergent":
            out.append(
                item(
                    "subject",
                    "empty",
                    f"empty candidate under {prefix.strip()!r}, "
                    "a type that cannot be empty",
                    True,
                    detail="only audit: and review: commits may change no file (P16), and a merge "
                    "of divergent histories (dl-par-emptymerge); a sealed correction is confirmed by lspec review CLAIM",
                )
            )
    if (
        subject_type(subject, "seed") is not None
        and not getattr(ctx, "body", "").strip()
    ):
        out.append(
            item(
                "subject",
                "seedbody",
                "seed: commit has no body",
                True,
                detail="the seed commit body carries the dependency and seal "
                "assessment, including why none qualified: "
                + command(col, "reconcile", "--body", "ASSESSMENT"),
            )
        )
    return out


def shape_items(ctx, head):
    """Content shape of the claims this commit adds or changes. Waivable items
    (placeholder, empty, caveat) infer a defect from a surface form, so they
    take an answer with a reason; where the form is the defect (an empty
    cell, an unlinked [WATCH], a provisional value with no link) the item is
    mechanical. Evidence is the element's text, so an edit reopens it."""
    col = ctx.staged
    out = []
    for (p, eid), kind in sorted(ctx.changed.items()):
        if kind == "removed" or p not in col.specs or col.mirrored(p):
            continue
        s = col.specs[p]
        name = addr(p, eid)
        text = s.text(eid)
        tag = s.tags.get(eid)
        raw = s.element(eid)
        visible = re.sub(r"<code\b[^>]*>.*?</code>", " ", raw, flags=re.S)
        if PLACEHOLDER_ID.match(eid) or (text and PLACEHOLDER_TEXT.fullmatch(text)):
            out.append(
                item(
                    "placeholder",
                    name,
                    f"{name} looks like a placeholder",
                    False,
                    evidence=digest(head, "placeholder", name, text or ""),
                    excerpt=f"{name}: id {eid!r}, text {shorten(text or '', 200)!r}",
                    question="Is this a placeholder (commit real content or nothing: fix "
                    "the file) or a real value that happens to match (answer "
                    "literal, with the reason)?",
                )
            )
        elif tag in EMPTY_CHECKED and not text:
            out.append(
                item(
                    "empty",
                    name,
                    f"{name} is empty",
                    False,
                    evidence=digest(head, "empty", name, tag or ""),
                    excerpt=f"{name}: <{tag}> with no text",
                    question="An element carries a complete claim or is not committed. "
                    "Is this empty by mistake (fix the file) or structural, "
                    "such as an anchor or a table the seed ships without rows "
                    "(answer structural, with the reason)?",
                )
            )
        if tag == "tr" and text:
            cells = [
                claim_text(c)
                for c in re.findall(r"<t[dh]\b[^>]*>(.*?)</t[dh]>", raw, re.S)
            ]
            if any(not c or PLACEHOLDER_TEXT.fullmatch(c) for c in cells):
                out.append(
                    item(
                        "empty",
                        name + " cell",
                        f"{name} has an empty or " f"placeholder cell",
                        True,
                    )
                )
        own_text, own_links = own_parts(s, eid)
        provisional = PROVISIONAL_ROW_RE if tag == "tr" else PROVISIONAL_RE
        if provisional.search(own_text) and not own_links:
            out.append(
                item(
                    "provisional",
                    name,
                    f"{name} states a provisional value "
                    "without linking the item that closes it",
                    True,
                    detail="link the open item (P6)",
                )
            )
        m = CAVEAT_RE.search(own_text)
        if m:
            phrase = own_text[max(0, m.start() - 60) : m.end() + 40]
            out.append(
                item(
                    "caveat",
                    name,
                    f"{name} carries an inline temporal caveat",
                    False,
                    evidence=digest(head, "caveat", name, own_text),
                    excerpt=f"{name}: …{phrase}…",
                    question="Caveats live in watch entries, not inline. Is this a "
                    "freshness caveat on the claim (mark [WATCH], link a watch "
                    "entry: fix the file), a source's own words inside provenance "
                    "or a quotation (answer quoted), or a date that is part of "
                    "what the claim states, such as a named tier or edition "
                    "(answer historical)? Each takes a reason.",
                )
            )
        if "[WATCH]" in norm(visible) and not links_watch(col, p, own_links):
            out.append(
                item(
                    "caveat",
                    name + " watch",
                    f"{name} has a [WATCH] marker "
                    f"without a link to its watch entry (a row whose id starts "
                    f"with {WATCH_PREFIX})",
                    True,
                )
            )
        # a watch entry named in prose that no row carries: a reference typed
        # instead of a row filed ("( watch-leapday )" with no such id)
        for m in re.finditer(
            rf"(?<![\w-]){WATCH_PREFIX}[A-Za-z0-9][\w-]*", norm(visible)
        ):
            wid = m.group(0).rstrip("-_")
            if not any(wid in sp.ids for sp in col.specs.values()):
                out.append(
                    item(
                        "caveat",
                        f"{name} {wid}",
                        f"{name} mentions {wid}, which is no "
                        "watch entry in the collection",
                        True,
                        detail="file the row with that id and link it, or reword",
                    )
                )
    return out


def mechanical_items(ctx, today):
    """Everything that clears only when the files (or the subject) change,
    plus the waivable shape items. Waivers are asked of each commit afresh."""
    col = ctx.staged
    head = head_sha() or "unborn"
    items = request_items(ctx)
    items += [item("structure", f, f, True) for f in check_structure(col)]
    if ctx.baseline_error:
        items.append(
            item(
                "baseline",
                "head",
                "HEAD collection unreadable: " + ctx.baseline_error,
                True,
                detail="sealed claims and obligations cannot be evaluated; "
                "fetch or repair history",
            )
        )
    items += subject_items(ctx) + shape_items(ctx, head)
    items += watch_items(col, today)
    items += mirror_items(ctx)
    items += obligation_items(ctx)
    for p, s in col.specs.items():
        if s.retired_changes:
            ctx.notes.append(
                f"{rel(p)}: data-changes is retired and ignored; a sealed change "
                "is answered as a decision change or a correction"
            )
    return items


def mirror_items(ctx):
    """Mechanical: a staged change to mirrored content that `lspec import`
    did not write. The manifest (lspec/imports.json, transaction state) holds
    the blob ids the last import or update of each unit fetched at its
    recorded revision; a staged blob under a mirrored import must match it,
    and the row's revision must be the manifest's. No network: the manifest
    is the evidence, so a hand edit, a deletion, or a rev typed into the row
    is refused (portability.html participation: local edits prohibited)."""
    col = ctx.staged
    out = []
    root = ctx.root
    manifest = read_state("imports.json") or {}
    paths = staged_paths(ctx) if ctx.head_state == "ok" else list(index_listing(root))
    index = index_listing(root)
    for n in sorted(paths):
        p = canon(os.path.join(root, n))
        chain = col.import_chain(p)
        if not any(rec["edits"] == "mirrored" for rec in chain):
            continue
        outer = chain[0]
        rec = manifest.get(outer["name"])
        inside = posix(os.path.relpath(p, outer["dir"]))
        expected = (rec or {}).get("files", {}).get(inside)
        if rec is None:
            why = f"no import manifest for {outer['name']} in this worktree"
        elif rec.get("rev") != outer["rev"]:
            why = f"the row records {outer['rev'][:12]}, the manifest {rec.get('rev', '')[:12]}"
        elif index.get(n) != expected:
            why = (
                "the staged bytes are not the fetched ones"
                if expected
                else "the file is not part of the fetched unit"
            )
        else:
            continue
        out.append(
            item(
                "mirror",
                n,
                f"{n}: mirrored content changed outside lspec import ({why})",
                True,
                detail="mirrored bytes are never edited here: restore them, or "
                "fetch the change with "
                + command(col, "import", "--update", outer["name"])
                + "; to own the content, change the row to melded",
            )
        )
    # The row's declaration is part of the record: a revision, source or
    # edits setting typed into a mirrored import's row, with no lspec import
    # behind it, is refused; and a row that changed puts the whole unit to
    # the test, not only the paths this commit stages — a melded copy
    # relabelled mirrored keeps its edits in files no commit touches (dl-slots).
    before = ctx.head.imports if ctx.head is not None else {}
    flagged = {it["key"].partition(":")[2] for it in out}
    for key, rec in sorted(col.imports.items()):
        if rec["nested"] or rec["edits"] != "mirrored":
            continue
        was = before.get(key)
        changed = was is None or (
            was["rev"],
            was["source"],
            was["edits"],
            was["version"],
        ) != (rec["rev"], rec["source"], rec["edits"], rec["version"])
        if not changed:
            continue  # the committed record stands; the manifest is evidence for changes
        known = manifest.get(rec["name"])
        p, rid = rec["row"]
        if known is None or (
            known.get("rev"),
            known.get("source"),
            known.get("edits"),
        ) != (rec["rev"], rec["source"], "mirrored"):
            why = (
                "no import manifest in this worktree"
                if known is None
                else f"the manifest holds {known.get('edits')} {known.get('rev', '')[:12]} from {known.get('source')}"
            )
            out.append(
                item(
                    "mirror",
                    addr(p, rid),
                    f"{addr(p, rid)}: the import's recorded "
                    f"revision, source or setting was not written by lspec import ({why})",
                    True,
                    detail="let the tool write it: "
                    + command(
                        col, "import", "--update", rec["name"], "--edits", "mirrored"
                    ),
                )
            )
            continue
        base = repo_rel(rec["dir"]) + "/"
        present = {
            n[len(base) :]: oid for n, oid in index.items() if n.startswith(base)
        }
        for inside in sorted(set(present) | set(known.get("files", {}))):
            n = base + inside
            if n in flagged:
                continue
            want = known.get("files", {}).get(inside)
            if present.get(inside) == want:
                continue
            why = (
                "missing from the index"
                if inside not in present
                else (
                    "not part of the fetched unit"
                    if want is None
                    else "not the fetched bytes"
                )
            )
            out.append(
                item(
                    "mirror",
                    n,
                    f"{n}: mirrored content differs from what lspec import "
                    f"wrote ({why})",
                    True,
                    detail="restore upstream's bytes: "
                    + command(col, "import", "--update", rec["name"]),
                )
            )
    return out


def import_items(ctx):
    """One judgment per import this commit adopts (its row added) or updates
    (its recorded revision or settings changed): the adoption question the
    tool cannot infer — is the whole unit the subject or component adopted —
    or the acknowledgment that an update was taken through the gate."""
    col = ctx.staged
    out = []
    before = ctx.head.imports if ctx.head is not None else {}
    for key, rec in sorted(col.imports.items()):
        if rec["nested"]:
            continue  # a component's own import: its relationship
        was = before.get(key)
        p, rid = rec["row"]
        name = f"{IMPORTS_DIR}/{rec['name']}"
        fields = (rec["source"], rec["rev"], rec["edits"], rec["version"])
        if was is None:
            expect = "adopted"
            question = (
                f"{name} is imported {rec['edits']}, {rec['version']} from {rec['source']} "
                f"@ {rec['rev'][:12]}, entry {rel(rec['entry'])}. Is the whole imported unit "
                "the subject or component you are adopting — not a broader collection taken "
                "to reach one part (answer adopted, stating what it is)? If not, wait for "
                "upstream to pinch off the subject."
            )
        elif (was["source"], was["rev"], was["edits"], was["version"]) != fields:
            expect = "updated"
            question = (
                f"{name} changes from {was['edits']}, {was['version']} @ {was['rev'][:12]} "
                f"to {rec['edits']}, {rec['version']} @ {rec['rev'][:12]}. Was this taken "
                "through lspec import --update, with every review it triggers asked below "
                "(answer updated)?"
            )
        else:
            continue
        unit = sorted(rel(q) for q in col.specs if q.startswith(rec["dir"] + os.sep))
        # Bound to everything the excerpt shows the answerer: the row's whole
        # text (what is adopted, rejected and why), not only its fields.
        it = item(
            "import",
            name,
            f"{expect}: {name}",
            False,
            evidence=digest(
                head_sha() or "unborn",
                name,
                *fields,
                *unit,
                col.specs[p].text(rid) or "",
            ),
            excerpt=f"row {addr(p, rid)}: {shorten(col.specs[p].text(rid) or '', 300)}\n"
            f"unit ({len(unit)} spec file(s)): " + ", ".join(unit),
            question=question,
        )
        it["expect"] = expect
        it["unit"] = name
        it["rev"] = rec["rev"]
        out.append(it)
    return out


def section_span(spec, eid):
    """(start, end) of the section an id'd heading opens — to the next heading
    of its level or above — or the element's own span for any other tag."""
    start, end = spec.elems[eid]
    tag = spec.tags.get(eid, "")
    if re.fullmatch(r"h[1-6]", tag):
        nxt = re.search(r"<h[1-" + tag[1] + r"]\b", spec.raw[end:], re.I)
        end = end + nxt.start() if nxt else len(spec.raw)
    return start, end


def open_item_rows(spec):
    """Ids of a spec's open items that are not watch entries: rows id'd
    open-…, and every id'd row of the open-items section (id="open")."""
    out = [i for i in spec.ids if i.startswith("open-") and spec.tags.get(i) == "tr"]
    if "open" in spec.elems:
        a, b = section_span(spec, "open")
        out += [
            i
            for i, (s, _) in spec.elems.items()
            if a <= s < b
            and spec.tags.get(i) == "tr"
            and not i.startswith(WATCH_PREFIX)
            and i not in out
        ]
    return out


def explicitly_closed(spec, eid):
    """An explicit CLOSED badge, not a prose mention such as 'never closed'
    or a watch entry describing other specs' CLOSED notes."""
    return bool(
        re.search(r"<strong\b[^>]*>\s*CLOSED(?:\b|\s*:)", spec.element(eid), re.I)
    )


def closed_row_failures(path, spec):
    """A closed row is history, and history lives in git (dl-watchreg,
    dl-twohomes): an owned row marked CLOSED is deleted in a commit naming it,
    its diagnosis moved first to a diagnostic row if it recurred."""
    return [
        f"[closed-row] {addr(path, eid)} is marked CLOSED: a closed item is history; "
        "delete the row in a commit naming it, moving a recurring diagnosis to the "
        "diagnostic register first (live-spec.html#dl-watchreg)"
        for eid in spec.ids
        if spec.tags.get(eid) == "tr" and explicitly_closed(spec, eid)
    ]


def open_rows(col):
    """{(path, id): rendered row text} for every unresolved open item owned by
    this collection. Watch rows and ordinary open-/open-section rows share one
    derivation; an explicit CLOSED marker closes either. Mirrored imports are
    upstream's state, not the importer's bootloader total."""
    out = {}
    mirrored = getattr(col, "mirrored", lambda p: False)
    for p, spec in col.specs.items():
        if mirrored(p):
            continue
        ids = set(open_item_rows(spec))
        ids.update(
            eid
            for eid in spec.ids
            if eid.startswith(WATCH_PREFIX) and spec.tags.get(eid) == "tr"
        )
        for eid in ids:
            text = spec.text(eid) or ""
            if not explicitly_closed(spec, eid):
                out[(p, eid)] = text
    return out


NUMBER_WORDS = {
    name: n
    for n, name in enumerate(
        "zero one two three four five six seven eight nine ten eleven twelve "
        "thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty".split()
    )
}
NUMBER_WORDS.update({"no": 0, "none": 0, "nothing": 0})
NUMBER = r"(?:\d+|" + "|".join(NUMBER_WORDS) + r")"
# A stated Open count is a number followed by an item noun ("fourteen watch
# entries"), or by "in" and an owned spec file ("one in serve.html"); per-source
# counts are summed. A clause that opens with none/nothing states zero. Any
# other number (a date, a version) is prose and never counted.
OPEN_COUNT = re.compile(
    rf"(?<![\w-])({NUMBER})\s+(?:(?:open|unresolved|outstanding|watch)\s+)*"
    rf"(?:items?|entries?|watches?)\b",
    re.I,
)
OPEN_IN = re.compile(
    rf"(?<![\w-])({NUMBER})\s+in\s+(?:<a\b[^>]*?\bhref=[\"']([^\"'#]+)[^\"']*[\"'][^>]*>"
    rf"|([\w./-]+\.html)\b)",
    re.I,
)
OPEN_NONE = re.compile(r"(none|nothing)\b(?!\s+in\b)", re.I)


def number_value(token):
    return int(token) if token.isdigit() else NUMBER_WORDS[token.lower()]


def open_claims(col, p, raw, text):
    """The counts an Open clause states: [int], empty when it states none."""
    claims = [number_value(m.group(1)) for m in OPEN_COUNT.finditer(text)]
    for m in OPEN_IN.finditer(raw):
        tp, _ = resolve(p, m.group(2) or m.group(3))
        if (tp or p) in col.specs:
            claims.append(number_value(m.group(1)))
    if OPEN_NONE.match(text):
        claims.append(0)
    return claims


LOCK_COUNT = re.compile(
    rf"(?<![\w-])({NUMBER})\s+(?:(?:locked|settled)\s+)?"
    rf"(?:decisions?(?:\s+rows?)?|selections?|locks?)\b",
    re.I,
)


def status_clause(spec, label):
    """(raw span, rendered text, links) for one bootloader clause. A <br> or
    the next standard status label ends it; inline markup never hides it."""
    if "status" not in spec.elems:
        return None
    base, end = spec.elems["status"]
    raw = spec.raw[base:end]
    match = re.search(
        rf"<strong[^>]*>\s*{re.escape(label)}\s*:|\b{re.escape(label)}\s*:",
        raw,
        re.I,
    )
    if not match:
        return None
    start = match.end()
    br = BR.search(raw, start)
    following = re.search(
        r"<strong[^>]*>\s*(?:Status|Locked|Open|Top risk|Last full sweep)\s*:|"
        r"\b(?:Status|Locked|Open|Top risk|Last full sweep)\s*:",
        raw[start:],
        re.I,
    )
    stop = min(
        len(raw),
        br.start() if br else len(raw),
        start + following.start() if following else len(raw),
    )
    links = [
        link
        for link in spec.links_in("status")
        if base + start <= link["off"] < base + stop
    ]
    return (base + start, base + stop), norm(raw[start:stop]), links


def derived_open_failures(col, p, spec):
    """Check the computable Open clause: exact unresolved total and, where
    the clause enumerates sources, the same row set. Free-form risk prose is
    deliberately not interpreted here."""
    found = status_clause(spec, "Open")
    if found is None:
        return []
    (a, b), text, links = found
    expected = open_rows(col)
    claims = open_claims(col, p, spec.raw[a:b], text)
    out = []
    # No stated count: the count check has nothing to compare; linked
    # sources, if any, are still checked below, and prose is the derived
    # item's to judge.
    claimed = sum(claims)
    if claims and claimed != len(expected):
        out.append(
            f"[derived-open] {addr(p, 'status')}: Open says {claimed}; derived "
            f"{len(expected)} unresolved item(s) (explicitly CLOSED rows excluded): "
            + (", ".join(sorted(addr(*key) for key in expected)) or "none")
        )
    cited, scopes = set(), False
    for link in links:
        tp, frag = resolve(p, link["href"])
        tp = tp or p
        if tp not in col.specs or getattr(col, "mirrored", lambda path: False)(tp):
            continue
        target = col.specs[tp]
        if not frag:
            scopes = True
            cited.update(key for key in expected if key[0] == tp)
        elif frag == "open":
            scopes = True
            if frag in target.elems:
                a, b = section_span(target, frag)
                cited.update(
                    key
                    for key in expected
                    if key[0] == tp and a <= target.elems[key[1]][0] < b
                )
        elif (tp, frag) in expected:
            scopes = True
            cited.add((tp, frag))
        elif (
            frag in target.elems
            and target.tags.get(frag) == "tr"
            and (
                frag.startswith((WATCH_PREFIX, "open-"))
                or explicitly_closed(target, frag)
            )
        ):
            scopes = True
            out.append(
                f"[derived-open] {addr(p, 'status')}: Open cites "
                f"{addr(tp, frag)}, which is explicitly CLOSED"
            )
    if scopes and cited != set(expected):
        missing = sorted(set(expected) - cited)
        stale = sorted(cited - set(expected))
        out.append(
            f"[derived-open] {addr(p, 'status')}: Open sources disagree with the "
            f"open tables; missing: "
            + (", ".join(addr(*key) for key in missing) or "none")
            + "; no longer unresolved: "
            + (", ".join(addr(*key) for key in stale) or "none")
        )
    return out


def decision_log_rows(col):
    """Rows classified as locked by their actual Decision Log membership.
    A dl- row elsewhere, or one explicitly CLOSED, does not join the derived
    locked set merely by having the prefix."""
    out = set()
    mirrored = getattr(col, "mirrored", lambda p: False)
    for p, spec in col.specs.items():
        if mirrored(p):
            continue
        span = section_span(spec, "log") if "log" in spec.elems else None
        for eid, _ in spec.rows():
            if span is not None and not span[0] <= spec.elems[eid][0] < span[1]:
                continue
            if not explicitly_closed(spec, eid):
                out.add((p, eid))
    return out


def derived_locked_failures(col, p, spec, rows):
    """Locked's computable parts. A split row justifies a file and is not a
    locked selection, so one set — decision rows less split rows — serves both
    the none check and a stated count; a citation may name any current row,
    a split row or a mirrored import's included."""
    found = status_clause(spec, "Locked")
    if found is None:
        return []
    _, text, links = found
    out = []
    locks = {key for key in rows if not key[1].startswith("dl-split-")}
    listed = ", ".join(sorted(addr(*key) for key in locks)) or "none"
    if re.fullmatch(
        r"(?:nothing|none|no(?:\s+locked)?\s+(?:decisions|selections|locks))\.?",
        text,
        re.I,
    ):
        if locks:
            out.append(
                f"[derived-locked] {addr(p, 'status')}: Locked says none; derived "
                f"{len(locks)} locked decision row(s), split rows excluded: {listed}"
            )
    for match in LOCK_COUNT.finditer(text):
        claimed = number_value(match.group(1))
        if claimed != len(locks):
            out.append(
                f"[derived-locked] {addr(p, 'status')}: Locked says {claimed} "
                f"decision(s); derived {len(locks)}, split rows excluded: {listed}"
            )
    mirrored = getattr(col, "mirrored", lambda path: False)
    for link in links:
        tp, frag = resolve(p, link["href"])
        tp = tp or p
        if not frag or not frag.startswith("dl-") or (tp, frag) in rows:
            continue
        if mirrored(tp) and tp in col.specs and col.specs[tp].tags.get(frag) == "tr":
            continue  # upstream's decision, cited as standing; upstream's to keep
        out.append(
            f"[derived-locked] {addr(p, 'status')}: Locked cites "
            f"{addr(tp, frag)}, which is not a current decision row"
        )
    return out


def derived_status_failures(col):
    """Mechanical disagreements in the operating main's status line, the
    collection's derived view; a supporting spec carries none to check.
    Top-risk wording and other interpretive prose stay with the derived item."""
    main = getattr(col, "main", None)
    imported = getattr(col, "imported", lambda p: False)
    if main not in col.specs or imported(main) or "status" not in col.specs[main].elems:
        return []
    spec = col.specs[main]
    return derived_open_failures(col, main, spec) + derived_locked_failures(
        col, main, spec, decision_log_rows(col)
    )


def watch_entries(col, owned=True):
    """[(path, id, until or None)] for every watch entry in the collection's
    own files; owned=False gives the ones inside mirrored imports instead
    (upstream's, shown as FYI)."""
    out = []
    mirrored = getattr(col, "mirrored", lambda p: False)
    for p, s in col.specs.items():
        if mirrored(p) == owned:
            continue
        until = {eid: value for eid, value, _ in s.watches if eid}
        for eid in s.ids:
            if eid.startswith(WATCH_PREFIX) and s.tags.get(eid) == "tr":
                out.append((p, eid, until.get(eid)))
    return out


def links_watch(col, p, links):
    """True when one of LINKS (href, rel) from file P targets a watch entry."""
    for href, _ in links:
        tp, fr = resolve(p, href)
        tp = tp or p
        if (
            fr
            and fr.startswith(WATCH_PREFIX)
            and tp in col.specs
            and col.specs[tp].tags.get(fr) == "tr"
        ):
            return True
    return False


def watch_items(col, today):
    """Mechanical items: watch entries whose data-watch-until has passed or is
    not a date. Misplaced attributes are structural failures (check)."""
    out = []
    for p, eid, value in watch_entries(col):
        if value is None:
            continue
        name = addr(p, eid)
        try:
            until = datetime.strptime(value, "%Y-%m-%d").date()
        except ValueError:
            out.append(
                item(
                    "watch",
                    name + " date",
                    f"{name}: data-watch-until={value!r} " "is not a YYYY-MM-DD date",
                    True,
                )
            )
            continue
        if until < today:
            out.append(
                item(
                    "watch",
                    name,
                    f"watch entry {name} expired {value}",
                    True,
                    detail="close it, or extend its date on purpose",
                )
            )
    return out


def watch_line(col):
    entries = watch_entries(col)
    line = (
        f"{title('WATCH ENTRIES')}: none"
        if not entries
        else f"{title('WATCH ENTRIES')} ({len(entries)}):\n"
        + "\n".join(
            "  " + addr(p, eid) + (f" (until {until})" if until else "")
            for p, eid, until in entries
        )
    )
    theirs = watch_entries(col, owned=False)
    if theirs:
        line += (
            f"\n{status('FYI')} upstream watch entries in mirrored imports ({len(theirs)}):\n"
            + "\n".join(
                "  " + addr(p, eid) + (f" (until {until})" if until else "")
                for p, eid, until in theirs
            )
        )
    return line


def edge_key(r):
    return (r["dependent"][0], r["target"][0], r["target"][1])


def dep_name(r):
    return f"{repo_rel(r['dependent'][0])}#{r['dependent'][1]}"


def edge_label(r):
    return f"{dep_name(r)} depends-on {addr(*r['target'])}"


def review_hint(col, dependent):
    return "clear it with " + command(col, "review", addr(*dependent))


def retirement_items(ctx, named, pending):
    """Edges at HEAD this commit removes or redirects while their claim
    survives: each takes a recorded review. -> (items, retired edges)."""
    col = ctx.staged
    out = []
    try:
        retired = retired_dependencies(col)
    except HistoryUnavailable as e:
        out.append(
            item(
                "review",
                "retirement",
                f"dependency retirement cannot be " f"established: {e}",
                True,
            )
        )
        return out, []
    for fp, link, tp, fr in retired:
        name = f"{repo_rel(fp)}#{link['src']}"
        if link["rel"] == "resolves" and not col.mirrored(tp):
            continue  # the slot became owned (mirrored -> melded): the answer moves in place,
            # the import item acknowledges the switch (portability.html dl-slots)
        if fp not in pending and name not in named:
            out.append(
                item(
                    "review",
                    name + " retired",
                    f"{name}: dependency on " f"{addr(tp, fr)} removed or redirected",
                    True,
                    detail="assess the surviving claim; "
                    + review_hint(col, (fp, link["src"])),
                )
            )
    return out, retired


def review_subject_items(ctx, named, retired):
    """A review: subject names dependent claims — sources of a depends-on
    edge at HEAD or in the candidate, or claims whose edge this commit
    retires (a container named around one would exempt everything nested in
    it) — and changes nothing it does not name."""
    col = ctx.staged
    out = []
    sources = {
        f"{repo_rel(fp)}#{l['src']}"
        for fp, l, _, _ in col.depends_on_edges()
        if l["src"]
    }
    sources |= {f"{repo_rel(fp)}#{l['src']}" for fp, l, _, _ in retired}
    if ctx.head is not None:
        sources |= {
            f"{repo_rel(fp)}#{l['src']}"
            for fp, l, _, _ in ctx.head.depends_on_edges()
            if l["src"]
        }
    sources |= awaiting_confirmation(ctx.root, ctx.request)
    for name in sorted(named - sources):
        out.append(
            item(
                "review",
                name + " named",
                f"review commit names {name}, which "
                "carries no depends-on link and awaits no confirmation",
                True,
                detail="name the dependent claim itself (the id holding the link)",
            )
        )
    for name, kind in review_offenders(
        named, ctx.changed, ctx.head_specs, col.specs, retired
    ):
        out.append(
            item(
                "review",
                name + " scope",
                f"review commit changes {name} ({kind}), " "which it does not name",
                True,
                detail="a review changes only the claims it names; keep the sound merge and "
                "unrelated edits, commit this change separately under its own type first, "
                "then rerun review. Do not reset or re-merge solely to satisfy review scope",
            )
        )
    return out


def head_obligations(ctx):
    """Obligations as of HEAD's own edges (files changed or deleted by the
    candidate read from HEAD), or one unknown record per edge when history
    cannot be read."""
    col = ctx.staged
    try:
        return owed_reviews(
            SimpleNamespace(depends_on_edges=lambda: iter(head_edges(col, ctx.root)))
        )
    except HistoryUnavailable as e:
        return [
            {
                "dependent": (fp, l["src"]),
                "target": (tp, fr),
                "kind": "unknown",
                "baseline": None,
                "note": str(e),
                **({"incomplete": str(e)} if isinstance(e, HistoryIncomplete) else {}),
            }
            for fp, l, tp, fr in col.depends_on_edges()
            if l["src"] is not None
        ]


def debt_items(ctx, named, pending):
    """Debt outstanding at HEAD (owed before this commit, so it blocks unless
    the commit is a review naming the claim), debt this commit creates (a
    note: the dependent's holds answer reviews it), and incomplete history
    (one condition). Obligations HEAD had and the candidate lacks must have
    left for a proven reason."""
    col = ctx.staged
    out = []
    cand = owed_reviews(col, basis="staged", pending_seeds=pending)
    head_owed = head_obligations(ctx)
    head_by_key = {}
    for r in head_owed:
        head_by_key.setdefault(edge_key(r), []).append(r)
    incomplete = []
    for r in sorted(cand, key=lambda r: (dep_name(r), addr(*r["target"]))):
        priors = head_by_key.get(edge_key(r), [])
        label = edge_label(r)
        if r["kind"] == "unknown" or any(p["kind"] == "unknown" for p in priors):
            if dep_name(r) in named:
                continue
            if r.get("incomplete") or any(p.get("incomplete") for p in priors):
                incomplete.append(r)  # one condition, not one item per edge
                continue
            why = r["note"] if r["kind"] == "unknown" else priors[0]["note"]
            it = item(
                "review",
                label,
                f"{label}: clearance cannot be established "
                f"(ambiguous history: {why})",
                True,
                detail=review_hint(col, r["dependent"]),
            )
            it["dependent"] = dep_name(r)
            out.append(it)
        elif priors:
            if dep_name(r) not in named:
                it = item(
                    "review",
                    label,
                    f"REVIEW OWED {label} [{r['kind']}]",
                    True,
                    detail=review_hint(col, r["dependent"]),
                )
                it["dependent"] = dep_name(r)
                it["parallel_edge"] = par_review_key(r)
                out.append(it)
        else:
            ctx.notes.append(
                f"this commit creates a review obligation {label} [{r['kind']}]"
            )
    typed = {it["parallel_edge"] for it in out if "parallel_edge" in it}
    if typed:
        view = par_board_view(None, pending=[])
        for row in head_owed:
            q = par_typed_repair(row)
            if q["key"] not in typed or row["kind"] == "unknown":
                continue
            # Both ends and their relationship must survive unchanged.
            if (
                all(
                    ctx.staged.specs.get(path)
                    and ctx.head_specs.get(path)
                    and ctx.staged.specs[path].sig(eid) == ctx.head_specs[path].sig(eid)
                    for path, eid in (row["dependent"], row["target"])
                )
                and par_owners([q], view)[q["id"]][0] == "other"
            ):
                ctx.deferred_edges.add(q["key"])
    if incomplete:
        claims = [addr(*r["dependent"]) for r in incomplete]
        out.append(
            item(
                "review",
                "history incomplete",
                f"shallow clone: clearance cannot be "
                f"established for {len(incomplete)} depends-on edge(s)",
                True,
                detail=FETCH_HINT + "; only without more history, review each against "
                "committed state: " + command(col, "review", *claims),
            )
        )
    cand_keys = {edge_key(r) for r in cand}
    for r in sorted(head_owed, key=lambda r: (dep_name(r), addr(*r["target"]))):
        if edge_key(r) in cand_keys:
            continue
        label = edge_label(r)
        if r["dependent"][0] in pending:
            ctx.notes.append(f"{label} is discarded by this commit's seed boundary")
            continue
        cause, blocks = disappear_cause(r, col)
        if dep_name(r) in named:
            continue
        if blocks:
            out.append(
                item(
                    "review",
                    label + " left",
                    f"{label}: {cause}",
                    True,
                    detail=review_hint(col, r["dependent"]),
                )
            )
        else:
            ctx.notes.append(f"{label} left at HEAD: {cause}")
    return out


def obligation_items(ctx):
    """The review gate: debt already outstanding at HEAD, retirement of a
    surviving claim's dependency, and unknown history block unless this is a
    review: commit naming the claim or a seed: boundary for its file."""
    col = ctx.staged
    named, is_seed = subject_claims(ctx.subject)
    ctx.review_named = set(
        named or ()
    )  # a review: subject's claims, for the repair-claim check
    if ctx.head_state != "ok":
        if ctx.head_state == "unborn":
            for fp, l, tp, fr in col.depends_on_edges():
                if l["src"] is not None:
                    ctx.notes.append(
                        f"first commit: {addr(fp, l['src'])} depends-on "
                        f"{addr(tp, fr)} is new (no committed state to owe against)"
                    )
            return []
        return [
            item(
                "baseline",
                "broken",
                "HEAD is unresolvable",
                True,
                detail="fetch or repair history",
            )
        ]
    pending = set()  # files a seed: commit re-instantiates: their debt is discarded
    if is_seed:
        pending = {
            p
            for p in (canon(os.path.join(ctx.root, n)) for n in staged_paths(ctx))
            if p in col.specs
        }
    selected = getattr(ctx, "assess", None)
    landing = getattr(ctx, "landing", None)
    assessment_only = (selected and ctx.subject == f"review: merge {selected}") or (
        landing and ctx.subject == f"review: landing task-{landing['task']}"
    )
    if assessment_only:
        named = set()
    out, retired = retirement_items(ctx, named, pending)
    if assessment_only and not candidate_is_empty(ctx.root):
        out.append(
            item(
                "review",
                "assessment scope",
                "a review-only merge assessment requires an unchanged tree",
                True,
            )
        )
    if named:
        out += review_subject_items(ctx, named, retired)
    return out + debt_items(ctx, named, pending)


def staged_paths(ctx):
    """Repo-relative paths the candidate changes against HEAD ([] when unborn)."""
    if ctx.head_state != "ok":
        return []
    return staged_names(ctx.root)


def merger_wrote(ctx, p):
    """Whether the candidate's text of P is its own: always outside a merge;
    at one, when P is not lineage or has a line that matches neither parent
    (written, or dropped from both). A file the merge only carries from the
    branch is read where a question about it is asked (dl-par-lineage)."""
    branch = lineage_text(ctx, p)
    if branch is None:
        return True
    head = set(ctx.head_specs[p].raw.splitlines()) if p in ctx.head_specs else set()
    now = set(ctx.staged.specs[p].raw.splitlines()) if p in ctx.staged.specs else set()
    return bool(now - head - branch) or bool((head & branch) - now)


def read_items(ctx):
    """Read whole: main, every collection file this commit edits, every file
    this request picked, and the files holding targets of dependencies
    declared in edited files. Evidence
    is the request's start commit, so a read answered once holds for the
    request and is asked again by the next."""
    col = ctx.staged
    start = (ctx.request or {}).get("start") or "unborn"
    edited = {p for (p, _), _ in ctx.changed.items() if p in col.specs}
    for n in staged_paths(ctx):
        p = canon(os.path.join(ctx.root, n))
        if p in col.specs and merger_wrote(ctx, p):
            edited.add(p)
    # A file that has just entered the collection was in no collection an
    # earlier gate could read; read it whole at the commit that links it
    # (dl-collection, dl-par-lineage). At a merge HEAD is the first parent.
    head = getattr(ctx, "head", None)
    if head is not None:
        edited |= {p for p in col.specs if p not in head.specs}
    governing = {col.main} | edited
    for name in (ctx.request or {}).get("picked", []):  # lspec pick (dl-pick)
        p = canon(os.path.join(ctx.root, name))
        if p in col.specs:
            governing.add(p)
    for fp, l, tp, fr in col.depends_on_edges():
        if fp in edited and tp in col.specs:
            governing.add(tp)
    out = []
    probes = getattr(ctx, "probes", {}) or {}
    for p in sorted(governing, key=lambda p: (p != col.main, rel(p))):
        spec = col.specs[p]
        lines = len(spec.raw.splitlines())
        it = item(
            "read",
            rel(p),
            f"read {rel(p)} whole",
            False,
            evidence=digest(repo_rel(p), start),
            excerpt=f"{rel(p)} — {lines} lines as staged",
            question=f"Have you read {rel(p)} whole in this request — every line, "
            "in sequential pages, with no skipped ranges and no search "
            "standing in for reading?",
        )
        probe = read_probe(spec, start, repo_rel(p), probes.get(it["key"], 0))
        if probe:
            it["probe"], it["expect"] = probe
            it["excerpt"] += (
                f"\nprobe: the id'd element that directly follows #{probe[0]} "
                "in document order"
            )
            it["question"] += (
                f" Name, as --ref, the id of the element that directly follows "
                f"#{probe[0]}; a wrong id moves the probe."
            )
        out.append(it)
    return out


def read_probe(spec, start, name, attempt):
    """A question only the file answers: (probe id, the id that directly
    follows it in document order), chosen from the worktree secret, the
    request and the file, and moved by each wrong answer. None when the file
    has fewer than two id'd elements. It raises a skipped read from free to
    one look at the file; it does not prove the read (dl-wholeload)."""
    ids = [i for i, _ in sorted(spec.elems.items(), key=lambda kv: kv[1][0])]
    if len(ids) < 2:
        return None
    h = hmac.new(
        secret(), f"read\0{start}\0{name}".encode(), hashlib.sha256
    ).hexdigest()
    # Each wrong answer steps to the next probe, so a moved probe is always
    # a different question; the step wraps round the file.
    i = (int(h, 16) + attempt) % (len(ids) - 1)
    return ids[i], ids[i + 1]


def sealed_cause(ctx, p, i, staged):
    """Why a HEAD-sealed claim P#I counts as changed by the candidate, or None."""
    if staged is None:
        return "file deleted"
    if p not in ctx.staged.specs:
        return "file leaves the collection (its split row is gone)"
    if i not in staged.elems:
        return "claim deleted or id changed"
    if i not in staged.sealed:
        return "data-sealed marker removed"
    if staged.text(i) != ctx.head_specs[p].text(i):
        return "content changed"
    if staged.sig(i) != ctx.head_specs[p].sig(i):
        return "cited source changed"
    return None


def sealed_items(ctx):
    """Each data-sealed claim at HEAD the candidate edits, deletes, renames,
    unmarks or drops from the collection: a decision change or a correction."""
    out = []
    if ctx.head_state != "ok" or ctx.baseline_error:
        return out
    for p, s in ctx.head.specs.items():
        if ctx.staged.mirrored(p) or ctx.head.mirrored(p):
            continue  # upstream's seals; an update is answered as an update
        for i in s.sealed:
            name = f"{repo_rel(p)}#{i}"
            try:
                staged = file_staged(p)
            except HistoryUnavailable as e:
                out.append(
                    item(
                        "baseline",
                        name,
                        f"staged tree unreadable for {name}: {e}",
                        True,
                    )
                )
                continue
            cause = sealed_cause(ctx, p, i, staged)
            if not cause:
                continue
            if p in (getattr(ctx, "lineage", None) or {}):
                branch = ctx.lineage[p]
                same = lambda sp: (
                    sp.sig(i) if sp is not None else None,
                    sp is not None and i in sp.sealed,
                )
                if same(branch) == same(staged):
                    continue  # the merged branch's edit, answered there
            now = staged.sig(i) if staged is not None and i in staged.elems else None
            was, now_view = sig_views(s.sig(i), now)
            out.append(
                item(
                    "sealed",
                    name,
                    f"sealed claim {name}: {cause}",
                    False,
                    evidence=digest(cause, sig_key(s.sig(i)), sig_key(now)),
                    excerpt=sealed_excerpt(was, now_view or ""),
                    question=f"{name} is sealed and this commit changes it ({cause}). "
                    "Is this a decision change (a decision row added or "
                    "changed in this commit) or a correction (state the reason)?",
                )
            )
    return out


def confirm_items(ctx):
    """Sealed corrections a previous request recorded without a decision row,
    still awaiting confirmation: asked of a review: commit naming the claim,
    never of the correcting request (its start commit bounds the search);
    start lists what awaits (dl-seal)."""
    col = ctx.staged
    out = []
    if (
        ctx.head_state != "ok"
        or subject_type(ctx.subject, "review") is None
        or not (ctx.request or {}).get("start")
    ):
        return out
    named, _ = subject_claims(ctx.subject)
    for name, sha, reason in pending_corrections(ctx.root, session_floor(ctx.request)):
        if name not in named:
            continue
        found = find_id(ctx, name)
        if found is None or found[1] not in col.specs[found[0]].sealed:
            continue
        now = col.specs[found[0]].text(found[1]) or ""
        it = item(
            "confirm",
            name,
            f"sealed correction awaiting confirmation: {name}",
            False,
            evidence=digest(name, sha, sig_key(col.specs[found[0]].sig(found[1]))),
            excerpt=f"{name} corrected at {sha[:7]} without a decision row \u2014 {reason}\n"
            f"now: {shorten(now, 300)}",
            question=f"A previous session corrected sealed claim {name} without naming "
            "the decision it restores. Does its current text agree with the "
            "decision it is sealed under? Answer confirmed, stating what you "
            "checked; if not, fix the file (a sealed change of its own).",
        )
        it["claim"] = name
        out.append(it)
    return out


def reseed_items(ctx):
    """A seed: subject on a collection file that already has a seed: boundary
    in its history: the re-seed discards that file's review baselines, so it
    is asked for its reason (bench #4: mid-life changes rode seed: past the
    fix gate). A first seed is not asked."""
    col = ctx.staged
    out = []
    if ctx.head_state != "ok" or subject_type(ctx.subject, "seed") is None:
        return out
    for n in staged_paths(ctx):
        p = canon(os.path.join(ctx.root, n))
        if p not in col.specs:
            continue
        floor = lineage_floor(ctx.root, p)
        if floor is None:
            continue
        name = repo_rel(p)
        edges = [l for l in col.specs[p].links if is_dep(l) and l["src"]]
        baselines = 0
        for l in edges:
            try:
                if review_baseline(p, l["src"], l["href"])[0]:
                    baselines += 1
            except HistoryUnavailable:
                pass
        it = item(
            "reseed",
            name,
            f"re-seed of {name}",
            False,
            evidence=digest(floor, name, str(baselines), str(len(edges))),
            excerpt=f"{name} already has a seed: boundary at {floor[:7]}; this commit "
            f"starts a new lineage, discarding {baselines} review baseline(s) "
            f"on {len(edges)} depends-on edge(s)",
            question=f"A seed: commit re-instantiates {name}: its review history stops "
            "counting. Is this a deliberate re-instantiation (answer reseed, "
            "with the reason)? A change to a live instance takes an ordinary "
            "type instead.",
        )
        it["claim"] = name
        out.append(it)
    return out


def removed_row_items(ctx):
    """Each decision row at HEAD the candidate drops (a row moved whole under
    the same id and text is not removed): replaced or retired."""
    col = ctx.staged
    current = {(p, rid) for p, sp in col.specs.items() for rid, _ in sp.rows()}
    moved = {(rid, norm(row)) for sp in col.specs.values() for rid, row in sp.rows()}
    out = []
    lineage = getattr(ctx, "lineage", None) or {}
    for p, sp in sorted(ctx.head_specs.items()):
        branch = (
            {rid for rid, _ in lineage[p].rows()}
            if lineage.get(p) is not None
            else set()
        )
        for rid, row in sp.rows():
            if (p, rid) in current or (rid, norm(row)) in moved:
                continue
            if p in lineage and rid not in branch:
                continue  # the merged branch dropped it too: answered there
            name = addr(p, rid)
            out.append(
                item(
                    "removed",
                    name,
                    f"decision row {name} removed",
                    False,
                    evidence=digest(norm(row)),
                    excerpt=shorten(norm(row), 400),
                    question=f"Decision {name} was removed. Was it replaced (name the "
                    "successor row, which keeps the displaced choice in its "
                    "rejected cell), or retired (no fresh session would "
                    "re-propose its alternative)?",
                )
            )
    return out


def cause_item(ctx, head, records):
    """A fix: is the cause established? Its evidence binds the subject, the
    changed paths and the text of every watch entry and diagnostic row the
    commit adds or changes, so rewriting one reopens the answer."""
    paths = sorted(set(staged_paths(ctx)))
    excerpt = f"subject: {ctx.subject}\nfiles: {', '.join(paths) or 'none'}"
    excerpt += (
        "".join(
            f"\n{label} {addr(p, eid)} ({kind}): {shorten(text, 240)}"
            for label, p, eid, kind, text in records
        )
        or "\nno watch entry or diagnostic-register row is added or changed in this commit"
    )
    return item(
        "cause",
        "fix",
        "is the cause established?",
        False,
        evidence=digest(
            head,
            ctx.subject,
            *paths,
            *[f"{addr(p, e)}={t}" for _, p, e, _, t in records],
        ),
        excerpt=excerpt,
        question="This commit is typed fix. A failure seen once gets a watch entry, "
        "added or updated in this commit, recording symptom, date, diagnosis, "
        "fix and the condition that closes it. Is the cause established (name "
        "the entry and what established it) or unverified (name the entry)? "
        "If this failure recurred with the same diagnosis, name the "
        "diagnostic-register row added or updated in this commit. If this is "
        "not a defect fix, rerun reconcile with a truthful subject; the staged "
        "candidate need not be aborted, reset or changed.",
    )


def asked_items(ctx, head, records):
    """What the work surfaced — a watch entry, a decision — asked of every
    commit but a review (which changes only the claims it names); a fix
    answers the watch question in its cause item. Evidence is bound to HEAD,
    so each commit is asked afresh: a prose rule asked nowhere is the rule
    that gets dropped (dl-asked)."""
    col = ctx.staged
    out = []
    if subject_type(ctx.subject, "review") is not None:
        return out
    if subject_type(ctx.subject, "fix") is None:
        watches = [
            (p, e, k, t) for label, p, e, k, t in records if label == "watch entry"
        ]
        excerpt = (
            "".join(
                f"watch entry {addr(p, e)} ({k}): {shorten(t, 240)}\n"
                for p, e, k, t in watches
            )
            or "no watch entry is added or changed in this commit\n"
        )
        out.append(
            item(
                "watched",
                "commit",
                "anything to watch?",
                False,
                evidence=digest(head, *[f"{addr(p, e)}={t}" for p, e, _, t in watches]),
                excerpt=excerpt.rstrip(),
                question="Did the work in this commit surface anything to watch: a "
                "failure, a surprise, a one-off, something routed around or "
                "resolved by assumption? Name the watch entry added or changed "
                "in this commit, or answer none.",
            )
        )
    rows = sorted(
        (addr(p, rid), col.specs[p].text(rid) or "") for rid, p in ctx.rows.items()
    )
    excerpt = (
        "".join(f"decision row {name}: {shorten(t, 240)}\n" for name, t in rows)
        or "no decision row is added or changed in this commit\n"
    )
    out.append(
        item(
            "decided",
            "commit",
            "anything decided?",
            False,
            evidence=digest(head, *[f"{n}={t}" for n, t in rows]),
            excerpt=excerpt.rstrip(),
            question="Did the work in this commit decide anything: a choice made "
            "against an alternative, in the files or in conversation? Name "
            "the decision row added or changed in this commit, or answer none.",
        )
    )
    out += described_items(ctx, head)
    return out


def described_items(ctx, head):
    """One disposition per added or changed owned-spec passage (P1 across the
    artifact boundary). A passage the commit deletes cannot remain a copy, so
    it is not asked; cutting a copy is how one is disposed of, and the item
    goes with it. HEAD and staged signatures are both bound, so an edit to the
    passage reopens its item."""
    out = []
    for (p, eid), kind in sorted(ctx.changed.items()):
        staged = ctx.staged.specs.get(p)
        previous = ctx.head_specs.get(p)
        if ctx.staged.mirrored(p) or staged is None or eid not in staged.elems:
            continue
        name = addr(p, eid)
        before = previous.sig(eid) if previous and eid in previous.elems else None
        after = staged.sig(eid)
        it = item(
            "described",
            name,
            f"how is {name} disposed?",
            False,
            evidence=digest(head, name, kind, repr(before), repr(after)),
            excerpt=f"passage {name} ({kind}); inspect its old and new text in git diff --cached",
            question="If this passage merely describes behavior or values the repository "
            "already owns (code, config, another artifact), cut it and rerun reconcile: a "
            "deleted passage is not asked. Or, for a passage that existed at HEAD, cut it "
            "down to a shorter link to the owning non-spec artifact and answer pointed --ref "
            "PASSAGE. Answer retained --ref PASSAGE --reason TEXT only for content the "
            "artifact does not own, naming the requirement, constraint, assumption, "
            "decision, exception or open question this passage carries; the reason is "
            "recorded in the trailer for review. A reworded copy remains a copy.",
        )
        it["path"], it["eid"] = p, eid
        out.append(it)
    return out


def derived_item(ctx, head, status_path=None, include_unlinked=True):
    """The bootloader is a derived view of the lock, open and risk lists
    (P14, dl-bootloader). One item checks it against its sources, asked when
    a source moves — any element a status line links, in any file of the
    collection, or a watch entry, decision row or sealed claim added, changed
    or removed — and, since dl-viewcheck, when the status line itself
    changes. Its evidence is the whole status line (was/now when changed)
    and every source it links: whole for a source a changed or removed
    clause links or that itself changed, else its opening with a route to
    the rest. Status-view-to-source relationships are checked here and not
    as neighbor items (neighbor_relations, dl-viewcheck). A linked source is
    a source by construction, whatever its id, so unaffected is refused for
    it, and for a status line that itself changed; `consistent` is legal only
    for a changed status line whose linked sources did not change, so it never
    replaces an answer a source change required. Asked of every commit but a
    review. Open totals and locked-decision counts/references are mechanical
    in check_structure; this item judges fidelity that computation cannot
    establish. Bench #4 left the line stale in 2/6 cells (dl-asked)."""
    col = ctx.staged
    if subject_type(ctx.subject, "review") is not None:
        return None
    # An imported main's status line is inert here (dl-operate): never a bootloader.
    status = [
        (p, s)
        for p, s in col.specs.items()
        if "status" in s.elems
        and not col.imported(p)
        and (status_path is None or p == status_path)
    ]
    # What each status line links, resolved across files, in document order.
    linked, linked_by, whole_files, via_file = [], {}, {}, set()
    for p, s in status:
        for l in s.links_in("status"):
            tp, fr = resolve(p, l["href"])
            tp = tp or p
            # A target outside the collection (a rel=external file) is not a
            # source this tool can read or compare; including it would report
            # it added on every commit.
            if not (tp in col.specs or tp in ctx.head_specs):
                continue
            if not fr:
                # A link to a whole file makes the file the source ("two open
                # items in portability.html"): any claim in it that now says
                # something else is a moved source (diag-viewsource).
                if tp != p:
                    whole_files.setdefault(tp, addr(p, "status"))
            elif (tp, fr) not in linked_by:
                linked_by[(tp, fr)] = addr(p, "status")
                linked.append((tp, fr))

    # A linked source moved when its whole signature did, descendants
    # included; ctx.changed attributes a nested edit to the child (diag-viewsource).
    def source_kind(tp, fr):
        hs = ctx.head_specs.get(tp)
        if hs is None or fr not in hs.elems:
            return "added"
        if tp not in col.specs or fr not in col.specs[tp].elems:
            return "removed"
        return "changed" if hs.sig(fr) != col.specs[tp].sig(fr) else None

    moved_sources = {(tp, fr): source_kind(tp, fr) for (tp, fr) in linked}
    moved_sources = {k: v for k, v in moved_sources.items() if v}
    for (q, eid), kind in sorted(ctx.claim_changed.items()):
        if q in whole_files and (q, eid) not in linked_by:
            linked_by[(q, eid)] = whole_files[q]
            moved_sources[(q, eid)] = kind
            via_file.add((q, eid))
            if kind != "removed":
                linked.append((q, eid))
    sources, texts, cited = [], [], set()
    seen_changed = dict(ctx.changed)
    for k, v in moved_sources.items():
        seen_changed.setdefault(k, v)
    for (p, eid), kind in sorted(seen_changed.items()):
        if eid == "status":
            continue
        spec = col.specs.get(p) or ctx.head_specs.get(p)
        if col.mirrored(p) and (p, eid) not in linked_by:
            continue  # upstream's rows: a source only if the line links it
        if not include_unlinked and (p, eid) not in linked_by:
            continue  # an unlinked global source is asked once, on the first line
        label = (
            "watch entry"
            if eid.startswith(WATCH_PREFIX)
            else (
                "decision row"
                if eid.startswith("dl-")
                else (
                    "sealed claim"
                    if spec is not None and eid in spec.sealed
                    else "linked source" if (p, eid) in linked_by else None
                )
            )
        )
        if not label:
            continue
        sources.append(f"{label} {addr(p, eid)} ({kind})")
        staged = col.specs.get(p)
        texts.append(sig_key(staged.sig(eid)) if staged and eid in staged.elems else "")
        # A source the line names exactly refuses unaffected; one reached
        # only through a whole-file link asks the item but may be answered
        # unaffected with a reason: most edits in a linked file leave the
        # clause about it true (diag-viewsource).
        if (
            (p, eid) in linked_by
            and (p, eid) in moved_sources
            and (p, eid) not in via_file
        ):
            cited.add(addr(p, eid))

    # A status line changed when its whole signature did: text and cited
    # structure including id'd descendants, which ctx.changed attributes to
    # the descendant and not to the line (diag-viewsource).
    def moved(p, s):
        if p not in ctx.head_specs or "status" not in ctx.head_specs[p].elems:
            return True
        return ctx.head_specs[p].sig("status") != s.sig("status")

    status_changed = [(p, s) for p, s in status if moved(p, s)]
    if not sources and not status_changed:
        return None
    # The view, whole: a clause under test must not be truncated away.
    view, whole = [], set()
    for p, s in status:
        now = s.text("status") or ""
        if (
            (p, s) in status_changed
            and p in ctx.head_specs
            and "status" in ctx.head_specs[p].elems
        ):
            was_raw = ctx.head_specs[p].raw[slice(*ctx.head_specs[p].elems["status"])]
            now_raw = s.raw[slice(*s.elems["status"])]
            view.append(f"bootloader {addr(p, 'status')} (changed)")
            view.append("  was: " + (ctx.head_specs[p].text("status") or ""))
            view.append("  now: " + now)
            for href in changed_clause_links(ctx.head_specs[p], s, "status"):
                tp, fr = resolve(p, href)
                if fr:
                    whole.add((tp or p, fr))
        else:
            view.append(
                f"bootloader {addr(p, 'status')}{' (added)' if (p, s) in status_changed else ''}: {now}"
            )
    if not status:
        view.append("bootloader: the top matter (no element with id status)")
    for tp, fr in linked:
        if (tp, fr) in moved_sources:
            whole.add((tp, fr))
    # The answer is bound to what it reviewed: the status line's text AND its
    # cited structure (a redirected citation with an unchanged label is a
    # change), and each linked source's identity and signature.
    bound = texts + [sig_key(s.sig("status")) for _, s in status]
    if linked:
        view.append(
            f"every source the status line links ({len(linked)}), as staged"
            + (
                f"; whole where a changed or removed clause links it or the source itself changed ({len(whole & set(linked))})"
                if whole & set(linked)
                else ""
            )
            + ":"
        )
    for tp, fr in linked:
        if tp not in col.specs or fr not in col.specs[tp].elems:
            view.append(f"  {addr(tp, fr)}: (missing — the link does not resolve)")
            continue
        t = col.specs[tp].text(fr) or ""
        bound.append(f"{addr(tp, fr)}={sig_key(col.specs[tp].sig(fr))}")
        kind = moved_sources.get((tp, fr))
        tag = f" ({kind})" if kind else ""
        if (tp, fr) in whole or len(t) <= VIEW_SOURCE_CAP:
            view.append(f"  {addr(tp, fr)}{tag}: {t}")
        else:
            view.append(
                f"  {addr(tp, fr)}{tag}: {t[:VIEW_SOURCE_CAP]} [+{len(t) - VIEW_SOURCE_CAP} chars: "
                + command(col, "show", addr(tp, fr))
                + "]"
            )
    # Former sources: a removed or re-pointed clause's targets no longer linked.
    former = [(tp, fr) for (tp, fr) in sorted(whole) if (tp, fr) not in linked_by]
    if former:
        view.append(
            f"sources a changed or removed clause linked at HEAD, no longer linked ({len(former)}), as staged:"
        )
        for tp, fr in former:
            if tp in col.specs and fr in col.specs[tp].elems:
                t = col.specs[tp].text(fr) or ""
                bound.append(f"{addr(tp, fr)}={sig_key(col.specs[tp].sig(fr))}")
                view.append(f"  {addr(tp, fr)}: {t}")
            else:
                view.append(f"  {addr(tp, fr)}: (not in the staged collection)")
    cited = sorted(cited)
    status_only = bool(status_changed) and not sources
    # The question offers exactly the answers validate accepts: keyed, like
    # them, on a changed line and on cited sources, not on status_only.
    checkable = bool(status_changed) and not cited
    if checkable:
        question = (
            "The status line is a derived view (P14): each clause restates a source it "
            "links, shown above. Check every clause against its source. Answer consistent "
            "(state the clause and source you checked most closely) when the line matches "
            "every source, rederived if you regenerated it whole in this commit, or deferred "
            "to a watch/open row naming this line; a clause that misstates its source: fix it."
        )
    elif status_changed:
        question = (
            "The status line changed and so did a source it links. Re-derive the line "
            "whole from the locked list, open table and top-risk source, in the files, and "
            "answer rederived; or defer it to a watch/open row naming this line."
        )
    elif cited:
        question = (
            "A source this unchanged status line names moved. Re-read the whole line against "
            "the staged sources. If its existing wording still holds, answer rechecked with "
            "the clause and source that establish why; otherwise change and re-derive it. "
            "Rederived and unaffected are not offered for an unchanged line with an exactly "
            "cited moved source. You may instead defer it to a watch/open row naming this line."
        )
    else:
        question = (
            "These sources of the bootloader moved while this status line stayed unchanged. "
            "If the existing line remains true, answer unaffected by this change (state why); otherwise change "
            "and re-derive it, or defer it to a watch/open row naming this line."
        )
    question += (
        " Open totals and locked-decision counts/references have already passed "
        "mechanical derivation; review the remaining interpretive prose, including top risk."
    )
    it = item(
        "derived",
        "bootloader",
        (
            "does the status line match its sources?"
            if checkable
            else "is the bootloader re-derived?"
        ),
        False,
        evidence=digest(head, *sources, *bound),
        excerpt="\n".join(sources + view),
        question=question,
    )
    it["status_only"] = status_only
    it["status_changed"] = bool(status_changed)
    if status_path is not None:
        it["status_addr"] = addr(status_path, "status")
        it["key"] = "derived:" + it["status_addr"]
    if cited:
        it["cited"] = cited
        it["excerpt"] += "\nthe status line links changed source(s): " + ", ".join(
            cited
        )
    return it


def derived_items(ctx, head):
    """One derived judgment per affected status line, not per citation.

    Unlinked watch/decision/sealed sources ride the first line only; exactly
    linked sources belong to each line that cites them. The legacy singular
    helper remains available to direct callers and small unit fixtures.
    """
    if subject_type(ctx.subject, "review") is not None:
        return []
    paths = [
        p
        for p, s in ctx.staged.specs.items()
        if "status" in s.elems and not ctx.staged.imported(p)
    ]
    out = []
    for index, path in enumerate(paths):
        it = derived_item(
            ctx,
            head,
            status_path=path,
            include_unlinked=index == 0,
        )
        if it is not None:
            out.append(it)
    return out


BR = re.compile(r"<br\s*/?>", re.I)


def changed_clause_links(head_spec, staged_spec, eid):
    """hrefs of the parser's links inside the <br>-delimited clauses of EID
    that a change touched, in both the HEAD and the staged markup, so a
    removed clause's former sources are included (dl-viewcheck). Links come
    from the parser, not a regex, so quoting style cannot hide one."""
    import difflib

    out = []
    spans = [
        (sp, sp.raw[slice(*sp.elems[eid])], sp.elems[eid][0])
        for sp in (staged_spec, head_spec)
    ]
    (now_sp, now_raw, now_base), (was_sp, was_raw, was_base) = spans
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(
        None, was_raw, now_raw
    ).get_opcodes():
        if tag == "equal":
            continue
        for sp, raw, base, a, b in (
            (now_sp, now_raw, now_base, j1, j2),
            (was_sp, was_raw, was_base, i1, i2),
        ):
            brs = [(m.start(), m.end()) for m in BR.finditer(raw)]
            lo = max([e for s_, e in brs if s_ < a], default=0)
            hi = min([s_ for s_, e in brs if s_ >= b], default=len(raw))
            out += [
                l["href"] for l in sp.links_in(eid) if base + lo <= l["off"] < base + hi
            ]
    return out


def within_status(spec, eid):
    """EID is the status line or an id'd element nested in it: its links are
    the derived view's own (dl-viewcheck)."""
    if "status" not in spec.elems or eid not in spec.elems:
        return False
    s0, e0 = spec.elems["status"]
    s1, e1 = spec.elems[eid]
    return s0 <= s1 and e1 <= e0


def neighbor_relations(ctx):
    """{(path, id): {(label, excerpt, evidence)}} — every unchanged claim one
    hop from a changed claim (cites it or is cited by it), plus the claims
    linked from changed text outside every id'd element."""
    col = ctx.staged
    neighbors = {}
    for tp, fr, label, snippet in unanchored_links(ctx):
        neighbors.setdefault((tp, fr), set()).add((label, snippet, snippet))
    for (p, eid), kind in ctx.changed.items():
        if kind == "removed" or p not in col.specs:
            continue
        if (
            within_status(col.specs[p], eid)
            and subject_type(ctx.subject, "review") is None
        ):
            continue  # status-view-to-source relationships: derived_item (dl-viewcheck);
            # a review: commit gets no view item, so its neighbors stay
        for l in col.specs[p].links:
            if l["src"] != eid:
                continue
            tp, fr = resolve(p, l["href"])
            tp = tp or p
            if fr and tp in col.specs and fr in col.specs[tp].elems:
                neighbors.setdefault((tp, fr), set()).add(
                    claim_rel(ctx, p, eid, "cited by")
                )
    for q, sq in col.specs.items():
        for l in sq.links:
            if not l["src"]:
                continue
            tp, fr = resolve(q, l["href"])
            if fr is None:
                continue
            tp = tp or q
            # a citer is answered when the claim it cites now says something
            # else, an edit nested in one of its id'd descendants included
            if ctx.claim_changed.get((tp, fr)) in ("added", "changed"):
                neighbors.setdefault((q, l["src"]), set()).add(
                    claim_rel(ctx, tp, fr, "cites")
                )
    return {
        k: v
        for k, v in neighbors.items()
        if k not in ctx.changed and not col.mirrored(k[0])
    }


def changed_dependencies(ctx, np_, nid):
    """Targets of NP_#NID's depends-on links whose signature (rendered text
    or cited structure) this commit changes. The obligation follows the
    signature (owed_reviews), so the review a holds answer records does too:
    a re-pointed source owes a review, a cosmetic markup edit does not."""
    col = ctx.staged
    out = []
    for l in col.specs[np_].links_in(nid):
        tp, fr = resolve(np_, l["href"])
        tp = tp or np_
        if not is_dep(l) or l["src"] != nid or not fr:
            continue
        was = ctx.head_specs[tp].sig(fr) if tp in ctx.head_specs else None
        if ctx.claim_changed.get((tp, fr)) in ("added", "changed") and was != col.specs[
            tp
        ].sig(fr):
            out.append(addr(tp, fr))
    return out


def neighbor_items(ctx):
    """One item per neighbor. A dependent of a target this commit changes is
    asked the review question here, so `holds` records the review (A1)
    instead of leaving an obligation for an empty review: commit to clear."""
    col = ctx.staged
    out = []
    for (np_, nid), rels in sorted(
        neighbor_relations(ctx).items(), key=lambda kv: addr(*kv[0])
    ):
        ntext = col.specs[np_].text(nid) or ""
        rels = sorted(rels)
        name = addr(np_, nid)
        lines = [f"{name}: {shorten(ntext, 300)}"]
        lines += [f"  {label}: {snippet}" for label, snippet, _ in rels]
        it = item(
            "neighbor",
            name,
            f"neighbor {name}",
            False,
            evidence=digest(
                sig_key(col.specs[np_].sig(nid)), *[ev for _, _, ev in rels]
            ),
            excerpt="\n".join(lines),
            question=f"Does {name} still hold against the changed claims it "
            "cites or is cited by? If not, fix it in the files.",
        )
        targets = changed_dependencies(ctx, np_, nid)
        if targets:
            it["claim"] = f"{repo_rel(np_)}#{nid}"
            it["question"] += (
                f" It depends on {', '.join(targets)}: holds records this "
                f"commit as its review (Reconciled: reviewed {it['claim']}); "
                "a fix to the claim itself takes a review: commit. If this "
                "dependent lies outside your live announced scope or claimed "
                "repair and you must not edit it, answer deferred --reason "
                "(Reconciled: neighbor deferred, not a review) and name it in "
                "your handoff; integration remains responsible."
            )
        out.append(it)
    return out


def judgment_items(ctx):
    """Every question the candidate is asked, in QUESTION_ORDER."""
    head = head_sha() or "unborn"
    records = cause_records(ctx)
    items = read_items(ctx) + reseed_items(ctx) + sealed_items(ctx) + confirm_items(ctx)
    items += removed_row_items(ctx)
    if subject_type(ctx.subject, "fix") is not None:
        items.append(cause_item(ctx, head, records))
    items += asked_items(ctx, head, records)
    items += import_items(ctx) + inherit_items(ctx)
    items += derived_items(ctx, head)
    items += neighbor_items(ctx)
    items = par_items(
        ctx, items
    )  # parallel work: merge assessments, dispositions, claims
    order = {k: n for n, k in enumerate(QUESTION_ORDER)}
    return sorted(items, key=lambda it: (it["mech"], order.get(it["kind"], 99)))


def cause_records(ctx):
    """Watch entries and diagnostic-register rows this commit adds or changes:
    the records a fix's cause answer names. Their text is part of the cause
    item's evidence, so rewriting one reopens the answer. A row changed only
    inside an id'd descendant is still a changed row (dl-twochanges)."""
    out = []
    for (p, eid), kind in sorted(ctx.claim_changed.items()):
        if kind == "removed" or p not in ctx.staged.specs:
            continue
        s = ctx.staged.specs[p]
        if s.tags.get(eid) != "tr" or ctx.staged.mirrored(p):
            continue
        if eid.startswith(WATCH_PREFIX):
            out.append(("watch entry", p, eid, kind, s.text(eid) or ""))
        elif any(a <= s.elems[eid][0] < b for a, b in diagnostic_spans(s)):
            out.append(("diagnostic row", p, eid, kind, s.text(eid) or ""))
    return out


def claim_rel(ctx, p, eid, how):
    """A neighbor relation to a changed claim: (label, excerpt, evidence)."""
    was = ctx.head_specs[p].sig(eid) if p in ctx.head_specs else None
    now_sig = ctx.staged.specs[p].sig(eid)
    _, now = change_window(*sig_views(was, now_sig), 200)
    return (
        f"{how} {addr(p, eid)} ({ctx.claim_changed[(p, eid)]})",
        now,
        f"{addr(p, eid)}={sig_key(now_sig)}",
    )


def unanchored_links(ctx):
    """Links on changed lines outside every id'd element. -> [(target path,
    id, label, excerpt)]. Such text has no id, so nothing can refer to it;
    the claims it links to are its only traceable neighbors."""
    out = []
    if ctx.head_state != "ok":
        return out
    shared = [p for p in sorted(ctx.staged.specs) if p in ctx.head_specs]
    hunks = staged_hunks(ctx.root, [repo_rel(p) for p in shared])
    for p in shared:
        s = ctx.staged.specs[p]
        diff = hunks[repo_rel(p)]
        hs = ctx.head_specs[p]
        branch = lineage_text(ctx, p)
        old_line = new_line = 0
        for text in diff.splitlines():
            m = HUNK_RE.match(text)
            if m:
                old_line, new_line = int(m.group(1)), int(m.group(2))
                continue
            if text.startswith(("+++", "---")) or text[:1] not in "+-":
                continue
            # a removed line is placed in HEAD's file, an added one in the candidate's
            spec, n = (hs, old_line) if text[0] == "-" else (s, new_line)
            if text[0] == "-":
                old_line += 1
            else:
                new_line += 1
            if not 0 < n <= len(spec._lines):
                continue
            if branch is not None and (text[1:] in branch) == (text[0] == "+"):
                continue  # the merged branch's line, answered there
            start = spec._lines[n - 1]
            end = spec._lines[n] if n < len(spec._lines) else len(spec.raw)
            for l in spec.links:
                if l["src"] is not None or not start <= l["off"] < end:
                    continue
                tp, fr = resolve(p, l["href"])
                tp = tp or p
                if fr and tp in ctx.staged.specs and fr in ctx.staged.specs[tp].elems:
                    where = "added" if text[0] == "+" else "removed"
                    out.append(
                        (
                            tp,
                            fr,
                            f"cited by text {where} outside any claim in {rel(p)}",
                            shorten(text[1:].strip(), 200),
                        )
                    )
    return out


# ---- state in Git metadata


def git_dir():
    return git_dir_for()


def state_path(name):
    return os.path.join(git_dir(), "lspec", name)


def read_state(name):
    try:
        with open(state_path(name), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except (FileNotFoundError, ValueError):
        return None


def write_state(name, data):
    write_json(state_path(name), data)


def write_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(
        prefix="." + os.path.basename(path), dir=os.path.dirname(path)
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, sort_keys=True, indent=2)
            f.write("\n")
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def remove_state(name):
    try:
        os.unlink(state_path(name))
    except FileNotFoundError:
        pass


# ---- opt-in session continuity brief
# Task state only, never design state: an untracked 0600 JSON file in the common
# git dir's lspec state, one home and one-hop pointers from participating
# repositories. `start` prints it; `finish` never clears it; only `session
# clear` does. Design facts stay in specs and commits.

SESSION_FORMAT = "lspec-session-1"
SESSION_ROLES = ("operating", "upstream", "importer", "participant")
SESSION_STATES = ("uncommitted", "staged", "committed", "submitted", "landed")
SESSION_OWNERS = ("importer", "upstream")


def session_common_dir():
    """The git common dir: shared by linked worktrees, unlike the per-worktree
    absolute git dir. Worktrees name it in a `commondir` file; a bundled
    geometry result supplies it when GIT_COMMON_DIR does not override it. No
    extra git call."""
    d = os.path.abspath(git_dir())
    if not os.environ.get("GIT_COMMON_DIR"):
        facts = _REPO_FACTS.get((os.getcwd(), _repo_env_tag()))
        if facts is not None and facts.get("gitdir") == d:
            return facts["common"]
    marker = os.path.join(d, "commondir")
    if os.path.isfile(marker):
        with open(marker, encoding="utf-8") as f:
            target = f.read().strip()
        if target:
            return os.path.abspath(os.path.join(d, target))
    return d


def session_home_path():
    return os.path.join(session_common_dir(), "lspec", "session.json")


def session_pointer_path():
    return os.path.join(session_common_dir(), "lspec", "session-home")


def _read_json_file(path):
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _session_token():
    """The worktree's session token if one exists; never creates it. This is
    the local identity `session open` records, so a brief is adopted only by
    the worktree that opened it (dl-session)."""
    if os.environ.get("LSPEC_SESSION"):
        return os.environ["LSPEC_SESSION"]
    try:
        with open(state_path("session")) as f:
            return f.read().strip() or None
    except OSError:
        return None


def session_adopted(data):
    """True when the current worktree opened this brief. A different worktree
    of the same repository, a linked repository reading through a pointer, or
    a brief with no recorded token is another session's: it may only learn the
    brief exists (dl-session)."""
    owner = (data or {}).get("session")
    return bool(owner) and owner == _session_token()


def session_load():
    """-> (path, data, origin, problem). One hop only: a pointer names the home."""
    home = session_home_path()
    if os.path.isfile(home):
        data = _read_json_file(home)
        if data is None:
            return home, None, "home", f"{home} is unreadable; clear it to re-open"
        return home, data, "home", None
    ptr = session_pointer_path()
    if os.path.isfile(ptr):
        named = (_read_json_file(ptr) or {}).get("home")
        if not isinstance(named, str) or not named:
            return None, None, "pointer", f"{ptr} names no home"
        if os.path.isfile(named):
            data = _read_json_file(named)
            if data is None:
                return named, None, "pointer", f"{named} (via {ptr}) is unreadable"
            return named, data, "pointer", None
        return named, None, "pointer", f"pointer {ptr} names a missing home: {named}"
    return None, None, None, None


def _session_flat(value):
    return " ".join(str(value or "").split())


def session_repo_now(path):
    try:
        branch = git(
            "-C", path, "rev-parse", "--abbrev-ref", "HEAD", check=False
        ).strip()
        head = git("-C", path, "rev-parse", "HEAD", check=False).strip()
    except OSError:
        return None
    return {"branch": branch or None, "head": head or None}


def session_import_decls(main_path):
    """The split-row import declarations of MAIN, without loading the collection."""
    try:
        with open(main_path, encoding="utf-8") as f:
            text = f.read()
    except OSError:
        return None
    out = {}
    for m in re.finditer(
        r'<tr\b[^>]*\bid="dl-split-([^"]+)"[^>]*>.*?</tr>', text, re.S
    ):
        decl = import_decl(m.group(0))
        if isinstance(decl, dict):
            out[m.group(1)] = decl
    return out


def session_stale(data):
    """Moved bases and import settings, re-derived locally; never network."""
    stale, seen = [], set()
    for r in [data.get("home") or {}] + list(data.get("repos") or []):
        path = r.get("path")
        if not path or path in seen:
            continue
        seen.add(path)
        if not os.path.isdir(path):
            stale.append(f"repo missing: {path}")
            continue
        now = session_repo_now(path)
        if now is None:
            stale.append(f"repo unreadable: {path}")
            continue
        if r.get("head") and now.get("head") != r.get("head"):
            stale.append(
                f"basis moved: {path} {short(r.get('head'))} -> {short(now.get('head'))}"
            )
        if r.get("branch") and now.get("branch") != r.get("branch"):
            stale.append(
                f"branch moved: {path} {r.get('branch')} -> {now.get('branch')}"
            )
    home = data.get("home") or {}
    main = home.get("main")
    if main:
        decls = session_import_decls(os.path.join(home.get("path", ""), main))
        if decls is not None:
            for rec in data.get("imports") or []:
                name = rec.get("name")
                cur = decls.get(name)
                if cur is None:
                    stale.append(f"import {name}: declaration gone")
                    continue
                moved = [
                    f"{k} {rec.get(k)} -> {cur.get(k)}"
                    for k in ("edits", "version", "rev", "source")
                    if rec.get(k) != cur.get(k)
                ]
                if moved:
                    stale.append(f"import {name}: settings moved ({'; '.join(moved)})")
    return stale


def session_lines(data, stale, path):
    task = data.get("task") or {}
    out = [f"SESSION — brief at {path} (task state, not spec; opt-in)"]
    out.append(f"  intent: {_session_flat(task.get('intent'))}")
    out.append(f"  done: {_session_flat(task.get('done'))}")
    out.append(f"  next: {_session_flat(task.get('next')) or '(none set)'}")
    repos, seen = [], set()
    for r in [data.get("home") or {}] + list(data.get("repos") or []):
        if r.get("path") and r["path"] not in seen:
            seen.add(r["path"])
            repos.append(r)
    for r in repos:
        out.append(
            f"  repo {r.get('path')} [{r.get('role')}] "
            f"{r.get('branch')}@{short(r.get('head'))}"
        )
    for rec in data.get("imports") or []:
        out.append(
            f"  import {rec.get('name')}: {rec.get('edits')}, {rec.get('version')} "
            f"@ {short(rec.get('rev'))} — write: {rec.get('write')} ({rec.get('source')})"
        )
    for p in data.get("pending") or []:
        out.append(
            f"  pending {p.get('id')}: {_session_flat(p.get('text'))} -> "
            f"{p.get('destination')} (resolves: {p.get('resolves')})"
        )
    for c in data.get("changes") or []:
        out.append(f"  change {c.get('path')} [{c.get('state')}, {c.get('owner')}]")
    for line in stale:
        out.append(f"  STALE — {line}")
    out.append(
        "  show: python3 lspec.py session show; clear: python3 lspec.py session clear"
    )
    return out


def session_start_lines():
    path, data, _origin, problem = session_load()
    if problem:
        return [
            f"SESSION — {problem}; clear or re-open it with python3 lspec.py session"
        ]
    if data is None:
        return []
    if not session_adopted(data):
        return [
            f"SESSION — another session's brief exists at {path} "
            "(task state, not spec; opt-in)",
            "  read it explicitly: python3 lspec.py session show --adopt",
        ]
    return session_lines(data, session_stale(data), path)


def session_finish_line():
    path, data, _origin, problem = session_load()
    if problem:
        return f"SESSION — {problem}; finish does not clear it"
    if data is None:
        return ""
    if not session_adopted(data):
        return (
            f"SESSION — another session's brief remains at {path} "
            "(task state, not spec); finish never clears it"
        )
    task = data.get("task") or {}
    return (
        f"SESSION — an active brief remains at {path} (task state, not spec); "
        f"finish never clears it. next: {_session_flat(task.get('next')) or '(none set)'}; "
        "clear explicitly: python3 lspec.py session clear"
    )


def session_show(_args):
    path, data, origin, problem = session_load()
    if problem:
        print(f"SESSION — {problem}")
        return 1
    if data is None:
        print(
            "SESSION — none (opt-in: python3 lspec.py session open --intent TEXT --done TEXT)"
        )
        return 0
    adopted = session_adopted(data)
    if not adopted and not getattr(_args, "adopt", False):
        print(
            f"SESSION — another session's brief exists at {path} "
            "(task state, not spec; opt-in)"
        )
        print("  read it explicitly: python3 lspec.py session show --adopt")
        return 0
    if getattr(_args, "json", False):
        print(json.dumps(data, sort_keys=True, indent=2))
        return 0
    if not adopted:
        print(f"SESSION — showing another session's brief at {path} (read-only)")
    for line in session_lines(data, session_stale(data), path):
        print(line)
    print(f"  origin: {origin}")
    return 0


@contextlib.contextmanager
def _session_cwd(path):
    cwd = os.getcwd()
    os.chdir(path)
    try:
        yield
    finally:
        os.chdir(cwd)


def _session_git_read(path, *args):
    try:
        r = subprocess.run(
            ["git", "-C", path, *args],
            capture_output=True,
            text=True,
            check=False,
        )
        return r.returncode, r.stdout, r.stderr
    except OSError as e:
        return 127, "", str(e)


def _session_repo_state(path):
    """Live read-only git state for one participating repository: branch,
    head, upstream tracking and ahead/behind counts, and status entries."""
    state = {
        "path": path,
        "root": None,
        "branch": None,
        "head": None,
        "detached": False,
        "upstream": None,
        "ahead": None,
        "behind": None,
        "dirty": False,
        "entries": [],
        "error": None,
    }
    if not os.path.isdir(path):
        state["error"] = "missing"
        return state
    rc, out, _ = _session_git_read(path, "rev-parse", "--show-toplevel")
    if rc != 0 or not out.strip():
        state["error"] = "unreadable"
        return state
    root = canon(out.strip())
    state["root"] = root
    rc, out, _ = _session_git_read(root, "rev-parse", "--abbrev-ref", "HEAD")
    branch = out.strip() if rc == 0 else ""
    rc_h, out_h, _ = _session_git_read(root, "rev-parse", "--verify", "HEAD")
    head = out_h.strip() if rc_h == 0 else None
    state["head"] = head
    if branch == "HEAD" or not branch:
        if head:
            branch = short(head)
            state["detached"] = True
        else:
            branch = branch or "(unborn)"
    state["branch"] = branch
    rc_u, out_u, _ = _session_git_read(
        root,
        "rev-parse",
        "--abbrev-ref",
        "--symbolic-full-name",
        "@{u}",
    )
    upstream = out_u.strip() if rc_u == 0 else ""
    if upstream:
        state["upstream"] = upstream
        rc_c, out_c, _ = _session_git_read(
            root, "rev-list", "--left-right", "--count", f"HEAD...{upstream}"
        )
        parts = out_c.split() if rc_c == 0 else []
        if len(parts) == 2:
            try:
                state["ahead"], state["behind"] = int(parts[0]), int(parts[1])
            except ValueError:
                pass
    rc_s, out_s, _ = _session_git_read(
        root, "status", "--porcelain=v1", "-z", "--untracked-files=all"
    )
    if rc_s == 0:
        entries, tokens, i = [], out_s.split("\0"), 0
        while i < len(tokens):
            entry = tokens[i]
            i += 1
            if not entry:
                continue
            code = entry[:2]
            paths = [entry[3:]] if len(entry) > 3 else []
            if ("R" in code or "C" in code) and i < len(tokens):
                old = tokens[i]
                i += 1
                if old:
                    paths.append(old)
            for p in paths:
                entries.append({"code": code, "path": p})
        state["entries"] = entries
        state["dirty"] = bool(entries)
    return state


def _session_repo_main(root, record, data):
    """The collection main of ROOT: record/brief main, then existing
    discovery (request/live-spec, AGENTS.md, a sole main-shaped file)."""
    for hint in (record.get("main"),):
        if isinstance(hint, str) and hint.strip():
            cand = hint if os.path.isabs(hint) else os.path.join(root, hint)
            if os.path.isfile(cand):
                return canon(cand)
    home = data.get("home") or {}
    if os.path.abspath(home.get("path") or "") == os.path.abspath(root):
        hint = home.get("main")
        if isinstance(hint, str) and hint.strip():
            cand = hint if os.path.isabs(hint) else os.path.join(root, hint)
            if os.path.isfile(cand):
                return canon(cand)
    try:
        with _session_cwd(root):
            main = default_main()
            if main and os.path.isfile(main):
                return canon(main)
            main = agents_main(".")
            if main and os.path.isfile(main):
                return canon(os.path.join(root, main))
            mains = []
            for fp in html_files(root):
                if under_imports(fp, root):
                    continue
                try:
                    if is_main(Spec(fp)):
                        mains.append(fp)
                except OSError:
                    pass
            if len(mains) == 1:
                return canon(mains[0])
    except (OSError, RuntimeError):
        return None
    return None


def _session_tracking_notices(col):
    """tracking_notices over COL while preserving lspec/tracking.json:
    session sync is a report, not a check that updates transaction state."""
    path = state_path("tracking.json")
    state_dir = os.path.dirname(path)
    dir_existed = os.path.isdir(state_dir)
    existed = os.path.isfile(path)
    prior = None
    if existed:
        try:
            with open(path, "rb") as f:
                prior = f.read()
        except OSError:
            prior = None
    try:
        return tracking_notices(col)
    finally:
        try:
            if existed and prior is not None:
                os.makedirs(state_dir, exist_ok=True)
                fd, tmp = tempfile.mkstemp(prefix=".tracking.json", dir=state_dir)
                with os.fdopen(fd, "wb") as f:
                    f.write(prior)
                os.replace(tmp, path)
            elif not existed and os.path.exists(path):
                os.unlink(path)
            if not dir_existed and os.path.isdir(state_dir):
                try:
                    os.rmdir(state_dir)
                except OSError:
                    pass
        except OSError:
            pass


def _session_norm_remote(value):
    """Compare source/remote URLs without trailing '.git' or '/'."""
    if not isinstance(value, str):
        return ""
    text = value.strip()
    while True:
        if text.endswith("/"):
            text = text[:-1]
        elif text.endswith(".git"):
            text = text[:-4]
        else:
            break
    return text


def _session_is_remote(source):
    return bool(re.match(r"^[A-Za-z][\w+.-]*://|^[\w.-]+@[\w.-]+:", source))


def _session_repo_matches_source(path, source, root):
    if not os.path.isdir(path):
        return False
    if not _session_is_remote(source):
        try:
            src = local_source(source, root=root)
        except (OSError, RuntimeError):
            src = source
        try:
            return canon(os.path.abspath(path)) == canon(src)
        except OSError:
            return False
    target = _session_norm_remote(source)
    if not target:
        return False
    rc, out, _ = _session_git_read(path, "remote")
    remotes = out.split() if rc == 0 else []
    for remote in remotes:
        rc_u, out_u, _ = _session_git_read(path, "remote", "get-url", remote)
        if rc_u == 0 and _session_norm_remote(out_u.strip()) == target:
            return True
    return False


def _session_source_repo(source, root, records):
    if not isinstance(source, str) or not source.strip():
        return None
    source = source.strip()
    for rec in records:
        path = rec.get("path") if isinstance(rec, dict) else None
        if path and _session_repo_matches_source(path, source, root):
            return path
    return None


def _session_branch_hint(source, rev, root, recorded=None, repo=None):
    """Best-effort followed branch from a brief record or the local source's
    own branches; never a network fetch."""
    if isinstance(recorded, str) and recorded.strip():
        return recorded.strip()
    if not rev:
        return None
    if repo:
        src = repo
    else:
        try:
            src = local_source(source, root=root)
        except (OSError, RuntimeError):
            return None
    if not src or not os.path.isdir(src):
        return None
    rc, out, _ = _session_git_read(
        src,
        "for-each-ref",
        "--format=%(refname:short)",
        "--points-at",
        rev,
        "refs/heads",
    )
    exact = [x.strip() for x in out.splitlines() if x.strip()] if rc == 0 else []
    rc_c, out_c, _ = _session_git_read(
        src, "symbolic-ref", "--quiet", "--short", "HEAD"
    )
    current = out_c.strip() if rc_c == 0 else None
    if exact:
        return current if current in exact else exact[0]
    rc, out, _ = _session_git_read(
        src,
        "for-each-ref",
        "--format=%(refname:short)",
        "--contains",
        rev,
        "refs/heads",
    )
    contains = [x.strip() for x in out.splitlines() if x.strip()] if rc == 0 else []
    if current and current in contains:
        return current
    if len(contains) == 1:
        return contains[0]
    return contains[0] if contains else None


def _session_write_rule(rec):
    return (
        "mirrored \u2014 never edit locally"
        if rec["edits"] == "mirrored"
        else "melded \u2014 owned here"
    )


def _session_import_lines(rec, note, root, brief_rec, out, attention, source_repo=None):
    name, rev, edits, version = (
        rec["name"],
        rec["rev"],
        rec["edits"],
        rec["version"],
    )
    if version == "tracking":
        state = note["state"] if note else "unknown"
    else:
        state = "current"
    extra = " (pinned; not tracked)" if version != "tracking" else ""
    out.append(
        f"  import {name}: {edits}, {version} @ {rev} \u2014 source {rec['source']}; "
        f"state={state}{extra}; write rule: {_session_write_rule(rec)}"
    )
    if version != "tracking":
        return
    recorded = None
    if isinstance(brief_rec, dict):
        for key in ("branch", "ref"):
            value = brief_rec.get(key)
            if isinstance(value, str) and value.strip():
                recorded = value.strip()
                break
    branch = _session_branch_hint(rec["source"], rev, root, recorded, repo=source_repo)
    if state == "behind":
        on = f" on branch {branch}" if branch else ""
        detail = f" ({note['line']})" if note and note.get("line") else ""
        out.append(f"    update available: behind{on}{detail}")
        out.append(f"    hint: python3 lspec.py import --update {name}")
        attention.append(f"{name}: update available (behind{on})")
    elif state in ("ahead", "unrelated"):
        at = branch or "BRANCH"
        out.append(
            f"    wrong-line warning (default-branch mismatch): pass --at {at} when updating"
        )
        out.append(f"    hint: python3 lspec.py import --update {name} --at {at}")
        attention.append(f"{name}: wrong-line ({state}) — pass --at {at}")
    elif state in ("unreachable", "unknown"):
        line = note["line"] if note and note.get("line") else state
        out.append(f"    note: {line}")


def session_sync(_args):
    """Read-only report over the adopted brief's repositories and imports:
    repo branch/head/upstream/dirty state, import tracking state and write
    rules, and obligations/mismatches. Never writes the brief or repository,
    fetches or pushes a participating repo, updates imports, or blocks."""
    path, data, _origin, problem = session_load()
    if problem:
        print(f"SESSION \u2014 {problem}")
        return 1
    if data is None:
        print(
            "SESSION \u2014 none (opt-in: python3 lspec.py session open --intent TEXT --done TEXT)"
        )
        return 0
    if not session_adopted(data):
        print(
            f"SESSION \u2014 another session's brief exists at {path} "
            "(task state, not spec; opt-in)"
        )
        print("  read it explicitly: python3 lspec.py session show --adopt")
        return 0
    records, seen = [], set()
    for rec in [data.get("home") or {}] + list(data.get("repos") or []):
        if not isinstance(rec, dict) or not rec.get("path"):
            continue
        rp = os.path.abspath(rec["path"])
        if rp in seen:
            continue
        seen.add(rp)
        records.append({**rec, "path": rp})
    brief_imports = {}
    for rec in data.get("imports") or []:
        if isinstance(rec, dict) and rec.get("name"):
            rp = rec.get("repo")
            brief_imports[(os.path.abspath(rp) if rp else None, rec["name"])] = rec
    out = [f"SYNC \u2014 brief at {path} (read-only; task state, not spec)"]
    attention = []
    for record in records:
        rp = record["path"]
        role = record.get("role") or "participant"
        out.append(f"REPO {rp} [{role}]")
        state = _session_repo_state(rp)
        if state["error"]:
            out.append(f"  {state['error']} repository path: {rp}")
            attention.append(f"{rp}: {state['error']} repository path")
            continue
        root = state["root"]
        branch = state["branch"]
        branch_text = branch + (" (detached HEAD)" if state["detached"] else "")
        head = state["head"] or "(no commits)"
        out.append(f"  branch: {branch_text}  head: {head}")
        if state["upstream"]:
            ahead = state["ahead"]
            behind = state["behind"]
            counts = (
                f" (ahead {ahead}, behind {behind})"
                if ahead is not None and behind is not None
                else " (counts unknown)"
            )
            out.append(f"  upstream: {state['upstream']}{counts}")
            if ahead:
                out.append(
                    f"  push pending: {ahead} commit(s) ahead of {state['upstream']}"
                )
                attention.append(f"{rp}: push pending ({ahead} ahead)")
        else:
            out.append("  upstream: none")
        dirty_count = len(state["entries"])
        out.append(
            f"  working tree: {'dirty (' + str(dirty_count) + ' path(s))' if state['dirty'] else 'clean'}"
        )
        main = _session_repo_main(root, record, data)
        col = None
        notices = {}
        if main:
            try:
                with _session_cwd(root):
                    col = Collection(main)
            except (OSError, RuntimeError) as e:
                out.append(f"  note: collection unreadable ({e})")
                col = None
            if col is not None:
                try:
                    with _session_cwd(root):
                        notices = {n["name"]: n for n in _session_tracking_notices(col)}
                except (OSError, RuntimeError) as e:
                    out.append(f"  note: tracking check failed ({e})")
                    notices = {}
        if col is not None:
            for rec in sorted(
                (r for r in col.imports.values() if not r["nested"]),
                key=lambda r: r["name"],
            ):
                brief_rec = brief_imports.get((rp, rec["name"])) or brief_imports.get(
                    (root, rec["name"])
                )
                source_repo = _session_source_repo(rec["source"], root, records)
                _session_import_lines(
                    rec,
                    notices.get(rec["name"]),
                    root,
                    brief_rec,
                    out,
                    attention,
                    source_repo,
                )
            for entry in state["entries"]:
                ap = canon(os.path.join(root, entry["path"]))
                if not col.mirrored(ap):
                    continue
                chain = col.import_chain(ap)
                mrec = next((r for r in chain if r["edits"] == "mirrored"), chain[-1])
                code = entry["code"]
                staged = code[:1] not in (" ", "?")
                dirty = code[1:2] not in (" ", "?")
                kind = "staged" if staged and not dirty else "dirty"
                if staged and dirty:
                    kind = "staged+dirty"
                out.append(
                    f"  wrong-side edit [{kind}, {code.strip() or '??'}]: "
                    f"{posix(entry['path'])} \u2014 write rule: {_session_write_rule(mrec)}"
                )
                attention.append(
                    f"{mrec['name']}: wrong-side edit {posix(entry['path'])}"
                )
    if attention:
        out.append(
            f"SUMMARY \u2014 {len(attention)} obligation(s)/mismatch(es) need attention"
        )
    else:
        out.append("SUMMARY \u2014 nothing needs attention")
    for line in out:
        print(line)
    return 1 if attention else 0


def session_open(args):
    root = repo_root()
    if root is None:
        print("lspec session open: not a git checkout", file=sys.stderr)
        return 2
    home = session_home_path()
    ptr = session_pointer_path()
    if os.path.exists(home) or os.path.exists(ptr):
        where = home if os.path.exists(home) else ptr
        print(
            f"lspec session open: a brief already exists at {where}; "
            "use session show, note or clear"
        )
        return 2
    intent = (args.intent or "").strip()
    done = (args.done or "").strip()
    if not intent or not done:
        print("lspec session open: --intent and --done are required", file=sys.stderr)
        return 2
    main = args.main or default_main()
    col = Collection(main) if main and os.path.exists(main) else None
    now = session_repo_now(root) or {}
    imports = []
    if col is not None:
        for rec in sorted(col.imports.values(), key=lambda r: r["name"]):
            if rec["nested"]:
                continue
            imports.append(
                {
                    "repo": root,
                    "name": rec["name"],
                    "entry": posix(rec["entry"]),
                    "source": rec["source"],
                    "rev": rec["rev"],
                    "edits": rec["edits"],
                    "version": rec["version"],
                    "write": "never" if rec["edits"] == "mirrored" else "local",
                }
            )
    repos = []
    for spec in getattr(args, "repo", None) or []:
        path, _, role = spec.partition("=")
        path = os.path.abspath(path)
        role = role or "participant"
        if role not in SESSION_ROLES:
            print(f"lspec session open: role must be one of {', '.join(SESSION_ROLES)}")
            return 2
        if not os.path.isdir(path):
            print(f"lspec session open: no such repository: {path}")
            return 2
        repos.append({"path": path, "role": role, **(session_repo_now(path) or {})})
    data = {
        "format": SESSION_FORMAT,
        "session": par_session(),
        "created": now_iso(),
        "updated": now_iso(),
        "home": {
            "path": root,
            "role": "operating",
            "main": posix(os.path.relpath(col.main, root)) if col is not None else None,
            "branch": now.get("branch"),
            "head": now.get("head"),
        },
        "task": {
            "intent": intent,
            "done": done,
            "next": (args.next or "").strip(),
        },
        "repos": repos,
        "imports": imports,
        "pending": [],
        "changes": [],
    }
    write_json(home, data)
    print(f"SESSION — opened at {home} (task state, not spec)")
    print(f"  next: {_session_flat(data['task']['next']) or '(none set)'}")
    print(
        "  note: python3 lspec.py session note --next TEXT; show: python3 lspec.py session show"
    )
    return 0


def session_note(args):
    path, data, _origin, problem = session_load()
    if data is None:
        print(
            f"lspec session note: {problem or 'no brief; run session open first'}",
            file=sys.stderr,
        )
        return 2 if problem else 1
    if not session_adopted(data):
        print(
            f"lspec session note: the brief at {path} belongs to another session; "
            "this worktree may only read it (session show --adopt)",
            file=sys.stderr,
        )
        return 2
    task = data.setdefault("task", {})
    for key in ("intent", "done", "next"):
        value = getattr(args, key, None)
        if value is not None:
            task[key] = value.strip()
    if args.pending:
        pending = data.setdefault("pending", [])
        pending.append(
            {
                "id": f"p{len(pending) + 1}",
                "text": args.pending.strip(),
                "destination": (args.destination or "unspecified").strip(),
                "resolves": (args.resolves or "unspecified").strip(),
            }
        )
    if args.change:
        data.setdefault("changes", []).append(
            {
                "path": posix(args.change),
                "state": args.state or "uncommitted",
                "owner": args.owner or "importer",
            }
        )
    for spec in getattr(args, "repo", None) or []:
        repo, _, role = spec.partition("=")
        repo = os.path.abspath(repo)
        role = role or "participant"
        if role not in SESSION_ROLES:
            print(f"lspec session note: role must be one of {', '.join(SESSION_ROLES)}")
            return 2
        rows = [r for r in data.setdefault("repos", []) if r.get("path") != repo]
        rows.append({"path": repo, "role": role, **(session_repo_now(repo) or {})})
        data["repos"] = rows
    if args.refresh:
        for r in [data.get("home") or {}] + list(data.get("repos") or []):
            now = session_repo_now(r.get("path", ""))
            if now:
                r.update(now)
        home = data.get("home") or {}
        if home.get("main"):
            decls = session_import_decls(
                os.path.join(home.get("path", ""), home["main"])
            )
            for rec in data.get("imports") or []:
                cur = (decls or {}).get(rec.get("name"))
                if cur:
                    rec.update(
                        {k: cur[k] for k in ("source", "rev", "edits", "version")}
                    )
                    rec["write"] = "never" if cur["edits"] == "mirrored" else "local"
    data["updated"] = now_iso()
    write_json(path, data)
    print(f"SESSION — updated {path}")
    print(f"  next: {_session_flat(task.get('next')) or '(none set)'}")
    return 0


def session_clear(_args):
    home = session_home_path()
    ptr = session_pointer_path()
    if os.path.exists(home):
        data = _read_json_file(home)
        # An unreadable brief cannot mislead anyone; allow removing it. A
        # readable brief is cleared only by the worktree that opened it.
        if data is not None and not session_adopted(data):
            print(
                f"lspec session clear: the brief at {home} belongs to another "
                "session; clear it from its home",
                file=sys.stderr,
            )
            return 2
        for target in (data or {}).get("linked") or []:
            try:
                common = git("rev-parse", "--git-common-dir", cwd=target).strip()
            except (RuntimeError, OSError):
                continue
            linked_ptr = os.path.join(
                os.path.abspath(os.path.join(target, common)),
                "lspec",
                "session-home",
            )
            if os.path.isfile(linked_ptr) and (_read_json_file(linked_ptr) or {}).get(
                "home"
            ) == os.path.abspath(home):
                try:
                    os.unlink(linked_ptr)
                except OSError:
                    pass
        try:
            os.unlink(home)
        except OSError as exc:
            print(f"lspec session clear: {exc}", file=sys.stderr)
            return 2
        if os.path.exists(ptr):
            named = (_read_json_file(ptr) or {}).get("home")
            if named == home:
                try:
                    os.unlink(ptr)
                except OSError:
                    pass
        print(f"SESSION — cleared {home}")
        return 0
    if os.path.exists(ptr):
        named = (_read_json_file(ptr) or {}).get("home")
        if named and os.path.isfile(named):
            print(
                f"lspec session clear: the home is elsewhere ({named}); run clear there"
            )
            return 2
        try:
            os.unlink(ptr)
        except OSError as exc:
            print(f"lspec session clear: {exc}", file=sys.stderr)
            return 2
        print(f"SESSION — cleared dangling pointer {ptr}")
        return 0
    print("SESSION — no brief to clear")
    return 0


def session_link(args):
    home = session_home_path()
    if not os.path.isfile(home):
        print(
            "lspec session link: no brief here; run session open first", file=sys.stderr
        )
        return 2
    data = _read_json_file(home)
    if data is not None and not session_adopted(data):
        print(
            f"lspec session link: the brief at {home} belongs to another "
            "session; link from its home",
            file=sys.stderr,
        )
        return 2
    if not args.path:
        print("lspec session link: name the participating repository", file=sys.stderr)
        return 2
    target = os.path.abspath(args.path)
    if not os.path.isdir(target):
        print(f"lspec session link: no such directory: {target}", file=sys.stderr)
        return 2
    try:
        common = git("rev-parse", "--git-common-dir", cwd=target).strip()
    except (RuntimeError, OSError):
        print(f"lspec session link: {target} is not a git checkout", file=sys.stderr)
        return 2
    common = os.path.abspath(os.path.join(target, common))
    target_home = os.path.join(common, "lspec", "session.json")
    if os.path.abspath(target_home) == os.path.abspath(home):
        print("SESSION — that repository is the home")
        return 0
    if os.path.isfile(target_home):
        print(
            f"lspec session link: {target} already has a home brief; one home only",
            file=sys.stderr,
        )
        return 2
    write_json(
        os.path.join(common, "lspec", "session-home"),
        {"format": "lspec-session-pointer-1", "home": os.path.abspath(home)},
    )
    if data is not None:
        linked = data.setdefault("linked", [])
        if target not in linked:
            linked.append(target)
            data["updated"] = now_iso()
            write_json(home, data)
    print(f"SESSION — linked {target} to {home}")
    return 0


def cmd_session(args):
    action = args.action
    if action == "open":
        return session_open(args)
    if action == "show":
        return session_show(args)
    if action == "note":
        return session_note(args)
    if action == "clear":
        return session_clear(args)
    if action == "link":
        return session_link(args)
    if action == "sync":
        return session_sync(args)
    print(
        "lspec session: choose open, show, note, clear, link or sync", file=sys.stderr
    )
    return 2


def secret():
    path = state_path("secret")
    try:
        with open(path, encoding="ascii") as f:
            value = f.read().strip()
        if len(value) >= 32:
            return value.encode()
    except FileNotFoundError:
        pass
    os.makedirs(os.path.dirname(path), exist_ok=True)
    value = os.urandom(32).hex()
    with open(path, "w", encoding="ascii") as f:
        f.write(value + "\n")
    return value.encode()


def token(it):
    return hmac.new(
        secret(), (it["key"] + "\0" + it["evidence"]).encode(), hashlib.sha256
    ).hexdigest()[:8]


def now_iso():
    return datetime.now(timezone.utc).isoformat()


def short(sha):
    """A 12-char commit prefix, or the unborn-HEAD phrase whole."""
    return sha[:12] if sha else "the first commit"


def file_sha256(path):
    digest_ = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest_.update(chunk)
    return digest_.hexdigest()


def checker_sha256():
    """The checker's identity for the receipt: its bytes with CRLF read as LF,
    so a Windows checkout or an editor's save matches the staged blob."""
    with open(__file__, "rb") as f:
        return hashlib.sha256(f.read().replace(b"\r\n", b"\n")).hexdigest()


def index_sha256():
    """The staged candidate: paths, modes, object ids and conflict stages of
    Git's selected index (stat-cache data excluded)."""
    raw, _ = index_bytes(repo_root() or os.getcwd())
    return hashlib.sha256(raw).hexdigest()


# ---- answers


def legal_forms(kind, probe=False, item=None):
    """Printable legal answers for an item kind; a probed read takes --ref.
    A plain-link neighbor carries no review obligation, so it cannot defer."""
    forms = []
    for answer, (needs_ref, needs_reason) in ANSWERS[kind].items():
        if (
            kind == "neighbor"
            and answer == "deferred"
            and not (item or {}).get("claim")
        ):
            continue
        if kind == "read":
            needs_ref = probe
        form = "--answer " + answer
        if needs_ref:
            form += " --ref " + REF_NAMES[answer]
        if needs_reason:
            form += ' --reason "TEXT"'
        if answer in REF_OPTIONAL:
            forms.append(
                form.replace(
                    "--answer " + answer, f"--answer {answer} --ref {REF_NAMES[answer]}"
                )
            )
        forms.append(form)
    return forms


def diagnostic_spans(spec):
    """Offset ranges of explicitly named diagnostic registers in SPEC."""
    spans = []
    for eid, (start, end) in spec.elems.items():
        if re.fullmatch(r"diagnostic(?:[-_]register)?", eid, re.I):
            if re.fullmatch(r"h[1-6]", spec.tags[eid]):
                level = int(spec.tags[eid][1])
                following = re.search(
                    r"<h[1-" + str(level) + r"]\b", spec.raw[end:], re.I
                )
                end = end + following.start() if following else len(spec.raw)
            spans.append((start, end))
    for match in re.finditer(r"<h([1-6])\b[^>]*>(.*?)</h\1>", spec.raw, re.S | re.I):
        if "diagnostic register" in norm(match[2]).lower():
            following = re.search(
                r"<h[1-" + match[1] + r"]\b", spec.raw[match.end() :], re.I
            )
            end = match.end() + following.start() if following else len(spec.raw)
            spans.append((match.start(), end))
    return spans


def answer_shape(it, given, other_reasons):
    """The answer's form: a legal word for the item kind, a --ref iff it takes
    one (optional for a correction), a --reason iff it takes one, of at
    least three words and not another item's. -> (answer, ref, reason)."""
    kind = it["kind"]
    answer = (given.get("answer") or "").strip()
    ref = (given.get("ref") or "").strip()
    text = " ".join((given.get("reason") or "").split())
    forms = " | ".join(legal_forms(kind, item=it))
    allowed = dict(ANSWERS[kind])
    if kind == "neighbor" and not it.get("claim"):
        allowed.pop("deferred", None)
    if not answer:
        raise ValueError("no answer given; legal answers: " + forms)
    if answer not in allowed:
        raise ValueError(
            f"{answer!r} is not a legal answer here; legal answers: " + forms
        )
    needs_ref, needs_reason = allowed[answer]
    if kind == "read":
        needs_ref = bool(it.get("probe"))
    if needs_ref and not ref:
        raise ValueError(f"{answer} needs --ref {REF_NAMES[answer]}")
    if ref and not needs_ref and answer not in REF_OPTIONAL and kind != "read":
        raise ValueError(f"{answer} takes no --ref")
    if needs_reason and not text:
        raise ValueError(f'{answer} needs --reason "TEXT"')
    if text and not needs_reason:
        raise ValueError(f"{answer} takes no --reason")
    if needs_reason:
        if len(text.split()) < 3:
            raise ValueError("a reason of at least three words is required")
        if text.casefold() in other_reasons:
            raise ValueError(
                "this reason is already recorded for another item; "
                "each answer states its own reason"
            )
    return answer, ref, text


def changed_row(ctx, ref, what, prefix=None):
    """REF as an id'd table row added or changed in this commit -> (path, id);
    with PREFIX, a row whose id starts with it (dl-, watch-)."""
    found = find_id(ctx, ref)
    if found is None:
        raise ValueError(f"no {what} {ref!r} in the staged collection")
    p, eid = found
    if ctx.staged.specs[p].tags.get(eid) != "tr":
        raise ValueError(f"{ref} is not a table row; a {what} is a row")
    if ctx.claim_changed.get(found) not in ("added", "changed"):
        raise ValueError(
            f"{ref} is not added or changed in this commit; record the "
            f"{what} in the same commit"
        )
    if prefix == WATCH_PREFIX and not eid.startswith(WATCH_PREFIX):
        raise ValueError(
            f"{ref} is not a watch entry: a watch entry is a row whose id "
            f"starts with {WATCH_PREFIX}"
        )
    if prefix == "dl-" and not eid.startswith("dl-"):
        raise ValueError(f"{ref} is not a decision row (dl- id)")
    return found


def existing_decision_row(ctx, ref):
    """REF as a decision row present in the staged collection -> its id."""
    found = find_id(ctx, ref)
    if found is None:
        raise ValueError(f"no decision row {ref!r} in the staged collection")
    p, rid = found
    if ctx.staged.specs[p].tags.get(rid) != "tr" or not rid.startswith("dl-"):
        raise ValueError(
            f"{ref} is not a decision row (dl- id); a correction names the "
            "decision it restores"
        )
    return rid


def answer_sealed(ctx, name, answer, ref, text):
    """A sealed change: a decision row changed here, or a correction naming
    the row it restores, else held for a later session's confirmation."""
    if answer == "correction":
        if not ref:
            return (
                [answer, text],
                f"Reconciled: correction {name} (awaiting confirmation) \u2014 {text}",
            )
        rid = existing_decision_row(ctx, ref)
        return [
            answer,
            rid,
            text,
        ], f"Reconciled: correction {name} per {rid} \u2014 {text}"
    _, rid = changed_row(ctx, ref, "decision row", "dl-")
    return [answer, rid], f"Reconciled: decision {name} by {rid}"


def answer_removed(ctx, name, answer, ref, text):
    if answer == "retired":
        return ["retired", text], f"Reconciled: {name} retired \u2014 {text}"
    _, rid = changed_row(ctx, ref, "decision row", "dl-")
    return [answer, rid], f"Reconciled: {name} replaced by {rid}"


def answer_asked(ctx, kind, answer, ref):
    """watched / decided: none, or a row of the right kind changed here."""
    if answer == "none":
        return ["none"], (
            "Reconciled: nothing watched"
            if kind == "watched"
            else "Reconciled: nothing decided"
        )
    if kind == "watched":
        p, wid = changed_row(ctx, ref, "watch entry", WATCH_PREFIX)
        return [answer, addr(p, wid)], f"Reconciled: watched at {addr(p, wid)}"
    p, rid = changed_row(ctx, ref, "decision row", "dl-")
    return [answer, addr(p, rid)], f"Reconciled: decided at {addr(p, rid)}"


def answer_described(it, ctx, answer, ref, text):
    """Bind a described answer to the passage and to the artifact change it
    claims. The semantic decision about what is a requirement remains the
    agent's and is recorded with its reason; a pointer is mechanically checked:
    an existing passage, now shorter, linking an existing non-spec file."""
    p, eid = it["path"], it["eid"]
    name = addr(p, eid)
    if ref not in (eid, name):
        raise ValueError(
            f"{ref or 'this answer'} does not name the passage under review: {name}"
        )
    staged = ctx.staged.specs.get(p)
    if staged is None or eid not in staged.elems:
        raise ValueError(
            f"{name} is not in the staged spec: a cut passage needs no answer, rerun reconcile"
        )
    if answer == "pointed":
        previous = ctx.head_specs.get(p)
        if previous is None or eid not in previous.elems:
            raise ValueError(
                f"pointed is for a passage that existed at HEAD and was cut down to a "
                f"pointer; {name} is new, so it cannot be shown shorter than the copy it "
                "replaced. Cut a new copy; a new passage that only links its artifact "
                "is retained --reason, saying so"
            )
        pointers = []
        for link in staged.links_in(eid):
            target, _ = resolve(p, link["href"])
            if (
                target
                and target.startswith(ctx.root + os.sep)
                and target not in ctx.staged.specs
                and ctx.staged._exists(target)
            ):
                pointers.append(target)
        if not pointers:
            raise ValueError(
                f"pointed requires {name} to link the existing non-spec artifact that owns the value or mechanism"
            )
        before = len((previous.text(eid) or "").split())
        after = len((staged.text(eid) or "").split())
        if after >= before:
            raise ValueError(
                f"pointed requires {name} to be shorter than at HEAD ({after} words, was {before}); "
                "a pointer plus the copied description is still a copy"
            )
        return [
            answer,
            name,
        ], f"Reconciled: copied description {name} replaced by an artifact pointer"
    return [
        answer,
        name,
        text,
    ], f"Reconciled: spec-owned passage {name} retained — {text}"


def answer_cause(ctx, answer, ref, text):
    """A fix's cause: established or unverified at a watch entry changed
    here, or a recurrence at a diagnostic-register row changed here."""
    if answer == "recurrence":
        p, rid = changed_row(ctx, ref, "diagnostic-register row")
        off = ctx.staged.specs[p].elems[rid][0]
        if not any(a <= off < b for a, b in diagnostic_spans(ctx.staged.specs[p])):
            raise ValueError(
                f"{ref} is not inside a diagnostic register (an element with id "
                "diagnostic, or a heading titled Diagnostic register)"
            )
        return [
            answer,
            addr(p, rid),
        ], f"Reconciled: recurrence recorded at {addr(p, rid)}"
    p, wid = changed_row(ctx, ref, "watch entry", WATCH_PREFIX)
    where = addr(p, wid)
    if answer == "established":
        return [
            answer,
            where,
            text,
        ], f"Reconciled: cause established, watched at {where} \u2014 {text}"
    return [answer, where], f"Reconciled: cause unverified, watched at {where}"


def validate(it, given, ctx, other_reasons):
    """GIVEN is {"answer", "ref", "reason"}. -> (answer list, trailer or None)
    for a legal answer; raise ValueError naming what is wrong. Parallel-work
    items, and items carrying merge assessments, go through par_validate."""
    return par_validate(it, given, ctx, other_reasons, validate_core)


def validate_core(it, given, ctx, other_reasons):
    kind = it["kind"]
    answer, ref, text = answer_shape(it, given, other_reasons)
    name = it["key"].split(":", 1)[1]
    if kind == "neighbor" and it.get("claim"):
        if answer == "deferred":
            problem = par_neighbor_defer_problem(it, ctx)
            if problem:
                raise ValueError(problem)
            return (
                [answer, text],
                f"Reconciled: neighbor {it['claim']} deferred \u2014 {text}",
            )
        return [answer], f"Reconciled: reviewed {it['claim']}"
    if kind == "read":
        if it.get("probe") and ref != it["expect"]:
            raise ValueError(
                f"#{ref or '?'} does not directly follow #{it['probe']}; the probe "
                "has moved — run --next and read the file"
            )
        return [answer], None
    if kind == "neighbor":
        return [answer], None
    if kind in WAIVABLE:
        return [answer, text], f"Reconciled: waived {kind} {name} ({answer}) — {text}"
    if kind in ("watched", "decided"):
        return answer_asked(ctx, kind, answer, ref)
    if kind == "described":
        return answer_described(it, ctx, answer, ref, text)
    if kind == "inherit":
        state = it["state"]
        if answer == "reopen" and not it.get("reopenable"):
            raise ValueError(
                "reopen is for an item that settles a question — a decision row, a fence "
                "item or the directive; keep, modify or delete this one"
            )
        if answer == "keep" and state != "unchanged":
            raise ValueError("keep is for an item left as copied; this one is " + state)
        if answer == "modify" and state not in ("changed", "edited or removed"):
            raise ValueError(
                "modify is for an item whose text changed; this one is " + state
            )
        if answer in ("reopen", "delete") and state not in (
            "absent",
            "edited or removed",
        ):
            raise ValueError(
                f"{answer} is for an item removed from the file; this one is {state}"
            )
        if answer == "reopen":
            p, rid = changed_row(ctx, ref, "open item")
            if not rid.startswith("open-"):
                raise ValueError(f"{ref} is not an open item (a row id'd open-…)")
            return [
                answer,
                addr(p, rid),
            ], f"Reconciled: inherited {name} reopened at {addr(p, rid)}"
        if answer == "keep":
            return [answer], f"Reconciled: inherited {name} kept"
        return (
            [answer, text],
            f"Reconciled: inherited {name} {'modified' if answer == 'modify' else 'deleted'} \u2014 {text}",
        )
    if kind == "import":
        if answer != it["expect"]:
            raise ValueError(
                f"this item takes {it['expect']}: "
                + (
                    "the row is new"
                    if it["expect"] == "adopted"
                    else "the import's recorded revision or settings changed"
                )
            )
        if answer == "adopted":
            return [answer, text], f"Reconciled: adopted {it['unit']} \u2014 {text}"
        return [answer], f"Reconciled: updated {it['unit']} to {it['rev'][:12]}"
    if kind == "confirm":
        return [answer, text], f"Reconciled: confirmed {it['claim']} \u2014 {text}"
    if kind == "reseed":
        return [answer, text], f"Reconciled: reseed {it['claim']} \u2014 {text}"
    if kind == "derived":
        where = it.get("status_addr", "bootloader")
        if answer == "rederived":
            if not it.get("status_changed"):
                raise ValueError(
                    "rederived is for a status line changed in this commit; an "
                    "unchanged line takes rechecked with why it still holds, "
                    "unaffected when no exactly cited source moved, or deferred"
                )
            return [answer], "Reconciled: bootloader rederived"
        if answer == "rechecked":
            if it.get("status_changed") or not it.get("cited"):
                raise ValueError(
                    "rechecked is for an unchanged status line with an exactly "
                    "cited source that moved: re-read it and record why the "
                    "existing wording still holds"
                )
            return [answer, text], f"Reconciled: bootloader rechecked {where} — {text}"
        if answer == "deferred":
            p, rid = changed_row(ctx, ref, "watch or open item")
            if not (rid.startswith(WATCH_PREFIX) or rid.startswith("open-")):
                raise ValueError("deferred needs a watch- or open- row")
            spec = ctx.staged.specs[p]
            raw = spec.raw[slice(*spec.elems[rid])]
            if where not in (spec.text(rid) or "") and where not in raw:
                raise ValueError(
                    f"{ref} does not name or link the affected status line {where}"
                )
            return [
                answer,
                addr(p, rid),
                text,
            ], f"Reconciled: bootloader deferred {where} to {addr(p, rid)} — {text}"
        if answer == "consistent":
            if not it.get("status_changed") or it.get("cited"):
                raise ValueError(
                    "consistent is for a changed status line whose linked sources did not "
                    "change: re-derive the line and answer rederived, or unaffected with why"
                )
            return [answer, text], f"Reconciled: bootloader consistent \u2014 {text}"
        if it.get("status_changed"):
            raise ValueError(
                "the status line itself changed in this commit: unaffected is refused; "
                "check each clause against its source and answer consistent or rederived"
            )
        if it.get("cited"):
            raise ValueError(
                "the status line links " + ", ".join(it["cited"]) + ", which this "
                "commit changed: unaffected is refused; answer rechecked with why "
                "the existing line still holds, change and rederive it, or defer it"
            )
        return [answer, text], f"Reconciled: bootloader unaffected \u2014 {text}"
    if kind == "sealed":
        return answer_sealed(ctx, name, answer, ref, text)
    if kind == "removed":
        return answer_removed(ctx, name, answer, ref, text)
    return answer_cause(ctx, answer, ref, text)


def tick_given(tick):
    """Recorded answer as GIVEN; older list-form records read as answer only."""
    if isinstance(tick.get("given"), dict):
        return tick["given"]
    return {"answer": (tick.get("answer") or [""])[0]}


def tick_reason(tick):
    return " ".join((tick_given(tick).get("reason") or "").split()).casefold()


def mark_answered(it, answer, trailer):
    """Commit the result of validate(), including any assessment trailers it set."""
    it.update(status="answered", answer=answer, trailer=trailer)
    it.pop("stale", None)
    if it["kind"] == "read":
        it.pop("probe", None)


def apply_reviews(ctx, items):
    """An answered dependent also discharges its review. Always annotate the
    original notes so a tick cannot append the same annotation twice."""
    reviewed = {
        it["claim"]
        for it in items
        if it.get("claim")
        and it["status"] == "answered"
        and it.get("answer")
        and it["answer"][0] == "holds"
    }
    ctx.notes = [
        (
            n + " — reviewed by this commit (holds)"
            if n.startswith("this commit creates a review obligation ")
            and n.split()[6] in reviewed
            else n
        )
        for n in ctx.checklist_notes
    ]
    return [it for it in items if it.get("dependent") not in reviewed]


def evaluate(col, subject=None, today=None, ctx=None):
    """Compute the checklist and apply recorded ticks. -> (ctx, items, state).
    Each item gains 'status' (open/answered), 'answer' and 'trailer'.
    CTX, a context this call already gathered for the same candidate and
    subject, is reused. A tick updates the validated item in this checklist."""
    state = read_state("reconcile.json") or {}
    request = read_state("request.json")
    if subject is not None:
        state["subject"] = subject
    if (
        ctx is None
        or ctx.subject != (state.get("subject") or "")
        or ctx.request != request
    ):
        ctx = gather(col, state.get("subject"), request)
        ctx.gathered_notes = list(ctx.notes)
    else:
        ctx.notes = list(ctx.gathered_notes)  # item builders append; start clean
    ctx.body = state.get("body") or ""
    # An explicit assessment selects an inherited question for this HEAD.
    ctx.assess = state.get("assess") if state.get("assess_head") == head_sha() else None
    landing = state.get("landing") or {}
    ctx.landing = landing if landing.get("head") == head_sha() else None
    ctx.landing_trailers = []
    ctx.deferred_edges = set()
    ctx.repair_leases = {}
    ctx.claim_view = None
    ctx.probes = state.get("probes") or {}
    ctx.ticks = state.get("ticks", {})
    today = today or datetime.now().date()
    items = mechanical_items(ctx, today) + judgment_items(ctx)
    items = [it for it in items if it.get("parallel_edge") not in ctx.deferred_edges]
    ctx.checklist_notes = ctx.notes
    ticks = state.get("ticks", {})
    for it in items:
        it["status"], it["answer"], it["trailer"] = "open", None, None
    reasons = {}
    for it in items:
        tick = ticks.get(it["key"])
        if it["mech"] or not tick or tick.get("evidence") != it["evidence"]:
            continue
        others = {r for k, r in reasons.items() if k != it["key"]}
        if it["kind"] == "read":
            it.pop("probe", None)  # answered once in this request: the tick holds
        try:
            answer, trailer = validate(it, tick_given(tick), ctx, others)
        except ValueError as e:
            it["stale"] = str(e)
            continue
        mark_answered(it, answer, trailer)
        if tick_reason(tick):
            reasons[it["key"]] = tick_reason(tick)
    return ctx, apply_reviews(ctx, items), state


def issue_or_clear(col, ctx, items, state):
    """Write the receipt when nothing is open; otherwise remove any receipt."""
    open_ = [it for it in items if it["status"] == "open"]
    if open_ or not ctx.subject:
        remove_state("receipt.json")
        return None
    answered = [it for it in items if not it["mech"]]
    answers = sorted(f"{it['key']}={' '.join(it['answer'])}" for it in answered)
    check = digest(*answers)[:10]
    par = par_receipt_trailers(items, ctx)
    trailers = [f"Reconciled: checklist {check} ({len(answered)} answered)"] + par[:1]
    request = ctx.request or {}
    if request.get("adopt_reason") and request.get("adopted_head") == head_sha():
        trailers.append(
            f"Reconciled: adopted request {short(request.get('start'))} — "
            f"{request['adopt_reason']}"
        )
    trailers += [it["trailer"] for it in answered if it["trailer"]]
    trailers += par[1:]
    trailers.append(
        "Reconciled: answers-v1 " + json.dumps(answers, separators=(",", ":"))
    )
    receipt = {
        "format": 3,
        "main": repo_rel(col.main),
        "head": head_sha(),
        "index_sha256": index_sha256(),
        "checker_sha256": checker_sha256(),
        "subject": ctx.subject,
        "body": state.get("body") or "",
        "trailers": trailers,
        "issued_at": now_iso(),
        "request_opened_at": (ctx.request or {}).get("opened_at"),
    }
    if getattr(ctx, "repair_leases", None):
        receipt["repair_leases"] = list(ctx.repair_leases.values())
    write_state("receipt.json", receipt)
    return receipt


def receipt_problem():
    """None when the receipt matches this candidate; otherwise why not."""
    receipt = read_state("receipt.json")
    if receipt is None:
        return "no reconcile receipt for this candidate"
    fields = {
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
    }
    if "repair_leases" in receipt:
        fields.add("repair_leases")
    if set(receipt) != fields or receipt["format"] != 3:
        return "malformed reconcile receipt"
    request = read_state("request.json") or {}
    if receipt["request_opened_at"] != request.get("opened_at"):
        return (
            "the receipt belongs to a request that is no longer open — another session "
            "earned it; rerun reconcile and answer as this session"
        )
    try:
        if receipt["head"] != head_sha():
            return (
                "no reconcile receipt for this candidate (the last one predates HEAD)"
            )
        if receipt["index_sha256"] != index_sha256():
            return "the staged state changed since reconcile"
    except (RuntimeError, OSError) as e:
        return f"cannot compare the candidate: {e}"
    try:
        parents, tree = par_staged_basis()
    except ParallelError as e:
        return f"cannot establish candidate parents and tree: {e}"
    candidate = [
        line
        for line in receipt["trailers"]
        if line.startswith("Reconciled: candidate ")
    ]
    if candidate != [f"Reconciled: candidate {','.join(parents) or '-'} {tree}"]:
        return "the ordered parents or tree changed since reconcile"
    if receipt.get("repair_leases"):
        view = par_board_view(None, pending=[])
        for lease in receipt["repair_leases"]:
            generation = par_lease_generation(lease["question"], view)
            if generation is None or generation != lease["generation"]:
                return "repair ownership changed since reconcile; refresh the claim and reconcile again"
    if receipt["checker_sha256"] != checker_sha256():
        return "the checker being committed differs from the one that ran reconcile"
    return None


def compose_message(receipt, provided=""):
    lines = [l for l in provided.splitlines() if not l.startswith("#")]
    extra = [
        l for l in lines[1:] if TRAILER_RE.match(l) and not l.startswith("Reconciled:")
    ]
    msg = receipt["subject"] + "\n"
    if receipt["body"].strip():
        msg += "\n" + receipt["body"].strip() + "\n"
    return msg + "\n" + "\n".join(extra + receipt["trailers"]) + "\n"


def message_problem(receipt, text):
    lines = [l.rstrip() for l in text.splitlines() if not l.startswith("#")]
    subject = next((l.strip() for l in lines if l.strip()), "")
    if subject != receipt["subject"]:
        return f"the message subject {subject!r} is not the reconciled subject"
    if [l for l in lines if l.startswith("Reconciled:")] != receipt["trailers"]:
        return "the Reconciled: trailers do not match the receipt"
    return None


def working_changes(root):
    """Repo-wide porcelain inventory: (category, destination, original or None)."""
    snap = _status_snapshot(root)
    if snap is not None:
        return _status_changes(snap["raw"])
    out = _status_run(
        ("--porcelain=v1", "--untracked-files=all", "-z"), cwd=root
    )
    return _status_changes(_parse_status_z(out))


def unfinished_notice():
    if stamp()[1]:
        print("Uncommitted changes remain; this check does not complete the session.")


def report_structure(col, markers=True):
    """Shared structural report; no commit gates or bookkeeping writes. The
    verdict leads; notes follow it, so a note never reads as a failure."""
    fails = check_structure(col, markers=markers)
    rc = 0
    if fails:
        print(f"{status('FAIL')} — {len(fails)} issue(s):")
        for f in fails:
            print("  " + f)
        rc = 1
    else:
        s = col.specs[col.main]
        derive(s)
        counts = (
            ", ".join(f"{n} {g[0]}" for g, n in s.count_groups) or "no counts declared"
        )
        print(
            f"{status('PASS')} — {len(col.specs)} file(s); {rel(col.main)}: {counts}; "
            f"all structural checks green"
        )
    for d in col.disconnected:
        print(
            f"  {status('note')}: {rel(d)} is not linked from the collection (disconnected)"
        )
    for f in getattr(col, "fyi", []):
        print(f"  {status('FYI')}: {f} — inside a mirrored import: upstream's to fix")
    for n in structure_notes(col):
        print(f"  {status('note')}: {n}")
    # A supporting spec without counts is the normal case (detail split off);
    # main holds the enumerations a dropped item would silently shrink.
    if col.main in col.specs and not col.specs[col.main].count_decls:
        print(
            f"  {status('note')}: {rel(col.main)} declares no count checksums (data-count)"
        )
    return rc


# ================================================================= verbs


def cmd_check(args):
    """The validator for CI and ad hoc use: structure (working tree, or the
    index with --staged), neighborhoods, and --clean. Commit gating lives in
    reconcile; the hooks only match its receipt."""
    if getattr(args, "finish_receipt", False) or getattr(args, "commit_msg", None):
        print(
            "lspec check: --finish-receipt and --commit-msg are retired; this hook comes "
            "from an older lspec. Install the current hooks (README, upgrading an "
            "instance) and gate commits with reconcile.",
            file=sys.stderr,
        )
        return 1
    if getattr(args, "clean", False):
        if getattr(args, "staged", False):
            print(
                "lspec check: --clean stands alone — it reports the working tree and "
                "index; it is not a staged-tree check",
                file=sys.stderr,
            )
            return 2
        return cmd_clean()
    staged = bool(getattr(args, "staged", False))
    col = load(args, basis="staged" if staged else "worktree")
    line, dirty = stamp(staged=staged)
    print(line)
    rc = report_structure(col, markers=not getattr(args, "template", False))
    for p, s in col.specs.items():
        if s.retired_changes:
            print(f"  {status('note')}: {rel(p)}: data-changes is retired and ignored")
    if args.neighborhood:
        print()
        neighborhood(
            col, *col.parse_target(args.neighborhood), semantic=False, staged=staged
        )
    if args.diff:
        if not require_commit(args.diff):
            print(
                f"lspec check: cannot resolve --diff base {args.diff!r} to a commit",
                file=sys.stderr,
            )
            return 2
        changed = changed_targets(col, args.diff)
        print(
            f"\n{title('neighborhoods')} of {len(changed)} element(s) changed since {args.diff}:"
        )
        for p, frag in changed:
            print(load_hint(col, p).strip() or "")
            neighborhood(col, p, frag, semantic=False, staged=staged)
    if args.neighborhood or args.diff:
        print_semantic()
    return rc


def changed_targets(col, base):
    out = []
    for p, s in col.specs.items():
        for i, (st, _) in classify(s, file_at(base, p)).items():
            if st in ("changed", "moved", "added") and i in s.elems:
                out.append((p, i))
    return out


def cmd_show(args):
    col = load(args)
    print(stamp()[0])
    if args.graph:
        print_graph(col)
        return 0
    if not args.target:
        print("lspec show: a target is required unless --graph", file=sys.stderr)
        return 2
    try:
        p, frag = col.parse_target(args.target)
    except ValueError as e:
        print(f"lspec show: {e}", file=sys.stderr)
        return 2
    if not frag:
        deliver(p, col.specs[p].raw)
        return 0
    s = col.specs[p]
    print(s.text(frag) if args.text else s.element(frag))
    return 0


def print_graph(col):
    print("collection:")
    for p in col.specs:
        par = col.parents.get(p)
        tail = f"  <- {rel(par[0])} ({par[1]})" if par and par[0] else "  (main)"
        s = col.specs[p]
        print(f"  {rel(p)}{tail}  [{len(s.elems)} ids, {len(s.links)} links]")
    deps = list(col.depends_on_edges())
    print(f"  depends-on edges: {len(deps)}")
    for fp, l, tp, fr in deps:
        print(f"    {addr(fp, l['src'])} -> {addr(tp, fr)}")


def neighborhood(col, p, frag, semantic=True, staged=False):
    s = col.specs[p]
    print(title(f"== {addr(p, frag)}"))
    inbound = col.inbound(p, frag)
    outbound = s.links_in(frag) if frag else s.links
    print(title("MECHANICAL"))
    print(f"  {status('PASS')} target exists")
    bad = []
    for l in outbound:
        tgt, fr = resolve(p, l["href"])
        if tgt is None and fr is None:
            continue
        t = tgt or p
        if t not in col.specs or (fr and fr not in col.specs[t].elems):
            bad.append(l["href"])
    print(
        f"  {status('PASS' if not bad else 'FAIL')} outgoing references resolve"
        + (f": {', '.join(bad)}" if bad else "")
    )
    dup = s.ids.count(frag) if frag else 0
    print(f"  {status('PASS' if dup <= 1 else 'FAIL')} id unique in file")
    facts = derive(s)
    covered = frag and (
        any(
            re.fullmatch(re.escape(pt.partition("=")[0]) + r"\d+", frag)
            for d, _, _ in s.count_decls
            for pt in d.split()
            if "=" in pt
        )
        or any(st == s.elems.get(frag, (None,))[0] for _, st, _ in s.count_decls)
    )
    if covered:
        fails = []
        count_checksums(s, derive(s), fails, rel(p))
        print(
            f"  {status('PASS' if not fails else 'FAIL')} applicable count checks"
            + ("".join("\n      " + f for f in fails))
        )
    # counterparts: outbound targets that link back
    counter = []
    for l in outbound:
        tgt, fr = resolve(p, l["href"])
        t = tgt or p
        if fr and t in col.specs and fr in col.specs[t].elems:
            back = [
                x
                for x in col.specs[t].links_in(fr)
                if resolve(t, x["href"]) in ((None, frag), (p, frag))
                or (
                    resolve(t, x["href"])[0] in (None, p)
                    and resolve(t, x["href"])[1] == frag
                )
            ]
            if back:
                counter.append(addr(t, fr))
    print()
    print(title("EDGES"))
    outs = [
        addr(resolve(p, l["href"])[0] or p, resolve(p, l["href"])[1])
        for l in outbound
        if resolve(p, l["href"]) != (None, None)
    ]
    deps = col.dependents(p, frag)
    edge_list(
        "inbound",
        [
            f"{addr(fp, l['src'])}{' [depends-on]' if l['rel']=='depends-on' else ''}"
            f"{load_hint(col, fp)}"
            for fp, l in inbound
        ],
    )
    edge_list("outbound", outs)
    edge_list("counterparts", counter)
    edge_list("dependents", [addr(fp, l["src"]) + load_hint(col, fp) for fp, l in deps])
    # Owed reviews against this surface's basis: a staged report reads the
    # index (the candidate commit), never working-tree dirt; a working-tree
    # report flags uncommitted target changes, which clear nothing.
    if staged:
        owed = [
            r
            for r in owed_reviews(col, basis="staged")
            if r["target"][0] == p and (not frag or r["target"][1] == frag)
        ]
    else:
        _, dirty_paths = uncommitted([rel(x) for x in col.specs])
        owed = [
            r
            for r in owed_reviews(col, dirty_paths)
            if r["target"][0] == p and (not frag or r["target"][1] == frag)
        ]
    print()
    print_owed(owed, col=col)
    if semantic:
        print()
        print_semantic()


def edge_list(label, entries):
    """One edge class of a neighborhood: the count on the label line, then one
    address per line, so a long list never wraps into a single block."""
    print(f"  {label} ({len(entries)}):" + ("" if entries else " none"))
    for e in entries:
        print(f"    {e}")


def print_semantic():
    print(f"{title('SEMANTIC')} (by hand):")
    for q in (
        "do referrers still hold?",
        "does cited evidence still support the claim?",
        "is the status still right?",
        "do restatements agree?",
    ):
        print(f"  {q}")


def cmd_neighbors(args):
    col = load(args)
    try:
        p, frag = col.parse_target(args.target)
    except ValueError as e:
        print(f"lspec neighbors: {e}", file=sys.stderr)
        return 2
    if not frag and not args.whole_file:
        print(
            "lspec neighbors: use FILE#id, or add --whole-file for file-wide output",
            file=sys.stderr,
        )
        return 2
    print(stamp()[0])
    neighborhood(col, p, frag)
    return 0


def cmd_impact(args):
    col = load(args)
    if repo_root() is None:
        print("lspec impact: not a git checkout", file=sys.stderr)
        return 2
    base = args.base
    if not require_commit(base):
        print(
            f"lspec impact: cannot resolve base {base!r} to a commit. "
            "Supply an available commit/ref (for example HEAD), or fetch missing history.",
            file=sys.stderr,
        )
        return 2
    line, dpaths = uncommitted([rel(x) for x in col.specs])
    print(line)
    any_change = False
    for p, s in col.specs.items():
        cls = classify(s, file_at(base, p))
        for i, (st, d) in sorted(cls.items()):
            if st == "unchanged":
                continue
            any_change = True
            tag = {
                "changed": "CHANGED",
                "moved": "MOVED  ",
                "added": "ADDED  ",
                "removed": "REMOVED",
            }[st]
            print()
            print(
                f"{title(tag)} {addr(p, i)}"
                + (f"  (was #{d})" if st == "moved" else "")
            )
            if st == "changed":
                print(f"    {shorten(d[0])}\n    → {shorten(d[1])}")
            reviews = [
                f"    REVIEW {addr(fp, l['src'])}  depends-on {addr(p, i)}"
                f"  [{'address-only' if st == 'moved' else 'content'}]{load_hint(col, fp, p)}"
                for fp, l in (col.dependents(p, i) if st != "removed" else [])
            ]
            if st in ("removed", "moved"):
                # dependents still pointing at the old id
                reviews += [
                    f"    REVIEW {addr(fp, l['src'])}  depends-on {addr(p, fr)}"
                    f"  [target {'removed' if st == 'removed' else 'renamed'}]"
                    for fp, l, tp, fr in col.depends_on_edges()
                    if tp == p and fr == (i if st == "removed" else d)
                ]
            if reviews:
                print()
            for line in reviews:
                print(line)
    # moved sources since base
    moved = set()
    for p, s in col.specs.items():
        b = file_at(base, p)
        if not b:
            continue
        for l in s.links:
            if not is_dep(l):
                continue
            prior = [
                x["src"]
                for x in b.links
                if x["href"] == l["href"] and is_dep(x) and x["src"]
            ]
            if prior and l["src"] not in prior:
                any_change = True
                moved.add((p, l["src"]))
                print()
                print(
                    f"{title('SOURCE-MOVED')} {addr(p, l['src'])}  (was #{prior[0]})  depends-on {l['href']}"
                )
    if not any_change:
        print(f"no element changed since {base}")
    print()
    owed = [
        r
        for r in owed_reviews(col, dpaths)
        if not (r["kind"] == "source-moved" and r["dependent"] in moved)
    ]
    print_owed(owed, prefix="OUTSTANDING (against review baselines)", col=col)
    return 0


def fan_in_changes(base, worker):
    """Changed claims between two MergeScanner snapshots. Includes whole-file
    pseudo-claims so a status view's whole-file source can flag the view; the
    display keeps id'd claims separate."""
    changes = []
    for ref in sorted(set(base["claims"]) | set(worker["claims"])):
        before = base["claims"].get(ref)
        after = worker["claims"].get(ref)
        if before is not None and after is not None:
            if before["signature"] == after["signature"]:
                continue
            kind = "changed"
        elif before is None:
            kind = "added"
        else:
            kind = "removed"
        changes.append(
            dict(
                ref=ref,
                kind=kind,
                id_claim="#" in ref,
                old=(before or {}).get("text"),
                new=(after or {}).get("text"),
            )
        )
    return changes


def fan_in_text(text):
    return shorten(text, 220) if text else "(absent)"


def cmd_fan_in(args):
    """Read-only union of worker changes, dependents and status views."""
    col = load(args)
    if repo_root() is None:
        print("lspec fan-in: not a git checkout", file=sys.stderr)
        return 2
    try:
        scanner = MergeScanner(col.main)
    except ParallelError as e:
        print(f"lspec fan-in: {e}", file=sys.stderr)
        return 2

    refs = [args.base, *args.workers]
    batch = _batch_resolve_objects(
        [ref + "^{commit}" for ref in refs], cwd=str(scanner.repo)
    )

    def resolve(ref):
        expr = ref + "^{commit}"
        if batch is not None:
            return batch.get(expr)
        try:
            return scanner.git("rev-parse", "--verify", "--quiet", expr)
        except (ParallelError, RuntimeError):
            return None

    base_sha = resolve(args.base)
    if not base_sha:
        print(
            f"lspec fan-in: cannot resolve base {args.base!r} to a commit; "
            "supply an available base commit/ref or fetch missing history.",
            file=sys.stderr,
        )
        return 2
    workers = []
    for ref in args.workers:
        sha = resolve(ref)
        if not sha:
            print(
                f"lspec fan-in: cannot resolve worker {ref!r} to a commit; "
                "supply an available worker branch/ref or fetch missing history.",
                file=sys.stderr,
            )
            return 2
        workers.append((ref, sha))
    try:
        base = scanner.snapshot(base_sha)
        snapshots = [(ref, sha, scanner.snapshot(sha)) for ref, sha in workers]
    except ParallelError as e:
        print(f"lspec fan-in: {e}", file=sys.stderr)
        return 2

    line, _ = stamp()
    print(line)
    print(
        f"{title('FAN-IN')} read-only; base {base_sha[:12]}; " f"workers {len(workers)}"
    )
    for ref, sha in workers:
        print(f"  {ref} {sha[:12]}")

    per_worker, changed_all = [], {}
    for ref, _sha, snap in snapshots:
        changes = fan_in_changes(base, snap)
        per_worker.append((ref, changes))
        for change in changes:
            changed_all.setdefault(change["ref"], set()).add(ref)
    changed_claims = {ref: refs for ref, refs in changed_all.items() if "#" in ref}

    for ref, changes in per_worker:
        print()
        print(title(f"WORKER {ref}"))
        shown = [c for c in changes if c["id_claim"]]
        if not shown:
            print("  no changed id'd claims")
            continue
        for change in shown:
            print(f"  {change['ref']}  [{change['kind']}]")
            print(f"    OLD  {fan_in_text(change['old'])}")
            print(f"    NEW  {fan_in_text(change['new'])}")

    edges = set()
    for _ref, _sha, snap in [("base", base_sha, base), *snapshots]:
        edges.update(
            (src, dst) for src, dst, kind in snap["edges"] if kind == "depends-on"
        )
    dependents = sorted((src, dst) for src, dst in edges if dst in changed_all)
    print()
    print(title("AFFECTED DEPENDS-ON DEPENDENTS (union)"))
    if not dependents:
        print("  none")
    for src, dst in dependents:
        print(f"  {src}  depends-on  {dst}")
        print(f"    target changed in: {', '.join(sorted(changed_all[dst]))}")
        if src in changed_all:
            print(f"    dependent changed in: {', '.join(sorted(changed_all[src]))}")

    views = {}
    for _ref, _sha, snap in [("base", base_sha, base), *snapshots]:
        for view, sources in snap["views"].items():
            views.setdefault(view, set()).update(sources)
    affected = []
    for view in sorted(views):
        sources = sorted(views[view] & set(changed_all))
        if sources or view in changed_all:
            affected.append((view, sources))
    print()
    print(title("AFFECTED DERIVED / STATUS VIEWS (union)"))
    if not affected:
        print("  none")
    for view, sources in affected:
        print(f"  {view}")
        if sources:
            print(
                "    changed sources: "
                + ", ".join(
                    f"{src} [{', '.join(sorted(changed_all[src]))}]" for src in sources
                )
            )
        if view in changed_all:
            print(f"    view changed in: {', '.join(sorted(changed_all[view]))}")
        else:
            print("    view text unchanged")

    print()
    print(
        f"{title('WORKLIST')} {len(changed_claims)} changed claim(s), "
        f"{len(dependents)} dependent(s), {len(affected)} status view(s). "
        "Read-only: no edits or merges; judge each entry."
    )
    return 0


def print_checklist(col, ctx, items, receipt):
    mech = [it for it in items if it["mech"]]
    judged = [it for it in items if not it["mech"]]
    open_j = [it for it in judged if it["status"] == "open"]
    print()
    print(
        f"{title('CHECKLIST')} — {ctx.subject}"
        if ctx.subject
        else f"{title('CHECKLIST')} — no subject yet"
    )
    print(
        f"  {len(judged) - len(open_j)} answered, {len(open_j)} to answer, {len(mech)} to fix"
    )
    if mech:
        print()
    for it in mech:
        print(
            f"  {status('OPEN')} {paint('[' + it['kind'] + ']', 'grey')} "
            f"{paint(it['title'], 'bold')}"
        )
        if it["detail"]:
            print(paint(f"    {it['detail']}", "grey"))
    if open_j:
        kinds = {}
        for it in open_j:
            kinds[it["kind"]] = kinds.get(it["kind"], 0) + 1
        print()
        print(
            "  judgment items open: " + ", ".join(f"{k} {n}" for k, n in kinds.items())
        )
        print(
            "    one at a time, never scripted; start with the first, and each --tick then shows the next:"
        )
        print("    " + cmd(command(col, "reconcile", "--next")))
    stale = [it for it in judged if it.get("stale")]
    if stale:
        print()
    for it in stale:
        print(
            f"  {status('REOPENED')} {paint('[' + it['kind'] + ']', 'grey')} "
            f"{paint(it['title'], 'bold')}: {it['stale']}"
        )
    if ctx.notes:
        print()
    for n in ctx.notes:
        print(f"  {status('note')}: {n}")
    if receipt:
        commit_command = "git commit --no-edit"
        if (
            getattr(ctx, "assess", None) or getattr(ctx, "landing", None)
        ) and candidate_is_empty(ctx.root):
            commit_command = "git commit --allow-empty --no-edit"
        print()
        print(
            f"{status('RECEIPT')} — issued for this staged state, subject and answers. Commit with "
            f"`{commit_command}`: the hooks write the subject and Reconciled: trailers. "
            "If the user's OK is needed, pause and ask first; any change means rerunning reconcile."
        )
    elif mech:
        print()
        print(
            "Fix the mechanical items in the files, restage, and rerun "
            + cmd(command(col, "reconcile"))
            + "."
        )


def print_next(col, judged):
    """Print the first open judgment item of JUDGED — evidence, question,
    token and legal answers — for --next, and after a --tick. False when
    none is open."""
    open_j = [it for it in judged if it["status"] == "open"]
    if not open_j:
        return False
    it = open_j[0]
    done = len(judged) - len(open_j)
    print()
    print(
        f"{title(f'ITEM {done + 1} of {len(judged)}')} "
        f"{paint('[' + it['kind'] + ']', 'grey')} {title(it['title'])}"
    )
    if it.get("stale"):
        print(f"  {paint('earlier answer no longer valid:', 'yellow')} {it['stale']}")
    print()
    print(f"  {paint('evidence:', 'grey')}")
    for line in it["excerpt"].splitlines():
        print("    " + evidence_line(line))
    print()
    print(f"  {paint('question:', 'grey')} {it['question']}")
    tok = token(it)
    print(f"  {paint('token:', 'grey')} {paint(tok, 'bold')}")
    print()
    print(f"  {paint('answer with one of:', 'grey')}")
    for form in legal_forms(it["kind"], bool(it.get("probe")), item=it):
        if it["kind"] == "derived":
            if "rederived" in form and not it.get("status_changed"):
                continue
            if "rechecked" in form and (
                it.get("status_changed") or not it.get("cited")
            ):
                continue
            if "consistent" in form and not (
                it.get("status_changed") and not it.get("cited")
            ):
                continue
            if "unaffected" in form and (it.get("status_changed") or it.get("cited")):
                continue
        print("    " + cmd(command(col, "reconcile", "--tick", tok) + " " + form))
    print()
    print(
        "  The --tick prints the next open item, or the checklist and receipt once none "
        "is left: no --next is needed between answers."
    )
    print(
        "  Answer this item from the evidence above. Never script the "
        "--next/--tick loop, answer items in bulk, or tick an item you have "
        "not read: that is lying about having done the check."
    )
    return True


def cmd_reconcile(args):
    if args.tick and not args.answer:
        print(
            "lspec reconcile: --tick TOKEN takes its answer as --answer ANSWER, plus "
            '--ref ID or --reason "TEXT" where the answer needs one; --next prints the '
            "legal answers",
            file=sys.stderr,
        )
        return 2
    if (args.answer or args.ref or args.reason) and not args.tick:
        print(
            "lspec reconcile: --answer, --ref and --reason need --tick TOKEN",
            file=sys.stderr,
        )
        return 2
    if repo_root() is None:
        print("lspec reconcile: not a git checkout", file=sys.stderr)
        return 2
    col = load(args, basis="staged")
    print(stamp(staged=True)[0])
    state = read_state("reconcile.json") or {}
    if args.subject is not None:
        state["subject"] = " ".join(args.subject.split())
    if getattr(args, "assess", None) is not None:
        state.update(assess=args.assess, assess_head=head_sha())
        if args.subject is None:
            questions = par_pending(col)
            q = next((q for q in questions or () if q["id"] == args.assess), None)
            claims = sorted(
                {
                    f"{repo_rel(r['dependent'][0])}#{r['dependent'][1]}"
                    for r in owed_reviews(col, basis="staged")
                    if q and par_review_key(r) == tuple(q["key"])
                }
            )
            state["subject"] = "review: " + (
                ", ".join(claims) or f"merge {args.assess}"
            )
    if args.body is not None:
        state["body"] = args.body
    write_state("reconcile.json", state)
    ctx, items, state = evaluate(col)
    judged = [it for it in items if not it["mech"]]
    if (args.next or args.tick) and any(
        it["kind"] == "request" and it["status"] == "open" for it in items
    ):
        print(
            f"lspec reconcile: no open request for {repo_rel(col.main)} — run "
            + command(col, "start")
            + " first; answers given now would be discarded by it",
            file=sys.stderr,
        )
        return 1
    if args.next:
        if not print_next(col, judged):
            print("no judgment items open")
        else:
            return 0
    if args.tick:
        tok = args.tick
        given = {"answer": args.answer, "ref": args.ref, "reason": args.reason}
        match = [it for it in judged if token(it) == tok]
        if not match:
            print(
                f"lspec reconcile: no current item has token {tok}; the item's evidence may "
                "have changed. Run " + command(col, "reconcile", "--next"),
                file=sys.stderr,
            )
            return 2
        it = match[0]
        if it["status"] == "answered":
            print(f"already answered: [{it['kind']}] {it['title']}")
        else:
            current = {j["key"] for j in judged}
            others = {
                tick_reason(t)
                for k, t in state.get("ticks", {}).items()
                if k != it["key"] and k in current and tick_reason(t)
            }
            try:
                answer, trailer = validate(it, given, ctx, others)
            except ValueError as e:
                if it["kind"] == "read" and it.get("probe") and given.get("ref"):
                    probes = state.setdefault("probes", {})
                    probes[it["key"]] = probes.get(it["key"], 0) + 1
                    write_state("reconcile.json", state)
                print(f"lspec reconcile: {e}", file=sys.stderr)
                return 1
            if (
                read_state("request.json") != ctx.request
                or read_state("reconcile.json") != state
            ):
                raise RuntimeError("the request or checklist changed; rerun reconcile")
            state.setdefault("ticks", {})[it["key"]] = {
                "evidence": it["evidence"],
                "answer": answer,
                "given": {k: v for k, v in given.items() if v},
                "at": now_iso(),
            }
            write_state("reconcile.json", state)
            print(f"answered [{it['kind']}] {it['title']}: {' '.join(answer)}")
            mark_answered(it, answer, trailer)
            if it.get("claim"):
                items = apply_reviews(ctx, items)
                if it["kind"] == "neighbor" and answer[0] == "holds":
                    ctx.ticks = dict(getattr(ctx, "ticks", {}) or {})
                    ctx.ticks[it["key"]] = state["ticks"][it["key"]]
                    items += par_review_claim_items(ctx, items)
    receipt = issue_or_clear(col, ctx, items, state)
    # A tick shows the next open item itself, saving a --next round trip; the
    # checklist (mechanical items, receipt) prints once nothing is left to answer.
    if args.tick and print_next(col, [it for it in items if not it["mech"]]):
        return 1
    print_checklist(col, ctx, items, receipt)
    return 0 if receipt else 1


def cmd_hook(args):
    """The installed hooks: confirm the commit matches the reconcile receipt.
    Every check ran in reconcile, so a refusal means the candidate changed."""
    hint = "python3 lspec.py reconcile"
    if args.which == "pre-receive":
        return par_pre_receive(sys.stdin.read())
    if args.which == "prepare-commit-msg":
        # Git names the message source: "commit" means --amend, -c or -C. An
        # amend rewrites a reconciled commit with a candidate reconciled
        # against the commit being replaced, so its trailers would describe
        # the wrong delta. The record is append-only; make a new commit.
        if args.source and args.source[0] == "commit":
            refuse(
                "prepare-commit-msg",
                "amending or reusing a commit rewrites a reconciled " "record",
                "make a new commit (git is the record)",
            )
            return 1
        receipt = read_state("receipt.json")
        if receipt is None or receipt_problem():
            return 0  # pre-commit / commit-msg refuse with the reason
        with open(args.msg, encoding="utf-8") as f:
            provided = f.read()
        first = next(
            (
                l.strip()
                for l in provided.splitlines()
                if l.strip() and not l.startswith("#")
            ),
            "",
        )
        if first and first != receipt["subject"]:
            print(
                f"prepare-commit-msg: subject replaced by the reconciled subject "
                f"{receipt['subject']!r}"
            )
        with open(args.msg, "w", encoding="utf-8") as f:
            f.write(compose_message(receipt, provided))
        return 0
    problem = receipt_problem()
    if problem is None and args.which == "commit-msg":
        with open(args.msg, encoding="utf-8") as f:
            problem = message_problem(read_state("receipt.json"), f.read())
    if problem:
        refuse(
            args.which,
            problem,
            f"rerun {hint} (it keeps answers whose evidence is unchanged)",
        )
        return 1
    return 0


def refuse(hook, reason, next_step):
    """A hook's refusal, on stderr: the verdict on its own line, then why and
    what to do, each on a line of its own so neither is lost in a sentence."""
    print(
        f"{hook}: commit {paint('refused', 'red', 'bold', stream=sys.stderr)}",
        file=sys.stderr,
    )
    print(f"  reason: {reason}", file=sys.stderr)
    print(f"  next:   {next_step}", file=sys.stderr)


def cmd_clean():
    """check --clean: list files still staged, unstaged or untracked repo-wide;
    print nothing and exit 0 when there are none. Read-only."""
    root = repo_root()
    if root is None:
        print("lspec check --clean: not a git checkout", file=sys.stderr)
        return 2
    changes = working_changes(root)
    if not changes:
        return 0
    print(f"{status('UNCOMMITTED')} — {len(changes)} file(s) left after HEAD:")
    for label in ("staged", "unstaged", "untracked"):
        for kind, pth, _ in changes:
            if kind == label:
                print(f"  {label}: {pth}")
    return 1


def spec_words(spec):
    return len(norm(spec.raw).split()) if spec is not None else None


def last_audit():
    """Newest commit whose subject types audit:, or None."""
    for line in git("log", "--format=%H%x00%s", check=False).splitlines():
        sha, _, subject = line.partition("\x00")
        if subject_type(subject, "audit") is not None:
            return sha
    return None


def first_commit(path):
    """-> (sha, label) of the oldest available commit touching PATH: 'first
    commit', or 'oldest available' when history is shallow; (None, None)
    without one."""
    log = git(
        "log",
        "--reverse",
        "--format=%H",
        "--",
        repo_rel(path),
        check=False,
        cwd=repo_root(),
    ).split()
    if not log:
        return None, None
    shallow = _shallow_probe()[1].strip() == "true"
    return log[0], ("oldest available" if shallow else "first commit")


def size_line(col, now):
    """Main's word count NOW against two baselines: the last audit, and the
    first commit. An audit that adds words zeroes the first delta; the second
    is the one the top risk (drift-by-accretion) is measured by."""
    if not repo_root():
        return f"{now} words"
    parts = []
    sha = last_audit()
    first, label = first_commit(col.main)
    for ref, name in ((sha, "audit"), (first, label)):
        if ref is None:
            continue
        if name == "audit" and first == sha and label:
            continue  # one commit, one delta
        try:
            then = spec_words(file_at(ref, col.main))
        except HistoryUnavailable:
            then = None
        if then is None:
            parts.append(f"main absent at {name} {ref[:7]}")
        else:
            parts.append(f"{now - then:+d} since {name} {ref[:7]}")
    if sha is None:
        parts.insert(0, "no audit: commit yet")
    return f"{now} words ({'; '.join(parts)})"


def size_warning(now):
    """The advisory past WORDS_MARK, or None: shown, never a check (dl-wholeload)."""
    if now <= WORDS_MARK:
        return None
    return (
        f"past the {WORDS_MARK}-word mark: every session reads it whole; "
        "an audit removes or relocates, never elaborates"
    )


def owed_now(col):
    """Review obligations against the working tree, incomplete history excluded."""
    if repo_root() is not None:
        _, dirty = uncommitted([rel(x) for x in col.specs])
        owed = owed_reviews(col, dirty)
    else:
        owed = owed_reviews(col)
    return owed, [r for r in owed if not r.get("incomplete")]


def obligations_report(col, today=None):
    """Obligations computed from files and git history, never from memory.
    -> (structure rc, True when nothing is owed: green, no review owed, no
    watch entry expired)."""
    today = today or datetime.now().date()
    rc = report_structure(col)
    owed, established = owed_now(col)
    print_owed(owed, col=col)
    print(watch_line(col))
    expired = watch_items(col, today)
    for it in expired:
        print(
            f"{status('WATCH')} — {it['title']}"
            + (f": {it['detail']}" if it["detail"] else "")
        )
    awaiting = []
    if repo_root() is not None and head_status() == "ok":
        sealed = {f"{repo_rel(p)}#{i}" for p, s in col.specs.items() for i in s.sealed}
        awaiting = [
            (n, sha, why)
            for n, sha, why in pending_corrections(repo_root())
            if n in sealed
        ]
        if awaiting:
            print()
            print(
                f"{status('SEALED')} CORRECTIONS AWAITING CONFIRMATION ({len(awaiting)}):"
            )
            for n, sha, why in awaiting:
                print(f"  {n} (commit {sha[:7]} \u2014 {why})")
            print("  a later session confirms each in reconcile, or fixes the claim")
    for p, s in col.specs.items():
        if s.retired_changes:
            print(
                f"  {status('note')}: {rel(p)}: data-changes is retired and ignored; sealed changes are "
                "answered in reconcile as a decision change or a correction"
            )
    return rc, rc == 0 and not established and not expired and not awaiting


GATE_HOOKS = ("pre-commit", "prepare-commit-msg", "commit-msg")


def missing_hooks():
    """Gate hooks not installed, or installed from an older lspec."""
    hooks = git_abs_path("hooks")
    out = []
    for name in GATE_HOOKS:
        try:
            with open(
                os.path.join(hooks, name), encoding="utf-8", errors="replace"
            ) as f:
                text = f.read()
        except OSError:
            text = ""
        if "hook " + name not in text or "hooks/python.sh" not in text:
            out.append(name)
    return out


def crlf_hooks():
    """Installed hooks, and the selector they source, whose lines end in
    CRLF: the shebang reads /bin/sh plus a carriage return, and git cannot
    run the hook (a sourced selector fails differently but just as hard)."""
    hooks = git_abs_path("hooks")
    out = []
    for name in GATE_HOOKS + ("post-commit",):
        try:
            with open(os.path.join(hooks, name), "rb") as f:
                if b"\r\n" in f.read():
                    out.append(name)
        except OSError:
            pass
    root = repo_root()
    if root:
        try:
            with open(os.path.join(root, "hooks", "python.sh"), "rb") as f:
                if b"\r\n" in f.read():
                    out.append("hooks/python.sh")
        except OSError:
            pass
    return out


def resume_diff(col, commit):
    """-> (printable lines, refusal or None) for start --resume."""
    if not require_commit(commit):
        return [], f"{commit!r} is not an available commit"
    if subprocess.run(
        ["git", "merge-base", "--is-ancestor", commit, "HEAD"],
        capture_output=True,
        check=False,
    ).returncode:
        return [], f"{commit[:12]} is not an ancestor of HEAD"
    paths = [repo_rel(p) for p in col.specs]
    root = repo_root()
    diff = git("diff", "--unified=0", "--no-color", commit, "--", *paths, cwd=root)
    changed = [
        l
        for l in diff.splitlines()
        if l[:1] in "+-" and not l.startswith(("+++", "---"))
    ]
    others = sorted(
        set(git("diff", "--name-only", commit, cwd=root).split()) - set(paths)
    )
    others += [
        f"{p} (untracked)"
        for p in git("ls-files", "--others", "--exclude-standard", cwd=root).split()
    ]
    if len(changed) > RESUME_MAX_LINES:
        return [], (
            f"{len(changed)} changed lines in the collection since {commit[:12]} "
            f"(> {RESUME_MAX_LINES})"
        )
    lines = []
    if not changed:
        lines.append(f"collection unchanged since {commit[:12]}")
    else:
        lines.append(f"collection changes since {commit[:12]} ({len(changed)} lines):")
        lines += ["  " + l for l in diff.splitlines()]
    if others:
        lines.append("other files changed: " + ", ".join(others))
    return lines, None


RESUME_MAX_LINES = 120


def adopt_problem(args, request):
    """Why --adopt cannot proceed, or None."""
    if request is None:
        return "no request is open; a plain start opens one"
    if args.resume:
        return "--resume is a follow-up to your own handoff; --adopt takes over another's request"
    if not args.reason or len(args.reason.split()) < 3:
        return (
            'it needs --reason "TEXT" (three words or more: the user\'s say-so, quoted)'
        )
    return None


def adopt_request(request, reason):
    """Take over an open request as this session: keep its start commit, the
    candidate and the subject; drop the prior session's answers, probes and
    receipt; rotate the secret so every token it holds is dead. The next
    commit's receipt carries a Reconciled: adopted trailer (issue_or_clear)."""
    prior = read_state("reconcile.json") or {}
    dropped = len(prior.get("ticks", {}))
    kept = {k: prior[k] for k in ("subject", "body") if prior.get(k)}
    remove_state("reconcile.json")
    remove_state("receipt.json")
    remove_state("secret")
    if kept:
        write_state("reconcile.json", kept)
    now = now_iso()
    adopted = {
        **request,
        "opened_at": now,
        "adopted_at": now,
        "adopt_reason": reason,
        "adopted_from": {
            "opened_at": request.get("opened_at"),
            "start": request.get("start"),
        },
        "adopted_head": head_sha(),
    }
    adopted.pop("solo_writer", None)
    adopted.pop("clean", None)
    write_state("request.json", adopted)
    print(
        f"REQUEST — adopted (opened {request.get('opened_at')}, since "
        f"{short(request.get('start'))}): {dropped} recorded answer(s) dropped, receipt "
        f"dropped, tokens rotated; reason: {reason}"
    )
    for kind, path, _ in working_changes(repo_root()):
        print(
            f"  uncommitted {kind} inherited: {path} — reconcile and commit it as this session"
        )
    return adopted


def cmd_start(args):
    col = load(args)
    in_git = repo_root() is not None
    print(stamp()[0])
    if in_git:
        for line in session_start_lines():
            print(line)
    resume_lines, refusal = [], None
    if in_git:
        if getattr(args, "solo", False):
            try:
                par_check_solo()
            except ParallelError as exc:
                print(f"lspec start --solo: {exc}", file=sys.stderr)
                return 1
        request = read_state("request.json")
        last = read_state("handoff.json") or {}
        if not request and last.get("blocked"):
            print(
                f"Previous handoff blocked at {short(last.get('head'))}: {last['blocked']}"
            )
        if request and observation_only(request):
            # Opened clean, committed nothing, answered nothing, left nothing:
            # a read. There is nothing to hand off, so no finish was owed (B4).
            print(
                f"REQUEST — the request opened at {short(request.get('start'))} was an "
                "observation (opened clean; no commit, answer or edit): closed"
            )
            for name in ("request.json", "reconcile.json", "receipt.json", "secret"):
                remove_state(name)
            request = None
        if request and request.get("main") != repo_rel(col.main):
            print(
                f"REQUEST — an open request belongs to {request.get('main')}; "
                f"ask the user before opening one for {rel(col.main)}"
            )
            return 2
        just_adopted = False
        if args.adopt:
            problem = adopt_problem(args, request)
            if problem:
                print(f"lspec start: --adopt refused — {problem}", file=sys.stderr)
                return 2
            request = adopt_request(request, args.reason)
            just_adopted = True
        if request and not just_adopted:
            print(
                f"{title('REQUEST')} — already open since "
                f"{short(request.get('start'))} "
                f"(opened {request.get('opened_at')}); not reset"
            )
            print(
                "  An open request is work that was started and never handed off with "
                "`finish`: its uncommitted edits read as spec to you, its recorded "
                "answers are not yours, and its owner session may still be running."
            )
            print(
                "  Only the user knows whether another agent is live. If this request "
                "was not opened in this conversation, ask the user whether to continue "
                "it before acting on it — the call is theirs: continue it here, or "
                "close it with `lspec finish`."
            )
            changes = working_changes(repo_root())
            for kind, path, _ in changes:
                print(f"  uncommitted {kind}: {path}")
            ticks = (read_state("reconcile.json") or {}).get("ticks", {})
            if ticks:
                print(
                    f"  recorded answers: {len(ticks)} (kept while their evidence is unchanged)"
                )
            if args.resume:
                print("  --resume ignored: a request is already open")
        elif request:
            pass  # adopted just now: reported by adopt_request
        else:
            opened = {
                "format": 1,
                "main": repo_rel(col.main),
                "start": head_sha(),
                "opened_at": now_iso(),
            }
            if args.resume:
                resume_lines, refusal = resume_diff(col, args.resume)
                handoff = read_state("handoff.json") or {}
                if (
                    not refusal
                    and handoff.get("head")
                    and handoff.get("head") == commit_sha(args.resume, repo_root())
                ):
                    opened["floor"] = handoff.get("floor") or handoff["head"]
            remove_state("handoff.json")
            write_state("request.json", opened)
            # A subject set before start survives it; recorded answers do not.
            prior = read_state("reconcile.json") or {}
            kept = {k: prior[k] for k in ("subject", "body") if prior.get(k)}
            remove_state("reconcile.json")
            remove_state("receipt.json")
            remove_state("secret")  # this request's tokens and probes are its own
            if kept:
                write_state("reconcile.json", kept)
            print(f"{title('REQUEST')} — opened at {short(head_sha())}")
            if kept.get("subject"):
                print(f"  subject kept: {kept['subject']!r}")
            for kind, path, _ in working_changes(repo_root()):
                print(
                    f"  uncommitted {kind} before this request: {path} — reconcile and commit "
                    "it, or ask the user"
                )
        mode = getattr(args, "solo", None)
        if mode is not None:
            request = read_state("request.json")
            if mode:
                request["solo_writer"] = par_session()
            else:
                request.pop("solo_writer", None)
            write_state("request.json", request)
        for line in par_merge_notice():
            print(line)
    else:
        print(f"{title('REQUEST')} — not a git checkout: no request is recorded")
    print()
    if args.resume and not refusal and resume_lines:
        print(
            f"{title('RESUME')} — the read still in your context plus these changes is the load:"
        )
        for line in resume_lines:
            print("  " + line)
    else:
        if refusal:
            print(
                f"{title('RESUME')} {paint('REFUSED', 'red')} — {refusal}: read every governing spec in full."
            )
        print(
            f"{title('READ')} — before any authoritative action (a commit, live program state, networked "
            "hardware), read whole every spec that governs it: every line, in sequential "
            "pages. Skipped ranges and search in place of reading are not a read."
        )
    # One entry per file: identity on its own line, then size and provenance,
    # then any advisory, so the role and the warning are each found at a glance.
    for p in col.specs:
        lines = len(col.specs[p].raw.splitlines())
        if p == col.main:
            print(f"  {rel(p)} (main)")
            words = spec_words(col.specs[p])
            print(f"    {lines} lines, {size_line(col, words)}")
            if warning := size_warning(words):
                print(f"    {warning}")
        else:
            par = col.parents.get(p)
            print(f"  {rel(p)}")
            print(f"    {lines} lines; split from {rel(par[0])} ({par[1]})")
            print("    read it whole when work crosses into it")
    # A mirrored import's seals are upstream's to protect, as its watches
    # are: listed apart, as FYI, never as the importer's (dl-participation).
    sealed = [
        addr(p, eid)
        for p, spec in col.specs.items()
        if not col.mirrored(p)
        for eid in spec.sealed
    ]
    upstream_sealed = [
        addr(p, eid)
        for p, spec in col.specs.items()
        if col.mirrored(p)
        for eid in spec.sealed
    ]
    deps = list(col.depends_on_edges())
    print()
    print(f"{title('SEALED')} ({len(sealed)}):" + ("" if sealed else " none"))
    for a in sealed:
        print(f"  {a}")
    if upstream_sealed:
        print(
            f"  {title('FYI')} upstream's, in mirrored imports ({len(upstream_sealed)}):"
        )
        for a in upstream_sealed:
            print(f"    {a}")
    print(f"{title('DEPENDS-ON EDGES')}: {len(deps)}")
    print()
    print(title("OBLIGATIONS"))
    rc, clean = obligations_report(col)
    print_shared_literals(col)
    notices = tracking_notices(col)
    version = live_version_notice(col)
    updates_report(notices, col, version)
    imports_report(col, notices)
    slots_report(col)
    if (
        in_git
        and (request := read_state("request.json"))
        and request.get("start") == head_sha()
        and "clean" not in request
    ):
        write_state("request.json", {**request, "clean": clean})
    missing = missing_hooks() if in_git else []
    print()
    if missing:
        print(
            f"{title('HOOKS')} — not installed, or from an older lspec: "
            + ", ".join(missing)
            + "; install: "
            + "; ".join(f"ln -sf ../../hooks/{h} .git/hooks/{h}" for h in missing)
        )
        print()
    crlf = crlf_hooks() if in_git else []
    if crlf:
        print(
            f"{title('HOOKS')} — CRLF line endings, so git cannot run them: "
            + ", ".join(crlf)
            + "; keep hooks/ LF (`hooks/* text eol=lf` in .gitattributes), then "
            "`git rm --cached -r hooks && git checkout -- hooks`, or strip the carriage returns"
        )
        print()
    print(
        f"{title('SESSION')} — per commit: edit, stage, "
        + cmd(command(col, "reconcile", "--subject", "type: one transition"))
        + ", work the checklist, `git commit --no-edit`. "
        "Hand off with "
        + cmd(command(col, "finish"))
        + " on a clean tree. Before concurrent edits, use "
        + cmd(command(col, "announce", "--help"))
        + ". Content across "
        "repositories: "
        + cmd("python3 lspec.py import|export|graduate|copy --help")
        + "."
    )
    if len(col.specs) > 1 and not os.environ.get("LSPEC_NO_WARM"):
        done = warm_cache(col)
        line = (
            f"passage cache current: {done[0]} passage(s) embedded in {done[1]:.1f}s"
            if done
            else warm_elsewhere(args)
        )
        if done and done[0] == 0:
            line = None  # nothing was missing: say nothing
        if line:
            print(f"{title('FIND')} — " + line.split(" — ", 1)[-1])
    if len(col.specs) > 1:
        print(
            f"{title('FIND')} — when the live question clearly needs more than {rel(col.main)} holds and "
            "it gives no direction, "
            + cmd(command(col, "find", "QUESTION"))
            + " matches the question "
            "against the supporting specs' passages; pick the file it points to ("
            + cmd(command(col, "pick", "N"))
            + "), which prints the route to it, then read that file whole before acting on it "
            "(needs numpy: " + cmd("python3 lspec.py find --help") + ")."
        )
    if in_git:
        view = par_board_view(col)
        par_refresh_automatic(col, view)
        par_report(col, view=view)
    return rc


def observation_only(request):
    """An open request that opened with nothing owed and has since committed,
    answered and edited nothing. It reads as spec to nobody and owns no
    answers, so the next start closes it instead of asking (dl-openask)."""
    if not request.get("clean") or request.get("start") != head_sha():
        return False
    if request.get("adopted_from"):
        return False  # it was adopted because it had something to trample
    if working_changes(repo_root()):
        return False
    return not (read_state("reconcile.json") or {}).get("ticks")


def close_request(blocked=None):
    request = read_state("request.json")
    if request is not None:
        handoff = {"head": head_sha(), "floor": session_floor(request)}
        if blocked:
            handoff["blocked"] = blocked
        write_state("handoff.json", handoff)
        for name in ("request.json", "reconcile.json", "receipt.json", "secret"):
            remove_state(name)


def cmd_finish(args):
    col = load(args)
    root = repo_root()
    if root is None:
        print(
            "lspec finish: not a git checkout; there is no request to close",
            file=sys.stderr,
        )
        return 2
    print(stamp()[0])
    brief_line = session_finish_line()
    if brief_line:
        print(brief_line)
    changes = working_changes(root)
    print()
    if changes:
        print(
            f"{paint('NOT HANDED OFF', 'red', 'bold')} — finish requires a clean working tree:"
        )
        for kind, path, _ in changes:
            print(f"  {kind}: {path}")
        print(
            "Reconcile and commit this work, or discard it. Asking the user whether to "
            "commit is a pause partway through the request, not a handoff."
        )
        return 1
    pending = par_pending(col)
    view = par_board_view(col, pending=pending)
    owners = {
        q["id"]: par_ownership(
            q,
            None if view["bad"] else view["tasks"],
            view["rc"],
            view["unknown"],
            view.get("publishers", ()),
        )
        for q in pending or ()
    }
    deferred = par_deferred_keys(
        col.main, pending or [], owners, read_state("request.json")
    )
    _, established = owed_now(col)
    for r in established:
        if r["kind"] != "unknown":
            q = par_typed_repair(r)
            if par_owners([q], view)[q["id"]][0] == "other":
                deferred.add(q["key"])
    established = [
        r
        for r in established
        if r["kind"] == "unknown" or par_review_key(r) not in deferred
    ]
    blocking = [q for q in pending or () if tuple(q["key"]) not in deferred]
    blocked = (getattr(args, "blocked", None) or "").strip()
    par_report(col, view=view, handoff=True)
    if blocked:
        try:
            tasks, _ = par_load_valid()
            for tid, row in tasks.items():
                if row["owner"] == par_session() and row["state"] == "active":
                    print(
                        "board: "
                        + par_change_state(tid, "blocked", row["gen"], evidence=blocked)
                    )
        except (OSError, ParallelError) as e:
            print(f"Blocked handoff incomplete: {e}. The request remains open.")
            return 1
        if established:
            print_owed(established, col=col)
        close_request(blocked)
        print(
            f"{title('BLOCKED HANDOFF')} — {blocked}. Request closed; unresolved work remains visible."
        )
        return 0
    if established:
        print(
            f"{title('NOT HANDED OFF')} — review owed ({len(established)}); finish requires none:"
        )
        print_owed(established, col=col)
        print(
            "Review each dependent against committed state and record it: "
            + cmd(
                command(
                    col, "review", *sorted({addr(*r["dependent"]) for r in established})
                )
            )
        )
        return 1
    if pending is None or blocking:
        print(
            f"{title('NOT HANDED OFF')} — inherited merge obligations still need an owner, "
            "your assessment, or a readable claim. See the board; use finish --blocked REASON to hand off."
        )
        return 1
    if deferred:
        print(
            "Independent request complete. The repairs listed above remain open with the ownership shown."
        )
    request = read_state("request.json")
    head = head_sha()
    start = (request or {}).get("start")
    if request is None:
        print(
            f"{title('REQUEST')} — none open (run start at the beginning of a request); nothing to close"
        )
        commits = []
    else:
        span = f"{start}..HEAD" if start else "HEAD"
        commits = (
            git("log", "--format=%h %s", span, check=False).splitlines() if head else []
        )
        print(f"{title('REQUEST')} — since {short(start)}: {len(commits)} commit(s)")
        for c in commits:
            print("  " + c)
    print()
    print(title("OBLIGATIONS"))
    obligations_report(col)
    print()
    print(
        f"{title('BEFORE YOU HAND OFF')} — answer each. Any yes means the request is not done: "
        "reopen it with start --resume (below), record it, and finish again."
    )
    questions = []
    if not commits:
        questions.append(
            "This request committed nothing. Did it produce a finding, decision or "
            "doubt that belongs in the spec?"
        )
    questions += [
        "Was a decision made in conversation that has no decision row?",
        (
            "Did you resolve an ambiguity by assumption without recording the alternative "
            "as an open item?"
        ),
        (
            "Did a failure appear for the first time without a watch entry carrying its "
            "closing condition?"
        ),
        (
            "A sealed correction above awaits a later session: did it name the decision it "
            "restores, if there is one?"
        ),
        "Is anything above (WATCH, FAIL) yours to clear now?",
    ]
    for n, q in enumerate(questions, 1):
        print(f"  {n}. {q}")
    sha = (head or "")[:12] or "none"
    claim_lines = par_finish_tasks(col, {q["id"] for q in pending}, view)
    close_request()
    if claim_lines:
        print()
        for line in claim_lines:
            print(line)
    print()
    print(
        f"{status('HANDOFF')} {sha} — request closed. A follow-up in this conversation, with the full "
        f"read still in context: "
        + cmd(command(col, "start", "--resume", sha))
        + "; anything else starts with a full read."
    )
    return 0


def cmd_mv(args):
    col = load(args)
    old, new = args.old, args.new
    if "#" in old:
        return mv_anchor(col, old, new)
    return mv_file(col, old, new)


def rewrite(path, pairs):
    """Apply (regex, repl) pairs to a file; return count of substitutions."""
    with open(path, encoding="utf-8") as fh:
        t = fh.read()
    n = 0
    for pat, rep in pairs:
        t, k = re.subn(pat, rep, t)
        n += k
    if n:
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(t)
        forget_status()
    return n


def mv_anchor(col, old, new):
    try:
        p, frag = col.parse_target(old)
    except ValueError as e:
        print(f"lspec mv: {e}", file=sys.stderr)
        return 2
    npath, _, nfrag = new.partition("#")
    if npath and canon(npath) != p:
        print(
            "lspec mv: moving an anchor to another file is a move, not a rename — "
            "do it by hand and reconcile",
            file=sys.stderr,
        )
        return 2
    if not nfrag or not re.fullmatch(r"[A-Za-z][\w.:-]*", nfrag):
        print(f"lspec mv: bad id {nfrag!r}", file=sys.stderr)
        return 2
    if nfrag in col.specs[p].elems:
        print(
            f"lspec mv: id {nfrag!r} already exists in {rel(p)} (collision)",
            file=sys.stderr,
        )
        return 2

    # A reference cites the id as its link text (dl-rowname): link text equal
    # to the old id, on a link now pointing at the new one, is renamed with it.
    # Only a row id is cited as link text (dl-rowname); prose link text that
    # happens to equal another kind of id is left alone.
    def relabel(target):
        if not ROW_ID_TEXT.fullmatch(frag):
            return []
        return [
            (
                rf'(<a\b[^>]*\bhref="{target}#{re.escape(nfrag)}"[^>]*>(?:\s*<code>)?)'
                rf"{re.escape(frag)}((?:</code>\s*)?</a>)",
                rf"\g<1>{nfrag}\g<2>",
            )
        ]

    touched = {}
    touched[p] = rewrite(
        p,
        [
            (rf'(?<![-\w])id="{re.escape(frag)}"', f'id="{nfrag}"'),
            (rf'href="#{re.escape(frag)}"', f'href="#{nfrag}"'),
            (rf"<code>{re.escape(frag)}</code>", f"<code>{nfrag}</code>"),
            *relabel(""),
        ],
    )
    for q in col.specs:
        if q == p:
            continue
        r = posix(os.path.relpath(p, os.path.dirname(q)))
        n = rewrite(
            q,
            [
                (
                    rf'href="(?:\./)?{re.escape(r)}#{re.escape(frag)}"',
                    f'href="{r}#{nfrag}"',
                ),
                *relabel(rf"(?:\./)?{re.escape(r)}"),
            ],
        )
        if n:
            touched[q] = n
    print(f"renamed {addr(p, frag)} -> {addr(p, nfrag)}")
    for q, n in touched.items():
        print(f"  {rel(q)}: {n} reference(s) rewritten")
    print(
        "review status of the renamed element is reset (dl-reviewgit); nothing committed"
    )
    return after_mv(col.main)


def mv_file(col, old, new):
    op = canon(old)
    if op not in col.specs:
        print(f"lspec mv: {old} is not in the collection", file=sys.stderr)
        return 2
    np_ = canon(new)
    if os.path.exists(np_):
        print(f"lspec mv: {new} exists (collision)", file=sys.stderr)
        return 2
    if op == col.main:
        print(
            "lspec mv: renaming main; update your instruction file's `lspec start` line "
            "by hand",
            file=sys.stderr,
        )
    if repo_root():
        git("mv", repo_rel(op), repo_rel(np_), cwd=repo_root())
    else:
        os.rename(op, np_)
        forget_status()
    touched = {}
    # inbound references from every other file (split rows included)
    for q in col.specs:
        if q == op:
            continue
        orel = posix(os.path.relpath(op, os.path.dirname(q)))
        nrel = posix(os.path.relpath(np_, os.path.dirname(q)))
        n = rewrite(q, [(rf'href="{re.escape(orel)}(#[^"]*)?"', rf'href="{nrel}\1"')])
        if n:
            touched[q] = n
    # outgoing relative links inside the moved file, if the directory changed
    if os.path.dirname(op) != os.path.dirname(np_):
        s = Spec(np_)
        pairs = []
        for l in s.links:
            tgt, fr = resolve(op, l["href"])
            if tgt:
                nrel = posix(os.path.relpath(tgt, os.path.dirname(np_)))
                pairs.append(
                    (
                        rf'href="{re.escape(l["href"])}"',
                        f'href="{nrel}{"#" + fr if fr else ""}"',
                    )
                )
        n = rewrite(np_, pairs)
        if n:
            touched[np_] = n
    if repo_root():
        git("add", "--", *[repo_rel(q) for q in {np_, *touched}], cwd=repo_root())
    print(f"renamed {rel(op)} -> {rel(np_)}")
    for q, n in touched.items():
        print(f"  {rel(q)}: {n} reference(s) rewritten")
    print(
        "external references cannot be repaired; the rename and its repairs are "
        "staged — one commit records the rename"
    )
    main = np_ if op == col.main else col.main
    return after_mv(main)


def after_mv(main):
    print("Rename prepared; nothing committed.")
    print(
        "Inspect next: "
        + command(SimpleNamespace(main=main), "check", "--diff", "HEAD")
        + "; then stage and reconcile"
    )
    print()
    rc = cmd_check(argparse.Namespace(main=rel(main), neighborhood=None, diff=None))
    if rc:
        print("mv left the collection red — fix before committing", file=sys.stderr)
    return rc


class ReviewRefused(Exception):
    """A review verb refusal: the message, printed to stderr, exits 2."""


def review_claims(col, targets, retired):
    """Resolve the claims a review names -> (names, (path, id) pairs, files
    the commit carries: each claim's file, its targets' files, and the target
    of any edge the commit retires). The claim itself, not a container around
    one: the edge's source id."""
    retiring = {(fp, link["src"]) for fp, link, tp, fr in retired}
    awaiting = awaiting_confirmation(repo_root(), read_state("request.json"))
    names, files, claims = [], set(), []
    for t in targets:
        try:
            p, frag = col.parse_target(t)
        except ValueError as e:
            raise ReviewRefused(str(e))
        if not frag:
            raise ReviewRefused(f"{t} names a file; name the dependent claim")
        deps = [
            l for l in col.specs[p].links_in(frag) if is_dep(l) and l["src"] == frag
        ]
        if (
            not deps
            and (p, frag) not in retiring
            and f"{repo_rel(p)}#{frag}" not in awaiting
        ):
            raise ReviewRefused(
                f"{addr(p, frag)} has no depends-on link and awaits no "
                "confirmation; nothing to review"
            )
        names.append(f"{repo_rel(p)}#{frag}")
        claims.append((p, frag))
        files.add(repo_rel(p))
        for l in deps:
            tgt, _ = resolve(p, l["href"])
            files.add(repo_rel(tgt or p))
        for fp, link, tp, fr in retired:
            if (fp, link["src"]) == (p, frag):
                files.add(repo_rel(tp))
    return names, claims, files


def already_reviewed(col, claims):
    """Lines naming the recorded review of each claim that owes nothing."""
    out = []
    for p, f in claims:
        for l in col.specs[p].links_in(f):
            if not is_dep(l) or l["src"] != f:
                continue
            try:
                sha, how = review_baseline(p, f, l["href"])
            except HistoryUnavailable:
                continue
            if sha and how in ("review", "reviewed"):
                record = (
                    f"Reconciled: reviewed {repo_rel(p)}#{f}"
                    if how == "reviewed"
                    else f"review: {repo_rel(p)}#{f}"
                )
                out.append(f"  {addr(p, f)}: reviewed at {sha[:7]} ({record})")
    return out


def review_preflight(col, names, claims, files, retired):
    """Everything that refuses a review before it stages: a red tree, a claim
    that owes nothing, unrelated staged changes, and — since the verb stages
    whole files — a change in a named file to a claim the review does not
    name, which would ride into history under review:, unasked."""
    fails = check_structure(col)
    if fails:
        raise ReviewRefused(
            "collection is red; a review must land on a green tree:\n"
            + "\n".join("  " + f for f in fails)
        )
    retiring = {(fp, link["src"]) for fp, link, tp, fr in retired}
    _, dpaths = uncommitted([rel(x) for x in col.specs])
    owed = {r["dependent"] for r in owed_reviews(col, dpaths)} | retiring
    awaiting = awaiting_confirmation(repo_root(), read_state("request.json"))
    clear = [
        (p, f)
        for p, f in claims
        if (p, f) not in owed
        and addr(p, f) not in awaiting
        and f"{repo_rel(p)}#{f}" not in awaiting
    ]
    if clear:
        raise ReviewRefused(
            "nothing is owed for "
            + ", ".join(addr(p, f) for p, f in clear)
            + " — a review names the obligation it clears"
            + "".join("\n" + l for l in already_reviewed(col, clear))
        )
    extra = set(git("diff", "--cached", "--name-only").splitlines()) - files
    if extra:
        raise ReviewRefused(
            "unrelated changes are staged ("
            + ", ".join(sorted(extra))
            + "); commit or unstage them first"
        )
    if head_status() != "ok":
        return
    root = repo_root()
    head_specs, work_specs = {}, {}
    for f in files:
        p = canon(os.path.join(root, f))
        try:
            head_specs[p] = file_at("HEAD", p)
        except HistoryUnavailable:
            head_specs[p] = None
        work_specs[p] = col.specs.get(p)
        if work_specs[p] is None and os.path.exists(p) and p.endswith(".html"):
            work_specs[p] = Spec(p)
    changed = changed_claims(
        {p: s for p, s in head_specs.items() if s},
        {p: s for p, s in work_specs.items() if s},
    )
    offenders = review_offenders(set(names), changed, head_specs, work_specs, retired)
    if offenders:
        raise ReviewRefused(
            "these files hold changes to claims the review does not name:\n"
            + "\n".join(f"  {name} ({kind})" for name, kind in offenders)
            + "\nkeep the sound merge and unrelated edits; commit them separately under "
            "their own type first, then rerun review. Do not reset or re-merge solely "
            "to satisfy review scope"
        )


def cmd_review(args):
    col = load(args)
    root = repo_root()
    if root is None:
        print("lspec review: not a git checkout", file=sys.stderr)
        return 2
    retired = retired_dependencies(col)
    try:
        names, claims, files = review_claims(col, args.claims, retired)
        review_preflight(col, names, claims, files, retired)
    except ReviewRefused as e:
        print(f"lspec review: {e}", file=sys.stderr)
        return 2
    # A retired target may already be deleted from both index and worktree.
    # Its staged deletion belongs in the commit but cannot be git-added again.
    stageable = [
        f
        for f in sorted(files)
        if os.path.exists(os.path.join(root, f))
        or exists_at(os.path.join(root, f), "staged")
    ]
    if stageable:
        git("add", "--", *stageable, cwd=root)
    subject = "review: " + ", ".join(names)
    # No side channel: the subject is the review record, gated like any commit.
    state = read_state("reconcile.json") or {}
    state.update(subject=subject, body=args.message or "")
    write_state("reconcile.json", state)
    staged = load(args, basis="staged")
    ctx, items, state = evaluate(staged)
    receipt = issue_or_clear(staged, ctx, items, state)
    if receipt is None:
        print_checklist(staged, ctx, items, None)
        print(
            "Review staged and subject set; work the checklist with "
            + command(col, "reconcile", "--next")
            + ", then rerun this review "
            "(or `git commit --no-edit`)."
        )
        return 1
    r = subprocess.run(
        ["git", "commit", "--allow-empty", "-q", "-F", "-"],
        input=compose_message(receipt),
        text=True,
        cwd=root,
        check=False,
    )
    if r.returncode:
        raise RuntimeError(
            "git commit failed; the review files remain staged. Rerun "
            + command(col, "reconcile")
            + " and retry this review."
        )
    sha = git("rev-parse", "--short", "HEAD").strip()
    print(f"{sha} {subject}")
    print("Review committed.")
    return 0


# =============================================================== find
# lspec find (live-spec.html dl-find): when the live question needs more than
# main holds and main gives no direction, rank the collection's split rows
# against the question by meaning and print the route to each file. A hit is
# a direction, not a load: the file it names is read whole before anything is
# done with it (dl-wholeload). The model travels with the tool under models/
# (dl-rule-locality): IBM's granite-embedding-small-english-r2, int8, run by
# the code below. numpy is its one dependency, imported by find alone, so every
# other verb and the hooks stay standard-library.

MODEL_NAME = "granite-embedding-small-english-r2"
MODEL_DIR = os.path.join("models", MODEL_NAME)
MODEL_PINS = {  # sha256, CRLF read as LF, of each file the model folder carries
    "weights.npz": "3f6cd1704d830e8700f14cec67d8ccb468b9d4f5b14780d75d9c219f682538be",
    "LICENSE": "cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30",
}
FIND_TOP = 5
NUMPY_HINT = """\
lspec find: needs numpy, which this Python lacks; every other verb and the hooks need only
the standard library. The preferred setup is a virtual environment managed by uv:
  uv venv && uv pip install numpy
  .venv/bin/python lspec.py find "QUESTION"        (Windows: .venv\\Scripts\\python)
Without uv: python3 -m venv .venv, then .venv/bin/pip install numpy."""

# Unicode White_Space, which the tokenizer's regex \s matches.
_WS = frozenset("\t\n\x0b\x0c\r \x85\xa0       " "         　")
_CONTRACTIONS = ("'s", "'t", "'re", "'ve", "'m", "'ll", "'d")


def _char_kind(ch):
    """'L' letter, 'N' number, 'S' whitespace, 'P' anything else."""
    if ch in _WS:
        return "S"
    cat = unicodedata.category(ch)[0]
    return cat if cat in "LN" else "P"


def pretokenize(text):
    """The GPT-2 split, scanned by hand (Python's re has no \\p{L}):
    's|'t|'re|'ve|'m|'ll|'d| ?\\p{L}+| ?\\p{N}+| ?[^\\s\\p{L}\\p{N}]+|\\s+(?!\\S)|\\s+
    """
    out, i, n = [], 0, len(text)
    kinds = [_char_kind(c) for c in text]
    while i < n:
        hit = next((c for c in _CONTRACTIONS if text.startswith(c, i)), None)
        if hit:
            out.append(hit)
            i += len(hit)
            continue
        j = i + 1 if text[i] == " " and i + 1 < n and kinds[i + 1] != "S" else i
        if kinds[j] != "S":  # ' ?L+', ' ?N+', ' ?[^\s L N]+'
            k, end = kinds[j], j + 1
            while end < n and kinds[end] == k:
                end += 1
            out.append(text[i:end])
            i = end
            continue
        end = i + 1  # a whitespace run
        while end < n and kinds[end] == "S":
            end += 1
        if end < n and end - i > 1:  # \s+(?!\S): the last one starts the next token
            end -= 1
        out.append(text[i:end])
        i = end
    return out


def _strings(blob, ends):
    """The UTF-8 strings convert.py packed as one byte blob and end offsets."""
    raw, start, out = blob.tobytes(), 0, []
    for end in ends.tolist():
        out.append(raw[start:end].decode("utf-8"))
        start = end
    return out


class BPETokenizer:
    """The model's byte-level BPE (IBM's tokenizer.json, packed into weights.npz by
    convert.py under "tok:"): added tokens matched leftmost-longest (raw-text
    tokens, then NFC text tokens), GPT-2 pre-tokenization, byte-to-unicode,
    merges, [CLS] ... [SEP]. TOK maps each "tok:" name to its numpy array."""

    def __init__(self, tok):
        tokens = _strings(tok["tok:vocab"], tok["tok:vocab_ends"])
        self.vocab = {t: i for i, t in enumerate(tokens)}
        self.ranks = {
            (tokens[a], tokens[b]): r
            for r, (a, b) in enumerate(tok["tok:merges"].tolist())
        }
        added = list(
            zip(
                _strings(tok["tok:added"], tok["tok:added_ends"]),
                tok["tok:added_meta"].tolist(),
            )
        )
        self.passes = [
            {
                content: (tid, bool(lstrip), bool(rstrip))
                for content, (tid, lstrip, rstrip, norm) in added
                if bool(norm) == normalized
            }
            for normalized in (False, True)
        ]
        bs = list(range(33, 127)) + list(range(161, 173)) + list(range(174, 256))
        cs, extra = bs[:], 0
        for b in range(256):
            if b not in bs:  # unprintable bytes map past U+00FF, in order
                bs.append(b)
                cs.append(256 + extra)
                extra += 1
        self.byte_map = dict(zip(bs, map(chr, cs)))
        self.cls, self.sep = self.passes[0]["[CLS]"][0], self.passes[0]["[SEP]"][0]
        self.cache = {}

    @staticmethod
    def _split_pass(text, added):
        out, i, start, n = [], 0, 0, len(text)
        longest = max(map(len, added))
        while i < n:
            match = next(
                (
                    text[i : i + k]
                    for k in range(min(longest, n - i), 0, -1)
                    if text[i : i + k] in added
                ),
                None,
            )
            if match is None:
                i += 1
                continue
            tid, lstrip, rstrip = added[match]
            left, right = i, i + len(match)
            while lstrip and left > start and text[left - 1] in _WS:
                left -= 1
            while rstrip and right < n and text[right] in _WS:
                right += 1
            if left > start:
                out.append((text[start:left], None))
            out.append((match, tid))
            i = start = right
        if start < n:
            out.append((text[start:], None))
        return out

    def _bpe(self, word):
        if word not in self.cache:
            parts = list(word)
            while len(parts) > 1:
                rank, k = min(
                    (self.ranks.get(pair, 1 << 30), k)
                    for k, pair in enumerate(zip(parts, parts[1:]))
                )
                if rank == 1 << 30:
                    break
                a, b = parts[k], parts[k + 1]
                merged, k = [], 0
                while k < len(parts):  # every occurrence of the pair, left to right
                    if k + 1 < len(parts) and parts[k] == a and parts[k + 1] == b:
                        merged.append(a + b)
                        k += 2
                    else:
                        merged.append(parts[k])
                        k += 1
                parts = merged
            self.cache[word] = [self.vocab[p] for p in parts]
        return self.cache[word]

    def encode(self, text):
        pieces = [(text, None)]
        for normalized, added in zip((False, True), self.passes):
            if normalized:  # NFC applies to the text between raw-matched tokens
                pieces = [
                    (unicodedata.normalize("NFC", p) if t is None else p, t)
                    for p, t in pieces
                ]
            pieces = [
                out
                for p, t in pieces
                for out in ([(p, t)] if t is not None else self._split_pass(p, added))
            ]
        ids = [self.cls]
        for piece, tid in pieces:
            if tid is not None:
                ids.append(tid)
                continue
            for word in pretokenize(piece):
                ids.extend(
                    self._bpe("".join(self.byte_map[b] for b in word.encode("utf-8")))
                )
        ids.append(self.sep)
        return ids


class Embedder:
    """granite-embedding-small-english-r2 (ModernBERT) in numpy: embedding and
    LayerNorm; 12 pre-norm layers of rotary attention (global every third layer,
    a 64-token window otherwise) and a GELU-gated MLP; final LayerNorm; the
    [CLS] vector, L2-normalized. Matches IBM's model to cosine 0.9997 (int8)."""

    HEADS, HEAD_DIM, LAYERS, WINDOW = 12, 32, 12, 64
    THETA = {"global": 80000.0, "local": 10000.0}

    def __init__(self, np, folder):
        self.np = np
        f32 = np.float32
        with np.load(os.path.join(folder, "weights.npz"), allow_pickle=False) as z:
            raw = {k: z[k] for k in z.files}
        self.tokenizer = BPETokenizer(raw)
        self.w = {k: v for k, v in raw.items() if ":" not in k}
        for k, v in raw.items():
            if k.startswith("q8:"):
                self.w[k[3:]] = v.astype(f32) * raw["scale:" + k[3:]]
        self.eps, self.scale, self.root_half = (
            f32(1e-5),
            f32(self.HEAD_DIM**-0.5),
            f32(0.5**0.5),
        )
        self.erf = tuple(
            f32(c)
            for c in (
                0.254829592,
                -0.284496736,
                1.421413741,
                -1.453152027,
                1.061405429,
                0.3275911,
            )
        )

    def _norm(self, x, w):
        mu = x.mean(-1, keepdims=True)
        var = ((x - mu) ** 2).mean(-1, keepdims=True)
        return (x - mu) / self.np.sqrt(var + self.eps) * w

    def _gelu(self, x):
        """Exact (erf) GELU in float32; numpy has no erf: Abramowitz & Stegun
        7.1.26 (|error| < 1.5e-7) on |x|, the sign restored by erf's oddness."""
        np, (a1, a2, a3, a4, a5, p), one = self.np, self.erf, self.np.float32(1)
        z = np.abs(x) * self.root_half
        t = one / (one + p * z)
        erf_abs = one - ((((a5 * t + a4) * t + a3) * t + a2) * t + a1) * t * np.exp(
            -z * z
        )
        return np.float32(0.5) * x * (one + np.copysign(erf_abs, x))

    def _rope(self, n, theta):
        np = self.np
        inv = 1.0 / theta ** (
            np.arange(0, self.HEAD_DIM, 2, dtype=np.float32) / self.HEAD_DIM
        )
        f = np.outer(np.arange(n, dtype=np.float32), inv)
        emb = np.concatenate([f, f], -1)
        return np.cos(emb)[:, None, :], np.sin(emb)[:, None, :]

    def _rotate(self, x, cos, sin):
        half = self.HEAD_DIM // 2
        return x * cos + self.np.concatenate([-x[..., half:], x[..., :half]], -1) * sin

    def embed(self, texts):
        """One unit vector per text. Every step but attention works token by
        token, so all texts' tokens run as one matrix; attention runs per text
        (padding texts into stacked groups measured 18% slower)."""
        np, w, H, D = self.np, self.w, self.HEADS, self.HEAD_DIM
        batch = [self.tokenizer.encode(t) for t in texts]
        lengths = [len(ids) for ids in batch]
        starts = np.cumsum([0] + lengths)
        x = self._norm(
            w["embed"][np.concatenate([np.asarray(ids) for ids in batch])],
            w["embed_norm"],
        )
        tables = {k: self._rope(max(lengths), t) for k, t in self.THETA.items()}
        pos = np.arange(max(lengths))
        far = np.abs(pos[:, None] - pos[None, :]) > self.WINDOW
        for l in range(self.LAYERS):
            kind = "global" if l % 3 == 0 else "local"
            h = x if l == 0 else self._norm(x, w[f"{l}.attn_norm"])
            q, k, v = (h @ w[f"{l}.{p}"] for p in "qkv")
            cos, sin = tables[kind]
            out = np.empty_like(q)
            for s, n in zip(starts, lengths):
                qi, ki, vi = (a[s : s + n].reshape(n, H, D) for a in (q, k, v))
                qi, ki = self._rotate(qi, cos[:n], sin[:n]), self._rotate(
                    ki, cos[:n], sin[:n]
                )
                scores = (qi.transpose(1, 0, 2) @ ki.transpose(1, 2, 0)) * self.scale
                if kind == "local":
                    scores = np.where(far[:n, :n], -np.inf, scores)
                scores = np.exp(scores - scores.max(-1, keepdims=True))
                scores /= scores.sum(-1, keepdims=True)
                out[s : s + n] = (
                    (scores @ vi.transpose(1, 0, 2))
                    .transpose(1, 0, 2)
                    .reshape(n, H * D)
                )
            x = x + out @ w[f"{l}.o"]
            h = self._norm(x, w[f"{l}.mlp_norm"])
            x = (
                x
                + (self._gelu(h @ w[f"{l}.gate"]) * (h @ w[f"{l}.up"])) @ w[f"{l}.down"]
            )
        cls = self._norm(x, w["final_norm"])[starts[:-1]]
        return cls / np.linalg.norm(cls, axis=1, keepdims=True)


def model_folder():
    """The model beside this lspec.py: the tool and its model share a revision."""
    return os.path.join(tool_root(), MODEL_DIR)


def model_problems(folder):
    """Pinned files missing or changed; [] when the folder is this revision's."""
    out = []
    for name, pin in MODEL_PINS.items():
        path = os.path.join(folder, name)
        try:
            with open(
                path, "rb"
            ) as f:  # a CRLF checkout of the text files is the same file
                digest = hashlib.sha256(f.read().replace(b"\r\n", b"\n")).hexdigest()
        except OSError:
            out.append(f"{name} is missing")
            continue
        if digest != pin:
            out.append(f"{name} does not match the checksum this lspec.py pins")
    return out


CHUNK_WORDS, CHUNK_OVERLAP, CHUNK_MIN = 120, 20, 6


def windows(text, least=CHUNK_MIN):
    """TEXT in windows of CHUNK_WORDS words overlapping by CHUNK_OVERLAP;
    nothing under LEAST words (for find, a bare heading carries no answer)."""
    words = text.split()
    if len(words) < max(least, 1):
        return []
    step = CHUNK_WORDS - CHUNK_OVERLAP
    return [
        " ".join(words[i : i + CHUNK_WORDS])
        for i in range(0, max(len(words) - CHUNK_OVERLAP, 1), step)
    ]


def spec_chunks(spec, least=CHUNK_MIN):
    """A spec's text as chunks, [(anchor id or None, text)]: each id'd
    element's own text (its id'd descendants are chunks of their own), and the
    text between id'd elements, each windowed. Every word lands in a chunk."""
    # comments blanked to their own length, so the parser's element offsets still hold
    raw = re.sub(r"<!--.*?-->", lambda m: " " * len(m.group()), spec.raw, flags=re.S)
    spans = sorted(
        ((s, e, eid) for eid, (s, e) in spec.elems.items() if e > s),
        key=lambda x: (x[0], -x[1]),
    )
    head = re.search(r"<head\b.*?</head>", raw, re.S | re.I)
    skip = [(head.start(), head.end())] if head else []
    out = []

    def own(s, e, inner):
        parts, at = [], s
        for cs, ce in inner:
            parts.append(raw[at:cs])
            at = ce
        parts.append(raw[at:e])
        return claim_text(" ".join(parts))

    def children(s, e, pool):
        kids, end = [], s
        for cs, ce, cid in pool:
            if cs >= end and ce <= e and (cs, ce) != (s, e):
                kids.append((cs, ce, cid))
                end = ce
        return kids

    for s, e, eid in spans:
        out += [
            (eid, w)
            for w in windows(
                own(s, e, [(cs, ce) for cs, ce, _ in children(s, e, spans)]), least
            )
        ]
    # Text between top-level id'd elements, gap by gap, anchored to the element
    # before it (most often the heading of the section it sits in).
    at, anchor = (skip[0][1] if skip else 0), None
    for s, e, eid in children(-1, len(raw), spans) + [(len(raw), len(raw), None)]:
        if s > at:
            out += [(anchor, w) for w in windows(claim_text(raw[at:s]), least)]
        at, anchor = max(at, e), eid or anchor
    return out


def find_chunks(col):
    """Every supporting spec's chunks, with its split row, which says what the
    file holds, as one more: {path: (route [(parent, rid)...], holds, chunks)}.
    Main is not chunked: it is read whole before find is asked anything."""
    out = {}
    for child, (parent, rid) in col.parents.items():
        if parent is None:
            continue
        route, p, r = [], parent, rid
        while p is not None:
            route.insert(0, (p, r))
            p, r = col.parents[p]
        row = col.specs[parent].element(rid)
        cells = re.findall(r"<td\b[^>]*>(.*?)</td>", row, re.S)
        holds = re.sub(r"^dl-split-\S+\s*", "", norm(cells[0]) if cells else "")
        chunks = [(f"{rel(parent)}#{rid}", w) for w in windows(norm(row))]
        chunks += [
            (f"{rel(child)}#{a}" if a else rel(child), w)
            for a, w in spec_chunks(col.specs[child])
        ]
        out[child] = (route, holds, chunks)
    return out


FIND_BATCH = (
    64  # passages per embed call: bounds memory, and the cache saves after each
)
FIND_MAX_WORKERS = (
    6  # each worker holds the model dequantized, about 200 MB, so 6 is about 1.2 GB
)

_worker_model = None


def _worker_start(folder):
    """A pool worker: one BLAS thread (the pool is the parallelism), its own model."""
    global _worker_model
    import numpy

    _worker_model = Embedder(numpy, folder)


def _worker_embed(texts):
    return _worker_model.embed(texts)


def find_workers(n_batches):
    """Worker processes for N_BATCHES: LSPEC_FIND_WORKERS if set, else the
    cores, at most FIND_MAX_WORKERS; 1 means embed in this process."""
    try:
        want = int(os.environ.get("LSPEC_FIND_WORKERS", "0")) or os.cpu_count() or 1
    except ValueError:
        want = 1
    return max(1, min(want, FIND_MAX_WORKERS, n_batches))


BLAS_THREAD_VARS = (
    "OPENBLAS_NUM_THREADS",
    "OMP_NUM_THREADS",
    "MKL_NUM_THREADS",
    "VECLIB_MAXIMUM_THREADS",
)


def embed_batches(embedder, batches, folder=None):
    """Yield (batch, vectors) as each batch finishes. With FOLDER (the real
    model) and more than one batch, spawned worker processes embed batches in
    parallel, one BLAS thread each; any pool trouble falls back to EMBEDDER
    here for the batches not yet done."""
    done = 0
    workers = find_workers(len(batches)) if folder else 1
    if workers > 1:
        import multiprocessing

        saved = {k: os.environ.get(k) for k in BLAS_THREAD_VARS}
        os.environ.update(
            {k: "1" for k in BLAS_THREAD_VARS}
        )  # the workers read these as they start
        try:
            pool = multiprocessing.get_context("spawn").Pool(
                workers, _worker_start, (folder,)
            )
        except Exception:
            pool = None
        finally:  # this process keeps its own threads
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        if pool is not None:
            try:
                with pool:
                    for vectors in pool.imap(_worker_embed, batches):
                        yield batches[done], vectors
                        done += 1
            except Exception:
                pass
    model = embedder() if done < len(batches) else None
    for batch in batches[done:]:
        yield batch, model.embed(batch)


def cached_vectors(
    np,
    embedder,
    texts,
    name="find-vectors.npz",
    borrow=(),
    folder=None,
    progress=None,
):
    """Passage vectors, memoized under .git/lspec by model and text (dl-state):
    only a passage not already there is embedded, and EMBEDDER, a callable,
    loads the model only then. Missing passages go in FIND_BATCH batches of
    similar length, saved as each finishes, so an interrupted warm keeps its
    work; FOLDER lets embed_batches use worker processes. The memo keeps exactly
    TEXTS, so it never grows past the collection. Outside git, or on any cache
    trouble, computed afresh. NAME is the memo this caller owns; BORROW names
    memos read, never pruned (serve reads find's). Linked worktrees can also
    borrow matching find vectors from the main checkout. PROGRESS, if given, is
    called as (passages, batches, workers, batches done) before the first batch
    and after each. Returns (vectors, how many were embedded)."""
    key = lambda t: hashlib.sha256(
        (MODEL_PINS["weights.npz"] + "\0" + t).encode()
    ).hexdigest()[:32]
    wanted = set(map(key, texts))
    path, memo, owned = None, {}, set()
    if repo_root() is not None:
        path = state_path(name)
        sources = [path, *(state_path(other) for other in reversed(borrow))]
        if name == "find-vectors.npz":
            common = os.path.join(_common_dir_for_git_dir(git_dir()), "lspec", name)
            if common != path:
                sources.append(common)
        for source in sources:
            try:
                if source != path and wanted <= memo.keys():
                    break
                with np.load(source, allow_pickle=False) as z:
                    memo.update(
                        {k: z[k] for k in z.files if k in wanted and k not in memo}
                    )
                    if source == path:
                        owned = set(z.files)
            except (OSError, ValueError, EOFError, zipfile.BadZipFile):
                pass

    def save():
        if not path:
            return
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), suffix=".npz")
            with os.fdopen(fd, "wb") as f:
                np.savez(f, **{k: v for k, v in memo.items() if k in wanted})
            os.replace(tmp, path)
        except OSError:
            pass

    missing = sorted(
        dict.fromkeys(t for t in texts if key(t) not in memo), key=len, reverse=True
    )
    batches = [missing[i : i + FIND_BATCH] for i in range(0, len(missing), FIND_BATCH)]
    workers = find_workers(len(batches)) if folder else 1
    if batches and progress:
        progress(len(missing), len(batches), workers, 0)
    for done, (batch, vectors) in enumerate(
        embed_batches(embedder, batches, folder), 1
    ):
        memo.update(zip(map(key, batch), vectors))
        save()
        if progress:
            progress(len(missing), len(batches), workers, done)
    keep = {key(t): memo[key(t)] for t in texts}
    if not missing and set(keep) != owned:
        save()
    vectors = (
        np.stack([keep[key(t)] for t in texts])
        if texts
        else np.zeros((0, 384), np.float32)
    )
    return vectors, len(missing)


def venv_python():
    """The repository's own virtual environment, the setup the README prefers
    (uv venv): .venv/bin/python, or .venv\\Scripts\\python.exe on Windows."""
    root = repo_root() or os.getcwd()
    for rel_path in ((".venv", "bin", "python"), (".venv", "Scripts", "python.exe")):
        path = os.path.join(root, *rel_path)
        if os.path.isfile(path) and os.path.abspath(path) != os.path.abspath(
            sys.executable
        ):
            return path
    return None


def import_numpy():
    try:
        import numpy

        return numpy
    except ImportError:
        return None


def warm_cache(col):
    """Embed every passage the cache lacks, so find answers at once. Returns
    (passages embedded, seconds), or None when it cannot run here (no numpy,
    a model this tool does not pin, nothing to embed)."""
    files = find_chunks(col)
    np = import_numpy()
    if not files or np is None or model_problems(model_folder()):
        return None
    began = time.time()
    _, embedded = cached_vectors(
        np,
        lambda: Embedder(np, model_folder()),
        [text for _, _, chunks in files.values() for _, text in chunks],
        folder=model_folder(),
        progress=warm_progress,
    )
    took = time.time() - began
    if embedded >= FIND_BATCH:  # a small refresh is mostly model load
        try:
            write_state("find-rate.json", {"seconds_per_passage": took / embedded})
        except Exception:  # outside git, or unwritable: no estimate next time
            pass
    return embedded, took


def warm_progress(passages, batches, workers, done):
    """What start and find --warm show while the index fills: one line, printed
    before the work so a captured run explains its wait and the CPU load, then
    batch progress on a terminal only, overwritten in place."""
    if done == 0:
        try:
            rate = (read_state("find-rate.json") or {}).get("seconds_per_passage")
        except Exception:
            rate = None
        guess = (
            f", about {max(1, round(rate * passages))}s at the last warm's rate"
            if rate
            else ""
        )
        print(
            f"{title('FIND')} — embedding {passages} passage(s) for find's index on "
            f"{workers} process(es){guess}: CPU-heavy until done, then cached",
            flush=True,
        )
    if sys.stderr.isatty():
        end = "\n" if done == batches else ""
        print(
            f"\r  find index: batch {done}/{batches}",
            end=end,
            file=sys.stderr,
            flush=True,
        )


def warm_elsewhere(args):
    """Run the warm step under the repository's .venv when this Python lacks
    numpy: the hooks and a bare `python3` are usually not the venv."""
    venv = venv_python()
    if venv is None:
        return None
    argv = [venv, os.path.abspath(__file__)] + (
        ["--main", args.main] if getattr(args, "main", None) else []
    )
    sys.stdout.flush()
    try:
        subprocess.run(
            argv + ["find", "--warm"], timeout=1800
        )  # prints its own lines, live
    except (OSError, subprocess.SubprocessError):
        pass
    return None


def copy_tool(root, dest):
    """Copy exactly the required set declared by util/required.json, including
    the utilities themselves, so every part travels at one revision. A missing
    required path refuses the copy rather than seeding a partial instance.
    Returns the manifest paths copied."""
    if REQUIRED_TOOLING is None:
        raise ImportRefused(
            "util/required.json is missing or unreadable beside lspec.py; "
            "copy the complete tool set from one live-spec commit"
        )
    copied = []
    tool_dir = tool_root()
    for name in REQUIRED_TOOLING["files"] + REQUIRED_TOOLING["directories"]:
        # The executable, its manifest/utilities, hooks and pinned model all
        # come from the running tool's own revision, as the model always has;
        # the other paths come from the source repository root, as before.
        base = (
            tool_dir
            if name in ("lspec.py", "hooks") or name.startswith("util/")
            else root
        )
        if name == "models":
            base = os.path.dirname(os.path.dirname(model_folder()))
        src = os.path.join(base, *name.split("/"))
        if not os.path.exists(src):
            raise ImportRefused(
                f"required tool path {name} is missing beside {rel(base)}"
            )
        target = os.path.join(dest, *name.split("/"))
        os.makedirs(os.path.dirname(target), exist_ok=True)
        if os.path.isdir(src):
            shutil.copytree(src, target, ignore=shutil.ignore_patterns("__pycache__"))
        else:
            shutil.copy(src, target)
        copied.append(name)
    return copied


def write_agents(dest, main_name):
    """The one instruction file a new instance carries, naming its own main."""
    with open(os.path.join(dest, "AGENTS.md"), "w", encoding="utf-8") as fh:
        fh.write(
            "READ THIS FIRST, BEFORE ANYTHING ELSE, DO NOT SKIP:\n"
            f"run `python3 lspec.py start {main_name}` and follow its output. Read every spec that governs "
            "the work whole: every line, in sequential pages; skipped ranges and search instead of reading "
            "are not a read.\nThis gates every request in this repo — questions and read-only tasks "
            "included. If the request looks answerable without the read, read anyway.\n"
        )


def install_hooks(dest):
    """Link the copied gate hooks into DEST's git hooks directory, relative so
    the repository can move; fall back to a copy where symlinks are refused.
    Returns the names installed."""
    hooks = git(
        "rev-parse",
        "--path-format=absolute",
        "--git-path",
        "hooks",
        cwd=dest,
        check=False,
    ).strip()
    if not hooks:
        return []
    os.makedirs(hooks, exist_ok=True)
    installed = []
    for name in GATE_HOOKS + ("post-commit",):
        src = os.path.join(dest, "hooks", name)
        if not os.path.isfile(src):
            continue
        try:  # a copy may lose the executable bit; git ignores such a hook
            os.chmod(src, os.stat(src).st_mode | 0o111)
        except OSError:
            pass
        target = os.path.join(hooks, name)
        try:
            if os.path.lexists(target):
                os.remove(target)
            os.symlink(os.path.relpath(src, hooks), target)
        except OSError:
            try:
                shutil.copy(src, target)
            except OSError:
                continue
        installed.append(name)
    return installed


def cmd_find(args):
    if os.environ.get("LSPEC_NO_WARM") and args.warm:
        return 0
    if import_numpy() is None and venv_python():  # the README's uv setup: use it
        argv = [venv_python(), os.path.abspath(__file__)] + (
            ["--main", args.main] if args.main else []
        )
        argv += ["find"] + (
            ["--warm"] if args.warm else [args.question, "--top", str(args.top)]
        )
        return subprocess.call(argv)
    col = load(args)
    if args.warm:
        if args.question:
            print("lspec find: --warm takes no QUESTION", file=sys.stderr)
            return 2
        done = warm_cache(col)
        if done and done[0]:
            print(
                f"{title('FIND')} — passage cache current: {done[0]} passage(s) embedded in {done[1]:.1f}s"
            )
        return 0
    if not args.question:
        print("lspec find: QUESTION is required (or --warm)", file=sys.stderr)
        return 2
    print(stamp()[0])
    files = find_chunks(col)
    if not files:
        print(
            f"{title('FIND')} — {rel(col.main)} is the whole collection: no supporting spec to point to"
        )
        return 0
    np = import_numpy()
    if np is None:
        print(NUMPY_HINT, file=sys.stderr)
        return 2
    folder = model_folder()
    problems = model_problems(folder)
    if problems:
        print(
            f"lspec find: the model in {folder} is not the one this lspec.py pins: "
            + "; ".join(problems)
            + ". Copy models/ from the live-spec revision the footer names, beside lspec.py",
            file=sys.stderr,
        )
        return 2
    model = []

    def embedder():  # loaded once, and only if needed
        if not model:
            model.append(Embedder(np, folder))
        return model[0]

    flat = [
        (path, where, text)
        for path, (_, _, chunks) in files.items()
        for where, text in chunks
    ]
    vectors, _ = cached_vectors(
        np,
        embedder,
        [text for _, _, text in flat],
        folder=model_folder(),
        progress=warm_progress,
    )
    scores = vectors @ embedder().embed([args.question])[0]
    best = {}
    for (path, where, text), score in zip(flat, scores):
        best.setdefault(path, []).append((float(score), where, text))
    ranked = sorted(best, key=lambda p: -max(best[p])[0])[: args.top]
    print(
        f"{title('FIND')} — {len(files)} supporting spec(s), {len(flat)} passage(s), ranked by the passage "
        f"that best matches: {args.question}"
    )
    for n, path in enumerate(ranked, 1):
        route, holds, _ = files[path]
        hits = sorted(best[path], reverse=True)[:3]
        print(
            f"  {n}. {rel(path)}  ({hits[0][0]:.2f})\n     route: "
            + " → ".join(f"{rel(p)}#{r}" for p, r in route)
            + "\n     holds: "
            + (holds if len(holds) <= 200 else holds[:197].rstrip() + "...")
        )
        for score, where, text in hits:
            print(
                f"     match {score:.2f} {where}: "
                + (text if len(text) <= 110 else text[:107].rstrip() + "...")
            )
    try:
        write_state(
            "find-last.json",
            {"question": args.question, "files": [repo_rel(p) for p in ranked]},
        )
    except Exception:  # outside git: pick takes a path instead
        pass
    print(
        "A match is a direction, not a load: if a file's matches answer the question, pick it ("
        + cmd(command(col, "pick", "N"))
        + ", N its number above) for the route to it, then read it whole "
        "before acting on it; if none does, main already holds the answer or the collection does not "
        "(live-spec.html#dl-find)."
    )
    return 0


def route_of(col, p):
    """[(parent, split row id), ...] from main down to P."""
    route, (q, r) = [], col.parents[p]
    while q is not None:
        route.insert(0, (q, r))
        q, r = col.parents[q]
    return route


def cmd_pick(args):
    """The route from main to one supporting spec, then its whole read: each
    spec between (its status line) and each split row whole, the depends-on
    edges into the file, and the file added to this request's read items
    (dl-pick)."""
    col = load(args)
    target = args.target
    if target.isdigit():
        try:
            last = read_state("find-last.json") or {}
        except Exception:
            last = {}
        files = last.get("files") or []
        if not 1 <= int(target) <= len(files):
            print(
                f"lspec pick: no result {target} from the last find"
                + (
                    f" (it listed {len(files)})"
                    if files
                    else " in this repository; give a path"
                ),
                file=sys.stderr,
            )
            return 2
        target = files[int(target) - 1]
    p = canon(os.path.join(repo_root() or os.getcwd(), target))
    if p not in col.specs:
        p = canon(target)
    if p not in col.specs:
        print(
            f"lspec pick: {target} is not in {rel(col.main)}'s collection (lspec show --graph lists it)",
            file=sys.stderr,
        )
        return 2
    if p == col.main:
        print(
            f"lspec pick: {rel(p)} is main, read whole before anything else",
            file=sys.stderr,
        )
        return 2
    print(stamp()[0])
    print(f"{title('PICK')} — {rel(p)}, by the route main splits it along:")
    for parent, rid in route_of(col, p):
        spec = col.specs[parent]
        if parent != col.main and "status" in spec.elems:
            print(f"  {rel(parent)}#status: {norm(spec.element('status'))}")
        cells = [
            norm(c)
            for c in re.findall(r"<td\b[^>]*>(.*?)</td>", spec.element(rid), re.S)
        ]
        cells[0:1] = [re.sub(r"^dl-split-\S+\s*", "", cells[0])] if cells else []
        print(f"  {rel(parent)}#{rid}")
        for label, cell in zip(("holds", "rejected", "reason"), cells):
            print(f"    {label}: {cell}")
    inbound = [
        (fp, l, fr) for fp, l, tp, fr in col.depends_on_edges() if tp == p and fp != p
    ]
    if inbound:
        print(
            f"  depends-on into it: "
            + "; ".join(
                f"{addr(fp, l['src'])} -> {addr(p, fr)}" for fp, l, fr in inbound
            )
        )
    recorded = False
    try:
        request = read_state("request.json")
        if request:
            request["picked"] = sorted(set(request.get("picked", [])) | {repo_rel(p)})
            write_state("request.json", request)
            recorded = True
    except Exception:
        pass
    print(
        f"{title('READ')} — {rel(p)} whole before acting on it (live-spec.html#dl-wholeload)"
        + (
            "; the next commit's gate asks for that read."
            if recorded
            else "; no request is open, so the gate does not track it (lspec start opens one)."
        )
    )
    return 0


# =============================================================== imports
# lspec import: copy-based transport between repositories (portability.html
# dl-transport). The unit — one entry file, what its split rows reach, and
# every upstream file those specs link — is fetched at a revision and written
# under imports/<name>/ with upstream's layout intact (dl-importdir); the
# importer's split row records source, revision and settings in one visible
# declaration (<code data-import>); the fetched blob ids go to the manifest
# (lspec/imports.json) the gate's mirror item checks. Nothing here commits.

TOOL_FILES = (
    tuple(REQUIRED_TOOLING["files"] + REQUIRED_TOOLING["directories"])
    if REQUIRED_TOOLING
    else ("lspec.py", "hooks", "models")
)  # upstream's tool copy stays behind (dl-selection); util/required.json names it


class ImportRefused(Exception):
    """A refusal of lspec import, printed to stderr, exit 2."""


def tree_join(base, href):
    """HREF's path part resolved against BASE, a path inside a git tree."""
    path = href.partition("#")[0]
    if not path:
        return None
    return posixpath.normpath(posixpath.join(posixpath.dirname(base), path))


BATCH_ENV = {
    "GIT_TERMINAL_PROMPT": "0",
    "GCM_INTERACTIVE": "never",
    "GIT_SSH_COMMAND": "ssh -o BatchMode=yes -o ConnectTimeout=10",
}


def git_net(*args, cwd, batch=False, timeout=None):
    """git for a network operation; BATCH never prompts for credentials and
    gives up after TIMEOUT seconds (a check at start must not hang)."""
    env = None
    if batch:
        env = {
            **os.environ,
            **{
                k: v
                for k, v in BATCH_ENV.items()
                if k != "GIT_SSH_COMMAND" or "GIT_SSH_COMMAND" not in os.environ
            },
        }
    try:
        r = subprocess.run(
            ["git", *args],
            capture_output=True,
            text=True,
            cwd=cwd,
            check=False,
            env=env,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as e:
        raise RuntimeError(f"no answer within {timeout}s") from e
    if r.returncode:
        raise RuntimeError(r.stderr.strip() or f"git {' '.join(args)} failed")
    return r.stdout


def ancestry_status(ancestor, descendant, cwd):
    """0 when ANCESTOR is an ancestor of DESCENDANT, 1 when not, another git
    failure code when the question cannot be answered; check disabled."""
    return subprocess.run(
        ["git", "merge-base", "--is-ancestor", ancestor, descendant],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    ).returncode


def fetch_upstream(source, rev=None, batch=False, timeout=None):
    """-> (scratch repository holding SOURCE at REV, full sha). REV defaults to
    upstream's HEAD; a sha, tag or branch is fetched directly, or the whole
    of upstream when the server refuses a bare object. BATCH (tracking checks)
    never prompts and stops after TIMEOUT seconds per step."""
    tmp = tempfile.mkdtemp(prefix="lspec-import-")
    git("init", "-q", cwd=tmp)
    src = local_source(source)
    net = lambda *a: git_net(*a, cwd=tmp, batch=batch, timeout=timeout)
    try:
        if rev is None:
            head = net("ls-remote", src, "HEAD").split()
            if not head:
                raise ImportRefused(
                    f"{source}: no HEAD to import (an empty repository?)"
                )
            rev = head[0]
        try:
            net("fetch", "-q", src, rev)
            sha = git("rev-parse", "--verify", "FETCH_HEAD^{commit}", cwd=tmp).strip()
        except RuntimeError:
            net("fetch", "-q", src)
            sha = git(
                "rev-parse",
                "--verify",
                "--quiet",
                f"{rev}^{{commit}}",
                cwd=tmp,
                check=False,
            ).strip()
            if not sha:
                raise ImportRefused(f"{source} has no commit {rev!r}")
    except (RuntimeError, ImportRefused) as e:
        shutil.rmtree(tmp, ignore_errors=True)
        if isinstance(e, ImportRefused):
            raise
        raise ImportRefused(f"cannot fetch {source}: {e}") from e
    return tmp, sha


def upstream_files(tmp, sha):
    """{path: blob oid} of SHA's tree."""
    return {
        n: oid for n, (kind, oid) in tree_listing(tmp, sha).items() if kind == "blob"
    }


def blob_text(tmp, oid):
    return git("cat-file", "blob", oid, cwd=tmp)


def blob_bytes(tmp, oid):
    r = subprocess.run(
        ["git", "cat-file", "blob", oid], cwd=tmp, capture_output=True, check=False
    )
    if r.returncode:
        raise RuntimeError(
            r.stderr.decode(errors="replace").strip() or f"cannot read {oid}"
        )
    return r.stdout


REF_ATTR_RE = re.compile(
    r'\b(?:href|src|poster|data)\s*=\s*(?:"([^"]*)"|\'([^\']*)\')', re.I
)
SRCSET_RE = re.compile(r'\bsrcset\s*=\s*(?:"([^"]*)"|\'([^\']*)\')', re.I)


def resource_refs(raw):
    """Every repository path an element names — <a>, <img>, <link>, <script>,
    <source>, <video>, <object>, srcset entries — fragments kept, URLs and
    bare fragments excluded: what a copy needs beside the spec so nothing it
    embeds or links breaks (dl-selection)."""
    out = []
    for m in REF_ATTR_RE.finditer(raw):
        out.append(html.unescape(m.group(1) if m.group(1) is not None else m.group(2)))
    for m in SRCSET_RE.finditer(raw):
        value = html.unescape(m.group(1) if m.group(1) is not None else m.group(2))
        out += [part.split()[0] for part in value.split(",") if part.split()]
    return [
        r
        for r in out
        if r
        and not r.startswith("#")
        and not is_external(r)
        and not re.match(r"^[A-Za-z][\w+.-]*:", r)
    ]


def select_unit(tmp, sha, entry):
    """The imported unit (dl-selection): ENTRY, every file its split rows reach
    (upstream's own imports included), and every other upstream file those
    spec files link. -> (spec paths in walk order, other linked paths, notes,
    {path: oid}). Upstream's tool copy is never selected."""
    files = upstream_files(tmp, sha)
    if entry not in files:
        raise ImportRefused(f"{entry} is not a file of {sha[:12]}")
    specs, linked, notes, queue = [], set(), [], [entry]
    while queue:
        path = queue.pop(0)
        if path in specs:
            continue
        specs.append(path)
        s = Spec(path, blob_text(tmp, files[path]))
        for rid, row in s.rows("dl-split-"):
            tds = re.findall(r"<td\b[^>]*>(.*?)</td>", row, re.S)
            hrefs = (
                re.findall(r'href="([^"#]+\.html)(?:#[^"]*)?"', tds[0]) if tds else []
            )
            for href in hrefs[:1]:
                child = tree_join(path, href)
                if child in files:
                    queue.append(child)
                else:
                    notes.append(
                        f"{path}: split row {rid} links {href}, absent upstream"
                    )
        for href in resource_refs(
            s.raw
        ):  # a rel=external repository file still travels
            tgt = tree_join(path, href)
            if tgt and tgt in files and tgt not in specs:
                linked.add(tgt)
    linked -= set(specs)
    tool = {
        q
        for q in specs + sorted(linked)
        if q in TOOL_FILES or q.startswith(("hooks/", "models/", "util/"))
    }
    if tool:
        notes.append("left behind, upstream's tool copy: " + ", ".join(sorted(tool)))
    specs = [q for q in specs if q not in tool]
    linked = sorted(q for q in linked if q not in tool)
    return specs, linked, notes, files


def demote_main(text):
    """A melded imported main becomes a supporting spec in place (portability.html
    dl-demote): its status line, conventions, the paragraph declaring commit
    types and the tooling instruction are removed, whatever element holds
    them; everything else — rows, split rows, open items, the directive —
    stays. -> (text, removed labels)."""
    removed = []
    while True:
        found = operating_spans(text)
        if not found:
            return text, removed
        label, a, b = found[0]
        while a > 0 and text[a - 1] in " \t":
            a -= 1
        if text[b : b + 1] == "\n":
            b += 1
        text = text[:a] + text[b:]
        removed.append(label)


OPERATING_PARTS = ("status", "conventions")
# Operating parts are found by what they are, in whatever element holds
# them, and removed only as a block holding nothing else: never a block
# that carries an id'd claim, a heading, a table or rows (dl-demote).
OPERATING_BLOCKS = (
    "p",
    "li",
    "dd",
    "dt",
    "td",
    "th",
    "div",
    "section",
    "blockquote",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
)
COMMIT_TYPES_ATTR_RE = re.compile(
    r"<([A-Za-z][\w-]*)\b[^>]*\sdata-commit-types\b[^>]*>", re.I
)
# The tooling instruction is labelled: "Tooling:", the seed's "Tooling [ADAPT:
# lspec]:", or a resolved "Tooling lspec:" / "Tooling (lspec):". Prose that only
# opens with the word ("Tooling specifics ... are out of scope") is not one.
TOOLING_START_RE = re.compile(
    r"<(p|li|dd|dt|td|div)\b[^>]*>\s*(?:<strong>\s*)?Tooling"
    r"(?:\s*\[[^\]<]*\]|\s*\([^)<]*\)|\s+[\w.-]+)?\s*(?:</strong>\s*)?:",
    re.I,
)
UNSAFE_IN_BLOCK_RE = re.compile(r"\sid\s*=|<(?:h[1-6]|table|tr)\b", re.I)


def element_span(text, start, tag):
    """(start, end) of the TAG element opening at START, nesting counted; a
    list item without its closing tag ends at its next sibling or its list's
    end. None when it never closes."""
    tok = re.compile(rf"<(/?)({tag}|ul|ol)\b[^>]*>", re.I)
    depth, lists = 0, 0
    for m in tok.finditer(text, start):
        closing, name = m[1], m[2].lower()
        if name != tag.lower():
            if tag.lower() == "li" and depth == 1:
                if not closing:
                    lists += 1
                elif lists:
                    lists -= 1
                else:
                    return start, m.start()  # the list ends: the item ends
            continue
        if not closing:
            if tag.lower() == "li" and depth == 1 and not lists and m.start() > start:
                return start, m.start()  # an unclosed item's next sibling
            depth += 1
        else:
            depth -= 1
            if depth == 0:
                return start, m.end()
    return None


def own_block(text, lo, hi):
    """The smallest block in OPERATING_BLOCKS enclosing [LO, HI), if it holds
    nothing but that part (no id'd claim, heading, table or row besides);
    else None."""
    best = None
    for tag in OPERATING_BLOCKS:
        for m in re.finditer(rf"<{tag}\b[^>]*>", text[: lo + 1], re.I):
            span = element_span(text, m.start(), tag)
            if (
                span
                and span[0] <= lo
                and hi <= span[1]
                and (best is None or span[1] - span[0] < best[1] - best[0])
            ):
                best = span
    if best is None:
        return None
    inner = text[best[0] : best[1]]
    head_end = inner.find(">") + 1
    if UNSAFE_IN_BLOCK_RE.search(inner[head_end:]) or re.search(
        r"\sid\s*=", inner[:head_end]
    ):
        return None
    return best


def commit_types_span(text):
    """(start, end) of the commit-type declaration: the tag carrying the
    data-commit-types attribute (a mention in text is not one), widened to
    its own block when that block holds nothing else; else the declaring
    element alone. None when TEXT declares none."""
    m = COMMIT_TYPES_ATTR_RE.search(text)
    if not m:
        return None
    el = element_span(text, m.start(), m[1]) or (m.start(), m.end())
    return own_block(text, el[0], el[1]) or el


def tooling_span(text):
    """(start, end) of the tooling instruction: a block opening with
    Tooling, whatever element holds it, if it holds nothing else."""
    m = TOOLING_START_RE.search(text)
    if not m:
        return None
    span = element_span(text, m.start(), m[1])
    if not span:
        return None
    inner = text[span[0] : span[1]]
    return None if UNSAFE_IN_BLOCK_RE.search(inner) else span


def operating_spans(text):
    """[(label, start, end)] of the operating parts TEXT carries, first in
    document order: the elements id'd status and conventions (any tag), the
    commit-type declaration, the tooling instruction."""
    spec = Spec("operating.html", text)
    out = [
        (f"#{eid}", *spec.elems[eid]) for eid in OPERATING_PARTS if eid in spec.elems
    ]
    for label, span in (
        ("the commit-type declaration", commit_types_span(text)),
        ("the tooling instruction", tooling_span(text)),
    ):
        if span and not any(a <= span[0] < b for _, a, b in out):
            out.append((label, *span))
    return sorted(out, key=lambda x: x[1])


def is_main(spec):
    """SPEC is a main: it declares commit types or carries a bootloader. A
    main is what a melded import demotes (dl-demote)."""
    return bool(commit_type_decls(spec)) or "status" in spec.elems


def local_source(source, root=None):
    """A local upstream as an absolute path, so a later command resolves it
    from anywhere; a URL as given. A relative path recorded before this rule
    is resolved against the repository root."""
    if re.match(r"^[A-Za-z][\w+.-]*://|^[\w.-]+@[\w.-]+:", source):
        return source
    if os.path.isabs(source):
        return posix(canon(source))
    base = root or repo_root() or os.getcwd()
    for cand in (os.path.join(os.getcwd(), source), os.path.join(base, source)):
        if os.path.isdir(cand):
            return posix(canon(cand))
    return source


def import_row(
    name, entry_rel, adopting, rejected, reason, source, sha, edits, version
):
    return (
        f'<tr id="dl-split-{name}"><td><code>dl-split-{name}</code> '
        f'<a href="{entry_rel}">{entry_rel}</a> {html.escape(adopting)}</td>'
        f"<td>{html.escape(rejected)}</td>"
        f"<td>{html.escape(reason)} <code data-import>{html.escape(source)} @ {sha} "
        f"{edits} {version}</code></td></tr>"
    )


def insert_row(main_path, row_html):
    """Place ROW_HTML after main's last decision row, else as the first row of
    the table after the element id=log; refuse when neither exists."""
    with open(main_path, encoding="utf-8") as fh:
        text = fh.read()
    s = Spec(main_path, text)
    rows = s.rows()
    if rows:
        last = rows[-1][0]
        _, end = s.elems[last]
        return text[:end] + "\n" + row_html + text[end:]
    if "log" in s.elems:
        start = s.elems["log"][1]
        m = re.compile(r"<table\b[^>]*>(\s*<tr\b[^>]*>.*?</tr>)?", re.S).search(
            text, start
        )
        if m:
            return text[: m.end()] + "\n" + row_html + text[m.end() :]
    raise ImportRefused(
        f"{rel(main_path)} has no decision log to hold the import row; add "
        f'one (a table after an element id="log") and rerun'
    )


def write_unit(tmp, files, paths, dest, demote=None):
    """Write PATHS from the fetched tree under DEST, upstream's layout kept;
    DEMOTE names the entry to demote. -> ({path: oid} written, removed labels)."""
    written, removed = {}, []
    for path in paths:
        target = os.path.join(dest, *path.split("/"))
        os.makedirs(os.path.dirname(target), exist_ok=True)
        data = blob_bytes(tmp, files[path])
        if path == demote:
            text, removed = demote_main(data.decode("utf-8"))
            data = text.encode("utf-8")
        with open(target, "wb") as fh:
            fh.write(data)
        written[path] = files[path]
    return written, removed


def import_name_ok(name):
    return bool(re.fullmatch(r"[A-Za-z][\w.-]*", name or ""))


def cmd_import(args):
    col = load(args)
    root = repo_root()
    if root is None:
        print("lspec import: not a git checkout", file=sys.stderr)
        return 2
    try:
        if args.update:
            return import_update(col, args)
        return import_new(col, args)
    except ImportRefused as e:
        print(f"lspec import: {e}", file=sys.stderr)
        return 2


def print_selection(sha, specs, linked, notes):
    print(
        f"unit at {sha[:12]}: {len(specs)} spec file(s), {len(linked)} linked file(s)"
    )
    for q in specs:
        print(f"  spec   {q}")
    for q in linked:
        print(f"  linked {q}")
    for n in notes:
        print(f"  {status('note')}: {n}")


def import_new(col, args):
    name, source, entry = args.name, args.source, args.entry
    if not (name and source and entry):
        raise ImportRefused(
            "import takes SOURCE ENTRY --as NAME --edits mirrored|melded "
            "--version pinned|tracking (--update NAME to update one)"
        )
    if not import_name_ok(name):
        raise ImportRefused(f"{name!r}: a name is a word (letters, digits, . _ -)")
    if not args.edits or not args.version:
        raise ImportRefused(
            "the edits setting (--edits mirrored|melded) and the version "
            "setting (--version pinned|tracking) are explicit on every import"
        )
    if not args.adopting or not args.reason:
        raise ImportRefused(
            "--adopting TEXT (the subject or component this unit is) and "
            "--reason TEXT (why it is adopted) fill the split row; the gate "
            "asks the adoption question of the commit"
        )
    if any(r["name"] == name and not r["nested"] for r in col.imports.values()):
        raise ImportRefused(
            f"{name} is already imported (row dl-split-{name}); "
            f"lspec import --update {name}, or another name"
        )
    if f"dl-split-{name}" in col.specs[col.main].elems:
        raise ImportRefused(
            f"{rel(col.main)} already has a row dl-split-{name}; choose another name"
        )
    source = local_source(source)
    dest = os.path.join(os.path.dirname(col.main), IMPORTS_DIR, name)
    if os.path.exists(dest):
        raise ImportRefused(f"{rel(dest)} exists; choose another name or remove it")
    tmp, sha = fetch_upstream(source, args.at)
    try:
        specs, linked, notes, files = select_unit(tmp, sha, entry)
        print_selection(sha, specs, linked, notes)
        if args.dry_run:
            print("dry run: nothing written")
            return 0
        demote = None
        entry_spec = Spec(entry, blob_text(tmp, files[entry]))
        if is_main(entry_spec):
            if args.edits == "melded":
                demote = entry
            else:
                notes.append(
                    f"{entry} is a main: its operating declarations are inert here"
                )
        written, removed = write_unit(tmp, files, specs + linked, dest, demote)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    entry_rel = posix(
        os.path.relpath(
            os.path.join(dest, *entry.split("/")), os.path.dirname(col.main)
        )
    )
    row = import_row(
        name,
        entry_rel,
        args.adopting,
        args.rejected or "TBD",
        args.reason,
        source,
        sha,
        args.edits,
        args.version,
    )
    text = insert_row(col.main, row)
    with open(col.main, "w", encoding="utf-8") as fh:
        fh.write(text)
    forget_status()
    manifest = read_state("imports.json") or {}
    manifest[name] = {
        "source": source,
        "rev": sha,
        "edits": args.edits,
        "version": args.version,
        "entry": entry,
        "files": written,
        "at": now_iso(),
    }
    write_state("imports.json", manifest)
    git("add", "--", repo_rel(dest), repo_rel(col.main), cwd=repo_root())
    print(
        f"written {rel(dest)}/ ({len(written)} file(s)); row dl-split-{name} added to {rel(col.main)}"
    )
    for r in removed:
        print(f"  demoted {entry}: removed {r}")
    if not args.rejected:
        print(
            f"  fill the row's rejected cell (TBD) in {rel(col.main)} before reconcile"
        )
    print(
        "staged, nothing committed; next: "
        + cmd(
            command(
                col,
                "reconcile",
                "--subject",
                f"docs: import {name} ({args.edits}, {args.version})",
            )
        )
    )
    return 0


def rewrite_import_decl(main_path, rid, sha, edits=None, version=None, source=None):
    """Rewrite row RID's data-import declaration with SHA and, when given,
    new settings or source."""
    with open(main_path, encoding="utf-8") as fh:
        text = fh.read()
    s = Spec(main_path, text)
    a, b = s.elems[rid]
    row = text[a:b]
    decl = import_decl(row)
    if not isinstance(decl, dict):
        raise ImportRefused(f"{rid}: no well-formed data-import declaration to update")
    body = (
        f"{html.escape(source or decl['source'])} @ {sha} {edits or decl['edits']} "
        f"{version or decl['version']}"
    )
    new_row, n = IMPORT_RE.subn(
        lambda m: m.group(0).replace(m.group(1), body), row, count=1
    )
    if n != 1:
        raise ImportRefused(f"{rid}: no data-import declaration to update")
    with open(main_path, "w", encoding="utf-8") as fh:
        fh.write(text[:a] + new_row + text[b:])
    forget_status()


def branches_containing(tmp, source, rev):
    """Upstream branch names whose tip contains REV, in the scratch repo TMP.
    The source's branch heads are fetched so each tip can answer ancestry;
    refs/heads/ is stripped from the names."""
    src = local_source(source)
    try:
        listed = git_net("ls-remote", "--heads", src, cwd=tmp)
    except RuntimeError as e:
        raise ImportRefused(f"cannot list upstream branches of {source}: {e}") from e
    heads = []
    for row in listed.splitlines():
        parts = row.split()
        if len(parts) == 2 and parts[1].startswith("refs/heads/"):
            heads.append((parts[0], parts[1][len("refs/heads/") :]))
    if not heads:
        return []
    try:
        git_net(
            "fetch",
            "-q",
            src,
            "+refs/heads/*:refs/remotes/up/*",
            cwd=tmp,
        )
    except RuntimeError:
        for tip, _ in heads:
            try:
                git_net("fetch", "-q", src, tip, cwd=tmp)
            except RuntimeError:
                pass
    return sorted(name for tip, name in heads if ancestry_status(rev, tip, tmp) == 0)


def ensure_implicit_update_descends(tmp, rec, sha):
    """A plain import --update resolves upstream HEAD; refuse it when that
    target does not descend from the mirror revision, naming the branch or
    branches that do, so an update cannot move the mirror onto another line
    or backwards. Explicit --at is the operator's assertion and bypasses this."""
    name, rev, source = rec["name"], rec["rev"], rec["source"]
    src = local_source(source)
    present = (
        subprocess.run(
            ["git", "cat-file", "-e", rev + "^{commit}"],
            cwd=tmp,
            capture_output=True,
            check=False,
        ).returncode
        == 0
    )
    if not present:
        try:
            git_net("fetch", "-q", src, rev, cwd=tmp)
        except RuntimeError as e:
            raise ImportRefused(
                f"{name}: cannot fetch the mirror revision {rev[:12]} from "
                f"{source}: {e}"
            ) from e
    rc = ancestry_status(rev, sha, tmp)
    if rc == 0:
        return
    if rc != 1:
        raise ImportRefused(
            f"{name}: cannot verify whether upstream HEAD {sha[:12]} descends "
            f"from the mirror revision {rev[:12]} (git merge-base exited {rc})"
        )
    branches = branches_containing(tmp, source, rev)
    if not branches:
        raise ImportRefused(
            f"{name}: upstream HEAD {sha[:12]} does not descend from the mirror "
            f"revision {rev[:12]}; no current branch contains the mirror; pass --at REV"
        )
    if len(branches) == 1:
        raise ImportRefused(
            f"{name}: upstream HEAD {sha[:12]} does not descend from the mirror "
            f"revision {rev[:12]}; branch {branches[0]} contains the mirror; "
            f"pass --at BRANCH (here --at {branches[0]})"
        )
    raise ImportRefused(
        f"{name}: upstream HEAD {sha[:12]} does not descend from the mirror "
        f"revision {rev[:12]}; branches {', '.join(branches)} contain the mirror; "
        "pass --at BRANCH to choose one"
    )


def import_update(col, args):
    name = args.update
    rec = next(
        (r for k, r in col.imports.items() if r["name"] == name and not r["nested"]),
        None,
    )
    if rec is None:
        raise ImportRefused(
            f"{name} is not an import of {rel(col.main)}; imports: "
            + (
                ", ".join(
                    sorted(r["name"] for r in col.imports.values() if not r["nested"])
                )
                or "none"
            )
        )
    edits = getattr(args, "edits", None) or rec["edits"]
    version = getattr(args, "version", None) or rec["version"]
    if (edits, version) != (rec["edits"], rec["version"]):
        return import_switch(col, rec, args, edits, version)
    if rec["edits"] == "melded":
        return import_merge(col, rec, args)
    tmp, sha = fetch_upstream(rec["source"], args.at)
    try:
        if rec["edits"] == "mirrored" and args.at is None:
            ensure_implicit_update_descends(tmp, rec, sha)
        entry = posix(os.path.relpath(rec["entry"], rec["dir"]))
        specs, linked, notes, files = select_unit(tmp, sha, entry)
        print_selection(sha, specs, linked, notes)
        if sha == rec["rev"]:
            print(f"{name} is at {sha[:12]} already; nothing to update")
            return 0
        if args.dry_run:
            print("dry run: nothing written")
            return 0
        root = repo_root()
        tracked = git("ls-files", "-z", "--", repo_rel(rec["dir"]), cwd=root).split(
            "\0"
        )
        if any(tracked):
            git("rm", "-r", "-q", "--cached", "--", repo_rel(rec["dir"]), cwd=root)
        shutil.rmtree(rec["dir"], ignore_errors=True)
        written, _ = write_unit(tmp, files, specs + linked, rec["dir"])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    p, rid = rec["row"]
    rewrite_import_decl(p, rid, sha)
    manifest = read_state("imports.json") or {}
    manifest[name] = {
        "source": rec["source"],
        "rev": sha,
        "edits": rec["edits"],
        "version": rec["version"],
        "entry": entry,
        "files": written,
        "at": now_iso(),
    }
    write_state("imports.json", manifest)
    git("add", "-A", "--", repo_rel(rec["dir"]), repo_rel(p), cwd=root)
    print(
        f"{name}: {rec['rev'][:12]} -> {sha[:12]}, {len(written)} file(s) replaced; row {rid} updated"
    )
    print(
        "staged, nothing committed; the gate asks every review the update triggers. Next: "
        + cmd(
            command(col, "reconcile", "--subject", f"docs: update {name} to {sha[:7]}")
        )
    )
    return 0


def import_switch(col, rec, args, edits, version):
    """A settings change (portability.html slots-rules), taken at the recorded
    revision: one move per command, so a switch and an update are two.
    mirrored -> melded owns the copy as it stands and demotes a main;
    melded -> mirrored refetches upstream's bytes, dropping every local edit
    and in-place slot fill (the answers move out to the parameters, which
    the slot gate then requires); a version change rewrites the row only."""
    name = rec["name"]
    if args.at:
        raise ImportRefused(
            "a settings change stays at the recorded revision; take the change, "
            f"then update: lspec import --update {name} --at {args.at}"
        )
    root = repo_root()
    p, rid = rec["row"]
    entry = posix(os.path.relpath(rec["entry"], rec["dir"]))
    manifest = read_state("imports.json") or {}
    note = []
    written = (manifest.get(name) or {}).get("files", {})
    if edits != rec["edits"]:
        tmp, sha = fetch_upstream(rec["source"], rec["rev"])
        try:
            specs, linked, notes, files = select_unit(tmp, sha, entry)
            if args.dry_run:
                print_selection(sha, specs, linked, notes)
                print("dry run: nothing written")
                return 0
            if edits == "mirrored":
                tracked = git(
                    "ls-files", "-z", "--", repo_rel(rec["dir"]), cwd=root
                ).split("\0")
                if any(tracked):
                    git(
                        "rm",
                        "-r",
                        "-q",
                        "--cached",
                        "--",
                        repo_rel(rec["dir"]),
                        cwd=root,
                    )
                shutil.rmtree(rec["dir"], ignore_errors=True)
                written, _ = write_unit(tmp, files, specs + linked, rec["dir"])
                note.append(
                    "local edits and in-place slot fills dropped: upstream's bytes at "
                    f'{sha[:12]} restored; answer each slot in your parameters (rel="resolves")'
                )
            else:
                written = {q: files[q] for q in specs + linked if q in files}
                if is_main(Spec(entry, blob_text(tmp, files[entry]))):
                    with open(rec["entry"], encoding="utf-8") as fh:
                        text, removed = demote_main(fh.read())
                    with open(rec["entry"], "w", encoding="utf-8") as fh:
                        fh.write(text)
                    note += [f"demoted {entry}: removed {r}" for r in removed]
                note.append(
                    "the copy is yours now: fill its slots in place, moving each answer in "
                    "or pointing the slot at its parameter row"
                )
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    rewrite_import_decl(p, rid, rec["rev"], edits=edits, version=version)
    manifest[name] = {
        "source": rec["source"],
        "rev": rec["rev"],
        "edits": edits,
        "version": version,
        "entry": entry,
        "files": written,
        "at": now_iso(),
    }
    write_state("imports.json", manifest)
    git("add", "-A", "--", repo_rel(rec["dir"]), repo_rel(p), cwd=root)
    print(
        f"{name}: {rec['edits']}, {rec['version']} -> {edits}, {version} at {rec['rev'][:12]}; row {rid} updated"
    )
    for n in note:
        print(f"  {n}")
    print(
        "staged, nothing committed; the gate acknowledges the change (updated). Next: "
        + cmd(
            command(
                col, "reconcile", "--subject", f"docs: import {name} {edits}, {version}"
            )
        )
    )
    return 0


def merge_file(local, base, theirs):
    """git merge-file on three byte strings -> (merged bytes, conflicts)."""
    tmp = tempfile.mkdtemp(prefix="lspec-merge-")
    try:
        paths = []
        for n, data in (("local", local), ("base", base), ("theirs", theirs)):
            q = os.path.join(tmp, n)
            with open(q, "wb") as fh:
                fh.write(data)
            paths.append(q)
        r = subprocess.run(
            [
                "git",
                "merge-file",
                "-p",
                "-L",
                "local",
                "-L",
                "base",
                "-L",
                "upstream",
                *paths,
            ],
            capture_output=True,
            check=False,
        )
        if r.returncode < 0:
            raise RuntimeError(
                r.stderr.decode(errors="replace").strip() or "git merge-file failed"
            )
        return r.stdout, r.returncode
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def import_merge(col, rec, args):
    """A melded update (portability.html dl-demote, transport): the recorded base,
    the new revision and the local copy, three-way merged file by file; the
    demotion is applied to base and new first, so an upstream edit to a
    removed operating part never reaches the merge. Conflicts stay in the
    file for hand resolution; the gate refuses their markers."""
    name = rec["name"]
    tmp, sha = fetch_upstream(rec["source"], args.at)
    try:
        try:
            git_net("fetch", "-q", local_source(rec["source"]), rec["rev"], cwd=tmp)
        except RuntimeError as e:
            raise ImportRefused(
                f"the recorded base {rec['rev'][:12]} is not fetchable from "
                f"{rec['source']}: {e}"
            ) from e
        entry = posix(os.path.relpath(rec["entry"], rec["dir"]))
        specs, linked, notes, files = select_unit(tmp, sha, entry)
        print_selection(sha, specs, linked, notes)
        if sha == rec["rev"]:
            print(f"{name} is at {sha[:12]} already; nothing to update")
            return 0
        if args.dry_run:
            print("dry run: nothing written")
            return 0
        base_files = upstream_files(tmp, rec["rev"])
        demote = entry if is_main(Spec(entry, blob_text(tmp, files[entry]))) else None
        try:
            bspecs, blinked, _, _ = select_unit(tmp, rec["rev"], entry)
            before = set(bspecs + blinked)  # the unit as the recorded base defined it
        except ImportRefused:
            before = set()

        def side(table, path):
            if path not in table:
                return None
            data = blob_bytes(tmp, table[path])
            if path == demote:
                data = demote_main(data.decode("utf-8"))[0].encode("utf-8")
            return data

        root = repo_root()
        local_paths = {
            posix(os.path.relpath(os.path.join(dp, f), rec["dir"]))
            for dp, _, fs in os.walk(rec["dir"])
            for f in fs
        }
        written, conflicts, kept, dropped, held = {}, [], [], [], []
        for path in sorted(set(specs + linked) | local_paths):
            target = os.path.join(rec["dir"], *path.split("/"))
            theirs = side(files, path) if path in specs or path in linked else None
            base = side(base_files, path)
            local = None
            if os.path.exists(target):
                with open(target, "rb") as fh:
                    local = fh.read()
            if theirs is None:
                if base is not None and local == base:
                    os.remove(target)
                    dropped.append(path)  # removed upstream, untouched here
                elif local is not None:
                    kept.append(path)  # local work survives
                continue
            if local is None and path in before:
                held.append(path)  # dropped here: stays dropped (dl-selection)
                continue
            if local is None or local == base or base is None and local == theirs:
                out = theirs  # new upstream, or untouched here
            elif base is None:
                out, n = merge_file(local, b"", theirs)
                conflicts += [path] * bool(n)
            else:
                out, n = merge_file(local, base, theirs)
                if n:
                    conflicts.append(path)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with open(target, "wb") as fh:
                fh.write(out)
            written[path] = files[path]
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    p, rid = rec["row"]
    rewrite_import_decl(p, rid, sha)
    manifest = read_state("imports.json") or {}
    manifest[name] = {
        "source": rec["source"],
        "rev": sha,
        "edits": rec["edits"],
        "version": rec["version"],
        "entry": entry,
        "files": written,
        "at": now_iso(),
    }
    write_state("imports.json", manifest)
    git("add", "-A", "--", repo_rel(rec["dir"]), repo_rel(p), cwd=root)
    print(
        f"{name}: {rec['rev'][:12]} -> {sha[:12]} merged into the local copy; row {rid} updated"
    )
    for q in dropped:
        print(f"  removed upstream, untouched here, dropped: {q}")
    for q in kept:
        print(f"  removed upstream, edited here, kept: {q}")
    for q in held:
        print(f"  dropped here, kept dropped: {q}")
    if conflicts:
        print(
            f"  {status('OPEN')} {len(conflicts)} file(s) with conflicts, marked <<<<<<< local / >>>>>>> upstream "
            "— resolve by hand, restage, then reconcile:"
        )
        for q in conflicts:
            print(f"    {q}")
    else:
        print(
            "staged, nothing committed; next: "
            + cmd(
                command(
                    col, "reconcile", "--subject", f"docs: update {name} to {sha[:7]}"
                )
            )
        )
    return 1 if conflicts else 0


# ---- graduation (portability.html dl-graduate, dl-gradproc)


def operating_parts(spec):
    """The operating paragraphs of a main, as markup: status, conventions,
    the one declaring commit types, and the tooling instruction. What
    demotion removes, graduation adds — copied from the parent, whose rules
    the graduate inherits (dl-rule-locality)."""
    # The same finder demotion removes with, so a part counted once is copied
    # once: a conventions paragraph that also declares the commit types (as
    # live-spec.html's does) is one part, not two.
    return [spec.raw[a:b] for _, a, b in operating_spans(spec.raw)]


def footer_comment(raw):
    """The trailing HTML comment an instance carries (attribution, license,
    the live-spec revision: portability.html version-record), or None."""
    m = re.search(r"<!--[^>]*-->\s*$", raw)
    return m.group(0).strip() if m else None


def retarget_local_links(part, parent_href):
    """A part copied out of the parent: its in-page links (#x) meant the
    parent's own ids, so they become PARENT#x, links out the new repository's
    first session settles, not anchors silently missing from the graduate."""
    return re.sub(
        r"""(\bhref=)(["'])#([^"']+)\2""",
        lambda m: f"{m[1]}{m[2]}{parent_href}#{m[3]}{m[2]}",
        part,
    )


def convert_to_main(text, parent, tool_hint, parent_href=None):
    """TEXT, a supporting spec, converted into a main: the parent's operating
    parts inserted after its first heading, the status line reset to slots
    the seeding session fills, and the tooling instruction naming the new
    main. -> (text, notes)."""
    parent_href = parent_href or os.path.basename(str(parent.path))
    parts = operating_parts(parent)
    # The required core paragraphs (dl-seedcore): the parent's, else a slot the
    # seeding session fills, so the graduate never starts failing check.
    if "directive" in parent.elems:
        parts.insert(1, parent.element("directive"))
    else:
        parts.insert(
            1,
            '<p id="directive">Ethos: [ADAPT — the one stance governing every edit].</p>',
        )
    if "conventions" not in parent.elems:
        parts.insert(
            2,
            '<p id="conventions">Conventions: [ADAPT — copy the seed&rsquo;s conventions '
            "paragraph].</p>",
        )
    notes = []
    status = (
        '<p id="status">Status: [ADAPT: forward design | live-system]. Locked: [ADAPT].\n'
        "  Open: [ADAPT]. Top risk: [ADAPT]. This status line is a derived view: re-derive\n"
        "  it whole from the locked list, open table and top-risk source.</p>"
    )
    rest = []
    for part in parts:
        if 'id="status"' in part:
            continue
        part = retarget_local_links(part, parent_href)
        if TOOLING_START_RE.match(part.lstrip()):
            part = re.sub(
                r"lspec\.py start [^\s<]+", f"lspec.py start {tool_hint}", part
            )
        rest.append(part)
    if len(rest) < 3:
        notes.append(
            "the parent carries fewer operating paragraphs than the seed's conventions, "
            "session and tooling: write the missing ones by hand"
        )
    block = "\n".join([status, *rest])
    m = re.search(r"</h1>\s*\n?", text)
    if m:
        text = text[: m.end()] + block + "\n" + text[m.end() :]
    else:
        m = re.search(r"<main\b[^>]*>\s*\n?", text) or re.search(
            r"<body\b[^>]*>\s*\n?", text
        )
        if not m:
            raise ImportRefused(
                "the file has no <h1>, <main> or <body> to place the operating parts after"
            )
        text = text[: m.end()] + block + "\n" + text[m.end() :]
    # Graduation turns a supporting spec into an operating main, so supply any
    # core seed interface the subject file did not already carry. Subject rows
    # are never relabelled as parameters, open items or decisions merely to
    # satisfy these addresses; the seeding session fills the new compartments.
    core = []
    for eid, shape, _, _ in SEED_CORE:
        if shape != "heading" or re.search(
            rf"\bid=[\"']{re.escape(eid)}[\"']", text, re.I
        ):
            continue
        title = {
            "params": "Key Parameters — single source of truth",
            "open": "Open Items",
            "log": "Decision Log",
            "fence": "Out of Scope",
            "record": "Record",
        }[eid]
        core.append(f'<h2 id="{eid}">{title}</h2>')
        if eid == "fence":
            core.append("<p>[ADAPT: non-goals and off-limits critiques]</p>")
        elif eid == "record":
            core.append("<p>Git is the record; no in-file history.</p>")
    if core:
        m = re.search(r"</main\s*>", text, re.I)
        if not m:
            raise ImportRefused(
                "the graduated file has no </main> for its core sections"
            )
        text = text[: m.start()] + "\n".join(core) + "\n" + text[m.start() :]
    # The graduate runs the parent's rules and tool, so it carries the
    # parent's version line, replacing any attribution comment of its own (dl-versionrec).
    foot = footer_comment(parent.raw)
    if foot:
        own = footer_comment(text)
        if own:
            text = text[: text.rstrip().rfind(own)].rstrip("\n")
        text = text.rstrip("\n") + "\n\n" + foot + "\n"
        if not re.search(r"@ [0-9a-f]{7,40}", foot):
            notes.append(
                "the parent's footer names no live-spec revision: set it "
                "(github.com/claybford/live-spec @ COMMIT) in both"
            )
    else:
        notes.append(
            "the parent carries no footer line: write the version line by hand"
        )
    return text, notes


def browse_url(source, commit, path):
    """A web address of PATH at COMMIT in SOURCE's repository, or None when
    SOURCE is a local path or an unknown host."""
    m = re.match(
        r"^(?:https?://(?:[^@/]+@)?|git@)([^/:]+)[/:](.+?)(?:\.git)?/?$", source
    )
    if not m:
        return None
    host, repo = m[1].lower(), m[2]
    if host in ("github.com", "codeberg.org") or "gitea" in host:
        return f"https://{host}/{repo}/blob/{commit}/{path}"
    if "gitlab" in host:
        return f"https://{host}/{repo}/-/blob/{commit}/{path}"
    return None


def links_out(text, dest, name):
    """{target: [passage ids]} for each link in the graduated TEXT whose file
    does not exist in DEST: links into the old parent, which the new
    repository's check refuses until its first session settles them."""
    spec = Spec(name, text)
    out = {}
    for link in spec.links:
        href = link["href"].strip()
        if link.get("rel") == "external" or re.match(
            r"^[A-Za-z][\w+.-]*:|^#|^//", href
        ):
            continue
        file = href.split("#", 1)[0]
        if not file or file == name or os.path.exists(os.path.join(dest, file)):
            continue
        line = text.count("\n", 0, link["off"]) + 1
        where = f"#{link['src']} (line {line})" if link["src"] else f"line {line}"
        out.setdefault(href, []).append(where)
    return out


def print_links_out(found, source, sha):
    """The links a graduate carries out of its new repository, and the ways
    its first session settles each (graduation never decides them)."""
    if not found:
        return
    total = sum(len(v) for v in found.values())
    print(
        f"links out of the new repository: {total} link(s) to {len(found)} target(s); "
        "its check fails on each until its first session settles it:"
    )
    for href in sorted(found):
        print(f"  {href}  from {', '.join(found[href])}")
    first = sorted(found)[0]
    url = browse_url(source, sha, first.split("#", 1)[0])
    back = (
        f'<a rel="external" href="{url}'
        + (f'#{first.split("#", 1)[1]}' if "#" in first else "")
        + '">'
        if url
        else f'rel="external" href="<the parent\'s address at {sha[:12]}>/{first}"'
    )
    print("settle each, passage by passage:")
    print(f"  link back   pinned to the graduated revision, e.g. {back}")
    print(
        "  re-point    to the same content in the new repository, where it came along (the tool, AGENTS.md, this file)"
    )
    print(
        "  restate     in the passage what it relies on, when that is now the graduate's own to keep"
    )
    print(
        "  import      the target, when it is a unit the import rules admit (portability.html#unit-rule)"
    )
    print("  remove      the link, when the passage stands without it")


def graduate_prepare(col, args):
    """Half one: the new repository, seeded from FILE as committed in this
    parent at --at (default HEAD), its file converted into a main, the
    parent's tool and hooks copied, nothing committed."""
    path = canon(args.file)
    if path == col.main or path not in col.specs:
        raise ImportRefused(f"{args.file} is not a supporting spec of {rel(col.main)}")
    if col.imported(path):
        raise ImportRefused(
            f"{args.file} is imported content; graduation is for a supporting spec this repository owns"
        )
    if not args.to:
        raise ImportRefused(
            "--to DIR names the new repository's directory (the tool never invents it)"
        )
    dest = canon(args.to)
    if os.path.exists(dest) and os.listdir(dest):
        raise ImportRefused(f"{args.to} exists and is not empty")
    root = repo_root()
    at = args.at or "HEAD"
    spec = file_at(at, path)
    if spec is None:
        raise ImportRefused(
            f"{rel(path)} is not committed at {at}; graduation starts from committed text"
        )
    name = args.name or os.path.splitext(os.path.basename(path))[0]
    if not import_name_ok(name):
        raise ImportRefused(f"{name!r}: a name is a word (letters, digits, . _ -)")
    text, notes = convert_to_main(
        spec.raw,
        col.specs[col.main],
        os.path.basename(path),
        posix(os.path.relpath(col.main, os.path.dirname(path))),
    )
    os.makedirs(dest, exist_ok=True)
    git("init", "-q", cwd=dest)
    if args.remote:
        git("remote", "add", "origin", args.remote, cwd=dest)
    target = os.path.join(dest, os.path.basename(path))
    with open(target, "w", encoding="utf-8") as fh:
        fh.write(text)
    copy_tool(root, dest)
    installed = install_hooks(dest)
    write_agents(dest, os.path.basename(path))
    git("add", "-A", cwd=dest)
    sha = commit_sha(at, root)
    source = args.remote or posix(dest)
    print(
        f"graduated {rel(path)} as committed at {sha[:12]} into {args.to}/{os.path.basename(path)}, "
        f"converted to a main; the tool (lspec.py, lspec.css, serve.sh, serve.bat, .gitattributes), "
        f"hooks/, models/, util/ and AGENTS.md copied; "
        + (
            f"hooks installed: {', '.join(installed)}; staged, nothing committed"
            if installed
            else "hooks not installed; run python3 lspec.py hook --help; staged, nothing committed"
        )
    )
    for n in notes:
        print(f"  {status('note')}: {n}")
    print_links_out(
        links_out(text, dest, os.path.basename(path)), repo_source(root), sha
    )
    print(
        "next, in the new repository: fill the status line's [ADAPT] slots, settle the links out, then"
    )
    print("  " + cmd(f"python3 lspec.py start {os.path.basename(path)}"))
    print(
        "  "
        + cmd(
            shlex.join(
                [
                    "python3",
                    "lspec.py",
                    "--main",
                    os.path.basename(path),
                    "reconcile",
                    "--subject",
                    f"seed: {name} graduated from {rel(col.main)}",
                    "--body",
                    f"graduated from {posix(root)} @ {sha}",
                ]
            )
        )
        + "  (plus the dependency and seal assessment)"
    )
    print("then, back here, replace ownership in one commit:")
    print(
        "  "
        + cmd(
            command(
                col,
                "graduate",
                "--replace",
                name,
                "--from",
                source,
                "--edits",
                "mirrored|melded",
                "--version",
                "pinned|tracking",
                "--adopting",
                "TEXT",
                "--reason",
                "TEXT",
            )
        )
    )
    return 0


def graduate_replace(col, args):
    """Half two, in the old parent: the former supporting file and its split
    row go, the new main comes in as an import, and every parent-owned link
    into the file is re-pointed at its imported address. One candidate, one
    commit; the gate asks the adoption and every review the moved targets owe."""
    name = args.replace
    if not args.source:
        raise ImportRefused(
            "--from SOURCE names the graduate's repository (URL or path)"
        )
    if not (args.edits and args.version):
        raise ImportRefused(
            "the import's settings are explicit: --edits mirrored|melded --version pinned|tracking"
        )
    if not (args.adopting and args.reason):
        raise ImportRefused("--adopting TEXT and --reason TEXT fill the import row")
    old = next(
        (
            p
            for p in col.specs
            if os.path.splitext(os.path.basename(p))[0] == name and p != col.main
        ),
        None,
    )
    if old is None or old not in col.parents or col.parents[old][0] is None:
        raise ImportRefused(f"no supporting spec named {name} in the collection")
    parent, rid = col.parents[old]
    base = os.path.basename(old)
    tmp, sha = fetch_upstream(args.source, args.at)
    try:
        if base not in upstream_files(tmp, sha):
            raise ImportRefused(
                f"{args.source} @ {sha[:12]} holds no {base}: graduate the file first"
            )
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    root = repo_root()
    # 1. the old split row goes
    with open(parent, encoding="utf-8") as fh:
        ptext = fh.read()
    pspec = Spec(parent, ptext)
    a, b = pspec.elems[rid]
    ptext = ptext[:a] + ptext[b:].lstrip("\n")
    with open(parent, "w", encoding="utf-8") as fh:
        fh.write(ptext)
    forget_status()
    # 2. the file goes
    git("rm", "-q", "--", repo_rel(old), cwd=root)
    # 3. every parent-owned link into it is re-pointed at the import
    touched = {}
    for q in col.specs:
        if q == old or col.imported(q):
            continue
        orel = posix(os.path.relpath(old, os.path.dirname(q)))
        nrel = posix(
            os.path.relpath(
                os.path.join(os.path.dirname(col.main), IMPORTS_DIR, name, base),
                os.path.dirname(q),
            )
        )
        n = rewrite(
            q, [(rf'href="(?:\./)?{re.escape(orel)}(#[^"]*)?"', rf'href="{nrel}\1"')]
        )
        if n:
            touched[q] = n
    # 4. the import
    ns = argparse.Namespace(
        name=name,
        source=local_source(args.source),
        entry=base,
        edits=args.edits,
        version=args.version,
        at=args.at,
        adopting=args.adopting,
        reason=args.reason,
        rejected=args.rejected
        or "Keep it as a supporting spec here (replaced by graduation)",
        dry_run=False,
        update=None,
    )
    col2 = Collection(col.main)
    rc = import_new(col2, ns)
    git("add", "--", *[repo_rel(q) for q in touched], repo_rel(parent), cwd=root)
    print(
        f"ownership replaced: {rel(old)} and {rid} removed; {len(touched)} file(s) re-pointed at "
        f"{IMPORTS_DIR}/{name}/{base}"
    )
    for q, n in touched.items():
        print(f"  {rel(q)}: {n} reference(s)")
    print(
        "the gate asks the adoption and the reviews moved targets owe; a dependency whose target moved "
        "under identical text is confirmed by "
        + cmd(command(col, "review", "CLAIM"))
        + " after the commit"
    )
    return rc


def cmd_graduate(args):
    col = load(args)
    if repo_root() is None:
        print("lspec graduate: not a git checkout", file=sys.stderr)
        return 2
    try:
        if args.replace:
            return graduate_replace(col, args)
        if not args.file:
            raise ImportRefused(
                "graduate FILE --to DIR prepares the new repository; "
                "--replace NAME --from SOURCE replaces ownership here"
            )
        return graduate_prepare(col, args)
    except ImportRefused as e:
        print(f"lspec graduate: {e}", file=sys.stderr)
        return 2


# ---- one-off export (portability.html dl-export)


def repo_source(root):
    """How this repository is named in provenance: its origin URL, else its path."""
    try:
        url = git("remote", "get-url", "origin", cwd=root).strip()
        if url:
            return url
    except RuntimeError:
        pass
    return posix(root)


def table_header(spec, rid):
    """The header row of the table holding row RID, as markup, or ''."""
    start = spec.elems[rid][0]
    tstart = spec.raw.rfind("<table", 0, start)
    if tstart < 0:
        return ""
    m = re.compile(r"<tr\b[^>]*>.*?</tr>", re.S).search(spec.raw, tstart)
    return m.group(0) if m and m.start() < start else ""


def provenance(markup, tag, note):
    """MARKUP with a provenance note inside it: a row's last cell, else before
    the closing tag."""
    stamp = f' <span class="meta">{html.escape(note)}</span>'
    if tag == "tr":
        i = markup.rfind("</td>")
        return markup[:i] + stamp + markup[i:] if i >= 0 else markup + stamp
    i = markup.rfind("</")
    return markup[:i] + stamp + markup[i:] if i > 0 else markup + stamp


def cmd_export(args):
    col = load(args)
    root = repo_root()
    if root is None:
        print("lspec export: not a git checkout", file=sys.stderr)
        return 2
    if not args.ids:
        print(
            "lspec export OUT.html ID [ID ...]: the claims and rows to export (path#id or id)",
            file=sys.stderr,
        )
        return 2
    sha = head_sha()
    if sha is None:
        print(
            "lspec export: no commits; an export carries committed provenance",
            file=sys.stderr,
        )
        return 2
    out_path = canon(os.path.abspath(args.out))
    if out_path.startswith(canon(root) + os.sep):
        print(
            f"lspec export: {args.out} is inside this repository; the source records nothing (dl-export), "
            "so write the export outside it",
            file=sys.stderr,
        )
        return 2
    source = repo_source(root)
    head = {}
    chosen = []
    for ident in args.ids:
        found = None
        for p in col.specs:
            path, _, frag = ident.partition("#")
            if not _:
                path, frag = "", ident
            if path and canon(path) != p and repo_rel(p) != path:
                continue
            if p not in head:
                try:
                    head[p] = file_at("HEAD", p)
                except HistoryUnavailable:
                    head[p] = None
            if head[p] is not None and frag in head[p].elems:
                found = (p, frag)
                break
        if found is None:
            print(
                f"lspec export: {ident} is not a committed element of the collection",
                file=sys.stderr,
            )
            return 2
        chosen.append(found)
    title_ = html.escape(f"Export from {rel(col.main)} @ {sha[:12]}")
    out = [
        "<!DOCTYPE html>",
        '<html lang="en"><head><meta charset="UTF-8">',
        f"<title>{title_}</title>",
        '<link rel="stylesheet" href="https://cdn.jsdelivr.net/gh/claybford/live-spec@639a26d4765b75d7b01baf5c4202aa46b89758c7/lspec.css">',
        "</head><body><main>",
        f'<h1 id="top">{title_}</h1>',
        f'<p id="about">A one-off export (the methodology\'s portability.html): subject-shaped material selected from '
        f"<code>{html.escape(source)}</code> at <code>{sha}</code>, each item carrying its provenance and "
        "keeping its status. No relationship survives it: the recipient places this material in its own "
        "structure through its own gate; links inside it refer to the source collection.</p>",
    ]
    last_header = None
    for p, frag in chosen:
        spec = head[p]
        tag = spec.tags.get(frag)
        note = f"from {source} @ {sha[:12]} ({repo_rel(p)}#{frag})"
        markup = provenance(spec.element(frag), tag, note)
        if tag == "tr":
            header = table_header(spec, frag)
            if last_header is None:
                out.append("<table>")
            elif header != last_header:
                out.append("</table>\n<table>")
            if header and header != last_header:
                out.append(header)
            out.append(markup)
            last_header = header
        else:
            if last_header is not None:
                out.append("</table>")
                last_header = None
            out.append(markup)
    if last_header is not None:
        out.append("</table>")
    out += ["</main></body></html>", ""]
    with open(args.out, "w", encoding="utf-8") as fh:
        fh.write("\n".join(out))
    forget_status()
    print(
        f"exported {len(chosen)} item(s) to {args.out} from {rel(col.main)} @ {sha[:12]}; "
        "this repository records nothing"
    )
    return 0


# ---- copying a main for a new project (portability.html dl-copymain)

COPY_STATUS = (
    '<p id="status">Status: [ADAPT: forward design | live-system]. Locked: [ADAPT].\n'
    "  Open: [ADAPT]. Top risk: [ADAPT]. This status line is a derived view: re-derive\n"
    "  it whole from the locked list, open table and top-risk source.</p>"
)
TOKEN_SEP = r"·|&middot;|&#183;|:|—|&mdash;|–|&ndash;"


def evidence_words(main_spec):
    """(confirmed word, provisional word) the instance's conventions declare
    on the evidence axis ("evidence confirmed(source) / provisional(source)"),
    else the methodology's own."""
    text = norm(main_spec.raw)
    m = re.search(
        r"\bevidence\s+([A-Za-z][\w-]*)\s*(?:\([^)]*\))?\s*/\s*([A-Za-z][\w-]*)",
        text,
        re.I,
    )
    if m and m.group(1).lower() != m.group(2).lower():
        return m.group(1), m.group(2)
    return "confirmed", "provisional"


def masked(raw):
    """Spans the demotion leaves alone: specimens and literal mentions."""
    return [
        m.span()
        for m in re.finditer(
            r'<pre\b[^>]*data-specimen="[^"]*"[^>]*>.*?</pre>'
            r"|<code\b[^>]*\bdata-literal\b[^>]*>.*?</code>",
            raw,
            re.S,
        )
    ]


def demote_evidence(raw, words, prov, note):
    """Every evidence token spelled with one of WORDS, in any case and with
    any separator — confirmed(src), Confirmed (src), confirmed · src,
    confirmed: src, a bare confirmed ending a cell — becomes PROV with NOTE as
    provenance (dl-copymain). -> (text, demoted, [prose occurrences left])."""
    rx = re.compile(
        r"\b("
        + "|".join(map(re.escape, words))
        + r")\b(\s*)(?:(\()|("
        + TOKEN_SEP
        + r")|(?=\s*</t[dh]>))",
        re.I,
    )
    skip = masked(raw)
    out, pos, n = [], 0, 0
    for m in rx.finditer(raw):
        if any(a <= m.start() < b for a, b in skip):
            continue
        word = prov.capitalize() if m.group(1)[0].isupper() else prov
        if m.group(3):
            rep_ = f"{word}{m.group(2)}({note}; "
        elif m.group(4):
            rep_ = f"{word}{m.group(2)}{m.group(4)} {note};"
        else:
            rep_ = f"{word} ({note})"
        out.append(raw[pos : m.start()] + rep_)
        pos = m.end()
        n += 1
    text = "".join(out) + raw[pos:]
    left = [
        m.start()
        for m in re.finditer(
            r"\b(" + "|".join(map(re.escape, words)) + r")\b", text, re.I
        )
        if not any(a <= m.start() < b for a, b in masked(text))
    ]
    return text, n, left


def register_spans(spec, rx_id, phrase):
    """Offset ranges of a named register: an element whose id matches RX_ID,
    or a heading whose text contains PHRASE, to the next heading at its level."""
    spans = []
    for eid in spec.elems:
        if re.fullmatch(rx_id, eid, re.I):
            spans.append(section_span(spec, eid))
    for match in re.finditer(r"<h([1-6])\b[^>]*>(.*?)</h\1>", spec.raw, re.S | re.I):
        if re.search(phrase, norm(match[2]), re.I):
            nxt = re.search(r"<h[1-" + match[1] + r"]\b", spec.raw[match.end() :], re.I)
            spans.append(
                (match.start(), match.end() + nxt.start() if nxt else len(spec.raw))
            )
    return spans


def ruledout_spans(spec):
    return register_spans(
        spec,
        r"(?:ruled[-_]?out|dead[-_]?ends?)(?:[-_](?:register|hypotheses))?",
        r"ruled[- ]out",
    )


def fence_items(spec):
    """The scope fence's items: [(key, text)], an id'd element by its id, an
    un-id'd list item or paragraph by its position (fence~N)."""
    if "fence" not in spec.elems:
        return []
    a, b = section_span(spec, "fence")
    heading_end = spec.elems["fence"][1]
    inner = [(i, v) for i, v in spec.elems.items() if i != "fence" and a <= v[0] < b]
    out = [(i, spec.text(i) or "") for i, _ in sorted(inner, key=lambda x: x[1][0])]
    n = 0
    for m in re.finditer(r"<(li|p)\b[^>]*>(.*?)</\1>", spec.raw[heading_end:b], re.S):
        at = heading_end + m.start()
        if any(s <= at < e for _, (s, e) in inner):
            continue
        n += 1
        out.append((f"fence~{n}", norm(m.group(2))))
    return out


def inherited_rows(spec):
    """{key: {"text", "reopen"}} of every judgment item a copied file carries
    (dl-copymain): decision rows, watch entries, open items, ruled-out and diagnostic
    rows, the directive and each fence item; reopen marks the items that
    settle a question (decisions, fence, directive)."""
    out = {}
    spans = diagnostic_spans(spec) + ruledout_spans(spec)
    opens = set(open_item_rows(spec))
    for eid in spec.elems:
        if spec.tags.get(eid) != "tr":
            continue
        if (
            eid.startswith(("dl-", WATCH_PREFIX))
            or eid in opens
            or any(a <= spec.elems[eid][0] < b for a, b in spans)
        ):
            out[eid] = {"text": spec.text(eid) or "", "reopen": eid.startswith("dl-")}
    if "directive" in spec.elems:
        out["directive"] = {"text": spec.text("directive") or "", "reopen": True}
    for key, text in fence_items(spec):
        out.setdefault(key, {"text": text, "reopen": True})
    return out


def copy_main(col, args):
    """A new repository seeded from this collection's owned files: the status
    line reset to slots, evidence demoted mechanically with provenance,
    seals lifted, and every inherited judgment item recorded for the seed
    gate (inherit items). Nothing committed."""
    root = repo_root()
    if not args.to:
        raise ImportRefused("--to DIR names the new repository's directory")
    dest = canon(args.to)
    if os.path.exists(dest) and os.listdir(dest):
        raise ImportRefused(f"{args.to} exists and is not empty")
    if any(not r["nested"] for r in col.imports.values()):
        raise ImportRefused(
            "this collection has imports; copy the owned files and re-import each unit "
            "in the new project (an import is a relationship, not inherited material)"
        )
    sha = head_sha()
    if sha is None:
        raise ImportRefused("no commits; a copy inherits committed text")
    source = repo_source(root)
    main_head = file_at("HEAD", col.main)
    conf, prov = evidence_words(main_head)
    words = sorted({conf, "confirmed"}, key=str.lower)
    note = f"inherited from {os.path.basename(col.main)} @ {sha[:12]}"
    os.makedirs(dest, exist_ok=True)
    git("init", "-q", cwd=dest)
    rows, demoted, prose = {}, 0, []
    for p in col.specs:
        spec = file_at("HEAD", p)
        if spec is None:
            raise ImportRefused(f"{rel(p)} is not committed")
        text = spec.raw
        if (
            p == col.main and "status" in spec.elems
        ):  # reset first: its tokens go with it
            a, b = spec.elems["status"]
            text = text[:a] + COPY_STATUS + text[b:]
        text, n, left = demote_evidence(text, words, prov, note)
        demoted += n
        text = re.sub(r"\s+data-sealed\b(?:=\"[^\"]*\")?", "", text)
        relp = posix(os.path.relpath(p, os.path.dirname(col.main)))
        if left:
            prose.append(f"{relp}: {len(left)}")
        target = os.path.join(dest, *relp.split("/"))
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with open(target, "w", encoding="utf-8") as fh:
            fh.write(text)
        for key, rec in inherited_rows(spec).items():
            rows[f"{relp}#{key}"] = rec
    # every other repository file the specs link travels too, as with an import
    linked = set()
    for p, spec in col.specs.items():
        for href in resource_refs(spec.raw):
            tgt, _ = resolve(p, href)
            if (
                tgt
                and tgt not in col.specs
                and os.path.isfile(tgt)
                and tgt.startswith(root + os.sep)
                and posix(os.path.relpath(tgt, root)) not in TOOL_FILES
                and not tgt.startswith(
                    tuple(
                        os.path.join(root, d) + os.sep
                        for d in ("hooks", "models", "util")
                    )
                )
            ):
                linked.add(tgt)
    for q in sorted(linked):
        relq = posix(os.path.relpath(q, os.path.dirname(col.main)))
        target = os.path.join(dest, *relq.split("/"))
        os.makedirs(os.path.dirname(target), exist_ok=True)
        shutil.copy(q, target)
    copy_tool(root, dest)
    installed = install_hooks(dest)
    main_name = os.path.basename(col.main)
    write_agents(dest, main_name)
    git("add", "-A", cwd=dest)
    cwd = os.getcwd()
    os.chdir(dest)
    try:
        forget_discovery()
        write_state(
            "copy.json",
            {
                "source": source,
                "rev": sha,
                "main": main_name,
                "rows": rows,
                "at": now_iso(),
            },
        )
    finally:
        os.chdir(cwd)
    print(
        f"copied {len(col.specs)} spec file(s) and {len(linked)} linked file(s) of {rel(col.main)} @ {sha[:12]} "
        f"into {args.to}: status line reset, {demoted} evidence "
        f"token(s) demoted to {prov} with provenance, seals lifted; "
        f"{len(rows)} inherited item(s) recorded for the seed gate; staged, nothing committed"
    )
    if prose:
        print(
            f"  {status('note')}: the word '{conf}' stays where it is prose, not a token ("
            + ", ".join(prose)
            + "): read each, and demote any that is evidence"
        )
    if installed:
        print(f"hooks installed: {', '.join(installed)}")
    else:
        print("hooks not installed; install them with python3 lspec.py hook --help")
    print("next, in the new repository: fill the status line, then")
    print("  " + cmd(f"python3 lspec.py start {main_name}"))
    print(
        "  "
        + cmd(
            shlex.join(
                [
                    "python3",
                    "lspec.py",
                    "--main",
                    main_name,
                    "reconcile",
                    "--subject",
                    "seed: [PROJECT] from " + main_name,
                    "--body",
                    f"copied from {source} @ {sha}",
                ]
            )
        )
        + "  — the gate asks keep / modify / reopen / delete of every inherited row"
    )
    return 0


def cmd_copy(args):
    col = load(args)
    if repo_root() is None:
        print("lspec copy: not a git checkout", file=sys.stderr)
        return 2
    try:
        return copy_main(col, args)
    except ImportRefused as e:
        print(f"lspec copy: {e}", file=sys.stderr)
        return 2


def inherit_items(ctx):
    """The copied-main seed gate (portability.html dl-copymain): one judgment per
    inherited row while the first commit is pending — keep (unchanged),
    modify (changed, its reason checked), reopen (moved to an open item) or
    delete (gone, with the reason); the staged file is the evidence."""
    col = ctx.staged
    out = []
    if ctx.head_state != "unborn":
        return out
    copy = read_state("copy.json")
    if not copy:
        return out
    base = os.path.dirname(col.main)
    for name, rec in sorted(copy.get("rows", {}).items()):
        if isinstance(rec, str):
            rec = {"text": rec, "reopen": True}
        was = rec["text"]
        relp, _, eid = name.partition("#")
        p = canon(os.path.join(base, *relp.split("/")))
        spec = col.specs.get(p)
        if eid.startswith("fence~"):  # an un-id'd fence item: found by its text, or not
            texts = [x for _, x in fence_items(spec)] if spec is not None else []
            now = was if was in texts else None
            state = "unchanged" if now is not None else "edited or removed"
        else:
            now = spec.text(eid) if spec is not None and eid in spec.elems else None
            state = (
                "absent" if now is None else ("unchanged" if now == was else "changed")
            )
        it = item(
            "inherit",
            name,
            f"inherited {name} ({state})",
            False,
            evidence=digest("inherit", name, was, now or ""),
            excerpt=f"{name} as copied: {shorten(was, 300)}\nnow: {shorten(now, 300) if now is not None else '(absent)'}",
            question=f"{name} came from {copy.get('main')} @ {copy.get('rev', '')[:12]}. Is it true as "
            "written for this project (keep, unchanged), true in substance with its "
            "wording or details changed and the rewritten reason already checked (modify, "
            "with what you checked), "
            + (
                "an unsettled question (reopen --ref the open- row it moved to, the item "
                "itself gone), "
                if rec.get("reopen")
                else ""
            )
            + "or inapplicable (delete, the item gone, with why no part of it still guards "
            "against a re-proposal)?",
        )
        it["state"] = state
        it["reopenable"] = bool(rec.get("reopen"))
        out.append(it)
    return out


TRACK_TIMEOUT = 30  # seconds per network step of a tracking check at start


def tracking_notices(col):
    """One record per tracking import: behind by N commits, ahead of upstream
    HEAD, unrelated, up to date, or unreachable; never a block, never a write
    to the collection (portability.html dl-tracking). Each check is kept in
    lspec/tracking.json, transaction state, so serve can say when upstream
    was last looked at.
    -> [{"name", "state", "line"}], state one of behind | ahead | unrelated |
    current | unreachable | unknown."""
    out, seen = [], read_state("tracking.json") or {}
    for key, rec in sorted(col.imports.items()):
        if rec["nested"] or rec["version"] != "tracking":
            continue
        note = {
            "checked": int(time.time()),
            "rev": rec["rev"],
            "upstream": None,
            "behind": None,
            "state": None,
            "error": None,
        }
        seen[rec["name"]] = note
        try:
            tmp, sha = fetch_upstream(rec["source"], batch=True, timeout=TRACK_TIMEOUT)
        except ImportRefused as e:
            note["error"] = str(e)
            note["state"] = "unreachable"
            out.append(
                {
                    "name": rec["name"],
                    "state": "unreachable",
                    "line": f"{rec['name']}: upstream unreachable ({e})",
                }
            )
            continue
        note["upstream"] = sha
        try:
            if sha == rec["rev"]:
                note["behind"] = 0
                note["state"] = "current"
                out.append(
                    {
                        "name": rec["name"],
                        "state": "current",
                        "line": f"{rec['name']}: up to date at {sha[:12]}",
                    }
                )
                continue
            try:
                git_net(
                    "fetch",
                    "-q",
                    local_source(rec["source"]),
                    rec["rev"],
                    cwd=tmp,
                    batch=True,
                    timeout=TRACK_TIMEOUT,
                )
                rec_to_head = ancestry_status(rec["rev"], sha, tmp)
                head_to_rec = ancestry_status(sha, rec["rev"], tmp)
                if rec_to_head == 0:
                    n = int(
                        git(
                            "rev-list", "--count", f"{rec['rev']}..{sha}", cwd=tmp
                        ).strip()
                    )
                    note["behind"] = n
                    note["state"] = "behind"
                    out.append(
                        {
                            "name": rec["name"],
                            "state": "behind",
                            "line": f"{rec['name']}: upstream has {n} new commit(s) since "
                            f"{rec['rev'][:12]}",
                        }
                    )
                elif head_to_rec == 0:
                    n = int(
                        git(
                            "rev-list", "--count", f"{sha}..{rec['rev']}", cwd=tmp
                        ).strip()
                    )
                    note["state"] = "ahead"
                    out.append(
                        {
                            "name": rec["name"],
                            "state": "ahead",
                            "line": f"{rec['name']}: upstream HEAD is behind the mirror; "
                            f"the mirror is {n} commit(s) newer ({sha[:12]} -> "
                            f"{rec['rev'][:12]})",
                        }
                    )
                elif rec_to_head == 1 and head_to_rec == 1:
                    note["state"] = "unrelated"
                    out.append(
                        {
                            "name": rec["name"],
                            "state": "unrelated",
                            "line": f"{rec['name']}: the mirror and upstream HEAD are "
                            f"different lines ({rec['rev'][:12]} vs {sha[:12]})",
                        }
                    )
                else:
                    raise RuntimeError(
                        f"git merge-base --is-ancestor could not classify "
                        f"{rec['rev'][:12]} and {sha[:12]}"
                    )
            except RuntimeError:
                note["state"] = "unknown"
                out.append(
                    {
                        "name": rec["name"],
                        "state": "unknown",
                        "line": f"{rec['name']}: upstream is at {sha[:12]}, "
                        f"the import at {rec['rev'][:12]}",
                    }
                )
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    if seen and repo_root() is not None:
        try:
            write_state("tracking.json", seen)
        except OSError:
            pass
    return out


def updates_report(notices, col, version):
    """Tracking imports behind upstream and a footer revision that differs
    from live-spec's HEAD, as suggestions naming the move; start never applies
    an update or upgrade and never blocks on one (dl-tracking, dl-versioncheck)."""
    lines = [
        (
            n["line"],
            f"consider updating: {command(col, 'import', '--update', n['name'])}",
        )
        for n in notices
        if n["state"] == "behind"
    ]
    if version and version["line"]:
        lines.append((version["line"], f"consider upgrading: {version['update']}"))
    if lines:
        print()
        print(f"{title('OUT OF DATE')} ({len(lines)}):")
        for line, hint in lines:
            print(f"  {line}")
            print(f"  {hint}")
    if version and version["note"]:
        print(f"  {status('note')}: {version['note']}")


def live_version_notice(col):
    """The footer's live-spec revision against live-spec's HEAD: a suggestion,
    never a block, and no pinned setting (portability.html dl-versioncheck).
    A footer with no revision (live-spec itself, or an unresolved seed) checks
    nothing. HEAD alone is compared, so the check never fetches history.
    -> {line, update, note} or None."""
    if os.environ.get("LSPEC_NO_VERSION"):
        return None
    spec = col.specs.get(col.main)
    if spec is None:
        return None
    carried = carried_version(spec.raw)
    if not carried or carried == "source":
        return None
    try:
        head = git_net(
            "ls-remote",
            ATTRIBUTION_URL,
            "HEAD",
            cwd=os.getcwd(),
            batch=True,
            timeout=TRACK_TIMEOUT,
        ).split()
    except (RuntimeError, OSError) as e:
        return {
            "line": None,
            "update": None,
            "note": f"live-spec: upstream unreachable ({e})",
        }
    if not head:
        return {
            "line": None,
            "update": None,
            "note": "live-spec: upstream reported no HEAD",
        }
    seen = head[0]
    if seen.startswith(carried) or carried.startswith(seen):
        return None
    return {
        "line": f"rules and tool: live-spec's HEAD is {seen[:12]}; "
        f"the footer records {carried[:12]}",
        "update": cmd("python3 lspec.py hook --help"),
        "note": None,
    }


def imports_report(col, notices):
    """The imports of MAIN with their settings, for start. Tracking outcomes
    other than behind are notes here; a behind import is recommended by
    updates_report, before this section."""
    tops = [r for r in col.imports.values() if not r["nested"]]
    if not tops:
        return
    print()
    print(f"{title('IMPORTS')} ({len(tops)}):")
    for rec in sorted(tops, key=lambda r: r["name"]):
        nested = [
            r["name"]
            for r in col.imports.values()
            if r["nested"] and r["dir"].startswith(rec["dir"] + os.sep)
        ]
        print(
            f"  {rec['name']}: {rec['edits']}, {rec['version']} — {rec['source']} @ {rec['rev'][:12]}; "
            f"entry {rel(rec['entry'])}"
            + (f"; nested imports: {', '.join(nested)}" if nested else "")
        )
        if rec["edits"] == "mirrored":
            print(
                "    mirrored: never edited here; its watches, open items and defects are upstream's (FYI)"
            )
        else:
            print("    melded: owned here; its obligations are this collection's")
    theirs = [
        (p, i)
        for p, s in col.specs.items()
        if col.mirrored(p)
        for i in open_item_rows(s)
    ]
    if theirs:
        print(
            f"  {status('FYI')} upstream open items in mirrored imports ({len(theirs)}), upstream's to close:"
        )
        for p, i in theirs:
            print(f"    {addr(p, i)}")
    for n in notices:
        if n["state"] != "behind":
            print(f"  {status('note')}: {n['line']}")
    print(
        "  rules: portability.html in the methodology; "
        + cmd("python3 lspec.py import --help")
    )


# ================================================================== main
# The tool's surface is its own output and these help texts (dl-cli): there
# is no reference document to go stale beside them.

HELP = {
    "find": """\
Use it when answering the live question clearly needs more than main holds and
main gives no direction: no split row or link says where to go. It splits every
supporting spec into passages — each id'd element's own text, the text between
them, long ones in overlapping windows of %d words — embeds them, and ranks the
files by the passage that best matches QUESTION. For each file it prints its
route of split rows from main, what its split row says it holds, and its best
matches as path#id with an excerpt. Phrase the question in the spec's own terms.

A match is a direction, not a load. If a file's matches answer the question,
pick it (lspec pick N, N its number in the list) and read it whole before
acting on it (live-spec.html#dl-wholeload); if none does, main already holds
the answer or the collection does not. Scores rank; they do not decide. When
main does point somewhere, follow it.

The model is IBM's granite-embedding-small-english-r2 (Apache-2.0), int8, in
models/ beside lspec.py; this lspec.py pins its checksums and the two travel
together. find needs numpy; every other verb and the hooks need only the
standard library. Preferred setup, a virtual environment managed by uv:
  uv venv && uv pip install numpy
  .venv/bin/python lspec.py find "QUESTION"        (Windows: .venv\\Scripts\\python)
If this Python lacks numpy and the repository has a .venv, find runs under it.

Passage vectors are memoized in .git/lspec/find-vectors.npz (transaction state,
never committed), keyed by the model and each passage's text. start embeds
whatever is missing (about a second per thousand words, once), and the
post-commit hook embeds the passages a commit changed, detached, so a commit
never waits; find --warm does the same by hand. LSPEC_NO_WARM=1 turns warming
off.
"""
    % CHUNK_WORDS,
    "fan-in": """\
Read-only inspection before sequential merges: compare BASE with each WORKER
branch and print, grouped by worker, every changed id'd claim as OLD and NEW
text. Then print the union across all workers of affected depends-on
dependents and derived/status views, with stable path#id refs. The first
worker's change stays in the union even when later workers change other
claims. It reads snapshots only: no edit, merge, network, review answer or
semantic verdict. Use it as an integration worklist; the agent judges each
entry.
""",
    "pick": """\
Use it on the file find pointed to, before reading it. N is its number in the
last find's list (kept in .git/lspec/find-last.json); a path works too. It
prints the route main splits the file along: for each spec between main and
the file, its status line, and each split row on the way whole (what it holds,
what was rejected, why), then the depends-on edges into the file. Main and the
file itself are not printed: both are read whole. Then it adds the file to the
open request's read items, so the next commit's gate asks for that read with
the probe it asks for main's (live-spec.html#dl-pick).
""",
    "lspec": """\
A session: start MAIN, read what it lists whole, edit and stage, reconcile
--subject "type: one transition", answer the checklist (--next / --tick), commit
with `git commit --no-edit` (the hooks write subject and Reconciled: trailers),
finish on a clean tree. Content across repositories (the methodology's
portability.html): import, export, graduate and copy, each with its own --help.
Several sessions at once (board rules prints the operating rules; working
alone needs none of it): start reports the board when there is something to
act on: announced work, claims read from every remote, inherited obligations
and stale submissions. announce --intent --scope --done before editing
alongside others (advisory); claim ID owns a repair, an inherited merge
obligation or an owed review (exclusive, needed while other sessions are
present); submit TASK pushes the branch and records it for the project's own
pull request. For gated PR landing run verify-integration SUBMISSION CANDIDATE
--target REMOTE/BRANCH, then land that exact candidate against that target tip.
land TASK observes ancestry or a reconciled rewrite record. For a squash or
rebase use land --help for the host mapping and durable receipt.
board report|rules|check|wait|state; verify REV checks
commits as landings from the commits alone; hook pre-receive is the server's
check.
Every verb takes --main MAIN before or after the verb;
with a request open, MAIN defaults to the request's. --color auto|always|never
goes before the verb: auto (the default) colors only a terminal, never a pipe,
and respects NO_COLOR and TERM=dumb; the words carry every status, color or
not. Exit status: 0 pass, 1 a failed check or open checklist, 2 unreadable
input, missing evidence or a refused operation.

Subprocess tracing (opt-in): LSPEC_SUBPROCESS_TRACE names a directory. When it
is set, every subprocess this process launches appends one JSON line to a
per-process file lspec-subprocess-PID-HEX.jsonl there. A record names the call
site (call_function, call_line, call_file), argv with URL userinfo redacted,
the resolved executable and its kind (git-launcher, git-binary, other, shell,
unresolved), cwd, wall_seconds, returncode and error. Off by default; a setup
or write failure is ignored and never changes a command's output, return code
or result. The environment is never recorded.

State lives in the per-worktree git directory under lspec/: request.json,
reconcile.json, receipt.json, a random secret, and two caches that are safe to
delete — history.json (review baselines keyed by HEAD) and specs.marshal
(parsed files keyed by blob). It is a cooperative local gate, not a
signature: a shell can forge a token or bypass
hooks, which is deliberate circumvention. Green means the checks ran and the
questions were answered, not that the answers are right.""",
    "start": """\
Opens a request and records its start commit; with a request already open it
reports it (start commit, uncommitted work, recorded answers) instead of
resetting it — if you did not open it in this conversation, ask the user. A
request that opened with nothing owed and has committed, answered and edited
nothing was an observation: the next start closes it and owes no finish. (An
edit reverted before any commit looks the same; the witnessed event's watch
entry is the record.) The output lists every collection file with its size (main's word count
against the last audit and the first commit, named past the %d-word mark:
shown, not capped),
the sealed claims, the depends-on edges, and the obligations: structural
failures, REVIEW OWED, watch entries (expired ones flagged), sealed corrections
awaiting a later session's confirmation, missing or old hooks; a tracking
import behind upstream or a footer revision that differs from live-spec's HEAD
is suggested for update under OUT OF DATE (LSPEC_NO_VERSION=1 skips the
live-spec check); plus one
advisory line, edgeless claims that share a number-with-unit literal. A
shallow clone gets one CLEARANCE UNKNOWN line naming the fetch, no rows. Then
read every listed file whole, in sequential pages, before any commit.

--resume COMMIT: a follow-up in the same conversation with the earlier full
read still in context; COMMIT is the handoff commit finish printed. Shows the
collection's changed lines since then (refuses if COMMIT is not an ancestor or
more than %d lines changed). After compaction, do a full read.

--adopt --reason "TEXT": continue a request another session left open, as this
session, with the user's say-so quoted as the reason. Keeps the request's start
commit, the candidate and the subject; drops the prior session's recorded
answers and receipt and rotates the tokens, so every answer is this session's;
the next commit carries Reconciled: adopted. Refused with --resume or without a
reason. An adopted request is never an observation: it closes through finish.""",
    "reconcile": """\
Use --assess ID to select a claimed inherited review with its current evidence.
This sets a review subject unless --subject is supplied. Answer the checklist,
then use git commit --allow-empty --no-edit when the tree is unchanged.
Evaluates the staged candidate (git's selected index) against HEAD. --subject
and --body are kept until changed. Every run prints the checklist; when nothing
is open it writes the receipt, bound to HEAD, the index, this file, the subject,
the body and the answers. Any later change to the index means rerunning
reconcile, which keeps every answer whose evidence is unchanged.

Mechanical items clear only when the files (or the subject) change:
  request      no request is open for MAIN (run start); --next and --tick wait
               for it, since start discards answers given before it
  structure    a check failure in the staged collection
  subject      no subject; a type outside main's data-commit-types; over %d
               characters (review: excepted); clauses chained with ';'; a seed:
               with no --body (the dependency and seal assessment)
  review       debt outstanding at HEAD, ambiguous history, or a removed or
               redirected dependency of a surviving claim, unless the subject is a
               review: naming the claim or a seed: boundary for its file; a review:
               whose changes touch a claim it does not name; a shallow clone (one
               item, with the fetch to run)
  empty (cell) an added or changed row has an empty or placeholder cell
  provisional  a provisional value or bare status word with no link to what closes it
  caveat       a [WATCH] marker not linking a watch- row; a watch- name no row carries
  watch        a data-watch-until date has passed, or is malformed
  mirror       a staged change to mirrored imported content that lspec import
               did not write (the manifest in lspec/imports.json is the evidence)
  baseline     HEAD or the baseline collection cannot be read
  claim        an inherited merge obligation this candidate answers is not
               claimed by this session (or its claim remote cannot be read):
               lspec claim OBLIGATION --intent T --done T, or wait for its holder
  parallel     merge history cannot be established (a shallow clone, two merge
               bases, a git failure): nothing is assumed owed or cleared

Judgment items are answered one at a time: --next shows the first open item,
its evidence, the question, a token for that item alone and one ready command
per legal answer; --tick TOKEN --answer ANSWER answers it, with --ref ID or
--reason "TEXT" where the answer needs one (reasons: three words or more, not
another item's), then shows the next open item the way --next does, or the
checklist once none is left. Each answer is recorded as a Reconciled: trailer.
  read         main, every edited collection file, and files holding targets of
               their dependencies: read-whole --ref ID, the id directly after the
               probed id in document order; a wrong id moves the probe. One
               look at the file answers it: it prices a skipped read, it does
               not prove a whole one
  reseed       a seed: subject on a file that already has a seed: boundary (its
               review baselines are discarded): reseed --reason
  caveat       an inline "as of <date>": fix the file | quoted --reason |
               historical --reason
  placeholder  an id or text that looks like a placeholder: fix | literal --reason
  empty        a block element with no text: fix | structural --reason
  sealed       a data-sealed claim changed, deleted, renamed, unmarked or dropped:
               decision --ref ROW (a dl- row added or changed here) |
               correction --ref ROW --reason (the existing row the text restores) |
               correction --reason (held until a later session confirms it)
  confirm      a sealed correction a previous request left awaiting:
               confirmed --reason (what you checked) | fix the file
  removed      a decision row removed: replaced --ref ROW | retired --reason
  cause        every fix: commit: established --ref WATCH --reason |
               unverified --ref WATCH | recurrence --ref ROW (diagnostic register)
  watched      every commit but review: and fix:: watched --ref WATCH | none
  decided      every commit but review:: decided --ref ROW | none
  described    each added or changed owned-spec passage (a deleted one is not
               asked): cut a copy of what the repository owns, or pointed --ref
               PASSAGE (existed at HEAD, now shorter, linking its existing
               non-spec artifact) | retained --ref PASSAGE --reason (the
               requirement, constraint, decision, exception or open question it
               carries, recorded for review); acknowledgment is not enough
  import       an import row added: adopted --reason (the whole unit is the
               subject or component adopted); its revision or settings changed:
               updated
  inherit      the seed commit of a copied main, one per inherited row: keep |
               modify --reason | reopen --ref ROW | delete --reason
  derived      one item per affected status line: a changed line takes
               rederived (or consistent --reason when no cited source moved);
               an unchanged line whose exactly cited source moved takes
               rechecked --reason, explaining why its wording still holds;
               unaffected --reason is for an unchanged line with no exactly
               cited moved source. deferred --ref ROW --reason defers to a
               watch/open row added or changed here and naming the line.
               Unaffected is refused when a status element links a changed
               source. Status-view-to-source relationships are checked here,
               not as neighbor items (dl-viewcheck). Open totals and locked-
               decision counts/references fail mechanically first; top-risk
               and other interpretive prose remain semantic
  neighbor     each unchanged claim one hop from a changed one, the status
               line's own links excepted (derived): holds (else fix the
               file). On a dependent of a target this commit changed, holds is the
               review: the trailer Reconciled: reviewed PATH#ID is the edge's
               baseline, as a review: commit would be. If that dependent lies
               outside this session's live announced scope or claimed repair,
               deferred --reason records Reconciled: neighbor PATH#ID deferred
               — REASON instead (never a review); requires a readable board
               and a live scope/claim covering this work, with the dependent
               outside every scope/claim this session owns.
  cross-parent a relationship or status view a merge combines for the first
               time, or an inherited merge obligation the candidate changes,
               with no ordinary item showing its evidence: holds --reason. Where
               a neighbor or derived item already shows it, that answer also
               assesses it; each is recorded as Reconciled: assessment-v1
               PARENTS TREE EVIDENCE ORIGINS. A status line citing a whole
               file counts that file's whole text as its source.
  disposition  at a merge, a change a parent made since the merge base that the
               candidate does not keep: restore it and rerun, or intended --ref
               ID (the passage in the candidate that justifies the loss)
               --reason; recorded as Reconciled: disposition-v1 QID PARENTS TREE
               DIGEST REF. A merge made outside the gate (a host's merge
               button) leaves its dropped changes owed: reconcile --assess ID
               asks one, recorded as Reconciled: inherited-disposition-v1.
               A landing record (land TASK --record) asks what a squash or
               rebase combined and dropped, as at a merge, and records
               Reconciled: landing-v1 SUBMISSION LANDED BEFORE METHOD with its
               landing-event-v1 declarations. Every receipt also names its
               candidate: Reconciled: candidate PARENTS TREE""",
    "finish": """\
Requires a clean working tree. A pending repair held by another session
is reported with its owner and may stay open across an independent handoff.
This session's own tasks are named with their state: announced work stays
active until its owner marks it finished; finished or submitted work keeps
its claim live until land records it in the target.
Unchanged unassigned repairs inherited at start stay visible too. New unowned
repairs, unclear ownership and the session's own outstanding reviews
require resolution or finish --blocked REASON. A blocked handoff records the
reason and closes the request. Incomplete history (a shallow clone) is a
condition, not debt. On a clean tree: the request's commits, the obligations,
accounting questions to answer, the handoff commit and the start --resume
command for a follow-up.""",
    "check": """\
Validates structure: anchors, ids, counts, cell caps, row labels, markers.
The operating main must carry the status, directive, conventions, log and
fence ids; params and record are advised in a note. Any spec holding decision
rows keeps them inside its id=log section, and a supporting one also carries
log and fence; a spec without decision rows needs neither. Mirrored imports
are upstream's. In main's status line, a stated Open count (a number before an
item noun, or before "in" and a collection file; leading none/nothing is zero)
must equal the open items; linked
open items must be all of them; a clause stating no count is not counted.
Locked's none or stated count must match the decision rows, split rows
excluded, and every dl- row it cites must exist. A closed item is history: an
owned row marked <strong>CLOSED</strong> fails until it is deleted.
An instance carrying lspec.py must carry the rest of the tool set beside it —
lspec.css, serve.sh, serve.bat, .gitattributes, hooks/ and find's model; a
missing one fails (the seed's tooling paragraph).
Notes an .html file under main's directory that the collection does not reach;
one that declares its own data-commit-types outside imports/ is a second
operating main and fails (one operating main per repository: remove it, or
import another repository's main under imports/; a HEAD that still carries
one is repaired by an ordinary gated commit). --staged validates the index; --template skips the
[ADAPT]/[PROJECT] gate; --diff BASE and --neighborhood TARGET print neighborhoods;
--clean lists staged, unstaged and untracked files repo-wide (silent, 0 when none).
Hooks do not clone; run check in CI.""",
    "review": """\
Stages the named dependent claims' files and their targets', sets the subject
`review: CLAIM, ...` and commits once the checklist is clear (otherwise prints
it, exit 1; committing later works the same). Refuses (exit 2) a red tree,
unrelated staged changes, a claim that owes nothing (naming the commit that
already reviewed it), and a change in a named file to a claim it does not name.
A target change committed through the gate is normally reviewed there by the
dependent's holds answer; a review: commit is for a dependent that had to
change, or debt from an edit that landed outside the protocol. It is also how
a later session confirms a sealed correction left awaiting: `lspec review
CLAIM` on a clean tree asks the confirm item and commits empty (dl-seal).

What is owed: the target's committed text is compared with the latest review
naming the dependent claim, or with the edge's introduction if unreviewed; a
changed or missing target owes review. The review names claims as
comma-separated path#id. If history is unavailable the debt is UNKNOWN, never
cleared: fetch it (start names the command) or re-review against committed
state with this verb.""",
    "hook": """\
Install all four from the repository root:
  for h in pre-commit prepare-commit-msg commit-msg post-commit; do
    ln -sf ../../hooks/$h .git/hooks/$h; done
copy and graduate install these in the new repository; a seed built by hand
runs the loop above before its first commit.
pre-commit refuses without a receipt matching HEAD, the index and the checker
being committed (`git commit -a` and path-limited commits build a different
index); prepare-commit-msg writes the reconciled subject, body and Reconciled:
trailers, keeps other trailers you pass, and refuses --amend, -c and -C;
commit-msg refuses a message whose subject or trailers differ from the receipt;
post-commit lists files still uncommitted and prints nothing when there are
none. Sources must keep executable modes. Upgrading an instance is one move
from one live-spec commit, rules, tool and stylesheet together: copy that commit's
lspec.py, lspec.css, serve.sh, serve.bat, .gitattributes, hooks/, models/ and util/ and install the hooks; bring every paragraph the instance took from the
seed (status-line instruction, conventions, decisions, session, dependencies,
tooling, open items, record) to that commit's seed text, keeping the
instance's own [ADAPT] answers; give main's directive, conventions, decision
log and scope fence their ids (id=log and id=fence on the existing headings),
and the same two to every supporting spec holding decision rows, each such
spec's rows inside its log; delete every row marked CLOSED in a commit
naming it (a closed item is history, kept by git); set the footer line to that commit with the
attribution copied as it stands there (github.com/claybford/live-spec @ COMMIT.
NAME, YEAR. MIT.); commit under an ordinary type — never seed:, which discards
the review history. A footer naming a commit whose seed text the instance does
not carry misstates its rules.""",
    "mv": """\
Renames a file or an anchor and repairs references, a renamed row's label
and link text citing its id included; the rename and its repairs are staged,
nothing committed. A renamed
dependency target owes a review: its edge's baseline is unknown until a
review: commit names the dependent claim.""",
    "export": """\
A one-off export (the methodology's portability.html): subject-shaped material —
parameter rows, decision rows with their rejected alternatives and reasons,
fence items, any claim — selected by id (path#id, or id) from the committed
collection and written to OUT.html as an ordinary spec-shaped file, each item
carrying `from SOURCE @ COMMIT (path#id)` and keeping its status; rows are
grouped under their tables' headers. No relationship survives: this repository
records and owes nothing, the recipient cannot track or update from it. Select
only material true of the subject, the judgment of pinching off. The recipient
places it in its own structure through its own gate; links inside the export
refer to the source collection and are re-pointed or dropped there.""",
    "copy": """\
Copying a main to start a new project is project-shaped inheritance, not an
import (the methodology's portability.html). copy --to DIR seeds a new repository
from this collection's owned files as committed at HEAD: every confirmed(...)
token becomes provisional(inherited from MAIN @ COMMIT; ...), every data-sealed
is lifted (seals are reassessed at the seed), the status line is reset to
[ADAPT] slots to re-derive whole, the tool (lspec.py, lspec.css, serve.sh, serve.bat, .gitattributes),
hooks/, models/, util/ and AGENTS.md ride along, the four gate hooks installed;
all staged, nothing committed. The first commit is seed: and its gate asks one
judgment per inherited decision row, watch entry, open item, diagnostic row,
fence and directive, against the staged file:
  keep              true as written: the row unchanged
  modify --reason   substance transfers, wording changed, the reason checked
  reopen --ref ROW  unsettled: the row gone, moved to an open- row added here
  delete --reason   does not apply: the row gone; wrong while any part still
                    guards against a re-proposal
A collection with imports is not copied whole: re-import each unit in the new
project. Imports, exports and graduation carry status intact; only a copied
project is demoted.""",
    "graduate": """\
Graduation gives a supporting spec its own operational life (the methodology's
portability.html): it moves into a repository of its own and becomes that
repository's main; the old parent imports it. Two halves, two commits.

graduate FILE --to DIR [--name NAME] [--remote URL] [--at COMMIT]: half one.
DIR is a new repository (the tool asks for it and never invents one; --remote
is recorded as the source when given, else DIR's path). FILE as committed in
this parent at COMMIT (default HEAD) is converted to a main — the parent's
conventions, session and tooling paragraphs inserted after its heading, a
status line of [ADAPT] slots for the seeding session to fill, the parent's
footer carried — with the tool (lspec.py, lspec.css, serve.sh, serve.bat, .gitattributes),
hooks/, models/, util/ and AGENTS.md beside it, the four gate hooks installed, all staged.
Its first commit is a seed: (fresh history: the parent's commits name another
main's gate), whose body names the source: graduated from <repo> @ <commit>.

graduate --replace NAME --from SOURCE --edits E --version V --adopting TEXT
--reason TEXT [--rejected TEXT] [--at REV]: half two, here, once the new
repository has that seed commit. In one candidate the old file and its split
row go, every parent-owned link into it is re-pointed at imports/NAME/, and
the new main is imported (import --help for the settings). The old parent keeps
its file until this commit, so there is no gap. The gate asks the adoption and
the reviews the moved targets owe: a dependency whose target moved under
identical text is confirmed by `lspec review CLAIM` after the commit.""",
    "session": """\
An opt-in, durable brief for one agent's working session across repositories.
Task state only, never design state: an untracked 0600 JSON file under the common
git dir's lspec state, one home and one-hop pointers from participating repos.
Design facts stay in specs and commits; the brief may be stale and is never
evidence for a commit.

The brief records the session token of the worktree that opened it. `start`,
`show`, `note`, `clear` and `link` treat a different worktree, or a linked
repository reading through a pointer, as another session: it may only be told
the brief exists. `show --adopt` reads that other brief explicitly, read-only.

  open   create the brief here (--intent, --done, optional --next and --repo)
  show   print it; --json for the raw file; --adopt to read another session's
  note   append one next action, pending interpretation, change, or repo;
         --refresh re-derives bases and import settings
  link   write a one-hop pointer into another repository and record it
  clear  delete the home brief and the pointers it recorded (home only)
  sync   read-only report of the brief's repositories and imports: branch,
         head, upstream ahead/behind, dirty tree, import tracking state and
         write rules, obligations and mismatches; exits 1 when any needs
         attention, never mutates, fetches, pushes or updates

`start` prints an existing brief in full only where it was opened, and marks
moved bases or import settings stale; elsewhere it says another session's brief
exists. `finish` reports it and never deletes it. `lspec session` alone adds no
state and prints nothing for an ordinary solo start.
""",
    "import": """\
Adopts another repository's subject-shaped content (the methodology's
portability.html). SOURCE is a git URL or local path, ENTRY the unit's entry file in
it; --at REV picks a commit, tag or branch (default: upstream HEAD). The unit
is ENTRY, everything its split rows reach (upstream's own imports included) and
every other upstream file those specs link; upstream's tool (lspec.py, lspec.css,
serve.sh, serve.bat, .gitattributes), hooks/, models/ and util/ stay behind. It is listed, then written under imports/NAME/ with upstream's layout,
and a split row dl-split-NAME is added to MAIN's decision log carrying the
settings in one declaration: <code data-import>SOURCE @ SHA EDITS VERSION</code>.
Both settings are explicit:
  --edits mirrored   the copy is never edited here; its watches, open items,
                     seals and internal defects are upstream's (shown as FYI);
                     its [ADAPT] slots are answered in MAIN's own parameters
  --edits melded     the copy is owned here, every obligation included; an
                     imported main is demoted in place (status line,
                     conventions, commit types and tooling instruction removed)
  --version pinned   stays at SHA until a deliberate --update
  --version tracking start recommends --update when upstream has moved; the
                     verb applies it
--adopting TEXT says what subject or component the unit is (the selection
cell); --reason TEXT why it is adopted (the reason cell); --rejected TEXT the
alternatives (else TBD, which the gate refuses until filled). The result is
staged for one ordinary commit, whose gate asks the adoption question
(adopted --reason): is the whole unit the subject adopted, not a broader
collection taken to reach one part? Take a broader unit never: wait for
upstream to pinch the subject off. --dry-run lists the unit and writes nothing.

Slots: a mirrored unit's [ADAPT] choices are the id'd elements carrying the
marker. Each takes one disposition in MAIN's own files or the commit is
refused: an answer, a claim (normally a parameter row) carrying
<a rel="resolves" href="imports/NAME/FILE#ID"> — also for "does not apply",
with the reason — or an open item, a row id'd open-… linking the slot and
saying what resolves it. A slot answered twice, an answer whose slot upstream
filled or removed, or an answer into melded content (filled in place instead)
are refused too. resolves is a typed edge like depends-on: an update that
changes the slot's text asks the answer's review. start lists every slot.

--update NAME [--at REV]: refetches a mirrored import at REV (default HEAD),
replaces its files and the row's revision, and stages the change for the gate,
which asks every review the changed claims trigger (the dependents' neighbor
items) and acknowledges the update (updated). Without --at, a mirrored update
is refused when the resolved target does not descend from the recorded
revision; the error names the upstream branches that contain the mirror, to
pass as --at. Explicit --at applies the chosen target. A melded update three-way merges
the recorded base, the new revision and the local copy file by file (git
merge-file), the demotion applied to both upstream sides first so an upstream
edit to a removed operating part is dropped, not merged; conflicts stay in the
files between <<<<<<< local and >>>>>>> upstream, and the gate refuses the
markers until they are resolved. The gate's mirror item refuses any staged change
to mirrored content that an import or update did not write: the manifest in
lspec/imports.json (transaction state, deletable: an update rewrites it) holds
the fetched blob ids.""",
    "serve": """\
For people reading the spec: serves the collection at http://127.0.0.1:PORT/
(default %d; this machine only) with a map beside every page, until Ctrl-C.
--open opens main in the default browser; serve.sh and serve.bat beside lspec.py
do that on a double-click, preferring the repository's .venv. Without MAIN, the
main AGENTS.md names is served.
The files are never changed; each page is built as it is requested, so an edit
shows on reload. The map is drawn from the Collection the other verbs use: the
tree of split rows with each import's settings, orphans, files outside the
collection, collection problems, the depends-on edges touching the page, its
external links, and the page's sections with every id'd claim at its place.
When the instance carries lspec.css it is served in place of the page's
stylesheet, offline; a light/dark choice is remembered in the browser. Dotfiles
(.git and kin) and paths outside the instance are refused.

Seeing the map is not a read: a session acts on a spec only after reading the
file whole (live-spec.html#dl-wholeload). Nothing an agent needs is here that
check, show and neighbors do not already print.""",
}


# ---- serve: the collection over http://127.0.0.1 with a map beside each page

SERVE_PORT = 8765
SERVE_ASSET = r"""
<!-- lspec serve: added at serve time; not part of the file on disk -->
<style>
#lsm,#lsm *,#lsm-card,#lsm-card *{box-sizing:border-box}
#lsm{--ink:#1c2321;--muted:#5e6a65;--line:#dce1de;--faint:#eef2ef;--paper:#fbfcfb;--main:#1c6b58;--main-soft:#e2f1ec;--imp:#9a5b00;--imp-soft:#f7eedf;--warn-soft:#fbede5;
  --k-top:#1c2321;--k-term:#2c77ad;--k-principle:#6345bf;--k-decision:#8a968f;--k-split:#1c6b58;--k-watch:#c2410c;--k-open:#c2410c;--k-diag:#b4235a;--k-param:#857414;--k-run:#4e5c7a;--k-rule:#b9c2bd;
  position:fixed;top:0;right:0;bottom:0;width:340px;z-index:50;display:flex;flex-direction:column;
  background:var(--paper);color:var(--ink);border-left:1px solid var(--line);
  font:12.5px/1.45 system-ui,-apple-system,"Segoe UI",sans-serif;overflow:hidden}
#lsm > *{flex:none}#lsm .drawer{border-top:1px solid var(--line);padding:6px 14px}#lsm .drawer .dfold{margin:0}#lsm .drawer.folded .dbody{display:none}
#lsm .dbody{max-height:38vh;overflow-y:auto;margin:4px -14px -6px}#lsm .dbody > .sec{border-bottom:0;border-top:1px solid var(--line)}#lsm .dbody .foot{border-top:1px solid var(--line)}
#lsm .fhead{padding:10px 14px 4px}#lsm .fhead h6{margin:0}#lsm .pane > .sec.file{padding-top:6px}#lsm > .pane{flex:1 1 auto;min-height:0;overflow-y:auto;position:relative}
#lsm .tree{max-height:32vh;overflow-y:auto}
@media (prefers-color-scheme:dark){:root:not([data-theme="light"]) #lsm{--ink:#e6ece9;--muted:#93a19b;--line:#2e3834;--faint:#1f2724;--paper:#181e1b;--main:#55c2a5;--main-soft:#173029;--imp:#e3a848;--imp-soft:#30260f;--warn-soft:#33211a;
  --k-top:#e6ece9;--k-term:#6bb3e6;--k-principle:#a890f2;--k-decision:#7f8d87;--k-split:#55c2a5;--k-watch:#f08a55;--k-open:#f08a55;--k-diag:#eb7aa5;--k-param:#cdbb4a;--k-run:#9daaca;--k-rule:#4a5652}}
:root[data-theme="dark"] #lsm{--ink:#e6ece9;--muted:#93a19b;--line:#2e3834;--faint:#1f2724;--paper:#181e1b;--main:#55c2a5;--main-soft:#173029;--imp:#e3a848;--imp-soft:#30260f;--warn-soft:#33211a;
  --k-top:#e6ece9;--k-term:#6bb3e6;--k-principle:#a890f2;--k-decision:#7f8d87;--k-split:#55c2a5;--k-watch:#f08a55;--k-open:#f08a55;--k-diag:#eb7aa5;--k-param:#cdbb4a;--k-run:#9daaca;--k-rule:#4a5652}
#lsm a{color:inherit;text-decoration:none}
#lsm a::after{content:none!important}
#lsm .hd{padding:12px 14px 10px;border-bottom:1px solid var(--line);display:flex;flex-direction:column;gap:2px}
#lsm .row{display:flex;justify-content:space-between;align-items:center;gap:8px}
#lsm .hd b{font:700 14px system-ui,sans-serif}
#lsm .kv{display:grid;grid-template-columns:auto 1fr;gap:1px 10px;margin:6px 0 2px;font:12px system-ui,sans-serif;align-items:baseline}
#lsm .kv dt{color:var(--muted);margin:0}#lsm .kv dd{margin:0;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
#lsm .kv a{color:var(--ink);text-decoration:none}#lsm .kv a:hover{text-decoration:underline}
#lsm .foot{padding:10px 14px 14px}#lsm .foot .kv{font-size:11px;margin:0;color:var(--muted)}#lsm .foot .kv dd{color:var(--muted)}
#lsm .mono{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:11.5px}
#lsm .muted{color:var(--muted)}
#lsm .theme{display:inline-flex;border:1px solid var(--line);border-radius:6px;overflow:hidden}
#lsm .theme button{background:none;border:0;margin:0;padding:3px 8px;font:500 11px system-ui,sans-serif;color:var(--muted);cursor:pointer;border-radius:0}
#lsm .theme button+button{border-left:1px solid var(--line)}
#lsm .theme button[aria-pressed="true"]{background:var(--ink);color:var(--paper)}
#lsm .sec{padding:10px 14px;border-bottom:1px solid var(--line)}
#lsm h6{margin:0 0 6px;font:600 10.5px system-ui,sans-serif;letter-spacing:.08em;text-transform:uppercase;color:var(--muted)}
#lsm h6.fname{text-transform:none;letter-spacing:0;font:600 12.5px ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;color:var(--ink)}
#lsm h6.fname span{font:400 11px system-ui,sans-serif;color:var(--muted)}
#lsm .tree{list-style:none;margin:0;padding:0;display:flex;flex-direction:column;gap:2px}
#lsm .tree ul{list-style:none;margin:2px 0 0;padding:0 0 0 14px;border-left:1.5px solid var(--main);display:flex;flex-direction:column;gap:2px}
#lsm .n{display:block;padding:4px 7px;border-radius:6px;border:1px solid transparent}
#lsm .n:hover{background:var(--faint)}
#lsm .n.cur{background:var(--main-soft);border-color:var(--main)}
#lsm .n.imp.cur{background:var(--imp-soft);border-color:var(--imp)}
#lsm .n .f{font:600 12px ui-monospace,SFMono-Regular,Menlo,monospace;overflow-wrap:anywhere}
#lsm .n .via{display:block;font:11px ui-monospace,SFMono-Regular,Menlo,monospace;color:var(--main)}
#lsm .n.imp .via{color:var(--imp)}
#lsm .n .cnt{display:block;font-size:11px;color:var(--muted)}
#lsm .n .cnt.behind,#lsm .det .cnt.behind{color:var(--imp);font-weight:600}
#lsm .n .via.behind{color:var(--imp);font-weight:600}
#lsm .nw{position:relative}
#lsm .nw .n{padding-right:86px}
#lsm .more{all:unset;position:absolute;top:4px;right:4px;padding:3px 9px;border:1px solid var(--line);border-radius:5px;cursor:pointer;color:var(--muted);font:500 11px system-ui,sans-serif;white-space:nowrap;background:var(--paper)}
#lsm .more:hover{background:var(--faint);color:var(--ink)}#lsm .more:focus-visible{outline:2px solid var(--main)}
#lsm .det{display:flex;flex-direction:column;padding:2px 7px 6px 8px;margin-left:7px;border-left:1.5px solid var(--imp)}
#lsm .det .cnt{display:block;font-size:11px;color:var(--muted)}
#lsm [hidden]{display:none!important}
#lsm .tag{display:inline-block;font:600 9.5px system-ui,sans-serif;letter-spacing:.06em;text-transform:uppercase;padding:1px 5px;border-radius:4px;margin-left:5px;vertical-align:1px;background:var(--main);color:var(--paper)}
#lsm .tag.imp{background:var(--imp)}
#lsm .tag.sup{background:var(--faint);color:var(--muted)}
#lsm .warn{margin-top:6px;padding:6px 8px;border-radius:6px;background:var(--warn-soft);font-size:11.5px;overflow-wrap:anywhere}
#lsm .warn.imp{background:var(--imp-soft)}
#lsm .warn ul{margin:4px 0 0;padding-left:16px}
#lsm .file{padding-bottom:12px}
#lsm .file h6 span{font-weight:500;letter-spacing:.04em}
#lsm{--r-header:#2c77ad;--r-store:#7c8983;--r-registers:#b7791f;--r-decisions:#2f855a;--r-rules:#6345bf;--r-prose:#b9c2bd}
@media (prefers-color-scheme:dark){:root:not([data-theme="light"]) #lsm{--r-header:#4a90c8;--r-store:#7f8d87;--r-registers:#c9952f;--r-decisions:#3f9e6e;--r-rules:#8f78e6;--r-prose:#4a5652}}
:root[data-theme="dark"] #lsm{--r-header:#4a90c8;--r-store:#7f8d87;--r-registers:#c9952f;--r-decisions:#3f9e6e;--r-rules:#8f78e6;--r-prose:#4a5652}
#lsm .blocks{display:flex;flex-direction:column;gap:5px;position:relative}
#lsm .blocks.gut{padding-left:var(--gw)}
#lsm .blk{all:unset;box-sizing:border-box;display:flex;flex-direction:column;justify-content:flex-start;gap:2px;padding:6px 9px;border-radius:6px;cursor:pointer;overflow:hidden;
  background:color-mix(in srgb,var(--rc) 20%,var(--paper));border:1px solid color-mix(in srgb,var(--rc) 45%,transparent);color:var(--ink);position:relative}
#lsm .blk.prose{background:var(--faint);border-color:var(--line)}
#lsm .blk:hover{background:color-mix(in srgb,var(--rc) 30%,var(--paper))}
#lsm .blk:focus-visible{outline:2px solid var(--ink);outline-offset:1px}
#lsm .blk.on{border-color:var(--ink);box-shadow:inset 3px 0 0 var(--ink)}
#lsm .claims{display:none}
#lsm .blk.open .claims.idlist{display:flex;flex-direction:column;gap:1px;margin:5px -4px 0;position:relative}
#lsm .claims.idlist.gut{padding-left:var(--gw)}
#lsm .ogutter{z-index:5}
#lsm .gutter{position:absolute;left:0;top:0;width:100%;height:100%;overflow:visible;pointer-events:none;z-index:1}
#lsm .gutter path{fill:none;stroke:var(--k-principle);stroke-width:1.4;opacity:.75}
#lsm .gutter .hot path,#lsm .gutter path.hot{stroke-width:2.4;opacity:1}
#lsm .gutter circle{stroke:var(--k-principle);stroke-width:1.4}
#lsm .gutter path.tip{fill:var(--k-principle);stroke:none;opacity:1}#lsm .gutter circle.need{fill:var(--paper)}#lsm .gutter circle.give{fill:var(--k-principle)}
#lsm .stub{position:relative;font:10.5px ui-monospace,SFMono-Regular,Menlo,monospace;color:var(--k-principle);padding:1px 4px 1px var(--gw);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
#lsm .ci{display:grid;grid-template-columns:8px max-content minmax(0,1fr);gap:6px;align-items:center;padding:2px 4px;border-radius:3px;color:var(--ink);text-decoration:none}
#lsm .ci:hover{background:color-mix(in srgb,var(--ink) 8%,transparent)}
#lsm .ci i{width:8px;height:8px;border-radius:2px;display:block}
#lsm .ci.sealed i{outline:1.5px solid var(--ink);outline-offset:0}
#lsm .ci b{font:500 11px ui-monospace,SFMono-Regular,Menlo,monospace!important;white-space:nowrap}
#lsm .ci em{font:11px system-ui,sans-serif;font-style:normal;color:var(--muted);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
#lsm .ci.cur{background:color-mix(in srgb,var(--ink) 14%,transparent)}
#lsm .ci.cur b{font-weight:700!important}
#lsm-card{position:fixed;right:352px;z-index:60;width:min(380px,calc(100vw - 380px));padding:10px 12px;border-radius:8px;pointer-events:none;
  background:var(--paper);color:var(--ink);border:1px solid var(--line);box-shadow:0 8px 28px rgba(0,0,0,.18);font:12.5px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif}
#lsm-card .h{display:flex;align-items:center;gap:7px;margin-bottom:4px;font:600 12px ui-monospace,SFMono-Regular,Menlo,monospace}
#lsm-card .h i{width:9px;height:9px;border-radius:2px;display:block}
#lsm-card .h span{margin-left:auto;font:500 10px system-ui,sans-serif;letter-spacing:.06em;text-transform:uppercase;color:var(--muted)}
#lsm-card .h span.seal{color:var(--paper);background:var(--ink);padding:1px 5px;border-radius:3px;margin-left:4px}
#lsm-card p{margin:0;color:var(--ink)}
#lsm-card .pk{display:grid;grid-template-columns:8px max-content minmax(0,1fr);gap:6px;align-items:center;padding:1px 0}
#lsm-card .pk i{width:8px;height:8px;border-radius:2px;display:block}
#lsm-card .pk.sealed i{outline:1.5px solid var(--ink)}
#lsm-card .pk b{font:500 11px ui-monospace,SFMono-Regular,Menlo,monospace;white-space:nowrap}
#lsm-card .pk em{font:11px system-ui,sans-serif;font-style:normal;color:var(--muted);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
#lsm-card .more{margin-top:4px;font-size:11px;color:var(--muted)}
#lsm-card p+p{margin-top:6px}
#lsm-card p small{display:block;font:600 9.5px system-ui,sans-serif;letter-spacing:.07em;text-transform:uppercase;color:var(--muted);margin-bottom:1px}
#lsm .blk b{font:600 12px ui-monospace,SFMono-Regular,Menlo,monospace;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
#lsm .blk span{font:11px ui-monospace,SFMono-Regular,Menlo,monospace;color:var(--muted);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
#lsm .keys{display:flex;flex-wrap:wrap;gap:3px 10px;margin-top:8px;font-size:10.5px;color:var(--muted)}
#lsm .keys span{display:inline-flex;align-items:center;gap:4px}
#lsm .ekeys{margin-top:4px}#lsm .mk svg{overflow:visible}
#lsm .mk line{stroke:var(--k-principle);stroke-width:1.4}#lsm .mk circle{stroke:var(--k-principle);stroke-width:1.4}
#lsm .mk circle.need{fill:var(--paper)}#lsm .mk circle.give{fill:var(--k-principle)}#lsm .mk path.tip{fill:var(--k-principle)}
#lsm .keys s{width:9px;height:9px;border-radius:2px;display:inline-block;text-decoration:none}
#lsm .list{display:flex;flex-direction:column;gap:3px;max-height:76px;overflow-y:auto}
#lsm .list a{display:grid;grid-template-columns:14px 1fr auto;gap:4px;font:11px ui-monospace,Menlo,monospace;padding:2px 4px;border-radius:4px;overflow-wrap:anywhere}
#lsm .list a:hover{background:var(--faint)}
#lsm .list b{color:var(--k-principle);font-weight:600}
html{padding-right:340px}
#lsm .search{padding:10px 14px;border-bottom:1px solid var(--line);display:flex;flex-direction:column;gap:6px}
#lsm .qrow{display:flex;gap:6px}#lsm .qbox{position:relative;flex:1;min-width:0;display:flex}#lsm .qbox input[type=search]{padding-right:9px}#lsm .qbox.has input[type=search]{padding-right:62px}
#lsm input[type=search]::-webkit-search-cancel-button{display:none}
#lsm .qx{all:unset;display:none;position:absolute;right:4px;top:50%;transform:translateY(-50%);padding:2px 7px;border:1px solid var(--line);border-radius:5px;background:var(--paper);color:var(--muted);font:500 11px system-ui,sans-serif;cursor:pointer;white-space:nowrap}
#lsm .qbox.has .qx{display:block}#lsm .qx:hover{background:var(--faint);color:var(--ink)}#lsm .qx:focus-visible{outline:2px solid var(--main)}
#lsm input[type=search]{flex:1;min-width:0;margin:0;padding:6px 9px;border:1px solid var(--line);border-radius:6px;background:var(--faint);color:var(--ink);font:13px system-ui,sans-serif;outline:none}
#lsm input[type=search]:focus{border-color:var(--main);background:var(--paper)}
#lsm .modes{display:inline-flex;border:1px solid var(--line);border-radius:6px;overflow:hidden;flex:none}
#lsm .modes button{background:none;border:0;margin:0;padding:3px 9px;font:500 11.5px system-ui,sans-serif;color:var(--muted);cursor:pointer;border-radius:0}
#lsm .modes button+button{border-left:1px solid var(--line)}
#lsm .modes button[aria-pressed="true"]{background:var(--main);color:var(--paper)}
#lsm .qmeta{font-size:11px;color:var(--muted)}#lsm .qmeta:empty{display:none}
#lsm .results{list-style:none;margin:0;padding:0;display:flex;flex-direction:column;gap:2px;max-height:34vh;overflow-y:auto}
#lsm .fold{all:unset;box-sizing:border-box;cursor:pointer;display:flex;justify-content:space-between;align-items:center;width:100%;min-height:26px;font:600 10.5px system-ui,sans-serif;letter-spacing:.08em;text-transform:uppercase;color:var(--muted);margin-bottom:6px}
#lsm .fold:focus-visible{outline:2px solid var(--main);outline-offset:2px}
#lsm .fold::after{content:"\2212  collapse";white-space:pre;padding:3px 9px;border:1px solid var(--line);border-radius:5px;background:var(--paper);
  font:500 11px system-ui,sans-serif;letter-spacing:0;text-transform:none;color:var(--muted)}
#lsm .folded .fold::after{content:"+  expand"}
#lsm .fold:hover{color:var(--ink)}#lsm .fold:hover::after{background:var(--faint);color:var(--ink)}
#lsm .folded .tree,#lsm .folded .fold~.cur-only{display:none}#lsm .cur-only{display:none}#lsm .folded .cur-line{display:block}
#lsm .cur-line{display:none;font:600 12px ui-monospace,SFMono-Regular,Menlo,monospace}
#lsm .results:empty{display:none}
#lsm .results a{display:block;padding:5px 7px;border-radius:6px;border:1px solid transparent}
#lsm .results a:hover,#lsm .results a:focus-visible{background:var(--faint);border-color:var(--line);outline:none}
#lsm .results .w{display:flex;justify-content:space-between;gap:6px;font:600 11px ui-monospace,SFMono-Regular,Menlo,monospace;color:var(--main);overflow-wrap:anywhere}
#lsm .results .w span{color:var(--muted);font-weight:400}
#lsm .results .s{display:block;font-size:11.5px;line-height:1.4;color:var(--muted);margin-top:2px;overflow-wrap:anywhere}
#lsm .results mark{background:color-mix(in srgb,var(--k-param) 30%,transparent);color:var(--ink);border-radius:2px;padding:0 1px}
</style>
<aside id="lsm" aria-label="Collection map and search (navigation)"></aside>
<div id="lsm-card" hidden role="tooltip"></div>
<script id="lsm-data" type="application/json">__LSPEC_MAP__</script>
<script>
(function(){
"use strict";
var A=document.getElementById("lsm");
function el(t,c,txt){var e=document.createElement(t);if(c)e.className=c;if(txt!=null)e.textContent=txt;return e;}
function base(u){return u.split("/").pop();}
function ago(s){return s<60?s+"s":s<3600?Math.round(s/60)+"m":s<86400?Math.round(s/3600)+"h":Math.round(s/86400)+"d";}
var D;try{D=JSON.parse(document.getElementById("lsm-data").textContent);}catch(e){D={error:"the map data could not be read ("+e.message+")"};}
var draw=null;

// header: title, basis, theme
var hd=el("div","hd"),r1=el("div","row"),ttl=el("b",null,"Spec navigator");
ttl.title="Navigation only: seeing the map or a search result is not a read of any file.";r1.appendChild(ttl);
var tg=el("span","theme"),saved;try{saved=localStorage.getItem("lspec-theme");}catch(e){}saved=saved||"system";tg.setAttribute("aria-label","Theme");
["system","light","dark"].forEach(function(m){var b=el("button",null,m.charAt(0).toUpperCase()+m.slice(1));b.type="button";b.dataset.m=m;b.setAttribute("aria-pressed",String(m===saved));
  b.addEventListener("click",function(){if(m==="system")delete document.documentElement.dataset.theme;else document.documentElement.dataset.theme=m;
    try{m==="system"?localStorage.removeItem("lspec-theme"):localStorage.setItem("lspec-theme",m);}catch(e){}
    [].forEach.call(tg.children,function(c){c.setAttribute("aria-pressed",String(c.dataset.m===m));});});tg.appendChild(b);});
r1.appendChild(tg);hd.appendChild(r1);
var kv=el("dl","kv"),pair=function(k,v){kv.appendChild(el("dt",null,k));var d=el("dd");d.appendChild(v);kv.appendChild(d);};
var mn=(D.nodes||[]).filter(function(n){return n.role==="main";})[0];
if(mn){var ma=el("a","mono",base(mn.path));ma.href=mn.url;var mc=el("span");mc.appendChild(ma);
  mc.appendChild(el("span","muted"," \u00b7 "+D.nodes.length+" file"+(D.nodes.length===1?"":"s")));pair("Collection",mc);}
if(D.current)pair("Reading",el("span","mono",base(D.current)));
hd.appendChild(kv);
A.appendChild(hd);

// search: exact text, or semantic through find's model, across the whole collection
var sr=el("div","search"),qr=el("div","qrow"),qi=el("input");qi.type="search";qi.id="lsm-q";qi.placeholder="Search the collection  ( / )";qi.setAttribute("aria-label","Search the collection");
var modes=el("span","modes"),mode;try{mode=sessionStorage.getItem("lspec-mode")||localStorage.getItem("lspec-mode");}catch(e){}mode=mode==="semantic"?"semantic":"exact";
[["exact","Exact"],["semantic","Semantic"]].forEach(function(m){var b=el("button",null,m[1]);b.type="button";b.dataset.m=m[0];b.setAttribute("aria-pressed",String(m[0]===mode));
  b.title=m[0]==="exact"?"literal text, any case":"semantic: ranked with the embedding model lspec find uses";
  b.addEventListener("click",function(){mode=m[0];try{localStorage.setItem("lspec-mode",mode);}catch(e){}[].forEach.call(modes.children,function(c){c.setAttribute("aria-pressed",String(c.dataset.m===mode));});run(0);qi.focus();});modes.appendChild(b);});
var qb=el("span","qbox"),qx=el("button","qx","\u00d7 clear");qx.type="button";qx.title="Clear the search (Esc)";qx.setAttribute("aria-label","Clear the search");
qb.appendChild(qi);qb.appendChild(qx);qr.appendChild(modes);qr.appendChild(qb);sr.appendChild(qr);   /* mode first, so clear sits on the right edge with the fold buttons */
function qxSync(){qb.classList.toggle("has",!!qi.value);}   /* the clear button shows while there is a term */
qx.addEventListener("click",function(){qi.value="";run(0);qxSync();qi.focus();});
var qm=el("div","qmeta"),res=el("ul","results");sr.appendChild(qm);sr.appendChild(res);A.appendChild(sr);
var seq=0,tmr=null;
function here(u){return u.split("#")[0]===location.pathname;}
function render(d,q){res.textContent="";
  if(d.error){qm.textContent=d.error;return;}
  var files={};d.results.forEach(function(r){files[r.file]=1;});
  qm.textContent=!q.trim()?"":d.results.length===0?"no match":
    d.mode==="exact"?(d.total+" match"+(d.total===1?"":"es")+" in "+d.results.length+" claim"+(d.results.length===1?"":"s")+", "+Object.keys(files).length+" file"+(Object.keys(files).length===1?"":"s")+(d.results.length>=40?" (first 40)":"")):
    "closest "+d.results.length+", semantic \u00b7 "+d.ms+" ms";
  d.results.forEach(function(r){var li=el("li"),a=el("a");a.href=r.url;
    var w=el("span","w",(here(r.url)?"":base(r.file)+" ")+(r.where?"#"+r.where:"(top)"));if(r.score!=null)w.appendChild(el("span",null,r.score.toFixed(2)));a.appendChild(w);
    var sn=el("span","s");if(r.hit!=null){sn.appendChild(document.createTextNode(r.pre));sn.appendChild(el("mark",null,r.hit));sn.appendChild(document.createTextNode(r.post));}else sn.textContent=r.text;
    a.appendChild(sn);a.addEventListener("click",function(ev){if(here(r.url)&&r.where){ev.preventDefault();location.hash="";location.hash=r.where;}});
    li.appendChild(a);res.appendChild(li);});}
function run(delay){clearTimeout(tmr);var q=qi.value,my=++seq;try{sessionStorage.setItem("lspec-q",q);sessionStorage.setItem("lspec-mode",mode);}catch(e){}
  if(!q.trim()){res.textContent="";qm.textContent="";return;}
  tmr=setTimeout(function(){if(mode==="semantic")qm.textContent="semantic search\u2026";
    fetch("/__lspec/search?mode="+mode+"&q="+encodeURIComponent(q)).then(function(r){return r.json();}).then(function(d){if(my===seq)render(d,q);})
      .catch(function(e){if(my===seq)qm.textContent="search unavailable: "+e.message;});},delay);}
qi.addEventListener("input",function(){qxSync();
  if(mode==="exact"){run(150);return;}            /* exact is cheap: as you type */
  clearTimeout(tmr);seq++;                         /* semantic embeds the query: only on Enter */
  try{sessionStorage.setItem("lspec-q",qi.value);}catch(e){}   /* an emptied box stays empty on the next page */
  if(!qi.value.trim()){res.textContent="";qm.textContent="";return;}
  qm.textContent="press Enter to search semantically";});
qi.addEventListener("keydown",function(ev){if(ev.key==="Enter"){run(0);}if(ev.key==="Escape"){qi.value="";run(0);qxSync();qi.blur();}
  if(ev.key==="ArrowDown"){var f=res.querySelector("a");if(f){ev.preventDefault();f.focus();}}});
res.addEventListener("keydown",function(ev){var a=document.activeElement;if(!a||!res.contains(a))return;var li=a.parentNode;
  if(ev.key==="ArrowDown"&&li.nextSibling){ev.preventDefault();li.nextSibling.firstChild.focus();}
  if(ev.key==="ArrowUp"){ev.preventDefault();li.previousSibling?li.previousSibling.firstChild.focus():qi.focus();}});
document.addEventListener("keydown",function(ev){if(ev.key==="/"&&document.activeElement!==qi&&!/input|textarea|select/i.test(document.activeElement.tagName)){ev.preventDefault();qi.focus();qi.select();}});
try{var prev=sessionStorage.getItem("lspec-q");if(prev){qi.value=prev;run(0);}qxSync();}catch(e){}
if(D.error){var es=el("div","sec");es.appendChild(el("div","warn","Map unavailable: "+D.error));A.appendChild(es);return;}

// collection tree
var sec=el("div","sec"),fold=el("button","fold","Collection");fold.type="button";sec.appendChild(fold);
var folded;try{folded=localStorage.getItem("lspec-tree")==="folded";}catch(e){}
function setFold(f){sec.classList.toggle("folded",f);fold.setAttribute("aria-expanded",String(!f));try{localStorage.setItem("lspec-tree",f?"folded":"open");}catch(e){}if(draw)setTimeout(draw,0);}
fold.addEventListener("click",function(){setFold(!sec.classList.contains("folded"));});
var kids={};D.nodes.forEach(function(n){(kids[n.parent||""]=kids[n.parent||""]||[]).push(n);});
function node(n){var a=el("a","n"+(n.role==="import"?" imp":"")+(n.url===D.current?" cur":""));a.href=n.url;
  a.appendChild(el("span","f",base(n.path)));a.appendChild(el("span","tag"+(n.role==="import"?" imp":n.role==="supporting"?" sup":""),n.role));
  if(n.row)a.appendChild(el("span","via","via "+n.row));
  var det=null;
  if(n.import){var t=n.import.track,behind=t&&!t.error&&t.behind?t.behind:0,
    ts=t&&!t.error?(t.state||(behind?"behind":"current")):(t&&t.error?"unreachable":null);
    var sum=n.import.edits+" \u00b7 "+n.import.version+(n.import.version==="tracking"?(!t?" \u00b7 not checked":t.error?" \u00b7 unreachable":ts==="ahead"?" \u00b7 mirror ahead":ts==="unrelated"?" \u00b7 different lines":behind?" \u00b7 "+behind+" behind":" \u00b7 up to date"):"");
    a.appendChild(el("span","via"+(behind||ts==="ahead"||ts==="unrelated"?" behind":""),sum));
    det=el("div","det");var line=function(txt,cls){det.appendChild(el("span","cnt"+(cls?" "+cls:""),txt));};
    line("from "+n.import.source);line("at "+n.import.rev+(n.import.version==="pinned"?", pinned: never checked upstream":""));
    if(n.import.version==="tracking")line(!t?"upstream not checked since this revision; start checks it":
      t.error?"upstream unreachable "+ago(t.ago)+" ago":ts==="ahead"?"upstream checked "+ago(t.ago)+" ago: upstream HEAD is behind the mirror":
      ts==="unrelated"?"upstream checked "+ago(t.ago)+" ago: mirror and upstream HEAD are different lines":
      "upstream checked "+ago(t.ago)+" ago: "+(behind?behind+" commit"+(behind===1?"":"s")+" behind":"up to date"),behind||ts==="ahead"||ts==="unrelated"?"behind":"");
    var r=n.relation,mine=D.version==="source"?"this live-spec":"this instance's live-spec";
    if(r)line(r.rel==="same"?"same live-spec as "+mine:r.rel==="older"?"live-spec "+r.n+" commit"+(r.n===1?"":"s")+" older than "+mine:
      r.rel==="newer"?"live-spec "+r.n+" commit"+(r.n===1?"":"s")+" newer than "+mine:r.rel==="diverged"?"live-spec diverged from "+mine:
      "live-spec @ "+n.carries+", not in this history",r.rel==="older"||r.rel==="diverged"?"behind":"");}
  var bits=[n.words.toLocaleString()+" words"];if(n.dl)bits.push(n.dl+" decision"+(n.dl===1?"":"s"));if(n.watch)bits.push(n.watch+" watch"+(n.watch===1?"":"es"));if(n.sealed)bits.push(n.sealed+" sealed");
  if(det)det.appendChild(el("span","cnt",bits.join(" \u00b7 ")));else a.appendChild(el("span","cnt",bits.join(" \u00b7 ")));
  if(n.url===D.current)a.setAttribute("aria-current","page");
  if(!det)return a;
  var w=el("div","nw"),tg_=el("button","more","+ details");tg_.type="button";tg_.setAttribute("aria-expanded","false");
  var key="lspec-imp-"+n.path,openD=false;try{openD=sessionStorage.getItem(key)==="1";}catch(e){}
  function setD(o){det.hidden=!o;tg_.textContent=o?"\u2212 details":"+ details";tg_.setAttribute("aria-expanded",String(o));try{sessionStorage.setItem(key,o?"1":"0");}catch(e){}if(draw)setTimeout(draw,0);}
  tg_.addEventListener("click",function(){setD(det.hidden);});setD(openD);
  w.appendChild(a);w.appendChild(tg_);w.appendChild(det);return w;}
function tree(p){var ul=el("ul",p===""?"tree":null);(kids[p]||[]).forEach(function(n){var li=el("li");li.appendChild(node(n));if(kids[n.url])li.appendChild(tree(n.url));ul.appendChild(li);});return ul;}
sec.appendChild(tree(""));
setFold(!!folded);
function warn(label,items,cls){if(!items.length)return;var w=el("div","warn"+(cls?" "+cls:""));w.appendChild(el("strong",null,label));var ul=el("ul");items.forEach(function(t){ul.appendChild(el("li",null,t));});w.appendChild(ul);sec.appendChild(w);}
warn("Collection problems",D.problems);
warn("Orphans: linked, no split row",D.orphans.map(base));
warn("Not in the collection",D.disconnected.map(base));
if(!D.member)sec.appendChild(el("div","warn","This file is not in the collection."));
else if(D.mirrored)sec.appendChild(el("div","warn imp","Mirrored import: never edited here. Its watches and open items are upstream's."));
A.appendChild(sec);

// this file: one block per section, sized by its words, colored by its role
var ROLES=[["header","header"],["store","store"],["registers","registers"],["decisions","decisions"],["rules","rules"],["prose","prose"]];
var total=D.sections.reduce(function(n,s){return n+s.words;},0);
var fs=el("div","sec file"),fh=el("h6","fname",base(D.current)+" ");fh.appendChild(el("span",null,"\u00b7 "+total.toLocaleString()+" words"));fs.appendChild(fh);
var blocks=el("div","blocks");fs.appendChild(blocks);
var keys=el("div","keys");ROLES.forEach(function(r){var s=el("span"),sw=el("s");sw.style.background="var(--r-"+r[0]+")";if(r[0]==="prose")sw.style.background="var(--faint)",sw.style.border="1px solid var(--line)";s.appendChild(sw);s.appendChild(document.createTextNode(r[1]));keys.appendChild(s);});
var ks=el("span"),kq=el("s");kq.style.background="var(--faint)";kq.style.outline="1.5px solid var(--ink)";ks.appendChild(kq);ks.appendChild(document.createTextNode("sealed"));keys.appendChild(ks);
var mk=function(svg,label,t){var sp=el("span","mk");sp.innerHTML='<svg width="12" height="10" viewBox="0 0 12 10" aria-hidden="true">'+svg+'</svg>';sp.appendChild(document.createTextNode(label));if(t)sp.title=t;return sp;};
var ek=el("div","keys ekeys");
ek.appendChild(mk('<line x1="0" y1="5" x2="12" y2="5"/><circle class="need" cx="6" cy="5" r="2.8"/>',"depends","the claim whose review a change to its target owes"));
ek.appendChild(mk('<line x1="0" y1="5" x2="12" y2="5"/><circle class="give" cx="6" cy="5" r="2.8"/>',"depended on","the claim depended on"));
ek.appendChild(mk('<line x1="6" y1="10" x2="6" y2="3"/><path class="tip" d="M2.5 5.5 L6 0.5 L9.5 5.5 Z"/>',"other file","the edge continues into another file of the folded tree"));

fs.appendChild(keys);fs.appendChild(ek);A.appendChild(fs);

function list(title,rows){if(!rows.length)return;var s=el("div","sec");s.appendChild(el("h6",null,title));var box=el("div","list");rows.forEach(function(r){var a=el("a");a.href=r.href;if(r.ext){a.target="_blank";a.rel="noopener";}
  a.appendChild(el("b",null,r.mark));a.appendChild(el("span",null,r.text));a.appendChild(el("span","muted",r.n||""));if(r.title)a.title=r.title;box.appendChild(a);});s.appendChild(box);A.appendChild(s);return s;}
var outSec=list("Outside this collection",D.externals.map(function(x){return {href:x[0],ext:true,mark:"↗",text:(function(u){var m=u.replace(/^https?:\/\//,"").split("/");return m.length>3?m[0]+"/"+m[1]+"/"+m[2]+"/\u2026/"+m[m.length-1]:m.join("/");})(x[0]),title:x[0],n:x[1]>1?"×"+x[1]:""};}));
var ft=el("div","foot"),fkv=el("dl","kv");   /* where this view came from: the live-spec revision and the commit served */
var fpair=function(k,v){fkv.appendChild(el("dt",null,k));var d=el("dd");d.appendChild(v);fkv.appendChild(d);};
if(D.version){var vv=el("span","mono",D.version==="source"?"source (this repository)":D.version);
  vv.title=D.version==="source"?"this repository is live-spec itself":"the live-spec revision this instance's rules and tool were copied from (main's footer)";fpair("live-spec",vv);}
if(D.basis)fpair("Basis",el("span","mono",D.basis));
ft.appendChild(fkv);if(fkv.children.length)A.appendChild(ft);

// sections from the server; scroll position from the page
function pageY(n){return n.getBoundingClientRect().top+window.scrollY;}
var heads=[].slice.call(document.querySelectorAll("main h2, main h4")).filter(function(h){return !h.closest("pre")&&!A.contains(h)&&(h.tagName==="H2"||!h.closest("section"));});
var P=el("div","pane");while(sec.nextSibling)P.appendChild(sec.nextSibling);A.appendChild(P);
/* links outside the collection and where this view came from: a drawer at the foot, folded by default */
var dr=el("div","drawer"),db=el("div","dbody"),dt=el("button","fold dfold");dt.type="button";
var nOut=(D.externals||[]).reduce(function(n,x){return n+1;},0);
dt.appendChild(el("span",null,(nOut?"Outside links ("+nOut+") \u00b7 ":"")+"version"));
if(outSec)db.appendChild(outSec);if(ft.parentNode)db.appendChild(ft);dr.appendChild(dt);dr.appendChild(db);A.appendChild(dr);
function setDr(o){dr.classList.toggle("folded",!o);dt.setAttribute("aria-expanded",String(o));try{localStorage.setItem("lspec-drawer",o?"open":"folded");}catch(e){}if(draw)setTimeout(draw,0);}
dt.addEventListener("click",function(){setDr(dr.classList.contains("folded"));});
var drS;try{drS=localStorage.getItem("lspec-drawer");}catch(e){}setDr(drS==="open");
var fhw=el("div","fhead");fhw.appendChild(fh);A.insertBefore(fhw,P);   /* the file's name stays above its scrolling map */   /* header, search and tree stay; this file's map scrolls */
var CARD=document.getElementById("lsm-card");A.appendChild(CARD);var KINDNAME={top:"header",term:"term",principle:"principle",decision:"decision",split:"split row",watch:"watch",open:"open item",diag:"diagnostic",param:"parameter",run:"run",rule:"rule"};
function card(c,anchor){CARD.textContent="";var h=el("div","h"),sq=el("i");sq.style.background="var(--r-"+c.r+")";h.appendChild(sq);h.appendChild(document.createTextNode(c.id));
  h.appendChild(el("span",null,KINDNAME[c.k]||c.k));if(c.sealed)h.appendChild(el("span","seal","sealed"));CARD.appendChild(h);
  if(c.cells&&c.cells.length>1)c.cells.forEach(function(x){if(!x[1])return;var p=el("p");if(x[0])p.appendChild(el("small",null,x[0]));p.appendChild(document.createTextNode(x[1]));CARD.appendChild(p);});
  else CARD.appendChild(el("p",null,c.t||c.s));
  CARD.hidden=false;var r=anchor.getBoundingClientRect(),ch=CARD.offsetHeight;CARD.style.top=Math.max(8,Math.min(window.innerHeight-ch-8,r.top+r.height/2-ch/2))+"px";}
function uncard(){CARD.hidden=true;}
var PEEK=18;
function peek(z){var s=z.s;CARD.textContent="";var h=el("div","h"),sq=el("i");sq.style.background="var(--r-"+s.role+")";h.appendChild(sq);
  h.appendChild(document.createTextNode(s.t.replace(/\s+[\u2014\u2013]\s.*$/,"")));h.appendChild(el("span",null,s.role+" \u00b7 "+s.words.toLocaleString()+" w"));CARD.appendChild(h);
  s.claims.slice(0,PEEK).forEach(function(c){var r=el("div","pk"+(c.sealed?" sealed":"")),q=el("i");q.style.background="var(--r-"+c.r+")";
    r.appendChild(q);r.appendChild(el("b",null,c.id));r.appendChild(el("em",null,c.s.replace(/^P\d+ \u00b7 /,"")));CARD.appendChild(r);});
  if(s.claims.length>PEEK)CARD.appendChild(el("div","more","+ "+(s.claims.length-PEEK)+" more \u00b7 click to open"));
  CARD.hidden=false;var r=z.b.getBoundingClientRect(),ch=CARD.offsetHeight;CARD.style.top=Math.max(8,Math.min(window.innerHeight-ch-8,r.top))+"px";}
window.addEventListener("scroll",uncard,{passive:true});
var zones=[],hi=0;
D.sections.forEach(function(s){var h=s.heads?(heads[hi]||null):null;hi+=s.heads||0;
  var b=el("div","blk "+s.role);b.tabIndex=0;b.setAttribute("role","button");b.style.setProperty("--rc","var(--r-"+s.role+")");
  b.appendChild(el("b",null,s.t));b.title=s.t;
  var bits=[];if(s.words>=150||Object.keys(s.counts).length||s.sealed)bits.push(s.words.toLocaleString()+" w");
  Object.keys(s.counts).forEach(function(k){bits.push(s.counts[k]+" "+k);});if(s.sealed)bits.push(s.sealed+" sealed");
  if(bits.length)b.appendChild(el("span",null,bits.join(" \u00b7 ")));
  var cl=el("div","claims idlist"),items=[];
  s.claims.forEach(function(c){var it=el("a","ci"+(c.sealed?" sealed":""));var sq=el("i");sq.style.background="var(--r-"+c.r+")";
    it.appendChild(sq);it.appendChild(el("b",null,c.id));it.appendChild(el("em",null,c.s.replace(/^P\d+ \u00b7 /,"")));it.href="#"+c.id;
    it.addEventListener("click",function(ev){ev.stopPropagation();pinTo(c.id);});
    it.addEventListener("mouseenter",function(){card(c,it);});it.addEventListener("mouseleave",uncard);
    it.addEventListener("focus",function(){card(c,it);});it.addEventListener("blur",uncard);
    cl.appendChild(it);items.push({c:c,a:it});});
  if(items.length)b.appendChild(cl);
  var z={s:s,node:h,b:b,items:items};
  b.addEventListener("click",function(){if(!b.classList.contains("open")&&items.length){openZone(z);}pin={zone:z};if(h)h.scrollIntoView({block:"start"});else window.scrollTo(0,0);sync();});
  b.addEventListener("keydown",function(ev){if(ev.key==="Enter"||ev.key===" "){ev.preventDefault();b.click();}});
  b.addEventListener("mouseenter",function(){if(!b.classList.contains("open")&&items.length)peek(z);});
  b.addEventListener("mouseleave",uncard);
  blocks.appendChild(b);zones.push(z);});
var opened=null;function openZone(z){if(opened&&opened!==z)opened.b.classList.remove("open");opened=z;z.b.classList.add("open");rail();}
// The connection gutter: a line from each claim to the claim it depends on.
// Hollow dot = the claim that relies; filled dot = the claim relied on.
var SVGNS="http://www.w3.org/2000/svg";
function zoneOf(id){for(var k=0;k<zones.length;k++)for(var m=0;m<zones[k].items.length;m++)if(zones[k].items[m].c.id===id)return zones[k];return null;}
var outs=[];
function hotAll(id){[].forEach.call(A.querySelectorAll(".gutter g"),function(g){g.classList.toggle("hot",!!id&&g.dataset.k.indexOf(" "+id+" ")>=0);});}
function railEnd(id,ids,zoneBy){var z=zoneBy[id],open=z.b.classList.contains("open"),n=open?ids[id].a:z.b.querySelector("b"),r=n.getBoundingClientRect();
  return {y:r.top+r.height/2,x:open?r.left:z.b.getBoundingClientRect().left,row:open};}
function rail(){[].slice.call(blocks.querySelectorAll(":scope > .gutter")).forEach(function(n){n.remove();});
  var here=location.pathname,ids={},zoneBy={},all=[];
  zones.forEach(function(z){z.items.forEach(function(it){ids[it.c.id]=it;zoneBy[it.c.id]=z;all.push(it);});});
  var edges=(D.deps||[]).filter(function(e){return e.fromFile===here&&e.toFile===here&&ids[e.from]&&ids[e.to];});
  outs=(D.deps||[]).filter(function(e){return (e.fromFile===here)!==(e.toFile===here)&&ids[e.fromFile===here?e.from:e.to];})
    .map(function(e){return {e:e,id:e.fromFile===here?e.from:e.to,file:e.fromFile===here?e.toFile:e.fromFile,mine:e.fromFile===here?"need":"give"};});
  all.forEach(function(it){it.a.onmouseover=function(){hotAll(it.c.id);};it.a.onmouseout=function(){hotAll(null);};});
  outs.ids=ids;outs.zoneBy=zoneBy;
  if(!edges.length&&!outs.length){blocks.classList.remove("gut");drawOut();return;}
  blocks.style.setProperty("--gw",(14+Math.max(Math.min(edges.length,6),Math.min(outs.length,6))*8)+"px");blocks.classList.add("gut");
  /* where a line ends: the row when its section is open, else the section's block, at its title */
  var segs=[],box=blocks.getBoundingClientRect(),end=function(id){var q=railEnd(id,ids,zoneBy);q.y-=box.top;q.x-=box.left;return q;};
  edges.forEach(function(e){var a1=end(e.from),a2=end(e.to);if(!a1.row&&!a2.row&&zoneBy[e.from]===zoneBy[e.to])return;segs.push({e:e,a:a1,b:a2});});
  var lanes=[],laneOf=function(lo,hi){for(var L=0;;L++){var ok=(lanes[L]||[]).every(function(s){return hi<s[0]-4||lo>s[1]+4;});if(ok){(lanes[L]=lanes[L]||[]).push([lo,hi]);return L;}}};
  segs.sort(function(p,q){return Math.abs(p.a.y-p.b.y)-Math.abs(q.a.y-q.b.y);});
  segs.forEach(function(sg){sg.L=laneOf(Math.min(sg.a.y,sg.b.y),Math.max(sg.a.y,sg.b.y));});
  var gw=14+Math.max(lanes.length,outs.length)*8;blocks.style.setProperty("--gw",gw+"px");
  box=blocks.getBoundingClientRect();segs.forEach(function(sg){sg.a=end(sg.e.from);sg.b=end(sg.e.to);});   /* re-measure at the final padding */
  var svg=document.createElementNS(SVGNS,"svg");svg.setAttribute("class","gutter");blocks.insertBefore(svg,blocks.firstChild);
  segs.forEach(function(sg){var X=gw-8-sg.L*8;svg.appendChild(railLine(sg.e,sg.a.x-2,sg.a.y,X,sg.b.x-2,sg.b.y,"need","give"));});
  drawOut();}
function railLine(e,x1,y1,X,x2,y2,k1,k2){var g=document.createElementNS(SVGNS,"g");g.dataset.k=" "+e.from+" "+e.to+" ";
  var p=document.createElementNS(SVGNS,"path");p.setAttribute("d","M"+x1+" "+y1+" H"+X+" V"+y2+" H"+x2);g.appendChild(p);
  [[x1,y1,k1],[x2,y2,k2]].forEach(function(d){if(!d[2])return;
    if(d[2]==="tip"){var t=document.createElementNS(SVGNS,"path");   /* continues up, into the folded tree */
      t.setAttribute("d","M"+(d[0]-3.5)+" "+(d[1]+4.5)+" L"+d[0]+" "+(d[1]-1.5)+" L"+(d[0]+3.5)+" "+(d[1]+4.5)+" Z");t.setAttribute("class","tip");g.appendChild(t);return;}
    var c=document.createElementNS(SVGNS,"circle");c.setAttribute("cx",d[0]);c.setAttribute("cy",d[1]);c.setAttribute("r",2.6);c.setAttribute("class",d[2]);g.appendChild(c);});
  return g;}
/* a line to another file leaves the scrolling pane for the tree above it: its end in this file
   is held inside the pane's visible span, its other end is the file's line in the tree, or,
   the tree folded, an arrow at the pane's top */
function drawOut(){var old=A.querySelector(":scope > .ogutter");if(old)old.remove();if(!outs.length)return;
  var ab=A.getBoundingClientRect(),pb=P.getBoundingClientRect(),bb=blocks.getBoundingClientRect(),folded=sec.classList.contains("folded");
  var svg=document.createElementNS(SVGNS,"svg");svg.setAttribute("class","gutter ogutter");A.appendChild(svg);
  var lo=pb.top-ab.top+3,hi=pb.bottom-ab.top-3;
  outs.forEach(function(o,i){var q=railEnd(o.id,outs.ids,outs.zoneBy),y=Math.min(hi,Math.max(lo,q.y-ab.top)),X=bb.left-ab.left-12-i*8;
    var mk=q.y-ab.top===y?o.mine:null,other=o.mine==="need"?"give":"need",tx,ty,tk;
    if(folded){tx=X;ty=lo+5;tk="tip";}
    else{var t=A.querySelector('.tree a.n[href="'+o.file+'"] .f'),tr=t?t.getBoundingClientRect():fold.getBoundingClientRect(),tb=A.querySelector(".tree");
      var tbr=tb?tb.getBoundingClientRect():tr;ty=Math.min(Math.max(tr.top+tr.height/2,tbr.top+2),tbr.bottom-2)-ab.top;tx=tr.left-ab.left-4;tk=other;}
    svg.appendChild(railLine(o.e,q.x-ab.left-2,y,X,tx,ty,mk,tk));});}
var outRaf=0;function outSoon(){if(!outRaf)outRaf=requestAnimationFrame(function(){outRaf=0;drawOut();});}
P.addEventListener("scroll",outSoon,{passive:true});var tbx=A.querySelector(".tree");if(tbx)tbx.addEventListener("scroll",outSoon,{passive:true});
draw=function(){rail();sync();};                     /* blocks take their content's height: the words are stated, not drawn */
// What is "current": the claim under a line just below the top edge, which is
// where a jump lands it; after a click, the clicked thing, until the reader scrolls.
var LINE=48,pin=null;
function pinTo(id){pin={id:id};setTimeout(sync,0);}
function release(){if(pin){pin=null;sync();}}
["wheel","touchstart"].forEach(function(t){window.addEventListener(t,release,{passive:true});});
window.addEventListener("keydown",function(ev){if(/^(Arrow(Up|Down)|Page(Up|Down)|Home|End| )$/.test(ev.key)&&!/input|textarea/i.test(ev.target.tagName))release();});
window.addEventListener("hashchange",function(){if(location.hash.length>1)pinTo(decodeURIComponent(location.hash.slice(1)));});
function under(list,top,bottom,ref){var hit=null,last=null;list.forEach(function(x){var t=top(x),b=bottom(x);if(t<=ref){last=x;if(b>ref)hit=x;}});return hit||last;}
// Near the end the page cannot scroll its last sections up to LINE, so over
// the final screenful the line slides down to the window's bottom edge.
function refY(){var vh=window.innerHeight,left=document.documentElement.scrollHeight-vh-window.scrollY,
  slide=left<vh?1-Math.max(0,left)/vh:0;return window.scrollY+LINE+slide*(vh-LINE-12);}
function sync(){var ref=refY(),on=null,cur=null;
  if(pin&&pin.id){zones.forEach(function(z){z.items.forEach(function(it){if(it.c.id===pin.id){on=z;cur=it;}});
      if(!on&&z.node&&z.node.id===pin.id)on=z;});}
  if(pin&&pin.zone)on=pin.zone;
  if(!on)on=under(zones,function(z){return z.node?pageY(z.node):0;},function(){return Infinity;},ref+2);
  zones.forEach(function(z){z.b.classList.toggle("on",z===on);});
  if(on&&on.items.length&&on!==opened)openZone(on);
  if(on&&!on.items.length&&opened){opened.b.classList.remove("open");opened=null;rail();}   /* a section with no claims to list closes the last one */
  if(on&&!cur&&on.items.length){var el_=function(it){return document.getElementById(it.c.id);};
    cur=under(on.items.filter(el_),function(it){return pageY(el_(it));},function(it){var n=el_(it);return pageY(n)+n.offsetHeight;},ref)||on.items[0];}
  zones.forEach(function(z){z.items.forEach(function(it){it.a.classList.toggle("cur",it===cur);});});
  var pr=P.getBoundingClientRect(),glide=function(dy){P.scrollTo({top:P.scrollTop+dy,behavior:REDUCE?"auto":"smooth"});};
  if(on&&on!==shown){shown=on;var r=on.b.getBoundingClientRect();
    if(r.top<pr.top+8||r.top>pr.bottom-60)glide(r.top-pr.top-P.clientHeight/4);}
  if(cur&&cur!==shownC){shownC=cur;var ar=cur.a.getBoundingClientRect();
    if(ar.top<pr.top+8||ar.bottom>pr.bottom-8)glide(ar.top-pr.top-P.clientHeight/3);}}
var REDUCE=window.matchMedia&&matchMedia("(prefers-reduced-motion: reduce)").matches;
var shown=null,shownC=null;
window.addEventListener("scroll",sync,{passive:true});
var rt;window.addEventListener("resize",function(){clearTimeout(rt);rt=setTimeout(draw,80);});
if(location.hash.length>1)pin={id:decodeURIComponent(location.hash.slice(1))};
if(document.readyState==="complete")draw();else window.addEventListener("load",draw);
})();
</script>
"""
SERVE_CSS = "/__lspec/lspec.css"
SERVE_SEARCH = "/__lspec/search"
SERVE_KINDS = (
    ("dl-split-", "split"),
    ("dl-", "decision"),
    ("watch-", "watch"),
    ("diag-", "diag"),
    ("kp-", "param"),
    ("v-", "term"),
    ("run-", "run"),
    ("open", "open"),
)
SERVE_TOP = ("status", "directive", "conventions", "about")


def serve_kind(eid):
    """A claim's role in the map, from the id conventions of the markup contract."""
    if eid in SERVE_TOP:
        return "top"
    if re.fullmatch(r"p\d+", eid):
        return "principle"
    for prefix, kind in SERVE_KINDS:
        if eid.startswith(prefix):
            return kind
    return "rule"


SERVE_ROLES = (
    ("header", "header"),
    ("store", "store"),
    ("registers", "registers"),
    ("decisions", "decisions"),
    ("rules", "rules"),
    ("prose", "prose"),
)


SERVE_KIND_ROLE = {
    "top": "header",
    "param": "store",
    "term": "store",
    "run": "store",
    "watch": "registers",
    "open": "registers",
    "diag": "registers",
    "decision": "decisions",
    "split": "decisions",
    "principle": "rules",
    "rule": "rules",
}


def serve_role(first, claims):
    """What a section is for, by the claims it holds: the opening section is the
    header; otherwise the kind most of its claims are."""
    if first:
        return "header"
    tally = {}
    for c in claims:
        role = SERVE_KIND_ROLE.get(c["k"]) if c["k"] != "top" else None
        if role:
            tally[role] = tally.get(role, 0) + 1
    rank = (
        "rules",
        "store",
        "decisions",
        "registers",
    )  # a tie goes to the more specific role
    return max(tally, key=lambda r: (tally[r], rank.index(r))) if tally else "prose"


def serve_cells(raw, eid, start, end):
    """A table row as [(column heading or "", cell text)], the headings taken
    from the <th> row of the table it sits in; each cell clipped for a card."""
    cells = [
        claim_text(c)
        for c in re.findall(r"<td\b[^>]*>(.*?)</td>", raw[start:end], re.S | re.I)
    ]
    if cells:
        cells[0] = re.sub(r"^" + re.escape(eid) + r"\s*", "", cells[0])
    table = raw.rfind("<table", 0, start)
    heads = (
        [
            norm(h)
            for h in re.findall(r"<th\b[^>]*>(.*?)</th>", raw[table:start], re.S | re.I)
        ]
        if table >= 0
        else []
    )
    heads = heads[: len(cells)] if len(heads) >= len(cells) else [""] * len(cells)
    clip = lambda t: t if len(t) <= 240 else t[:237].rstrip() + "\u2026"
    return [[h, clip(c)] for h, c in zip(heads, cells)]


def serve_sections(spec):
    """The file cut at each <h2> and at each <h4> outside a <section> (the
    registers: open items, decision log, fence), in document order, each with
    its words and its id'd claims. <pre> specimens hold no headings or claims."""
    raw = spec.raw
    pre = [
        (m.start(), m.end()) for m in re.finditer(r"<pre\b.*?</pre>", raw, re.S | re.I)
    ]
    sect = [
        (s, e) for eid, (s, e) in spec.elems.items() if spec.tags.get(eid) == "section"
    ]
    sect += [
        (m.start(), m.end())
        for m in re.finditer(r"<section\b(?![^>]*\bid=).*?</section>", raw, re.S | re.I)
    ]
    inside = lambda off, spans: any(s <= off < e for s, e in spans)
    heads = []
    for m in re.finditer(r"<(h2|h4)\b[^>]*>(.*?)</\1>", raw, re.S | re.I):
        if inside(m.start(), pre) or (
            m.group(1).lower() == "h4" and inside(m.start(), sect)
        ):
            continue
        heads.append((m.start(), norm(m.group(2))))
    start = raw.find("<main")
    start = start if start >= 0 else 0
    cuts = [(start, "Top matter", False)] + [(o, t, True) for o, t in heads]
    end = raw.rfind("</main>")
    end = end if end >= 0 else len(raw)
    claims = sorted(
        (s, eid)
        for eid, (s, e) in spec.elems.items()
        if spec.tags.get(eid) in ("tr", "section", "li", "p") and not inside(s, pre)
    )
    sealed = set(spec.sealed)
    out = []
    for i, (a, title_, heading) in enumerate(cuts):
        b = cuts[i + 1][0] if i + 1 < len(cuts) else end
        chunk = re.sub(r"<pre\b.*?</pre>", " ", raw[a:b], flags=re.S | re.I)
        own = []
        for s, eid in claims:
            text = spec.text(eid) if a <= s < b else None
            if text:
                text = re.sub(r"^" + re.escape(eid) + r"\s*", "", text)
                claim = {
                    "id": eid,
                    "k": serve_kind(eid),
                    "r": SERVE_KIND_ROLE.get(serve_kind(eid), "prose"),
                    "sealed": eid in sealed,
                    "s": text if len(text) <= 90 else text[:88].rstrip() + "\u2026",
                    "t": text if len(text) <= 420 else text[:417].rstrip() + "\u2026",
                }
                if spec.tags.get(eid) == "tr":
                    claim["cells"] = serve_cells(raw, eid, *spec.elems[eid])
                    joined = " \u2014 ".join(t for _, t in claim["cells"] if t)
                    if joined:
                        claim["s"] = (
                            joined
                            if len(joined) <= 90
                            else joined[:88].rstrip() + "\u2026"
                        )
                own.append(claim)
        counts = {}
        for c in own:
            label = {"principle": "P", "rule": "\u00b6", "top": None}.get(
                c["k"],
                next(
                    (
                        pre
                        for pre in (
                            "dl-",
                            "watch-",
                            "diag-",
                            "open-",
                            "kp-",
                            "v-",
                            "run-",
                        )
                        if c["id"].startswith(pre)
                    ),
                    None,
                ),
            )
            if label:
                counts[label] = counts.get(label, 0) + 1
        out.append(
            {
                "t": title_,
                "heading": heading,
                "words": len(norm(chunk).split()),
                "claims": own,
                "role": serve_role(i == 0, own),
                "counts": counts,
                "sealed": sum(c["sealed"] for c in own),
            }
        )
    if len(out) > 1 and not out[0]["claims"] and out[0]["words"] == 0:
        out.pop(0)
    # A heading with almost nothing under it (a container like "Decisions and
    # scope") folds into the section after it; the block keeps its heading.
    merged = []
    for sec in out:
        sec["heads"] = 1 if sec["heading"] else 0
        if (
            merged
            and merged[-1]["heading"]
            and not merged[-1]["claims"]
            and merged[-1]["words"] < 80
            and sec["heading"]
        ):
            lead = merged.pop()
            sec = {
                **sec,
                "words": sec["words"] + lead["words"],
                "heads": sec["heads"] + lead["heads"],
            }
        merged.append(sec)
    return merged


def carried_version(raw):
    """What a file's footer records of live-spec: its sha, "source" for
    live-spec's own files (attribution without a revision), or None."""
    foot = footer_comment(raw) or ""
    m = re.search(re.escape(ATTRIBUTION_SOURCE) + r"(?: @ ([0-9a-f]{7,40}))?\.", foot)
    return (m.group(1) or "source") if m else None


def version_relation(carried, mine):
    """Where a file's live-spec revision CARRIED stands against the instance's
    own (MINE: a sha, or "source" in live-spec itself, compared with HEAD):
    {rel: same|older|newer|diverged|unknown, n: commits apart or None}."""
    if not carried or carried == "source" or not mine:
        return None
    ref = "HEAD" if mine == "source" else mine
    if mine != "source" and (carried.startswith(mine) or mine.startswith(carried)):
        return {"rel": "same", "n": 0}
    try:
        for rev in (carried, ref):
            git("cat-file", "-e", rev + "^{commit}")
        a, b = git("rev-parse", carried).strip(), git("rev-parse", ref).strip()
        if a == b:
            return {"rel": "same", "n": 0}
        within = (
            lambda x, y: subprocess.run(
                ["git", "merge-base", "--is-ancestor", x, y], capture_output=True
            ).returncode
            == 0
        )
        if within(a, b):
            return {
                "rel": "older",
                "n": int(git("rev-list", "--count", f"{a}..{b}").strip()),
            }
        if within(b, a):
            return {
                "rel": "newer",
                "n": int(git("rev-list", "--count", f"{b}..{a}").strip()),
            }
        return {"rel": "diverged", "n": None}
    except (RuntimeError, OSError, ValueError):
        return {"rel": "unknown", "n": None}


def serve_tracking(rec):
    """The last upstream check start made for a tracking import, if it was of
    the revision the import holds now: {ago, behind, error, state} or None."""
    note = (
        (read_state("tracking.json") or {}).get(rec["name"])
        if repo_root() is not None
        else None
    )
    if not note or note.get("rev") != rec["rev"]:
        return None
    return {
        "ago": max(0, int(time.time()) - int(note.get("checked", 0))),
        "behind": note.get("behind"),
        "error": note.get("error"),
        "state": note.get("state"),
    }


def serve_map(col, current, root):
    """Everything the page's map draws, as plain data. Membership, parents,
    imports, orphans, edges and problems are the Collection's own verdicts."""
    url = lambda p: "/" + os.path.relpath(p, root).replace(os.sep, "/")
    cur = canon(current)
    nodes = []
    for p, s in col.specs.items():
        parent, rid = col.parents.get(p, (None, "main"))
        chain = col.import_chain(p)
        rec = chain[-1] if chain else None
        nodes.append(
            {
                "url": url(p),
                "path": rel(p),
                "parent": url(parent) if parent else None,
                "row": rid if parent else None,
                "role": (
                    "main" if p == col.main else ("import" if rec else "supporting")
                ),
                "import": (
                    {
                        "edits": rec["edits"],
                        "version": rec["version"],
                        "rev": rec["rev"][:7],
                        "source": re.sub(
                            r"^(https?://|git@)|\.git$", "", rec["source"]
                        ),
                        "track": (
                            serve_tracking(rec)
                            if rec["version"] == "tracking"
                            else None
                        ),
                    }
                    if rec and rec["entry"] == p
                    else None
                ),
                "carries": (
                    carried_version(s.raw) if rec and rec["entry"] == p else None
                ),
                "relation": (
                    version_relation(
                        carried_version(s.raw), carried_version(col.specs[col.main].raw)
                    )
                    if rec and rec["entry"] == p
                    else None
                ),
                "mirrored": col.mirrored(p),
                "words": spec_words(s),
                "dl": len(s.rows("dl-")),
                "watch": len(s.rows("watch-")),
                "sealed": len(s.sealed),
            }
        )
    deps = [
        {"from": l["src"], "fromFile": url(fp), "to": fr, "toFile": url(tp)}
        for fp, l, tp, fr in col.depends_on_edges()
        if cur in (fp, tp) and l["src"]
    ]
    spec = col.specs.get(cur)
    externals = {}
    if spec is not None:
        for l in spec.links:
            path = l["href"].partition("#")[0]
            if is_external(path):
                externals[path] = externals.get(path, 0) + 1
    basis, dirty = stamp()
    return {
        "version": carried_version(col.specs[col.main].raw),
        "basis": basis.replace("basis ", "").replace(
            " + uncommitted changes", " \u00b7 uncommitted"
        ),
        "dirty": dirty,
        "current": url(cur),
        "member": spec is not None,
        "mirrored": spec is not None and col.mirrored(cur),
        "nodes": nodes,
        "deps": deps,
        "orphans": [url(p) for p in sorted(col.orphans)],
        "disconnected": [url(p) for p in col.disconnected],
        "externals": sorted(externals.items(), key=lambda kv: (-kv[1], kv[0])),
        "problems": [f for f in col.fails],
        "fyi": len(col.fyi),
        "sections": serve_sections(spec) if spec is not None else [],
    }


def serve_page(raw, data, root):
    """The page as served: the instance's own lspec.css when it carries one,
    the theme applied before first paint, the map before </body>."""
    boot = (
        '<script>try{var t=localStorage.getItem("lspec-theme");'
        'if(t==="light"||t==="dark")document.documentElement.dataset.theme=t;}catch(e){}</script>'
    )
    if os.path.isfile(os.path.join(root, "lspec.css")):
        sheet = re.compile(
            r'<link\b[^>]*rel="stylesheet"[^>]*href="[^"]*(?:water\.css|lspec\.css)[^"]*"[^>]*>',
            re.I,
        )
        raw, n = sheet.subn(
            f'<link rel="stylesheet" href="{SERVE_CSS}">' + boot, raw, count=1
        )
        if not n:
            boot = f'<link rel="stylesheet" href="{SERVE_CSS}">' + boot
        else:
            boot = ""
    if boot:
        h = raw.lower().find("</head>")
        raw = raw[:h] + boot + raw[h:] if h >= 0 else boot + raw
    payload = json.dumps(data).replace("</", "<\\/")
    asset = SERVE_ASSET.replace("__LSPEC_MAP__", payload)
    i = raw.lower().rfind("</body>")
    return raw[:i] + asset + raw[i:] if i >= 0 else raw + asset


def serve_refused(path, root):
    """403 for a dotfile or dot-directory anywhere on the path (.git, .venv,
    .gitattributes) and for anything that resolves outside the instance."""
    from urllib.parse import unquote, urlsplit

    parts = [p for p in unquote(urlsplit(path).path).split("/") if p]
    if any(p.startswith(".") for p in parts):
        return True
    target = os.path.realpath(os.path.join(root, *parts)) if parts else root
    return not (target == root or target.startswith(root + os.sep))


SEARCH_EXACT_MAX, SEARCH_SEMANTIC_TOP = 40, 15


def serve_passages(col, least=CHUNK_MIN):
    """Every passage of every collection file, main included, in collection and
    document order: [(path, anchor or None, text)]: the chunks find embeds, or
    with LEAST=1 every word, short claims included (exact search)."""
    return [(p, a, t) for p, s in col.specs.items() for a, t in spec_chunks(s, least)]


def serve_hit(root, path, anchor):
    url = "/" + os.path.relpath(path, root).replace(os.sep, "/")
    return {
        "url": url + ("#" + anchor if anchor else ""),
        "file": rel(path),
        "where": anchor or "",
    }


def search_exact(col, query, root):
    """Literal, case-insensitive: one result per claim, document order, with
    the text around the first match. Returns (results, total occurrences)."""
    q = " ".join(query.split()).lower()
    seen, out, total = set(), [], 0
    if not q:
        return out, 0
    for path, anchor, text in serve_passages(col, least=1):
        low = text.lower()
        i = low.find(q)
        if i < 0 or (path, anchor) in seen:
            continue
        seen.add((path, anchor))
        total += low.count(q)
        a, b = max(0, i - 70), min(len(text), i + len(q) + 90)
        out.append(
            {
                **serve_hit(root, path, anchor),
                "pre": ("\u2026" if a else "") + text[a:i],
                "hit": text[i : i + len(q)],
                "post": text[i + len(q) : b] + ("\u2026" if b < len(text) else ""),
            }
        )
    return out[:SEARCH_EXACT_MAX], total


class ServeSearch:
    """Semantic search over the whole collection with find's model. One model,
    loaded once; vectors memoized in serve-vectors.npz, seeded from find's own
    memo so only passages find never embeds (main's) cost anything."""

    def __init__(self):
        import threading

        self.np, self.model, self.lock = import_numpy(), None, threading.Lock()
        self.problem = (
            None
            if self.np is not None
            else (
                "semantic search needs numpy (uv venv && uv pip install numpy), then run serve again"
            )
        )
        if self.problem is None and model_problems(model_folder()):
            self.problem = (
                f"the model in {model_folder()} is not the one this lspec.py pins"
            )

    def embedder(self):
        if self.model is None:
            self.model = Embedder(self.np, model_folder())
        return self.model

    def vectors(self, passages):
        return cached_vectors(
            self.np,
            self.embedder,
            [t for _, _, t in passages],
            name="serve-vectors.npz",
            borrow=("find-vectors.npz",),
            folder=model_folder(),
        )

    def warm(self, main):
        """Embed what the memo lacks before the first question; returns
        (passages, embedded, seconds) or None."""
        if self.problem:
            return None
        began = time.time()
        with self.lock:
            passages = serve_passages(Collection(main))
            _, embedded = self.vectors(passages)
            self.embedder()
        return len(passages), embedded, time.time() - began

    def semantic(self, col, query, root):
        if self.problem:
            raise RuntimeError(self.problem)
        with self.lock:
            passages = serve_passages(col)
            vecs, _ = self.vectors(passages)
            scores = vecs @ self.embedder().embed([query])[0] if passages else []
        best = {}
        for (path, anchor, text), score in zip(passages, scores):
            if (path, anchor) not in best or score > best[(path, anchor)][0]:
                best[(path, anchor)] = (float(score), text)
        ranked = sorted(best.items(), key=lambda kv: -kv[1][0])[:SEARCH_SEMANTIC_TOP]
        return [
            {
                **serve_hit(root, p, a),
                "score": round(sc, 3),
                "text": t if len(t) <= 220 else t[:217].rstrip() + "\u2026",
            }
            for (p, a), (sc, t) in ranked
        ]


def agents_main(root="."):
    """The main AGENTS.md sends a session to (`lspec.py start MAIN`), or None:
    an instance names its own main there, not necessarily live-spec.html."""
    try:
        with open(os.path.join(root, "AGENTS.md"), encoding="utf-8") as fh:
            m = re.search(r"lspec\.py\s+start\s+([^\s`'\"]+\.html)", fh.read())
    except OSError:
        return None
    return m.group(1) if m and os.path.exists(os.path.join(root, m.group(1))) else None


def cmd_serve(args):
    import threading
    from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
    from urllib.parse import parse_qs, unquote, urlsplit

    if (
        import_numpy() is None and venv_python()
    ):  # semantic search wants numpy: the README's .venv
        argv = [venv_python(), os.path.abspath(__file__)] + (
            ["--main", args.main] if args.main else []
        )
        return subprocess.call(
            argv
            + ["serve", "--port", str(args.port)]
            + (["--open"] if args.open else [])
        )
    main = args.main or default_main() or agents_main()
    if main is None or not os.path.exists(main):
        print("lspec serve: no MAIN (pass --main PATH)", file=sys.stderr)
        return 2
    root = os.path.realpath(os.getcwd())
    main = canon(main)
    main_url = "/" + os.path.relpath(main, root).replace(os.sep, "/")

    class Handler(SimpleHTTPRequestHandler):
        def log_message(self, fmt, *a):
            pass

        def send_body(self, body, ctype, code=200):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def do_HEAD(self):
            self.do_GET()

        def do_GET(self):
            path = unquote(urlsplit(self.path).path)
            if path == "/":
                self.send_response(302)
                self.send_header("Location", main_url)
                self.end_headers()
                return
            if path == SERVE_CSS:
                css = os.path.join(root, "lspec.css")
                if os.path.isfile(css):
                    with open(css, "rb") as fh:
                        return self.send_body(fh.read(), "text/css; charset=utf-8")
                return self.send_error(404)
            if path == SERVE_SEARCH:
                q = parse_qs(urlsplit(self.path).query)
                query, mode = (q.get("q") or [""])[0][:300], (
                    q.get("mode") or ["exact"]
                )[0]
                began = time.time()
                try:
                    col = Collection(main)
                    if mode == "semantic":
                        out = (
                            {"results": search.semantic(col, query, root)}
                            if query.strip()
                            else {"results": []}
                        )
                    else:
                        results, total = search_exact(col, query, root)
                        out = {"results": results, "total": total}
                except Exception as e:
                    out = {"error": str(e) or type(e).__name__}
                out.update(mode=mode, q=query, ms=int((time.time() - began) * 1000))
                return self.send_body(
                    json.dumps(out).encode("utf-8"), "application/json"
                )
            if serve_refused(self.path, root):
                return self.send_error(
                    403, "not served: dotfiles and paths outside the instance"
                )
            fs = self.translate_path(self.path)
            if not fs.endswith(".html") or not os.path.isfile(fs):
                return (
                    SimpleHTTPRequestHandler.do_GET(self)
                    if self.command == "GET"
                    else SimpleHTTPRequestHandler.do_HEAD(self)
                )
            with open(fs, encoding="utf-8") as fh:
                raw = fh.read()
            try:
                data = serve_map(Collection(main), fs, root)
            except Exception as e:  # the spec is never hidden by a map failure
                data = {"error": f"{type(e).__name__}: {e}"}
            self.send_body(
                serve_page(raw, data, root).encode("utf-8"), "text/html; charset=utf-8"
            )

    search = ServeSearch()
    make = lambda *a, **kw: Handler(*a, directory=root, **kw)
    try:
        srv = ThreadingHTTPServer(("127.0.0.1", args.port), make)
    except OSError as e:  # the port is taken: another serve, most often
        srv = ThreadingHTTPServer(("127.0.0.1", 0), make)
        print(
            f"port {args.port} unavailable ({e.strerror or e}); using {srv.server_address[1]}"
        )
    print(stamp()[0])
    print(
        f"serving {rel(main)} at http://127.0.0.1:{srv.server_address[1]}/  "
        f"(navigation only: the map is not a read; Ctrl-C stops)"
    )
    if search.problem:
        print(f"search: exact only; {search.problem}")
    else:

        def warm():
            done = search.warm(main)
            if done:
                print(
                    f"search: {done[0]} passage(s) ready, {done[1]} embedded in {done[2]:.1f}s"
                )
                sys.stdout.flush()

        threading.Thread(target=warm, daemon=True).start()
    sys.stdout.flush()
    if args.open:
        import webbrowser

        url = f"http://127.0.0.1:{srv.server_address[1]}{main_url}"
        threading.Timer(0.4, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0


# ---------------------------------------------------------------------------
# Parallel work (parallel.html): several sessions on one collection at once.
#
# The board (who is doing what right now) is untracked present-moment state:
# one HTML file per repository (<git-common-dir>/lspec/board.html, shared by
# its worktrees) plus claim refs on the claim remote (refs/lspec/claims/TASK,
# pointing at JSON blobs, never commits), so separate clones see each other's
# claims through the remote alone. It coordinates and never judges.
#
# The gate gains three item kinds on the ordinary reconcile path: assessments
# of relationships and status views a merge combines for the first time
# (`cross-parent`, carried on the ordinary item that already shows the
# evidence where one exists), dispositions of parent changes a merge drops
# (`disposition`), and claim ownership for inherited obligations (`claim`).
# Every receipt names its exact parents and tree; `verify` and the
# pre-receive hook re-derive what a commit owed from the commit alone.
# ---------------------------------------------------------------------------

PAR_VERSION = "cross-parent-probe-1"
PAR_LIVE = ("active", "blocked", "finished", "submitted")
PAR_NEXT = {
    "active": {"blocked", "finished", "released"},
    "blocked": {"active", "released"},
    "finished": {"active", "submitted", "landed", "released"},
    "submitted": {"submitted", "landed", "active", "released"},
    "landed": set(),
    "released": set(),
}
# kind: "work" is announced ordinary work (advisory: overlap is reported, never
# refused); "repair" owns one outstanding obligation (exclusive). target: the
# branch a landing is observed in, REMOTE/BRANCH (empty: the default target).
PAR_FIELDS = (
    "owner",
    "gen",
    "branch",
    "basis",
    "covers",
    "start_evidence",
    "intent",
    "state",
    "proof",
    "done",
    "remote",
    "kind",
    "target",
    "publisher",
    "submission_json",
    "automatic",
)
_PAR_OLD_FIELDS = 11  # boards written before kind and target: every row a repair
PAR_CLAIMS, PAR_SEEN = "refs/lspec/claims", "refs/lspec/remote-claims"
PAR_OFFLINE = (
    "If you are the only writer across all clones for this request, lspec start --solo works offline "
    "through finish. For a single-writer project, git config --local lspec.claimremote none "
    "uses only the local board, including offline. Restore shared coordination with "
    "git config --local --unset lspec.claimremote before another clone participates."
)
PAR_RULES = [
    (
        "par-solo",
        "Ordinary commits need no board. In shared checkouts reconciliation claims an outstanding repair automatically if the board is readable and no peer is active. With active peers, claim it explicitly before answering.",
    ),
    (
        "par-own",
        "Work in your own worktree or clone, on your own branch; never share a checkout with another session.",
    ),
    (
        "par-announce",
        "Before editing alongside others, announce the work: lspec announce --intent TEXT --scope PATH[#ID],... --done TEXT. Overlap with another announcement is reported, never refused; read theirs and choose deliberately.",
    ),
    (
        "par-board",
        "Read the board at start. A repair (an inherited merge obligation or an owed review) has one owner: lspec claim ID before you edit for it or answer it. Do not answer a repair another session holds.",
    ),
    (
        "par-wait",
        'A repair another session holds: finish your independent work, or lspec board wait (bounded), then synchronize and start again, or end with lspec finish --blocked "REASON". Never take over silently: --takeover needs the user\'s agreement and names the generation you replace.',
    ),
    (
        "par-unknown",
        "A board or claim remote that cannot be read is unknown, not unclaimed: do not claim a shared repair until it can be read. "
        + PAR_OFFLINE,
    ),
    (
        "par-gate",
        "Every commit goes through the gate, merges included; the receipt names the commit's exact parents and tree. Claims and announcements are not commits.",
    ),
    (
        "par-states",
        "Finished means reconciled at a commit; submitted means pushed for integration (lspec submit); landed means its content was observed in the target branch, by any merge method (lspec land).",
    ),
    (
        "par-target",
        "Integrate against the target you will join: when the target advances past a submission, merge it in through the gate and submit again. A review of yesterday's combination does not cover today's.",
    ),
    (
        "par-forks",
        "All clones identify the same project using upstream, origin, or an explicit lspec.projectremote. Repair claims default to that repository. For fork-only writers or a shared board, commit .lspec/repair-remotes on the project default branch: one public Git URL per line, with . for the project itself. Configure a readable remote for each listed repository and publish to a listed writable one (lspec.claimremote). All participants check the entire list. Drain live repairs before removing or changing publishers, including on upgrade from per-clone configuration. Ordinary announcements and code may still go to your own fork. Set lspec.target to the intended remote/branch.",
    ),
    (
        "par-check",
        "For PR-only landing, use the project's required check or merge queue: lspec verify-integration SUBMISSION CANDIDATE --target REMOTE/BRANCH. Update only the exact checked target tip. Re-run when it advances.",
    ),
    (
        "par-rewrite",
        "For a squash or rebase, read the submission, previous target and landed revision from the PR or maintainer record. On a branch from the target run lspec land TASK --record --at LANDED --before PREVIOUS --method squash|rebase --evidence PR. Reconcile and commit the review. If its own PR rewrites history, lspec land TASK --archive HEAD stages the durable receipt to commit before submission. A fresh checkout can supply --submission SHA --target REMOTE/BRANCH.",
    ),
    (
        "par-judge",
        "The board coordinates and does not judge. Merge assessments cover linked relationships and status views, whole-file citations included; dispositions cover parent changes a merge drops. Contradictions they do not reach still need judgment.",
    ),
]
_PAR_ROW = re.compile(r'<tr id="(task|ev)-([^"]+)">(.*?)</tr>\n', re.S)
_PAR_HEAD = """<!DOCTYPE html><html lang="en"><head><meta charset="UTF-8">
<title>Coordination &mdash; live board</title></head><body><main>
<h1>Coordination</h1>
<p id="status">Status: live board, not project truth. Design state lives in the collection; this file records who is doing what right now (python3 lspec.py board rules).</p>
<p id="conventions">Conventions: one row per task. Kinds: <code>work</code> (announced, advisory) and <code>repair</code> (one owner). State tokens: <code>active / blocked / finished / submitted / landed / released</code>. A row names its owning session and generation; a takeover bumps the generation; every change names the generation it expects.</p>
"""


class ParallelError(Exception):
    """A parallel-work refusal or an unknown state, with its reason."""


class ParallelIncomplete(ParallelError):
    """The history a check needs is not available here."""


def _pdigest(value):
    return hashlib.sha256(
        json.dumps(
            value, sort_keys=True, ensure_ascii=False, separators=(",", ":")
        ).encode()
    ).hexdigest()


def _pgit(*args, check=True, stdin=None):
    if stdin is None and _merge_base_args_cacheable(args):
        r = _merge_base_run(args)
    elif (
        stdin is None
        and args
        and args[0] == "rev-parse"
        and len(args) >= 2
        and _verify_expression(args[1:]) is not None
    ):
        r = _rev_parse_verify_result(tuple(args[1:]))
    else:
        r = subprocess.run(["git", *args], capture_output=True, text=True, input=stdin)
    if args and args[0] in _GIT_MUTATING_COMMANDS:
        forget_status()
        _MUTABLE_RESOLUTIONS.clear()
    if check and r.returncode:
        raise ParallelError(r.stderr.strip() or f"git {' '.join(args)} failed")
    return r.stdout.strip() if check else r


def par_commit_bodies(shas, cwd=None):
    """{sha: message} for SHAs, read in one `git cat-file --batch` pass.
    Each object is size-delimited, so a message may contain blank lines,
    separators or text that looks like a commit header without affecting the
    next record; the message is the raw commit body after its header. A
    missing or non-commit object is an unreadable history, never an empty
    message (dl-par-assess keeps unknown evidence explicit). Messages already
    read in this process for this cwd are reused; a commit object is
    immutable."""
    order = list(dict.fromkeys(shas))
    if not order:
        return {}
    base = os.path.abspath(cwd) if cwd else os.getcwd()
    out, missing = {}, []
    for sha in order:
        key = (base, sha)
        if key in _COMMIT_BODIES:
            out[sha] = _COMMIT_BODIES[key]
        else:
            missing.append(sha)
    if not missing:
        return out
    r = subprocess.run(
        ["git", "cat-file", "--batch"],
        cwd=cwd,
        input=("\n".join(missing) + "\n").encode(),
        capture_output=True,
    )
    if r.returncode:
        raise ParallelError(
            r.stderr.decode("utf-8", errors="replace").strip()
            or "git cat-file --batch failed"
        )
    parsed, at = {}, 0
    for sha in missing:
        end = r.stdout.find(b"\n", at)
        if end < 0:
            raise ParallelError(f"history object {sha} is missing from cat-file output")
        header = r.stdout[at:end].split()
        if len(header) != 3 or header[1] != b"commit":
            raise ParallelError(f"history object {sha} is missing or is not a commit")
        try:
            size = int(header[2])
        except ValueError:
            raise ParallelError(f"history object {sha} has an unreadable size")
        start = end + 1
        raw = r.stdout[start : start + size]
        if len(raw) != size:
            raise ParallelError(f"history object {sha} is truncated")
        parsed[sha] = (
            raw.partition(b"\n\n")[2].decode("utf-8", errors="replace").strip()
        )
        at = start + size + 1
    for sha, message in parsed.items():
        _COMMIT_BODIES[(base, sha)] = message
    out.update(parsed)
    return out


# ---- merge assessments: relationships and status views ----------------------


class MergeScanner:
    """Relational evidence new at two-parent merges, and the exact,
    ancestry-bound assessment records that resolve it (dl-par-assess)."""

    def __init__(self, main):
        self.tool = sys.modules[__name__]
        self.repo = Path(repo_root() or os.getcwd()).resolve()
        self.main = str(Path(main).resolve())
        self.cache = {}
        self.collections = {}
        self.file_claims = {}
        if par_is_shallow() == "true":
            raise ParallelIncomplete(
                "this is a shallow clone; merge history is incomplete "
                "(git fetch --unshallow)"
            )

    def git(self, *args, check=True):
        p = subprocess.run(
            ["git", *args], cwd=self.repo, capture_output=True, text=True
        )
        if check and p.returncode:
            raise ParallelError(p.stderr.strip())
        return p.stdout.strip() if check else p.returncode

    def address(self, path, eid):
        return Path(path).relative_to(self.repo).as_posix() + "#" + eid

    def snapshot_cached(self, tree):
        """True when TREE's snapshot is already in memory or merge.json, so a
        tree prefetch for par_owed would prime reads no snapshot makes."""
        if tree in self.cache:
            return True
        key = merge_key(os.path.relpath(self.main, self.repo), tree, ())
        return cached_merge_part("snapshots", key) is not None

    def candidate_snapshot(self, tree):
        """Persist only candidate and parent trees, never the whole walk.
        The index has tuple keys, so rebuild it from the ordered edges."""
        if tree in self.cache:
            return self.cache[tree]

        def pack():
            snap = self.snapshot(tree)
            return dict(
                claims={k: dict(v) for k, v in snap["claims"].items()},
                views={k: list(v) for k, v in snap["views"].items()},
                edges=list(snap["edges"]),
            )

        key = merge_key(os.path.relpath(self.main, self.repo), tree, ())
        data = merge_part("snapshots", key, 4, pack)
        if tree not in self.cache:
            # Restore the types returned by Spec.sig. Whole-file signatures
            # are strings. Never let a caller mutate a persisted snapshot.
            claims = {}
            for name, claim in data["claims"].items():
                sig = claim["signature"]
                if isinstance(sig, (list, tuple)):
                    sig = (sig[0], tuple(sig[1]))
                claims[name] = dict(claim, signature=sig)
            self.cache[tree] = self._indexed(
                claims,
                {k: list(v) for k, v in data["views"].items()},
                [tuple(edge) for edge in data["edges"]],
            )
        return self.cache[tree]

    def parent_snapshots(self, parents):
        """Resolve all parents together. Alias each commit to its tree so a
        scan of the same parent within this command reuses the same object."""
        if not parents:
            return []
        exprs = [p + "^{tree}" for p in parents]
        trees = _must_resolve_objects(exprs, cwd=str(self.repo))
        if trees is None:
            trees = self.git("rev-parse", *exprs).splitlines()
        if len(trees) != len(parents):
            raise ParallelError("cannot resolve all parent trees")
        for parent, tree in zip(parents, trees):
            self.cache[parent] = self.candidate_snapshot(tree)
        return [self.cache[parent] for parent in parents]

    def resolve_commit(self, ref):
        expr = ref + "^{commit}"
        if _IMMUTABLE_PEEL_RE.fullmatch(expr):
            resolved = _must_resolve_objects([expr], cwd=str(self.repo))
            if resolved is not None:
                return resolved[0]
            return self.git("rev-parse", expr)
        resolved = _resolve_commit_oid(expr, cwd=str(self.repo))
        if resolved is not None:
            return resolved
        return self.git("rev-parse", expr)

    def snapshot(self, sha):
        if sha in self.cache:
            return self.cache[sha]
        c = self.tool.Collection(self.main, basis=sha)
        if c.read_fails:
            raise ParallelError("incomplete collection: " + "; ".join(c.read_fails))
        # parsed_blob interns each immutable spec by path and blob. Commits
        # touching only unrelated files can share the entire evidence index.
        identity = tuple((path, s, c.mirrored(path)) for path, s in c.specs.items())
        if identity in self.collections:
            self.cache[sha] = self.collections[identity]
            return self.cache[sha]
        claims, views, edges, files = {}, {}, set(), {}
        for path, s in c.specs.items():
            # A whole file is a source too: a status line citing it summarizes
            # all of it (I1), so its evidence is the file's whole text.
            files[path] = dict(
                signature=hashlib.sha256(s.raw.encode()).hexdigest(),
                text=f"[whole file] {shorten(re.sub(r'<[^>]+>', ' ', s.raw), 160)}",
                tag=None,
                derived=False,
            )
            if c.mirrored(path):
                continue
            if s not in self.file_claims:
                local = {}
                for eid in s.elems:
                    signature = s.sig(eid)
                    local[self.address(path, eid)] = dict(
                        signature=signature,
                        text=signature[0],
                        tag=s.tags.get(eid),
                        derived=self.tool.within_status(s, eid),
                    )
                self.file_claims[s] = local
            claims.update(self.file_claims[s])
        for path, s in c.specs.items():
            if c.mirrored(path):
                continue
            for link in s.links:
                if not link["src"]:
                    continue
                target, fragment = self.tool.resolve(path, link["href"])
                target = target or path
                if target not in c.specs:
                    continue
                src = self.address(path, link["src"])
                if not fragment:
                    if src in claims and claims[src]["derived"] and target != path:
                        whole = Path(target).relative_to(self.repo).as_posix()
                        claims.setdefault(whole, files[target])
                        views.setdefault(self.address(path, "status"), set()).add(whole)
                    continue
                dst = self.address(target, fragment)
                if src == dst or src not in claims:
                    continue
                if claims[src]["derived"]:
                    views.setdefault(self.address(path, "status"), set()).add(dst)
                    continue
                if dst in claims and claims[dst]["derived"]:
                    continue
                kind = "depends-on" if self.tool.is_dep(link) else "link"
                if claims[src]["tag"] in ("h1", "h2", "h3", "h4", "h5", "h6"):
                    continue
                if dst in claims and claims[dst]["tag"] in (
                    "h1",
                    "h2",
                    "h3",
                    "h4",
                    "h5",
                    "h6",
                ):
                    continue
                edges.add((src, dst, kind))
        result = self._indexed(
            claims, {k: sorted(v) for k, v in views.items()}, sorted(edges)
        )
        self.cache[sha] = self.collections[identity] = result
        return result

    @staticmethod
    def _indexed(claims, views, ordered):
        # Use the unordered pair only for lookup. The digest still covers
        # the original directed, typed edges in their original sort order.
        pairs = {}
        for edge in ordered:
            pairs.setdefault(tuple(sorted(edge[:2])), []).append(edge)
        return dict(claims=claims, views=views, edges=ordered, pairs=pairs)

    def keys(self, snap):
        pairs = {("relationship", *pair) for pair in snap["pairs"]}
        return pairs | {("derived-view", key) for key in snap["views"]}

    def evidence(self, snap, key):
        if key[0] == "derived-view":
            names = [key[1], *snap["views"].get(key[1], [])]
            if key[1] not in snap["claims"]:
                return None
            links = snap["views"].get(key[1], [])
        else:
            names = list(key[1:])
            links = snap["pairs"].get(tuple(sorted(names)), [])
            if not links and any(n not in snap["claims"] for n in names):
                return None
        value = dict(
            version=PAR_VERSION,
            key=key,
            links=links,
            claims=[(n, snap["claims"].get(n, {}).get("signature")) for n in names],
        )
        return dict(
            digest=_pdigest(value),
            value=value,
            excerpts={
                n: snap["claims"].get(n, {}).get("text", "[missing claim]")
                for n in names
            },
        )

    def new_at_merge(self, sha, parents):
        if len(parents) != 2:
            raise ParallelError("only two-parent merges are supported: " + sha)
        merged = self.snapshot(sha)
        ps = [self.snapshot(p) for p in parents]
        if any(merged is parent for parent in ps):
            return []
        events = []
        for key in sorted(self.keys(merged) | self.keys(ps[0]) | self.keys(ps[1])):
            cur = self.evidence(merged, key)
            if cur is None:
                continue
            previous = []
            for parent in ps:
                old = self.evidence(parent, key)
                if old and old["digest"] == cur["digest"]:
                    break
                previous.append(old["digest"] if old else None)
            else:
                events.append(
                    dict(
                        origin=sha,
                        key=key,
                        created_evidence=cur["digest"],
                        parent_evidence=previous,
                    )
                )
        return events

    def ancestor(self, old, new):
        args = ("merge-base", "--is-ancestor", old, new)
        if _merge_base_args_cacheable(args):
            return _merge_base_run(args, cwd=self.repo).returncode == 0
        return self.git(*args, check=False) == 0

    def scan(self, ref, *, parents=None, tree=None, resolved=None, use_batch=True):
        if parents is not None:
            head = tree
        elif resolved is not None:
            head = resolved
        elif use_batch:
            head = self.resolve_commit(ref)
        else:
            head = self.git("rev-parse", ref + "^{commit}")
        roots = parents if parents is not None else [head]
        main = os.path.relpath(self.main, self.repo)
        memo_key = merge_key(main, head, roots)
        memo = cached_merge_scan(memo_key)
        if memo is not None:
            return merge_scan_view(memo)
        # A staged landing archive can add reviews without changing a parent.
        # All other edits only affect current evidence and restored passages.
        records = par_archived_records(head, roots)
        history = merge_part(
            "histories",
            merge_key(main, _pdigest(records), roots),
            8,
            lambda: self._history(main, roots, records),
        )
        result = self._current(head, history)
        store_merge_scan(memo_key, result)
        return merge_scan_view(result)

    def _history(self, main, roots, records):
        rows = (
            self.git(
                "rev-list", "--topo-order", "--reverse", "--parents", *roots
            ).splitlines()
            if roots
            else []
        )
        history = {line.split()[0] for line in rows}
        for record, parent in records:
            if record not in history:
                rows.append(f"{record} {parent}")
        # One size-delimited read for every message in the scan, archived
        # records included: the old loop spawned one `git show` per commit,
        # which made a merge tick linear in the repository's whole history
        # (diag-gatecost). Topology and parent order still come from rev-list.
        bodies = par_commit_bodies([line.split()[0] for line in rows], cwd=self.repo)
        # Batch-check every two-parent merge's parent objects, assessment
        # commit trees and merge trees once for the whole scan, before the
        # per-merge disposition checks consult them.
        assessment_rows = {}
        parent_names = []
        tree_exprs = []
        needed_commits = set()
        for line in rows:
            sha, *ps = line.split()
            if len(ps) == 2:
                parent_names.extend(p + "^{commit}" for p in ps)
                needed_commits.add(sha)
                needed_commits.update(ps)
            matches = _PAR_ASSESSMENT_RE.findall(bodies[sha])
            if matches:
                assessment_rows[sha] = matches
                if any(
                    ([] if bound == "-" else bound.split(",")) == ps
                    for bound, _, _, _ in matches
                ):
                    tree_exprs.append(sha + "^{tree}")
                    needed_commits.add(sha)
                    needed_commits.update(ps)
            if len(ps) > 1:
                tree_exprs.append(sha + "^{tree}")
        for commit in needed_commits:
            if _FULL_OID_RE.fullmatch(commit):
                tree_exprs.append(commit + "^{tree}")
        grouped = list(dict.fromkeys((*parent_names, *tree_exprs)))
        tree_oids = (
            _batch_resolve_objects(grouped, cwd=str(self.repo)) if grouped else {}
        )
        if tree_oids:
            warmed_trees = [
                tree_oids.get(expr)
                for expr in tree_exprs
                if tree_oids.get(expr) is not None
            ]
            _prefetch_tree_listings(
                list(dict.fromkeys(warmed_trees)), cwd=str(self.repo)
            )
        _objects_exist(parent_names)
        events, reviews, rejected = [], [], []
        drops, answered = [], set()
        for line in rows:
            sha, *ps = line.split()
            body = bodies[sha]
            if len(ps) > 1 and any(exists_at(self.main, rev) for rev in (sha, *ps)):
                part = merge_part(
                    "merges",
                    merge_key(main, sha, ps),
                    256,
                    lambda: dict(events=self.new_at_merge(sha, ps)),
                )
                events.extend(dict(e, key=tuple(e["key"])) for e in part["events"])
                drops.extend(par_inherited_dispositions(self, sha, ps, body))
            # A landing record declares the combination a squash or rebase made
            # (dl-par-landing): its events are owed like a merge's.
            for at, evidence, recorded in re.findall(
                r"^Reconciled: landing-event-v1 ([0-9a-f]{40}) ([0-9a-f]{64}) (\[.*\])$",
                body,
                re.M,
            ):
                try:
                    k = tuple(json.loads(recorded))
                except ValueError:
                    rejected.append(dict(commit=sha, reason="unreadable landing event"))
                    continue
                if at == sha or not self.ancestor(at, sha):
                    rejected.append(
                        dict(
                            commit=sha,
                            reason="landing event for a commit outside this history",
                        )
                    )
                    continue
                events.append(
                    dict(
                        origin=at, key=k, created_evidence=evidence, parent_evidence=[]
                    )
                )
            for origin, qid, ref, reason in _PAR_INHERITED_DISP_RE.findall(body):
                if self.ancestor(origin, sha) and origin != sha:
                    answered.add((origin, qid))
            by_digest = None
            for bound, tree_id, evidence, origins in assessment_rows.get(sha, []):
                expected = [] if bound == "-" else bound.split(",")
                if ps != expected:
                    rejected.append(
                        dict(commit=sha, reason="assessment parents or tree mismatch")
                    )
                    continue
                tree_expr = sha + "^{tree}"
                actual_tree = (
                    tree_oids.get(tree_expr) if tree_oids is not None else None
                )
                if actual_tree is None:
                    actual_tree = self.git("rev-parse", tree_expr)
                if tree_id != actual_tree:
                    rejected.append(
                        dict(commit=sha, reason="assessment parents or tree mismatch")
                    )
                    continue
                if by_digest is None:
                    snap = self.snapshot(sha)
                    keys = self.keys(snap) | {e["key"] for e in events}
                    for parent in ps:
                        keys |= self.keys(self.snapshot(parent))
                    by_digest = {}
                    for k in keys:
                        if ev := self.evidence(snap, k):
                            by_digest.setdefault(ev["digest"], []).append(k)
                matching = by_digest.get(evidence, [])
                if len(matching) != 1:
                    rejected.append(
                        dict(
                            commit=sha,
                            reason="assessment evidence does not identify one item",
                        )
                    )
                    continue
                item, owed = matching[0], []
                for origin in ([] if origins == "-" else origins.split(",")):
                    actual = sha if origin == "self" else origin
                    valid = (
                        len(ps) == 2
                        if origin == "self"
                        else actual != sha and self.ancestor(actual, sha)
                    )
                    if not valid or not [
                        e for e in events if e["origin"] == actual and e["key"] == item
                    ]:
                        break
                    owed.append(actual)
                else:
                    reviews.extend(
                        dict(commit=sha, origin=o, key=item, digest=evidence)
                        for o in owed
                    )
                    continue
                rejected.append(
                    dict(
                        commit=sha,
                        reason="assessment origin does not match this item or ancestry",
                    )
                )
        return dict(
            events=events,
            reviews=reviews,
            rejected=rejected,
            drops=drops,
            answered=sorted(answered),
        )

    def _current(self, head, history):
        current = self.snapshot(head)
        reviews = {
            (r["origin"], tuple(r["key"]), r["digest"]) for r in history["reviews"]
        }
        answered = set(map(tuple, history["answered"]))
        owed, resolved = {}, []
        for event in history["events"]:
            key = tuple(event["key"])
            ev = self.evidence(current, key)
            if ev is None:
                continue
            if (event["origin"], key, ev["digest"]) in reviews:
                resolved.append(event)
                continue
            group = (key, ev["digest"])
            if group not in owed:
                owed[group] = dict(
                    kind=key[0],
                    key=key,
                    evidence=ev["digest"],
                    excerpts=ev["excerpts"],
                    origins=[],
                )
            owed[group]["origins"].append(event["origin"])
        questions = list(owed.values())
        for q in questions:
            q["id"] = _pdigest(q["key"])[:16]
        for d in history["drops"]:
            qid = _pdigest(list(d["key"]))[:16]
            if (d["origin"], qid) in answered or _par_restored(self, head, d["q"]):
                continue
            q = d["q"]
            excerpt = (
                f"{q['kind']} at merge {d['origin'][:12]} (made outside the gate): "
                f"{_par_excerpt(q['introduced'] or q['base'] or '')}"
            )
            questions.append(
                dict(
                    kind="disposition",
                    key=d["key"],
                    evidence=q["digest"],
                    id=qid,
                    excerpts={f"{q['path']}#{q['passage']}": excerpt},
                    origins=[d["origin"]],
                    disposition=q,
                )
            )
        return dict(
            head=head,
            additional_questions=questions,
            resolved=resolved,
            rejected_reviews=history["rejected"],
        )


def par_merge_heads():
    # MERGE_HEAD is per-worktree state (never in the common dir), so the
    # resolved git dir names it without another git invocation.
    try:
        gitdir = git_dir_for()
    except (OSError, RuntimeError) as exc:
        raise ParallelError(str(exc) or "cannot resolve the git dir") from exc
    path = os.path.join(gitdir, "MERGE_HEAD")
    if not os.path.exists(path):
        return None
    with open(path) as f:
        return f.read().split()


def par_staged_basis():
    """(parents, tree) of the staged candidate: HEAD, plus MERGE_HEAD when a merge is paused."""
    head = head_commit(repo_root())
    parents = [head] if head else []
    other = par_merge_heads()
    if other:
        if len(other) != 1:
            raise ParallelError(
                f"exactly one MERGE_HEAD is supported, found {len(other)}; "
                "use separate two-parent merges, preserving any needed conflict "
                "resolution and clearing owed reviews before each subsequent merge"
            )
        expr = other[0] + "^{commit}"
        exprs = [expr]
        if head and _FULL_OID_RE.fullmatch(head) and _FULL_OID_RE.fullmatch(other[0]):
            exprs += [head + "^{commit}", head + "^{tree}", other[0] + "^{tree}"]
        batch = _batch_resolve_objects(exprs, cwd=os.getcwd())
        sha = batch.get(expr) if batch is not None else None
        if sha is None:
            sha = _pgit("rev-parse", "--verify", expr)
        parents.append(sha)
    return parents, write_tree_cached(None, lambda: _pgit("write-tree"))


def par_owed(sc, parents, tree):
    """The assessments a candidate with PARENTS and TREE owes (dl-par-assess):
    every relationship or status view whose evidence is new against all of its
    parents, at a merge; and inherited obligations whose evidence it changes
    against any parent. An unchanged inherited question can carry forward."""
    _prefetch_commit_trees(parents, cwd=str(sc.repo))
    pre_trees = []
    if isinstance(tree, str) and _FULL_OID_RE.fullmatch(tree):
        pre_trees.append(tree)
    parent_exprs = [p + "^{tree}" for p in parents if _FULL_OID_RE.fullmatch(p)]
    if parent_exprs:
        resolved_trees = _must_resolve_objects(parent_exprs, cwd=str(sc.repo))
        if resolved_trees:
            pre_trees.extend(oid for oid in resolved_trees if oid)
    pending_trees = [
        oid for oid in dict.fromkeys(pre_trees) if not sc.snapshot_cached(oid)
    ]
    _prefetch_tree_listings(pending_trees, cwd=str(sc.repo))
    before = sc.parent_snapshots(parents)
    now = sc.candidate_snapshot(tree)
    novel = set()
    if len(parents) == 2:
        keys = sc.keys(now)
        for prior in before:
            keys |= sc.keys(prior)
        for key in keys:
            ev = sc.evidence(now, key)
            if ev and not any(
                (old := sc.evidence(prior, key)) and old["digest"] == ev["digest"]
                for prior in before
            ):
                novel.add(key)
    inherited = (
        sc.scan(None, parents=parents, tree=tree)
        if parents
        else dict(additional_questions=[])
    )
    debt = {tuple(q["key"]): q for q in inherited["additional_questions"]}
    selected = set(novel)
    for key, q in debt.items():
        if q["kind"] != "disposition" and any(
            (was := sc.evidence(prior, key)) is None or was["digest"] != q["evidence"]
            for prior in before
        ):
            selected.add(key)
    questions = []
    for key in sorted(selected):
        ev = sc.evidence(now, key)
        if ev is None:
            continue
        origins = list(debt.get(key, {}).get("origins", []))
        if len(parents) == 2 and key in novel:
            origins.append("self")
        questions.append(
            dict(
                id=_pdigest(list(key))[:16],
                key=key,
                kind=key[0],
                evidence=ev["digest"],
                excerpts=ev["excerpts"],
                origins=sorted(set(origins)),
            )
        )
    return questions, inherited["additional_questions"]


_PAR_ACTIVE_CACHE = {}  # (cwd, env, shallow fingerprint, full oid) -> bool
_PAR_ACTIVE_LANDING_RE = re.compile(rb"(?m)^Reconciled: landing-v1 ")
_PAR_ACTIVE_SCHEMA = "par-active-v1"
_PAR_ACTIVE_LIMIT = 512
_PAR_ACTIVE_BYTES = 64


def _valid_par_active_payload(data):
    """The stored boolean for the exact shape, else None; never guesses at
    another type, an extra field or an oversized payload."""
    if not isinstance(data, dict) or set(data) != {"active"}:
        return None
    active = data["active"]
    if type(active) is not bool:
        return None
    try:
        if _merge_payload_size(data) > _PAR_ACTIVE_BYTES:
            return None
    except (TypeError, ValueError):
        return None
    return active


def _cached_par_active(object_env, parent):
    if object_env is None:
        return None
    return _persistent_get(
        "par_active",
        _persistent_merge_key(_PAR_ACTIVE_SCHEMA, object_env, parent),
        _valid_par_active_payload,
    )


def _store_par_active(object_env, parent, active):
    if (
        object_env is None
        or not isinstance(parent, str)
        or not _FULL_OID_RE.fullmatch(parent)
        or type(active) is not bool
    ):
        return
    _persistent_store(
        "par_active",
        _persistent_merge_key(_PAR_ACTIVE_SCHEMA, object_env, parent),
        {"active": active},
        _PAR_ACTIVE_LIMIT,
        _valid_par_active_payload,
    )


def _par_active_legacy(parent):
    """The original bounded probes, kept as the exact fallback."""
    if _pgit("rev-list", "--merges", "-n", "1", parent):
        return True
    return bool(
        _pgit("rev-list", "-n", "1", "--grep=^Reconciled: landing-v1 ", parent)
        or _pgit("ls-tree", "--full-tree", parent, "--", PAR_ARCHIVE)
    )


def _par_active_history(parent):
    """True when history holds a merge or a landing-record message, False when
    it holds neither, and None when the traversal cannot be read.

    Git has no single filter for merge commits OR landing messages (`--grep`
    and `--merges` intersect); one `git log -z` traversal reads both per commit.
    """
    r = subprocess.run(
        [
            "git",
            "log",
            "--no-show-signature",
            "--no-notes",
            "-z",
            "--format=%H%x09%P%x09%x00%B",
            parent,
        ],
        capture_output=True,
    )
    raw = r.stdout
    if r.returncode or not raw or raw[-1:] != b"\0":
        return None
    fields = raw[:-1].split(b"\0")
    if len(fields) % 2:
        return None
    for at in range(0, len(fields), 2):
        header, message = fields[at], fields[at + 1]
        cols = header.split(b"\t")
        if len(cols) != 3 or cols[2]:
            return None
        oid = cols[0]
        if not (len(oid) in (40, 64) and all(c in b"0123456789abcdef" for c in oid)):
            return None
        parents = cols[1].split()
        if any(
            not (len(p) in (40, 64) and all(c in b"0123456789abcdef" for c in p))
            for p in parents
        ):
            return None
        if len(parents) > 1 or _PAR_ACTIVE_LANDING_RE.search(message):
            return True
    return False


def par_active(parents):
    """Merge checks apply to a merge, and to any commit whose history holds a
    merge or a landing record."""
    if len(parents) > 1:
        return True
    if not parents:
        return False
    parent = parents[0]
    cwd, env = os.getcwd(), _repo_env_tag()
    cache_key = None
    object_env = None
    full_oid = isinstance(parent, str) and bool(_FULL_OID_RE.fullmatch(parent))
    if full_oid:
        facts = _REPO_FACTS.get((cwd, env))
        shallow_path = facts.get("shallow_path") if facts else None
        shallow = _stat_fp(shallow_path or os.path.join(cwd, ".git", "shallow"))
        cache_key = (cwd, env, shallow, parent)
        if cache_key in _PAR_ACTIVE_CACHE:
            return _PAR_ACTIVE_CACHE[cache_key]
        object_env = _persistent_object_environment(cwd)
        cached = _cached_par_active(object_env, parent)
        if cached is not None:
            _PAR_ACTIVE_CACHE[cache_key] = cached
            return cached
    history = _par_active_history(parent)
    if history is None:
        active = _par_active_legacy(parent)
    elif history:
        active = True
    else:
        active = bool(_pgit("ls-tree", "--full-tree", parent, "--", PAR_ARCHIVE))
    if cache_key is not None:
        _PAR_ACTIVE_CACHE[cache_key] = active
    if full_oid and history is not None:
        _store_par_active(object_env, parent, active)
    return active


# ---- discarded-change dispositions -----------------------------------------

_PAR_RELATION_ATTRS = ("href", "rel", "src")
_PAR_VOID = {
    "area",
    "base",
    "br",
    "col",
    "embed",
    "hr",
    "img",
    "input",
    "link",
    "meta",
    "source",
    "track",
    "wbr",
}


_PAR_BLOCKS = {
    "p",
    "li",
    "tr",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "dt",
    "dd",
    "pre",
    "blockquote",
    "caption",
    "figcaption",
    "title",
    "summary",
}


class _Passages(HTMLParser):
    """Text of every id'd element, minus the text of id'd elements inside it;
    link targets are part of a passage's evidence. Text outside every id'd
    element is kept block by block (each paragraph, row, item or heading
    without an id, plus loose text), so a change to one block is judged on
    that block alone (watch-parblocks)."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack, self.text, self.seen, self.blocks = [], {}, {}, []

    def _owner(self):
        for _, key, _ in reversed(self.stack):
            if key:
                return key
        return None

    def _sink(self):
        """Where text goes: its id'd owner, else the open unkeyed block, else a loose block."""
        owner = self._owner()
        if owner:
            return self.text[owner]
        for _, _, block in reversed(self.stack):
            if block is not None:
                return self.blocks[block]
        self.blocks.append([])
        return self.blocks[-1]

    def _relations(self, tag, a):
        names = sorted(
            k
            for k in a
            if k in _PAR_RELATION_ATTRS or k == "alt" or k.startswith("data-")
        )
        rel = [f"{k}={a[k] or ''}" for k in names]
        if rel:
            self._sink().append(f" ⟨{tag} {' '.join(rel)}⟩ ")

    def _gap(self, tag):
        """Cells and line breaks separate words, as a reader sees them."""
        if tag in ("td", "th", "br") and (
            self._owner() or any(b is not None for _, _, b in self.stack)
        ):
            self._sink().append(" ")

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        self._gap(tag)
        if tag in _PAR_VOID:
            self._relations(tag, a)
            return
        key, block = None, None
        if a.get("id"):
            n = self.seen.get(a["id"], 0)
            self.seen[a["id"]] = n + 1
            key = a["id"] if n == 0 else f"{a['id']}#{n + 1}"
            self.text[key] = []
        elif (
            tag in _PAR_BLOCKS
            and self._owner() is None
            and all(b is None for _, _, b in self.stack)
        ):
            self.blocks.append([])
            block = len(self.blocks) - 1
        self.stack.append((tag, key, block))
        self._relations(tag, a)

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                del self.stack[i:]
                return

    def handle_data(self, data):
        if data.strip() or self._owner():
            self._sink().append(data)


_PAR_TEXT = "(text)"


def _par_passages(path, data):
    """{id: text} for every id'd element, and under "(text)" the tuple of the
    file's unkeyed blocks in document order."""
    if data is None:
        return {}
    if not path.endswith((".html", ".htm")):
        preview = (
            data[:200].decode(errors="replace")
            if b"\0" not in data[:8192]
            else "(binary)"
        )
        return {"(file)": hashlib.sha256(data).hexdigest() + " " + preview}
    p = _Passages()
    p.feed(data.decode(errors="replace"))
    p.close()
    norm = lambda parts: re.sub(r"\s+", " ", "".join(parts)).strip()
    out = {k: norm(v) for k, v in p.text.items()}
    out[_PAR_TEXT] = tuple(t for t in (norm(b) for b in p.blocks) if t)
    return out


def _par_block_changes(base, parent):
    """Each run of unkeyed blocks a parent changed: (removed, added), matched
    by content so a block moved by an unrelated insertion is not a change."""
    import difflib

    sm = difflib.SequenceMatcher(None, base, parent, autojunk=False)
    return [
        (tuple(base[i1:i2]), tuple(parent[j1:j2]))
        for op, i1, i2, j1, j2 in sm.get_opcodes()
        if op != "equal"
    ]


def _par_tree_files_from_raw(cwd, tree):
    if not isinstance(tree, str):
        return None
    base, env = _tree_cache_base(cwd), _repo_env_tag()
    target = os.path.abspath(cwd) if cwd else os.path.abspath(os.getcwd())
    object_env = _persistent_object_environment(target)
    tree_oid = None
    if _FULL_OID_RE.fullmatch(tree):
        tree_oid = tree
    elif tree.endswith("^{tree}") and _FULL_OID_RE.fullmatch(tree[:-7]):
        for lookup in dict.fromkeys((target, base)):
            tree_oid = _OBJECT_RESOLUTIONS.get((lookup, env, tree))
            if tree_oid:
                break
        if tree_oid is None:
            tree_oid = _cached_object_peel(object_env, env, target, tree)
    if tree_oid is None:
        return None
    key = (base, env, tree_oid)
    pair = _TREE_LISTINGS.get(key)
    if pair is None:
        pair = _cached_tree_pair(object_env, tree_oid)
        if pair is not None:
            _TREE_LISTINGS[key] = pair
    if pair is None and (base, env, tree_oid) in _TREE_OBJECTS:
        pair = _tree_listing_pair(base, env, tree_oid)
        if pair is not None:
            _remember_tree_pair(object_env, base, env, tree_oid, pair)
    return dict(pair[1]) if pair is not None else None


def _par_tree_files(tree):
    cwd = os.getcwd()
    key = (cwd, tree)
    cached = _PAR_TREE_FILES.get(key)
    if cached is not None:
        return dict(cached)
    raw = _par_tree_files_from_raw(cwd, tree)
    if raw is not None:
        _PAR_TREE_FILES[key] = raw
        return dict(raw)
    r = subprocess.run(
        ["git", "ls-tree", "--full-tree", "-r", "-z", tree], capture_output=True
    )
    if r.returncode:
        raise ParallelError(f"cannot list tree {tree[:12]}")
    out = {}
    for ent in r.stdout.split(b"\0"):
        if ent:
            meta, path = ent.split(b"\t", 1)
            mode, _, oid = meta.decode().split()
            out[os.fsdecode(path)] = (mode, oid)
    _PAR_TREE_FILES[key] = out
    return dict(out)


def _par_blob(oid):
    if oid is None:
        return None
    base = _blob_cache_base(os.getcwd())
    key = _blob_cache_key(base, oid)
    cached = _PAR_BLOBS.get(key)
    if cached is not None:
        return cached
    r = subprocess.run(["git", "cat-file", "blob", oid], capture_output=True)
    if r.returncode:
        raise ParallelError(f"cannot read blob {oid[:12]}")
    _PAR_BLOBS[key] = r.stdout
    return r.stdout


_PAR_TREE_FILES = {}  # (cwd, tree argument) -> {path: (mode, oid)}
_PAR_BLOBS = {}  # (cwd/repo/object-env identity, blob oid) -> raw bytes, shared with prefetch_blobs


def _par_blob_batch(oids):
    """Read OIDS through one `cat-file --batch`, strictly parsing every
    record. Any malformed response raises ParallelError so the caller can
    fall back to the exact individual reads. A fully valid batch is recorded
    in the shared raw-blob cache for the current cwd and object environment."""
    wanted = list(dict.fromkeys(oids))
    if not wanted:
        return {}
    base = _blob_cache_base(os.getcwd())
    r = subprocess.run(
        ["git", "cat-file", "--batch"],
        input="".join(oid + "\n" for oid in wanted).encode("ascii"),
        capture_output=True,
    )
    if r.returncode:
        raise ParallelError(
            r.stderr.decode(errors="replace").strip() or "git cat-file --batch failed"
        )
    out, pos, got = r.stdout, 0, {}
    for oid in wanted:
        nl = out.find(b"\n", pos)
        if nl < 0:
            raise ParallelError(f"cannot read blob {oid[:12]}")
        header = out[pos:nl].split()
        pos = nl + 1
        if len(header) != 3 or header[1] != b"blob":
            raise ParallelError(f"cannot read blob {oid[:12]}")
        try:
            returned, size = header[0].decode("ascii"), int(header[2])
        except (UnicodeDecodeError, ValueError):
            raise ParallelError(f"cannot read blob {oid[:12]}")
        if returned != oid:
            raise ParallelError(f"cannot read blob {oid[:12]}")
        data = out[pos : pos + size]
        if len(data) != size:
            raise ParallelError(f"cannot read blob {oid[:12]}")
        pos += size
        if pos >= len(out) or out[pos : pos + 1] != b"\n":
            raise ParallelError(f"cannot read blob {oid[:12]}")
        pos += 1
        got[oid] = data
    if out[pos:].strip():
        raise ParallelError("git cat-file --batch returned extra data")
    for oid, data in got.items():
        _PAR_BLOBS[_blob_cache_key(base, oid)] = data
    return got


def _par_prefetch_blobs(T):
    """One batch read of the blobs this disposition walk will need. Tree data
    is already shared; individual reads remain the exact fallback."""
    sides = ("base", 0, 1, "final")
    oids = []

    def add(side, path):
        entry = T[side].get(path)
        if entry and entry[0].startswith(("100", "120")):
            oids.append(entry[1])

    for i in (0, 1):
        for path in set(T["base"]) | set(T[i]):
            if T["base"].get(path) == T[i].get(path):
                continue
            for side in ("base", i, "final"):
                add(side, path)
    for path in T[0].keys() & T[1].keys() & T["base"].keys() & T["final"].keys():
        entries = [T[side][path] for side in sides]
        ids = [oid for _, oid in entries]
        if (
            not path.endswith((".html", ".htm"))
            and len(set(ids)) == 4
            and all(mode.startswith("100") for mode, _ in entries)
        ):
            for side in sides:
                add(side, path)
    wanted = list(dict.fromkeys(oids))
    base = _blob_cache_base(os.getcwd())
    missing = [oid for oid in wanted if _blob_cache_key(base, oid) not in _PAR_BLOBS]
    if not missing:
        return
    try:
        got = _par_blob_batch(missing)
    except ParallelError:
        for oid in missing:
            try:
                _par_blob(oid)
            except ParallelError:
                # A prefetch may name a blob the walk would not actually
                # read; the walk raises for it only if it truly needs it.
                pass
        return
    for oid, data in got.items():
        _PAR_BLOBS[_blob_cache_key(base, oid)] = data


def _par_h(*parts):
    m = hashlib.sha256()
    for p in parts:
        m.update(b"\x01absent" if p is None else b"\x02" + p.encode())
        m.update(b"\0")
    return m.hexdigest()


def _par_disjoint_text(base, left, right, final):
    """True only when the candidate exactly composes both sets of base-relative line edits."""
    import difflib

    if any(
        data is None or b"\0" in data or len(data) > 2_000_000
        for data in (base, left, right, final)
    ):
        return False
    original = base.splitlines(keepends=True)
    edits = set()
    for version in (left, right):
        lines = version.splitlines(keepends=True)
        for tag, i, j, a, b in difflib.SequenceMatcher(
            None, original, lines
        ).get_opcodes():
            if tag != "equal":
                edits.add((i, j, tuple(lines[a:b])))
    result, offset, last_start = [], 0, -1
    for start, end, replacement in sorted(edits):
        if start < offset or start == last_start:
            return False
        result.extend(original[offset:start])
        result.extend(replacement)
        offset, last_start = end, start
    result.extend(original[offset:])
    return b"".join(result) == final


# ---- per-merge disposition memo --------------------------------------------
# par_dispositions reads every tree and blob a merge's parents and candidate
# name. A historical merge's inputs never change, so memoize its immutable
# result under the complete identity of that computation: schema, merge base,
# ordered parents, candidate tree, parser/tool and the ambient Git object
# environment. HEAD is deliberately absent: advancing it must not discard a
# historical merge. Main/collection are absent because this function reads
# only these trees; file modes ride in the trees. Transaction state, deletable
# (dl-scanmemo, diag-gatecost).

_PAR_DISPOSITION_SCHEMA = "dispositions-v1"
_PAR_DISPOSITION_LIMIT = 128
_PAR_REFS_SECTION = "par_refs"
_PAR_REFS_SCHEMA = "par-refs-v1"
_PAR_REFS_LIMIT = 16
_PAR_REFS_BYTES = 256 * 1024

_PAR_OBJECT_ENV = None
_PAR_REFS_CACHE = {}  # (common dir, env, ref fingerprint) -> (rc, stdout, stderr)


def _par_common_dir_fast(target=None):
    """Best-effort common git dir for ref fingerprinting without a subprocess:
    a cached bundled fact, GIT_COMMON_DIR/GIT_DIR, or the .git pointer walk."""
    if os.environ.get("GIT_COMMON_DIR"):
        return os.path.abspath(os.environ["GIT_COMMON_DIR"])
    target = os.path.abspath(target) if target else os.path.abspath(os.getcwd())
    env = _repo_env_tag()
    facts = _REPO_FACTS.get((target, env))
    if facts is None:
        root = _ROOTS.get((target, env))
        if root is not None:
            facts = _REPO_FACTS.get((os.path.abspath(root), env))
    if facts is not None and facts.get("common"):
        return facts["common"]
    if os.environ.get("GIT_DIR"):
        d = os.path.abspath(os.path.join(target, os.environ["GIT_DIR"]))
    else:
        cur = target
        d = None
        while True:
            candidate = os.path.join(cur, ".git")
            if os.path.isdir(candidate):
                d = candidate
                break
            if os.path.isfile(candidate):
                try:
                    with open(candidate, encoding="utf-8") as f:
                        line = f.read().strip()
                except OSError:
                    return None
                if not line.startswith("gitdir:"):
                    return None
                target = line[len("gitdir:") :].strip()
                d = os.path.abspath(os.path.join(cur, target))
                break
            parent = os.path.dirname(cur)
            if parent == cur:
                return None
            cur = parent
    marker = os.path.join(d, "commondir")
    if os.path.isfile(marker):
        try:
            with open(marker, encoding="utf-8") as f:
                target = f.read().strip()
        except OSError:
            return None
        if target:
            return os.path.abspath(os.path.join(d, target))
    return d


def _par_ref_fingerprint(common):
    """Files Git rewrites when refs in the two namespaces we read move: loose
    ref files under their namespaces (or their disappearance) and packed-refs."""
    parts = [_stat_fp(os.path.join(common, "packed-refs"))]
    for namespace in ("refs/replace", PAR_SEEN):
        base = os.path.join(common, *namespace.split("/"))
        entries = []
        try:
            for root, dirs, files in os.walk(base):
                dirs.sort()
                files.sort()
                for name in files:
                    path = os.path.join(root, name)
                    entries.append((os.path.relpath(path, base), _stat_fp(path)))
        except OSError:
            pass
        parts.append((namespace, tuple(entries)))
    return tuple(parts)


def _blob_cache_base(target):
    """The repository and object-environment identity for one raw blob read,
    computed without a Git process and independent of whether repository facts
    are already cached. Equal keys mean the same cwd/target, env, repository,
    repository config and replace/packed-ref state, so unrelated repositories,
    cwds or object environments never share blob bytes."""
    target = os.path.abspath(target) if target else os.path.abspath(os.getcwd())
    env = _repo_env_tag()
    common = None
    try:
        common = _par_common_dir_fast(target)
    except (OSError, RuntimeError, TypeError, ValueError):
        common = None
    common = os.path.abspath(common) if common else None
    config = None
    refs = None
    if common:
        config = tuple(
            (path, _stat_fp(path))
            for path in (
                os.path.join(common, "config"),
                os.path.join(common, "config.worktree"),
            )
        )
        try:
            refs = _par_ref_fingerprint(common)
        except (OSError, TypeError, ValueError):
            refs = None
    return (target, env, common, config, refs)


def _blob_cache_key(base, oid):
    return (*base, oid)


def _par_ref_fingerprint_safe(common):
    """The ref fingerprint for persistent reuse, or None when the ref state is
    unreadable or not a plain loose-ref store the fingerprint can observe."""

    def walk_error(exc):
        raise exc

    packed = os.path.join(common, "packed-refs")
    if os.path.lexists(packed):
        if not os.path.isfile(packed):
            return None
        packed_fp = _stat_fp(packed)
        if packed_fp is None:
            return None
    else:
        packed_fp = None
    parts = [packed_fp]
    for namespace in ("refs/replace", PAR_SEEN):
        base = os.path.join(common, *namespace.split("/"))
        entries = []
        if os.path.lexists(base):
            if not os.path.isdir(base):
                return None
            try:
                for root, dirs, files in os.walk(base, onerror=walk_error):
                    dirs.sort()
                    files.sort()
                    for name in files:
                        path = os.path.join(root, name)
                        fp = _stat_fp(path)
                        if fp is None:
                            return None
                        entries.append((os.path.relpath(path, base), fp))
            except OSError:
                return None
        parts.append((namespace, tuple(entries)))
    return tuple(parts)


def _par_refs_backend_safe(common, gitdir=None):
    """True only when the ref backend is files, whose state the fingerprint
    observes. Reftable data and repository config are checked directly, with
    no Git process; an unreadable or included config is refused, not guessed."""
    if os.path.lexists(os.path.join(common, "reftable")):
        return False
    params = os.environ.get("GIT_CONFIG_PARAMETERS", "").lower()
    if "refstorage" in params or "reftable" in params or "include" in params:
        return False
    count = os.environ.get("GIT_CONFIG_COUNT")
    if count:
        if not (
            count.isdecimal() and len(count) < 10 and int(count) <= len(os.environ)
        ):
            return False
        for i in range(int(count)):
            key = os.environ.get(f"GIT_CONFIG_KEY_{i}", "")
            value = os.environ.get(f"GIT_CONFIG_VALUE_{i}", "")
            norm = _config_key(key)
            if norm[0] in ("include", "includeif"):
                return False
            if (
                norm
                in (
                    ("extensions", "", "refstorage"),
                    ("core", "", "refstorage"),
                )
                and value.strip().lower() != "files"
            ):
                return False
    paths = [os.path.join(common, "config")]
    if gitdir:
        worktree_config = os.path.join(gitdir, "config.worktree")
        if os.path.abspath(worktree_config) != os.path.abspath(paths[0]):
            paths.append(worktree_config)
    for path in paths:
        if not os.path.exists(path):
            if os.path.lexists(path):
                return False
            continue
        try:
            with open(path, encoding="utf-8", errors="surrogateescape") as f:
                text = f.read()
        except OSError:
            return False
        section = None
        for raw in text.splitlines():
            line = raw.strip()
            if not line or line[0] in "#;":
                continue
            if line.startswith("["):
                end = line.find("]")
                if end < 0:
                    return False
                header = line[1:end].strip()
                if not header:
                    return False
                name = header.split(None, 1)[0].strip('"').lower()
                if name in ("include", "includeif"):
                    return False
                section = name
                continue
            if section in ("extensions", "core"):
                key, sep, value = line.partition("=")
                if key.strip().lower() == "refstorage":
                    value = value.strip().strip('"').lower() if sep else ""
                    if value != "files":
                        return False
    return True


def _par_refs_cache_key(object_env, common, env, fingerprint):
    identity = dict(
        schema=_PAR_REFS_SCHEMA,
        object_env=object_env,
        common=(common, os.path.realpath(common)),
        env=env,
        refs=fingerprint,
    )
    return _persistent_merge_key(_PAR_REFS_SCHEMA, _pdigest(identity))


def _par_refs_persist_key(common):
    """The complete identity for a persistent ref read, or None when it cannot
    be established without spawning Git. Bundled repository facts supply the
    repository, object format and replace state; the ref fingerprint covers
    the two namespaces and packed-refs."""
    if common is None:
        return None
    cwd = os.getcwd()
    env = _repo_env_tag()
    facts = _REPO_FACTS.get((cwd, env))
    if facts is None:
        root = _ROOTS.get((cwd, env))
        if root is not None:
            facts = _REPO_FACTS.get((os.path.abspath(root), env))
    if (
        facts is None
        or not facts.get("common")
        or not facts.get("object_format")
        or os.path.abspath(facts["common"]) != os.path.abspath(common)
    ):
        return None
    object_env = _persistent_object_environment(cwd, shared=False)
    if object_env is None:
        return None
    if not _par_refs_backend_safe(common, facts.get("gitdir")):
        return None
    fingerprint = _par_ref_fingerprint_safe(common)
    if fingerprint is None:
        return None
    return _par_refs_cache_key(object_env, common, env, fingerprint)


def _valid_par_ref_line(line):
    parts = line.split(" ")
    if len(parts) != 2:
        return False
    oid, ref = parts
    if not _FULL_OID_RE.fullmatch(oid) or not ref:
        return False
    if not (
        ref == "refs/replace"
        or ref.startswith("refs/replace/")
        or ref == PAR_SEEN
        or ref.startswith(PAR_SEEN + "/")
    ):
        return False
    return not any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in ref)


def _valid_par_refs_stdout(out):
    if not isinstance(out, str) or "\0" in out or "\r" in out:
        return False
    if out == "":
        return True
    if not out.endswith("\n"):
        return False
    lines = out[:-1].split("\n")
    if any(not line for line in lines):
        return False
    return all(_valid_par_ref_line(line) for line in lines)


def _valid_par_refs_payload(data):
    if not isinstance(data, dict) or set(data) != {"returncode", "stdout", "stderr"}:
        return None
    rc, out, err = data["returncode"], data["stdout"], data["stderr"]
    if isinstance(rc, bool) or not isinstance(rc, int) or rc != 0:
        return None
    if not isinstance(out, str) or not isinstance(err, str) or err != "":
        return None
    if not _valid_par_refs_stdout(out):
        return None
    try:
        if _merge_payload_size(data) > _PAR_REFS_BYTES:
            return None
    except (TypeError, ValueError):
        return None
    return (0, out, "")


def _cached_par_refs(persist_key):
    if persist_key is None:
        return None
    return _persistent_get(_PAR_REFS_SECTION, persist_key, _valid_par_refs_payload)


def _store_par_refs(persist_key, result):
    if persist_key is None or not isinstance(result, tuple) or len(result) != 3:
        return
    rc, out, err = result
    data = {"returncode": rc, "stdout": out, "stderr": err}
    _persistent_store(
        _PAR_REFS_SECTION,
        persist_key,
        data,
        _PAR_REFS_LIMIT,
        _valid_par_refs_payload,
    )


def _par_ref_reads():
    """One read of refs/replace and refs/lspec/remote-claims per process while
    the ref state is unchanged. L1 is this process, keyed by common dir, env
    and ref fingerprint. L2 is the bounded par_refs section of merge.json,
    stored only for successful, strictly well-formed output under a complete
    identity established without a new Git process; any unreadable, invalid or
    oversized entry is a miss that falls back to git. Returns (rc, stdout,
    stderr)."""
    common = _par_common_dir_fast()
    key = None
    if common is not None:
        key = (common, _repo_env_tag(), _par_ref_fingerprint(common))
        cached = _PAR_REFS_CACHE.get(key)
        if cached is not None:
            return cached
    try:
        persist_key = _par_refs_persist_key(common)
    except Exception:
        persist_key = None
    cached = _cached_par_refs(persist_key)
    if cached is not None:
        if key is not None:
            _PAR_REFS_CACHE[key] = cached
        return cached
    r = subprocess.run(
        [
            "git",
            "for-each-ref",
            "--format=%(objectname) %(refname)",
            "refs/replace",
            PAR_SEEN,
        ],
        capture_output=True,
        text=True,
    )
    cached = (r.returncode, r.stdout, r.stderr)
    if key is not None and r.returncode == 0:
        _PAR_REFS_CACHE[key] = cached
    _store_par_refs(persist_key, cached)
    return cached


def _invalidate_par_refs():
    """Drop cached ref reads after a fetch or ref-mutating command."""
    global _PAR_OBJECT_ENV
    _PAR_REFS_CACHE.clear()
    _MERGE_BASE_MEMO.clear()
    _ANCESTRY_OBJECT_ENV.clear()
    _MUTABLE_RESOLUTIONS.clear()
    _PAR_OBJECT_ENV = None


def _par_ref_entries():
    """[(sha, refname)] from the shared ref read; raises like _pgit did."""
    rc, out, err = _par_ref_reads()
    if rc:
        raise ParallelError(
            err.strip()
            or "git for-each-ref --format=%(objectname) %(refname) refs/replace "
            + PAR_SEEN
            + " failed"
        )
    entries = []
    for line in out.splitlines():
        if not line:
            continue
        sha, ref = line.split(" ", 1)
        entries.append((sha, ref))
    return entries


def par_object_environment_tag():
    """The ambient Git object reads that tree ids alone do not name. Replace
    refs may change what an otherwise identical object id means; the object
    format and GIT_NO_REPLACE_OBJECTS choose which reads apply. The object
    format comes from the bundled repository facts when available; refs/replace
    shares one per-process ref read with the claim refs, revalidated by ref
    fingerprint; forget_history clears it."""
    global _PAR_OBJECT_ENV
    try:
        facts = _repo_facts(os.getcwd())
    except OSError:
        facts = None
    if facts is not None:
        fmt = facts["object_format"]
    else:
        r = _pgit("rev-parse", "--show-object-format", check=False)
        fmt = r.stdout.strip() if not r.returncode else ""
    rc, out, _ = _par_ref_reads()
    replace = ""
    if not rc:
        lines = []
        for line in out.splitlines():
            if not line:
                continue
            sha, ref = line.split(" ", 1)
            if ref == "refs/replace" or ref.startswith("refs/replace/"):
                lines.append(f"{sha} {ref}")
        replace = "\n".join(lines)
    _PAR_OBJECT_ENV = _pdigest(
        dict(
            format=fmt,
            replace=replace,
            no_replace=os.environ.get("GIT_NO_REPLACE_OBJECTS", ""),
        )
    )
    return _PAR_OBJECT_ENV


def par_disposition_key(base, parents, tree):
    """The complete identity of one par_dispositions computation. Parent order
    is preserved; HEAD is not here."""
    return "\0".join(
        (
            _PAR_DISPOSITION_SCHEMA,
            parser_tag(),
            sys.version,
            sys.platform,
            sys.getfilesystemencoding(),
            sys.getfilesystemencodeerrors(),
            par_object_environment_tag(),
            base,
            *parents,
            tree,
        )
    )


def disposition_store():
    store = merge_store()
    entries = store.get("dispositions")
    if not isinstance(entries, dict):
        entries = {}
        store["dispositions"] = entries
    return entries


def cached_par_dispositions(key):
    """RESULT for KEY when the stored entry is intact and this schema, else
    None. A malformed entry is a miss, never an answer."""
    entry = disposition_store().get(key)
    if not isinstance(entry, dict):
        return None
    if entry.get("schema") != _PAR_DISPOSITION_SCHEMA:
        return None
    result, digest = entry.get("result"), entry.get("digest")
    if not isinstance(result, list) or not isinstance(digest, str):
        return None
    if _pdigest(result) != digest:
        return None
    return json.loads(json.dumps(result))


def store_par_dispositions(key, result):
    """Record RESULT for KEY; merge.json is written by flush_merges. Bounded
    to 128 entries; dropping one costs a walk, never an answer."""
    if not isinstance(key, str):
        raise TypeError(f"disposition memo key must be a str, not {type(key).__name__}")
    entries = disposition_store()
    entries[key] = dict(
        schema=_PAR_DISPOSITION_SCHEMA,
        digest=_pdigest(result),
        result=json.loads(json.dumps(result)),
    )
    while len(entries) > _PAR_DISPOSITION_LIMIT:
        entries.pop(next(iter(entries)))
    _MERGE_DIRTY.add(merge_cache_path())


def par_dispositions(parents, tree):
    """Every change a parent made since the merge base that TREE does not keep
    (dl-par-dispose). Question ids come from the change alone, so either parent
    order asks the same question."""
    if len(parents) != 2:
        return []
    names = [p + "^{commit}" for p in parents]
    present = _objects_exist(names)
    for p, name in zip(parents, names):
        if not present[name]:
            raise ParallelIncomplete(f"parent {p[:12]} is not in this repository")
    if par_is_shallow() != "false":
        raise ParallelIncomplete(
            "this is a shallow clone, so the merge base cannot be trusted (git fetch --unshallow)"
        )
    bases = _pgit("merge-base", "--all", parents[0], parents[1]).split()
    if len(bases) != 1:
        raise ParallelError(f"exactly one merge base is required, found {len(bases)}")
    key = par_disposition_key(bases[0], parents, tree)
    cached = cached_par_dispositions(key)
    if cached is not None:
        return cached
    tree_specs = [bases[0] + "^{tree}", tree, *(p + "^{tree}" for p in parents)]
    _prefetch_tree_listings(tree_specs, cwd=os.getcwd())
    T = {"base": _par_tree_files(bases[0] + "^{tree}"), "final": _par_tree_files(tree)}
    for i, p in enumerate(parents):
        T[i] = _par_tree_files(p + "^{tree}")
    _par_prefetch_blobs(T)
    cache, changes = {}, {}

    def P(side, path):
        if (side, path) not in cache:
            entry = T[side].get(path)
            parts = {}
            if entry:
                mode, oid = entry
                if mode == "160000":
                    parts["(submodule commit)"] = oid
                elif mode == "120000":
                    parts["(symlink target)"] = os.fsdecode(_par_blob(oid))
                elif path not in combined:
                    parts = _par_passages(path, _par_blob(oid))
                # The tree records executability, file type and even empty files.
                parts["(git file mode)"] = mode
            cache[(side, path)] = parts
        return cache[(side, path)]

    combined = set()
    for path in T[0].keys() & T[1].keys() & T["base"].keys() & T["final"].keys():
        entries = [T[side][path] for side in ("base", 0, 1, "final")]
        ids = [oid for mode, oid in entries]
        if (
            not path.endswith((".html", ".htm"))
            and len(set(ids)) == 4
            and all(mode.startswith("100") for mode, _ in entries)
        ):
            if _par_disjoint_text(*(_par_blob(oid) for oid in ids)):
                combined.add(path)
    for i, p in enumerate(parents):
        for path in sorted(set(T["base"]) | set(T[i])):
            if T["base"].get(path) == T[i].get(path):
                continue
            bp, pp = P("base", path), P(i, path)
            for pid in sorted(set(bp) | set(pp)):
                bt, pt = bp.get(pid), pp.get(pid)
                if bt == pt:
                    continue
                if pid == _PAR_TEXT:
                    for removed, added in _par_block_changes(bt or (), pt or ()):
                        qid = _par_h(
                            "blocks", path, "\x1e".join(removed), "\x1e".join(added)
                        )[:16]
                        label = (added or removed)[0]
                        q = changes.setdefault(
                            qid,
                            dict(
                                id=qid,
                                path=path,
                                passage=f"(text: {label[:60]})",
                                blocks=(removed, added),
                                base="\n".join(removed) or None,
                                introduced="\n".join(added) or None,
                                by=[],
                            ),
                        )
                        q["by"].append(p)
                    continue
                qid = _par_h("change", path, pid, bt, pt)[:16]
                q = changes.setdefault(
                    qid,
                    dict(id=qid, path=path, passage=pid, base=bt, introduced=pt, by=[]),
                )
                q["by"].append(p)
    out = []
    for qid, q in sorted(
        changes.items(), key=lambda kv: (kv[1]["path"], kv[1]["passage"], kv[0])
    ):
        if "blocks" in q:
            removed, added = q.pop("blocks")
            final = P("final", q["path"]).get(_PAR_TEXT, ())
            sources = [
                P(i, q["path"]).get(_PAR_TEXT, ())
                for i, parent in enumerate(parents)
                if parent in q["by"]
            ]
            q["minimum"] = {
                b: max(source.count(b) for source in sources) for b in added
            }
            q["maximum"] = {
                b: min(source.count(b) for source in sources)
                for b in removed
                if b not in added
            }
            missing = [b for b, count in q["minimum"].items() if final.count(b) < count]
            back = [b for b, count in q["maximum"].items() if final.count(b) > count]
            if not missing and not back:
                continue
            if not added:
                kind = "deletion reverted"
            elif back and len(missing) == len(set(added)):
                kind = "reverted"
            else:
                kind = "dropped" if missing else "superseded"
            present = [b for b in dict.fromkeys(removed + added) if b in final]
            q.update(
                final="\n".join(present) or None,
                kind=kind,
                base_commit=bases[0],
                digest=_par_h(
                    "evidence",
                    qid,
                    *[
                        f"{b}\x1f{final.count(b)}"
                        for b in dict.fromkeys(removed + added)
                    ],
                ),
            )
            out.append(q)
            continue
        ft = P("final", q["path"]).get(q["passage"])
        if ft == q["introduced"]:
            continue
        if q["introduced"] is None:
            kind = "deletion reverted" if ft == q["base"] else "deletion superseded"
        elif ft is None:
            kind = "dropped"
        elif ft == q["base"]:
            kind = "reverted"
        else:
            kind = "superseded"
        q.update(
            final=ft,
            kind=kind,
            base_commit=bases[0],
            digest=_par_h("evidence", qid, ft),
        )
        out.append(q)
    store_par_dispositions(key, out)
    return out


def par_origin(q, limit=500):
    """The commit that introduced Q's change, when the source parent's history
    establishes it (dl-par-notice): exactly one commit since the merge base
    changed the passage, and it changed the merge base's text straight to the
    text the parent carries. Otherwise None: several contributors, an
    ambiguous merge, text outside id'd elements, or a change both parents made
    leave the source parent alone as the accurate attribution. Display only;
    records bind to the merge's parents and tree, never to this."""
    if (
        q["passage"].startswith(("(text", "(git ", "(submodule ", "(symlink "))
        or len(q["by"]) != 1
    ):
        return None
    parent, path, pid = q["by"][0], q["path"], q["passage"]
    r = subprocess.run(
        ["git", "rev-list", "--parents", f"{q['base_commit']}..{parent}"],
        capture_output=True,
        text=True,
    )
    lines = r.stdout.split("\n") if not r.returncode else []
    lines = [l.split() for l in lines if l.strip()]
    if not lines or len(lines) > limit:
        return None
    seen = {}

    def text(rev):
        if rev not in seen:
            b = subprocess.run(
                ["git", "rev-parse", "-q", "--verify", f"{rev}:{path}"],
                capture_output=True,
                text=True,
            )
            oid = b.stdout.strip() if not b.returncode else None
            seen[rev] = _par_passages(path, _par_blob(oid)).get(pid) if oid else None
        return seen[rev]

    made = [(c, [text(p) for p in ps], text(c)) for c, *ps in lines]
    made = [m for m in made if all(t != m[2] for t in m[1])]
    if len(made) == 1 and made[0][2] == q["introduced"] and made[0][1] == [q["base"]]:
        return made[0][0]
    return None


def _par_origin_label(q):
    o = par_origin(q)
    if not o:
        return ""
    subject = _pgit("log", "-1", "--format=%s", o, check=False).stdout.strip()
    return o[:7] + (f" ({subject})" if subject else "")


_PAR_NOTICE_KIND = {
    "dropped": "not in the staged result",
    "superseded": "the staged result has other text there",
    "reverted": "the staged result has the merge base's text",
    "deletion reverted": "the staged result keeps it",
    "deletion superseded": "the staged result has other text there",
}


def _par_excerpt(text, cap=110):
    text = re.sub(r"⟨[^⟩]*⟩\s*", "", text or "")
    text = re.sub(r"\(\s+", "(", re.sub(r"\s+", " ", text)).strip()
    return text if len(text) <= cap else text[: cap - 1].rstrip() + "…"


def par_merge_notice():
    """start's lines on a paused merge (dl-par-notice): each change a parent
    made that the staged result does not keep, named with its parent and an
    excerpt, from the same analysis reconcile asks from. Advisory: the binding
    answer is reconcile's, against the tree that is committed."""
    if repo_root() is None:
        return []
    try:
        if not par_merge_heads():
            return []
        unmerged = _pgit("diff", "--name-only", "--diff-filter=U").split()
        if unmerged:
            return [
                f"{title('MERGE PAUSED')} — conflicts unresolved in {', '.join(unmerged)}; "
                "resolve and stage them, then run start again to see what the result drops"
            ]
        parents, tree = par_staged_basis()
    except ParallelError as e:
        first = str(e).splitlines()[0] if str(e) else "unreadable"
        return [
            f"{title('MERGE PAUSED')} — the staged result cannot be read yet ({first}); "
            "stage it, then run start again to see what it drops"
        ]
    label = {}
    for name, sha in zip(("HEAD", "MERGE_HEAD"), parents):
        subject = _pgit("log", "-1", "--format=%s", sha, check=False).stdout.strip()
        label[sha] = f"{name} {sha[:7]}" + (f" ({subject})" if subject else "")
    lines = [f"{title('MERGE PAUSED')} — {label[parents[0]]} + {label[parents[1]]}"]
    try:
        drops = par_dispositions(parents, tree)
    except ParallelError as e:
        lines.append(f"  what the staged result drops is unknown: {e}")
        return lines
    if not drops:
        lines.append(
            "  The staged result keeps every change either parent made since their merge base."
        )
        return lines
    n = len(drops)
    lines.append(
        f"  The staged result omits {n} change{'s' if n != 1 else ''} a parent made since their "
        f"merge base {drops[0]['base_commit'][:7]}. Was {'that' if n == 1 else 'each'} intentional?"
    )
    for q in drops:
        where = (
            f"{q['path']}#{q['passage']}"
            if not q["passage"].startswith("(text")
            else f"{q['path']} {q['passage']}"
        )
        by = " and ".join(label.get(b, b[:7]).split(" (")[0] for b in q["by"])
        deleted = q["kind"].startswith("deletion")
        origin = _par_origin_label(q)
        made = (
            f", {'deleted' if deleted else 'introduced'} by {origin}" if origin else ""
        )
        lines.append(
            f"    {where} — {'absent from' if deleted else 'present in'} {by}{made}; {_PAR_NOTICE_KIND[q['kind']]}"
        )
        excerpt = _par_excerpt(q["base"] if deleted else q["introduced"])
        if excerpt:
            lines.append(f'      "{excerpt}"')
    lines.append(
        "  Either answer is ordinary: if a loss was not meant, restore it and restage; if it was, "
        "leave it out. reconcile asks once per change still dropped and records the answer "
        "against the tree you commit."
    )
    return lines


def par_ref_problem(tree, ref):
    """REF must name an id'd element present in TREE: 'id' or 'path#id'."""
    if not ref or not re.fullmatch(r"[^\s#]*#?[^\s#]+", ref):
        return f"--ref must name an id in the candidate (id or path#id), got {ref!r}"
    path, sep, frag = ref.partition("#")
    if not sep:
        path, frag = "", ref
    for p, (mode, oid) in _par_tree_files(tree).items():
        if (
            mode.startswith("100")
            and p.endswith((".html", ".htm"))
            and (not path or p == path)
            and frag != _PAR_TEXT
            and frag in _par_passages(p, _par_blob(oid))
        ):
            return None
    return f"--ref {ref}: no element with that id in the candidate tree"


def par_disposition_line(q, parents, tree, ref, reason):
    return (
        f"Reconciled: disposition-v1 {q['id']} {','.join(parents)} {tree} {q['digest']} {ref} — "
        + " ".join(reason.split())
    )


def par_assessment_line(q, parents, tree, detail):
    return (
        "Reconciled: assessment-v1 "
        + (",".join(parents) or "-")
        + " "
        + tree
        + " "
        + q["evidence"]
        + " "
        + (",".join(sorted(q["origins"])) or "-")
        + " — "
        + detail
    )


# ---- the board ------------------------------------------------------------


def par_board_path():
    p = os.environ.get("LSPEC_BOARD") or config_get("lspec.board")
    if p:
        return os.path.abspath(p)
    return os.path.join(_par_common_dir(), "lspec", "board.html")


def _par_remotes():
    """Configured remote names from the current config snapshot, without a
    separate `git remote` subprocess. A remote list is local config, not a
    network observation; the snapshot tracks config edits, cwd and repository
    environment. Includes and unusual remote sections fall back to git itself."""
    snap = _config_snapshot()
    if snap is None:
        return _pgit("remote").split()
    if "remotes" in snap:
        names = snap["remotes"]
        if names is None:
            return _pgit("remote").split()
        return list(names)
    # A snapshot-shaped value without the precomputed names still yields the
    # same answer from its parsed values.
    return sorted(
        {
            subsection
            for section, subsection, _ in snap.get("values", {})
            if section == "remote" and subsection
        }
    )


def par_check_solo():
    """Changing request mode cannot abandon a known shared lease."""
    tasks, _ = par_load_valid()
    if any(
        row["state"] in PAR_LIVE
        and (row["owner"] != par_session() or row.get("remote"))
        for row in tasks.values()
    ):
        raise ParallelError(
            "a live task already has a shared or different owner; continue with shared coordination"
        )
    for remote in par_cached_sources():
        if any(
            row.get("bad") or row.get("state", "active") in PAR_LIVE
            for row in par_read_claim_refs(remote).values()
        ):
            raise ParallelError(
                f"the last observation of {remote!r} includes a live or unreadable claim; "
                "refresh shared coordination before declaring a single writer"
            )


def par_solo_request():
    owner = (read_state("request.json") or {}).get("solo_writer")
    return bool(owner and owner == par_session())


def par_claim_remote():
    """The announcement publisher and preferred enrolled publisher for repairs."""
    if par_solo_request():
        return None
    configured = os.environ.get("LSPEC_CLAIM_REMOTE") or config_get("lspec.claimremote")
    if configured:
        return None if configured == "none" else configured
    return par_push_remote()


def par_push_remote():
    """The Git push destination for this branch, independent of the claim
    transport. Recomputed on every call: a fetch can create or move the
    remote-tracking ref behind `@{push}`/`@{u}` without changing config, so a
    memo keyed on config and branch would answer stale. No network read enters
    this decision; only local config and refs are read."""
    remotes = _par_remotes()
    branch = _par_branch()
    for name in (f"branch.{branch}.pushRemote", "remote.pushDefault"):
        configured = config_get(name)
        if configured:
            value = configured
            break
    else:
        value = None
    if value is None and not remotes:
        # With no configured remote, no `@{push}`/`@{u}` name can match one,
        # so these probes cannot change the answer.
        return None
    if value is None:
        for spec in ("@{push}", "@{u}"):
            up = _pgit(
                "rev-parse", "--abbrev-ref", "--symbolic-full-name", spec, check=False
            )
            name = (
                up.stdout.strip().split("/", 1)[0]
                if up.returncode == 0 and "/" in up.stdout
                else ""
            )
            if name in remotes:
                value = name
                break
    if value is None:
        value = (
            "origin"
            if "origin" in remotes
            else (remotes[0] if len(remotes) == 1 else None)
        )
    return value


def par_claim_sources():
    """Every remote whose claims this session reads (dl-par-remote): the
    publishing remote first, then lspec.claimremotes when set, else every
    configured remote, so a fork contributor sees upstream's board and an
    upstream participant who adds a fork as a remote sees the fork's."""
    write = par_claim_remote()
    if write is None and (
        par_solo_request()
        or os.environ.get("LSPEC_CLAIM_REMOTE") == "none"
        or config_get("lspec.claimremote") == "none"
    ):
        return []
    configured = os.environ.get("LSPEC_CLAIM_REMOTES") or config_get(
        "lspec.claimremotes"
    )
    rest = configured.split() if configured else _par_remotes()
    return list(dict.fromkeys(([write] if write else []) + rest))


PAR_REPAIR_REMOTES = ".lspec/repair-remotes"


def par_project_tip(project):
    """Use the advertised HEAD, including newly initialized bare repositories."""

    def advertised(pattern):
        result = subprocess.run(
            ["git", "ls-remote", "--", project, pattern],
            capture_output=True,
            text=True,
            timeout=int(os.environ.get("LSPEC_CLAIM_TIMEOUT", "20")),
            env=dict(os.environ, GIT_TERMINAL_PROMPT="0"),
        )
        if result.returncode:
            raise ParallelError("cannot read the project repository")
        return {
            ref: oid
            for oid, ref in (line.split() for line in result.stdout.splitlines())
        }

    tip = advertised("HEAD").get("HEAD")
    if not tip:
        # A bare repo may receive its first push to main before its administrator sets HEAD.
        heads = advertised("refs/heads/*")
        if not heads:
            return None
        tip = heads.get("refs/heads/main") or heads.get("refs/heads/master")
        if not tip and len(heads) == 1:
            tip = next(iter(heads.values()))
        if not tip:
            raise ParallelError(
                "set the project repository's default branch to locate its repair policy"
            )
    if not _objects_exist([tip + "^{commit}"])[tip + "^{commit}"]:
        if not _par_fetch_refs(project, f"+{tip}:refs/lspec/project-heads/{project}"):
            raise ParallelError(
                "cannot fetch the project revision containing the repair policy"
            )
    return tip


def par_repair_network(sources):
    """Resolve the project's repair publishers from its current default branch.
    Local aliases select transports. Only project membership authorizes a publisher."""
    if not sources:
        return [], [], []
    remotes = _par_remotes()
    configured = config_get("lspec.projectremote")
    project = configured or next(
        (r for r in ("upstream", "origin") if r in remotes),
        remotes[0] if len(remotes) == 1 else None,
    )
    if project not in remotes:
        return (
            sources,
            [],
            ["project remote (set lspec.projectremote to the project repository)"],
        )
    observed = list(dict.fromkeys([project, *sources]))
    try:
        tip = par_project_tip(project)
        entry = _pgit("ls-tree", tip, "--", PAR_REPAIR_REMOTES) if tip else ""
        if not entry:
            return observed, [project], []
        if not entry.startswith("100644 blob "):
            raise ParallelError(f"{PAR_REPAIR_REMOTES} must be a regular file")
        lines = _pgit("cat-file", "blob", tip + ":" + PAR_REPAIR_REMOTES).splitlines()
        names = list(dict.fromkeys([*observed, *remotes]))
        aliases = {par_remote_id(name): name for name in reversed(names)}
        publishers = []
        for line in lines:
            location = line.strip()
            if not location or location.startswith("#"):
                continue
            name = (
                project if location == "." else aliases.get(_par_location_id(location))
            )
            if not name:
                raise ParallelError(
                    f"add a Git remote for {location} listed in {PAR_REPAIR_REMOTES}"
                )
            if name not in publishers:
                publishers.append(name)
        if not publishers:
            raise ParallelError(f"{PAR_REPAIR_REMOTES} names no repair publishers")
        return list(dict.fromkeys([*observed, *publishers])), publishers, []
    except (ParallelError, ValueError, OSError, subprocess.TimeoutExpired) as exc:
        return observed, [], [f"{project} repair policy: {exc}"]


def par_session():
    if os.environ.get("LSPEC_SESSION"):
        return os.environ["LSPEC_SESSION"]
    p = state_path("session")
    if not os.path.exists(p):
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w") as f:
            f.write(uuid.uuid4().hex[:12])
    with open(p) as f:
        return f.read().strip()


def par_load():
    """(tasks, events). A missing board is empty; a malformed one raises."""
    p = par_board_path()
    try:
        with open(p, encoding="utf-8") as f:
            text = f.read()
    except FileNotFoundError:
        if os.path.lexists(p):
            raise ParallelError(f"cannot resolve board {p}")
        return {}, []
    except (OSError, UnicodeError) as exc:
        raise ParallelError(f"cannot read board {p}: {exc}") from exc
    for marker in ('<h2 id="tasks">', '<h2 id="events">', "</main></body></html>"):
        if marker not in text:
            raise ParallelError(f"the board is invalid: missing {marker!r}")
    bodies = _PAR_ROW.findall(text)
    if text.count("<tr id=") != len(bodies):
        raise ParallelError("the board is invalid: a row could not be parsed")
    tasks, events = {}, []
    for kind, rid, body in bodies:
        c = [html.unescape(x) for x in re.findall(r"<td>(.*?)</td>", body, re.S)]
        try:
            if kind == "task":
                if len(c) == _PAR_OLD_FIELDS + 1:
                    c += ["repair", ""]
                if len(c) == 14:
                    c += ["", ""]
                if len(c) == 16:
                    c += [""]
                if len(c) != len(PAR_FIELDS) + 1:
                    raise ValueError(f"task-{rid} has {len(c)} cells")
                r = dict(zip(PAR_FIELDS, c[1:]))
                if r["submission_json"] and not isinstance(
                    json.loads(r["submission_json"]), dict
                ):
                    raise ValueError("invalid submission")
                r["gen"] = int(r["gen"])
                r["kind"] = r["kind"] or "repair"
                if r["kind"] not in ("work", "repair"):
                    raise ValueError(f"task-{rid} has unknown kind {r['kind']!r}")
                if rid in tasks:
                    raise ValueError(f"duplicate task-{rid}")
                tasks[rid] = r
            else:
                if len(c) != 6:
                    raise ValueError(f"event {rid} has {len(c)} cells")
                events.append(
                    dict(
                        seq=int(rid),
                        time=c[1],
                        task=c[2],
                        session=c[3],
                        gen=int(c[4]),
                        move=c[5],
                    )
                )
        except ValueError as e:
            raise ParallelError(f"the board is invalid: {e}")
    return tasks, events


def par_save(tasks, events):
    e = html.escape
    out = (
        _PAR_HEAD
        + '<h2 id="tasks">Tasks</h2>\n<table><tr><th>Task</th>'
        + "".join(
            f"<th>{h}</th>"
            for h in (
                "Owner session",
                "Generation",
                "Branch",
                "Basis",
                "Covers",
                "Starting evidence",
                "Intent",
                "State",
                "Proof",
                "Done when",
                "Remote claim",
                "Kind",
                "Target",
                "Publisher",
                "Submission",
                "Automatic claim",
            )
        )
        + "</tr>\n"
    )
    for tid, r in tasks.items():
        out += (
            f'<tr id="task-{e(tid)}"><td><code>task-{e(tid)}</code></td>'
            + "".join(f"<td>{e(str(r.get(f, '')))}</td>" for f in PAR_FIELDS)
            + "</tr>\n"
        )
    out += (
        '</table>\n<h2 id="events">Events</h2>\n<table><tr><th>#</th><th>Time</th><th>Task</th>'
        "<th>Session</th><th>Generation</th><th>Move</th></tr>\n"
    )
    for ev in events:
        out += (
            f'<tr id="ev-{ev["seq"]}"><td>{ev["seq"]}</td><td>{e(ev["time"])}</td><td>{e(ev["task"])}</td>'
            f'<td>{e(ev["session"])}</td><td>{ev["gen"]}</td><td>{e(ev["move"])}</td></tr>\n'
        )
    out += "</table>\n</main></body></html>\n"
    p = par_board_path()
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = f"{p}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(out)
    os.replace(tmp, p)


def par_log(events, task, gen, move):
    events.append(
        dict(
            seq=len(events) + 1,
            time=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            task=task,
            session=par_session(),
            gen=gen,
            move=move,
        )
    )


def par_problems(tasks, events):
    out, seen = [], {}
    for tid, r in tasks.items():
        if r["state"] not in PAR_NEXT:
            out.append(f"task-{tid}: unknown state {r['state']!r}")
        if r["state"] in PAR_LIVE and r.get("kind", "repair") == "repair":
            # Two live owners of one repair is the conflict; ordinary work may overlap.
            if r["covers"] in seen:
                out.append(
                    f"task-{tid} and task-{seen[r['covers']]} are both live with identical coverage"
                )
            seen[r["covers"]] = tid
        if r["state"] == "landed" and not re.search(r"\b[0-9a-f]{7,40}\b", r["proof"]):
            out.append(f"task-{tid}: landed without an observed commit")
    state, gen, owner = {}, {}, {}
    for i, ev in enumerate(events, 1):
        t = ev["task"]
        if ev["seq"] != i:
            out.append(f"event {ev['seq']}: sequence gap")
        if ev["move"].startswith(("claim", "takeover", "announce")):
            want = gen.get(t, 0) + 1
            jump = "remote gen" in ev["move"]
            if (ev["gen"] < want) if jump else (ev["gen"] != want):
                out.append(
                    f"event {ev['seq']}: generation {ev['gen']} for task-{t}, expected {want}"
                )
            if ev["move"].startswith("claim") and state.get(t) in PAR_LIVE:
                out.append(
                    f"event {ev['seq']}: claim over a live task-{t} without takeover"
                )
            state[t], gen[t], owner[t] = "active", ev["gen"], ev["session"]
        else:
            a, _, b = ev["move"].partition(" -> ")
            if state.get(t) != a or b not in PAR_NEXT.get(a, ()):
                out.append(
                    f"event {ev['seq']}: illegal move {ev['move']!r} for task-{t} in state {state.get(t)}"
                )
            if ev["gen"] != gen.get(t) or ev["session"] != owner.get(t):
                out.append(
                    f"event {ev['seq']}: move by a session or generation that does not own task-{t}"
                )
            state[t] = b
    for tid, r in tasks.items():
        if (
            state.get(tid) != r["state"]
            or gen.get(tid) != r["gen"]
            or owner.get(tid) != r["owner"]
        ):
            out.append(f"task-{tid}: row does not match its event history")
    return out


def par_load_valid():
    tasks, events = par_load()
    bad = par_problems(tasks, events)
    if bad:
        raise ParallelError("the board fails its own check: " + "; ".join(bad))
    return tasks, events


def _par_os_lock():
    """(try_lock, unlock) over a file descriptor, through the operating system:
    flock on POSIX, msvcrt.locking on Windows. Either is released when its
    holder exits or dies, so there is no stale lock to break (dl-par-board)."""
    try:
        import fcntl
    except ImportError:
        try:
            import msvcrt
        except ImportError:
            raise ParallelError(
                "this platform offers no operating-system file lock; the board cannot be changed"
            )

        def try_lock(fd):
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)

        def unlock(fd):
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)

        return try_lock, unlock
    return (lambda fd: fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)), (
        lambda fd: fcntl.flock(fd, fcntl.LOCK_UN)
    )


class ParLock:
    """The board lock, held through the operating system: released when its
    holder exits or dies, so there is no stale lock to break."""

    def __enter__(self):
        self.try_lock, self.unlock = _par_os_lock()
        self.p = par_board_path() + ".lock"
        os.makedirs(os.path.dirname(self.p), exist_ok=True)
        self.fd = os.open(self.p, os.O_CREAT | os.O_RDWR, 0o644)
        deadline = time.time() + float(os.environ.get("LSPEC_BOARD_WAIT", "30"))
        while True:
            try:
                self.try_lock(self.fd)
                break
            except OSError:
                if time.time() > deadline:
                    os.close(self.fd)
                    raise ParallelError(
                        "the board is locked by another session; not changed. Try again."
                    )
                time.sleep(0.05)
        return self

    def __exit__(self, *a):
        try:
            self.unlock(self.fd)
        finally:
            os.close(self.fd)


def _par_fetch_refs(remote, *refspecs):
    try:
        try:
            r = subprocess.run(
                [
                    "git",
                    "fetch",
                    "-q",
                    "--no-write-fetch-head",
                    "--no-auto-maintenance",
                    "--no-recurse-submodules",
                    "--prune",
                    "--no-tags",
                    remote,
                    *refspecs,
                ],
                capture_output=True,
                text=True,
                timeout=int(os.environ.get("LSPEC_CLAIM_TIMEOUT", "20")),
                env=dict(os.environ, GIT_TERMINAL_PROMPT="0"),
            )
            return r.returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            return False
    finally:
        _invalidate_par_refs()


def par_remote_claims(remote):
    """{task: claim} fetched from REMOTE's claim refs; None when it cannot be read."""
    if _par_fetch_refs(remote, f"+{PAR_CLAIMS}/*:{PAR_SEEN}/{remote}/*"):
        return par_read_claim_refs(remote)
    return None


def par_read_claim_refs(remote):
    seen = f"{PAR_SEEN}/{remote}"
    out = {}
    for sha, ref in _par_ref_entries():
        if not ref.startswith(seen + "/"):
            continue
        tid = ref[len(seen) + 1 :]
        try:
            record = json.loads(_pgit("cat-file", "blob", sha))
            fields = ("session", "branch", "basis", "covers", "intent", "done")
            if (
                not isinstance(record, dict)
                or record.get("task") != tid
                or not all(isinstance(record.get(k), str) and record[k] for k in fields)
                or type(record.get("gen")) is not int
                or record["gen"] < 1
            ):
                raise ValueError("invalid claim")
            state = "active"
            for move in record.get("moves", []):
                if move not in PAR_NEXT[state]:
                    raise ValueError("invalid remote task history")
                state = move
            if state != record.get("state", "active"):
                raise ValueError("inconsistent remote task state")
            if record.get("kind", "repair") not in ("work", "repair"):
                raise ValueError("unknown kind")
            out[tid] = dict(
                record, sha=sha, kind=record.get("kind", "repair"), via=remote
            )
        except (ParallelError, ValueError, TypeError):
            out[tid] = dict(sha=sha, bad=True, via=remote)
    return out


def _par_order(c):
    """Use generations and stable publication IDs across forks with different clocks."""
    state = c.get("state", "active")
    return (
        -c["gen"],
        0 if state == "landed" else 2 if state == "released" else 1,
        c.get("nonce", ""),
        c.get("session", ""),
        -len(c.get("moves", [])),
        c["sha"],
    )


def par_cached_sources():
    refs = [
        ref
        for _, ref in _par_ref_entries()
        if ref == PAR_SEEN or ref.startswith(PAR_SEEN + "/")
    ]
    return sorted({ref[len(PAR_SEEN) + 1 :].rsplit("/", 1)[0] for ref in refs})


def par_all_claims(sources=None):
    """Gather claims, retaining conflicts between live owners of the same generation."""
    if sources is None:
        sources, _, unknown = par_repair_network(par_claim_sources())
    else:
        unknown = []
    merged = {}
    if not sources:
        # Disabling the transport cannot release a live lease already seen here.
        for remote in par_cached_sources():
            for tid, row in par_read_claim_refs(remote).items():
                if tid.startswith("repair-") and (
                    row.get("bad") or row.get("state", "active") in PAR_LIVE
                ):
                    merged[tid] = dict(row, bad=True, offline=True)
        return merged, unknown
    observed = {}
    for remote in sources:
        got = par_remote_claims(remote)
        if got is None:
            unknown.append(remote)
        else:
            for tid, row in got.items():
                observed.setdefault(tid, []).append(row)
    for tid, rows in observed.items():
        bad = next((row for row in rows if row.get("bad")), None)
        if bad:
            merged[tid] = bad
            continue
        ranked = sorted(rows, key=_par_order)
        first = ranked[0]
        merged[tid] = first
        if first.get("state", "active") in PAR_LIVE:
            competing = next(
                (
                    row
                    for row in ranked
                    if row["gen"] == first["gen"]
                    and row.get("state", "active") in PAR_LIVE
                    and row["session"] != first["session"]
                ),
                None,
            )
            if competing:
                merged[tid] = dict(
                    first,
                    contested=dict(session=competing["session"], via=competing["via"]),
                )
    return merged, unknown


def par_push_claim(remote, tid, payload, lease):
    blob = _pgit(
        "hash-object", "-w", "--stdin", stdin=json.dumps(payload, indent=1) + "\n"
    )
    r = _pgit(
        "push",
        "-q",
        f"--force-with-lease={PAR_CLAIMS}/{tid}:{lease}",
        remote,
        f"{blob}:{PAR_CLAIMS}/{tid}",
        check=False,
    )
    _invalidate_par_refs()
    return (blob if r.returncode == 0 else None), (r.stdout + r.stderr).strip()


def par_delete_claim(remote, tid, lease):
    r = _pgit(
        "push",
        "-q",
        f"--force-with-lease={PAR_CLAIMS}/{tid}:{lease}",
        remote,
        f":{PAR_CLAIMS}/{tid}",
        check=False,
    )
    _invalidate_par_refs()
    return r.returncode == 0


def par_repair_identity(q):
    origins = sorted(o for o in q["origins"] if o not in ("self", "review"))
    if q.get("kind") == "review":
        tid = (
            "repair-"
            + hashlib.sha256(("review\n" + "\x00".join(q["key"])).encode()).hexdigest()[
                :12
            ]
        )
        return (
            tid,
            f"review {q['id']}: {' <-> '.join(q['key'][1:])} (an owed depends-on review)",
        )
    tid = (
        "repair-"
        + hashlib.sha256(
            ("\n".join(origins) + "\n" + "\x00".join(q["key"])).encode()
        ).hexdigest()[:12]
    )
    covers = f"obligation {q['id']}: {' <-> '.join(q['key'][1:])} (from merge {', '.join(o[:12] for o in origins) or 'none'})"
    return tid, covers


def par_prior_questions(sc, parents):
    """Outstanding repairs entering a candidate, including those carried only by MERGE_HEAD."""
    if len(parents) == 1:
        return sc.scan(parents[0])["additional_questions"]
    repairs = {}
    ordered = sorted(parents)
    exprs = [parent + "^{commit}" for parent in ordered]
    batch = _batch_resolve_objects(exprs, cwd=str(sc.repo))
    for parent, expr in zip(ordered, exprs):
        resolved = batch.get(expr) if batch is not None else None
        if resolved is not None:
            questions = sc.scan(parent, resolved=resolved)["additional_questions"]
        else:
            questions = sc.scan(parent, use_batch=False)["additional_questions"]
        for q in questions:
            tid, _ = par_repair_identity(q)
            prior = repairs.setdefault(tid, dict(q, bases={}))
            prior["bases"][parent] = q["evidence"]
    return list(repairs.values())


def par_pending(col):
    """Outstanding obligations on the current commit or the parents of a paused merge."""
    head = head_commit(repo_root())
    if not head:
        return []
    try:
        parents = [head, *(par_merge_heads() or [])]
        if not par_active(parents):
            return []
        return par_prior_questions(MergeScanner(col.main), parents)
    except ParallelError:
        return None


def par_review_repairs(col):
    """Owed depends-on reviews at HEAD, as repairs one session can own (C4):
    the same relationship key and id scheme as merge obligations."""
    try:
        if not head_sha():
            return []
        committed = Collection(col.main, basis="HEAD")
        established = owed_reviews(committed)
    except (HistoryUnavailable, OSError):
        return []  # start separately reports unreadable review history
    out = {}
    for r in established:
        if r["kind"] == "unknown":
            continue
        q = par_typed_repair(r)
        q["excerpts"] = {
            addr(*r["dependent"]): f"owes review: {addr(*r['target'])} changed"
        }
        out.setdefault(q["id"], q)
    return list(out.values())


def par_stale_repair(q, row):
    """A closed generation cannot be reopened from the same pre-landing evidence."""
    if (
        not row
        or row.get("state") != "landed"
        or not q.get("evidence")
        or row.get("start_evidence") != q["evidence"]
    ):
        return None
    proof = row.get("proof", "")
    revision = re.search(r"; target revision ([0-9a-f]{40})", proof) or re.search(
        r" observed in \S+ at ([0-9a-f]{12}):", proof
    )
    if (
        revision
        and _merge_base_is_ancestor(revision[1], "HEAD", check=False).returncode
    ):
        return f"this repair already landed; integrate the recorded target revision {revision[1]} before reassessing"
    return None


def par_ownership(q, tasks, rc, unknown=(), publishers=()):
    """('mine'|'other'|'unclaimed'|'unknown', detail) for repair Q."""
    tid, _ = par_repair_identity(q)
    if tasks is None:
        return "unknown", "the board cannot be read"
    if unknown:
        return (
            "unknown",
            f"claim remote {', '.join(repr(u) for u in unknown)} cannot be read",
        )
    r = tasks.get(tid)
    held = (rc or {}).get(tid)
    me = par_session()
    evidence = {q.get("evidence"), *q.get("bases", {}).values()}
    stale = par_stale_repair(q, held or r)
    if stale:
        return "unknown", stale
    if held:
        if held.get("offline"):
            return (
                "unknown",
                f"task-{tid} had a live claim on {held['via']!r}; restore shared coordination",
            )
        if held.get("bad"):
            return "unknown", f"unreadable remote claim for task-{tid}"
        if held.get("contested"):
            return (
                "unknown",
                f"contested claim on task-{tid}; resolve ownership before answering",
            )
        if held.get("state", "active") not in PAR_LIVE:
            return "unclaimed", f"task-{tid} (generation {held['gen']} is closed)"
        if publishers and held.get("via") not in publishers:
            return (
                "unknown",
                f"release the old claim for task-{tid} or agree a takeover on a project-listed publisher",
            )
        if (
            q.get("evidence")
            and held.get("start_evidence")
            and held["start_evidence"] not in evidence
        ):
            return (
                "unknown",
                f"evidence changed since task-{tid} was claimed; release or agree a takeover",
            )
        if held["session"] == me:
            if (
                r
                and r["owner"] == me
                and r["state"] in PAR_LIVE
                and r["remote"] == held["sha"]
            ):
                return "mine", f"task-{tid} [{r['state']}] gen {r['gen']}"
            return "unknown", f"recover task-{tid} with lspec claim before continuing"
        return "other", (
            f"session {held['session']} via {held.get('via')!r} (task-{tid}, gen {held['gen']}, "
            f"{held.get('state', 'active')} on {held['branch']}): {held.get('proof') or held['intent']}"
        )
    if r and r["state"] in PAR_LIVE:
        if (
            q.get("evidence")
            and r.get("start_evidence")
            and r["start_evidence"] not in evidence
        ):
            return (
                "unknown",
                f"evidence changed since task-{tid} was claimed; release or agree a takeover",
            )
        if publishers and not r["remote"]:
            return (
                "unknown",
                f"release local task-{tid} and claim it on a project-listed publisher",
            )
        if r["owner"] == me:
            if r["remote"]:
                return (
                    "unknown",
                    f"task-{tid} was published; restore access to its claim remote and refresh ownership",
                )
            return "mine", f"task-{tid} [{r['state']}] gen {r['gen']}"
        return (
            "other",
            f"session {r['owner']} (task-{tid}, {r['state']}, gen {r['gen']}): {r['intent']}",
        )
    return "unclaimed", f"task-{tid}"


def par_typed_repair(row):
    key = par_review_key(row)
    return dict(
        id=_pdigest(list(key))[:16],
        key=key,
        kind="review",
        origins=["review"],
        evidence=_pdigest([row.get("baseline"), row.get("kind"), row.get("note")]),
    )


def par_require_repair_clear(main, tid, row, revision, rewritten=False):
    if row.get("kind", "repair") != "repair" or not tid.startswith("repair-"):
        return
    basis = row["basis"]
    if (
        not rewritten
        and _merge_base_is_ancestor(basis, revision, check=False).returncode
    ):
        raise ParallelError("the revision does not descend from the repair claim")
    if row["covers"].startswith("review "):

        def repairs_at(rev):
            col = Collection(main, basis=rev)
            if col.read_fails or col.main not in col.specs:
                raise ParallelError("cannot read the collection at " + rev)
            rows = owed_reviews(col, basis=rev)
            if any(r["kind"] == "unknown" for r in rows):
                raise ParallelError("review history is unknown at " + rev)
            return [par_typed_repair(r) for r in rows]

    else:
        scanner = MergeScanner(main)

        def repairs_at(rev):
            return scanner.scan(rev)["additional_questions"]

    if rewritten:
        identifier = re.match(r"(?:obligation|review) ([0-9a-f]{16}):", row["covers"])
        if not identifier or any(
            q["id"] == identifier[1] for q in repairs_at(revision)
        ):
            raise ParallelError(
                "the recorded repair has not cleared on the intended target"
            )
        return
    claimed = next(
        (q for q in repairs_at(basis) if par_repair_identity(q)[0] == tid), None
    )
    if not claimed:
        raise ParallelError(
            "the claimed obligation cannot be established at its starting revision"
        )
    if any(q["key"] == claimed["key"] for q in repairs_at(revision)):
        raise ParallelError(
            f"repair {claimed['id']} is still outstanding at {revision[:12]}; claim retained"
        )


def par_review_key(row):
    return (
        "relationship",
        *sorted(
            f"{repo_rel(path)}#{eid}" for path, eid in (row["dependent"], row["target"])
        ),
    )


def par_deferred_keys(main, pending, owners, request):
    """Unchanged obligations a session can leave visible at handoff.
    An unassigned repair must already have existed when this request began."""
    allowed = {tuple(q["key"]) for q in pending if owners[q["id"]][0] == "other"}
    unclaimed = [q for q in pending if owners[q["id"]][0] == "unclaimed"]
    start = (request or {}).get("start")
    if not unclaimed or not start:
        return allowed
    if start == head_sha():
        original = pending
    else:
        if _merge_base_is_ancestor(start, "HEAD", check=False).returncode:
            return allowed
        try:
            original = MergeScanner(main).scan(start)["additional_questions"]
        except ParallelError:
            return allowed
    at_start = {(q["id"], q["evidence"], tuple(sorted(q["origins"]))) for q in original}
    allowed.update(
        tuple(q["key"])
        for q in unclaimed
        if (q["id"], q["evidence"], tuple(sorted(q["origins"]))) in at_start
    )
    return allowed


def par_owners(questions, view=None):
    """{id: ownership} for QUESTIONS, reading the board and every claim source once."""
    if not questions:
        return {}
    v = view or par_board_view(None, pending=[])
    tasks = None if v["bad"] else v["tasks"]
    return {
        q["id"]: par_ownership(q, tasks, v["rc"], v["unknown"], v.get("publishers", ()))
        for q in questions
    }


def _par_linked_worktrees():
    """True when another worktree shares this repository. Git keeps one
    directory per linked worktree under the common dir's worktrees/; reading
    that avoids a `git worktree list` process and falls back to git when the
    metadata cannot be read."""
    try:
        common = _par_common_dir()
    except (OSError, RuntimeError, ParallelError):
        common = None
    if common:
        try:
            with os.scandir(os.path.join(common, "worktrees")) as entries:
                return any(entry.is_dir() for entry in entries)
        except FileNotFoundError:
            return False
        except OSError:
            pass
    return (
        sum(
            line.startswith("worktree ")
            for line in _pgit("worktree", "list", "--porcelain").splitlines()
        )
        > 1
    )


def par_board_view(col, fetch=True, pending=Ellipsis):
    try:
        tasks, events = par_load()
        bad = par_problems(tasks, events)
    except ParallelError as e:
        tasks, events, bad = None, None, [str(e)]
    sources, publishers, policy_errors = (
        par_repair_network(par_claim_sources())
        if fetch
        else (par_claim_sources(), [], [])
    )
    rc, unknown = par_all_claims(sources) if fetch else ({}, [])
    unknown.extend(policy_errors)
    linked = not sources and _par_linked_worktrees()
    if pending is Ellipsis:
        pending = par_pending(col)
    return dict(
        tasks=tasks,
        events=events,
        bad=bad,
        remote=par_claim_remote(),
        sources=sources,
        publishers=publishers,
        rc=rc,
        unknown=unknown,
        pending=pending,
        shared=bool(sources or linked),
    )


def par_peers(v):
    """True when other sessions may be present (C3, C4): another session's
    live task or claim is on the board or a claim source, or the board or a
    source cannot be read. Working alone, none of these holds."""
    if v["tasks"] is None or v["bad"] or v["unknown"]:
        return True
    me = par_session()
    return any(
        c.get("bad") or c.get("session") != me for c in par_tasks_view(v).values()
    )


def _par_scope_paths(text):
    """The files a task covers: a work task's scope list, a repair's claim addresses."""
    if text.startswith("scope: "):
        items = [s.strip() for s in text[len("scope: ") :].split(",")]
    else:
        items = re.findall(r"[\w./-]+\.[A-Za-z0-9]+(?:#[\w.:-]+)?", text)
    return [i for i in items if i]


def par_overlap(a, b):
    """Scope items overlap when they name the same file, one file inside a
    folder the other names, or the same element."""
    for x in a:
        for y in b:
            px, _, ix = x.partition("#")
            py, _, iy = y.partition("#")
            px, py = px.rstrip("/"), py.rstrip("/")
            if px == py and (not ix or not iy or ix == iy):
                return True
            if px.startswith(py + "/") or py.startswith(px + "/"):
                return True
    return False


def par_tasks_view(v):
    """Every live task once: the remote claim when one is published (it is
    what other clones see), else the local row."""
    out = {}
    for tid, r in (v["tasks"] or {}).items():
        if r["state"] in PAR_LIVE:
            out[tid] = dict(
                r,
                session=r["owner"],
                via="(this repository's board)",
                submission=json.loads(r.get("submission_json") or "{}"),
            )
    for tid, c in (v["rc"] or {}).items():
        if c.get("bad"):
            out[tid] = dict(bad=True, sha=c["sha"], via=c.get("via"))
            continue
        if c.get("state", "active") not in PAR_LIVE:
            out.pop(tid, None)
            continue
        local = out.get(tid, {})
        out[tid] = dict(
            local,
            **{
                k: c.get(k, local.get(k, ""))
                for k in (
                    "session",
                    "gen",
                    "branch",
                    "basis",
                    "covers",
                    "intent",
                    "done",
                    "kind",
                    "target",
                    "via",
                    "automatic",
                )
            },
            state=c.get("state", "active"),
            proof=c.get("proof", ""),
            submission=c.get("submission"),
            contested=c.get("contested"),
        )
    return out


def par_submission_status(task):
    """For a submitted task: whether its submission still integrates the
    current target (I2), from refs this clone already has. Display only."""
    sub = task.get("submission") or {}
    sha, target = sub.get("commit"), task.get("target") or sub.get("target")
    if not sha or not target:
        return ""
    try:
        target = par_local_target(target, sub.get("target_repo"))
        tip = par_fetch_target(target)
    except ParallelError as exc:
        return f"submitted {sha[:12]}: target state unknown ({exc})"
    have = _pgit("rev-parse", "--verify", "-q", sha + "^{commit}", check=False)
    landing = par_detect_landing(sha, tip)
    if landing.get("landed"):
        return f"submitted {sha[:12]}: its content is in {target} ({landing['method']} at {landing['at'][:12]})"
    if have.returncode:
        if sub.get("integrated") and sub["integrated"] != tip:
            return f"submitted {sha[:12]}: target {target} advanced to {tip[:12]}; fetch the proposal to renew review"
        return f"submitted {sha[:12]} for {target}; fetch the proposal to check its integration basis"
    held = not _merge_base_is_ancestor(tip, sha, check=False).returncode
    if held:
        return f"submitted {sha[:12]}: integrates the current {target} ({tip[:12]})"
    return (
        f"submitted {sha[:12]}: STALE — {target} has advanced to {tip[:12]} past what it integrated; "
        "check the PR: if open, integrate the target through the gate and resubmit; "
        "if already squashed or rebased, reconcile the host-reported landing with land --record"
    )


def par_report(col, view=None, rules=None, handoff=False):
    v = view or par_board_view(col)
    tasks, rc = v["tasks"], v["rc"]
    live = par_tasks_view(v)
    pend = v["pending"]
    peers = par_peers(v)
    if not (rules or peers or v["bad"] or v["unknown"]):
        if not handoff:
            for t in live.values():
                if t.get("automatic") == "yes" and t.get("state") == "finished":
                    print(
                        f"Repair on {t['branch']} finished locally; awaiting landing on {t.get('target') or 'the project target'}."
                    )
        hidden = ("active", "finished") if handoff else ("finished",)
        live = {
            tid: t
            for tid, t in live.items()
            if t.get("automatic") != "yes" or t.get("state") not in hidden
        }
    repairs = par_review_repairs(col) if (live or rules) else []
    if not (live or pend is None or pend or v["bad"] or v["unknown"] or rules):
        return  # working alone: nothing to act on, nothing printed (C3)
    me = par_session()
    print()
    if pend and not (live or peers or rules):
        print(f"{title('MERGE OBLIGATIONS')} — {len(pend)} outstanding")
        owners = par_owners(pend, v)
        for q in pend:
            state, detail = owners[q["id"]]
            print(f"  {q['id']} [{q['kind']}] {' <-> '.join(q['key'][1:])}")
            if state == "unclaimed":
                print(
                    "    unclaimed. "
                    + cmd(command(col, "reconcile", "--assess", q["id"]))
                )
            else:
                print("    " + detail)
        return
    print(f"{title('COORDINATION')} — you are session {me}; board {par_board_path()}")
    if tasks is None:
        print(
            f"  unknown: {v['bad'][0]}. Claims are refused until it is repaired, or the user removes it."
        )
    elif v["bad"]:
        print("  BOARD CHECK FAILED: " + "; ".join(v["bad"]))
    for remote in v["unknown"]:
        print(
            f"  claims on {remote!r}: unknown (could not be read). Do not read this as unclaimed."
        )
    if v["unknown"]:
        print("  " + PAR_OFFLINE)
    if v["sources"] and not v["unknown"]:
        print(
            f"  claims read from: {', '.join(repr(s) for s in v['sources'])}; announcements publish to {v['remote']!r}"
        )
        print("  project repair publishers: " + ", ".join(v.get("publishers", [])))
    if not (v["bad"] or v["unknown"]):
        print(f"  {len(live)} live task(s)")
    for tid, t in sorted(live.items(), key=lambda kv: (kv[1].get("kind", ""), kv[0])):
        if t.get("bad"):
            print(f"  task-{tid}: unreadable claim {t['sha'][:12]} on {t.get('via')!r}")
            continue
        mine = " (yours)" if t.get("session") == me else ""
        kind = "work" if t.get("kind") == "work" else "repair"
        print(
            f"  task-{tid} [{kind}, {t.get('state')}] session {t.get('session')} · gen {t.get('gen')} on "
            f"{t.get('branch')} from {t.get('basis')}{mine}"
        )
        print(
            f"    {'scope' if kind == 'work' else 'covers'}: {t.get('covers', '').removeprefix('scope: ')}"
        )
        print(f"    intent: {t.get('intent')}\n    done when: {t.get('done')}")
        if t.get("proof"):
            print(f"    {t['proof']}")
        if t.get("state") == "submitted":
            line = par_submission_status(t)
            if line:
                print(f"    {line}")
        if t.get("contested"):
            c = t["contested"]
            print(
                f"    also claimed by session {c.get('session')} via {c.get('via')!r}: ownership contested; "
                "agree which claim to release before recording a repair"
            )
        if mine and kind == "work" and t.get("state") == "active":
            others = [
                (o, u)
                for o, u in live.items()
                if o != tid
                and not u.get("bad")
                and u.get("session") != me
                and par_overlap(
                    _par_scope_paths(t.get("covers", "")),
                    _par_scope_paths(u.get("covers", "")),
                )
            ]
            for o, u in others:
                print(
                    f"    overlaps task-{o} (session {u.get('session')}: {u.get('intent')}) — advisory"
                )
    if pend is None:
        print("  OBLIGATIONS: unknown (merge history cannot be read here)")
    elif pend:
        print(
            f"  OBLIGATIONS — {len(pend)} inherited from merges, each needing an exact assessment:"
        )
    for q in (pend or []) + repairs:
        state, detail = par_ownership(
            q, None if v["bad"] else tasks, rc, v["unknown"], v.get("publishers", ())
        )
        what = "owed review" if q.get("kind") == "review" else q["kind"]
        print(f"  {q['id']} [{what}] {' <-> '.join(q['key'][1:])}")
        for name, text in q["excerpts"].items():
            print(f"    {name}: {text}")
        if state == "unclaimed":
            print(
                f"    unclaimed. Before editing for it or answering it: "
                + cmd(
                    command(
                        col,
                        "claim",
                        q["id"],
                        "--kind",
                        q["kind"],
                        "--intent",
                        "TEXT",
                        "--done",
                        "TEXT",
                    )
                )
            )
        elif state == "mine":
            hint = (
                (
                    f"{cmd(command(col, 'reconcile', '--assess', q['id']))}, answer its checklist, then "
                    "git commit --allow-empty --no-edit"
                )
                if q.get("kind") != "review"
                else "record the review as usual"
            )
            print(f"    yours: {detail}. To record it without an edit: {hint}.")
        elif state == "other":
            print(f"    held by {detail}")
            print(
                f"    Independent work may finish. If you need this repair, {cmd(command(col, 'board', 'wait'))}, then "
                f"synchronize and start again; or end with {cmd(command(col, 'finish', '--blocked', 'REASON'))}"
            )
        else:
            print(
                f"    ownership unknown ({detail}); do not claim until it can be read"
            )
    if not (rules or live):
        return
    print(
        "  PARALLEL WORK — operating rules ("
        + cmd(command(col, "board", "rules"))
        + " repeats them):"
    )
    for i, (_, text) in enumerate(PAR_RULES, 1):
        print(f"    {i}. {text}")


def _branch_ref_exists(gitdir, ref):
    """True when REF names an existing branch in the shared ref store: a loose
    ref file or a packed-refs entry. Used only to keep the HEAD-file fast path
    from reporting an unborn branch."""
    common = _common_dir_for_git_dir(gitdir)
    if os.path.isfile(os.path.join(common, ref)):
        return True
    try:
        with open(
            os.path.join(common, "packed-refs"), encoding="utf-8", errors="replace"
        ) as f:
            for line in f:
                line = line.rstrip("\r\n")
                if not line or line.startswith(("#", "^")):
                    continue
                _, sep, name = line.partition(" ")
                if sep and name.strip() == ref:
                    return True
    except OSError:
        return False
    return False


def _par_branch():
    """The current branch name, memoized under HEAD's fingerprint: a checkout
    or detached-HEAD move changes that fingerprint. An ordinary branch is read
    from HEAD's own ref file; a detached HEAD answers HEAD; anything else or a
    failed read falls back to git's `--abbrev-ref`. A failed read is not
    cached."""
    root = repo_root()
    fp = None
    gitdir = None
    if root is not None:
        try:
            gitdir = git_dir_for(root)
            fp = _head_fingerprint(gitdir)
        except (OSError, RuntimeError):
            fp = None
    key = (root if root is not None else os.getcwd(), _repo_env_tag(), fp)
    if fp is not None and key in _BRANCHES:
        return _BRANCHES[key]
    value = None
    if gitdir is not None:
        try:
            with open(os.path.join(gitdir, "HEAD"), encoding="utf-8") as f:
                text = f.read().strip()
        except (OSError, UnicodeError):
            text = ""
        if text.startswith("ref: refs/heads/"):
            ref = text[len("ref: ") :]
            if _branch_ref_exists(gitdir, ref):
                value = ref[len("refs/heads/") :]
        elif _FACTS_HEAD_RE.fullmatch(text):
            value = "HEAD"
    if value is not None:
        if fp is not None:
            _BRANCHES[key] = value
        return value
    b = _pgit("rev-parse", "--abbrev-ref", "HEAD", check=False)
    value = b.stdout.strip() if b.returncode == 0 else "(unborn)"
    if fp is not None and b.returncode == 0:
        _BRANCHES[key] = value
    return value


def _par_basis():
    try:
        return short_head()
    except (RuntimeError, OSError):
        return "none"


def _par_now():
    return (
        time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        + f".{int(time.time() * 1e6) % 1_000_000:06d}"
    )


def _par_publish(remote, tid, row, extra, lease=""):
    payload = dict(
        task=tid,
        session=par_session(),
        nonce=uuid.uuid4().hex,
        claimed=_par_now(),
        **{
            k: row[k]
            for k in (
                "gen",
                "branch",
                "basis",
                "covers",
                "start_evidence",
                "intent",
                "done",
                "kind",
                "target",
            )
        },
        **extra,
    )
    return par_push_claim(remote, tid, payload, lease)


def par_confirm_won(remote, tid, blob, prior):
    """Confirm publication on every participating remote, rolling back by lease."""
    sources, publishers, policy_errors = par_repair_network(par_claim_sources())
    merged, unknown = par_all_claims(sources)
    unknown.extend(policy_errors)
    held = merged.get(tid)
    if (
        remote in publishers
        and not unknown
        and held
        and not (held.get("bad") or held.get("contested"))
        and held.get("sha") == blob
    ):
        return
    ref = f"{PAR_CLAIMS}/{tid}"
    rollback = _pgit(
        "push",
        "-q",
        f"--force-with-lease={ref}:{blob}",
        remote,
        f"{prior}:{ref}",
        check=False,
    )
    _invalidate_par_refs()
    if rollback.returncode:
        raise ParallelError(
            "ownership changed during claim confirmation; reread the board before editing"
        )
    if remote not in publishers or unknown or not held or held.get("bad"):
        raise ParallelError(
            "repair policy or ownership changed or could not be read after publication; claim withdrawn"
        )
    raise ParallelError(
        f"task-{tid} has a competing claim by session {held.get('session')} via {held.get('via')!r}. "
        "Claim withdrawn. Reread the board and retry if it is unclaimed."
    )


def par_claim(
    col, obligation, intent, done, takeover=False, gen=None, kind=None, automatic=False
):
    pend = par_pending(col)
    if pend is None:
        raise ParallelError("obligations cannot be established here; not claimed")
    matches = [
        q
        for q in pend
        if obligation in (q["id"], par_repair_identity(q)[0])
        and (not kind or q["kind"] == kind)
    ]
    if len(matches) > 1:
        raise ParallelError(
            "this relationship has multiple repairs; claim one by its repair ID: "
            + ", ".join(par_repair_identity(q)[0] for q in matches)
        )
    q = next(iter(matches), None)
    if q is None:
        q = next(
            (
                q
                for q in par_review_repairs(col)
                if q["id"] == obligation and (not kind or q["kind"] == kind)
            ),
            None,
        )
    if q is None:
        raise ParallelError(
            f"{obligation!r} is not a pending obligation or owed review here (pending: "
            f"{', '.join(x['id'] for x in pend + par_review_repairs(col)) or 'none'}); not claimed. "
            "Ordinary work is announced, not claimed: lspec announce"
        )
    tid, covers = par_repair_identity(q)
    with ParLock():
        tasks, events = par_load_valid()
        old = tasks.get(tid)
        old_live = old and old["state"] in PAR_LIVE
        sources, publishers, policy_errors = par_repair_network(par_claim_sources())
        if policy_errors:
            raise ParallelError("; ".join(policy_errors) + "; repair ownership unknown")
        remote = par_claim_remote()
        if publishers and remote not in publishers:
            if len(publishers) != 1:
                raise ParallelError(
                    "choose a project-listed repair publisher with git config lspec.claimremote NAME"
                )
            remote = publishers[0]
        rc, unknown = par_all_claims(sources)
        if not remote and old_live and old.get("remote"):
            raise ParallelError(
                "restore the publishing remote before changing this shared repair"
            )
        if not remote and par_claim_sources():
            raise ParallelError(
                "set lspec.claimremote to a writable remote before claiming a shared repair"
            )
        if unknown:
            raise ParallelError(
                f"cannot read claim remote {', '.join(repr(u) for u in unknown)}; not claimed "
                "(claims fail closed)"
            )
        held = rc.get(tid)
        if held and held.get("contested") and not takeover:
            raise ParallelError(
                "competing publications; release or agree a takeover before claiming"
            )
        stale = par_stale_repair(q, held or old)
        if stale:
            raise ParallelError(stale)
        closed = (
            held and not held.get("bad") and held.get("state", "active") not in PAR_LIVE
        )
        if (
            remote
            and held
            and not closed
            and not held.get("bad")
            and held.get("session") == par_session()
            and held.get("via") == remote
        ):
            ours_local = (
                old_live
                and old["remote"] == held["sha"]
                and old["owner"] == par_session()
            )
            if not ours_local:
                # The remote lease may have advanced immediately before a local write failed.
                moves = held.get("moves", [])
                replayed = 0
                if (
                    old_live
                    and old["owner"] == par_session()
                    and old["gen"] == held["gen"]
                ):
                    local = [
                        e["move"].split(" -> ")[1]
                        for e in events
                        if e["task"] == tid
                        and e["gen"] == old["gen"]
                        and " -> " in e["move"]
                    ]
                    if local != moves[: len(local)]:
                        raise ParallelError("local and remote task history disagree")
                    replayed = len(local)
                else:
                    move = "takeover" if old_live else "claim"
                    par_log(
                        events,
                        tid,
                        held["gen"],
                        f"{move} by {par_session()} (recovered remote gen {held['gen']})",
                    )
                state = moves[replayed - 1] if replayed else "active"
                for new_state in moves[replayed:]:
                    par_log(events, tid, held["gen"], f"{state} -> {new_state}")
                    state = new_state
                tasks[tid] = dict(
                    owner=par_session(),
                    gen=held["gen"],
                    branch=held["branch"],
                    basis=held["basis"],
                    covers=held["covers"],
                    start_evidence=held.get("start_evidence", ""),
                    intent=held["intent"],
                    state=state,
                    proof=held.get("proof", ""),
                    done=held["done"],
                    remote=held["sha"],
                    kind=held.get("kind", "repair"),
                    target=held.get("target", ""),
                    publisher=par_remote_id(remote),
                    submission_json=json.dumps(held.get("submission") or {}),
                    automatic=held.get("automatic", ""),
                )
                par_save(tasks, events)
                return f"task-{tid} recovered from its remote claim (gen {held['gen']})"
        superseded = (
            old_live
            and held
            and not held.get("bad")
            and (closed or held["gen"] > old["gen"])
        )
        if old_live and not superseded and not takeover:
            raise ParallelError(
                f"task-{tid} is {old['state']}, owned by session {old['owner']} (gen {old['gen']}) on "
                f"{old['branch']}: {old['intent']}. Not claimed. Work on something else, or ask the "
                f"user before --takeover --gen {old['gen']}."
            )
        if old_live and not superseded and gen != old["gen"]:
            raise ParallelError(
                f"takeover expected generation {gen}, board has {old['gen']}; re-read the board"
            )
        new_gen = (old["gen"] + 1) if old else 1
        row = dict(
            owner=par_session(),
            gen=new_gen,
            branch=_par_branch(),
            covers=covers,
            basis=next(iter(q.get("bases", {})), None) or _par_basis(),
            start_evidence=q["evidence"],
            intent=intent,
            state="active",
            proof="",
            done=done,
            remote="",
            kind="repair",
            target="",
            automatic="yes" if automatic else "",
        )
        lease, taken_remote = "", False
        if closed:
            new_gen = row["gen"] = max(new_gen, held["gen"] + 1)
            taken_remote = True
        elif held and not held.get("bad") and held.get("session") != par_session():
            if not takeover:
                raise ParallelError(
                    f"task-{tid} is claimed via {held.get('via')!r} by session {held.get('session')} "
                    f"(gen {held.get('gen')}): {held.get('intent')}. Not claimed. Ask the user "
                    f"before --takeover --gen {held.get('gen')}."
                )
            if gen != held.get("gen"):
                raise ParallelError(
                    f"takeover expected generation {gen}, remote claim has {held.get('gen')}; not claimed"
                )
            if held.get("via") == remote:
                lease = held["sha"]
            taken_remote = True
            new_gen = row["gen"] = max(new_gen, held["gen"] + 1)
        elif held and held.get("bad"):
            raise ParallelError(
                f"the claim for task-{tid} on {held.get('via')!r} cannot be read; not claimed"
            )
        if remote:
            row["publisher"] = par_remote_id(remote)
            # Replacing a closed or superseded row on our publishing remote still needs its exact lease.
            local_refs = par_remote_claims(remote)
            if local_refs is None:
                raise ParallelError(f"cannot read claim remote {remote!r}; not claimed")
            local_ref = local_refs.get(tid)
            if local_ref:
                if local_ref.get("bad") or (
                    not lease and not closed and not taken_remote
                ):
                    raise ParallelError(
                        "the remote claim changed; reread ownership before claiming"
                    )
                if local_ref["gen"] >= new_gen:
                    raise ParallelError(
                        "the remote claim advanced; reread ownership before claiming"
                    )
                lease = local_ref["sha"]
            blob, out = _par_publish(
                remote, tid, row, {"automatic": row["automatic"]}, lease
            )
            if not blob:
                now = par_all_claims()[0].get(tid, {})
                if not now:
                    raise ParallelError(
                        f"could not publish repair on {remote!r}: {out}. For fork-only access, "
                        f"list the writable fork or shared board in {PAR_REPAIR_REMOTES} "
                        "on the project's default branch."
                    )
                raise ParallelError(
                    f"lost the race for task-{tid} on {remote!r} to session {now.get('session', '?')}: "
                    f"{now.get('intent', out)}. Not claimed."
                )
            par_confirm_won(remote, tid, blob, lease)
            row["remote"] = blob
        tasks[tid] = row
        move = "takeover" if old_live or taken_remote else "claim"
        par_log(
            events,
            tid,
            new_gen,
            f"{move} by {par_session()}"
            + (f" from remote gen {new_gen - 1}" if taken_remote else ""),
        )
        par_save(tasks, events)
        return f"task-{tid} claimed by session {par_session()} (gen {new_gen})" + (
            f" on {remote!r}" if remote else ""
        )


def par_announce(col, intent, scope, done, target=""):
    """Announce ordinary work before editing it (C2): who, what, where, from
    which revision and when it is done. Advisory: overlap with live tasks is
    reported and never refused (C4). Returns the lines to print."""
    if par_solo_request():
        raise ParallelError(
            "use lspec start --shared before announcing work to other agents"
        )
    scope = [s.strip() for s in scope for s in s.split(",") if s.strip()]
    if not intent.strip() or not done.strip() or not scope:
        raise ParallelError(
            "an announcement needs --intent, at least one --scope PATH[#ID], and --done; not announced"
        )
    tid = "work-" + uuid.uuid4().hex[:10]
    with ParLock():
        tasks, events = par_load_valid()
        remote = par_claim_remote()
        rc, unknown = par_all_claims()
        if not remote and par_claim_sources():
            raise ParallelError(
                "set lspec.claimremote to a writable remote before announcing shared work"
            )
        if remote and remote in unknown:
            raise ParallelError(
                f"cannot read claim remote {remote!r}, where this announcement would publish; "
                "not announced. Retry when it can be read."
            )
        row = dict(
            owner=par_session(),
            gen=1,
            branch=_par_branch(),
            basis=_par_basis(),
            covers="scope: " + ", ".join(scope),
            start_evidence="",
            intent=" ".join(intent.split()),
            state="active",
            proof="",
            done=" ".join(done.split()),
            remote="",
            kind="work",
            target=target,
        )
        if remote:
            row["publisher"] = par_remote_id(remote)
            blob, out = _par_publish(remote, tid, row, {})
            if not blob:
                raise ParallelError(
                    f"the announcement could not be published to {remote!r}: {out}. Not announced."
                )
            row["remote"] = blob
        tasks[tid] = row
        par_log(events, tid, 1, f"announce by {par_session()}")
        par_save(tasks, events)
    lines = [
        f"announced task-{tid} (gen 1) by session {par_session()} on {row['branch']} from {row['basis']}"
        + (f", published to {remote!r}" if remote else ", on this repository's board")
    ]
    view = dict(tasks=tasks, rc=rc, bad=[], unknown=unknown)
    me = par_session()
    for o, t in sorted(par_tasks_view(view).items()):
        if o == tid or t.get("bad") or t.get("session") == me:
            continue
        if par_overlap(scope, _par_scope_paths(t.get("covers", ""))):
            lines.append(
                f"  overlaps task-{o} [{t.get('kind') or 'repair'}, {t.get('state')}] session "
                f"{t.get('session')} on {t.get('branch')}: {t.get('intent')} — advisory: read it and choose "
                "deliberately; nothing is refused"
            )
    for u in unknown:
        lines.append(
            f"  claims on {u!r}: unknown (could not be read); overlap there is not known"
        )
    lines.append(
        f"  when done: python3 lspec.py board state task-{tid} finished --gen 1 --commit HEAD; "
        f"to submit for review: python3 lspec.py submit task-{tid}"
    )
    return lines


def par_default_target():
    """The branch a landing is observed in when none is configured:
    upstream's default branch when an 'upstream' remote exists (a fork
    contributor's target), else origin or the branch's remote, else the local main."""
    remotes = _par_remotes()
    remote = (
        next((name for name in ("upstream", "origin") if name in remotes), None)
        or par_push_remote()
    )
    if remote:
        head = _pgit(
            "symbolic-ref", "-q", "--short", f"refs/remotes/{remote}/HEAD", check=False
        )
        if head.returncode == 0 and head.stdout.strip():
            return head.stdout.strip()
        for b in ("main", "master"):
            if not _pgit(
                "rev-parse", "--verify", "-q", f"refs/remotes/{remote}/{b}", check=False
            ).returncode:
                return f"{remote}/{b}"
        return f"{remote}/main"
    for b in ("main", "master"):
        if not _pgit(
            "rev-parse", "--verify", "-q", f"refs/heads/{b}", check=False
        ).returncode:
            return b
    return "main"


def par_land_target(remote=None, task=None):
    """Use the submitted target, then the project's configured or default target."""
    configured = config_get("lspec.target")
    return (task or {}).get("target") or configured or par_default_target()


def par_remote_id(remote):
    """A remote identity independent of its alias, with credentials kept off the board."""
    if remote not in _par_remotes():
        return ""
    return _par_location_id(_pgit("remote", "get-url", remote))


def _par_location_id(url):
    from urllib.parse import urlsplit

    if "://" in url:
        parsed = urlsplit(url)
        identity = (
            (parsed.hostname or "")
            + (f":{parsed.port}" if parsed.port else "")
            + parsed.path
        )
    elif re.match(r"^(?:[^/@]+@)?[^/:]+:", url):
        host, path = url.split(":", 1)
        identity = host.split("@")[-1] + "/" + path
    else:
        identity = os.path.realpath(os.path.join(repo_root(), url))
    return _pdigest(identity.rstrip("/").removesuffix(".git"))


def par_local_target(target, identity):
    """Translate a publisher's remote alias into this checkout's namespace."""
    if not identity:
        return target
    remote, _, branch = target.partition("/")
    if remote in _par_remotes() and par_remote_id(remote) == identity:
        return target
    for name in _par_remotes():
        if par_remote_id(name) == identity:
            return f"{name}/{branch}"
    raise ParallelError(
        f"no configured remote matches the repository for {target}; target state unknown"
    )


def par_fetch_target(target):
    """Read TARGET as its remote holds it now (I5): a REMOTE/BRANCH target is
    fetched from that remote, whichever remote the claim lives on; a local
    branch is current already. Raises when it cannot be read."""
    remote, _, branch = target.partition("/")
    is_remote = bool(branch and remote in _par_remotes())
    if is_remote:
        try:
            try:
                f = subprocess.run(
                    [
                        "git",
                        "fetch",
                        "-q",
                        "--no-write-fetch-head",
                        "--no-auto-maintenance",
                        "--no-tags",
                        remote,
                        f"+refs/heads/{branch}:refs/remotes/{remote}/{branch}",
                    ],
                    capture_output=True,
                    text=True,
                    timeout=int(os.environ.get("LSPEC_CLAIM_TIMEOUT", "20")),
                    env=dict(os.environ, GIT_TERMINAL_PROMPT="0"),
                )
            except (subprocess.TimeoutExpired, OSError) as exc:
                raise ParallelError(
                    f"cannot read {target}: target state unknown"
                ) from exc
        finally:
            _invalidate_par_refs()
        if f.returncode:
            first = (f.stderr.strip().splitlines() or ["fetch failed"])[0]
            raise ParallelError(
                f"cannot read {target} from {remote!r} ({first}); whether it landed is unknown. "
                "Not marked landed."
            )
    ref = f"refs/remotes/{target}" if is_remote else f"refs/heads/{target}"
    tip = _pgit("rev-parse", "--verify", "-q", ref + "^{commit}", check=False)
    if tip.returncode:
        raise ParallelError(
            f"cannot read {target}; whether it landed is unknown. Not marked landed."
        )
    return tip.stdout.strip()


def par_task_publisher(row):
    remote = par_claim_remote()
    identity = row.get("publisher")
    if identity and (not remote or par_remote_id(remote) != identity):
        return next(
            (name for name in _par_remotes() if par_remote_id(name) == identity), None
        )
    return remote


def par_finish_tasks(col, pending_ids, view=None):
    """finish's lines on this session's own tasks (dl-par-finish). A clean
    finish means no inherited obligation is pending at HEAD. An active repair
    whose claim basis HEAD contains had its obligation pending there and
    answered since, so it is finished at HEAD; ordinary work is finished only
    by its owner, who knows its done condition; any other task keeps its
    state and reason. A finished or submitted task keeps its claim live until
    its content is observed in the target; finish names the one command that
    records the landing and releases the claim."""
    if repo_root() is None:
        return []
    try:
        tasks, _ = par_load()
    except ParallelError as e:
        return [
            f"{title('CLAIMS')} — this session's tasks cannot be read ({e}); a claim may still be live"
        ]
    mine = sorted(
        t
        for t, r in tasks.items()
        if r["owner"] == par_session() and r["state"] in PAR_LIVE
    )
    if not mine:
        return []
    if view and not view["unknown"]:
        for tid in list(mine):
            row, published = tasks[tid], view["rc"].get(tid, {})
            if (
                row["state"] == "submitted"
                and published.get("state") == "landed"
                and published["session"] == row["owner"]
                and published["gen"] == row["gen"]
            ):
                par_change_state(tid, "landed", row["gen"], main=col.main)
                mine.remove(tid)
        if not mine:
            return []
    lines = []
    if any(tasks[t].get("automatic") != "yes" for t in mine):
        lines.append(f"{title('CLAIMS')} — tasks held at handoff:")
    head12 = _pgit("rev-parse", "--short=12", "HEAD", check=False).stdout.strip()
    for tid in mine:
        r = tasks[tid]
        remote = par_task_publisher(r)
        target = par_land_target(remote, r)
        live = "it has no remote claim"
        if r.get("remote"):
            live = (
                f"its claim stays live on {remote!r}"
                if remote
                else "its published claim's remote is unavailable"
            )
        if r["state"] == "blocked":
            lines.append(
                f"  task-{tid} (gen {r['gen']}) stays blocked ({r['proof'].removeprefix('blocked: ')}); {live}."
            )
            continue
        if r["state"] == "active" and r.get("kind") == "work":
            lines.append(
                f"  task-{tid} (gen {r['gen']}) stays active: announced work is finished by its owner "
                f"(done when: {r.get('done') or '?'}); {live}. When it is done: "
                + cmd(
                    command(
                        col,
                        "board",
                        "state",
                        f"task-{tid}",
                        "finished",
                        "--gen",
                        str(r["gen"]),
                        "--commit",
                        head12,
                    )
                )
                + "; to hand it to someone else: "
                + cmd(
                    command(
                        col,
                        "board",
                        "state",
                        f"task-{tid}",
                        "released",
                        "--gen",
                        str(r["gen"]),
                    )
                )
            )
            continue
        if r["state"] == "active":
            basis = (r.get("basis") or "").strip()
            known = (
                bool(basis)
                and not _merge_base_is_ancestor(
                    basis, "HEAD", check=False
                ).returncode
            )
            if not known:
                lines.append(
                    f"  task-{tid} (gen {r['gen']}) stays active: claimed on {r.get('branch') or '?'} at "
                    f"{basis[:12] or 'an unknown basis'}, which HEAD does not contain, so nothing here shows "
                    f"it done (done when: {r.get('done') or '?'}); {live}."
                )
                continue
            # Ancestry says where the task began, not that it is done: its own
            # obligation must have been pending at its basis. A clean finish
            # means it is pending nowhere at HEAD, so it was answered.
            m = re.match(r"(?:obligation|review) (\S+):", r.get("covers") or "")
            if (
                m
                and r["covers"].startswith("obligation ")
                and m.group(1) in pending_ids
            ):
                lines.append(
                    f"  task-{tid} stays active; its obligation is still pending."
                )
                continue
            try:
                if (r.get("covers") or "").startswith("review "):
                    was = bool(
                        m
                    )  # an owed review; finish already refuses while any review is owed
                else:
                    was = bool(m) and m.group(1) in {
                        q["id"]
                        for q in MergeScanner(col.main).scan(basis)[
                            "additional_questions"
                        ]
                    }
            except ParallelError:
                was = False
            if not was:
                lines.append(
                    f"  task-{tid} (gen {r['gen']}) stays active: no obligation pending at its basis "
                    f"{basis[:12]} is recorded as its cover, so nothing here shows it done (done when: "
                    f"{r.get('done') or '?'}); {live}. When it is done, its owner marks it: "
                    + cmd(
                        command(
                            col,
                            "board",
                            "state",
                            f"task-{tid}",
                            "finished",
                            "--gen",
                            str(r["gen"]),
                            "--commit",
                            head12,
                        )
                    )
                )
                continue
            try:
                par_change_state(
                    tid, "finished", r["gen"], commit="HEAD", main=col.main
                )
            except ParallelError as e:
                lines.append(f"  task-{tid} (gen {r['gen']}) stays active: {e}")
                continue
            r = par_load()[0][tid]
        m = re.search(r"\b([0-9a-f]{12})\b", r["proof"])
        at = m.group(1) if m else "HEAD"
        if r.get("automatic") == "yes" and r["state"] == "finished":
            if par_solo_request() and target.partition("/")[0] in _par_remotes():
                lines.append(
                    f"  Repair {at} finished locally. A subsequent shared start will check {target}."
                )
                continue
            try:
                observed = par_change_state(
                    tid, "landed", r["gen"], commit=at, target=target, main=col.main
                )
                lines.append("  " + observed)
                continue
            except ParallelAwaitingLanding:
                lines.append(
                    f"  Repair {at} finished locally. A subsequent start will check for its landing on {target}."
                )
                continue
            except ParallelError as exc:
                lines.append(f"  Automatic repair task-{tid}: {exc}")
                continue
        lines.append(
            f"  task-{tid} (gen {r['gen']}) {r['state']} at {at}; {live} until {at} is observed in {target}."
        )
        if r["state"] == "finished":
            lines.append(
                "    To submit it for review: "
                + cmd(command(col, "submit", f"task-{tid}"))
            )
        lines.append(
            "    Once it is in the target, by any merge method, record the landing and release the claim: "
            + cmd(
                command(
                    col,
                    "board",
                    "state",
                    f"task-{tid}",
                    "landed",
                    "--gen",
                    str(r["gen"]),
                    "--commit",
                    at,
                )
            )
        )
    return lines


class ParallelAwaitingLanding(ParallelError):
    """The intended target was readable and does not yet contain this revision."""


def par_landing_proof(main, tid, row, sha, target, submission):
    expected = row.get("target")
    if expected and target not in (
        expected,
        par_local_target(expected, submission.get("target_repo")),
    ):
        raise ParallelError(
            f"this task was submitted for {expected}; cannot mark it landed on {target}"
        )
    target = par_local_target(target, submission.get("target_repo"))
    tip = par_fetch_target(target)
    landing = par_detect_landing(sha, tip)
    if not landing["landed"]:
        raise ParallelAwaitingLanding(
            f"Checked {target}. It does not yet contain {sha[:12]}. The claim is still live. "
            "Retry after the commit lands. Not marked landed. "
            "For a rewritten landing use land --record with the PR's actual revisions."
        )
    if landing.get("record"):
        problems = par_verify_commit(main, landing["record"])
        if problems:
            raise ParallelError(
                "landing record cannot be verified: " + "; ".join(problems)
            )
    review = landing["review"]
    if landing.get("pending_merge") or landing.get("record"):
        questions = MergeScanner(main).scan(tip)["additional_questions"]
        if any(landing["at"] in q["origins"] for q in questions):
            raise ParallelError(
                f"combination unreviewed at {landing['at'][:12]}; reconcile on {target}, "
                "then retry. The claim is still live."
            )
        if landing.get("pending_merge"):
            review = (
                "combined result has no outstanding integration questions at "
                + tip[:12]
            )
    par_require_repair_clear(main, tid, row, tip, rewritten=bool(landing.get("record")))
    return (
        f"landed {sha[:12]} observed in {target} at {tip[:12]}: {landing['method']} at "
        f"{landing['at'][:12]}; {review}; target revision {tip}"
    )


def par_refresh_automatic(col, view):
    """Check finished automatic repairs against the target recorded at handoff."""
    if view["bad"] or view["unknown"] or par_solo_request():
        return
    changed = False
    for tid, row in par_tasks_view(view).items():
        if (
            row.get("automatic") != "yes"
            or row.get("state") != "finished"
            or row.get("contested")
        ):
            continue
        local = view["tasks"].get(tid, {})
        try:
            if local.get("owner") == par_session():
                par_change_state(
                    tid, "landed", row["gen"], target=row.get("target"), main=col.main
                )
            elif (view["rc"].get(tid) or {}).get("completion"):
                par_observe_submission(col, tid, None, expected=view["rc"][tid]["sha"])
            else:
                continue
            changed = True
        except ParallelAwaitingLanding:
            pass
        except ParallelError as exc:
            print(f"Automatic repair task-{tid} is awaiting integration: {exc}")
    for tid, local in view["tasks"].items():
        remote = view["rc"].get(tid, {})
        if (
            local.get("automatic") == "yes"
            and local["state"] == "finished"
            and local["owner"] == par_session()
            and remote.get("state") == "landed"
            and remote.get("session") == local["owner"]
            and remote.get("gen") == local["gen"]
        ):
            try:
                par_change_state(tid, "landed", local["gen"], main=col.main)
                changed = True
            except ParallelError as exc:
                print(f"Automatic repair task-{tid}: {exc}")
    if changed:
        view.update(par_board_view(col, pending=view["pending"]))


def par_observe_submission(col, tid, target, expected=None):
    """A maintainer may certify an observed landing without taking ownership of the work."""
    claims, unknown = par_all_claims()
    row = claims.get(tid)
    if unknown or not row or row.get("bad") or row.get("contested"):
        raise ParallelError("submitted task unavailable or ownership unknown")
    if expected and row["sha"] != expected:
        raise ParallelError(
            "claim changed during the landing check; retry against the current generation"
        )
    if row.get("state") == "landed":
        return row["proof"]
    sub = row.get("submission") or {}
    if row.get("state") == "finished" and row.get("automatic") == "yes":
        sub = row.get("completion") or {}
        if not sub.get("target_repo"):
            raise ParallelError(
                "the completion names a checkout-local target; its owner must observe the landing"
            )
    elif row.get("state") != "submitted":
        sub = {}
    if not sub.get("commit") or not row.get("target"):
        raise ParallelError(
            "only a published submission with an intended target can be observed by a peer"
        )
    proof = par_landing_proof(
        col.main, tid, row, sub["commit"], target or row["target"], sub
    )
    payload = {k: v for k, v in row.items() if k not in ("sha", "via", "contested")}
    payload.update(
        state="landed",
        proof=proof,
        moves=[*row.get("moves", []), "landed"],
        observed_by=par_session(),
    )
    blob, error = par_push_claim(row["via"], tid, payload, row["sha"])
    if not blob:
        raise ParallelError(
            f"{proof}. Could not close the task on its publisher: {error}"
        )
    return f"task-{tid} is now landed ({proof})"


def par_change_state(
    tid, state, gen, commit=None, target=None, evidence="", submission=None, main=None
):
    tid = tid[5:] if tid.startswith("task-") else tid
    with ParLock():
        tasks, events = par_load_valid()
        r = tasks.get(tid)
        if not r:
            raise ParallelError(f"no task-{tid}")
        if r["owner"] != par_session() or r["gen"] != gen:
            raise ParallelError(
                f"task-{tid} is owned by session {r['owner']} at generation {r['gen']}; you are "
                f"{par_session()} expecting generation {gen}. Not changed."
            )
        if state not in PAR_NEXT[r["state"]]:
            order = {
                "landed": "finished, then landed",
                "submitted": "finished, then submitted",
            }.get(state, "")
            raise ParallelError(
                f"task-{tid} cannot go {r['state']} -> {state}"
                + (f" (the order is {order})" if order else "")
            )
        if state == "blocked" and not evidence.strip():
            raise ParallelError(
                'a blocked task needs its reason: --evidence "what it is waiting on". Not changed.'
            )
        remote = par_task_publisher(r)
        if r.get("publisher") and not remote:
            raise ParallelError(
                "no configured remote matches the published claim; ownership unknown. Not changed."
            )
        if r["remote"] and not remote:
            raise ParallelError(
                "the publishing remote is unavailable; the task has not changed"
            )
        remote_ours, held = True, None
        if remote and r["remote"]:
            rc = par_remote_claims(remote)
            if rc is None:
                raise ParallelError(f"cannot read claim remote {remote!r}; not changed")
            held = rc.get(tid)
            if (
                state == "landed"
                and held
                and held.get("state") == "landed"
                and held["session"] == r["owner"]
                and held["gen"] == r["gen"]
            ):
                par_log(events, tid, gen, f"{r['state']} -> landed")
                r.update(state="landed", proof=held["proof"], remote=held["sha"])
                par_save(tasks, events)
                return f"task-{tid} is now landed ({r['proof']})"
            remote_ours = bool(held) and held["sha"] == r["remote"]
            if remote_ours and r.get("kind") == "repair" and state != "released":
                claims, unknown = par_all_claims()
                winner = claims.get(tid, {})
                if (
                    unknown
                    or winner.get("bad")
                    or winner.get("contested")
                    or winner.get("sha") != held["sha"]
                ):
                    raise ParallelError(
                        "repair ownership changed or is unknown; the prior owner may release its row"
                    )
            if not remote_ours and state != "released":
                raise ParallelError(
                    f"the remote claim on task-{tid} is now held by "
                    f"{held.get('session') if held else 'nobody'}; not changed. You may release your own row."
                )
        proof = r["proof"]
        extra = {}
        if state == "blocked":
            proof = "blocked: " + evidence.strip()
        elif state == "active":
            proof = ""
        if state in ("finished", "submitted", "landed"):
            recorded = re.match(r"(?:finished|submitted) at ([0-9a-f]+)", r["proof"])
            revision_name = commit or (recorded[1] if recorded else "HEAD")
            revision = _pgit(
                "rev-parse",
                "--verify",
                "--end-of-options",
                revision_name + "^{commit}",
                check=False,
            )
            sha = revision.stdout.strip() if revision.returncode == 0 else ""
            if not sha:
                raise ParallelError("--commit does not name a commit")
            main = main or default_main() or "live-spec.html"
            par_require_repair_clear(main, tid, r, sha)
            if state == "finished" and r.get("kind") == "work":
                if working_changes(repo_root()) or not par_gated(sha):
                    raise ParallelError("finish work at a clean, reconciled commit")
                if (
                    r["basis"] != "none"
                    and _merge_base_is_ancestor(
                        r["basis"], sha, check=False
                    ).returncode
                ):
                    raise ParallelError(
                        "the finished revision does not descend from the announcement"
                    )
            if state == "landed" and (not recorded or not sha.startswith(recorded[1])):
                raise ParallelError(
                    "--commit must name the work recorded as finished or submitted"
                )
            if state == "submitted" and submission is None:
                raise ParallelError(
                    "use lspec submit to verify the published branch and record its target"
                )
            if (
                state == "submitted"
                and r["state"] == "finished"
                and (
                    not recorded
                    or _merge_base_is_ancestor(
                        recorded[1], sha, check=False
                    ).returncode
                )
            ):
                raise ParallelError(
                    "--commit must name the work recorded as finished, or a commit that integrates it"
                )
            if state == "finished" and r.get("automatic") == "yes":
                intended = par_land_target(remote, r)
                extra["completion"] = dict(
                    commit=sha,
                    target=intended,
                    target_repo=par_remote_id(intended.partition("/")[0]),
                )
                r["target"] = intended
            if state == "landed":
                target = target or par_land_target(remote, r)
                sub = (
                    (held or {}).get("submission")
                    or (held or {}).get("completion")
                    or json.loads(r.get("submission_json") or "{}")
                )
                proof = par_landing_proof(main, tid, r, sha, target, sub)
                if evidence:
                    proof += "; " + evidence
            elif state == "submitted":
                where = submission or {}
                extra["submission"] = dict(commit=sha, **where)
                proof = (
                    f"submitted at {sha[:12]}"
                    + (f" to {where['pushed']}" if where.get("pushed") else "")
                    + (f" for {where['target']}" if where.get("target") else "")
                    + (f"; {evidence}" if evidence else "")
                )
            else:
                proof = f"{state} at {sha[:12]}; {evidence}".strip("; ")
        if (
            remote
            and r["remote"]
            and remote_ours
            and state in ("landed", "released")
            and r.get("kind") != "repair"
        ):
            if not par_delete_claim(remote, tid, r["remote"]):
                raise ParallelError(
                    "the remote claim changed while releasing; not changed"
                )
        elif remote and r["remote"] and remote_ours:
            payload = {k: v for k, v in held.items() if k not in ("sha", "via")}
            payload.update(
                state=state, proof=proof, moves=[*held.get("moves", []), state], **extra
            )
            if extra.get("completion"):
                payload["target"] = r["target"]
            if state == "submitted" and extra["submission"].get("target"):
                payload["target"] = extra["submission"]["target"]
            blob, error = par_push_claim(remote, tid, payload, r["remote"])
            if not blob:
                raise ParallelError(f"remote state update refused: {error}")
            r["remote"] = blob
        par_log(events, tid, r["gen"], f"{r['state']} -> {state}")
        r["state"], r["proof"] = state, proof
        if state == "submitted" and extra["submission"].get("target"):
            r["target"] = extra["submission"]["target"]
            r["submission_json"] = json.dumps(
                extra["submission"], separators=(",", ":")
            )
        par_save(tasks, events)
        return f"task-{tid} is now {state}" + (f" ({proof})" if proof else "")


def par_wait(col, timeout, interval):
    import math

    if not (
        math.isfinite(timeout)
        and timeout >= 0
        and math.isfinite(interval)
        and interval > 0
    ):
        raise ParallelError(
            "wait requires a finite nonnegative timeout and a positive finite interval"
        )
    deadline = time.monotonic() + timeout
    while True:
        v = par_board_view(col)
        pend = v["pending"]
        if pend is None or v["tasks"] is None:
            print(
                "board wait: obligations or the board cannot be read; cannot wait. Nothing changed."
            )
            return 2
        states = [
            (
                q,
                *par_ownership(
                    q, v["tasks"], v["rc"], v["unknown"], v.get("publishers", ())
                ),
            )
            for q in pend + par_review_repairs(col)
        ]
        unknown = [x for x in states if x[1] == "unknown"]
        if unknown:
            print(
                f"board wait: ownership unknown ({unknown[0][2]}); cannot wait. Nothing changed."
            )
            return 2
        others = [x for x in states if x[1] == "other"]
        if not others:
            print("board wait: no other session holds a pending obligation.")
            print(
                "  Next: git fetch; bring in the shared branch (fast-forward if you have no commits, otherwise a "
                "merge through the gate); then " + cmd(command(col, "start")) + "."
            )
            return 0
        blocked = [x for x in others if "blocked" in x[2]]
        if blocked and len(blocked) == len(others):
            for q, _, d in blocked:
                print(f"board wait: {q['id']} is held by {d}")
            print(
                "  It is waiting on a decision; waiting will not help. End with "
                + cmd(command(col, "finish", "--blocked", "REASON"))
                + "."
            )
            return 3
        if time.monotonic() >= deadline:
            for q, _, d in others:
                print(f"board wait: still held after {int(timeout)}s: {q['id']} by {d}")
            print(
                "  Timed out; nothing changed. Do not take over without the user's agreement. End with "
                + cmd(command(col, "finish", "--blocked", "REASON"))
                + "."
            )
            return 4
        time.sleep(min(interval, max(0.0, deadline - time.monotonic())))


# ---- landing by any merge method (dl-par-landing) ---------------------------


def _par_tree(rev):
    expr = rev + "^{tree}"
    resolved = _must_resolve_objects([expr], cwd=os.getcwd())
    if resolved is not None:
        return resolved[0]
    return _pgit("rev-parse", expr)


def _prefetch_par_trees(revs):
    exprs = [rev + "^{tree}" for rev in dict.fromkeys(revs) if rev]
    if exprs:
        _batch_resolve_objects(exprs, cwd=os.getcwd())


def _par_trees_equal(a, b):
    trees = _must_resolve_objects([a + "^{tree}", b + "^{tree}"], cwd=os.getcwd())
    if trees is not None:
        return trees[0] == trees[1]
    return _par_tree(a) == _par_tree(b)


def par_gated(sha):
    """True when commit SHA carries a receipt naming its own parents and tree."""
    raw = _pgit("cat-file", "commit", sha)
    head, _, body = raw.partition("\n\n")
    parents = [l.split()[1] for l in head.splitlines() if l.startswith("parent ")]
    tree = next(l.split()[1] for l in head.splitlines() if l.startswith("tree "))
    m = _PAR_CANDIDATE_RE.findall(body)
    return (
        len(m) == 1
        and (m[0][0].split(",") if m[0][0] != "-" else []) == parents
        and m[0][1] == tree
    )


PAR_ARCHIVE = ".lspec/landings"
_PAR_ARCHIVE_MEMO = {}  # (tree, roots, cwd/env/object identity) -> successful (record, parent) pairs


def _par_cached_archive_files(cwd, tree):
    """Canonical full-tree file map for TREE from cached raw or persistent tree
    data, without launching Git; None on a cache miss."""
    if not isinstance(tree, str):
        return None
    cached = _PAR_TREE_FILES.get((cwd, tree))
    if cached is not None:
        return cached
    raw = _par_tree_files_from_raw(cwd, tree)
    if raw is not None:
        return raw
    if _FULL_OID_RE.fullmatch(tree):
        expr = tree + "^{tree}"
        cached = _PAR_TREE_FILES.get((cwd, expr))
        if cached is not None:
            return cached
        return _par_tree_files_from_raw(cwd, expr)
    return None


def par_archived_records(tree, roots):
    """Read immutable review commits carried as files through host history rewrites."""
    roots = tuple(roots)
    key = (tree, roots, _blob_cache_base(os.getcwd()))
    cached = _PAR_ARCHIVE_MEMO.get(key)
    if cached is not None:
        return list(cached)
    candidates = []
    files = _par_cached_archive_files(os.getcwd(), tree)
    if files is not None:
        for path in sorted(files):
            name = re.fullmatch(
                re.escape(PAR_ARCHIVE) + r"/([0-9a-f]{40})-([0-9a-f]{40})[.]commit",
                path,
            )
            if not name:
                continue
            mode, oid = files[path]
            kind = "commit" if mode == "160000" else "blob"
            candidates.append((path, name, mode, kind, oid))
    else:
        entries = _pgit("ls-tree", "-r", "--full-tree", tree, "--", PAR_ARCHIVE)
        for line in entries.splitlines():
            meta, _, path = line.partition("\t")
            name = re.fullmatch(
                re.escape(PAR_ARCHIVE) + r"/([0-9a-f]{40})-([0-9a-f]{40})[.]commit",
                path,
            )
            if not name:
                continue
            mode, kind, oid = meta.split()
            candidates.append((path, name, mode, kind, oid))
    records = []
    for path, name, mode, kind, oid in candidates:
        if mode != "100644" or kind != "blob":
            raise ParallelError(f"invalid landing archive {path}")
        raw = _par_blob(oid)
        headers, _, message = raw.partition(b"\n\n")
        body = message.decode("utf-8", errors="replace")
        parents = re.findall(rb"^parent ([0-9a-f]{40})$", headers, re.M)
        mapping = _PAR_LANDING_RE.findall(body)
        if (
            len(mapping) != 1
            or mapping[0][:2] != name.groups()
            or len(parents) != 1
            or not re.search(r"^Reconciled: landing-source-v1 ", body, re.M)
        ):
            raise ParallelError(f"invalid landing receipt in {path}")
        parent = parents[0].decode()
        if not any(
            not _pgit(
                "merge-base", "--is-ancestor", parent, root, check=False
            ).returncode
            for root in roots
        ):
            raise ParallelError(
                f"{path}: the review was based on a commit outside the target history"
            )
        record = (
            subprocess.run(
                ["git", "hash-object", "-t", "commit", "-w", "--stdin"],
                input=raw,
                capture_output=True,
                check=True,
            )
            .stdout.decode()
            .strip()
        )
        if not par_gated(record) or _par_tree(record) != _par_tree(parent):
            raise ParallelError(
                f"{path}: archived receipt differs from its reviewed parents or tree"
            )
        par_rewrite_range(mapping[0][2], mapping[0][1], parent, mapping[0][3])
        records.append((record, parent))
    _PAR_ARCHIVE_MEMO[key] = list(records)
    return list(records)


def par_archive_record(col, revision, task, target):
    """Make an already reconciled review survive another squash or rebase."""
    record = _pgit("rev-parse", "--verify", "--end-of-options", revision + "^{commit}")
    body = _pgit("show", "-s", "--format=%B", record)
    mapping = _PAR_LANDING_RE.findall(body)
    if len(mapping) != 1 or not body.startswith(f"review: landing task-{task}\n"):
        raise ParallelError("the revision is not this task's landing review")
    info = re.findall(r"^Reconciled: landing-source-v1 (.+)$", body, re.M)
    if len(info) != 1:
        raise ParallelError("the landing review needs an explicit source record")
    stored_target = json.loads(info[0])["target"]
    tip = par_fetch_target(target or stored_target)
    if _pgit("merge-base", "--is-ancestor", record + "^", tip, check=False).returncode:
        raise ParallelError(
            "the record must be reviewed from an existing target commit before it can be archived"
        )
    problems = par_verify_commit(col.main, record)
    if problems:
        raise ParallelError("invalid landing review: " + "; ".join(problems))
    source, at, _, _ = mapping[0]
    root = Path(repo_root())
    path = root / PAR_ARCHIVE / f"{source}-{at}.commit"
    if path.resolve() != path:
        raise ParallelError(
            "the landing archive path must be inside the checkout and contain no symlink"
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = subprocess.run(
        ["git", "cat-file", "commit", record], capture_output=True, check=True
    ).stdout
    try:
        with path.open("xb") as output:
            output.write(raw)
    except FileExistsError:
        if path.read_bytes() != raw:
            raise ParallelError("another review already occupies this landing archive")
    _pgit("add", "--", str(path))
    print(
        f"Staged {path.relative_to(root)}. Reconcile and commit this file, then submit it through project policy."
    )
    return 0


def par_detect_landing(sha, target):
    """Follow ancestry or an explicit reviewed landing record on the target."""
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        sha = _pgit("rev-parse", "--verify", "--end-of-options", sha + "^{commit}")
    tip = _pgit("rev-parse", "--verify", "--end-of-options", target + "^{commit}")
    if not _merge_base_is_ancestor(sha, tip, check=False).returncode:
        after = (
            []
            if _same_commit_endpoints(tip, sha)
            else _pgit(
                "rev-list", "--first-parent", "--reverse", tip, "^" + sha
            ).split()
        )
        # The first commit on the target's first-parent line that contains sha.
        m = next(
            (
                c
                for c in after
                if not _merge_base_is_ancestor(sha, c, check=False).returncode
            ),
            None,
        )
        if m is None or _pgit("rev-parse", m + "^1") == sha:
            # sha is on the target's first-parent line: it is the landed commit itself
            return dict(
                landed=True,
                method="fast-forward",
                at=sha,
                pre=sha,
                review="reviewed at its own commit",
            )
        pre = _pgit("rev-parse", m + "^1")
        if par_gated(m):
            review = "reviewed at the merge (its receipt names its parents and tree)"
        elif (
            _par_trees_equal(m, sha)
            and not _merge_base_is_ancestor(
                pre, sha, check=False
            ).returncode
        ):
            review = "reviewed: the merge result is the submission's own reviewed tree"
        else:
            review = (
                "combination unreviewed: a merge made outside the gate; its obligations are inherited by every "
                "later commit (start lists them)"
            )
        return dict(
            landed=True,
            method="merge",
            at=m,
            pre=pre,
            review=review,
            pending_merge=review.startswith("combination unreviewed"),
        )
    records = _pgit(
        "log",
        "--format=%H",
        "--fixed-strings",
        f"--grep=Reconciled: landing-v1 {sha} ",
        tip,
    ).split()
    records.extend(record for record, _ in par_archived_records(tip, [tip]))
    for record in records:
        body = _pgit("show", "-s", "--format=%B", record)
        for source, at, pre, method in _PAR_LANDING_RE.findall(body):
            if (
                source == sha
                and par_gated(record)
                and not _merge_base_is_ancestor(
                    at, record, check=False
                ).returncode
            ):
                return dict(
                    landed=True,
                    method=method,
                    at=at,
                    pre=pre,
                    record=record,
                    review="reviewed in landing record " + record[:12],
                )
    return dict(landed=False)


_PAR_LANDING_RE = re.compile(
    r"^Reconciled: landing-v1 ([0-9a-f]{40}) ([0-9a-f]{40}) ([0-9a-f]{40}) ([\w-]+)$",
    re.M,
)


def par_rewrite_range(before, at, tip, method):
    """The host-reported first-parent range, checked against the actual target."""
    chain = _pgit("rev-list", "--first-parent", tip).split()
    if before not in chain or at not in chain or chain.index(before) <= chain.index(at):
        raise ParallelError(
            "the reported before and landed revisions must bound a range on the target's first-parent history"
        )
    commits = chain[chain.index(at) : chain.index(before)]
    if method == "squash" and len(commits) != 1:
        raise ParallelError("a squash must name exactly one landed commit")
    if method not in ("squash", "rebase", "squash-or-rebase"):
        raise ParallelError(f"unknown rewrite method {method!r}")
    if any(
        len(line.split()) != 2
        for line in _pgit(
            "rev-list", "--parents", "--first-parent", f"{before}..{at}"
        ).splitlines()
    ):
        raise ParallelError("a rewritten landing must be a linear range")


def par_landing_items(ctx, items, landing, parents, tree):
    """A landing record (dl-par-landing): a squash or rebase replaced the
    submission's commits, so their merge records left the target's history,
    and the combination it landed in may be one nobody reviewed. The record
    treats the landing commit as a merge of the target before it and the
    submission, declares what that combination makes new, carries the
    submission's own open and resolved obligations, and asks each of them,
    with every change the landing dropped, against this candidate."""
    S, C, P = landing["sha"], landing["at"], landing["pre"]
    binding = dict(parents=parents, tree=tree)
    if (
        len(parents) != 1
        or _pgit("merge-base", "--is-ancestor", C, parents[0], check=False).returncode
    ):
        items.append(
            item(
                "landing",
                landing["task"],
                f"the landing record belongs on the target, after {C[:12]}",
                True,
                detail=f"check out {landing.get('target') or 'the target'} at or after {C[:12]}, then rerun "
                "lspec land TASK --record",
            )
        )
        return items
    try:
        _prefetch_par_trees([C, P, S])
        sc = MergeScanner(ctx.staged.main)
        at, pre, sub = (
            sc.snapshot(_par_tree(C)),
            sc.snapshot(_par_tree(P)),
            sc.snapshot(_par_tree(S)),
        )
        now = sc.snapshot(tree)
        declared = {}
        for key in sorted(sc.keys(at) | sc.keys(pre) | sc.keys(sub)):
            ev = sc.evidence(at, key)
            if ev and not any(
                (o := sc.evidence(s, key)) and o["digest"] == ev["digest"]
                for s in (pre, sub)
            ):
                declared[key] = ev["digest"]
        base = landing.get("base") or _pgit("merge-base", S, C)
        mine = sc.scan(S)
        for q in mine["additional_questions"]:
            # The submission's own open obligations came from merges that are
            # no longer in the target's history: carried to the landing.
            key = tuple(q["key"])
            ev = sc.evidence(at, key)
            if ev and all(
                _pgit("merge-base", "--is-ancestor", o, C, check=False).returncode
                for o in q["origins"]
            ):
                declared.setdefault(key, ev["digest"])
        pending_now = {q["id"]: q for q in sc.scan(parents[0])["additional_questions"]}
        carried = {}
        for e in mine["resolved"]:
            qid = _pdigest(list(e["key"]))[:16]
            if (
                qid in pending_now
                and not _pgit(
                    "merge-base", "--is-ancestor", e["origin"], C, check=False
                ).returncode
            ):
                carried[qid] = pending_now[
                    qid
                ]  # resolved in the submission, pending again in the target
        # A change restored since the landing, in an ordinary commit before this record, is kept.
        drops = [
            q
            for q in par_dispositions([P, S], _par_tree(C))
            if not _par_restored_tree(tree, q)
        ]
    except ParallelError as e:
        kind = "incomplete" if isinstance(e, ParallelIncomplete) else "unestablished"
        items.append(
            item(
                "parallel",
                "history",
                "the landing cannot be analysed",
                True,
                detail=f"{kind}: {e}; the submission {S[:12]} and its history must be present here",
            )
        )
        return items
    lines = [
        f"Reconciled: landing-v1 {S} {C} {P} {landing['method'].replace(' ', '-')}"
    ]
    if landing.get("evidence"):
        lines.append(
            "Reconciled: landing-source-v1 "
            + json.dumps(
                dict(
                    evidence=landing["evidence"],
                    target=landing["target"],
                    submission_tree=_par_tree(S),
                    before_tree=_par_tree(P),
                    landed_tree=_par_tree(C),
                ),
                ensure_ascii=True,
            )
        )
    lines += [
        f"Reconciled: landing-event-v1 {C} {d} {json.dumps(list(k), separators=(',', ':'))}"
        for k, d in sorted(declared.items())
    ]
    for c in _pgit("rev-list", "--reverse", f"{base}..{S}").split():
        for rec in re.findall(
            r"^Reconciled: ((?:assessment|disposition)-v1 .*)$",
            _pgit("show", "-s", "--format=%B", c),
            re.M,
        ):
            lines.append(f"Reconciled: landing-note-v1 {c[:12]} {rec}")
    for q in drops:
        description = {
            k: q[k]
            for k in ("path", "passage", "kind", "base", "introduced", "final", "by")
        }
        lines.append(
            f"Reconciled: landing-loss-v1 {C} {q['id']} "
            + json.dumps(description, ensure_ascii=True)
        )
    ctx.landing_trailers = lines
    # A rewrite can remove an ordinary review trailer as well as a merge assessment.
    # Only recover reviews the source had actually cleared, on unchanged evidence.
    source_col = Collection(ctx.staged.main, basis=S)
    source_debt = {dep_name(r) for r in owed_reviews(source_col, basis=S)}
    recover = {}
    current_debt = head_obligations(ctx)
    for r in current_debt:
        name = dep_name(r)
        if r["kind"] == "unknown" or name in source_debt:
            continue
        key = par_review_key(r)
        prior, current = sc.evidence(sub, key), sc.evidence(now, key)
        if prior and current and prior["digest"] == current["digest"]:
            recover.setdefault(name, []).append(r)
    view = par_gate_view(ctx) if recover else None
    for name, rows in recover.items():
        if len(rows) != sum(dep_name(r) == name for r in current_debt):
            continue  # a claim-wide review must cover all its outstanding edges
        for r in rows:
            q = par_typed_repair(r)
            detail = par_bind_lease(ctx, q, view)
            if detail:
                items.append(
                    item(
                        "claim",
                        q["id"],
                        f"claim owed review {q['id']} before restoring {name}'s review",
                        True,
                        detail=detail,
                    )
                )
        excerpts = [sc.evidence(now, par_review_key(r)) for r in rows]
        carrier = item(
            "cross-parent",
            "landing-review " + name,
            f"confirm the submission's review of {name}",
            False,
            evidence=_pdigest([S, C, binding, excerpts]),
            excerpt="\n".join(
                f"{address}: {value}"
                for ev in excerpts
                for address, value in ev["excerpts"].items()
            ),
            question="Do these dependent and target claims still agree? Give the specific reason.",
        )
        carrier["claim"] = carrier["landing_review"] = name
        items.append(carrier)
    owed = []
    for key in declared:
        ev = sc.evidence(now, key)
        if ev is not None:
            owed.append(
                dict(
                    id=_pdigest(list(key))[:16],
                    key=key,
                    kind=key[0],
                    evidence=ev["digest"],
                    excerpts=ev["excerpts"],
                    origins=[C],
                )
            )
    for qid, q in carried.items():
        ev = sc.evidence(now, tuple(q["key"]))
        if ev is not None and qid not in {o["id"] for o in owed}:
            owed.append(
                dict(
                    q,
                    key=tuple(q["key"]),
                    evidence=ev["digest"],
                    excerpts=ev["excerpts"],
                )
            )
    for q in owed:
        carrier = item(
            "cross-parent",
            q["id"],
            "assess at the landing " + " <-> ".join(q["key"][1:]),
            False,
            question=f"{S[:12]} landed by {landing['method']} at {C[:12]}, combined with target content "
            "it may not have integrated. Does this exact relationship or complete status view hold now? "
            "Answer holds with a specific reason only if it does; otherwise repair and restage.",
        )
        carrier["assessments"] = [q]
        items.append(carrier)
    for it in items:
        if it.get("assessments") and "assessment_candidate" not in it:
            it["assessment_candidate"] = binding
            it["evidence"] = _pdigest(
                dict(
                    original=it["evidence"],
                    candidate=binding,
                    assessments=it["assessments"],
                )
            )
            for q in it["assessments"]:
                it["excerpt"] = (
                    (it.get("excerpt") or "")
                    + f"\nexact assessment {q['id']} [{q['evidence']}]\n"
                    + "\n".join(f"{n}: {t}" for n, t in q["excerpts"].items())
                )
                it["excerpt"] += "\nobligation origins: " + ", ".join(q["origins"])
    shown = lambda v: "(absent)" if v is None else v
    virtual = dict(parents=[P, S], tree=_par_tree(C))
    for q in drops:
        it = item(
            "disposition",
            q["id"],
            f"{q['kind']} at the landing: {q['path']}#{q['passage']}",
            False,
            evidence=_pdigest(dict(candidate=binding, landing=virtual, question=q)),
            excerpt="\n".join(
                [
                    f"{q['kind']}: {q['path']}#{q['passage']}",
                    "base:      " + shown(q["base"]),
                    "parent:    " + shown(q["introduced"]),
                    "landed:    " + shown(q["final"]),
                    (
                        "absent from: "
                        if q["kind"].startswith("deletion")
                        else "present in: "
                    )
                    + ", ".join(q["by"]),
                    f"landing: {landing['method']} {C} of {S} onto {P}",
                    "merge base: " + q["base_commit"],
                ]
            ),
            question="The landing combined the target and the submission and did not keep this change. If the "
            "loss is unintended, restore it, stage, and rerun reconcile. If it is intended, answer intended "
            "with --ref naming the passage in the candidate whose content justifies it, and a specific reason.",
        )
        it["disposition"], it["disposition_candidate"], it["landing_candidate"] = (
            q,
            binding,
            virtual,
        )
        it["landing_at"] = C
        items.append(it)
    return items


def par_landing_disposition_line(C, q, ref, reason):
    return (
        f"Reconciled: landing-disposition-v1 {C} {q['id']} {q['digest']} {ref} — "
        + " ".join(reason.split())
    )


def par_inherited_dispositions(sc, sha, parents, body=None):
    """Dispositions a merge made outside the gate still owes (I1, I4): a host
    merge records no answer, so each change it dropped stays an obligation
    of every later commit until one restores it or answers it. BODY, when the
    caller already read the scan's messages in one batch, avoids a second
    per-merge read."""
    if sha in _PAR_DISP_MEMO:
        return _PAR_DISP_MEMO[sha]
    tree = _par_tree(sha)
    if body is None:
        body = _pgit("show", "-s", "--format=%B", sha)
    recorded = {
        qid: (ps, t, evidence, ref)
        for qid, ps, t, evidence, ref, _ in _PAR_DISPOSITION_RE.findall(body)
    }
    out = []
    for q in par_dispositions(parents, tree):
        record = recorded.get(q["id"])
        if (
            record
            and record[:3] == (",".join(parents), tree, q["digest"])
            and not par_ref_problem(tree, record[3])
        ):
            continue
        key = ("disposition", f"{q['path']}#{q['passage']}", sha, q["id"])
        out.append(dict(origin=sha, key=key, q=q))
    _PAR_DISP_MEMO[sha] = out
    return out


_PAR_DISP_MEMO = (
    {}
)  # merge sha -> its inherited dispositions: a commit's content never changes

# Process-memo registries: clear every process memo through the right list.
# Every future memo declares its layer, registry (one of these), schema/key
# identity, hit policy, validator and bounds, invalidation path, fallback, and
# the process-count test that holds it.
_DISCOVERY_MEMOS = [
    _ROOTS,
    _GIT_PATHS,
    _STATUS_MEMO,
    _GIT_COMMON_DIRS,
    _GITDIRS,
    _REPO_FACTS,
    _BRANCHES,
    _SHALLOW_PROBES,
    _SHALLOW,
    _HEADS,
    _HEAD_TREES,
    _SHORT_HEADS,
    _OBJECT_EXISTS,
    _OBJECT_RESOLUTIONS,
    _MUTABLE_RESOLUTIONS,
    _MERGE_BASE_MEMO,
    _ANCESTRY_OBJECT_ENV,
    _WRITE_TREES,
    _PAR_REFS_CACHE,
]
_HISTORY_MEMOS = [
    _FILES,
    _BLOBS,
    _LOGS,
    _FLOORS,
    _BASELINES,
    _MERGE_SCANS,
    _PAR_DISP_MEMO,
    _PAR_TREE_FILES,
    _PAR_BLOBS,
    _PAR_ARCHIVE_MEMO,
    _PAR_ACTIVE_CACHE,
    _SHALLOW,
    _HEADS,
    _HEAD_TREES,
    _TREES,
    _TREE_OBJECTS,
    _TREE_LISTINGS,
    _INDEX,
    _INDEX_RAW,
    _DIFFS,
    _COMMIT_BODIES,
    _CANON,
    _RELS,
    _REPO_RELS,
    _SPECS,
    _SPECS_USED,
    _BASELINE_PATHS,
]


def _par_restored(sc, head, q):
    """True when HEAD's tree holds again the change Q's merge dropped."""
    return _par_restored_tree(_par_tree(head), q)


def _par_restored_tree(tree, q):
    entry = _par_tree_files(tree).get(q["path"])
    if not entry:
        return q["introduced"] is None
    mode, oid = entry
    passage = q["passage"]
    if passage == "(git file mode)":
        return mode == q["introduced"]
    if passage == "(submodule commit)":
        return (oid if mode == "160000" else None) == q["introduced"]
    if passage == "(symlink target)":
        return (os.fsdecode(_par_blob(oid)) if mode == "120000" else None) == q[
            "introduced"
        ]
    parts = _par_passages(q["path"], _par_blob(oid)) if mode.startswith("100") else {}
    if "minimum" in q:
        blocks = parts.get(_PAR_TEXT, ())
        return all(blocks.count(b) >= n for b, n in q["minimum"].items()) and all(
            blocks.count(b) <= n for b, n in q["maximum"].items()
        )
    return parts.get(passage) == q["introduced"]


_PAR_INHERITED_DISP_RE = re.compile(
    r"^Reconciled: inherited-disposition-v1 ([0-9a-f]{40}) ([0-9a-f]{16}) (\S+) — (.+)$",
    re.M,
)


# ---- the gate: items, answers, receipt --------------------------------------


def par_lease_generation(q, view):
    state, _ = par_owners([q], view)[q["id"]]
    if state == "mine":
        return view["tasks"][par_repair_identity(q)[0]]["gen"]
    if state == "unclaimed" and not view["shared"] and not par_peers(view):
        return 0
    return None


def par_gate_view(ctx):
    if ctx.claim_view is None:
        ctx.claim_view = par_board_view(None, pending=[])
    return ctx.claim_view


def par_bind_lease(ctx, q, view):
    """Reserve an otherwise unattended shared repair before issuing any answer."""
    state, detail = par_owners([q], view)[q["id"]]
    if state == "unclaimed" and ctx.request and view["shared"] and not par_peers(view):
        try:
            selector = par_repair_identity(q)[0] if q.get("bases") else q["id"]
            notice = par_claim(
                ctx.staged,
                selector,
                f"Assess {' <-> '.join(q['key'][1:])}",
                f"Resolve outstanding {q['kind']} {q['id']}",
                kind=q["kind"],
                automatic=True,
            )
            print(
                f"Automatic {q['kind']} repair {q['id']} for {' <-> '.join(q['key'][1:])}: {notice}. "
                "Finish records local completion; start checks the target after push."
            )
        except ParallelError as exc:
            detail = str(exc)
        view.update(par_board_view(None, pending=[]))
    generation = par_lease_generation(q, view)
    question = {
        k: q[k] for k in ("id", "kind", "key", "origins", "evidence", "bases") if k in q
    }
    tid = par_repair_identity(q)[0]
    ctx.repair_leases[tid] = dict(question=question, generation=generation)
    if generation is not None:
        return None
    owner, current = par_owners([q], view)[q["id"]]
    if owner == "unknown" and view["unknown"]:
        return f"{current}. {PAR_OFFLINE}"
    return (detail if owner == "unclaimed" else current) + (
        f"; see lspec board report or lspec claim {q['id']} --kind {q['kind']} --intent TEXT --done TEXT"
    )


def par_neighbor_defer_problem(it, ctx):
    """None when this session may defer a claim-bearing neighbor dependent,
    else why not. Fail closed: the board/claims must be readable, this
    session must hold a live announced work scope or claimed repair covering
    its current work, and the dependent must lie outside every scope/claim
    this session owns (parallel.html#dl-par-defer)."""
    claim = it.get("claim")
    if not claim:
        return "a plain neighbor has no review obligation to defer"
    view = par_gate_view(ctx)
    if view.get("tasks") is None or view.get("bad") or view.get("unknown"):
        return "the board or claim state is unreadable or unknown; deferred refused"
    live = par_tasks_view(view)
    if any(t.get("bad") for t in live.values()):
        return "a claim cannot be read; deferred refused"
    me = par_session()
    mine = []
    for tid, t in sorted(live.items()):
        if t.get("session") != me or t.get("state") not in PAR_LIVE or t.get("bad"):
            continue
        scope = _par_scope_paths(t.get("covers") or "")
        if scope:
            mine.append((tid, t, scope))
    if not mine:
        return (
            "this session has no live announced work scope or claimed repair; "
            "deferred refused"
        )
    try:
        work = {
            f"{repo_rel(path)}#{eid}"
            for path, eid in (getattr(ctx, "changed", {}) or {})
        }
    except (HistoryUnavailable, OSError, RuntimeError):
        return "this commit's work cannot be addressed; deferred refused"
    if not work or not any(par_overlap(scope, work) for _, _, scope in mine):
        return (
            "no live scope or claim owned by this session covers this commit's "
            "work; deferred refused"
        )
    for tid, t, scope in mine:
        if par_overlap(scope, [claim]):
            kind = t.get("kind") or "repair"
            return (
                f"{claim} is inside this session's own {kind} {tid}; "
                "deferred refused"
            )
    return None


def par_review_claim_items(ctx, items):
    """An owed review this commit records is a repair (C4): with other
    sessions present, recording it needs this session's claim on it. A
    deferred neighbor records no review, so it triggers no claim."""
    named = set(getattr(ctx, "review_named", ()) or ())
    ticks = getattr(ctx, "ticks", {}) or {}
    neighbor_recorded = set()
    for it in items:
        if it["kind"] != "neighbor" or not it.get("claim"):
            continue
        if it.get("status") == "answered":
            answer = it.get("answer") or []
            if answer and answer[0] == "holds":
                neighbor_recorded.add(it["claim"])
            continue
        tick = ticks.get(it["key"])
        if (
            tick
            and tick.get("evidence") == it["evidence"]
            and (tick_given(tick).get("answer") or "").strip() == "holds"
        ):
            neighbor_recorded.add(it["claim"])
    touched = named | neighbor_recorded
    if not touched:
        return []
    cleared = [
        r
        for r in head_obligations(ctx)
        if r["kind"] != "unknown" and dep_name(r) in touched
    ]
    if not cleared:
        return []
    view = par_gate_view(ctx)
    existing = {it["key"] for it in items if it["kind"] == "claim"}
    out = []
    for r in cleared:
        q = par_typed_repair(r)
        if q["id"] in existing:
            continue
        detail = par_bind_lease(ctx, q, view)
        if detail:
            out.append(
                item(
                    "claim",
                    q["id"],
                    f"claim owed review {q['id']} ({dep_name(r)}) before recording it",
                    True,
                    detail=detail,
                )
            )
    return out


def par_items(ctx, items):
    """Append the parallel-work items for the staged candidate (dl-par-gate).
    Returns ITEMS, possibly with assessments attached to existing items."""
    try:
        parents, tree = par_staged_basis()
    except ParallelError as e:
        items.append(
            item(
                "parallel",
                "candidate",
                "the staged candidate cannot be read",
                True,
                detail=str(e),
            )
        )
        return items
    ctx.candidate = (parents, tree)
    selected = getattr(ctx, "assess", None)
    items += par_review_claim_items(ctx, items)
    landing = getattr(ctx, "landing", None)
    if landing:
        return par_landing_items(ctx, items, landing, parents, tree)
    if not par_active(parents):
        if selected:
            items.append(
                item("claim", selected, "selected obligation is not pending", True)
            )
        return items
    try:
        sc = MergeScanner(ctx.staged.main)
        owed, inherited = par_owed(sc, parents, tree)
        drops = par_dispositions(parents, tree)
    except ParallelError as e:
        kind = "incomplete" if isinstance(e, ParallelIncomplete) else "unestablished"
        items.append(
            item(
                "parallel",
                "history",
                "merge obligations cannot be established",
                True,
                detail=f"{kind}: {e}; no receipt until the history is available",
            )
        )
        return items
    binding = dict(parents=parents, tree=tree)
    try:
        previous = par_prior_questions(sc, parents)
    except ParallelError as e:
        items.append(
            item(
                "parallel",
                "history",
                "merge obligations cannot be established",
                True,
                detail=str(e),
            )
        )
        return items
    pending = {q["id"]: q for q in previous}
    view = par_gate_view(ctx) if previous else None
    owners = par_owners(previous, view)
    selected_q = next(
        (q for q in inherited if q["id"] == selected and selected in pending), None
    )
    if selected and not selected_q:
        items.append(
            item(
                "claim",
                selected,
                "selected obligation is not pending on this candidate",
                True,
            )
        )
    selected_drop = (
        selected_q if selected_q and selected_q["kind"] == "disposition" else None
    )
    if selected_q and not selected_drop and all(q["id"] != selected for q in owed):
        owed.append(dict(selected_q, origins=sorted(selected_q["origins"])))
    if selected_drop:
        detail = par_bind_lease(ctx, pending[selected_drop["id"]], view)
        if detail:
            items.append(
                item(
                    "claim",
                    selected_drop["id"],
                    f"claim obligation {selected_drop['id']} before answering it",
                    True,
                    detail=detail,
                )
            )
        d = selected_drop["disposition"]
        it = item(
            "disposition",
            selected_drop["id"],
            f"{d['kind']} at merge {selected_drop['origins'][0][:12]}: "
            f"{d['path']}#{d['passage']}",
            False,
            evidence=_pdigest(
                dict(candidate=dict(parents=parents, tree=tree), question=selected_drop)
            ),
            excerpt="\n".join(
                [
                    f"{d['kind']}: {d['path']}#{d['passage']}",
                    "base:      " + str(d["base"]),
                    "parent:    " + str(d["introduced"]),
                    "merged:    " + str(d["final"]),
                    "present in: " + ", ".join(d["by"]),
                    f"merge {selected_drop['origins'][0]} was made outside the gate",
                ]
            ),
            question="A merge made outside the gate dropped this change and nobody answered for it. If the "
            "loss is unintended, restore it, stage, and rerun reconcile. If it is intended, answer intended "
            "with --ref naming the passage in the candidate whose content justifies it, and a specific reason.",
        )
        it["disposition"], it["inherited_origin"] = (
            selected_drop,
            selected_drop["origins"][0],
        )
        it["disposition_candidate"] = dict(parents=parents, tree=tree)
        items.append(it)
    for q in owed:
        for prior in previous:
            if prior["id"] != q["id"] or not set(prior["origins"]).intersection(
                q["origins"]
            ):
                continue
            detail = par_bind_lease(ctx, prior, view)
            if detail:
                tid = par_repair_identity(prior)[0]
                items.append(
                    item(
                        "claim",
                        tid,
                        f"claim obligation {q['id']} before answering it",
                        True,
                        detail=detail,
                    )
                )
    still_pending = {q["id"] for q in inherited}
    for prior in previous:
        if prior["kind"] == "disposition" and prior["id"] not in still_pending:
            detail = par_bind_lease(ctx, prior, view)
            if detail:
                items.append(
                    item(
                        "claim",
                        prior["id"],
                        f"claim obligation {prior['id']} before restoring it",
                        True,
                        detail=detail,
                    )
                )
    # A matching ordinary edge may travel with its owner's repair only while
    # this candidate preserves exactly the evidence that owner holds.
    required_ids = {q["id"] for q in owed}
    eligible = par_deferred_keys(ctx.staged.main, previous, owners, ctx.request)
    ctx.deferred_edges |= {
        tuple(q["key"])
        for q in inherited
        if q["id"] in pending
        and q["id"] not in required_ids
        and tuple(q["key"]) in eligible
        and pending[q["id"]]["evidence"] == q["evidence"]
    }
    governing = {name.split("#", 1)[0] for q in owed for name in q["excerpts"]}
    governing |= {q["path"] for q in drops}  # a loss is judged too: read its file
    if governing and ctx.request:
        request = ctx.request
        try:
            ctx.request = dict(
                request, picked=sorted(set(request.get("picked", [])) | governing)
            )
            items = [it for it in items if it["kind"] != "read"] + read_items(ctx)
        finally:
            ctx.request = request
    neighbor_scope = {}
    for (path, eid), rels in neighbor_relations(ctx).items():
        neighbor_scope[addr(path, eid)] = {
            ev.split("=", 1)[0] for _, _, ev in rels if "=" in ev
        }
    for q in owed:
        carrier = None
        if q["kind"] == "derived-view":
            carrier = next(
                (
                    it
                    for it in items
                    if it["kind"] == "derived" and it.get("status_addr") == q["key"][1]
                ),
                None,
            )
        else:
            a, b = q["key"][1:]
            for it in items:
                if it["kind"] != "neighbor":
                    continue
                name = it["key"].split(":", 1)[1]
                other = b if name == a else a if name == b else None
                if other and other in neighbor_scope.get(name, set()):
                    carrier = it
                    break
        if carrier is None:
            carrier = item(
                "cross-parent",
                q["id"],
                "assess " + " <-> ".join(q["key"][1:]),
                False,
                question="Does this exact relationship or complete status view hold? Answer holds with a "
                "specific reason only if it does; otherwise repair and restage.",
            )
            items.append(carrier)
        carrier.setdefault("assessments", []).append(q)
    for it in items:
        if not it.get("assessments"):
            continue
        it["assessment_candidate"] = binding
        it["evidence"] = _pdigest(
            dict(
                original=it["evidence"],
                candidate=binding,
                assessments=it["assessments"],
            )
        )
        it[
            "question"
        ] += " This answer also assesses every exact item listed below; each is recorded separately."
        for q in it["assessments"]:
            it["excerpt"] = (
                (it.get("excerpt") or "")
                + f"\nexact assessment {q['id']} [{q['evidence']}]\n"
                + "\n".join(f"{n}: {t}" for n, t in q["excerpts"].items())
            )
            if q["origins"]:
                it["excerpt"] += "\nobligation origins: " + ", ".join(q["origins"])
    shown = lambda v: "(absent)" if v is None else v
    for q in drops:
        origin = _par_origin_label(q)
        it = item(
            "disposition",
            q["id"],
            f"{q['kind']} change to {q['path']}#{q['passage']}",
            False,
            evidence=_pdigest(dict(candidate=binding, question=q)),
            excerpt="\n".join(
                [
                    f"{q['kind']}: {q['path']}#{q['passage']}",
                    "base:      " + shown(q["base"]),
                    "parent:    " + shown(q["introduced"]),
                    "candidate: " + shown(q["final"]),
                    (
                        "absent from: "
                        if q["kind"].startswith("deletion")
                        else "present in: "
                    )
                    + ", ".join(q["by"]),
                ]
                + (
                    [
                        (
                            "deleted by: "
                            if q["kind"].startswith("deletion")
                            else "introduced by: "
                        )
                        + origin
                    ]
                    if origin
                    else []
                )
                + [
                    "merge base: " + q["base_commit"],
                    "ordered parents: " + ", ".join(parents),
                    "candidate tree: " + tree,
                ]
            ),
            question="A parent made this change since the merge base and the staged candidate does not keep it. "
            "If the loss is unintended, restore the change, stage, and rerun reconcile. If it is intended, answer "
            "intended with --ref naming the passage in the candidate whose content justifies it, and a specific reason.",
        )
        it["disposition"], it["disposition_candidate"] = q, binding
        items.append(it)
    return items


def par_validate(it, given, ctx, reasons, core):
    """Validate a parallel-work answer, or wrap CORE's validation of an item
    that carries assessments."""
    if it["kind"] == "disposition":
        answer, ref, reason = answer_shape(it, given, reasons)
        binding, q = it["disposition_candidate"], it["disposition"]
        parents, tree = par_staged_basis()
        if parents != binding["parents"] or tree != binding["tree"]:
            raise ValueError("the merge candidate changed; rerun reconcile")
        if _pgit("diff", "--quiet", check=False).returncode:
            raise ValueError(
                "tracked unstaged changes remain; stage or discard them before a disposition"
            )
        if it.get("inherited_origin"):
            bad = par_ref_problem(tree, ref)
            if bad:
                raise ValueError(bad)
            it["assessment_trailers"] = [
                f"Reconciled: inherited-disposition-v1 {it['inherited_origin']} {q['id']} {ref} — "
                + " ".join(reason.split())
            ]
            return [answer, ref, reason], None
        if it.get("landing_candidate"):
            virtual = it["landing_candidate"]
            now = next(
                (
                    x
                    for x in par_dispositions(virtual["parents"], virtual["tree"])
                    if x["id"] == q["id"]
                ),
                None,
            )
            if now is None or now["digest"] != q["digest"]:
                raise ValueError(
                    "this disposition no longer matches the landing; rerun reconcile"
                )
            bad = par_ref_problem(tree, ref)
            if bad:
                raise ValueError(bad)
            it["assessment_trailers"] = [
                par_landing_disposition_line(it["landing_at"], q, ref, reason)
            ]
            return [answer, ref, reason], None
        now = next(
            (x for x in par_dispositions(parents, tree) if x["id"] == q["id"]), None
        )
        if now is None or now["digest"] != q["digest"]:
            raise ValueError(
                "this disposition no longer matches the candidate; rerun reconcile"
            )
        bad = par_ref_problem(tree, ref)
        if bad:
            raise ValueError(bad)
        it["assessment_trailers"] = [
            par_disposition_line(q, parents, tree, ref, reason)
        ]
        return [answer, ref, reason], None
    if it["kind"] == "cross-parent":
        answer, _, reason = answer_shape(it, given, reasons)
        value = [answer, reason]
        primary = (
            f"Reconciled: reviewed {it['landing_review']}"
            if it.get("landing_review")
            else None
        )
    else:
        value, primary = core(it, given, ctx, reasons)
    if it.get("assessments"):
        binding = it["assessment_candidate"]
        parents, tree = par_staged_basis()
        if parents != binding["parents"] or tree != binding["tree"]:
            raise ValueError("the assessment candidate changed; rerun reconcile")
        if _pgit("diff", "--quiet", check=False).returncode:
            raise ValueError(
                "tracked unstaged changes remain; stage or discard them before assessment"
            )
        detail = it["kind"] + " " + " ".join(value)
        it["assessment_trailers"] = [
            par_assessment_line(q, parents, tree, detail) for q in it["assessments"]
        ]
    return value, primary


def par_receipt_trailers(items, ctx=None):
    """The binding trailer, a landing record's declarations, and the answered
    items' records, for the receipt."""
    try:
        parents, tree = par_staged_basis()
    except ParallelError as exc:
        remove_state("receipt.json")
        raise RuntimeError(f"cannot confirm the candidate: {exc}") from exc
    if getattr(ctx, "candidate", (parents, tree)) != (parents, tree):
        remove_state("receipt.json")
        raise RuntimeError("the candidate changed during reconcile; rerun reconcile")
    out = [f"Reconciled: candidate {','.join(parents) or '-'} {tree}"]
    out += list(getattr(ctx, "landing_trailers", None) or [])
    for it in items:
        if it["status"] == "answered":
            out.extend(it.get("assessment_trailers", []))
    return out


# ---- landing: verify a commit from the commit alone ------------------------

_PAR_CANDIDATE_RE = re.compile(
    r"^Reconciled: candidate (-|[0-9a-f]{40}(?:,[0-9a-f]{40})?) ([0-9a-f]{40})$", re.M
)
_PAR_ASSESSMENT_RE = re.compile(
    r"^Reconciled: assessment-v1 (-|[0-9a-f]{40}(?:,[0-9a-f]{40})*) "
    r"([0-9a-f]{40}) ([0-9a-f]{64}) "
    r"(-|(?:self|[0-9a-f]{40})(?:,(?:self|[0-9a-f]{40}))*) — .+$",
    re.M,
)
_PAR_DISPOSITION_RE = re.compile(
    "^Reconciled: disposition-v1 ([0-9a-f]{16}) ([0-9a-f,]+) ([0-9a-f]{40}) ([0-9a-f]{64}) (\\S+) — (.+)$",
    re.M,
)


def par_verify_commit(main, sha):
    """Problems with commit SHA as a landing (dl-par-land): its receipt names its
    own parents and tree, and every assessment and disposition it owed is
    recorded for exactly that commit. [] when it passes."""
    raw = _pgit("cat-file", "commit", sha)
    head, _, body = raw.partition("\n\n")
    parents = [l.split()[1] for l in head.splitlines() if l.startswith("parent ")]
    tree = next(l.split()[1] for l in head.splitlines() if l.startswith("tree "))
    out = []
    checks = re.findall(
        r"^Reconciled: checklist ([0-9a-f]{10}) \((\d+) answered\)$", body, re.M
    )
    if not checks:
        if (
            len(parents) == 2
            and par_gated(parents[1])
            and tree == _par_tree(parents[1])
            and not _pgit(
                "merge-base", "--is-ancestor", parents[0], parents[1], check=False
            ).returncode
        ):
            # A host wrapper may preserve an already integrated, checked submission verbatim.
            return par_verify_commit(main, parents[1])
        out.append(
            "no reconcile receipt (no Reconciled: checklist trailer): the commit did not pass the gate"
        )
        return out
    records = re.findall(r"^Reconciled: answers-v1 (.*)$", body, re.M)
    try:
        answers = json.loads(records[0]) if len(records) == 1 else None
    except ValueError:
        answers = None
    if (
        not isinstance(answers, list)
        or not all(isinstance(a, str) for a in answers)
        or checks != [(digest(*sorted(answers))[:10], str(len(answers)))]
    ):
        return ["checklist digest or count does not match the recorded answers"]
    m = _PAR_CANDIDATE_RE.findall(body)
    if len(m) != 1:
        out.append(
            "the receipt does not name its candidate (Reconciled: candidate PARENTS TREE)"
        )
        return out
    bound, bound_tree = m[0]
    if (bound.split(",") if bound != "-" else []) != parents or bound_tree != tree:
        out.append(
            "the receipt was issued for other parents or another tree than this commit's"
        )
        return out
    collection = Collection(main, basis=sha)
    if collection.main not in collection.specs:
        return [f"configured main is missing: {main}"]
    out.extend(check_structure(collection))
    archive = _pgit("ls-tree", tree, "--", PAR_ARCHIVE)
    if archive and (
        not parents or archive != _pgit("ls-tree", parents[0], "--", PAR_ARCHIVE)
    ):
        for record, _ in par_archived_records(tree, parents):
            out.extend(
                f"archived review {record[:12]}: {issue}"
                for issue in par_verify_commit(main, record)
            )
    landing = _PAR_LANDING_RE.findall(body)
    if landing:
        return out + par_verify_landing(main, sha, parents, tree, body, landing)
    if not par_active(parents):
        if re.search(
            r"^Reconciled: (assessment|disposition|inherited-disposition|landing-[a-z]+)-v1 ",
            body,
            re.M,
        ):
            out.append("merge record without a merge in this history")
        return out
    sc = MergeScanner(main)
    if parents:
        drops_owed = {
            q["id"]: q
            for q in par_prior_questions(sc, parents)
            if q["kind"] == "disposition"
        }
        for origin, qid, ref, reason in _PAR_INHERITED_DISP_RE.findall(body):
            q = drops_owed.get(qid)
            if not q or q["origins"] != [origin]:
                out.append(
                    f"inherited disposition {qid}: no such disposition is pending before this commit"
                )
            elif par_ref_problem(tree, ref):
                out.append(f"inherited disposition {qid}: {par_ref_problem(tree, ref)}")
    owed, inherited = par_owed(sc, parents, tree)
    lines = re.findall(r"^Reconciled: assessment-v1 .*$", body, re.M)
    # Optional no-edit assessments must match a pending question at this tree.
    allowed = {q["id"]: q for q in inherited}
    allowed.update({q["id"]: q for q in owed})
    expected = {
        par_assessment_line(q, parents, tree, ""): q["id"] for q in allowed.values()
    }
    recorded = set()
    for line in lines:
        prefix, sep, reason = line.partition(" — ")
        qid = expected.get(prefix + sep)
        if not qid or not reason.strip() or qid in recorded:
            out.append("unexpected, duplicate or empty merge assessment")
        recorded.add(qid)
    for q in owed:
        if q["id"] not in recorded:
            out.append(f"assessment {q['id']} owed and not recorded for this commit")
    recs = {}
    for qid, par, t, dig, ref, reason in _PAR_DISPOSITION_RE.findall(body):
        recs.setdefault(qid, []).append((par.split(","), t, dig, ref, reason))
    drops = par_dispositions(parents, tree)
    for q in drops:
        rs = recs.pop(q["id"], [])
        if len(rs) != 1:
            out.append(
                f"disposition {q['id']} ({q['kind']} {q['path']}#{q['passage']}): "
                + (
                    "no record"
                    if not rs
                    else f"{len(rs)} records; exactly one is allowed"
                )
            )
            continue
        par, t, dig, ref, reason = rs[0]
        if par != parents or t != tree or dig != q["digest"]:
            out.append(
                f"disposition {q['id']}: its record is bound to other parents, tree or evidence"
            )
        elif par_ref_problem(tree, ref):
            out.append(f"disposition {q['id']}: {par_ref_problem(tree, ref)}")
    for qid in recs:
        out.append(f"disposition record {qid} answers no question this commit owes")
    return out


def par_verify_landing(main, sha, parents, tree, body, landing):
    """A landing record (dl-par-landing): one per commit, on one parent, empty,
    every declared obligation assessed here, every landing disposition the
    combination owes answered once when the submission's objects are here."""
    out = []
    if len(landing) != 1:
        return ["more than one landing record in one commit"]
    S, C, P, method = landing[0]
    if len(parents) == 1:
        _prefetch_par_trees([parents[0], P, C, S])
    if len(parents) != 1 or tree != _par_tree(parents[0]):
        out.append("a landing record is an empty commit on one parent")
    if C == sha or _pgit("merge-base", "--is-ancestor", C, sha, check=False).returncode:
        out.append(
            f"landing record names {C[:12]}, which is not in this commit's history"
        )
        return out
    details = re.findall(r"^Reconciled: landing-source-v1 (.+)$", body, re.M)
    if details:
        _prefetch_par_trees([P, C, S])
        try:
            info = json.loads(details[0])
            if (
                len(details) != 1
                or not isinstance(info, dict)
                or not info.get("evidence")
                or not info.get("target")
                or info.get("before_tree") != _par_tree(P)
                or info.get("landed_tree") != _par_tree(C)
                or not re.fullmatch(r"[0-9a-f]{40}", info.get("submission_tree", ""))
            ):
                return [
                    "landing source does not bind the attestation to the reported trees"
                ]
            par_rewrite_range(P, C, parents[0], method)
            if require_commit(S) and info["submission_tree"] != _par_tree(S):
                return ["submission tree differs from the recorded landing source"]
        except (ParallelError, ValueError, TypeError, IndexError) as exc:
            return [f"invalid landing source: {exc}"]
    sc = MergeScanner(main)
    res = sc.scan(sha)
    out += [
        f"landing record: {r['reason']}"
        for r in res["rejected_reviews"]
        if r["commit"] == sha
    ]
    left = [q for q in res["additional_questions"] if C in q["origins"]]
    out += [
        f"landing record leaves {q['id']} ({' <-> '.join(q['key'][1:])}) unassessed"
        for q in left
    ]
    present = _objects_exist([S + "^{commit}", P + "^{commit}"])
    if not present[S + "^{commit}"]:
        return out  # the submission is not here: its dispositions stand as the reviewer's attestations
    declared = {
        (tuple(json.loads(key)), digest)
        for origin, digest, key in re.findall(
            r"^Reconciled: landing-event-v1 ([0-9a-f]{40}) ([0-9a-f]{64}) (\[.*\])$",
            body,
            re.M,
        )
        if origin == C
    }
    for event in sc.new_at_merge(C, [P, S]):
        if (event["key"], event["created_evidence"]) not in declared:
            out.append(
                "landing record omits a combined relationship: "
                + " <-> ".join(event["key"][1:])
            )
    want = {
        q["id"]: q
        for q in par_dispositions([P, S], _par_tree(C))
        if not _par_restored_tree(tree, q)
    }
    recs = re.findall(
        r"^Reconciled: landing-disposition-v1 ([0-9a-f]{40}) ([0-9a-f]{16}) ([0-9a-f]{64}) (\S+) — .+$",
        body,
        re.M,
    )
    seen = {}
    for at, qid, dig, ref in recs:
        seen[qid] = seen.get(qid, 0) + 1
        q = want.get(qid)
        if at != C or not q or q["digest"] != dig:
            out.append(
                f"landing disposition {qid} answers no change this landing dropped"
            )
        elif par_ref_problem(tree, ref):
            out.append(f"landing disposition {qid}: {par_ref_problem(tree, ref)}")
    for qid, q in want.items():
        if seen.get(qid) != 1:
            out.append(
                f"landing disposition {qid} ({q['kind']} {q['path']}#{q['passage']}): "
                + (
                    "no record"
                    if not seen.get(qid)
                    else f"{seen[qid]} records; exactly one is allowed"
                )
            )
    return out


def cmd_verify_integration(args):
    """Validate the exact combination a host or maintainer proposes to land."""
    main = args.main or default_main() or "live-spec.html"
    try:
        if par_is_shallow() == "true":
            raise ParallelError("integration verification requires a complete history")
        before = par_fetch_target(args.target)
        exprs = [ref + "^{commit}" for ref in (args.submission, args.candidate)]
        resolved = _must_resolve_objects(exprs)
        if resolved is None:
            resolved = [
                _pgit("rev-parse", "--verify", "--end-of-options", expr)
                for expr in exprs
            ]
        sha, candidate = resolved
        if before == candidate:
            raise ParallelError("the target already points to this candidate")
        if _pgit("merge-base", "--is-ancestor", before, sha, check=False).returncode:
            # A maintainer-created divergent merge may carry its own exact review.
            if _pgit("show", "-s", "--format=%P", candidate).split() != [
                before,
                sha,
            ] or not par_gated(candidate):
                raise ParallelError(
                    "the target has advanced; reconcile the actual merge or integrate the target and resubmit"
                )
        tree = _par_tree(candidate)
        if par_gated(candidate) and _pgit(
            "show", "-s", "--format=%P", candidate
        ).split() == [before, sha]:
            checked = candidate
        else:
            checked = sha
            if tree != _par_tree(sha):
                raise ParallelError(
                    "the candidate differs from the reviewed submission; reconcile its actual content"
                )
            if candidate != sha:
                # The host must build the candidate on the observed target.
                first = _pgit("rev-list", "--first-parent", candidate).split()
                if before not in first:
                    raise ParallelError(
                        "the previous target is outside the candidate's first-parent history"
                    )
                parents = _pgit("show", "-s", "--format=%P", candidate).split()
                if len(parents) > 1 and parents != [before, sha]:
                    raise ParallelError(
                        "candidate merge names different target or submission parents"
                    )
        for rev in _pgit("rev-list", "--reverse", checked, "^" + before).split():
            problems = par_verify_commit(main, rev)
            if problems:
                raise ParallelError(f"{rev[:12]}: " + "; ".join(problems))
        print(
            f"PASS submission {sha} target {before} candidate {candidate} tree {tree}"
        )
        print(
            "Land this exact candidate only while the target still points to the printed revision."
        )
        return 0
    except ParallelError as exc:
        print(f"integration refused: {exc}")
        return 1


def cmd_verify(args):
    """lspec verify REV [--since BASE]: check every commit in BASE..REV (all of
    REV's history without --since) as a landing, from the commits alone."""
    main = args.main or default_main() or "live-spec.html"
    if par_is_shallow() == "true":
        print("INCOMPLETE: verification requires a complete history")
        return 3
    rng = [args.rev] if not args.since else [args.rev, "--not", args.since]
    try:
        shas = _pgit("rev-list", "--reverse", "--topo-order", *rng).split()
        failed = 0
        for sha in shas:
            try:
                bad = par_verify_commit(main, sha)
            except ParallelIncomplete as e:
                print(f"INCOMPLETE {sha[:12]}: {e}")
                return 3
            subject = _pgit("log", "-1", "--format=%s", sha)
            if bad:
                failed += 1
                print(f"FAIL {sha[:12]} {subject}")
                for b in bad:
                    print(f"  {b}")
            else:
                print(f"ok   {sha[:12]} {subject}")
    except ParallelError as e:
        print(f"lspec verify: cannot establish: {e}", file=sys.stderr)
        return 2
    print(
        ("PASS" if not failed else "FAIL")
        + f" — {len(shas)} commit(s), {failed} refused"
    )
    return 1 if failed else 0


def par_pre_receive(stdin):
    """The server-side landing check (dl-par-land): for each update to a
    protected ref, check the new commits in a temporary checkout with this
    checker; refuse deletions and non-fast-forward updates. Claim refs pass."""
    zero = "0" * 40
    protect = config_get("lspec.protect").split() or ["refs/heads/main"]
    main = config_get("lspec.main") or "live-spec.html"
    rc = 0
    for line in stdin.splitlines():
        if not line.strip():
            continue
        old, new, ref = line.split()
        if ref.startswith(PAR_CLAIMS + "/") or ref not in protect:
            continue
        if new == zero:
            print(f"lspec landing: {ref}: deleting a protected branch is refused")
            rc = 1
            continue
        if (
            old != zero
            and _pgit("merge-base", "--is-ancestor", old, new, check=False).returncode
        ):
            print(f"lspec landing: {ref}: not a fast-forward of {old[:12]}; refused")
            rc = 1
            continue
        tmp = tempfile.mkdtemp(prefix="lspec-landing-")
        try:
            gd = os.path.abspath(_pgit("rev-parse", "--git-dir"))
            alts = [os.path.join(gd, "objects")]
            for k in ("GIT_QUARANTINE_PATH", "GIT_OBJECT_DIRECTORY"):
                if os.environ.get(k):
                    alts.append(os.environ[k])
            alts += [
                p
                for p in os.environ.get("GIT_ALTERNATE_OBJECT_DIRECTORIES", "").split(
                    os.pathsep
                )
                if p
            ]
            env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
            subprocess.run(["git", "init", "-q", tmp], env=env, check=True)
            with open(
                os.path.join(tmp, ".git", "objects", "info", "alternates"), "w"
            ) as f:
                f.write("\n".join(dict.fromkeys(alts)) + "\n")
            subprocess.run(
                ["git", "-C", tmp, "update-ref", "refs/heads/landing", new],
                env=env,
                check=True,
            )
            if old != zero:
                subprocess.run(
                    ["git", "-C", tmp, "update-ref", "refs/heads/before", old],
                    env=env,
                    check=True,
                )
            # Keep the working directory empty. Read incoming trees as data only.
            subprocess.run(
                ["git", "-C", tmp, "symbolic-ref", "HEAD", "refs/heads/landing"],
                env=env,
                check=True,
            )
            argv = [
                sys.executable,
                "-I",
                os.path.abspath(__file__),
                "--main",
                main,
                "verify",
                "landing",
            ]
            if old != zero:
                argv += ["--since", "before"]
            r = subprocess.run(argv, cwd=tmp, env=env, capture_output=True, text=True)
            for l in (r.stdout + r.stderr).splitlines():
                print(f"lspec landing: {l}")
            if r.returncode:
                print(
                    f"lspec landing: {ref} {old[:12]}..{new[:12]} refused: an update to {ref} must be checked "
                    "commits whose receipts name their own parents and tree"
                )
                rc = 1
        except subprocess.CalledProcessError as e:
            print(f"lspec landing: {ref}: cannot check the update ({e}); refused")
            rc = 1
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    return rc


def cmd_claim(args):
    col = load(args)
    try:
        print(
            "claim: "
            + par_claim(
                col,
                args.obligation,
                args.intent,
                args.done,
                args.takeover,
                args.gen,
                args.kind,
            )
        )
        return 0
    except ParallelError as e:
        print(f"claim: {e}")
        return 1


def cmd_announce(args):
    load(args)
    try:
        for line in par_announce(
            None, args.intent, args.scope, args.done, args.target or ""
        ):
            print(line)
        return 0
    except ParallelError as e:
        print(f"announce: {e}")
        return 1


def _par_own_task(name):
    tid = name[5:] if name.startswith("task-") else name
    tasks, _ = par_load_valid()
    r = tasks.get(tid)
    if not r:
        raise ParallelError(f"no task-{tid} on this repository's board")
    if r["owner"] != par_session():
        raise ParallelError(
            f"task-{tid} is owned by session {r['owner']}; you are {par_session()}. Not changed."
        )
    return tid, r


def cmd_submit(args):
    """lspec submit TASK: finish the task at HEAD if it is still active, push
    the branch for integration and record the submission (I3, I5). Opening
    the pull request stays with the project's own tools."""
    col = load(args)
    try:
        if working_changes(repo_root()):
            raise ParallelError(
                "submit needs a clean working tree: reconcile and commit first. Not submitted."
            )
        tid, r = _par_own_task(args.task)
        head = _pgit("rev-parse", "HEAD")
        par_require_repair_clear(col.main, tid, r, head)
        problems = par_verify_commit(col.main, head)
        if problems:
            raise ParallelError(
                "the submission needs a reconciled commit: " + "; ".join(problems)
            )
        if r["state"] == "active":
            print(
                "submit: "
                + par_change_state(
                    tid, "finished", r["gen"], commit=head, main=col.main
                )
            )
            r = par_load_valid()[0][tid]
        if r["state"] not in ("finished", "submitted"):
            raise ParallelError(
                f"task-{tid} is {r['state']}; only finished work is submitted"
            )
        target = args.target or par_land_target(par_claim_remote(), r)
        remote = args.remote or par_push_remote()
        if not remote or remote not in _par_remotes():
            raise ParallelError(
                "select a configured publication remote with submit --remote NAME"
            )
        branch = args.branch or _par_branch()
        if target == f"{remote}/{branch}" or (
            "/" in target
            and target.split("/", 1)[1] == branch
            and par_remote_id(remote) == par_remote_id(target.split("/", 1)[0])
        ):
            raise ParallelError(
                "the submission branch is the integration target; choose a proposal branch"
            )
        pushed = f"{remote}/{branch}"
        if args.no_push:
            if par_fetch_target(pushed) != head:
                raise ParallelError(
                    f"{pushed} does not point at the submitted revision; not submitted"
                )
        else:
            out = _pgit("push", "-q", remote, f"HEAD:refs/heads/{branch}", check=False)
            _invalidate_par_refs()
            if out.returncode:
                raise ParallelError(
                    f"push to {remote}/{branch} refused: {(out.stderr or out.stdout).strip()}. Not submitted."
                )
        integrated = ""
        try:
            tip = par_fetch_target(target)
            held = not _pgit(
                "merge-base", "--is-ancestor", tip, head, check=False
            ).returncode
            integrated = tip if held else ""
            if held is False:
                print(
                    f"submit: note — {target} ({tip[:12]}) holds content this submission has not integrated. "
                    f"Merge {target} in through the gate and submit again before it lands."
                )
        except ParallelError as e:
            print(f"submit: note — {e}")
        print(
            "submit: "
            + par_change_state(
                tid,
                "submitted",
                r["gen"],
                commit=head,
                evidence=args.evidence or "",
                submission=dict(
                    pushed=pushed,
                    target=target,
                    integrated=integrated,
                    target_repo=par_remote_id(target.partition("/")[0]),
                    source_repo=par_remote_id(remote),
                ),
                main=col.main,
            )
        )
        if pushed:
            print(
                f"  Open or update the pull request from {pushed} into {target} with the project's own tools. "
                f"Once it lands, by any merge method: {cmd(command(col, 'land', f'task-{tid}'))}"
            )
        return 0
    except ParallelError as e:
        print(f"submit: {e}")
        return 1


def par_prepare_record(col, args):
    """Prepare a maintainer-attested mapping from the PR's actual merge result."""
    if not read_state("request.json"):
        raise ParallelError(
            "run lspec start in the record checkout before preparing a review"
        )
    if not all((args.at, args.before, args.method, (args.evidence or "").strip())):
        raise ParallelError(
            "--record requires --at LANDED --before PREVIOUS_TARGET --method squash|rebase "
            "--evidence PR_OR_MAINTAINER_RECORD; use the project's integration record"
        )
    if working_changes(repo_root()):
        raise ParallelError("a landing record needs a clean working tree")
    tid = args.task.removeprefix("task-")
    view = par_board_view(col, pending=[])
    if view["bad"]:
        raise ParallelError("board cannot be read: " + "; ".join(view["bad"]))
    task = par_tasks_view(view).get(tid, {})
    sub = task.get("submission") or {}
    source = sub.get("commit")
    if not source:
        proof = re.match(r"submitted at ([0-9a-f]+)", task.get("proof", ""))
        source = proof[1] if proof else None
    if task and (task.get("bad") or task.get("state") != "submitted" or not source):
        raise ParallelError("this task has no readable submission")
    if not source and not (args.submission and args.target):
        raise ParallelError(
            "supply --submission and --target from the PR when the board row is unavailable"
        )
    if source and not require_commit(source) and sub.get("pushed"):
        branch = par_local_target(sub["pushed"], sub.get("source_repo"))
        par_fetch_target(branch)
    sha = _pgit(
        "rev-parse",
        "--verify",
        "--end-of-options",
        (source or args.submission) + "^{commit}",
    )
    if (
        args.submission
        and _pgit(
            "rev-parse", "--verify", "--end-of-options", args.submission + "^{commit}"
        )
        != sha
    ):
        raise ParallelError("the named revision differs from the recorded submission")
    expected = par_local_target(
        task.get("target") or sub.get("target") or "", sub.get("target_repo")
    )
    if args.target and expected and args.target != expected:
        raise ParallelError(f"the recorded submission targets {expected}")
    target = expected or args.target
    if not target:
        raise ParallelError("supply --target from the PR")
    tip = par_fetch_target(target)
    exprs = [args.at + "^{commit}", args.before + "^{commit}"]
    resolved = _must_resolve_objects(exprs)
    if resolved is None:
        resolved = [
            _pgit("rev-parse", "--verify", "--end-of-options", expr) for expr in exprs
        ]
    at, pre = resolved
    par_rewrite_range(pre, at, tip, args.method)
    if not _pgit("merge-base", "--is-ancestor", sha, pre, check=False).returncode:
        raise ParallelError(
            "the submitted revision was already in the target before this landing"
        )
    if _pgit("merge-base", "--is-ancestor", at, "HEAD", check=False).returncode:
        raise ParallelError(
            f"prepare the record on a checkout containing {target}'s landing {at[:12]}"
        )
    bases = _pgit("merge-base", "--all", sha, pre).split()
    if len(bases) != 1:
        raise ParallelError("the submission and previous target need one merge base")
    if par_detect_landing(sha, tip).get("landed"):
        raise ParallelError("the target already records this submission")
    state = read_state("reconcile.json") or {}
    state.update(
        subject=f"review: landing task-{tid}",
        landing=dict(
            task=tid,
            sha=sha,
            at=at,
            pre=pre,
            base=bases[0],
            method=args.method,
            evidence=args.evidence.strip(),
            target=target,
            head=head_sha(),
        ),
    )
    write_state("reconcile.json", state)
    print(
        f"land: prepared {args.method} record for submission {sha}, previous target {pre}, landed {at}."
    )
    print(
        "  Reconcile the combination and git commit --allow-empty --no-edit. For a PR that squashes or "
        f"rebases the record, run lspec land task-{tid} --archive HEAD on that branch, commit the staged file "
        "through the gate, and submit the record PR."
    )
    return 0


def cmd_land(args):
    """lspec land TASK: record that the task's work is in the target, by any
    merge method; with --record, prepare the landing record a squash or a
    rebase owes (dl-par-landing)."""
    col = load(args)
    try:
        if args.archive:
            return par_archive_record(
                col, args.archive, args.task.removeprefix("task-"), args.target
            )
        if args.record:
            return par_prepare_record(col, args)
        if any((args.at, args.before, args.method, args.evidence, args.submission)):
            raise ParallelError("landing evidence options require --record")
        tid = args.task.removeprefix("task-")
        local = par_load_valid()[0].get(tid)
        if not local or local["owner"] != par_session():
            print("land: " + par_observe_submission(col, tid, args.target))
            return 0
        if local["state"] == "landed":
            print("land: " + local["proof"])
            return 0
        r = local
        m = re.match(r"(?:finished|submitted) at ([0-9a-f]+)", r["proof"])
        if r["state"] not in ("finished", "submitted") or not m:
            raise ParallelError(
                f"task-{tid} is {r['state']}; only finished or submitted work lands"
            )
        target = args.target or par_land_target(par_claim_remote(), r)
        print(
            "land: "
            + par_change_state(
                tid, "landed", r["gen"], commit=m.group(1), target=target, main=col.main
            )
        )
        return 0
    except ParallelError as e:
        print(f"land: {e}")
        return 1


def cmd_board(args):
    col = load(args)
    try:
        if args.action in (None, "report"):
            par_report(col, rules=True)
            return 0
        if args.action == "rules":
            for i, (rid, text) in enumerate(PAR_RULES, 1):
                print(f"{i}. {text}")
            return 0
        if args.action == "check":
            try:
                bad = par_problems(*par_load())
            except ParallelError as e:
                bad = [str(e)]
            print(
                "BOARD CHECK: " + ("PASS" if not bad else "FAIL\n  " + "\n  ".join(bad))
            )
            return 1 if bad else 0
        if args.action == "wait":
            return par_wait(col, args.timeout, args.interval)
        if args.action == "state":
            if not args.task or not args.state or args.gen is None:
                print(
                    "board state: TASK STATE --gen N [--commit SHA] [--target REF] [--evidence TEXT]"
                )
                return 2
            print(
                "board: "
                + par_change_state(
                    args.task,
                    args.state,
                    args.gen,
                    args.commit,
                    args.target,
                    args.evidence,
                    main=col.main,
                )
            )
            return 0
    except ParallelError as e:
        print(f"board: {e}")
        return 1
    return 2


def main(argv):
    configure_output_encoding()
    configure_native_git()
    # Each CLI invocation is its own logical process; tests and embedders may
    # call main() repeatedly in one interpreter after editing the checkout.
    forget_status()
    if _trace_enabled():
        _trace_install()  # opt-in; never installed on an ordinary run
    raw = argparse.RawDescriptionHelpFormatter
    ap = argparse.ArgumentParser(
        prog="lspec",
        formatter_class=raw,
        epilog=HELP["lspec"],
        description=(__doc__ or "lspec — Living Specification maintenance").split("\n")[
            0
        ],
    )
    ap.add_argument(
        "--main",
        help="main spec (default live-spec.html); accepted before or after the subcommand",
    )
    ap.add_argument(
        "--color",
        choices=("auto", "always", "never"),
        default="auto",
        help="color the report: auto colors a terminal only (default); before the verb",
    )
    sub = ap.add_subparsers(dest="verb")

    # --main on each subparser too (default=SUPPRESS so an absent one never
    # clobbers the global value); positional MAIN still wins over both.
    def add_main(sp):
        sp.add_argument(
            "--main",
            default=argparse.SUPPRESS,
            help="main spec (same as the global --main)",
        )

    s = sub.add_parser(
        "start",
        help="open or report the request; list what to read",
        formatter_class=raw,
        epilog=HELP["start"] % (WORDS_MARK, RESUME_MAX_LINES),
    )
    s.add_argument("main_pos", nargs="?", metavar="MAIN")
    add_main(s)
    s.add_argument(
        "--resume",
        metavar="COMMIT",
        help="follow-up in the same conversation: the handoff commit finish printed",
    )
    mode = s.add_mutually_exclusive_group()
    mode.add_argument(
        "--solo",
        action="store_true",
        default=None,
        help="declare you are the only writer across all clones for this request; use the local board offline",
    )
    mode.add_argument(
        "--shared",
        dest="solo",
        action="store_false",
        default=None,
        help="resume remote coordination for this request",
    )
    s.add_argument(
        "--adopt",
        action="store_true",
        help="continue a request another session left open, as this session",
    )
    s.add_argument(
        "--reason", metavar="TEXT", help="with --adopt: why, quoted (the user's say-so)"
    )
    g = sub.add_parser(
        "reconcile",
        help="the commit gate: checklist, answers, receipt",
        formatter_class=raw,
        epilog=HELP["reconcile"] % SUBJECT_MAX,
    )
    g.add_argument("main_pos", nargs="?", metavar="MAIN")
    add_main(g)
    g.add_argument("--subject", help="the commit subject: one typed transition line")
    g.add_argument(
        "--assess",
        metavar="ID",
        help="include a claimed, pending merge assessment even when its evidence is unchanged",
    )
    g.add_argument("--body", help="commit body (review and seed assessments)")
    g.add_argument(
        "--next", action="store_true", help="show one open judgment item and its token"
    )
    g.add_argument(
        "--tick",
        metavar="TOKEN",
        help="answer the item whose token this is, then show the next open one",
    )
    g.add_argument("--answer", help="the answer (see --next for the legal answers)")
    g.add_argument(
        "--ref", metavar="ID", help="the row or watch entry the answer names"
    )
    g.add_argument("--reason", metavar="TEXT", help="the reason, quoted")
    f = sub.add_parser(
        "finish",
        help="hand off: clean tree, request summary, close the request",
        formatter_class=raw,
        epilog=HELP["finish"],
    )
    f.add_argument("main_pos", nargs="?", metavar="MAIN")
    f.add_argument(
        "--blocked",
        metavar="REASON",
        help="end with a blocked handoff naming what waits",
    )
    add_main(f)
    c = sub.add_parser(
        "check",
        help="validator: structure, neighborhoods, --clean",
        formatter_class=raw,
        epilog=HELP["check"],
    )
    c.add_argument("main_pos", nargs="?", metavar="MAIN")
    add_main(c)
    c.add_argument("--diff", metavar="BASE")
    c.add_argument("--neighborhood", metavar="TARGET")
    c.add_argument(
        "--template",
        action="store_true",
        help="validate a template: skip the unresolved-marker gate "
        "(instance readiness is the default)",
    )
    c.add_argument(
        "--staged",
        action="store_true",
        help="evaluate the candidate commit (the index), not the working tree",
    )
    c.add_argument(
        "--clean",
        action="store_true",
        help="list staged/unstaged/untracked files repo-wide; nonzero while any remain",
    )
    c.add_argument("--finish-receipt", action="store_true", help=argparse.SUPPRESS)
    c.add_argument("--commit-msg", dest="commit_msg", help=argparse.SUPPRESS)
    h = sub.add_parser(
        "hook",
        help="run by the installed git hooks",
        formatter_class=raw,
        epilog=HELP["hook"],
    )
    h.add_argument(
        "which",
        choices=["pre-commit", "prepare-commit-msg", "commit-msg", "pre-receive"],
    )
    h.add_argument("msg", nargs="?")
    h.add_argument("source", nargs="*")
    an = sub.add_parser(
        "announce",
        help="announce ordinary work before editing: advisory, visible to other sessions",
    )
    an.add_argument("--intent", required=True)
    an.add_argument(
        "--scope", required=True, action="append", metavar="PATH[#ID][,...]"
    )
    an.add_argument(
        "--done",
        required=True,
        metavar="TEXT",
        help="the condition that makes the work finished",
    )
    an.add_argument(
        "--target",
        metavar="REMOTE/BRANCH",
        help="where the work will land (default: the default target)",
    )
    add_main(an)
    sm = sub.add_parser(
        "submit",
        help="finish a task at HEAD, push its branch for integration, record the submission",
    )
    sm.add_argument("task")
    sm.add_argument("--remote")
    sm.add_argument("--branch")
    sm.add_argument("--target", metavar="REMOTE/BRANCH")
    sm.add_argument(
        "--no-push", action="store_true", help="record a submission already pushed"
    )
    sm.add_argument("--evidence", default="", help="e.g. the pull request's address")
    add_main(sm)
    ld = sub.add_parser(
        "land", help="record that a task's work is in the target, by any merge method"
    )
    ld.add_argument("task")
    ld.add_argument("--target", metavar="REMOTE/BRANCH")
    ld.add_argument(
        "--record",
        action="store_true",
        help="prepare the landing record a squash or rebase owes",
    )
    ld.add_argument(
        "--archive",
        metavar="REVIEW_COMMIT",
        help="stage the durable landing receipt for a PR that rewrites commits",
    )
    ld.add_argument(
        "--submission",
        help="reviewed submission revision, required when recovering without a board row",
    )
    ld.add_argument(
        "--at", help="actual last landed commit from the host or maintainer"
    )
    ld.add_argument(
        "--before", help="target commit immediately before this submission landed"
    )
    ld.add_argument("--method", choices=("squash", "rebase"))
    ld.add_argument(
        "--evidence",
        help="PR URL or specific maintainer record identifying this integration",
    )
    add_main(ld)
    cl = sub.add_parser(
        "claim",
        help="claim a repair (an inherited merge obligation or an owed review) on the board",
    )
    cl.add_argument("obligation")
    cl.add_argument("--intent", required=True)
    cl.add_argument("--done", required=True)
    cl.add_argument(
        "--kind",
        choices=["relationship", "derived-view", "review", "disposition"],
        help="select the obligation when a merge assessment and a typed review share an ID",
    )
    cl.add_argument("--takeover", action="store_true")
    cl.add_argument("--gen", type=int)
    add_main(cl)
    bd = sub.add_parser(
        "board",
        help="the coordination board: report | rules | check | wait | state",
        epilog=PAR_OFFLINE,
    )
    bd.add_argument(
        "action", nargs="?", choices=["report", "rules", "check", "wait", "state"]
    )
    bd.add_argument("task", nargs="?")
    bd.add_argument("state", nargs="?", choices=sorted(PAR_NEXT))
    bd.add_argument("--gen", type=int)
    bd.add_argument("--commit")
    bd.add_argument("--target")
    bd.add_argument("--evidence", default="")
    bd.add_argument("--timeout", type=float, default=300)
    bd.add_argument("--interval", type=float, default=10)
    add_main(bd)
    se = sub.add_parser(
        "session",
        help="opt-in session brief: open | show | note | clear | link | sync",
        formatter_class=raw,
        epilog=HELP["session"],
    )
    se.add_argument("action", choices=["open", "show", "note", "clear", "link", "sync"])
    se.add_argument("path", nargs="?", help="for link: the participating repository")
    se.add_argument("--intent", metavar="TEXT", help="open: what this work is for")
    se.add_argument(
        "--done", metavar="TEXT", help="open: the condition that makes it finished"
    )
    se.add_argument("--next", metavar="TEXT", help="the one next action to resume")
    se.add_argument(
        "--repo",
        action="append",
        metavar="PATH[=ROLE]",
        help="a participating repository",
    )
    se.add_argument(
        "--pending", metavar="TEXT", help="note: a provisional interpretation"
    )
    se.add_argument(
        "--destination", metavar="REPO#ANCHOR", help="where that interpretation belongs"
    )
    se.add_argument("--resolves", metavar="CONDITION", help="what settles it")
    se.add_argument("--change", metavar="PATH", help="note: a path and its state")
    se.add_argument("--state", choices=SESSION_STATES)
    se.add_argument("--owner", choices=SESSION_OWNERS)
    se.add_argument(
        "--refresh", action="store_true", help="re-derive bases and import settings"
    )
    se.add_argument("--json", action="store_true", help="show: the raw brief")
    se.add_argument(
        "--adopt",
        action="store_true",
        help="show: read another session's brief explicitly, read-only",
    )
    add_main(se)
    vi = sub.add_parser(
        "verify-integration",
        help="check a PR candidate against the current target before landing",
    )
    vi.add_argument("submission", metavar="SUBMISSION")
    vi.add_argument("candidate", metavar="CANDIDATE")
    vi.add_argument("--target", required=True, metavar="REMOTE/BRANCH")
    add_main(vi)
    vf = sub.add_parser(
        "verify", help="check commits as landings, from the commits alone"
    )
    vf.add_argument("rev")
    vf.add_argument("--since")
    add_main(vf)
    sh = sub.add_parser("show", help="print an element, a file whole, or --graph")
    sh.add_argument(
        "target",
        nargs="?",
        help="path#id for an element; a bare path delivers the file whole; omit with --graph",
    )
    add_main(sh)
    sh.add_argument("--text", action="store_true")
    sh.add_argument("--graph", action="store_true")
    n = sub.add_parser(
        "neighbors", help="one claim's neighborhood: edges, dependents, owed reviews"
    )
    n.add_argument("target")
    add_main(n)
    n.add_argument(
        "--whole-file", action="store_true", help="allow file-wide neighborhood output"
    )
    i = sub.add_parser(
        "impact", help="elements changed since BASE and the reviews they owe"
    )
    i.add_argument("base", nargs="?", default="HEAD")
    add_main(i)
    fi = sub.add_parser(
        "fan-in",
        help="read-only fan-in inspection across worker branches",
        formatter_class=raw,
        epilog=HELP["fan-in"],
    )
    fi.add_argument("base", metavar="BASE", help="the common base commit/ref")
    fi.add_argument(
        "workers", nargs="+", metavar="WORKER", help="worker branch or commit"
    )
    add_main(fi)
    m = sub.add_parser(
        "mv",
        help="rename a file or anchor, repairing references",
        formatter_class=raw,
        epilog=HELP["mv"],
    )
    m.add_argument("old")
    m.add_argument("new")
    add_main(m)
    im = sub.add_parser(
        "import",
        help="adopt another repository's unit under imports/NAME/",
        formatter_class=raw,
        epilog=HELP["import"],
    )
    im.add_argument(
        "source", nargs="?", metavar="SOURCE", help="upstream git URL or local path"
    )
    im.add_argument(
        "entry", nargs="?", metavar="ENTRY", help="the unit's entry file in upstream"
    )
    im.add_argument(
        "--as", dest="name", metavar="NAME", help="the import's stable folder name"
    )
    im.add_argument("--edits", choices=("mirrored", "melded"))
    im.add_argument("--version", choices=("pinned", "tracking"))
    im.add_argument(
        "--at", metavar="REV", help="upstream commit, tag or branch (default HEAD)"
    )
    im.add_argument(
        "--adopting", metavar="TEXT", help="the subject or component this unit is"
    )
    im.add_argument("--reason", metavar="TEXT", help="why it is adopted")
    im.add_argument("--rejected", metavar="TEXT", help="the alternatives rejected")
    im.add_argument("--update", metavar="NAME", help="refetch an existing import")
    im.add_argument(
        "--dry-run", action="store_true", help="list the unit; write nothing"
    )
    add_main(im)
    gr = sub.add_parser(
        "graduate",
        help="give a supporting spec its own repository; then replace ownership here",
        formatter_class=raw,
        epilog=HELP["graduate"],
    )
    gr.add_argument(
        "file", nargs="?", metavar="FILE", help="the supporting spec to graduate"
    )
    gr.add_argument(
        "--to", metavar="DIR", help="the new repository's directory (empty or absent)"
    )
    gr.add_argument(
        "--name",
        metavar="NAME",
        help="the import's name in the parent (default: FILE's stem)",
    )
    gr.add_argument(
        "--remote",
        metavar="URL",
        help="the new repository's remote, recorded as its source",
    )
    gr.add_argument(
        "--at",
        metavar="COMMIT",
        help="the parent commit to graduate from (default HEAD)",
    )
    gr.add_argument(
        "--replace",
        metavar="NAME",
        help="replace ownership of NAME here with an import",
    )
    gr.add_argument(
        "--from",
        dest="source",
        metavar="SOURCE",
        help="with --replace: the graduate's repository",
    )
    gr.add_argument("--edits", choices=("mirrored", "melded"))
    gr.add_argument("--version", choices=("pinned", "tracking"))
    gr.add_argument("--adopting", metavar="TEXT")
    gr.add_argument("--reason", metavar="TEXT")
    gr.add_argument("--rejected", metavar="TEXT")
    add_main(gr)
    ex = sub.add_parser(
        "export",
        help="a one-off, spec-shaped export of named claims and rows",
        formatter_class=raw,
        epilog=HELP["export"],
    )
    ex.add_argument("out", metavar="OUT.html")
    ex.add_argument("ids", nargs="*", metavar="ID")
    add_main(ex)
    fd = sub.add_parser(
        "find",
        help="which supporting spec answers a question main gives no direction for",
        formatter_class=raw,
        epilog=HELP["find"],
    )
    fd.add_argument(
        "question",
        metavar="QUESTION",
        nargs="?",
        help="the live question, quoted, in the spec's own terms",
    )
    fd.add_argument(
        "--warm",
        action="store_true",
        help="embed only the passages the cache lacks, and answer nothing (start and post-commit run it)",
    )
    fd.add_argument(
        "--top",
        type=int,
        default=FIND_TOP,
        metavar="N",
        help=f"how many to list (default {FIND_TOP})",
    )
    add_main(fd)
    sv = sub.add_parser(
        "serve",
        help="read the collection in a browser, with a map beside each page",
        formatter_class=raw,
        epilog=HELP["serve"] % SERVE_PORT,
    )
    sv.add_argument("main_pos", nargs="?", metavar="MAIN")
    add_main(sv)
    sv.add_argument(
        "--port",
        type=int,
        default=SERVE_PORT,
        help=f"port on 127.0.0.1 (default {SERVE_PORT}; 0 picks a free one; a taken port falls back to a free one)",
    )
    sv.add_argument(
        "--open",
        action="store_true",
        help="open main in the default browser once serving (serve.sh / serve.bat pass it)",
    )
    pk = sub.add_parser(
        "pick",
        help="the route to a supporting spec find pointed to, then read it whole",
        formatter_class=raw,
        epilog=HELP["pick"],
    )
    pk.add_argument(
        "target",
        metavar="N|FILE",
        help="a result number from the last find, or the file's path",
    )
    add_main(pk)
    cp = sub.add_parser(
        "copy",
        help="start a new project from a copy of this main",
        formatter_class=raw,
        epilog=HELP["copy"],
    )
    cp.add_argument("--to", metavar="DIR", help="the new repository's directory")
    add_main(cp)
    r = sub.add_parser(
        "review",
        help="record a dependency review as a review: commit",
        formatter_class=raw,
        epilog=HELP["review"],
    )
    r.add_argument(
        "claims",
        nargs="+",
        metavar="CLAIM",
        help="the dependent claim(s) reviewed, path#id",
    )
    add_main(r)
    r.add_argument("-m", "--message")
    args = ap.parse_args(argv[1:])
    if args.verb is None:
        args.verb = "check"
        args.main_pos = None
        args.diff = None
        args.neighborhood = None
        args.template = False
        args.staged = False
        args.commit_msg = None
        args.clean = False
        args.finish_receipt = False
    if getattr(args, "main_pos", None):
        args.main = args.main_pos
    global _COLOR, _COLOR_MODE
    _COLOR_MODE = args.color
    _COLOR = color_enabled(args.color, sys.stdout)
    try:
        rc = {
            "start": cmd_start,
            "reconcile": cmd_reconcile,
            "finish": cmd_finish,
            "check": cmd_check,
            "show": cmd_show,
            "neighbors": cmd_neighbors,
            "impact": cmd_impact,
            "fan-in": cmd_fan_in,
            "mv": cmd_mv,
            "review": cmd_review,
            "hook": cmd_hook,
            "import": cmd_import,
            "graduate": cmd_graduate,
            "export": cmd_export,
            "copy": cmd_copy,
            "find": cmd_find,
            "serve": cmd_serve,
            "pick": cmd_pick,
            "claim": cmd_claim,
            "announce": cmd_announce,
            "submit": cmd_submit,
            "land": cmd_land,
            "board": cmd_board,
            "session": cmd_session,
            "verify": cmd_verify,
            "verify-integration": cmd_verify_integration,
        }[args.verb](args)
        if args.verb in ("check", "show", "neighbors", "impact", "find") and not (
            getattr(args, "clean", False) or getattr(args, "staged", False)
        ):
            unfinished_notice()
        sys.stdout.flush()  # surface EPIPE here, not at interpreter shutdown
        return rc
    except BrokenPipeError:
        # A truncated pipe must not read as success: drop further output and
        # exit nonzero so `lspec check | head` cannot hide a red result.
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return 1
    except (RuntimeError, OSError) as e:
        print(f"lspec {args.verb}: {e}", file=sys.stderr)
        return 2
    finally:
        forget_status()  # no status snapshot leaks to a later embedder call
        _COLOR, _COLOR_MODE = (
            False,
            "auto",
        )  # per run; a later in-process call starts plain


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
