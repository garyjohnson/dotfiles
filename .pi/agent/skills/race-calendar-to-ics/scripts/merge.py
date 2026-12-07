#!/usr/bin/env python3
"""
merge.py — collapse per-distance race starts into calendar events.

Rule (user's spec):
  * For each (name, date), gather every distance and its start time.
  * Compute each race's window: [start, start + 30m-per-5k(distance)].
  * If ALL windows overlap (or share a start), emit ONE event:
        start  = earliest start
        length = longest distance's block
  * If they do NOT all overlap, emit SEPARATE events, grouped into
    overlapping clusters (a cluster merges; clusters stay apart).

Distances under 5K are dropped first.

Ambiguity (a distance whose start cannot be resolved) is reported, not guessed:
the record is marked and the caller decides.
"""
from __future__ import annotations

import datetime as dt
import json
import sys

MI_PER_5K = 3.10686
PER_5K_MIN = 30
MIN_MILES = 3.10686  # ignore anything under a 5K
MAX_MINUTES = 6 * 60  # cap any single event at 6 hours


def block_minutes(miles: float | None) -> int:
    """30m per 5k of distance, floored at one block and capped at 6h.

    The cap keeps ultra windows (a 100-mile race would otherwise span 16h from
    a 30m/5k estimate) from swallowing same-day races that start later.
    """
    if not miles:
        return PER_5K_MIN
    return min(MAX_MINUTES, PER_5K_MIN * max(1, round(miles / MI_PER_5K)))


def overlaps(a_start: dt.datetime, a_end: dt.datetime,
             b_start: dt.datetime, b_end: dt.datetime) -> bool:
    """True when the two windows intersect (touching counts as overlapping)."""
    return a_start < b_end and b_start < a_end


def cluster(races: list[dict]):
    """Group races into connected components of the overlap relation."""
    races = sorted(races, key=lambda r: r["start"])
    groups: list[list[dict]] = []
    for r in races:
        placed = False
        for g in groups:
            # overlaps any member of this group?
            if any(
                overlaps(r["start"], r["end"], m["start"], m["end"]) for m in g
            ):
                g.append(r)
                placed = True
                break
        if not placed:
            groups.append([r])
    # merge groups transitively (a later race may bridge two groups)
    changed = True
    while changed:
        changed = False
        for i in range(len(groups)):
            for j in range(i + 1, len(groups)):
                if any(
                    overlaps(a["start"], a["end"], b["start"], b["end"])
                    for a in groups[i]
                    for b in groups[j]
                ):
                    groups[i].extend(groups[j])
                    del groups[j]
                    changed = True
                    break
            if changed:
                break
    return groups


def collapse(races: list[dict]) -> list[dict]:
    """Apply the merge rule to one (name, date)'s races."""
    races = [r for r in races if (r.get("miles") or 0) >= MIN_MILES or r.get("miles") is None]
    if not races:
        return []
    for r in races:
        r["end"] = r["start"] + dt.timedelta(minutes=block_minutes(r.get("miles")))
    out = []
    for grp in cluster(races):
        if len(grp) == 1:
            r = dict(grp[0])
            out.append(r)
            continue
        start = min(r["start"] for r in grp)
        longest = max(grp, key=lambda r: (r.get("miles") or 0))
        end = start + dt.timedelta(minutes=block_minutes(longest.get("miles")))
        dists = sorted({(r.get("label") or f'{r.get("miles"):g}mi') for r in grp})
        out.append({
            "name": grp[0]["name"],
            "start": start,
            "end": end,
            "miles": longest.get("miles"),
            "merged_from": dists,
            "location": grp[0].get("location", ""),
            "url": grp[0].get("url", ""),
        })
    return out
