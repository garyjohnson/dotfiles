#!/usr/bin/env python3
"""
prosestart.py — generic "NAME — DATE at TIME TZ" extraction from RunSignup pages.

RunSignup renders, for every distance of every race on the page's series/related
list:  <b>Race Name</b> &mdash; Jun 12, 2027 at 8:00am EDT

This is a stable, site-wide pattern (not race-specific), so parsing it recovers
exact per-distance start times even when the JSON-LD is date-only.
"""
import re

MONTHS = {m: i + 1 for i, m in enumerate(
    ["Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec"])}

# NAME &mdash; Mon D, YYYY at H:MMam TZ
# The name is usually wrapped in <b>...</b> and separated by tabs/newlines, so
# allow tag chars and whitespace in the name group, then strip them after.
PAT = re.compile(
    r'([^<>]*?)\s*</b>\s*&mdash;\s*'
    r'([A-Z][a-z]{2})\.?\s+(\d{1,2}),\s*(\d{4})\s+at\s+'
    r'(\d{1,2}):(\d{2})\s*([ap])\.?m\.?\s*([A-Z]{2,4})',
    re.I | re.S,
)


def parse(html: str):
    """Yield dicts: {name, date (YYYY-MM-DD), time (H:MM 24h), tz}."""
    out, seen = [], set()
    for m in PAT.finditer(html):
        name = re.sub(r'\s+', ' ', m.group(1)).strip(' -&')
        if not name or len(name) > 70:
            continue
        mon = MONTHS.get(m.group(2).title())
        if not mon:
            continue
        day, year = int(m.group(3)), int(m.group(4))
        h, mi, ap = int(m.group(5)), int(m.group(6)), m.group(7).lower()
        if ap == 'p' and h != 12:
            h += 12
        if ap == 'a' and h == 12:
            h = 0
        key = (name, f"{year:04d}-{mon:02d}-{day:02d}")
        if key in seen:
            continue
        seen.add(key)
        out.append({
            "name": name,
            "date": f"{year:04d}-{mon:02d}-{day:02d}",
            "time": f"{h:02d}:{mi:02d}",
            "tz": m.group(8),
        })
    return out


# Secondary (still general) patterns for pages that don't use the &mdash; list.
START_TIME_PAT = re.compile(r'Start\s+Time:\s*(\d{1,2}):(\d{2})\s*([ap])\.?m', re.I)
# "<time> start" (optionally "<time>am/<time>pm start") near a distance word
INLINE_PAT = re.compile(
    r'(\d{1,2}):(\d{2})\s*([ap])\.?m\.?\s*(?:early\s+)?start', re.I)


def _to24(h, mi, ap):
    h, mi, ap = int(h), int(mi), ap.lower()
    if ap == 'p' and h != 12:
        h += 12
    if ap == 'a' and h == 12:
        h = 0
    return f"{h:02d}:{mi:02d}"


def parse_start_time_field(html: str, date: str):
    """'Start Time: 6:15pm' — one time per event tile; returns list of times."""
    return [{"date": date, "time": _to24(*m.groups()), "name": ""}
            for m in START_TIME_PAT.finditer(html)]


def parse_inline_starts(html: str, date: str):
    """'<time> start' occurrences with surrounding distance context."""
    out = []
    for m in INLINE_PAT.finditer(html):
        ctx = re.sub(r'<[^>]+>', ' ', html[max(0, m.start() - 220): m.start()])
        ctx = re.sub(r'\s+', ' ', ctx).strip()
        out.append({
            "date": date,
            "time": _to24(*m.groups()),
            "name": ctx[-90:],
        })
    return out


# ---------------------------------------------------------------- event tiles
# RunSignup renders one tile per distance:
#   <div ...rsuEventTile__header>NAME Price: $N</div>
#   <div ...rsuEventTile__description>15 Hour Cutoff - 5:30 AM Start</div>
# This pairs a distance label with its OFFICIAL start, so it is preferred over
# free-prose context whenever present.
# The header/description element tag varies by template (h2 on some races, div on
# others), so match any tag and close on the first matching pair-ish boundary.
TILE_NAME = re.compile(r'rsuEventTile__header[^>]*>(.*?)</(?:h\d|div|span|p|a)>', re.S)
TILE_DESC = re.compile(r'rsuEventTile__description[^>]*>(.*?)</(?:h\d|div|span|p|a)>', re.S)
# Newer tiles carry the time in its own element, e.g.
#   <div class="rsuEventTile__time"><span class="sr-only">Time:</span>9:00AM EST</div>
# Grab generously up to the next tile-ish boundary, then regex the clock out of it,
# rather than trusting a narrow tag close (which stops at the inner sr-only span).
TILE_TIME = re.compile(r'rsuEventTile__time[^>]*>(.{0,300}?)(?=rsuEventTile__|</div>\s*<div)', re.S)
TILE_SPLIT = re.compile(r'rsuEventTile__content')
# start inside a description: "5:30 AM Start" (may be "2:00/4:00 AM Start")
TILE_START = re.compile(r'(\d{1,2})(?::(\d{2}))?\s*([AP])\.?M\.?\s*Start', re.I)


def _clean(x: str) -> str:
    return re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', ' ', x or '')).strip()


def parse_tiles(html: str, date: str):
    """[{name, date, times:[H:MM,...]}] from RunSignup event tiles."""
    out = []
    for block in TILE_SPLIT.split(html)[1:]:
        block = block[:2500]
        nm = TILE_NAME.search(block)
        de = TILE_DESC.search(block)
        tm = TILE_TIME.search(block)
        if not (de or tm):
            continue
        name = re.sub(r'\s*Price:.*$', '', _clean(nm.group(1)) if nm else '').strip()
        desc = _clean(de.group(1)) if de else ''
        # Prefer an explicit "<n> AM/PM Start" in the description (early/late gun
        # notations live there); otherwise read the tile's own time element.
        times = []
        for m in TILE_START.finditer(desc):
            h, mi, ap = int(m.group(1)), int(m.group(2) or 0), m.group(3).lower()
            if ap == 'p' and h != 12:
                h += 12
            if ap == 'a' and h == 12:
                h = 0
            times.append(f"{h:02d}:{mi:02d}")
        if not times and tm:
            tm_txt = _clean(tm.group(1))
            m = re.search(r'(\d{1,2})(?::(\d{2}))?\s*([AP])\.?M\.?', tm_txt, re.I)
            if m:
                h, mi, ap = int(m.group(1)), int(m.group(2) or 0), m.group(3).lower()
                if ap == 'p' and h != 12:
                    h += 12
                if ap == 'a' and h == 12:
                    h = 0
                times.append(f"{h:02d}:{mi:02d}")
        if times:
            out.append({"name": name, "date": date, "times": times, "desc": desc or _clean(tm.group(1)) if tm else desc})
    return out
