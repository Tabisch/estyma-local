"""Events part of the web UI: /api/events and its CSV download.

Mixed into ``web.WebHandler``; uses its ``events`` (events.EventLog),
``_send`` and ``_json``.
"""

from __future__ import annotations

import csv
import io
import time
import urllib.parse
from datetime import datetime, timezone

from . import catalog as C
from .writable import WRITABLE


def describe_write(row: dict) -> dict:
    """Write log row + label and the values as text, for the events page."""
    w = WRITABLE.get(row.get("key"))
    out = dict(row)
    if w is not None:
        out["label"], out["label_de"] = w.label, w.label_de or w.label
        for k in ("value", "old"):
            v = row.get(k)
            out[k + "_text"] = w.fmt(v) if isinstance(v, int) else (None if v is None else str(v))
        return out
    reg = C.BY_REG.get(row.get("reg")) if row.get("key") != "clock" else None
    if reg is not None:
        out["label"], out["label_de"] = reg.label, reg.label_de
    for k in ("value", "old"):
        v = row.get(k)
        out[k + "_text"] = None if v is None else str(v)
    return out


class EventsMixin:
    def _event_rows(self, query: str):
        """(kind, rows) for /api/events and its CSV, from the query string."""
        q = urllib.parse.parse_qs(query)
        one = lambda k: (q.get(k) or [""])[0].strip() or None  # noqa: E731
        try:
            since = float(one("since") or 0)
            limit = int(one("limit") or 1000)
        except ValueError:
            raise ValueError("since and limit must be numbers")
        kind = one("kind") or "writes"
        if kind == "alarms":
            code = one("code")
            return kind, self.events.alarms(since, int(code) if code and code.isdigit() else None, limit)
        if kind != "writes":
            raise ValueError("kind must be writes or alarms")
        rows = self.events.writes(since, source=one("source"), event=one("event"), key=one("key"),
                                  limit=limit)
        return kind, [describe_write(r) for r in rows]

    def _api_events(self, query: str):
        try:
            kind, rows = self._event_rows(query)
        except ValueError as exc:
            return self._json(400, {"ok": False, "message": str(exc)})
        self._json(200, {"now": time.time(), "kind": kind, "rows": rows,
                         "status": self.events.status()})

    def _api_events_csv(self, query: str):
        try:
            kind, rows = self._event_rows(query)
        except ValueError as exc:
            return self._json(400, {"ok": False, "message": str(exc)})
        utc = lambda t: "" if t in (None, 0) else datetime.fromtimestamp(t, timezone.utc).replace(tzinfo=None).isoformat(sep=" ", timespec="seconds")  # noqa: E731
        buf = io.StringIO()
        out = csv.writer(buf)
        if kind == "alarms":
            out.writerow(["start (controller clock)", "code", "text", "state",
                          "acknowledged (controller clock)", "first seen (UTC)", "cleared seen (UTC)"])
            for r in rows:
                out.writerow([utc(r["start"]), r["code"], r["text"] or "", r["state"] or "",
                              utc(r["end"]), utc(r["first_seen"]), utc(r["cleared_seen"])])
        else:
            out.writerow(["time (UTC)", "event", "source", "setting", "register", "value", "old",
                          "mode", "details"])
            for r in rows:
                reg = f"{r['reg']},{r['idx']}" if r.get("reg") is not None else ""
                out.writerow([utc(r["t"]), r["event"], r.get("source") or "", r.get("label") or r["key"],
                              reg, r.get("value_text") or "", r.get("old_text") or "",
                              r.get("mode") or "", r.get("reason") or ""])
        name = f"estyma-{kind}-{datetime.now():%Y-%m-%d}.csv"
        self._send(200, buf.getvalue().encode("utf-8"), "text/csv; charset=utf-8",
                   [("Content-Disposition", f'attachment; filename="{name}"')])
