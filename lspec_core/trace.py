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
"""Opt-in subprocess tracing for a Living Specification.

Wraps subprocess.run and subprocess.call when LSPEC_SUBPROCESS_TRACE names a
destination directory, appending one credential-scrubbed JSON record per call.
Tracing is off by default and bookkeeping failures never reach the caller.
Standard library only; this module must not import lspec_core.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
from datetime import datetime, timezone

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
    and reproduces the original result, exception and streams exactly. When
    tracing is enabled, create this process's (empty) trace file at install so
    a process that launches no subprocess still leaves its marker."""
    if _trace_enabled():
        try:
            path = _trace_path()
            if path:
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
                os.close(fd)
        except Exception:
            pass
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
