"""Small JSON state files in LOG_DIR (settings switches, sessions, state).

``write_json`` writes atomically: to ``<path>.tmp`` first, then renamed over
the old file, so a crash or a full disk never leaves a half-written file.
Errors (``OSError``) go to the caller, which decides whether to log them.
"""

from __future__ import annotations

import json
import os


def read_json(path: str):
    """The parsed file. Raises ``OSError`` (e.g. missing) or ``ValueError`` (bad JSON)."""
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def write_json(path: str, data, *, private: bool = False, **dump_kw) -> None:
    """Write ``data`` atomically; ``private`` = readable by the owner only (0600).
    ``dump_kw`` goes to ``json.dump`` (e.g. ``indent``, ``separators``)."""
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = path + ".tmp"
    if private:
        fh = os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8")
    else:
        fh = open(tmp, "w", encoding="utf-8")
    with fh:
        json.dump(data, fh, **dump_kw)
    os.replace(tmp, path)
