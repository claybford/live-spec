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
"""Parsing, text and path model for a Living Specification.

One HTML file (Spec), normalized text and signatures, typed-link and row-word
helpers, and the canonical path/address caches. Standard library only; this
module must not import lspec_core. Repository-relative path resolution
(repo_rel) is bound by lspec_core once Git discovery is available.
"""

import html
import os
import re
from bisect import bisect_left
from html.parser import HTMLParser


CELL_WORD_CAP = 40
WORDS_MARK = 8000  # start names main past this size; advisory, never a check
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


def _repo_rel_unbound(path):
    raise RuntimeError("repo_rel is bound by lspec_core")


repo_rel = _repo_rel_unbound
