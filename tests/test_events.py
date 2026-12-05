"""Write and alarm log (events.py) and its wiring in the controller and web UI."""

import json
import os
import tempfile
import unittest
import urllib.request

from fixtures import cloud_reply, report

from estyma_local.controller import Controller
from estyma_local.events import EventLog
from estyma_local.history import HistoryStore
from estyma_local.web import start_web

T0 = 1_800_000_000


class Clock:
    def __init__(self):
        self.t = float(T0)

    def __call__(self):
        return self.t


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.store = HistoryStore(self.dir)
        self.addCleanup(self.store.close)
        self.events = EventLog(self.store)
        self.clock = Clock()

    def controller(self, mode="hybrid"):
        return Controller(mode, self.dir, writes_enabled=True, allow_power_writes=True,
                          clock=self.clock, events=self.events)

    def results(self, **kw):
        return [(r["event"], r["key"], r.get("value"), r.get("source"))
                for r in reversed(self.events.writes(**kw))]


class LocalWriteTest(Base):
    def test_write_flow_goes_to_database_not_jsonl(self):
        c = self.controller()
        c.observe_report(report())
        c.request_write("boiler_target", 61)
        c.next_writes(local_reply=False)
        self.clock.t += 20
        c.observe_report(report(r8195_1=61))
        self.clock.t += 20
        c.observe_report(report(r8195_1=61))
        self.assertEqual(self.results(), [("requested", "boiler_target", 61, "web"),
                                          ("sent", "boiler_target", 61, "web"),
                                          ("confirmed", "boiler_target", 61, "web")])
        row = self.events.writes()[0]
        self.assertEqual((row["reg"], row["idx"], row["old"], row["polls"]), (8195, 1, 60, 1))
        self.assertFalse([f for f in os.listdir(self.dir) if f.startswith("writes-")])

    def test_jsonl_copy_follows_raw_log_switch(self):
        from estyma_local.raw_logs import RawLogSetting
        raw = RawLogSetting(self.dir, environ={})
        c = Controller("hybrid", self.dir, writes_enabled=True, clock=self.clock,
                       events=self.events, raw_logs=raw)
        c.observe_report(report())
        c.request_write("boiler_target", 61)
        files = lambda: [f for f in os.listdir(self.dir) if f.startswith("writes-")]  # noqa: E731
        self.assertEqual(files(), [])
        raw.configure(True)
        self.clock.t += 30
        c.request_write("boiler_target", 62)
        self.assertEqual(len(files()), 1)
        self.assertEqual(len(self.events.writes()), 3)   # the database has all of them

    def test_recent_survives_restart(self):
        c = self.controller()
        c.observe_report(report())
        c.request_write("boiler_target", 62)
        c2 = self.controller()
        self.assertEqual([(r["event"], r["value"], r["register"]) for r in c2.recent],
                         [("requested", 62, "8195,1")])

    def test_rejected_is_logged(self):
        c = self.controller(mode="proxy")
        c.observe_report(report())
        with self.assertRaises(Exception):
            c.request_write("boiler_target", 61)
        self.assertEqual(self.results()[0][0], "rejected")


class CloudWriteTest(Base):
    def test_cloud_write_logged_once_then_confirmed(self):
        c = self.controller(mode="proxy")
        c.observe_report(report())
        for _ in range(3):   # the cloud repeats it until the controller reports it
            c.observe_cloud_reply(cloud_reply([(8195, 1, 63)]))
            self.clock.t += 20
            c.observe_report(report())
        c.observe_cloud_reply(cloud_reply([(8195, 1, 63)]))
        self.clock.t += 20
        c.observe_report(report(r8195_1=63))
        self.clock.t += 20
        c.observe_report(report(r8195_1=63))
        c.observe_cloud_reply(cloud_reply([(8195, 1, 63)]))   # late repeat: nothing new
        self.assertEqual(self.results(), [("sent", "boiler_target", 63, "cloud"),
                                          ("confirmed", "boiler_target", 63, "cloud")])
        self.assertEqual(self.events.writes()[0]["polls"], 4)

    def test_unchanged_timer_days_are_not_logged(self):
        c = self.controller(mode="proxy")
        c.observe_report(report(r8486_1=0xFF00, r8490_1=0xFF00))
        c.observe_cloud_reply(cloud_reply([(8490, 1, 0xFF00), (8486, 1, 0xF000)]))
        self.assertEqual(self.results(), [("sent", "co1_timer_mon", 0xF000, "cloud")])
        self.assertEqual(self.events.writes()[0]["old"], 0xFF00)

    def test_clock_sync_logged_but_not_tracked(self):
        c = self.controller(mode="proxy")
        c.observe_cloud_reply(cloud_reply([(8549, 1, T0 + 3600)]))
        c.observe_cloud_reply(cloud_reply([(8549, 1, T0 + 3620)]))
        self.assertEqual(self.results(), [("sent", "clock", T0 + 3600, "cloud")])
        self.assertEqual(c.cloud_pending, {})

    def test_unconfirmed_cloud_write_fails_after_timeout(self):
        c = self.controller(mode="proxy")
        c.observe_report(report())
        c.observe_cloud_reply(cloud_reply([(8195, 1, 63)]))
        self.clock.t += 700
        c.observe_report(report())
        self.assertEqual([r[0] for r in self.results()], ["sent", "failed"])


class ChangedAtBoilerTest(Base):
    def test_change_without_write_is_logged_once_two_reports_agree(self):
        c = self.controller(mode="proxy")
        c.observe_report(report())
        c.observe_report(report(r8195_1=66))
        self.assertEqual(self.results(), [])
        c.observe_report(report(r8195_1=66))
        c.observe_report(report(r8195_1=66))
        self.assertEqual(self.results(), [("changed", "boiler_target", 66, "controller")])
        self.assertEqual(self.events.writes()[0]["old"], 60)

    def test_one_odd_report_is_ignored(self):
        c = self.controller(mode="proxy")
        c.observe_report(report())
        c.observe_report(report(r8195_1=70))
        c.observe_report(report())
        c.observe_report(report())
        self.assertEqual(self.results(), [])

    def test_local_write_is_not_also_a_change(self):
        c = self.controller()
        c.observe_report(report())
        c.request_write("boiler_target", 61)
        c.next_writes(local_reply=False)
        for _ in range(3):
            c.observe_report(report(r8195_1=61))
        self.assertNotIn("changed", [r[0] for r in self.results()])

    def test_change_after_a_cloud_write_names_the_written_value_as_old(self):
        c = self.controller(mode="proxy")
        c.observe_report(report())
        c.observe_cloud_reply(cloud_reply([(8195, 1, 68)]))
        c.observe_report(report(r8195_1=68))
        c.observe_report(report(r8195_1=70))
        c.observe_report(report(r8195_1=70))
        self.assertEqual(self.results()[-1], ("changed", "boiler_target", 70, "controller"))
        self.assertEqual(self.events.writes()[0]["old"], 68)


def alarm_report(code_raw, end=0, start=1_793_900_000, slot=11):
    return report(**{f"r{16400 + slot}_1": code_raw, f"r{16420 + slot}_1": start,
                     f"r{16440 + slot}_1": end, "r16460_1": 0x100 + slot + 1})


class AlarmTest(Base):
    ACTIVE_139 = (3 << 16) | 139

    def test_new_alarm_needs_two_reports_then_clears(self):
        self.assertEqual(self.events.observe(T0, alarm_report(self.ACTIVE_139)), [])
        self.assertEqual(self.events.alarms(), [])
        self.assertEqual(self.events.observe(T0 + 20, alarm_report(self.ACTIVE_139)), ["new"])
        self.assertEqual(self.events.observe(T0 + 40, alarm_report(self.ACTIVE_139)), [])
        a = self.events.alarms()
        self.assertEqual(len(a), 1)
        self.assertEqual((a[0]["code"], a[0]["state"], a[0]["active"], a[0]["text"]),
                         (139, "active", True, "start failure"))
        self.assertEqual(self.events.observe(T0 + 60, alarm_report(139, end=1_793_901_000)),
                         ["cleared"])
        a = self.events.alarms()[0]
        self.assertEqual((a["state"], a["end"], a["active"], a["cleared_seen"], a["first_seen"]),
                         ("cleared", 1_793_901_000, False, T0 + 60, T0 + 20))

    def test_known_alarms_survive_restart(self):
        for t in (T0, T0 + 20):
            self.events.observe(t, alarm_report(self.ACTIVE_139))
        ev2 = EventLog(self.store)
        self.assertEqual(ev2.observe(T0 + 40, alarm_report(self.ACTIVE_139)), [])
        self.assertEqual(len(ev2.alarms()), 1)

    def test_glitched_start_is_not_an_alarm(self):
        self.events.observe(T0, alarm_report(self.ACTIVE_139, start=1_793_900_000))
        self.events.observe(T0 + 20, alarm_report(self.ACTIVE_139, start=1_793_999_999))
        self.events.observe(T0 + 40, alarm_report(self.ACTIVE_139, start=1_793_900_000))
        self.assertEqual(self.events.alarms(), [])


class WebTest(Base):
    def get(self, srv, path):
        with urllib.request.urlopen(f"http://127.0.0.1:{srv.server_address[1]}{path}") as r:
            return r.headers.get("Content-Type"), r.read().decode()

    def test_api_page_and_csv(self):
        c = self.controller(mode="proxy")
        c.observe_report(report())
        c.observe_cloud_reply(cloud_reply([(8195, 1, 63)]))
        for t in (T0, T0 + 20):
            self.events.observe(t, alarm_report((3 << 16) | 140))
        srv = start_web("127.0.0.1", 0, self.dir, no_login_for_tests=True, controller=c,
                        events=self.events)
        self.addCleanup(srv.shutdown)
        _, body = self.get(srv, "/api/events?kind=writes&source=cloud")
        rows = json.loads(body)["rows"]
        self.assertEqual([(r["event"], r["label"], r["value_text"], r["old_text"]) for r in rows],
                         [("sent", "Boiler target", "63 °C", "60 °C")])
        _, body = self.get(srv, "/api/events?kind=alarms")
        self.assertEqual(json.loads(body)["rows"][0]["code"], 140)
        ctype, body = self.get(srv, "/api/events.csv?kind=writes")
        self.assertTrue(ctype.startswith("text/csv"))
        self.assertIn("Boiler target,8195,1,63 °C,60 °C", body.replace('"', ""))
        _, body = self.get(srv, "/events")
        self.assertIn("/api/events", body)
        with self.assertRaises(urllib.error.HTTPError):
            self.get(srv, "/api/events?kind=nope")


if __name__ == "__main__":
    unittest.main()
