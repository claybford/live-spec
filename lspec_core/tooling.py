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
"""Tool identity, tool root and required-tooling helpers for a Living Specification.

The launcher path, complete tool source hash, tool root and the declared
required files, directories and Python libraries. Standard library only plus
the model's posix(); this module must not import lspec_core. The facade binds
file_getter so a patched or missing lspec_core.__file__ controls launcher_path
and tool_source_sha256.
"""

import hashlib
import json
import os

from .model import posix


def _module_file():
    """This module's __file__; lspec_core rebinds file_getter to the facade's."""
    return globals().get("__file__")


file_getter = _module_file


def launcher_path():
    """The lspec.py launcher this implementation belongs to: spawn and re-exec
    paths must run the launcher, never lspec_core/__init__.py, even when
    __file__ is patched or names the package source. A hook with no __file__
    falls back to the working repository's lspec.py."""
    f = file_getter()
    p = os.path.abspath(f) if f else os.path.abspath("lspec.py")
    base = os.path.dirname(p)
    if os.path.basename(base) == "lspec_core":
        base = os.path.dirname(base)
    candidate = os.path.join(base, "lspec.py")
    if os.path.basename(p) == "lspec.py":
        return p
    if os.path.exists(candidate):
        return candidate
    if os.environ.get("LSPEC_TOOL_ROOT"):
        rooted = os.path.join(tool_root(), "lspec.py")
        if os.path.exists(rooted):
            return rooted
    return candidate


def _source_bytes(path):
    with open(path, "rb") as fh:
        return fh.read().replace(b"\r\n", b"\n")


def tool_source_sha256():
    """SHA-256 of the complete tool source set: the launcher lspec.py and every
    sorted lspec_core/**/*.py module beside it (bytecode caches skipped), CRLF
    read as LF with stable relative names. Only existing sources are hashed, so
    a standalone temp checker and a no-__file__ hook fall back cleanly."""
    f = file_getter()
    p = os.path.abspath(f) if f else os.path.abspath("lspec.py")
    base = os.path.dirname(p)
    if os.path.basename(base) == "lspec_core" and os.path.isfile(
        os.path.join(os.path.dirname(base), "lspec.py")
    ):
        p = os.path.join(os.path.dirname(base), "lspec.py")
        base = os.path.dirname(p)
    package = os.path.join(base, "lspec_core")
    sources = []
    if os.path.isfile(p):
        sources.append(("lspec.py", p))
    if os.path.isdir(package):
        for root, dirs, files in os.walk(package):
            dirs[:] = sorted(d for d in dirs if d != "__pycache__")
            for name in sorted(files):
                if name.endswith(".py"):
                    full = os.path.join(root, name)
                    sources.append((posix(os.path.relpath(full, base)), full))
    sources.sort()
    digest_ = hashlib.sha256()
    for name, full in sources:
        digest_.update(name.encode("utf-8"))
        digest_.update(b"\0")
        digest_.update(_source_bytes(full))
        digest_.update(b"\0")
    return digest_.hexdigest()


def checker_sha256():
    """The checker's identity for the receipt: the complete tool source set
    (lspec.py plus lspec_core/**/*.py) with CRLF read as LF and stable
    relative names, so a Windows checkout or an editor's save matches the
    staged blobs and any package module change invalidates the receipt."""
    return tool_source_sha256()


def tool_root():
    """The directory holding this instance's tool set (lspec.py, lspec_core/,
    util/, models/, hooks/). A hook may load a bytecode-cached copy under
    .git; LSPEC_TOOL_ROOT names the repository root so __file__-relative
    lookups still resolve there."""
    return os.environ.get("LSPEC_TOOL_ROOT") or os.path.dirname(launcher_path())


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
