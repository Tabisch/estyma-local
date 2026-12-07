"""The writable controller settings: the allow-list for every write.

``WRITABLE`` maps a setting key (``boiler_target``, ``co1_timer_mon`` ...) to
its ``Writable``: register, kind, hard limits in raw units, read-back
decoding, whether it needs ``ALLOW_POWER_WRITES`` and whether the write was
seen working on the real controller (``tested``). Labels, units, scale and
ranges come from catalog.py; this module only says what may be written.

Used by the controller's write queue (controller.py), the heating settings
page, the pellet batch snapshots and the MQTT controls.
"""

from __future__ import annotations

from dataclasses import dataclass

from . import catalog as Cat
from . import registers as R
from .decode import flag_value, low8, low16, signed16
from .timers import DAY_KEYS, TIMER_ALL, timer_text

@dataclass(frozen=True)
class Writable:
    key: str
    label: str
    reg: int
    idx: int
    kind: str                 # "int", "bool", "enum" or "mask" (weekly timer day)
    lo: int                   # local hard limits in raw units (always applied)
    hi: int
    power: bool = False       # needs ALLOW_POWER_WRITES
    limit_regs: tuple | None = None  # (min reg, max reg) reported by the controller
    unit: str = ""
    label_de: str = ""
    decode: str = "u16"       # how a report reads back: "u16", "u8", "s16"
    scale: int = 1            # shown value = raw / scale
    tested: bool = False      # write seen working on the real controller
    group: str = ""           # settings page section
    options: dict | None = None  # enum: raw -> (en, de)
    conf: str = "confirmed"   # how sure the register mapping is
    main: bool = False        # shown in the monitor page's control panel

    def readback(self, raw: int | None) -> int | None:
        if raw is None:
            return None
        if self.kind == "bool":
            return flag_value(raw)
        if self.kind == "mask":   # 24 hour bits; anything above is a corrupted read
            return raw if 0 <= raw <= TIMER_ALL else None
        if self.decode == "u8":
            return low8(raw)
        if self.decode == "s16":
            return signed16(raw)
        return low16(raw)

    def to_raw(self, value: int) -> int:
        """Value as sent in ``ZAPIS``: negative signed 16-bit values go out in
        two's complement, the way the controller reports them (-10 -> 65526,
        also its own 8819 minimum, seen 2026-11-24)."""
        if self.decode == "s16" and value < 0:
            return value & 0xFFFF
        return value

    def show(self, raw: int | None):
        """Raw (write units) -> shown value."""
        if raw is None:
            return None
        return raw / self.scale if self.scale != 1 else raw

    def num(self, raw: int) -> str:
        return f"{raw / self.scale:.1f}" if self.scale != 1 else str(raw)

    def fmt(self, raw: int | None) -> str:
        if raw is None:
            return "?"
        if self.kind == "mask":
            return timer_text(raw)
        if self.options and raw in self.options:
            return self.options[raw][0]
        return f"{self.num(raw)} {self.unit}".strip()


def _setting(key, reg, group, lo=None, hi=None, *, kind="int", limits=True, options=None,
             tested=False, **kw) -> Writable:
    """A settings page entry; labels, decoding, unit, scale, confidence and the
    allowed range come from catalog.py.

    ``lo``/``hi`` (shown units, e.g. 5.0..15.0 %) narrow the catalog range;
    enums default to their value names. Stored in raw units.
    ``limits``: the controller also reports min/max as index 3/4.
    """
    r = Cat.get(reg)
    if options is None:
        options = r.values
    if r.range:
        lo = r.range[0] if lo is None else lo
        hi = r.range[1] if hi is None else hi
    elif options:
        lo = min(options) if lo is None else lo
        hi = max(options) if hi is None else hi
    if lo is None or hi is None:
        raise ValueError(f"setting {key}: register {reg} has no range in catalog.py")
    decode = {"u8/10": "u8", "u16/10": "u16", "d10": "u16", "x1": "u16"}.get(r.decode, r.decode)
    s = r.scale
    return Writable(key, kw.pop("label", r.label), reg, 1, kind, round(lo * s), round(hi * s),
                    limit_regs=((reg, 3), (reg, 4)) if limits else None, unit=r.unit,
                    label_de=kw.pop("label_de", r.label_de), decode=decode, scale=s, tested=tested,
                    group=group, options=options, conf=r.conf, **kw)


# Settings page sections, in order: key -> (English, German).
GROUPS = {
    "user": ("User settings", "Benutzereinstellungen"),
    "boiler": ("Boiler", "Kessel"),
    "burner": ("Burner", "Brenner"),
    "circuit1": ("Heating circuit 1 (CO1)", "Heizkreis 1 (CO1)"),
    "circuit2": ("Heating circuit 2 (CO2)", "Heizkreis 2 (CO2)"),
}

# Ranges are the ones the cloud panels offer (docs/registers.md). Only 8195,
# 8197 (2026-11-08), 8292 (2026-11-16) and 8468, 8469, 8242, 8264
# (2026-11-17) were seen being written by the cloud and taking effect, 8819
# (2026-11-24, 5, -5 and 0) by the local server; every other
# write is untested and needs ALLOW_UNTESTED_WRITES=1 as well.
_B = "burner"
SETTINGS = [
    Writable("boiler_on", "Boiler on", 8197, 1, "bool", 0, 1, power=True, label_de="Kessel an",
             tested=True, group="user", options=R.VALUES[8197], main=True),
    _setting("boiler_target", 8195, "user", tested=True, main=True, label="Boiler target"),
    _setting("boiler_mode", 8194, "user", kind="enum", limits=False),
    _setting("buffer_top_target", 8468, "user", tested=True),
    _setting("buffer_bottom_target", 8469, "user", tested=True),
    _setting("room_comfort_1", 8242, "user", tested=True),
    _setting("room_eco_1", 8264, "user", tested=True),
    _setting("circuit1_program", 8292, "user", kind="enum", limits=False, tested=True),
    # Boiler (service panel "Kocioł")
    _setting("hyst_on", 8712, "boiler"),
    _setting("hyst_off", 8849, "boiler"),
    _setting("pump_min_temp", 8711, "boiler"),
    _setting("pump_overrun", 14088, "boiler"),
    _setting("return_min_temp", 8556, "boiler"),
    # Burner (service panel "Palnik"). Air correction is -10..40 %; negative
    # values are written in two's complement (Writable.to_raw).
    _setting("air_correction", 8819, _B, tested=True),
    _setting("power_min", 8816, _B),
    _setting("power_max", 8817, _B),
    *[_setting(f"blower_{p}", 8800 + i, _B) for i, p in enumerate((20, 40, 60, 80, 100), 1)],
    _setting("blower_ignition", 8841, _B),
    _setting("initial_dose", 8790, _B),
    _setting("blower_glowing", 14084, _B),
    _setting("blower_burnout", 12300, _B),
    _setting("glowing_time", 8848, _B),
    _setting("burnout_time", 8811, _B),
    _setting("fuel_glowing", 10650, _B),
    _setting("feeder_output", 8818, _B),
    _setting("calorific_value", 8850, _B),
    _setting("lambda_control", 13829, _B, kind="enum", limits=False),
    _setting("o2_30", 8526, _B),
    _setting("o2_100", 8530, _B),
    _setting("ignition_min_time", 14092, _B),
    _setting("burner_feeder_pct", 14091, _B),
    _setting("feeder_period", 14080, _B),
    _setting("pause_time", 14101, _B),
    _setting("pause_power", 14102, _B),
    _setting("pause_blower", 14103, _B),
    _setting("feed_max", 8791, _B),
]
for _c in (1, 2):
    _g, _o = f"circuit{_c}", _c - 1  # CO2 registers are CO1 + 1
    SETTINGS += [
        _setting(f"co{_c}_mode", 8514 + _o, _g, kind="enum", limits=False),
        _setting(f"co{_c}_manual_target", 8518 + _o, _g),
        _setting(f"co{_c}_curve_m20", 8901 + _o, _g),
        _setting(f"co{_c}_curve_0", 8905 + _o, _g),
        _setting(f"co{_c}_curve_10", 8909 + _o, _g),
    ]

# Weekly timer of heating circuit 1, Monday..Sunday (8486 + 4 * day). The
# cloud writes all 7 days in one ZAPIS (seen 2026-11-16); they are in the
# normal report, so no extra reads are needed.
TIMER_GROUP = "timer1"
TIMER_KEYS = tuple(f"co1_timer_{d}" for d in DAY_KEYS)
_TIMERS = [Writable(k, Cat.get(r).label, r, 1, "mask", 0, TIMER_ALL, label_de=Cat.get(r).label_de,
                    tested=True, group=TIMER_GROUP)
           for k, r in zip(TIMER_KEYS, Cat.WEEKLY_TIMERS)]

WRITABLE = {w.key: w for w in SETTINGS + _TIMERS}

# Everything the settings page shows, read on demand (index 1 and min/max).
SETTINGS_READS = [k for w in SETTINGS if not w.main
                  for k in [(w.reg, w.idx), *(w.limit_regs or ())]]
SETTINGS_VALUES = [(w.reg, w.idx) for w in SETTINGS if not w.main]
BY_REG = {(w.reg, w.idx): w for w in WRITABLE.values()}
