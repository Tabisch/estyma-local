"""Weekly timer of heating circuit 1: one 24-bit hour mask per day.

Registers 8486 (Monday) .. 8510 (Sunday), step 4; bit i set = comfort in
hour i. ``timer_text`` / ``parse_timer_text`` convert a mask to and from the
"06-22,..." text shown on the pages and used by MQTT.
"""

from __future__ import annotations

TIMER_ALL = 0xFFFFFF
DAY_KEYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


def timer_text(mask: int | None) -> str | None:
    """Comfort hours of a day mask as ranges, end hour exclusive:
    0x3FFFC0 -> "06-22", two ranges -> "06-09,16-22", none -> ""."""
    if mask is None:
        return None
    out, h = [], 0
    while h < 24:
        if mask >> h & 1:
            start = h
            while h < 24 and mask >> h & 1:
                h += 1
            out.append(f"{start:02d}-{h:02d}")
        else:
            h += 1
    return ",".join(out)


def parse_timer_text(text: str) -> int:
    """Inverse of ``timer_text``; accepts "6-22", "06:00-22:00", spaces,
    "" / "none" for no comfort hours. Raises ValueError."""
    text = (text or "").strip().lower()
    if text in ("", "none", "-"):
        return 0
    mask = 0
    for part in text.replace(";", ",").split(","):
        part = part.strip()
        if not part:
            continue
        bits = part.split("-")
        if len(bits) != 2:
            raise ValueError(f"{part!r}: use start-end hours, e.g. 06-22")
        hours = []
        for b in bits:
            b = b.strip()
            if b.endswith(":00"):
                b = b[:-3]
            if not b.isdigit():
                raise ValueError(f"{part!r}: hours must be whole numbers 0..24")
            hours.append(int(b))
        start, end = hours
        if not (0 <= start < end <= 24):
            raise ValueError(f"{part!r}: start must be before end, both within 0..24")
        for h in range(start, end):
            mask |= 1 << h
    return mask
