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
"""Find runtime for a Living Specification.

Find's model checks, passage chunking, parallel embedding and its cache, warm
helpers and the find verb. Standard library at import; numpy and the numpy
embedder are loaded only by find. This module must not import lspec_core.
Repository, state, model and chunk constants, facade helpers, and the patchable
MODEL_PINS, FIND_BATCH and Embedder values, are bound by lspec_core once
available.
"""

import hashlib
import os
import re
import sys
import time

from .embedding import Embedder
from .model import claim_text, norm, rel
from .tooling import launcher_path, tool_root


def _bound(name, *args, **kwargs):
    raise RuntimeError(f"{name} is bound by lspec_core")


repo_root = lambda: _bound("repo_root")
state_path = lambda name: _bound("state_path")
git_dir = lambda: _bound("git_dir")
_common_dir_for_git_dir = lambda gitdir: _bound("_common_dir_for_git_dir")
read_state = lambda name: _bound("read_state")
write_state = lambda name, data: _bound("write_state")
title = lambda text: _bound("title")
repo_rel = lambda path: _bound("repo_rel")
load = lambda args: _bound("load")
stamp = lambda *args, **kwargs: _bound("stamp")
cmd = lambda text: _bound("cmd")
command = lambda col, verb, *args: _bound("command")


def _pins():
    return _bound("MODEL_PINS")


def _batch():
    return _bound("FIND_BATCH")


def _embedder():
    return Embedder


def _load_numpy():
    return import_numpy()


def _model_dir():
    return _bound("MODEL_DIR")


def _chunk_words():
    return _bound("CHUNK_WORDS")


def _chunk_overlap():
    return _bound("CHUNK_OVERLAP")


def _chunk_min():
    return _bound("CHUNK_MIN")


def local_import_vector_caches(col):
    return _bound("local_import_vector_caches")


# =============================================================== find
# lspec find (live-spec.html dl-find): when the live question needs more than
# main holds and main gives no direction, rank the collection's split rows
# against the question by meaning and print the route to each file. A hit is
# a direction, not a load: the file it names is read whole before anything is
# done with it (dl-wholeload). The model travels with the tool under models/
# (dl-rule-locality): IBM's granite-embedding-small-english-r2, int8, run by
# the code below. numpy is its one dependency, imported by find alone, so every
# other verb and the hooks stay standard-library.

NUMPY_HINT = """\
lspec find: needs numpy, which this Python lacks; every other verb and the hooks need only
the standard library. The preferred setup is a virtual environment managed by uv:
  uv venv && uv pip install numpy
  .venv/bin/python lspec.py find "QUESTION"        (Windows: .venv\\Scripts\\python)
Without uv: python3 -m venv .venv, then .venv/bin/pip install numpy."""


def model_folder():
    """The model beside this lspec.py: the tool and its model share a revision."""
    return os.path.join(tool_root(), _model_dir())


def model_problems(folder):
    """Pinned files missing or changed; [] when the folder is this revision's."""
    out = []
    for name, pin in _pins().items():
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


def windows(text, least=None):
    """TEXT in windows of CHUNK_WORDS words overlapping by CHUNK_OVERLAP;
    nothing under LEAST words (for find, a bare heading carries no answer)."""
    if least is None:
        least = _chunk_min()
    words = text.split()
    if len(words) < max(least, 1):
        return []
    size, overlap = _chunk_words(), _chunk_overlap()
    step = size - overlap
    return [
        " ".join(words[i : i + size])
        for i in range(0, max(len(words) - overlap, 1), step)
    ]


def spec_chunks(spec, least=None):
    """A spec's text as chunks, [(anchor id or None, text)]: each id'd
    element's own text (its id'd descendants are chunks of their own), and the
    text between id'd elements, each windowed. Every word lands in a chunk."""
    if least is None:
        least = _chunk_min()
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


FIND_MAX_WORKERS = (
    6  # each worker holds the model dequantized, about 200 MB, so 6 is about 1.2 GB
)

_worker_model = None


def _worker_start(folder):
    """A pool worker: one BLAS thread (the pool is the parallelism), its own model."""
    global _worker_model
    import numpy

    _worker_model = _embedder()(numpy, folder)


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
    external=(),
):
    """Passage vectors, memoized under .git/lspec by model and text (dl-state):
    only a passage not already there is embedded, and EMBEDDER, a callable,
    loads the model only then. Missing passages go in FIND_BATCH batches of
    similar length, saved as each finishes, so an interrupted warm keeps its
    work; FOLDER lets embed_batches use worker processes. The memo keeps exactly
    TEXTS, so it never grows past the collection. Outside git, or on any cache
    trouble, computed afresh. NAME is the memo this caller owns; BORROW names
    memos read, never pruned (serve reads find's). Linked worktrees can also
    borrow matching find vectors from the main checkout. EXTERNAL names more
    read-only memos, or returns them lazily, read only while passages are
    missing (local imports, portability.html). PROGRESS, if given, is called as
    (passages, batches, workers, batches done) before the first batch and after
    each. Returns (vectors, how many were embedded)."""
    key = lambda t: hashlib.sha256(
        (_pins()["weights.npz"] + "\0" + t).encode()
    ).hexdigest()[:32]
    wanted = set(map(key, texts))
    path, memo, owned = None, {}, set()
    if repo_root() is not None:
        import zipfile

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
        if wanted - set(memo) and external:
            paths = external() if callable(external) else external
            for source in paths:
                if source in sources:
                    continue
                try:
                    with np.load(source, allow_pickle=False) as z:
                        memo.update(
                            {k: z[k] for k in z.files if k in wanted and k not in memo}
                        )
                except (OSError, ValueError, EOFError, zipfile.BadZipFile):
                    pass
                if wanted <= memo.keys():
                    break

    def save():
        if not path:
            return
        import tempfile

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
    batches = [missing[i : i + _batch()] for i in range(0, len(missing), _batch())]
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
    np = _load_numpy()
    if not files or np is None or model_problems(model_folder()):
        return None
    began = time.time()
    _, embedded = cached_vectors(
        np,
        lambda: _embedder()(np, model_folder()),
        [text for _, _, chunks in files.values() for _, text in chunks],
        folder=model_folder(),
        progress=warm_progress,
        external=lambda: local_import_vector_caches(col),
    )
    took = time.time() - began
    if embedded >= _batch():  # a small refresh is mostly model load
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
    argv = [venv, launcher_path()] + (
        ["--main", args.main] if getattr(args, "main", None) else []
    )
    sys.stdout.flush()
    import subprocess

    try:
        subprocess.run(
            argv + ["find", "--warm"], timeout=1800
        )  # prints its own lines, live
    except (OSError, subprocess.SubprocessError):
        pass
    return None


def cmd_find(args):
    if os.environ.get("LSPEC_NO_WARM") and args.warm:
        return 0
    if _load_numpy() is None and venv_python():  # the README's uv setup: use it
        argv = [venv_python(), launcher_path()] + (
            ["--main", args.main] if args.main else []
        )
        argv += ["find"] + (
            ["--warm"] if args.warm else [args.question, "--top", str(args.top)]
        )
        import subprocess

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
    np = _load_numpy()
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
            model.append(_embedder()(np, folder))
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
        external=lambda: local_import_vector_caches(col),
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


if __package__:
    _parent = sys.modules.get(__package__)
    _bind = getattr(_parent, "_bind_find", None) if _parent is not None else None
    if _bind is not None:
        _bind(sys.modules[__name__])
