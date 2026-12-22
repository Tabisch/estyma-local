"""Log files part of the web UI: the /logs page, downloads and deleting.

Mixed into ``web.WebHandler``; uses its ``_send``, ``_json``, ``_footer``,
``auth`` and ``log_dir``. Only plain files directly inside LOG_DIR are
listed or served; only ``.jsonl`` / ``.jsonl.gz`` logs can be deleted.
"""

from __future__ import annotations

import html
import io
import os
import urllib.parse
import zipfile
from datetime import datetime

from . import layout
from .version import add_footer


def human_size(n: int) -> str:
    size = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{n} B"


def is_log(name: str) -> bool:
    """A log file the page may delete: .jsonl, or a packed .jsonl.gz."""
    return name.endswith((".jsonl", ".jsonl.gz"))


class LogFilesMixin:
    def _files(self):
        try:
            names = os.listdir(self.log_dir)
        except FileNotFoundError:
            return []
        out = []
        for name in names:
            path = os.path.join(self.log_dir, name)
            if os.path.isfile(path) and not name.startswith("."):
                st = os.stat(path)
                out.append((name, st.st_size, st.st_mtime))
        return sorted(out, key=lambda f: f[2], reverse=True)

    def _index(self, _query=None):
        files = self._files()
        link = self.authn is None or self.auth   # the viewer may not download logs
        rows = "".join(
            (f'<tr><td><a href="/files/{urllib.parse.quote(n)}">{html.escape(n)}</a></td>' if link
             else f'<tr><td>{html.escape(n)}</td>')
            + f'<td class="num">{human_size(s)}</td>'
            f'<td>{datetime.fromtimestamp(m):%Y-%m-%d %H:%M:%S}</td>'
            f'<td>{self._del_button(n)}</td></tr>'
            for n, s, m in files
        ) or '<tr><td colspan="4" class="muted" data-i18n="nologs">No logs yet.</td></tr>'
        deletable = any(is_log(n) for n, _, _ in files)
        fill = {
            "delall": ('<button class="delall" data-i18n="delall"%s>Delete all logs</button>'
                       % ("" if self.auth else " disabled")) if deletable else "",
            "delnote": ('' if self.auth or not deletable else
                        '<span data-i18n="needauth">Log in as the admin to delete files.</span>'),
            "count": str(len(files)),
            "total": human_size(sum(s for _, s, _ in files)),
            "logdir": html.escape(self.log_dir),
            "zip_link": ('<a class="button" href="/all.zip" data-i18n="zip">Download all (zip)</a>'
                         if files and (self.authn is None or self.auth) else ""),
            "rows": rows,
        }
        page = layout.render(layout.read_page("logs.html"), "/logs")
        for key, value in fill.items():
            page = page.replace(f"@@{key}@@", value)
        body = page.encode()
        self._send(200, add_footer(body, self._footer()), "text/html; charset=utf-8")

    def _del_button(self, name: str) -> str:
        if not is_log(name):
            return ""  # e.g. state.json is the server's state, not a log
        dis = "" if self.auth else " disabled"
        return (f'<button class="del" data-del="{html.escape(name, quote=True)}" '
                f'data-i18n="del"{dis}>Delete</button>')

    def _delete_logs(self, names) -> None:
        if not isinstance(names, list) or not names:
            return self._json(400, {"ok": False, "message": "names must be a non-empty list"})
        existing = {n for n, _, _ in self._files()}
        deleted, errors = [], []
        for name in names:
            name = str(name)
            # Only .jsonl(.gz) files directly inside LOG_DIR, never state.json etc.
            if (not is_log(name) or "/" in name or "\\" in name
                    or name.startswith(".") or name not in existing):
                errors.append(f"{name}: not a log file")
                continue
            try:
                os.remove(os.path.join(self.log_dir, name))
                deleted.append(name)
            except OSError as exc:
                errors.append(f"{name}: {exc.strerror}")
        if deleted:
            print(f"web UI: deleted {', '.join(deleted)}", flush=True)
        self._json(200 if not errors else 409,
                   {"ok": not errors, "deleted": deleted, "message": "; ".join(errors) or "deleted"})

    def _file(self, name: str):
        # Only plain file names directly inside LOG_DIR.
        if not name or "/" in name or "\\" in name or name.startswith("."):
            return self._send(404, b"not found\n", "text/plain")
        path = os.path.join(self.log_dir, name)
        if not os.path.isfile(path):
            return self._send(404, b"not found\n", "text/plain")
        size = os.path.getsize(path)
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(size))
        self.send_header("Content-Disposition", f'attachment; filename="{name}"')
        self.send_header("Cache-Control", "no-store")
        for k, v in self.security_headers:
            self.send_header(k, v)
        self.end_headers()
        if self.command == "HEAD":
            return
        with open(path, "rb") as fh:
            # Files may still be growing; send exactly the advertised size.
            remaining = size
            while remaining > 0:
                chunk = fh.read(min(65536, remaining))
                if not chunk:
                    break
                self.wfile.write(chunk)
                remaining -= len(chunk)

    def _zip(self, _query=None):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for name, _, _ in self._files():
                zf.write(os.path.join(self.log_dir, name), arcname=name)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        self._send(200, buf.getvalue(), "application/zip",
                   [("Content-Disposition", f'attachment; filename="estyma-logs-{stamp}.zip"')])
