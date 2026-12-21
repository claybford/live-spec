# Part of lspec (github.com/claybford/live-spec). Copyright (c) 2026 Clayton Ford.
# MIT License; the full notice heads lspec.py.
"""Shared hook cache materializer: one verified whole-package directory per
staged or HEAD lspec.py launcher, lspec_core tree identity, Python cache tag
and optimization level.

The four hooks run this module in their existing Python process. On the normal
DIRC v2/v3 path no Git process is added when the cache is warm; a cold package
uses one `git cat-file --batch` process. Cached sources, checked-hash bytecode
and launcher are verified against the selected Git index or HEAD tree identity
before the launcher is imported; the hooks verify this helper the same way.
"""

import functools
import hashlib
import importlib.util
import json
import os
import stat
import sys

CACHE_PREFIX = "lspec-pkg-v2-"
LEGACY_PREFIX = "lspec-"
MANIFEST_NAME = ".lspec-cache.json"
SCHEMA = "lspec-hook-cache-v2"
_REGULAR_MODES = frozenset((0o100644, 0o100755))
_INDEX_MODES = frozenset((0o100644, 0o100755, 0o120000, 0o160000))
_IGNORED_DIRS = frozenset(("__pycache__",))


class CacheError(Exception):
    """A cache or Git-content failure that must fail closed, not fall back to
    the working tree."""


class _UnsupportedIndex(Exception):
    """A valid index shape outside the direct DIRC v2/v3 parser."""


class _InvalidIndex(Exception):
    """A malformed or changed index."""


def _oid_len(object_format):
    if object_format == "sha1":
        return 20
    if object_format == "sha256":
        return 32
    return None


def _object_format(oid_len):
    if oid_len == 20:
        return "sha1"
    if oid_len == 32:
        return "sha256"
    raise CacheError("unsupported object format width %r" % (oid_len,))


def _hash_object(kind, data, oid_len):
    if oid_len == 20:
        digest = hashlib.sha1()
    elif oid_len == 32:
        digest = hashlib.sha256()
    else:
        raise CacheError("unsupported object format width %r" % (oid_len,))
    digest.update(kind + b" " + str(len(data)).encode("ascii") + b"\0")
    digest.update(data)
    return digest.digest()


def _blob_oid(data, oid_len):
    return _hash_object(b"blob", data, oid_len)


def _read_file_blob(path, oid_len):
    """Return (Git blob oid, file bytes), reading PATH once."""
    if oid_len == 20:
        digest = hashlib.sha1()
    elif oid_len == 32:
        digest = hashlib.sha256()
    else:
        raise CacheError("unsupported object format width %r" % (oid_len,))
    try:
        size = os.path.getsize(path)
    except OSError as exc:
        raise CacheError("cannot stat %s: %s" % (path, exc))
    chunks = []
    total = 0
    try:
        with open(path, "rb") as fh:
            while True:
                chunk = fh.read(1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                chunks.append(chunk)
    except OSError as exc:
        raise CacheError("cannot read %s: %s" % (path, exc))
    if total != size:
        raise CacheError("file changed while hashing: %s" % (path,))
    data = b"".join(chunks)
    digest.update(b"blob " + str(size).encode("ascii") + b"\0")
    digest.update(data)
    return digest.digest(), data


def _file_blob_oid(path, oid_len):
    return _read_file_blob(path, oid_len)[0]


def _tree_entry_cmp(left, right):
    left_name, left_dir = left
    right_name, right_dir = right
    limit = min(len(left_name), len(right_name))
    if left_name[:limit] != right_name[:limit]:
        return -1 if left_name[:limit] < right_name[:limit] else 1
    if len(left_name) == len(right_name):
        return 0
    left_char = (
        left_name[limit] if limit < len(left_name) else (ord("/") if left_dir else 0)
    )
    right_char = (
        right_name[limit] if limit < len(right_name) else (ord("/") if right_dir else 0)
    )
    if left_char == right_char:
        return 0
    return -1 if left_char < right_char else 1


def _tree_digest_node(node, oid_len):
    items = []
    for name, value in node.items():
        if isinstance(value, dict):
            items.append((name, True, 0o40000, _tree_digest_node(value, oid_len)))
        else:
            mode, oid = value
            items.append((name, False, mode, oid))
    items.sort(
        key=functools.cmp_to_key(
            lambda a, b: _tree_entry_cmp((a[0], a[1]), (b[0], b[1]))
        )
    )
    body = bytearray()
    for name, _is_dir, mode, oid in items:
        body.extend(("%o" % mode).encode("ascii"))
        body.extend(b" " + name + b"\0" + oid)
    return _hash_object(b"tree", bytes(body), oid_len)


def _build_tree(entries, oid_len):
    """The Git tree object id for ENTRIES, each (relative path bytes, mode,
    blob oid bytes), with Git's tree ordering and mode serialization."""
    root = {}
    for path, mode, oid in entries:
        if not path or b"\0" in path:
            raise CacheError("invalid package path")
        parts = path.split(b"/")
        if any(part in (b"", b".", b"..") for part in parts):
            raise CacheError("unsafe package path")
        node = root
        for part in parts[:-1]:
            child = node.get(part)
            if child is None:
                child = {}
                node[part] = child
            elif not isinstance(child, dict):
                raise CacheError("package path collides with a file")
            node = child
        leaf = parts[-1]
        if leaf in node:
            raise CacheError("duplicate package path")
        node[leaf] = (mode, oid)
    return _tree_digest_node(root, oid_len)


def _parse_tree_object(data, oid_len):
    entries = []
    pos = 0
    total = len(data)
    while pos < total:
        space = data.find(b" ", pos)
        if space <= pos:
            raise CacheError("malformed tree object")
        try:
            mode = int(data[pos:space], 8)
        except ValueError:
            raise CacheError("malformed tree mode")
        nul = data.find(b"\0", space + 1)
        if nul <= space:
            raise CacheError("malformed tree name")
        name = bytes(data[space + 1 : nul])
        if not name or b"/" in name or name in (b".", b".."):
            raise CacheError("unsafe tree entry name")
        oid_start = nul + 1
        oid_end = oid_start + oid_len
        if oid_end > total:
            raise CacheError("truncated tree object")
        entries.append((mode, name, bytes(data[oid_start:oid_end])))
        pos = oid_end
    return entries


def parse_index(data, oid_len):
    """Parse a DIRC v2/v3 index into (mode, oid bytes, stage, name bytes)
    tuples. Raises _UnsupportedIndex for v4, split or sparse indexes and
    _InvalidIndex for malformed or raced input."""
    if oid_len not in (20, 32) or not isinstance(data, (bytes, bytearray)):
        raise _InvalidIndex("unsupported object format")
    if len(data) < 12 + oid_len or data[:4] != b"DIRC":
        raise _InvalidIndex("not a Git index")
    version = int.from_bytes(data[4:8], "big")
    if version == 4:
        raise _UnsupportedIndex("index version 4")
    if version not in (2, 3):
        raise _InvalidIndex("unsupported index version %d" % version)
    count = int.from_bytes(data[8:12], "big")
    body_end = len(data) - oid_len
    digest = hashlib.sha1() if oid_len == 20 else hashlib.sha256()
    digest.update(data[:body_end])
    if digest.digest() != data[body_end:]:
        raise _InvalidIndex("index checksum mismatch")
    pos = 12
    entries = []
    for _ in range(count):
        if pos + 40 + oid_len + 2 > body_end:
            raise _InvalidIndex("truncated index entry")
        entry_start = pos
        mode = int.from_bytes(data[pos + 24 : pos + 28], "big")
        if mode == 0o040000:
            raise _UnsupportedIndex("sparse index directory entry")
        if mode not in _INDEX_MODES:
            raise _InvalidIndex("unsupported index entry mode")
        pos += 40
        oid = bytes(data[pos : pos + oid_len])
        pos += oid_len
        flags = int.from_bytes(data[pos : pos + 2], "big")
        pos += 2
        extended = bool(flags & 0x4000)
        if extended:
            if version < 3 or pos + 2 > body_end:
                raise _InvalidIndex("invalid extended index flags")
            pos += 2
        stage = (flags >> 12) & 0x3
        name_len = flags & 0x0FFF
        if name_len < 0x0FFF:
            if name_len == 0:
                # Split-index main entries omit their path; fall back to Git.
                raise _UnsupportedIndex("split index entry without a path")
            if pos + name_len + 1 > body_end:
                raise _InvalidIndex("invalid index path length")
            name = bytes(data[pos : pos + name_len])
            if b"\0" in name or data[pos + name_len] != 0:
                raise _InvalidIndex("invalid index path")
            name_end = pos + name_len + 1
        else:
            nul = data.find(b"\0", pos, body_end)
            if nul <= pos:
                raise _InvalidIndex("invalid long index path")
            name = bytes(data[pos:nul])
            name_end = nul + 1
        entry_len = name_end - entry_start
        entry_end = entry_start + ((entry_len + 7) & ~7)
        if entry_end > body_end:
            raise _InvalidIndex("truncated index entry padding")
        if any(data[name_end:entry_end]):
            raise _InvalidIndex("non-zero index entry padding")
        pos = entry_end
        entries.append((mode, oid, stage, name))
    ext_pos = pos
    while ext_pos < body_end:
        if body_end - ext_pos < 8:
            raise _InvalidIndex("truncated index extension")
        signature = bytes(data[ext_pos : ext_pos + 4])
        size = int.from_bytes(data[ext_pos + 4 : ext_pos + 8], "big")
        ext_pos += 8
        if size > body_end - ext_pos:
            raise _InvalidIndex("truncated index extension data")
        if signature == b"link":
            raise _UnsupportedIndex("split index")
        if signature == b"sdir":
            raise _UnsupportedIndex("sparse index")
        ext_pos += size
    return entries


def _parse_ls_files(raw, oid_len):
    entries = []
    for record in raw.split(b"\0"):
        if not record:
            continue
        meta, sep, name = record.partition(b"\t")
        if not sep:
            raise CacheError("malformed git ls-files entry")
        fields = meta.split()
        if len(fields) != 3:
            raise CacheError("malformed git ls-files entry")
        try:
            mode = int(fields[0], 8)
            oid = bytes.fromhex(fields[1].decode("ascii"))
            stage = int(fields[2])
        except (ValueError, UnicodeError):
            raise CacheError("malformed git ls-files entry")
        if mode == 0o040000:
            raise CacheError("sparse index directory entry")
        if mode not in _INDEX_MODES:
            raise CacheError("unsupported index entry mode")
        if len(oid) != oid_len:
            raise CacheError("malformed git ls-files object id")
        entries.append((mode, oid, stage, name))
    return entries


def _stat_fp(path):
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size, st.st_ino)


def _read_index(path):
    for _ in range(2):
        before = _stat_fp(path)
        if before is None:
            raise CacheError("cannot read the selected Git index")
        try:
            with open(path, "rb") as fh:
                data = fh.read()
        except OSError as exc:
            raise CacheError("cannot read the selected Git index: %s" % (exc,))
        after = _stat_fp(path)
        if before == after:
            return data
    raise CacheError("the selected Git index changed while being read")


def _git_env(root, gitdir, index):
    env = dict(os.environ)
    env["GIT_OPTIONAL_LOCKS"] = "0"
    if gitdir:
        env["GIT_DIR"] = gitdir
    if index:
        env["GIT_INDEX_FILE"] = index
    return env


def _ls_files_entries(root, gitdir, index, oid_len):
    import subprocess

    env = _git_env(root, gitdir, index)
    try:
        result = subprocess.run(
            ["git", "ls-files", "-s", "-z", "--full-name"],
            cwd=root,
            env=env,
            capture_output=True,
        )
    except OSError as exc:
        raise CacheError("cannot run git ls-files: %s" % (exc,))
    if result.returncode:
        raise CacheError(
            result.stderr.decode(errors="replace").strip()
            or "cannot read the selected Git index"
        )
    return _parse_ls_files(result.stdout, oid_len)


def _selected_entries(root, gitdir, index, oid_len):
    path = index or os.environ.get("GIT_INDEX_FILE")
    if path:
        path = os.path.abspath(os.path.join(root, path))
    else:
        path = os.path.abspath(os.path.join(gitdir, "index"))
    data = _read_index(path)
    try:
        return parse_index(data, oid_len)
    except _UnsupportedIndex:
        # Valid index shapes outside the direct parser (v4, split, sparse)
        # cost one `git ls-files` per staged hook; normal DIRC v2/v3 adds none.
        return _ls_files_entries(root, gitdir, path, oid_len)
    except _InvalidIndex as exc:
        raise CacheError("cannot verify the selected Git index: %s" % (exc,))


def _package_entries(entries, oid_len):
    launchers = [entry for entry in entries if entry[3] == b"lspec.py"]
    if any(entry[2] != 0 for entry in launchers):
        raise CacheError("lspec.py is unmerged in the selected index")
    launchers = [entry for entry in launchers if entry[2] == 0]
    if len(launchers) != 1:
        raise CacheError("lspec.py is not present in the selected tree")
    launcher = launchers[0]
    if launcher[0] not in _REGULAR_MODES:
        raise CacheError("lspec.py is not a regular file")
    package = []
    for mode, oid, stage, name in entries:
        if not name.startswith(b"lspec_core/"):
            continue
        if stage != 0:
            raise CacheError("lspec_core is unmerged in the selected index")
        if mode not in _REGULAR_MODES:
            raise CacheError("lspec_core contains an unsupported entry type")
        package.append((name[len(b"lspec_core/") :], mode, oid))
    return launcher, package


def _cache_tag():
    return sys.implementation.cache_tag or "none"


def _optimize():
    return int(sys.flags.optimize)


def _cache_key(oid_len, launcher_oid, tree_oid, cache_tag=None, optimize=None):
    if cache_tag is None:
        cache_tag = _cache_tag()
    if optimize is None:
        optimize = _optimize()
    digest = hashlib.sha256()
    digest.update(b"lspec-pkg-v2\0")
    digest.update(_object_format(oid_len).encode("ascii") + b"\0")
    digest.update(cache_tag.encode("ascii") + b"\0")
    digest.update(("optimize=%d" % optimize).encode("ascii") + b"\0")
    digest.update(launcher_oid.hex().encode("ascii") + b"\0")
    digest.update(tree_oid.hex().encode("ascii"))
    return digest.hexdigest()[:32]


def _legacy_path(gitdir, launcher_oid):
    return os.path.join(gitdir, LEGACY_PREFIX + launcher_oid.hex() + ".py")


def _staged_plan(root, gitdir, index, objfmt):
    oid_len = _oid_len(objfmt)
    if oid_len is None:
        raise CacheError("unknown git object format")
    entries = _selected_entries(root, gitdir, index, oid_len)
    launcher, package = _package_entries(entries, oid_len)
    launcher_mode, launcher_oid, _stage, _name = launcher
    if not package:
        return {
            "kind": "legacy",
            "oid_len": oid_len,
            "launcher_oid": launcher_oid,
            "launcher_mode": launcher_mode,
            "path": _legacy_path(gitdir, launcher_oid),
        }
    tree_oid = _build_tree(package, oid_len)
    cache_tag = _cache_tag()
    optimize = _optimize()
    key = _cache_key(oid_len, launcher_oid, tree_oid, cache_tag, optimize)
    return {
        "kind": "package",
        "oid_len": oid_len,
        "launcher_oid": launcher_oid,
        "launcher_mode": launcher_mode,
        "package_entries": package,
        "tree_oid": tree_oid,
        "cache_tag": cache_tag,
        "optimize": optimize,
        "key": key,
        "path": os.path.join(gitdir, CACHE_PREFIX + key),
    }


def _head_plan(root, gitdir, index, objfmt, blob, pkg_tree, head_tree):
    oid_len = _oid_len(objfmt)
    if oid_len is None:
        raise CacheError("unknown git object format")
    try:
        launcher_oid = bytes.fromhex(blob)
    except (ValueError, TypeError):
        raise CacheError("malformed HEAD launcher object id")
    if len(launcher_oid) != oid_len:
        raise CacheError("malformed HEAD launcher object id")
    if not pkg_tree:
        return {
            "kind": "legacy",
            "oid_len": oid_len,
            "launcher_oid": launcher_oid,
            "launcher_mode": 0o100644,
            "path": _legacy_path(gitdir, launcher_oid),
        }
    try:
        tree_oid = bytes.fromhex(pkg_tree)
    except (ValueError, TypeError):
        raise CacheError("malformed HEAD package tree object id")
    if len(tree_oid) != oid_len:
        raise CacheError("malformed HEAD package tree object id")
    cache_tag = _cache_tag()
    optimize = _optimize()
    key = _cache_key(oid_len, launcher_oid, tree_oid, cache_tag, optimize)
    return {
        "kind": "package",
        "oid_len": oid_len,
        "launcher_oid": launcher_oid,
        "launcher_mode": 0o100644,
        "package_entries": None,
        "tree_oid": tree_oid,
        "head_tree": head_tree,
        "cache_tag": cache_tag,
        "optimize": optimize,
        "key": key,
        "path": os.path.join(gitdir, CACHE_PREFIX + key),
    }


def _path_parts(rel_bytes):
    if not rel_bytes or b"\0" in rel_bytes:
        raise CacheError("invalid cached path")
    parts = rel_bytes.split(b"/")
    if any(part in (b"", b".", b"..") for part in parts):
        raise CacheError("unsafe cached path")
    return parts


def _manifest_path(rel_bytes):
    return "/".join(os.fsdecode(part) for part in _path_parts(rel_bytes))


def _path_bytes(value):
    if not isinstance(value, str) or not value or "\0" in value:
        raise CacheError("invalid manifest path")
    return b"/".join(os.fsencode(part) for part in value.split("/"))


def _safe_join(base, rel_bytes):
    parts = _path_parts(rel_bytes)
    base_abs = os.path.abspath(base)
    target = os.path.abspath(os.path.join(base_abs, *(os.fsdecode(p) for p in parts)))
    if os.path.commonpath((base_abs, target)) != base_abs:
        raise CacheError("cached path escapes the cache directory")
    return target


def _walk_package(path, prefix, found):
    try:
        entries = list(os.scandir(path))
    except OSError as exc:
        raise CacheError("cannot read cached package: %s" % (exc,))
    for entry in entries:
        if entry.is_dir(follow_symlinks=False):
            if entry.name in _IGNORED_DIRS:
                continue
            _walk_package(entry.path, prefix + os.fsencode(entry.name) + b"/", found)
        elif entry.is_file(follow_symlinks=False):
            found[prefix + os.fsencode(entry.name)] = entry.path
        else:
            raise CacheError("unsupported cached file type")


def _read_manifest(cache_dir):
    path = os.path.join(cache_dir, MANIFEST_NAME)
    try:
        with open(path, "rb") as fh:
            raw = fh.read()
    except OSError:
        raise CacheError("cache manifest is missing")
    try:
        return json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeError):
        raise CacheError("cache manifest is malformed")


def _check_cached_mode(path, mode):
    if os.name == "nt":
        return
    try:
        st = os.stat(path)
    except OSError as exc:
        raise CacheError("cannot stat cached file: %s" % (exc,))
    if not stat.S_ISREG(st.st_mode):
        raise CacheError("cached file is not a regular file")
    if bool(st.st_mode & 0o111) != (mode == 0o100755):
        raise CacheError("cached file mode does not match the manifest")


def _walk_cache_bytecode(cache_dir):
    found = {}
    stack = [(cache_dir, "")]
    while stack:
        directory, prefix = stack.pop()
        try:
            entries = list(os.scandir(directory))
        except OSError as exc:
            raise CacheError("cannot read cached directory: %s" % (exc,))
        for entry in entries:
            if entry.is_symlink():
                raise CacheError("unsupported cached symlink")
            rel = prefix + entry.name
            if entry.is_dir(follow_symlinks=False):
                stack.append((entry.path, rel + "/"))
            elif entry.is_file(follow_symlinks=False):
                if entry.name.endswith(".pyc"):
                    found[rel] = entry.path
                elif "__pycache__" in rel.split("/"):
                    raise CacheError("unexpected cached bytecode entry")
            else:
                raise CacheError("unsupported cached file type")
    return found


def _verify_pyc_header(data, source_bytes):
    if len(data) < 16 or data[:4] != importlib.util.MAGIC_NUMBER:
        raise CacheError("cached bytecode is not valid for this Python")
    flags = int.from_bytes(data[4:8], "little")
    if flags != 0b11:
        raise CacheError("cached bytecode must use checked-hash invalidation")
    source_hash = getattr(importlib.util, "source_hash", None)
    if source_hash is None or data[8:16] != source_hash(source_bytes):
        raise CacheError("cached bytecode does not match the verified source")


def _expected_pyc_map(cache_dir, sources):
    expected = {}
    for rel, source_path in sources.items():
        if not rel.endswith(b".py"):
            continue
        try:
            cached = importlib.util.cache_from_source(source_path)
        except (NotImplementedError, ValueError):
            raise CacheError("cannot locate the bytecode path for this Python")
        rel_pyc = os.path.relpath(cached, cache_dir).replace(os.sep, "/")
        expected[rel_pyc] = source_path
    return expected


def _verify_package(
    cache_dir, oid_len, launcher_oid, tree_oid, cache_tag=None, optimize=None
):
    cache_tag = _cache_tag() if cache_tag is None else cache_tag
    optimize = _optimize() if optimize is None else optimize
    if cache_tag != _cache_tag():
        raise CacheError("cache bytecode tag does not match this Python")
    if optimize != _optimize():
        raise CacheError("cache optimization level does not match this Python")
    if not os.path.isdir(cache_dir) or os.path.islink(cache_dir):
        raise CacheError("cache directory is missing")
    manifest = _read_manifest(cache_dir)
    if not isinstance(manifest, dict):
        raise CacheError("cache manifest is malformed")
    if manifest.get("format") != SCHEMA:
        raise CacheError("cache manifest has the wrong format")
    if manifest.get("object_format") != _object_format(oid_len):
        raise CacheError("cache manifest has the wrong object format")
    if manifest.get("cache_tag") != cache_tag:
        raise CacheError("cache manifest has the wrong bytecode tag")
    if manifest.get("optimize") != optimize:
        raise CacheError("cache manifest has the wrong optimization level")
    expected_key = _cache_key(oid_len, launcher_oid, tree_oid, cache_tag, optimize)
    if manifest.get("key") != expected_key:
        raise CacheError("cache manifest has the wrong key")
    if manifest.get("launcher_oid") != launcher_oid.hex():
        raise CacheError("cache manifest has the wrong launcher")
    if manifest.get("tree_oid") != tree_oid.hex():
        raise CacheError("cache manifest has the wrong tree")
    launcher_mode = manifest.get("launcher_mode")
    if launcher_mode not in _REGULAR_MODES:
        raise CacheError("cache manifest launcher mode is malformed")
    items = manifest.get("entries")
    if not isinstance(items, list):
        raise CacheError("cache manifest entries are malformed")
    expected = {}
    for item in items:
        if not isinstance(item, dict) or set(item) != {"path", "mode", "oid"}:
            raise CacheError("cache manifest entry is malformed")
        rel = _path_bytes(item["path"])
        mode = item["mode"]
        oid_hex = item["oid"]
        if mode not in _REGULAR_MODES or not isinstance(oid_hex, str):
            raise CacheError("cache manifest entry is malformed")
        try:
            oid = bytes.fromhex(oid_hex)
        except ValueError:
            raise CacheError("cache manifest entry has a malformed object id")
        if len(oid) != oid_len or rel in expected:
            raise CacheError("cache manifest entry is malformed")
        expected[rel] = (mode, oid)
    package_dir = os.path.join(cache_dir, "lspec_core")
    if not os.path.isdir(package_dir) or os.path.islink(package_dir):
        raise CacheError("cached package directory is missing")
    actual = {}
    _walk_package(package_dir, b"", actual)
    if set(actual) != set(expected):
        raise CacheError("cached package files do not match the manifest")
    for entry in os.listdir(cache_dir):
        if entry in ("lspec.py", "lspec_core", MANIFEST_NAME) or entry in _IGNORED_DIRS:
            continue
        raise CacheError("unexpected cached entry %s" % (entry,))
    tree_entries = []
    sources = {}
    source_bytes = {}
    for rel, (mode, manifest_oid) in expected.items():
        source_path = actual[rel]
        computed, data = _read_file_blob(source_path, oid_len)
        if computed != manifest_oid:
            raise CacheError("cached package content does not match the manifest")
        _check_cached_mode(source_path, mode)
        source_bytes[source_path] = data
        sources[b"lspec_core/" + rel] = source_path
        tree_entries.append((rel, mode, computed))
    if _build_tree(tree_entries, oid_len) != tree_oid:
        raise CacheError("cached package tree does not match Git")
    launcher_path = os.path.join(cache_dir, "lspec.py")
    if not os.path.isfile(launcher_path) or os.path.islink(launcher_path):
        raise CacheError("cached launcher is missing")
    launcher_blob, launcher_data = _read_file_blob(launcher_path, oid_len)
    if launcher_blob != launcher_oid:
        raise CacheError("cached launcher does not match Git")
    _check_cached_mode(launcher_path, launcher_mode)
    source_bytes[launcher_path] = launcher_data
    sources[b"lspec.py"] = launcher_path
    bytecode = manifest.get("bytecode")
    pycs = manifest.get("pycs")
    if not isinstance(bytecode, bool) or not isinstance(pycs, list):
        raise CacheError("cache manifest bytecode fields are malformed")
    actual_pycs = _walk_cache_bytecode(cache_dir)
    if not bytecode:
        if pycs:
            raise CacheError("cache manifest lists bytecode while disabled")
        if actual_pycs:
            raise CacheError("unexpected cached bytecode file")
        return manifest
    expected_pycs = _expected_pyc_map(cache_dir, sources)
    manifest_pycs = {}
    for item in pycs:
        if not isinstance(item, dict) or set(item) != {"path", "sha256"}:
            raise CacheError("cache manifest bytecode entry is malformed")
        path_value = item["path"]
        sha256 = item["sha256"]
        _path_bytes(path_value)
        if (
            not isinstance(sha256, str)
            or len(sha256) != 64
            or any(ch not in "0123456789abcdef" for ch in sha256)
        ):
            raise CacheError("cache manifest bytecode entry is malformed")
        if path_value in manifest_pycs:
            raise CacheError("cache manifest bytecode entry is duplicated")
        manifest_pycs[path_value] = sha256
    if set(manifest_pycs) != set(expected_pycs):
        raise CacheError("cache manifest bytecode paths do not match the sources")
    if set(actual_pycs) != set(expected_pycs):
        raise CacheError("cached bytecode files do not match the manifest")
    for rel_pyc, source_path in expected_pycs.items():
        try:
            with open(actual_pycs[rel_pyc], "rb") as fh:
                pyc_data = fh.read()
        except OSError as exc:
            raise CacheError("cannot read cached bytecode: %s" % (exc,))
        if hashlib.sha256(pyc_data).hexdigest() != manifest_pycs[rel_pyc]:
            raise CacheError("cached bytecode content does not match the manifest")
        source_data = source_bytes.get(source_path)
        if source_data is None:
            raise CacheError("cannot read cached source: %s" % (source_path,))
        _verify_pyc_header(pyc_data, source_data)
    return manifest


def _verify_legacy(path, oid_len, launcher_oid):
    if not os.path.isfile(path) or os.path.islink(path):
        raise CacheError("legacy cache file is missing")
    if _file_blob_oid(path, oid_len) != launcher_oid:
        raise CacheError("legacy cache file does not match Git")


class _BatchReader:
    def __init__(self, root, env):
        import subprocess

        self.proc = subprocess.Popen(
            ["git", "cat-file", "--batch"],
            cwd=root,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
        )

    def _read_exact(self, count):
        chunks = []
        remaining = count
        while remaining:
            chunk = self.proc.stdout.read(remaining)
            if not chunk:
                raise CacheError("git cat-file --batch ended early")
            chunks.append(chunk)
            remaining -= len(chunk)
        return b"".join(chunks)

    def get(self, oid):
        if isinstance(oid, bytes):
            oid = oid.hex()
        try:
            self.proc.stdin.write(oid.encode("ascii") + b"\n")
            self.proc.stdin.flush()
        except OSError as exc:
            raise CacheError("cannot query git cat-file --batch: %s" % (exc,))
        header = self.proc.stdout.readline()
        if not header:
            raise CacheError("git cat-file --batch produced no output")
        fields = header.rstrip(b"\n").split(b" ")
        if len(fields) < 2 or fields[1] in (b"missing", b"ambiguous"):
            raise CacheError("Git object %s is unavailable" % (oid,))
        if len(fields) != 3:
            raise CacheError("malformed git cat-file --batch output")
        try:
            size = int(fields[2])
        except ValueError:
            raise CacheError("malformed git cat-file --batch object size")
        data = self._read_exact(size)
        if self.proc.stdout.read(1) != b"\n":
            raise CacheError("malformed git cat-file --batch terminator")
        return fields[1], data

    def close(self):
        try:
            self.proc.stdin.close()
        except OSError:
            pass
        try:
            self.proc.wait(timeout=30)
        except Exception:
            self.proc.kill()
            self.proc.wait()
        try:
            if self.proc.stdout is not None:
                self.proc.stdout.close()
        except OSError:
            pass


def _check_object(reader, oid, oid_len, kind):
    actual_kind, data = reader.get(oid)
    if actual_kind != kind:
        raise CacheError("Git object %s is not a %s" % (oid.hex(), kind.decode()))
    if _hash_object(kind, data, oid_len) != oid:
        raise CacheError("Git object %s does not hash to its id" % (oid.hex(),))
    return data


def _head_package_entries(reader, plan, oid_len):
    expected_tree = plan["tree_oid"]
    launcher_oid = plan["launcher_oid"]
    head_tree_hex = plan.get("head_tree") or ""
    if head_tree_hex:
        try:
            root_tree_oid = bytes.fromhex(head_tree_hex)
        except ValueError:
            raise CacheError("malformed HEAD tree object id")
        if len(root_tree_oid) != oid_len:
            raise CacheError("malformed HEAD tree object id")
        root_data = _check_object(reader, root_tree_oid, oid_len, b"tree")
        root_entries = _parse_tree_object(root_data, oid_len)
        by_name = {name: (mode, oid) for mode, name, oid in root_entries}
        launcher_entry = by_name.get(b"lspec.py")
        if launcher_entry is None or launcher_entry[0] not in _REGULAR_MODES:
            raise CacheError("HEAD lspec.py is not a regular file")
        if launcher_entry[1] != launcher_oid:
            raise CacheError("HEAD lspec.py does not match the combined query")
        plan["launcher_mode"] = launcher_entry[0]
        package_entry = by_name.get(b"lspec_core")
        if package_entry is None or package_entry[0] != 0o40000:
            raise CacheError("HEAD lspec_core is not a tree")
        if package_entry[1] != expected_tree:
            raise CacheError("HEAD lspec_core does not match the combined query")
    stack = [(expected_tree, b"")]
    files = []
    while stack:
        tree_oid, prefix = stack.pop()
        tree_data = _check_object(reader, tree_oid, oid_len, b"tree")
        tree_entries = _parse_tree_object(tree_data, oid_len)
        for mode, name, oid in tree_entries:
            if mode == 0o40000:
                stack.append((oid, prefix + name + b"/"))
            elif mode in _REGULAR_MODES:
                files.append((prefix + name, mode, oid))
            else:
                raise CacheError("unsupported entry in HEAD lspec_core tree")
    if _build_tree(files, oid_len) != expected_tree:
        raise CacheError("HEAD lspec_core tree does not match its files")
    return files


def _fetch_blobs(reader, plan, oid_len):
    wanted = {plan["launcher_oid"]}
    for _rel, _mode, oid in plan.get("package_entries") or []:
        wanted.add(oid)
    blobs = {}
    for oid in sorted(wanted):
        blobs[oid] = _check_object(reader, oid, oid_len, b"blob")
    return blobs


def _write_file(path, data, mode):
    try:
        with open(path, "wb") as fh:
            fh.write(data)
    except OSError as exc:
        raise CacheError("cannot write cached file: %s" % (exc,))
    try:
        os.chmod(path, mode)
    except OSError:
        pass


def _write_manifest(cache_dir, manifest):
    data = json.dumps(
        manifest, ensure_ascii=True, sort_keys=True, separators=(",", ":")
    )
    try:
        with open(
            os.path.join(cache_dir, MANIFEST_NAME),
            "wb",
        ) as fh:
            fh.write(data.encode("utf-8") + b"\n")
    except OSError as exc:
        raise CacheError("cannot write cache manifest: %s" % (exc,))


def _write_package_dir(path, plan, blobs):
    launcher_path = os.path.join(path, "lspec.py")
    _write_file(
        launcher_path,
        blobs[plan["launcher_oid"]],
        0o755 if plan.get("launcher_mode") == 0o100755 else 0o644,
    )
    package_dir = os.path.join(path, "lspec_core")
    for rel, mode, oid in plan["package_entries"]:
        target = _safe_join(package_dir, rel)
        parent = os.path.dirname(target)
        try:
            os.makedirs(parent, exist_ok=True)
        except OSError as exc:
            raise CacheError("cannot create cached directory: %s" % (exc,))
        _write_file(target, blobs[oid], 0o755 if mode == 0o100755 else 0o644)
    manifest = {
        "format": SCHEMA,
        "object_format": _object_format(plan["oid_len"]),
        "cache_tag": plan["cache_tag"],
        "optimize": plan["optimize"],
        "key": plan["key"],
        "launcher_oid": plan["launcher_oid"].hex(),
        "tree_oid": plan["tree_oid"].hex(),
        "launcher_mode": plan.get("launcher_mode", 0o100644),
        "bytecode": False,
        "pycs": [],
        "entries": [
            {
                "path": _manifest_path(rel),
                "mode": mode,
                "oid": oid.hex(),
            }
            for rel, mode, oid in sorted(plan["package_entries"])
        ],
    }
    _write_manifest(path, manifest)


def _remove_bytecode(cache_dir):
    try:
        for dirpath, dirnames, filenames in os.walk(cache_dir, topdown=False):
            for name in filenames:
                if name.endswith(".pyc"):
                    try:
                        os.unlink(os.path.join(dirpath, name))
                    except OSError:
                        pass
            if os.path.basename(dirpath) == "__pycache__":
                try:
                    os.rmdir(dirpath)
                except OSError:
                    pass
    except OSError:
        pass


def _compile_package(cache_dir, plan):
    import py_compile

    manifest = _read_manifest(cache_dir)
    if sys.dont_write_bytecode or sys.implementation.cache_tag is None:
        return
    try:
        pycs = []
        canonical = plan["path"]
        launcher_src = _safe_join(cache_dir, b"lspec.py")
        sources = [(b"lspec.py", launcher_src)]
        package_dir = os.path.join(cache_dir, "lspec_core")
        for rel, _mode, _oid in plan["package_entries"]:
            sources.append((b"lspec_core/" + rel, _safe_join(package_dir, rel)))
        for rel, src_path in sources:
            if not rel.endswith(b".py"):
                continue
            pyc_path = importlib.util.cache_from_source(src_path)
            try:
                os.makedirs(os.path.dirname(pyc_path), exist_ok=True)
            except OSError as exc:
                raise CacheError("cannot create bytecode directory: %s" % (exc,))
            dfile = _safe_join(canonical, rel)
            py_compile.compile(
                src_path,
                cfile=pyc_path,
                dfile=dfile,
                doraise=True,
                invalidation_mode=py_compile.PycInvalidationMode.CHECKED_HASH,
            )
            try:
                with open(pyc_path, "rb") as fh:
                    pyc_data = fh.read()
            except OSError as exc:
                raise CacheError("cannot read generated bytecode: %s" % (exc,))
            rel_pyc = os.path.relpath(pyc_path, cache_dir).replace(os.sep, "/")
            pycs.append(
                {
                    "path": rel_pyc,
                    "sha256": hashlib.sha256(pyc_data).hexdigest(),
                }
            )
        manifest["bytecode"] = True
        manifest["pycs"] = sorted(pycs, key=lambda item: item["path"])
        _write_manifest(cache_dir, manifest)
    except Exception:
        _remove_bytecode(cache_dir)
        manifest["bytecode"] = False
        manifest["pycs"] = []
        _write_manifest(cache_dir, manifest)


def _cleanup_later(path, directory):
    import atexit
    import shutil

    def cleanup():
        try:
            if directory:
                shutil.rmtree(path, ignore_errors=True)
            else:
                os.unlink(path)
        except OSError:
            pass

    atexit.register(cleanup)


def _publish(temp_path, canonical, oid_len, launcher_oid, tree_oid, directory):
    import shutil

    if os.path.lexists(canonical):
        try:
            _verify_package(canonical, oid_len, launcher_oid, tree_oid)
            if directory:
                shutil.rmtree(temp_path, ignore_errors=True)
            else:
                try:
                    os.unlink(temp_path)
                except OSError:
                    pass
            return canonical
        except CacheError:
            _cleanup_later(temp_path, directory)
            return temp_path
    try:
        os.rename(temp_path, canonical)
        return canonical
    except OSError:
        if os.path.isdir(canonical):
            try:
                _verify_package(canonical, oid_len, launcher_oid, tree_oid)
                if directory:
                    shutil.rmtree(temp_path, ignore_errors=True)
                else:
                    try:
                        os.unlink(temp_path)
                    except OSError:
                        pass
                return canonical
            except CacheError:
                pass
        _cleanup_later(temp_path, directory)
        return temp_path


def _materialize_package(plan, root, gitdir, reader_factory, head_entries=False):
    import shutil
    import tempfile

    canonical = plan["path"]
    oid_len = plan["oid_len"]
    launcher_oid = plan["launcher_oid"]
    tree_oid = plan["tree_oid"]
    try:
        _verify_package(canonical, oid_len, launcher_oid, tree_oid)
        return canonical
    except CacheError:
        pass
    reader = reader_factory()
    try:
        if head_entries:
            entries = _head_package_entries(reader, plan, oid_len)
            plan = dict(plan, package_entries=entries)
        blobs = _fetch_blobs(reader, plan, oid_len)
    finally:
        reader.close()
    private_temp = False
    try:
        os.makedirs(gitdir, exist_ok=True)
        temp_path = tempfile.mkdtemp(
            prefix=CACHE_PREFIX + plan["key"] + ".tmp-", dir=gitdir
        )
    except OSError:
        try:
            temp_path = tempfile.mkdtemp(prefix=CACHE_PREFIX + plan["key"] + ".tmp-")
        except OSError as exc:
            raise CacheError("cannot create a hook cache directory: %s" % (exc,))
        private_temp = True
    try:
        _write_package_dir(temp_path, plan, blobs)
        _compile_package(temp_path, plan)
        _verify_package(temp_path, oid_len, launcher_oid, tree_oid)
    except Exception:
        shutil.rmtree(temp_path, ignore_errors=True)
        raise
    if private_temp:
        _cleanup_later(temp_path, True)
        return temp_path
    return _publish(temp_path, canonical, oid_len, launcher_oid, tree_oid, True)


def _materialize_legacy(plan, root, gitdir, reader_factory):
    import tempfile

    canonical = plan["path"]
    oid_len = plan["oid_len"]
    launcher_oid = plan["launcher_oid"]
    try:
        _verify_legacy(canonical, oid_len, launcher_oid)
        return canonical
    except CacheError:
        pass
    reader = reader_factory()
    try:
        blobs = _fetch_blobs(reader, plan, oid_len)
    finally:
        reader.close()
    data = blobs[launcher_oid]
    parent = os.path.dirname(canonical)
    temp_dir = parent
    try:
        os.makedirs(parent, exist_ok=True)
    except OSError:
        temp_dir = None
    try:
        fd, temp_path = tempfile.mkstemp(
            prefix=LEGACY_PREFIX + launcher_oid.hex() + ".py.tmp-",
            suffix=".py",
            dir=temp_dir,
        )
        os.close(fd)
    except OSError:
        try:
            fd, temp_path = tempfile.mkstemp(
                prefix=LEGACY_PREFIX + launcher_oid.hex() + ".py.tmp-",
                suffix=".py",
            )
            os.close(fd)
        except OSError as exc:
            raise CacheError("cannot create a legacy hook cache file: %s" % (exc,))
    try:
        _write_file(temp_path, data, 0o644)
        _verify_legacy(temp_path, oid_len, launcher_oid)
        if os.path.lexists(canonical):
            try:
                _verify_legacy(canonical, oid_len, launcher_oid)
                os.unlink(temp_path)
                return canonical
            except CacheError:
                _cleanup_later(temp_path, False)
                return temp_path
        try:
            os.rename(temp_path, canonical)
            return canonical
        except OSError:
            if os.path.isfile(canonical):
                try:
                    _verify_legacy(canonical, oid_len, launcher_oid)
                    os.unlink(temp_path)
                    return canonical
                except CacheError:
                    pass
            _cleanup_later(temp_path, False)
            return temp_path
    except Exception:
        try:
            os.unlink(temp_path)
        except OSError:
            pass
        raise


def _prepare(mode, root, gitdir, index, objfmt, blob, pkg_tree, head_tree):
    if not root or not gitdir:
        raise CacheError("missing repository geometry")
    oid_len = _oid_len(objfmt)
    if oid_len is None:
        raise CacheError("unknown git object format")

    def reader_factory():
        return _BatchReader(root, _git_env(root, gitdir, index))

    if mode == "staged":
        plan = _staged_plan(root, gitdir, index, objfmt)
        if plan["kind"] == "legacy":
            return _materialize_legacy(plan, root, gitdir, reader_factory)
        cache = _materialize_package(plan, root, gitdir, reader_factory, False)
        return os.path.join(cache, "lspec.py")
    if mode == "head":
        plan = _head_plan(root, gitdir, index, objfmt, blob, pkg_tree, head_tree)
        if plan["kind"] == "legacy":
            return _materialize_legacy(plan, root, gitdir, reader_factory)
        cache = _materialize_package(plan, root, gitdir, reader_factory, True)
        return os.path.join(cache, "lspec.py")
    raise CacheError("unknown hook cache mode")


def _read_manifest_safely(cache_dir):
    try:
        return _read_manifest(cache_dir)
    except CacheError:
        return None


def _run_source_tool(tool, argv):
    import types

    try:
        with open(tool, "rb") as fh:
            data = fh.read()
    except OSError as exc:
        raise CacheError("cannot read cached tool: %s" % (exc,))
    code = compile(data, tool, "exec")
    module = types.ModuleType("lspec_tool")
    module.__file__ = tool
    module.__package__ = ""
    sys.argv = argv
    exec(code, module.__dict__)
    main = getattr(module, "main", None)
    if main is None:
        main_module = types.ModuleType("__main__")
        main_module.__file__ = tool
        main_module.__package__ = ""
        exec(code, main_module.__dict__)
        return 0
    return main(argv)


def _run_tool(tool, tool_args):
    cwd = os.getcwd()
    sys.path[:] = [x for x in sys.path if x not in ("", cwd)]
    argv = ["lspec.py"] + list(tool_args)
    cache_dir = os.path.dirname(os.path.abspath(tool))
    manifest = _read_manifest_safely(cache_dir)
    if manifest is None:
        return _run_source_tool(tool, argv)
    use_bytecode = manifest.get("bytecode") is True
    previous = sys.dont_write_bytecode
    if not use_bytecode:
        sys.dont_write_bytecode = True
    try:
        spec = importlib.util.spec_from_file_location("lspec_tool", tool)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        sys.argv = argv
        main = getattr(module, "main", None)
        if main is None:
            import runpy

            runpy.run_path(tool, run_name="__main__")
            return 0
        return main(argv)
    finally:
        if not use_bytecode:
            sys.dont_write_bytecode = previous


def _run_tool_or_exit(tool, tool_args):
    result = _run_tool(tool, tool_args)
    raise SystemExit(result)


def run(argv):
    if len(argv) < 8:
        print("lspec hook cache: bad hook invocation", file=sys.stderr)
        return 1
    mode = argv[0]
    root = argv[1]
    gitdir = argv[2]
    index = argv[3]
    objfmt = argv[4]
    blob = argv[5]
    pkg_tree = argv[6]
    head_tree = argv[7]
    tool_args = argv[8:]
    cwd = os.getcwd()
    sys.path[:] = [x for x in sys.path if x not in ("", cwd)]
    try:
        tool = _prepare(mode, root, gitdir, index, objfmt, blob, pkg_tree, head_tree)
    except CacheError as exc:
        print("lspec hook cache: %s" % (exc,), file=sys.stderr)
        return 1
    _run_tool_or_exit(tool, tool_args)
    return 0
