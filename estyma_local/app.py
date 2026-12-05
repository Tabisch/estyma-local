"""Start everything: read the configuration, build the parts, wire them up.

    python3 -m estyma_local            (the image's default command)

``load_config`` turns environment variables (defaults from ``config.py``)
and command line flags into one ``Settings`` object; ``run`` builds the
controller, the proxy server, the web UI, the monitor, cloud monitoring and
the MQTT publisher from it and serves until stopped.
"""

from __future__ import annotations

import argparse
import os
import sys
import threading
from dataclasses import dataclass
from datetime import timedelta, timezone

from . import config as K
from .controller import Controller
from .server import ExchangeLog, make_server


def env(name: str, default: str | None = None, environ=None) -> str | None:
    """Environment variable, else ``default``, else the default in config.py."""
    environ = os.environ if environ is None else environ
    if name in environ:
        return environ[name]
    if default is not None:
        return default
    d = K.BY_NAME[name].default
    return d if d != "" else None


def env_flag(name: str, environ=None) -> bool:
    return (env(name, environ=environ) or "").strip().lower() in ("1", "true", "yes", "on")


def load_tz(name: str):
    """Time zone of the controller clock; fixed UTC+1 if tzdata is missing."""
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(name)
    except Exception as exc:
        print(f"time zone {name!r} not available ({exc}), using UTC+1", flush=True)
        return timezone(timedelta(hours=1))


@dataclass
class Settings:
    listen_host: str
    listen_port: int
    upstream: str | None
    upstream_timeout: float
    log_dir: str
    max_body_log: int
    ui_port: int
    ui_user: str | None
    ui_password: str | None
    ui_viewer_user: str | None
    ui_viewer_password: str | None
    ui_session_days: float
    ui_trust_proxy: bool
    monitor_history_hours: float
    mode: str
    state_file: str | None
    controller_tz: str
    clock_sync_hours: float
    poll_delay: int
    write_timeout: float
    settings_read_minutes: float
    write_min_interval: float
    writes_enabled: bool
    allow_power_writes: bool
    allow_untested_writes: bool
    local_fallback: bool
    cloud_mirror: bool
    mqtt_host: str | None


def load_config(argv=None, environ=None) -> Settings:
    """Command line flags win over environment variables, which win over the
    defaults in config.py."""
    e = lambda name, default=None: env(name, default, environ)  # noqa: E731
    p = argparse.ArgumentParser(prog="python3 -m estyma_local",
                                description="Local server for the Estyma heating controller.")
    p.add_argument("--listen-host", default=e("LISTEN_HOST"))
    p.add_argument("--listen-port", type=int, default=int(e("LISTEN_PORT")))
    p.add_argument("--upstream", default=e("UPSTREAM"),
                   help="e.g. http://203.0.113.10:80 (provider's real address)")
    p.add_argument("--upstream-timeout", type=float, default=float(e("UPSTREAM_TIMEOUT")))
    # Outside the image (which sets LOG_DIR=/logs) the logs go to ./logs.
    p.add_argument("--log-dir", default=e("LOG_DIR", "logs"))
    p.add_argument("--max-body-log", type=int, default=int(e("MAX_BODY_LOG")))
    p.add_argument("--ui-port", type=int, default=int(e("UI_PORT")),
                   help="port of the web UI, 0 = disabled")
    p.add_argument("--ui-user", default=e("UI_USER"))
    p.add_argument("--ui-password", default=e("UI_PASSWORD"))
    p.add_argument("--monitor-history-hours", type=float, default=float(e("MONITOR_HISTORY_HOURS")))
    p.add_argument("--mode", default=e("MODE"), choices=["proxy", "hybrid", "local"])
    p.add_argument("--state-file", default=e("STATE_FILE"))  # None: state.json in LOG_DIR
    p.add_argument("--controller-tz", default=e("CONTROLLER_TZ"))
    p.add_argument("--clock-sync-hours", type=float, default=float(e("CLOCK_SYNC_HOURS")))
    p.add_argument("--poll-delay", type=int, default=int(e("POLL_DELAY")))
    p.add_argument("--write-timeout", type=float, default=float(e("WRITE_TIMEOUT")))
    p.add_argument("--settings-read-minutes", type=float, default=float(e("SETTINGS_READ_MINUTES")))
    p.add_argument("--write-min-interval", type=float, default=float(e("WRITE_MIN_INTERVAL")))
    args = p.parse_args(argv)
    flag = lambda name: env_flag(name, environ)  # noqa: E731
    cfg = Settings(**vars(args), writes_enabled=flag("WRITES_ENABLED"),
                   allow_power_writes=flag("ALLOW_POWER_WRITES"),
                   allow_untested_writes=flag("ALLOW_UNTESTED_WRITES"),
                   local_fallback=flag("LOCAL_FALLBACK"), cloud_mirror=flag("CLOUD_MIRROR"),
                   ui_viewer_user=e("UI_VIEWER_USER"), ui_viewer_password=e("UI_VIEWER_PASSWORD"),
                   ui_session_days=float(e("UI_SESSION_DAYS")), ui_trust_proxy=flag("UI_TRUST_PROXY"),
                   mqtt_host=e("MQTT_HOST"))
    if not cfg.upstream and (cfg.mode != "local" or cfg.cloud_mirror or cfg.local_fallback):
        p.error("UPSTREAM is required (env var or --upstream) unless MODE=local")
    return cfg


def _describe(cfg: Settings) -> None:
    where = {"proxy": f"forwarding to {cfg.upstream}",
             "hybrid": f"forwarding to {cfg.upstream} (hybrid: local writes added)",
             "local": "answering locally" + (f", mirroring to {cfg.upstream}" if cfg.cloud_mirror else "")}
    print(f"estyma-proxy listening on {cfg.listen_host}:{cfg.listen_port}, mode {cfg.mode}, "
          f"{where[cfg.mode]}, logging to {os.path.abspath(cfg.log_dir)}", flush=True)
    w = cfg.writes_enabled
    print(f"writes {'ENABLED' if w else 'off'}"
          f"{', on/off allowed' if w and cfg.allow_power_writes else ''}"
          f"{', untested settings allowed' if w and cfg.allow_untested_writes else ''}"
          f"{', local fallback on' if cfg.local_fallback else ''}", flush=True)


def _start_history(cfg: Settings, log: ExchangeLog):
    """The compact register history (history.sqlite3), fed by every exchange."""
    try:
        from .history import HistoryStore
        store = HistoryStore(cfg.log_dir)
        log.listeners.append(store.ingest)
        return store
    except Exception as exc:  # never keep the proxy from starting
        print(f"history store unavailable: {type(exc).__name__}: {exc}", flush=True)
        return None


def _start_events(store, log: ExchangeLog):
    """Write and alarm log (events.py), in the history database."""
    if store is None:
        return None
    try:
        from .events import EventLog
        events = EventLog(store)
        log.listeners.append(events.ingest)
        return events
    except Exception as exc:  # never keep the proxy from starting
        print(f"write/alarm log unavailable: {type(exc).__name__}: {exc}", flush=True)
        return None


def _fuel_stats(cfg: Settings, store, snapshots=None):
    """Fuel used per day/week/month/year, from the history store; its cost
    from the prices of the pellet batches."""
    if store is None:
        return None
    from .batches import CURRENCY
    from .fuel_stats import FuelStats
    stats = FuelStats(store, load_tz(cfg.controller_tz),
                      prices=snapshots.prices if snapshots is not None else None, currency=CURRENCY)
    # The first read scans the whole history: do it now, not on a request.
    threading.Thread(target=stats.refresh, name="fuel-stats", daemon=True).start()
    return stats


def _burner_stats(cfg: Settings, store):
    """Burner starts, failed starts and hours per day/week/month/year."""
    if store is None:
        return None
    from .burner_stats import BurnerStats
    stats = BurnerStats(store, load_tz(cfg.controller_tz))
    threading.Thread(target=stats.refresh, name="burner-stats", daemon=True).start()
    return stats


def _start_web(cfg: Settings, log: ExchangeLog, ctl: Controller, fallback=None,
               store=None, fuel=None, snapshots=None, burner=None, events=None) -> None:
    """Monitor, optional cloud monitoring and the web UI on UI_PORT."""
    from .monitor import Monitor
    from .web import start_web
    mon = Monitor(cfg.log_dir, cfg.monitor_history_hours, store=store)
    log.listeners.append(mon.ingest)
    mon.start()
    cloud = None
    try:
        from .cloud_monitor import CloudMonitor
        cloud = CloudMonitor(cfg.log_dir)
        cloud.start()
        print(f"cloud monitor: {'configured' if cloud.configured else cloud.problem}, "
              f"{'on' if cloud.enabled and cloud.configured else 'off'} "
              f"(switch it in the web UI)", flush=True)
    except Exception as exc:  # never keep the proxy from starting
        print(f"cloud monitor unavailable: {type(exc).__name__}: {exc}", flush=True)
    retention = None
    try:
        from .retention import LogRetention
        retention = LogRetention(cfg.log_dir)
        retention.start()
        print(f"log auto delete: {'after ' + str(retention.days) + ' days' if retention.enabled else 'off'} "
              f"(change it in the web UI)", flush=True)
    except Exception as exc:  # never keep the proxy from starting
        print(f"log auto delete unavailable: {type(exc).__name__}: {exc}", flush=True)
    from .auth import from_settings
    authn = from_settings(cfg.ui_user, cfg.ui_password, cfg.ui_viewer_user,
                          cfg.ui_viewer_password, cfg.log_dir, cfg.ui_session_days)
    start_web(cfg.listen_host, cfg.ui_port, cfg.log_dir, monitor=mon, controller=ctl, cloud=cloud,
              retention=retention, fallback=fallback, raw_logs=log.raw, fuel=fuel,
              snapshots=snapshots, burner=burner, events=events, authn=authn, trust_proxy=cfg.ui_trust_proxy)
    auth = "login on" + (", read-only user" if len(authn.users) > 1 else "")
    print(f"web UI on http://{cfg.listen_host}:{cfg.ui_port}/ ({auth})", flush=True)


def _start_mqtt(ctl: Controller, fuel=None, burner=None):
    try:
        from .mqtt_publisher import from_env
        return from_env(ctl, fuel=fuel, burner=burner)
    except Exception as exc:  # never keep the proxy from starting
        print(f"mqtt publisher unavailable: {type(exc).__name__}: {exc}", flush=True)
        return None


def run(cfg: Settings) -> int:
    from .raw_logs import RawLogSetting
    raw = RawLogSetting(cfg.log_dir)
    log = ExchangeLog(cfg.log_dir, cfg.max_body_log, raw=raw)
    store = _start_history(cfg, log)
    events = _start_events(store, log)
    ctl = Controller(cfg.mode, cfg.log_dir, writes_enabled=cfg.writes_enabled,
                     allow_power_writes=cfg.allow_power_writes,
                     allow_untested_writes=cfg.allow_untested_writes,
                     settings_read_interval=cfg.settings_read_minutes * 60,
                     write_timeout=cfg.write_timeout, write_min_interval=cfg.write_min_interval,
                     clock_sync_interval=cfg.clock_sync_hours * 3600,
                     tz=load_tz(cfg.controller_tz), state_file=cfg.state_file, events=events,
                     raw_logs=raw)
    fallback = None
    if cfg.upstream:
        try:
            from .cloud_fallback import CloudFallback
            fallback = CloudFallback(cfg.log_dir)
        except Exception as exc:  # never keep the proxy from starting
            print(f"cloud timeout fallback unavailable: {type(exc).__name__}: {exc}", flush=True)
    server = make_server(cfg.listen_host, cfg.listen_port, cfg.upstream, cfg.upstream_timeout,
                         log, ctl, local_fallback=cfg.local_fallback,
                         cloud_mirror=cfg.cloud_mirror, poll_delay=cfg.poll_delay,
                         fallback=fallback)
    _describe(cfg)
    if fallback is not None:
        print(f"cloud timeout fallback: "
              f"{'after ' + str(fallback.seconds) + ' s' if fallback.seconds else 'off'}"
              f"{' (only used in proxy/hybrid)' if cfg.mode == 'local' else ''} "
              f"(change it in the web UI)", flush=True)
    print(f"raw traffic logs: {'on' if raw.enabled else 'off'} (change it in the web UI); "
          f"history in {store.path if store else 'memory only'}", flush=True)
    snapshots = None
    try:
        from .batches import SnapshotStore
        snapshots = SnapshotStore(cfg.log_dir)
    except Exception as exc:  # never keep the proxy from starting
        print(f"pellet batches unavailable: {type(exc).__name__}: {exc}", flush=True)
    fuel = _fuel_stats(cfg, store, snapshots)
    burner = _burner_stats(cfg, store)
    if cfg.ui_port:
        _start_web(cfg, log, ctl, fallback, store, fuel, snapshots, burner, events)
    mqtt = _start_mqtt(ctl, fuel, burner) if cfg.mqtt_host else None
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        if mqtt is not None:
            mqtt.stop()
        server.server_close()
        ctl.save_state(force=True)
    return 0


def main(argv=None) -> int:
    return run(load_config(argv))


if __name__ == "__main__":
    sys.exit(main())
