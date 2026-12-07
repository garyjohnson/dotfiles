#!/usr/bin/env python3
"""
ics_build.py — turn a list of resolved race records into a valid .ics file.

This is the stable, site-independent half of the pipeline. A site adapter
produces JSON records conforming to the schema below; this script emits ICS.

Record schema (one dict per event):
    {
      "name":     "Dirty Snowflake",          # required
      "location": "Stow, OH",                 # optional
      "url":      "https://runsignup.com/…",  # optional
      "start":    "2027-01-23T10:00:00-05:00",# required unless allday
      "miles":    12,                         # optional; drives duration
      "duration_min": 180,                    # optional; overrides miles
      "allday":   false,                      # optional; date-range event
      "end":      "2027-05-31",               # required when allday
      "description": "…",                     # optional (auto-built if absent)
      "uid_salt": "…"                         # optional, for stable UIDs
    }

Duration rule (user's spec): the event starts at the ACTUAL race start and runs
for 30m per 5k of race distance (no lead-in, no trailing buffer). So a 5k
occupies 30m, a 10k 1h, a half 1.5h and a marathon 2.5h.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import re
import sys
from zoneinfo import ZoneInfo

DAYS = ["MO", "TU", "WE", "TH", "FR", "SA", "SU"]

PER_5K_MIN = 30
MI_PER_5K = 3.10686


def race_minutes(miles: float | None, override: int | None = None) -> int:
    """Event length in minutes: 30m per 5k of race distance.

    A `duration_min` on a record overrides the miles-based estimate.
    """
    if override is not None:
        return int(override)
    if miles is None:
        # Unknown distance: assume a single 5k block.
        return PER_5K_MIN
    blocks = max(1, round(miles / MI_PER_5K))
    return PER_5K_MIN * blocks


def parse_dt(value: str, tz: ZoneInfo) -> dt.datetime:
    """Parse ISO-8601; treat floating/naive values as local wall time in tz."""
    v = value.strip().replace("Z", "+00:00")
    d = dt.datetime.fromisoformat(v)
    if d.tzinfo is None:
        d = d.replace(tzinfo=tz)
    return d


def ics_escape(text: str) -> str:
    return (
        str(text)
        .replace("\\", "\\\\")
        .replace(";", "\\;")
        .replace(",", "\\,")
        .replace("\r\n", "\\n")
        .replace("\n", "\\n")
    )


def fold(line: str) -> str:
    """RFC 5545 line folding at 75 octets, continuation prefixed by a space."""
    raw = line.encode("utf-8")
    if len(raw) <= 75:
        return line
    chunks, first = [], raw[:75]
    chunks.append(first)
    rest = raw[75:]
    while rest:
        chunks.append(rest[:74])
        rest = rest[74:]
    return "\r\n ".join(c.decode("utf-8", "ignore") for c in chunks)


def stable_uid(record: dict) -> str:
    key = record.get("uid_salt") or "|".join(
        str(record.get(k, "")) for k in ("name", "start", "location")
    )
    return hashlib.sha1(key.encode("utf-8")).hexdigest()[:24] + "@race-calendar"


def _trim_num(v: str) -> str:
    """'10.0' -> '10', '5.0' -> '5', '3.10' -> '3.1'. Never strips a significant digit."""
    if "." in v:
        v = v.rstrip("0").rstrip(".")
    return v


def distance_tag(label: str) -> str | None:
    """Normalise one raw distance label to a short tag: '5K', '5mi', 'Half', 'Full'.

    Returns None for anything that isn't a distance (relays, timed events).
    """
    if not label:
        return None
    s = label.strip()
    low = s.lower()
    if re.search(r"\brelay\b", low) or re.search(r"\d+\s*(hour|hr)\b", low):
        return None
    # "3 x 2 Mile" = the race's legs multiply out (three 2-mile loops = 6mi).
    m = re.search(r"(\d+(?:\.\d+)?)\s*x\s*(\d+(?:\.\d+)?)\s*(k|km|mile|mi)\b", low)
    if m:
        total = float(m.group(1)) * float(m.group(2))
        unit = "K" if m.group(3).startswith("k") else "mi"
        return f"{total:g}{unit}"
    m = re.search(r"(\d+(?:\.\d+)?)\s*k\b", low)
    if m:
        return f"{_trim_num(m.group(1))}K"
    # Fractions: "1/4 Mile" is a quarter mile, NOT 4 miles. "1/2 Marathon" is
    # 13.1/2. Resolve before any bare-number match, or the numerator/denominator
    # pair reads as a whole number.
    frac = re.search(r"(\d+)\s*/\s*(\d+)\s*(mile|mi|marathon|k)\b", low)
    if frac:
        val = float(frac.group(1)) / float(frac.group(2))
        unit = frac.group(3)
        if unit == "marathon":
            return f"{_trim_num(f'{13.1 * val:g}')}mi"
        if unit == "k":
            return f"{_trim_num(f'{val:g}')}K"
        return f"{_trim_num(f'{val:g}')}mi"
    # An explicit distance number beats the words "half"/"marathon":
    # "Back Half 50 Mile" is a 50-mile race, not a half.
    m = re.search(r"(\d+(?:\.\d+)?)\s*(?:mi|mile)", low)
    if m:
        return f"{_trim_num(m.group(1))}mi"
    if "half" in low:
        return "Half"
    if "marathon" in low:
        return "Full"
    m = re.match(r"^\s*(\d+(?:\.\d+)?)\s*$", low)
    if m and 1 <= float(m.group(1)) <= 200:
        return f"{_trim_num(m.group(1))}mi"
    return None


def distances_suffix(rec: dict) -> str:
    """'5K, 10K' — the distinct distances for this event, short-normalised.

    Returns bare text with no parentheses; the caller formats it.
    Strips a leading '<Race Name>' prefix off each raw label, then normalises and
    de-duplicates, ordering shortest first.
    """
    raw: list[str] = list(rec.get("merged_from") or [])
    if not raw:
        single = rec.get("label")
        if single:
            raw = [single]

    name = (rec.get("name") or "").strip()
    tags: list[tuple[float, str]] = []
    for lbl in raw:
        clean = lbl.strip()
        # drop a leading copy of the race name ("Mo Fall 15k" -> "15k")
        if name and clean.lower().startswith(name.lower()):
            clean = clean[len(name):].strip(" -\u2013")
        tag = distance_tag(clean)
        if not tag:
            continue
        # sort key: numeric value in miles
        m = re.match(r"(\d+(?:\.\d+)?)(K|mi)$", tag)
        if m:
            v = float(m.group(1)) * (0.621371 if m.group(2) == "K" else 1)
        elif tag == "Half":
            v = 13.1
        else:
            v = 26.2
        tags.append((v, tag))
    seen, ordered = set(), []
    for _, tag in sorted(tags):
        if tag not in seen:
            seen.add(tag)
            ordered.append(tag)
    if not ordered:
        # fall back to the mile count when no label normalised
        if rec.get("miles"):
            return f"{rec['miles']:g}mi"
        return ""
    return ", ".join(ordered)


RUNNER = "\U0001F3C3"  # 🏃 man running
NOT_REGISTERED = "Not Registered"


def strip_trailing_distance(name: str, tags: str) -> str:
    """Drop a distance phrase already present at the end of the name.

    Many listings name the race with its distance ("Biggie 5k", "Towpath Half
    Marathon"). Repeating it as the distance tag reads as "Biggie 5k 5K", so
    trim the trailing phrase when every reported tag is already stated there.
    """
    if not name or not tags:
        return name
    wanted = [t.strip() for t in tags.split(",") if t.strip()]
    # A tag is a normalised form of a phrase that appears in the name; map back
    # so "Half" can match the "Half Marathon" written in the title.
    aliases = {
        "Half": [r"half\s+marathon", r"half"],
        "Full": [r"marathon"],
    }
    out = name
    for tag in list(wanted):
        pats = aliases.get(tag) or [re.escape(tag)]
        for pat in pats:
            m = re.search(
                r"[\s,\-\u2013(/&]*" + pat + r"(?:\s+(?:Run|Walk|Race|Races|Trail|Loop|Loops))?\s*$",
                out,
                re.I,
            )
            if m and m.start() > 0:
                out = out[: m.start()].rstrip(" ,-/\u2013&")
                break
    return out or name


def runner_summary(rec: dict) -> str:
    """'🏃 Dirty Dash 10K (Not Registered)' — emoji, name, distances, status.

    Distances are bare (no parentheses) and the status is the parenthetical.
    Non-race entries (all-day virtual challenges) get none of this decoration.
    """
    name = rec.get("name", "")
    if rec.get("allday"):
        return name
    dists = distances_suffix(rec)
    name = strip_trailing_distance(name, dists)
    head = f"{RUNNER} {name}" + (f" {dists}" if dists else "")
    status = rec.get("status", NOT_REGISTERED)
    return f"{head} ({status})" if status else head


def emit_event(
    rec: dict,
    tz: ZoneInfo,
    tz_name: str,
    lines: list[str],
    stamp: str,
    alarm: bool,
) -> int:
    name = rec["name"]
    location = rec.get("location", "")
    url = rec.get("url", "")
    desc = rec.get("description") or build_description(rec, tz)
    allday = bool(rec.get("allday"))

    lines.append("BEGIN:VEVENT")
    lines.append(fold(f"UID:{stable_uid(rec)}"))
    lines.append(f"DTSTAMP:{stamp}")

    if allday:
        start_d = dt.date.fromisoformat(rec["start"][:10])
        # DTEND for all-day is exclusive.
        end_d = dt.date.fromisoformat(rec["end"][:10])
        lines.append(f"DTSTART;VALUE=DATE:{start_d.strftime('%Y%m%d')}")
        lines.append(f"DTEND;VALUE=DATE:{end_d.strftime('%Y%m%d')}")
    else:
        start = parse_dt(rec["start"], tz)
        # An explicit `end` wins: upstream (merge.py) already applied the
        # 30m-per-5k rule and the 6h cap. Only compute a length when absent,
        # so the two halves can't disagree (and double-apply the cap).
        if rec.get("end"):
            end = parse_dt(rec["end"], tz)
            s = start
        else:
            block = race_minutes(rec.get("miles"), rec.get("duration_min"))
            s = start
            end = s + dt.timedelta(minutes=block)
        lines.append(f"DTSTART;TZID={tz_name}:{s.strftime('%Y%m%dT%H%M%S')}")
        lines.append(f"DTEND;TZID={tz_name}:{end.strftime('%Y%m%dT%H%M%S')}")
        if alarm:
            lines += [
                "BEGIN:VALARM",
                "TRIGGER:-PT30M",
                "ACTION:DISPLAY",
                fold(f"DESCRIPTION:{ics_escape(name)}"),
                "END:VALARM",
            ]

    lines.append(fold(f"SUMMARY:{ics_escape(runner_summary(rec))}"))
    if location:
        lines.append(fold(f"LOCATION:{ics_escape(location)}"))
    if desc:
        lines.append(fold(f"DESCRIPTION:{ics_escape(desc)}"))
    if url:
        lines.append(fold(f"URL:{url}"))
    lines.append("STATUS:CONFIRMED")
    lines.append("TRANSP:TRANSPARENT" if allday else "TRANSP:OPAQUE")
    lines.append(fold("CATEGORIES:" + ("Virtual Challenge" if allday else "Race")))
    lines.append("END:VEVENT")
    return 1


def build_description(rec: dict, tz: ZoneInfo) -> str:
    bits = [rec["name"]]
    if rec.get("location"):
        bits.append(f"at {rec['location']}")
    if not rec.get("allday") and rec.get("start"):
        # Show the wall-clock race time in the calendar's own timezone, with the
        # proper abbreviation (EST/EDT). Normalise into `tz` first: an ISO string
        # carrying an offset formats as "UTC-05:00" if used as-is.
        t = parse_dt(rec["start"], tz).astimezone(tz)
        bits.append(f"Race start {t.strftime('%-I:%M %p %Z')}")
    # Distances live in the SUMMARY as a parenthetical; only repeat them here
    # when there is exactly one and it is unambiguous.
    tags = distances_suffix(rec).strip()
    if tags and "," not in tags:
        bits.append(f"Distance {tags}")
    if rec.get("status"):
        bits.append(rec["status"])
    if rec.get("notes"):
        bits.append(str(rec["notes"]))
    return ". ".join(b for b in bits if b) + "."


def vtimezone_block(tz_name: str) -> list[str]:
    """Minimal correct US Eastern VTIMEZONE (covers the WRR use case)."""
    return [
        "BEGIN:VTIMEZONE",
        f"TZID:{tz_name}",
        "BEGIN:DAYLIGHT",
        "TZOFFSETFROM:-0500",
        "TZOFFSETTO:-0400",
        "TZNAME:EDT",
        "DTSTART:19700308T020000",
        "RRULE:FREQ=YEARLY;BYMONTH=3;BYDAY=2SU",
        "END:DAYLIGHT",
        "BEGIN:STANDARD",
        "TZOFFSETFROM:-0400",
        "TZOFFSETTO:-0500",
        "TZNAME:EST",
        "DTSTART:19701101T020000",
        "RRULE:FREQ=YEARLY;BYMONTH=11;BYDAY=1SU",
        "END:STANDARD",
        "END:VTIMEZONE",
    ]


def build(records: list[dict], cal_name: str, tz_name: str, alarm: bool = True) -> str:
    tz = ZoneInfo(tz_name)
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//dotfiles//race-calendar-to-ics//EN",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        fold(f"X-WR-CALNAME:{ics_escape(cal_name)}"),
        f"X-WR-TIMEZONE:{tz_name}",
    ]
    # Deduplicate on (name, start).
    seen, uniq = set(), []
    for r in records:
        k = (r.get("name"), r.get("start"))
        if k in seen:
            continue
        seen.add(k)
        uniq.append(r)
    uniq.sort(key=lambda r: (r.get("allday", False), str(r.get("start", ""))))
    lines += vtimezone_block(tz_name)
    n = 0
    for rec in uniq:
        n += emit_event(rec, tz, tz_name, lines, stamp, alarm)
    lines.append("END:VCALENDAR")
    return "\r\n".join(lines) + "\r\n", n


def main() -> int:
    ap = argparse.ArgumentParser(description="Build an .ics from resolved race records.")
    ap.add_argument("records", help="JSON file: a list of record dicts (or {\"events\": [...]})")
    ap.add_argument("-o", "--output", default="races.ics")
    ap.add_argument("--cal-name", default="Race Calendar")
    ap.add_argument("--timezone", default="America/New_York")
    ap.add_argument("--no-alarm", action="store_true", help="omit 30m-before VALARM")
    args = ap.parse_args()

    data = json.load(open(args.records))
    records = data["events"] if isinstance(data, dict) else data
    text, n = build(records, args.cal_name, args.timezone, alarm=not args.no_alarm)
    with open(args.output, "w", newline="") as fh:
        fh.write(text)
    print(f"wrote {n} events to {args.output}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
