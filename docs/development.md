# Development

## Code layout

Everything is one Python package, `estyma_local/`; start it with
`python3 -m estyma_local` (that is also the image's command). The server
itself only needs the standard library; `requirements.txt` adds the optional
cloud wrapper, the MQTT client and tzdata. `pyproject.toml` makes it
installable (`pip install .`, extras `mqtt` and `cloud`).

| Path | What it is |
|---|---|
| `estyma_local/app.py` | Entry point: reads the configuration, builds and starts all parts |
| `estyma_local/config.py` | **Every environment variable** with default and description |
| `estyma_local/jsonfile.py` | Reading and atomic writing of the small JSON state files in `LOG_DIR` |
| `estyma_local/server.py` | The HTTP server the controller talks to (proxy / hybrid / local) and the exchange log |
| `estyma_local/protocol.py` | Parsing and building the controller's messages (`ZAPISZ_ODCZYT`, `ZAPIS`, `ODCZYT`) |
| `estyma_local/controller.py` | Controller state and the safe write queue |
| `estyma_local/writable.py` | **The writable settings** (`WRITABLE`): allow-list, limits, read-back decoding, `tested` flag |
| `estyma_local/timers.py` | Weekly timer hour masks and their `06-22` text form |
| `estyma_local/catalog.py` | **Everything known about the registers**: labels, decoding, ranges, value names, alarm texts |
| `estyma_local/decode.py` | **Decoding of raw values and the one rule for corrupted reads**, used by the monitor, registers page, settings and MQTT |
| `estyma_local/monitor.py` | Decoded values and history for the monitor page and MQTT |
| `estyma_local/history.py` | Register history in `history.sqlite3`: only the values that changed, plus an hourly keyframe |
| `estyma_local/events.py` | Permanent log of every write and alarm (`writes` / `alarms` tables in `history.sqlite3`), for `/events` |
| `estyma_local/fuel_stats.py` | Fuel used per day / week / month / year from the fuel counter history, priced with the batch prices (`/api/fuel`) |
| `estyma_local/burner_stats.py` | Burner starts, failed starts, error stops and burner hours from the burner state history (`/api/burner`) |
| `estyma_local/batches.py` | Saved heating settings per pellet batch, with supplier, date, comment and price (`/batches`) |
| `estyma_local/cloud_fallback.py` | Local reply when the cloud is slower than `CLOUD_FALLBACK_SECONDS` or fails |
| `estyma_local/raw_logs.py` | Raw traffic log switch and the hourly gzip of `exchanges-*.jsonl` |
| `estyma_local/retention.py` | Automatic deletion of old log files |
| `estyma_local/auth.py` | Web UI login: admin and viewer users, sessions, failed-login limit |
| `estyma_local/version.py` | Version for the footer, `/api/health` and MQTT discovery (build args, `git describe` or `dev`) |
| `estyma_local/registers.py` | Raw register table for `/registers` |
| `estyma_local/web.py` + `pages/` | Web UI on port 8089; every page and API call is one entry in `WebHandler.GET` / `POST` |
| `estyma_local/web_logs.py`, `web_events.py` | Parts of `WebHandler` (mixins): the `/logs` page with downloads and deleting, and `/api/events` with its CSV |
| `estyma_local/mqtt_publisher.py` | MQTT publisher with Home Assistant discovery |
| `estyma_local/cloud_monitor.py`, `cloud_recorder.py` | Optional polling of the Estyma cloud |
| `estyma_local/analysis/` | Log analysis: `summarize_logs`, `compare_cloud_proxy` (run with `python3 -m estyma_local.analysis.<name>`) |
| `estyma_local/healthcheck.py` | Docker `HEALTHCHECK`: controller port open and `/api/health` answering |
| `estyma_local/layout.py` | Shared theme, navigation bar and language helpers of the pages (`pages/common.css`, `pages/common.js`) |
| `docker-entrypoint.sh` | Fixes the log volume's owner, then runs the server as the unprivileged user `estyma` |
| `estyma_local/gendocs.py` | Generates `docs/registers.md`, `docs/configuration.md` and `.env.example` |
| `tests/` | Unit tests (synthetic data only) |

### Adding a web page

Put the HTML in `estyma_local/pages/`, add a method to `WebHandler` that
serves it (`self._page("name.html", "/path")`) and an entry in `WebHandler.GET`; JSON
endpoints work the same way, with `POST` for anything that changes state.

The theme, the navigation bar and the EN/DE switch are shared
(`estyma_local/layout.py`, `pages/common.css`, `pages/common.js`). A page
uses three markers that are filled in when it is served: `<!--#common.css-->`
before its own `<style>`, `<!--#nav-->` in its `<header>` and
`<!--#common.js-->` before its own `<script>`, which then builds its
translations with `withNav({...})` and picks the language with
`initialLang(I18N)`. To add a page to the navigation bar, add it to `NAV` in
`layout.py` and its label to `NAV_I18N` in `common.js`.

### Generated files

`docs/registers.md`, `docs/configuration.md` and `.env.example` are generated
from `estyma_local/catalog.py` and `estyma_local/config.py`; do not edit them by hand.
After changing a register or an environment variable run:

```sh
python3 -m estyma_local.gendocs
```

`tests/test_docs.py` fails when a generated file is out of date, when the code
reads an environment variable that is not in `estyma_local/config.py`, or when
`docker-compose.yml` does not pass on a variable marked `compose` with the
same default.

## Tests

```sh
python3 -m unittest discover -s tests     # from the repository root
python3 -m pyflakes estyma_local tests    # lint, as in CI (pip install pyflakes)
```

The tests use synthetic messages in the recorded layout (no real device
data) and run the proxy against a fake cloud. The MQTT test also connects to a
real broker when `mosquitto` is installed (otherwise that part is skipped);
the MQTT control tests are skipped without `paho-mqtt` (`pip install -r requirements.txt`).


## Image build

`.github/workflows/docker.yml` builds the image for amd64 (other architectures are switched off for now) and
pushes it to `ghcr.io/tabisch/estyma-local`. Every build gets the commit SHA as a tag, plus:

- `v*` tag pushes: the tag name (e.g. `v1.0.0`), and `latest` if it is a
  stable release (no `-` in the name, so `v1.1.0-beta1` leaves `latest` alone),
- builds from `main`: `main`.

The workflow passes the tag or branch name and the commit SHA as the `VERSION`
and `REVISION` build args; the web UI footer shows them. A local
`docker build .` shows `dev`; running from a git checkout shows `git describe`.

It builds when:

- a push to `main` contains a commit whose message includes `[build]`, e.g.
  `git commit -m "Add register decoding [build]"`; other pushes are skipped,
- a `v*` tag is pushed,
- it is started by hand: *Actions → Tests and Docker image → Run workflow*.

When you tag a release, also set `version` in `pyproject.toml` to it (only
`pip install .` uses that number).

Before every build, and on every push to `main`, tag and pull request, the
workflow runs a lint check (`pyflakes`: unused imports, undefined names) and the
unit tests (see [Tests](#tests)). The image is only built and pushed
when they pass. Pull requests also build the image, to catch Dockerfile
errors, but never push it.

| Repository variable | Default | Meaning |
|---------------------|---------|---------|
| `RUNNER`            | (unset) | Unset = build on GitHub's runners; `self-hosted` = build on your own runner |

### Removing old images

Every build adds a version to the GHCR package. *Actions → Clean up images →
Run workflow* deletes all versions except the images tagged `latest` or `main` and
release tags `v*` (their platform images stay). To keep a version you can roll
back to, tag the commit, e.g. `git tag v0.2.0 && git push origin v0.2.0`: the
workflow builds `ghcr.io/tabisch/estyma-local:v0.2.0` and the cleanup leaves
it alone. To roll back, set the stack's image to that tag. It starts as a dry run that only lists what it would
delete; untick *Only list what would be deleted* to really delete.

### Building on your own GitHub Actions runner

By default the workflow runs on GitHub's hosted runners. To run it on your
own machine instead:

1. On GitHub: *Settings → Actions → Runners → New self-hosted runner*, pick
   Linux and your CPU, and run the commands it shows on the machine (any
   Linux box with Docker). Install it as a service so it survives reboots:
   `sudo ./svc.sh install && sudo ./svc.sh start`.
2. The runner's user must be able to use Docker: `sudo usermod -aG docker <runner-user>`,
   then restart the service.
3. *Settings → Secrets and variables → Actions → Variables*: add `RUNNER` with
   the value `self-hosted`. Delete the variable to go back to GitHub's runners.
4. Re-run the workflow (*Actions → Tests and Docker image → Run workflow*).

The build is amd64 only, so use an x86-64 machine as the runner. To build
for ARM again, add the platforms in `docker.yml` and put back the
`docker/setup-qemu-action` step (see the comment there).

## Register history

Every controller report is stored in `history.sqlite3` in the log volume
(`estyma_local/history.py`): table `vals(t, reg, idx, val)` with the raw
value of each register at Unix time `t`, written only when it changed, plus
all values once an hour. That is about 0.3 to 0.5 MB a day. The monitor
refills its charts from it on start.

The same file has the tables `writes` (every write: local, from the cloud
and settings changed at the boiler) and `alarms` (every alarm of the
controller's alarm list), written by `estyma_local/events.py` and shown on
`/events`.

```sh
sqlite3 history.sqlite3 "SELECT datetime(t, 'unixepoch'), val FROM vals WHERE reg = 8193 AND idx = 1 ORDER BY t DESC LIMIT 10"
```

## Log format

Raw traffic logs are off by default; switch them on with *Keep raw traffic
logs* on `/settings` (or `RAW_LOGS=1`). Then the current hour is in
`exchanges-YYYY-MM-DD.jsonl` and every finished hour is gzipped onto
`exchanges-YYYY-MM-DD.jsonl.gz` (one gzip member per hour; `zcat` reads it
as one file). About 0.6 MB a day. The analysis scripts read both.

One JSON object per line, in the `estyma-logs` volume (UTC dates):

```json
{
  "id": "b4237dcc89c1",
  "time": "2026-11-07T13:23:15.024+00:00",
  "client": "192.168.1.50:50012",
  "request": {
    "method": "GET", "target": "/api/status?id=42", "path": "/api/status",
    "query": [["id", "42"]], "http_version": "HTTP/1.1",
    "headers": [["Host", "provider.example"], ["User-Agent", "..."]],
    "body": {"length": 0}
  },
  "response": {
    "time": "...", "status": 200, "reason": "OK", "http_version": "HTTP/1.1",
    "headers": [["Content-Type", "text/plain"]],
    "body": {"length": 12, "text": "..."}
  },
  "duration_ms": 41.2
}
```

Bodies are stored as `text` when they are valid UTF-8, otherwise as `base64`.
JSON bodies are also decoded into `json`; form-encoded bodies (the
controller's reports) are kept as `text` only. Failed
exchanges have an `error` field instead of `response`. Exchanges also carry
`mode`, and `local: true` (answered locally), `injected` (local writes added
to the cloud's reply) or `mirror: true` (background copy to the cloud in
`local` mode) where that applies.

Logs contain whatever the controller sends, possibly including account
credentials or device IDs. Keep them private and out of git.
