# Operating modes (local server)

The proxy can also act as the controller's server. `MODE` picks how much it
does; the defaults keep the plain logging proxy and never write anything.

| `MODE` | Who answers the controller | Local writes |
|---|---|---|
| `proxy` (default) | the cloud, forwarded unchanged | no |
| `hybrid` | the cloud, but a pending local write is added to its reply | yes, if enabled |
| `local` | this server, the cloud is not contacted (unless `CLOUD_MIRROR=1`) | yes, if enabled |

Writes are read-only by default and limited to what has been seen working
from the cloud:

| Control | Register | Values | Needs |
|---|---|---|---|
| Boiler target | `8195,1` | whole °C, 60..80 and within the controller's own min/max | `WRITES_ENABLED=1` |
| Boiler on/off | `8197,1` | 0 / 1 | `WRITES_ENABLED=1` and `ALLOW_POWER_WRITES=1` |
| Every other setting on the heating settings page | see [registers.md](registers.md) | the cloud panel's range, within the controller's own min/max | `WRITES_ENABLED=1` and `ALLOW_UNTESTED_WRITES=1` |

Boiler target and on/off (`8195`, `8197`), the heating program (`8292`),
the room comfort / eco targets (`8242`, `8264`), the buffer targets (`8468`,
`8469`) and the weekly timer (`8486..8510`) were seen being written on the
real controller (by the cloud) and are marked *tested*, as is air correction
(`8819`), written by the local server. The other settings
use the same `ZAPIS` path and the cloud panel's ranges, but
are marked *untested* on the page and stay locked unless
`ALLOW_UNTESTED_WRITES=1`. Change them one at a time and check the result on
the controller's own screen. Negative air correction (`8819`, -10..40 %) is
written in two's complement (-5 as `65531`, confirmed 2026-11-24), the same
way the controller reports it and its own minimum.

The **weekly timer** of heating circuit 1 is written like the cloud writes
it: all 7 day masks in one `ZAPIS` (Sunday `8510` first, Monday `8486`
last), repeated on every poll until every changed day reads back. Bit *i*
of a day's mask is comfort in hour *i* (`0x3FFFC0` = comfort 06:00 to
22:00). Changing one day still sends all 7, with the other days unchanged.

The settings are not part of the controller's normal report. In `hybrid` and
`local` mode the server adds them to the register list (`ODCZYT`), the same
way the cloud's service panel reads them: on start, every
`SETTINGS_READ_MINUTES` and when *Read settings now* is pressed. A register
with a pending write is added on every poll so its read-back can confirm it.
In `proxy` mode the page is read only and shows whatever the cloud last
read.

How a write works:

- Set it on the **Heating settings** page (`:8089/heating`), logged in as
  the admin (see [web-ui.md](web-ui.md#login)), or from Home Assistant with
  `MQTT_WRITES=1` (see [home-assistant.md](home-assistant.md#controls)).
- The write is sent like the cloud does it, `ZAPIS&;8195,1=62;4112,1=1;&KONIEC`,
  on every poll until the controller reports the new value (read-back), then
  it is done. If the value does not show up within `WRITE_TIMEOUT` seconds
  the write is marked failed. The panel always shows the reported value, not
  the requested one.
- One register per poll (the weekly timer: its 7 days), at most one pending write per register (a new
  request replaces it), and at most one request per register every
  `WRITE_MIN_INTERVAL` seconds.
- While an alarm is active only on/off is sent (switching off and on is how
  an alarm is reset).
- In `hybrid` mode the cloud stays in charge: nothing is added to a reply
  that already carries a cloud write, and a cloud write to the same register
  cancels the local one. Changes made locally are seen by the cloud on the
  next report, like changes made at the controller.
- Every step (requested, sent, confirmed, failed, rejected, ...) is written
  to the `writes` table of `history.sqlite3` in the logs volume and listed on
  the page and on the *Events* page (`/events`). The cloud's own writes (seen
  in its replies, in `proxy` and `hybrid` mode) and settings changed at the
  boiler itself are logged there too. A copy also goes to
  `writes-YYYY-MM-DD.jsonl` while *Keep raw traffic logs* is on.

`local` mode answers every `/device/connect` itself with the same reply
layout as the cloud: the register list (learned from the cloud while running
in `proxy`/`hybrid` mode and saved in `state.json`, or a built-in default)
plus the two newest alarm slots, and a clock sync (`8549`, local time in
`CONTROLLER_TZ`) on start and every `CLOCK_SYNC_HOURS`. The vendor app no
longer gets data unless `CLOUD_MIRROR=1`, which still forwards each report
to the cloud in the background and ignores its reply (its writes are not
applied).

Suggested order: run `hybrid` with `WRITES_ENABLED=1` for a while and try a
boiler target change from the page; then `local`. To go back to the cloud at
any time set `MODE=proxy` (or remove the router's DNAT rule; the controller
then talks to the cloud directly). With `LOCAL_FALLBACK=1`, `proxy` and
`hybrid` answer locally whenever the cloud does not, so a flaky cloud no
longer leaves the controller without an answer.

## Cloud timeout fallback

The controller waits only about 14 s for the cloud's reply. When none has
come by then it closes the connection and reports again only about 95 s
after its request, instead of about 20 s. The cloud often takes longer than
14 s, so in `proxy` and `hybrid` the server answers the controller itself
when the cloud has not replied after `CLOUD_FALLBACK_SECONDS` (default `12`,
changeable on the [settings page](web-ui.md)). The local reply is the same
one `local` mode sends: the usual `ODCZYT` read list and
`SERVER_INFO=REGISTER,1;DELAY,10`, plus any local write that is due in
`hybrid`. It also answers locally when the cloud replies with a 5xx error
(`500`, `503 Service Temporarily Unavailable`) or cannot be reached.

The cloud request is not cut off, so the cloud still receives every report.
Its late reply is logged as a record of its own with `late_for` set to the id
of the exchange that was answered locally; a write the cloud sent in that late
reply does not reach the controller, but the cloud repeats its writes until
the controller reports the new value. Exchanges answered this way carry
`"fallback": true` and `fallback_reason` (`slow`, `cloud_error` or
`unreachable`) in the log. `0` turns the function off.

## API

The write state is also available as JSON: `GET /api/control`, and
`POST /api/set` with `{"key": "boiler_target", "value": 62}` (or
`boiler_on`, 0/1) and `POST /api/cancel` with `{"key": ...}`. The weekly
timer: `POST /api/timer` with `{"days": [m, m, m, m, m, m, m]}` (Monday to
Sunday, 24-bit masks), or `{"days": {"sat": "08-20"}}` to change single days
(comfort hours, end hour exclusive). All need `Content-Type:
application/json` and the admin login (basic auth works for scripts).

All variables mentioned here are listed in [configuration.md](configuration.md).
