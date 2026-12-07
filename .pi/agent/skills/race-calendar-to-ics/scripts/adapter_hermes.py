#!/usr/bin/env python3
"""
adapter_hermes.py — Hermes Sports & Events -> records.json

Site: https://www.hermescleveland.com/calendar/list/  (and /page/N/)

This is a WordPress + The Events Calendar (Tribe) site, so rather than scraping
the list HTML (which paginates and is JS-enhanced) we use the plugin's own REST
API, which returns clean JSON with real start times, timezone, venue, distance
categories and the linked RunSignup page:

    /wp-json/tribe/events/v1/events?per_page=50&page=N&start_date=…&end_date=…

Note: the endpoint sits behind ModSecurity and 406s a bare curl. It needs a
browser-ish User-Agent AND `Accept: application/json`.

Distances come from, in order:
  1. `categories` (taxonomy terms like "5K", "Half Marathon")
  2. the title ("Biggie 5k", "Aurora Turkey Trot 5K")
  3. the linked RunSignup page (prosestart) when the first two yield nothing

The events API gives ONE start per event (not per distance), so an event whose
races all start together naturally merges; where the RunSignup page carries
separate guns, those are used instead and the merge rule applies normally.
"""
from __future__ import annotations

import datetime as dt
import html
import json
import re
import sys
import time
import urllib.request
from zoneinfo import ZoneInfo

sys.path.insert(0, "/Users/garyjohnson/.pi/agent/skills/race-calendar-to-ics/scripts")
from merge import collapse  # noqa: E402
from ics_build import distance_tag  # noqa: E402
from prosestart import parse_tiles  # noqa: E402

TZ = ZoneInfo("America/New_York")
API = "https://www.hermescleveland.com/wp-json/tribe/events/v1/events"
UA = {
    # ModSecurity 406s without a browser-like UA + Accept.
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/120 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
}
UPSTREAM_UA = {"User-Agent": "Mozilla/5.0"}


def fetch_json(url: str, tries: int = 3) -> dict:
    last = None
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers=UA)
            return json.load(urllib.request.urlopen(req, timeout=60))
        except Exception as ex:  # transient 406/5xx -> retry
            last = ex
            time.sleep(2 * (i + 1))
    raise RuntimeError(f"failed to fetch {url}: {last}")


def fetch_text(url: str) -> str:
    req = urllib.request.Request(url, headers=UPSTREAM_UA)
    return urllib.request.urlopen(req, timeout=45).read().decode("utf-8", "replace")


def clean_title(t: str) -> str:
    t = html.unescape(t)
    t = re.sub(r"&#\d+;", "'", t)
    return re.sub(r"\s+", " ", t).strip()


def miles(text: str) -> float | None:
    """Miles from a label/title, via the shared distance_tag normaliser."""
    if not text:
        return None
    tag = distance_tag(text)
    if not tag:
        return None
    m = re.match(r"(\d+(?:\.\d+)?)(K|mi)$", tag)
    if m:
        v = float(m.group(1))
        return round(v * 0.621371, 2) if m.group(2) == "K" else v
    return {"Half": 13.1, "Full": 26.2}.get(tag)


def distances_from_category(ev: dict) -> list[tuple[str, float]]:
    """Distances from taxonomy terms. Some sites put the whole race title in the
    term name ("Cleveland Metroparks Veterans Day 5k presented by ..."), so the
    label is normalised to a short tag rather than used verbatim."""
    out = []
    title = clean_title(ev.get("title", ""))
    for c in ev.get("categories") or []:
        nm = clean_title(c.get("name", ""))
        if not nm or nm.lower() == title.lower():
            # a term that is just the title carries no usable label
            continue
        # A term that merely restates the title (the title plus a sponsor suffix,
        # or the title with punctuation trimmed) also carries no usable label.
        norm = lambda s: re.sub(r"[^a-z0-9]+", "", s.lower())
        if norm(nm) and norm(title).startswith(norm(nm)) or (
            len(norm(nm)) > 12 and norm(nm).startswith(norm(title)[:12])
        ):
            continue
        mi = miles(nm)
        if mi is not None and mi >= 3.1068:
            out.append((distance_tag(nm) or nm, mi))
    # If every term restated the title, fall back to the title's own distances.
    if not out:
        out = distances_from_title(title)
    return out


def distances_from_title(title: str) -> list[tuple[str, float]]:
    """Pull distance tokens out of a title ('Aurora Turkey Trot 5K and ...').

    Labels are the normalised distance tags ("5K", "10K", "Half"), NOT the raw
    matched text or the title, so the SUMMARY reads cleanly and never repeats the
    race name back to itself.
    """
    out = []
    for m in re.finditer(r"(\d+(?:\.\d+)?)\s*[kK]\b", title):
        tag = distance_tag(m.group(0))
        mi = miles(m.group(0))
        if tag and mi and mi >= 3.1068:
            out.append((tag, mi))
    for m in re.finditer(r"(\d+(?:\.\d+)?)\s*[Mm]iles?\b", title):
        tag = distance_tag(m.group(0))
        mi = miles(m.group(0))
        if tag and mi and mi >= 3.1068:
            out.append((tag, mi))
    for pat, tag in ((r"Half\s*Marathon", "Half"), (r"\bMarathon\b", "Full")):
        if re.search(pat, title, re.I):
            mi = miles(tag)
            if mi:
                out.append((tag, mi))
    # de-dup preserving order
    seen, uniq = set(), []
    for nm, mi in out:
        if nm.lower() in seen:
            continue
        seen.add(nm.lower())
        uniq.append((nm, mi))
    return uniq


def venue_of(ev: dict) -> str:
    v = ev.get("venue")
    if isinstance(v, list):
        v = v[0] if v else None
    if not isinstance(v, dict):
        return ""
    bits = [v.get("venue"), v.get("address"), v.get("city"), v.get("state")]
    return ", ".join(b for b in bits if b)


def google_cal_url(ev: dict) -> str:
    """Tribe exposes a ready-made Google Calendar link; reuse it if present."""
    for k in ("gcal", "google_calendar"):
        if ev.get(k):
            return ev[k]
    return ev.get("url", "")


def main() -> int:
    start = sys.argv[1] if len(sys.argv) > 1 else "2026-11-01"
    end = sys.argv[2] if len(sys.argv) > 2 else "2028-01-01"

    events, page = [], 1
    while True:
        d = fetch_json(
            f"{API}?per_page=50&page={page}&start_date={start}&end_date={end}"
        )
        events.extend(d.get("events", []))
        total_pages = d.get("total_pages") or 1
        print(f"  page {page}/{total_pages}: +{len(d.get('events', []))}", file=sys.stderr)
        if page >= total_pages or not d.get("events"):
            break
        page += 1

    page_cache: dict[str, str] = {}
    out, unresolved, skipped = [], [], []
    for ev in events:
        title = clean_title(ev.get("title", ""))
        raw_start = ev.get("start_date") or ""
        if not raw_start:
            continue
        if ev.get("all_day"):
            skipped.append(title)  # not a timed race
            continue
        naive = dt.datetime.fromisoformat(raw_start)
        date = naive.date().isoformat()
        url = ev.get("website") or ev.get("url") or ""
        loc = venue_of(ev)

        per_dist: list[tuple[dt.datetime, str, float]] = []
        # Prefer per-distance guns from RunSignup when the page offers them.
        if url and "runsignup" in url:
            if url not in page_cache:
                try:
                    page_cache[url] = fetch_text(url)
                except Exception:
                    page_cache[url] = ""
            page = page_cache[url]
            if page:
                for t in parse_tiles(page, date):
                    mi = miles(t["name"])
                    if mi is None or mi < 3.1068:
                        continue
                    # Tile names are sometimes the whole race title (so the label
                    # would echo the event name). Keep a short normalised tag
                    # instead; fall back to the raw name only if it can't be
                    # normalised.
                    tag = distance_tag(t["name"])
                    label = tag if tag else t["name"]
                    hh, mm = map(int, t["times"][-1].split(":"))
                    per_dist.append(
                        (naive.replace(hour=hh, minute=mm, tzinfo=TZ), label, mi)
                    )

        if not per_dist:
            dists = distances_from_category(ev) or distances_from_title(title)
            if not dists:
                unresolved.append((title, date))
                continue
            for nm, mi in dists:
                # label = normalised tag, so the summary never echoes the title
                per_dist.append((naive.replace(tzinfo=TZ), distance_tag(nm) or nm, mi))

        races = [
            {
                "name": title,
                "start": s,
                "miles": mi,
                "label": nm,
                "location": loc,
                "url": url,
            }
            for s, nm, mi in per_dist
        ]
        out.extend(collapse(races))

    ser = [
        {**r, "start": r["start"].isoformat(), "end": r["end"].isoformat()}
        for r in out
    ]
    json.dump(ser, open("records_hermes.json", "w"), indent=1)
    print(f"\n{len(ser)} events | {len(unresolved)} unresolved | {len(skipped)} all-day skipped")
    for t, d in unresolved:
        print(f"  ! {d} {t}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
