# Part of lspec (github.com/claybford/live-spec). Copyright (c) 2026 Clayton Ford.
# MIT License; the full notice heads lspec.py.
# lspec hook launcher: choose the Python command with shell built-ins only.
# Native Windows runs standard Python as `python`; Python 3 from python.org
# provides no working `python3` (a Microsoft Store app-execution alias may
# answer, then fail). POSIX keeps python3. LSPEC_PYTHON overrides both.
lspec_python() {
    if [ -n "${LSPEC_PYTHON:-}" ]; then
        printf '%s\n' "$LSPEC_PYTHON"
    elif [ "${OS:-}" = "Windows_NT" ]; then
        printf '%s\n' python
    else
        printf '%s\n' python3
    fi
}
