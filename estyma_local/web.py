"""The web UI on UI_PORT (default 8089): monitor, registers, heating
settings, saved settings per pellet batch, app settings and log downloads, plus the JSON API behind them.

Every page and API call is one entry in ``WebHandler.GET`` / ``POST``; the
HTML pages are in ``pages/``, their shared parts in layout.py; the log file
and events handlers are in web_logs.py and web_events.py. Runs in the server process on its own port,
never on the proxy port. Files are only served from directly inside LOG_DIR.

Login (auth.py): every page and API call needs a logged-in user, except
``/login`` and ``/api/health``. The admin may do everything; the viewer may
look but not change anything or download logs. Browsers get a session
cookie from ``/login``; scripts may send HTTP basic auth instead. The login
cannot be switched off (only unit tests start the UI without one, and then
it is read only). POST bodies must be JSON
and a cross-site ``Origin`` is refused, so other web pages cannot post to it.

Logs contain whatever the controller sends (device IDs, PINs, ...). Keep the
port on your LAN.
"""

from __future__ import annotations

import html
import json
import os
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import auth as A
from .batches import CURRENCY, KEEP, SnapshotError
from .controller import WriteError
from . import layout
from .web_events import EventsMixin
from .web_logs import LogFilesMixin
from .version import REVISION, VERSION, add_footer, footer_html

# Sent with every response: no framing, no MIME sniffing, no referrer to
# other sites.
SECURITY_HEADERS = [
    ("X-Content-Type-Options", "nosniff"),
    ("X-Frame-Options", "DENY"),
    ("Content-Security-Policy", "frame-ancestors 'none'"),
    ("Referrer-Policy", "same-origin"),
]
# The only POST a viewer may send (it only adds reads, changes nothing).
VIEWER_POSTS = {"/api/read-settings"}

STARTED = time.time()
PAGES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "pages")



class WebHandler(LogFilesMixin, EventsMixin, BaseHTTPRequestHandler):
    server_version = "estyma-web"
    security_headers = SECURITY_HEADERS
    log_dir: str
    authn = None        # auth.Auth; None only in unit tests (read only)
    trust_proxy = False # UI_TRUST_PROXY: client address from X-Forwarded-For
    user = None         # auth.User of this request
    monitor = None      # monitor.Monitor or None
    controller = None   # controller.Controller or None
    cloud = None        # cloud_monitor.CloudMonitor or None
    snapshots = None    # batches.SnapshotStore or None
    retention = None    # retention.LogRetention or None
    fallback = None     # cloud_fallback.CloudFallback or None
    raw_logs = None     # raw_logs.RawLogSetting or None
    fuel = None         # fuel_stats.FuelStats or None
    events = None       # events.EventLog or None
    burner = None       # burner_stats.BurnerStats or None

    def log_message(self, fmt, *args):
        pass

    # -- helpers ------------------------------------------------------------

    @property
    def auth(self) -> bool:
        """True if this request may change things (logged in as the admin)."""
        return self.authn is not None and self.user is not None and self.user.role == A.ADMIN

    def _client(self) -> str:
        addr = self.client_address[0]
        if self.trust_proxy:
            fwd = (self.headers.get("X-Forwarded-For") or "").split(",")[-1].strip()
            if fwd:
                return fwd
        return addr

    def _cookie(self) -> str | None:
        for part in (self.headers.get("Cookie") or "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == A.COOKIE and v:
                return v
        return None

    def _identify(self):
        if self.authn is None:
            return None
        return (self.authn.session(self._cookie())
                or self.authn.basic(self.headers.get("Authorization", ""), self._client()))

    def _https(self) -> bool:
        return (self.headers.get("X-Forwarded-Proto") or "").strip().lower() == "https"

    def _send(self, code: int, body: bytes, ctype: str, extra=()):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in [*SECURITY_HEADERS, *extra]:
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _redirect(self, where: str, extra=()) -> None:
        self._send(303, b"", "text/plain", [("Location", where), *extra])

    # -- routes -------------------------------------------------------------
    # path -> (method name, part it needs or None). Paths with a trailing
    # slash are served too. Every route needs the basic auth if it is set.

    GET = {
        "/": ("_home", None),
        "/logs": ("_index", None),
        "/registers": ("_registers_page", "monitor"),
        "/heating": ("_heating_page", "controller"),
        "/batches": ("_batches_page", "snapshots"),
        "/events": ("_events_page", "events"),
        "/settings": ("_app_settings_page", None),   # this app; the heating's are on /heating
        "/all.zip": ("_zip", None),
        "/api/monitor": ("_api_monitor", "monitor"),
        "/api/history": ("_api_history", "monitor"),
        "/api/registers": ("_api_registers", "monitor"),
        "/api/control": ("_api_control", "controller"),
        "/api/settings": ("_api_settings", "controller"),
        "/api/cloud": ("_api_cloud", "cloud"),
        "/api/snapshots": ("_api_snapshots", "snapshots"),
        "/api/log-retention": ("_api_retention", "retention"),
        "/api/cloud-fallback": ("_api_fallback", "fallback"),
        "/api/raw-logs": ("_api_raw_logs", "raw_logs"),
        "/api/fuel": ("_api_fuel", "fuel"),
        "/api/burner": ("_api_burner", "burner"),
        "/api/events": ("_api_events", "events"),
        "/api/events.csv": ("_api_events_csv", "events"),
    }
    # POST bodies are JSON. ``auth``: also needs UI_USER / UI_PASSWORD set
    # (value: what is refused without it, for the message).
    POST = {
        "/api/read-settings": ("_post_read_settings", "controller", None),
        "/api/delete-logs": ("_post_delete_logs", None, "deleting logs"),
        "/api/cloud": ("_post_cloud", "cloud", "switching cloud monitoring"),
        "/api/log-retention": ("_post_retention", "retention", "deleting logs"),
        "/api/cloud-fallback": ("_post_fallback", "fallback", "changing the cloud timeout"),
        "/api/raw-logs": ("_post_raw_logs", "raw_logs", "switching raw logs"),
        "/api/set": ("_post_set", "controller", "writes"),
        "/api/cancel": ("_post_cancel", "controller", "writes"),
        "/api/timer": ("_post_timer", "controller", "writes"),
        "/api/snapshots/save": ("_post_snapshot_save", "snapshots", None),
        "/api/snapshots/update": ("_post_snapshot_update", "snapshots", None),
        "/api/snapshots/delete": ("_post_snapshot_delete", "snapshots", "deleting saved settings"),
    }

    def _route(self, table: dict, path: str):
        if path != "/" and path.endswith("/"):
            path = path[:-1]
        entry = table.get(path)
        if entry is None or (entry[1] is not None and getattr(self, entry[1]) is None):
            return None
        return entry

    def _deny(self, path: str, query: str = "") -> bool:
        """Answer (and return True) when this GET needs a login it lacks."""
        if self.authn is None:
            return False
        self.user = self._identify()
        if self.user is None:
            if self.authn.locked_for(self._client()):
                self._json(429, {"ok": False, "message": "too many failed logins, try again later"})
            elif path.startswith(("/api/", "/files/")) or path == "/all.zip":
                self._json(401, {"ok": False, "message": "login required"})
            else:
                nxt = path + ("?" + query if query else "")
                self._redirect("/login?next=" + urllib.parse.quote(nxt, safe=""))
            return True
        if self.user.role != A.ADMIN and (path.startswith("/files/") or path == "/all.zip"):
            self._json(403, {"ok": False, "message": "read-only login: downloading logs needs the admin login"})
            return True
        return False

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        url = urllib.parse.urlsplit(self.path)
        if url.path == "/api/health":   # for Docker's HEALTHCHECK: no login, no details
            return self._health()
        if url.path in ("/login", "/login/"):
            return self._login_page(url.query)
        if url.path in ("/logout", "/logout/"):
            return self._logout()
        if self._deny(url.path, url.query):
            return
        if url.path.startswith("/files/"):
            return self._file(urllib.parse.unquote(url.path[len("/files/"):]))
        entry = self._route(self.GET, url.path)
        if entry is None:
            return self._send(404, b"not found\n", "text/plain")
        getattr(self, entry[0])(url.query)

    def _cross_site(self) -> bool:
        """A browser POST from another site (Origin not this host)."""
        origin = self.headers.get("Origin")
        if not origin:
            return False
        host = urllib.parse.urlsplit(origin).netloc.lower()
        mine = {(self.headers.get(h) or "").split(",")[0].strip().lower()
                for h in ("Host", "X-Forwarded-Host")}
        return host not in mine

    def do_POST(self):
        path = urllib.parse.urlsplit(self.path).path
        if self._cross_site():
            return self._json(403, {"ok": False, "message": "cross-site request refused"})
        if path in ("/api/login", "/api/login/"):
            req = self._read_json()
            return None if req is None else self._post_login(req)
        if self.authn is not None:
            self.user = self._identify()
            if self.user is None:
                return self._json(401, {"ok": False, "message": "login required"})
        entry = self._route(self.POST, path)
        if entry is None:
            return self._send(404, b"not found\n", "text/plain")
        name, _, needs_auth = entry
        if self.authn is not None and self.user.role != A.ADMIN and path.rstrip("/") not in VIEWER_POSTS:
            what = needs_auth or "changing this"
            return self._json(403, {"ok": False, "message": f"read-only login: {what} needs the admin login"})
        if needs_auth and self.authn is None:
            return self._json(403, {"ok": False, "message":
                                    f"{needs_auth} needs a login"})
        req = self._read_json()
        if req is not None:
            getattr(self, name)(req)

    def _read_json(self):
        # A JSON content type cannot be sent cross-site without a CORS
        # preflight, which we never answer: a simple CSRF guard.
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype != "application/json":
            self._json(415, {"ok": False, "message": "Content-Type must be application/json"})
            return None
        try:
            length = int(self.headers.get("Content-Length") or 0)
            req = json.loads(self.rfile.read(min(length, 65536)) or b"{}")
            if not isinstance(req, dict):
                raise ValueError
        except ValueError:
            self._json(400, {"ok": False, "message": "invalid JSON"})
            return None
        return req

    # -- login --------------------------------------------------------------

    @staticmethod
    def _safe_next(nxt: str) -> str:
        """Only local paths, never //host or a scheme (open redirect)."""
        if not nxt.startswith("/") or nxt.startswith("//") or "\\" in nxt or "://" in nxt:
            return "/"
        return nxt

    def _login_page(self, query: str):
        if self.authn is None:
            return self._redirect("/")
        nxt = self._safe_next(urllib.parse.parse_qs(query).get("next", ["/"])[0])
        if self._identify() is not None:
            return self._redirect(nxt)
        with open(os.path.join(PAGES, "login.html"), "rb") as fh:
            self._send(200, add_footer(fh.read()), "text/html; charset=utf-8")

    def _post_login(self, req):
        if self.authn is None:
            return self._json(409, {"ok": False, "message": "no login configured"})
        try:
            user = self.authn.attempt(str(req.get("user") or ""), str(req.get("password") or ""),
                                      self._client())
        except A.LoginError as exc:
            code = 429 if exc.retry_after else 401
            extra = [("Retry-After", str(int(exc.retry_after) + 1))] if exc.retry_after else []
            body = json.dumps({"ok": False, "message": str(exc)}).encode()
            return self._send(code, body, "application/json", extra)
        token = self.authn.login(user)
        cookie = (f"{A.COOKIE}={token}; Path=/; HttpOnly; SameSite=Strict; "
                  f"Max-Age={int(self.authn.session_seconds)}" + ("; Secure" if self._https() else ""))
        print(f"web UI: {user.name} ({user.role}) logged in from {self._client()}", flush=True)
        body = json.dumps({"ok": True, "role": user.role,
                           "next": self._safe_next(str(req.get("next") or "/"))}).encode()
        self._send(200, body, "application/json", [("Set-Cookie", cookie)])

    def _logout(self):
        if self.authn is not None:
            self.authn.logout(self._cookie())
        self._redirect("/login" if self.authn is not None else "/",
                       [("Set-Cookie", f"{A.COOKIE}=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0")])

    def _footer(self) -> str:
        """Version footer, plus who is logged in and a log out link."""
        foot = footer_html()
        if self.authn is None or self.user is None:
            return foot
        role = "" if self.user.role == A.ADMIN else ' <span data-ro="1">(read only)</span>'
        who = (f' · <span data-user>{html.escape(self.user.name)}</span>{role}'
               ' · <a href="/logout" data-logout style="color:inherit">Log out</a>'
               '<script>(function(){var l="";try{l=localStorage.getItem("estyma-lang")||"";}catch(e){}'
               'if(!l)l=String((navigator.languages||[navigator.language||"en"])[0]).slice(0,2).toLowerCase();'
               'if(l!=="de")return;var a=document.querySelector("[data-logout]");if(a)a.textContent="Abmelden";'
               'var r=document.querySelector("[data-ro]");if(r)r.textContent="(nur lesen)";})();</script>')
        return foot.replace("</footer>", who + "</footer>")

    def _json(self, code: int, obj) -> None:
        self._send(code, json.dumps(obj, separators=(",", ":")).encode(), "application/json")

    def _with_auth(self, snap: dict) -> dict:
        snap["ui_auth"] = self.auth
        snap["ui_role"] = None if self.user is None else self.user.role
        snap["ui_login"] = self.authn is not None
        return snap

    # -- GET handlers -------------------------------------------------------

    def _home(self, _query):
        return self._page("monitor.html", "/") if self.monitor else self._index()

    def _registers_page(self, _query):
        self._page("registers.html", "/registers")

    def _heating_page(self, _query):
        self._page("settings.html", "/heating")

    def _batches_page(self, _query):
        self._page("batches.html", "/batches")

    def _events_page(self, _query):
        self._page("events.html", "/events")

    def _app_settings_page(self, _query):
        self._page("app_settings.html", "/settings")

    def _api_monitor(self, query: str):
        try:
            hours = float(urllib.parse.parse_qs(query).get("hours", ["24"])[0])
        except ValueError:
            hours = 24
        hours = min(max(hours, 0.1), 24 * 30)
        self._json(200, self.monitor.snapshot(hours))

    MAX_RANGE_S = 366 * 86400

    def _api_history(self, query: str):
        """Chart history of a custom range: ?from=&to= in Unix seconds."""
        q = urllib.parse.parse_qs(query)
        try:
            since = float(q["from"][0])
            until = float(q.get("to", [time.time()])[0])
        except (KeyError, ValueError):
            return self._json(400, {"error": "from and to must be Unix times"})
        if not until > since:
            return self._json(400, {"error": "the end must be after the start"})
        if until - since > self.MAX_RANGE_S:
            return self._json(400, {"error": "at most 366 days at once"})
        self._json(200, self.monitor.range_history(since, until))

    def _api_registers(self, _query):
        self._json(200, {"now": time.time(), "loading": self.monitor.loading,
                         "registers": self.monitor.registers.snapshot()})

    def _api_control(self, _query):
        self._json(200, self._with_auth(self.controller.snapshot()))

    def _api_settings(self, _query):
        snap = self._with_auth(self.controller.settings_snapshot())
        # the last pellet batch save, so the page can mark what changed since,
        snap["last_save"] = self.snapshots.latest() if self.snapshots is not None else None
        # and every save whose settings all equal the current ones
        snap["matching_saves"] = self.snapshots.matching(snap) if self.snapshots is not None else []
        self._json(200, snap)

    def _api_cloud(self, _query):
        self._json(200, self._with_auth(self.cloud.status()))

    def _api_retention(self, _query):
        self._json(200, self._with_auth(self.retention.status()))

    def _api_fallback(self, _query):
        self._json(200, self._with_auth(self.fallback.status()))

    def _api_raw_logs(self, _query):
        st = self.raw_logs.status()
        if self.monitor is not None and self.monitor.store is not None:
            st["history"] = self.monitor.store.status()
        self._json(200, self._with_auth(st))

    def _api_burner(self, query: str):
        from .fuel_stats import PERIODS
        q = urllib.parse.parse_qs(query)
        period = q.get("period", ["day"])[0]
        if period not in PERIODS:
            return self._json(400, {"ok": False, "message": f"period must be one of {', '.join(PERIODS)}"})
        try:
            count = int(q.get("count", ["0"])[0]) or None
        except ValueError:
            count = None
        self._json(200, self.burner.snapshot(period, count))

    def _api_fuel(self, query: str):
        from .fuel_stats import PERIODS, calorific_value
        q = urllib.parse.parse_qs(query)
        period = q.get("period", ["day"])[0]
        if period not in PERIODS:
            return self._json(400, {"ok": False, "message": f"period must be one of {', '.join(PERIODS)}"})
        try:
            count = int(q.get("count", ["0"])[0]) or None
        except ValueError:
            count = None
        self._json(200, self.fuel.snapshot(period, count,
                                           kwh_per_kg=calorific_value(self.controller)))

    def _api_snapshots(self, _query):
        self._json(200, {"ui_auth": self.auth, "ui_login": self.authn is not None,
                         "ui_role": None if self.user is None else self.user.role,
                         "can_save": self.controller is not None and (self.authn is None or self.auth),
                         "suppliers": self.snapshots.suppliers(), "snapshots": self.snapshots.list(),
                         "currency": CURRENCY})

    def _health(self):
        out = {"ok": True, "version": VERSION, "revision": REVISION,
               "uptime_s": round(time.time() - STARTED)}
        if self.controller is not None:
            last = self.controller.last_report
            out["mode"] = self.controller.mode
            out["last_report_age_s"] = None if last is None else round(time.time() - last)
        self._json(200, out)

    # -- POST handlers ------------------------------------------------------

    def _post_read_settings(self, _req):  # only adds reads, changes nothing
        res = self.controller.request_settings_read()
        self._json(200 if res["ok"] else 409, res)

    def _post_delete_logs(self, req):
        self._delete_logs(req.get("names"))

    def _post_cloud(self, req):
        if not isinstance(req.get("enabled"), bool):
            return self._json(400, {"ok": False, "message": "enabled must be true or false"})
        try:
            st = self.cloud.set_enabled(req["enabled"])
        except ValueError as exc:
            return self._json(409, {"ok": False, "message": str(exc)})
        st["ui_auth"] = True
        self._json(200, {"ok": True, **st})

    def _post_retention(self, req):
        if not isinstance(req.get("enabled"), bool):
            return self._json(400, {"ok": False, "message": "enabled must be true or false"})
        try:
            st = self.retention.configure(req["enabled"], req.get("days"))
        except ValueError as exc:
            return self._json(400, {"ok": False, "message": str(exc)})
        st["ui_auth"] = True
        self._json(200, {"ok": True, **st})

    def _post_raw_logs(self, req):
        try:
            st = self.raw_logs.configure(req.get("enabled"))
        except ValueError as exc:
            return self._json(400, {"ok": False, "message": str(exc)})
        st["ui_auth"] = True
        self._json(200, {"ok": True, **st})

    def _post_fallback(self, req):
        try:
            st = self.fallback.configure(req.get("seconds"))
        except ValueError as exc:
            return self._json(400, {"ok": False, "message": str(exc)})
        st["ui_auth"] = True
        self._json(200, {"ok": True, **st})

    def _post_cancel(self, req):
        ok = self.controller.cancel_write(str(req.get("key", "")), source="web")
        self._json(200, {"ok": ok, "message": "cancelled" if ok else "nothing pending"})

    def _post_set(self, req):
        try:
            res = self.controller.request_write(str(req.get("key", "")), req.get("value"), source="web")
        except WriteError as exc:
            return self._json(409, {"ok": False, "message": str(exc)})
        self._json(200, {"ok": True, **res})

    def _post_timer(self, req):
        try:
            res = self.controller.request_timer(req.get("days"), source="web")
        except WriteError as exc:
            return self._json(409, {"ok": False, "message": str(exc)})
        self._json(200, {"ok": True, **res})

    def _post_snapshot_save(self, req):
        if self.controller is None:
            return self._json(409, {"ok": False, "message": "no controller"})
        try:
            snap = self.snapshots.add(self.controller.settings_snapshot(), req.get("supplier"),
                                      req.get("date"), req.get("comment"), req.get("price"))
        except SnapshotError as exc:
            return self._json(409, {"ok": False, "message": str(exc)})
        self._json(200, {"ok": True, "message": "saved", "snapshot": snap})

    def _post_snapshot_update(self, req):
        try:
            snap = self.snapshots.update(str(req.get("id", "")), req.get("supplier"),
                                         req.get("date"), req.get("comment"),
                                         req["price"] if "price" in req else KEEP)
        except KeyError:
            return self._json(404, {"ok": False, "message": "no such snapshot"})
        except SnapshotError as exc:
            return self._json(409, {"ok": False, "message": str(exc)})
        self._json(200, {"ok": True, "message": "saved", "snapshot": snap})

    def _post_snapshot_delete(self, req):
        try:
            self.snapshots.delete(str(req.get("id", "")))
        except KeyError:
            return self._json(404, {"ok": False, "message": "no such snapshot"})
        except SnapshotError as exc:
            return self._json(409, {"ok": False, "message": str(exc)})
        self._json(200, {"ok": True, "message": "deleted"})

    # -- pages and files ----------------------------------------------------

    def _page(self, name: str, current: str):
        body = layout.render_file(name, current)
        self._send(200, add_footer(body, self._footer()), "text/html; charset=utf-8")

def start_web(host: str, port: int, log_dir: str,
              user: str | None = None, password: str | None = None,
              monitor=None, controller=None, cloud=None, retention=None,
              snapshots=None, fallback=None, raw_logs=None, fuel=None, burner=None,
              events=None, authn=None, trust_proxy: bool = False,
              no_login_for_tests: bool = False) -> ThreadingHTTPServer:
    """Start the UI in a background thread and return the server. Without
    ``snapshots`` a store in ``log_dir`` is made when there is a controller.

    ``authn``: an auth.Auth (app.py builds it from the configuration). For
    tests, ``user``/``password`` alone make a single admin. The login is
    required: only ``no_login_for_tests=True`` starts an open, read-only UI."""
    if authn is None and user and password:
        authn = A.Auth([A.User(user, password, A.ADMIN)])
    if authn is None and not no_login_for_tests:
        raise ValueError("the web UI needs a login (auth.Auth or user and password)")
    if snapshots is None and controller is not None:
        from .batches import SnapshotStore
        snapshots = SnapshotStore(log_dir)
    if fuel is not None and snapshots is not None and getattr(fuel, "prices", 1) is None:
        fuel.prices = snapshots.prices      # batch prices for the fuel cost
    handler = type("Handler", (WebHandler,), {"log_dir": os.path.abspath(log_dir), "authn": authn,
                                                "trust_proxy": trust_proxy,
                                                "monitor": monitor, "controller": controller,
                                                "cloud": cloud, "retention": retention,
                                                "fallback": fallback, "raw_logs": raw_logs,
                                                "snapshots": snapshots, "fuel": fuel,
                                                "burner": burner, "events": events})
    server = ThreadingHTTPServer((host, port), handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, name="web", daemon=True).start()
    return server
