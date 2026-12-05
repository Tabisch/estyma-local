"""Event log: every register write and every alarm, kept in history.sqlite3.

Two tables next to the register history (history.py):

* ``writes``: one row per write event. Local writes (web UI, Home Assistant)
  log ``requested``, ``sent``, ``confirmed`` / ``failed`` and the like, see
  ``controller.Controller._audit``. Writes the cloud puts into its replies are
  logged with ``source = "cloud"`` (``sent``, then ``confirmed`` once the
  controller reports the value), and a setting that changed without any
  write we know of (someone at the boiler's display) with
  ``source = "controller"`` and event ``changed``.
* ``alarms``: one row per alarm of the controller's alarm list, keyed by its
  start time and code, with the acknowledge time once it is set. Times in
  ``start`` / ``end`` come from the controller's clock (local time stored as
  if it were UTC), ``first_seen`` / ``cleared_seen`` from this server.

Nothing is ever deleted from either table; both grow by a few rows a day.
"""

from __future__ import annotations

import json
import threading

from . import catalog as C
from .history import report_of

SCHEMA = """
CREATE TABLE IF NOT EXISTS writes (
    id INTEGER PRIMARY KEY, t REAL NOT NULL, event TEXT NOT NULL, key TEXT,
    reg INTEGER, idx INTEGER, value, old, source TEXT, mode TEXT, extra TEXT
);
CREATE INDEX IF NOT EXISTS writes_t ON writes (t);
CREATE TABLE IF NOT EXISTS alarms (
    start INTEGER NOT NULL, code INTEGER NOT NULL, slot INTEGER, state TEXT,
    end INTEGER, first_seen REAL, last_seen REAL, cleared_seen REAL,
    PRIMARY KEY (start, code)
);
"""

WRITE_COLS = ("id", "t", "event", "key", "reg", "idx", "value", "old", "source", "mode", "extra")
ALARM_COLS = ("start", "code", "slot", "state", "end", "first_seen", "last_seen", "cleared_seen")
MAX_ROWS = 5000


class EventLog:
    def __init__(self, store) -> None:
        self.store = store            # history.HistoryStore (shares its database)
        store.script(SCHEMA)
        self._lock = threading.Lock()
        self._alarms: dict = {}       # (start, code) -> [state, end]
        self._candidates: dict = {}   # (start, code) -> slot info seen once
        for start, code, state, end in store.query(
                "SELECT start, code, state, end FROM alarms ORDER BY start DESC LIMIT 100"):
            self._alarms[(start, code)] = [state, end]
        self.last_error = None

    # -- writes -------------------------------------------------------------

    def record_write(self, ts: float, rec: dict) -> None:
        """Store one audit record of the controller (see Controller._audit)."""
        reg = idx = None
        if rec.get("register"):
            try:
                reg, idx = (int(x) for x in str(rec["register"]).split(","))
            except ValueError:
                pass
        skip = {"time", "event", "key", "register", "value", "old", "source", "mode"}
        extra = {k: v for k, v in rec.items() if k not in skip}
        self.store.execute(
            "INSERT INTO writes (t, event, key, reg, idx, value, old, source, mode, extra) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (ts, rec.get("event"), rec.get("key"), reg, idx, _cell(rec.get("value")),
             _cell(rec.get("old")), rec.get("source"), rec.get("mode"),
             json.dumps(extra, ensure_ascii=False, default=str) if extra else None))

    def writes(self, since: float = 0, until: float | None = None, source: str | None = None,
               event: str | None = None, key: str | None = None, limit: int = 1000) -> list[dict]:
        """Write events, newest first."""
        sql = "SELECT * FROM writes WHERE t >= ? AND t < ?"
        args: list = [since, until if until is not None else 2**62]
        for col, val in (("source", source), ("event", event), ("key", key)):
            if val:
                sql += f" AND {col} = ?"
                args.append(val)
        sql += " ORDER BY t DESC, id DESC LIMIT ?"
        args.append(max(1, min(int(limit), MAX_ROWS)))
        out = []
        for row in self.store.query(sql, args):
            d = dict(zip(WRITE_COLS, row))
            extra = d.pop("extra")
            if extra:
                try:
                    d.update({k: v for k, v in json.loads(extra).items() if k not in d})
                except ValueError:
                    pass
            out.append(d)
        return out

    # -- alarms -------------------------------------------------------------

    def ingest(self, rec: dict) -> None:
        """ExchangeLog listener: track the alarms in a logged report."""
        try:
            got = report_of(rec)
            if got:
                self.observe(*got)
            self.last_error = None
        except Exception as exc:  # never break the proxy because of the log
            if self.last_error is None:
                print(f"event log: {type(exc).__name__}: {exc}", flush=True)
            self.last_error = f"{type(exc).__name__}: {exc}"

    def observe(self, ts: float, regs: dict) -> list[str]:
        """Update the alarm table from one report; returns what happened
        ("new", "cleared", "state") for the tests and the log."""
        from .monitor import decode_alarms
        slots, _ = decode_alarms(regs, ts)
        done = []
        with self._lock:
            seen = set()
            for slot, part in slots.items():
                if "code" not in part or not part.get("start"):
                    continue
                key = (part["start"], part["code"])
                seen.add(key)
                state, end = part.get("state"), part.get("end")
                known = self._alarms.get(key)
                if known is None:
                    # A new alarm counts once two reports agree, so one
                    # corrupted read does not invent one.
                    if self._candidates.get(key) != slot:
                        self._candidates[key] = slot
                        continue
                    del self._candidates[key]
                    self._alarms[key] = [state, end]
                    self.store.execute(
                        "INSERT OR IGNORE INTO alarms VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                        (key[0], key[1], slot, state, end, ts, ts, ts if end else None))
                    print(f"alarm {key[1]} ({C.ALARM_TEXT.get(key[1], 'unknown')}) "
                          f"{state}, started {key[0]}", flush=True)
                    done.append("new")
                    continue
                cleared = bool(end) and not known[1]
                if state == known[0] and (end is None or end == known[1]):
                    self.store.execute("UPDATE alarms SET last_seen = ? WHERE start = ? AND code = ?",
                                       (ts, *key))
                    continue
                known[0] = state or known[0]
                if end is not None:
                    known[1] = end
                self.store.execute(
                    "UPDATE alarms SET state = ?, end = ?, slot = ?, last_seen = ?, "
                    "cleared_seen = COALESCE(cleared_seen, ?) WHERE start = ? AND code = ?",
                    (known[0], known[1], slot, ts, ts if cleared else None, *key))
                done.append("cleared" if cleared else "state")
            for key in [k for k in self._candidates if k not in seen]:
                del self._candidates[key]
        return done

    def alarms(self, since: float = 0, code: int | None = None, limit: int = 1000) -> list[dict]:
        """Alarms by start time, newest first (``since`` on the server clock)."""
        sql = "SELECT * FROM alarms WHERE COALESCE(last_seen, first_seen) >= ?"
        args: list = [since]
        if code is not None:
            sql += " AND code = ?"
            args.append(code)
        sql += " ORDER BY start DESC LIMIT ?"
        args.append(max(1, min(int(limit), MAX_ROWS)))
        out = []
        for row in self.store.query(sql, args):
            d = dict(zip(ALARM_COLS, row))
            d["text"] = C.ALARM_TEXT.get(d["code"])
            d["active"] = d["state"] in ("active", "resetting") and not d["end"]
            out.append(d)
        return out

    def status(self) -> dict:
        (w,), = self.store.query("SELECT count(*) FROM writes")
        (a,), = self.store.query("SELECT count(*) FROM alarms")
        return {"writes": w, "alarms": a, "error": self.last_error}


def _cell(v):
    """Values go into SQLite as numbers or text."""
    if v is None or isinstance(v, (int, float, str)):
        return v
    return json.dumps(v, ensure_ascii=False, default=str)
