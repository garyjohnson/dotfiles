---
name: race-calendar-to-ics
description: Turn a race/event calendar web page into an .ics file of real timed calendar events, with one event per race distance, following the user's timing rules (30m per 5k, capped at 6h, overlapping races merged, anything under 5k ignored). Use when the user gives a race calendar or event listing URL and asks to convert it to a calendar file / ICS / "add these to my calendar" (e.g. "build an ICS with all these events", "convert this race calendar to events I can import", "make an ics from this event-calendar page"). Handles RunSignup-backed sites and generic HTML calendars.
---

# Race calendar → ICS

Convert an event-calendar page into an importable `.ics` of **timed** events.

## Timing rules (user's spec — all four matter)

1. **One event per distance.** A race offering a 10K and a half is two events,
   not one. The distance *is* the event.
2. **Ignore anything under 5K.** 1-mile fun runs, mile relays, etc. are dropped.
3. **Length = 30m per 5k**, rounded to the nearest 5k block, minimum one block.
   No lead-in buffer, no trailing buffer. The event starts at the actual race
   start. (10K → 1h, half → 2h, marathon → 4h.)
4. **Cap at 6h** and **merge overlapping races** — see below.

## Summary format (user's spec)

Every race summary is `🏃 <Name> <distances> (Not Registered)`:

```
🏃 Frosty 5mi (Not Registered)
🏃 Flirt with Dirt 10K (Not Registered)      # split from the half by the overlap rule
🏃 Mo Spring 15K, Half, Full (Not Registered)
🏃 Burning River Full, 50mi, 100mi (Not Registered)
```

- `🏃` (U+1F3C3) prefix on races; **not** on non-race/all-day entries.
- Distances are **bare, no parentheses**, after the name, **shortest first**,
  de-duplicated, normalised: `5K`, `15K`, `5mi`, `10mi`, `Half`, `Full`
  (a marathon → `Full`). Only distances that survived the <5K filter and merge.
- `(Not Registered)` is appended **by default** to every race. It is the
  parenthetical; distances are not. Set a record's `status` to override it, or
  to empty string to drop it.

Normalisation lives in `ics_build.distance_tag()` / `distances_suffix()`;
assembly in `runner_summary()`.
**The adapter must reuse `distance_tag`** for its own mile maths, or the summary
and the duration will disagree.

### Merge/split rule

For each race day, compute each distance's window `[start, start + length)`:

- If windows **overlap**, emit **one** event: start = **earliest** start,
  length = **longest** distance's block (subject to the 6h cap).
- If they **don't overlap**, emit **separate** events.

The 6h cap exists because of this interaction: a 100-mile race would otherwise
span 16h at 30m/5k and swallow every later race that day. With the cap, Burning
River correctly splits into a 4am–10am morning block (100M/50M/Marathon merged)
and a separate 4–6pm Back Half 50M.

Worked examples from WRR:
- Frosty (1 Mile + 5 Mile, same morning) → 1-mile dropped, one 5-mile event.
- Flirt with Dirt (10K 8:00, Half 10:30, no overlap) → **two** events.
- Fools (10K/Half/Marathon, all 8:00) → **one** merged marathon-length event.

## The pipeline

Deliberately split so the reusable parts are site-independent:

| File | Role |
|---|---|
| `scripts/prosestart.py` | **Extraction** — general per-distance start times from a RunSignup page (two tile templates + the `&mdash;` list + prose) |
| `scripts/merge.py` | **Merge rule** — overlap grouping, 30m/5k, <5K filter, 6h cap |
| `scripts/ics_build.py` | **Emit** — records → valid ICS, plus distance normalisation and summary formatting |
| `scripts/adapter_wrr.py` | **Site adapter** — westernreserveracing.com (Squarespace) |
| `scripts/adapter_hermes.py` | **Site adapter** — hermescleveland.com (WordPress + The Events Calendar) |

```bash
python3 scripts/adapter_wrr.py          # site adapter -> records_final.json
python3 scripts/ics_build.py records_final.json -o ~/Downloads/races.ics \
    --cal-name "WRR Race Calendar"
```

## Step 1 — Find where the events live

Most "calendar" pages render client-side, so scraping the HTML yields an empty
shell. Identify the platform and prefer its data source:

```bash
curl -sL "$URL" | grep -oiE 'squarespace|wordpress|tribe_events|wix|drupal' | sort -u
grep -oE 'https?://[^"'"'"' ]*(events|calendar|api)[^"'"'"' ]*' page.html | sort -u
```

- **Squarespace** calendar blocks are client-rendered; find the widget/`data.*`
  script (WRR exposes a clean JSON API this way).
- **WordPress + The Events Calendar (Tribe)** exposes a REST API — see below.
- Prefer a JSON API over HTML in all cases.

### The Events Calendar (Tribe) REST API

A huge shortcut when present: `/wp-json/tribe/events/v1/events`. It returns real
start times, timezone, venue, distance **categories** and the linked event site,
with proper pagination (`total_pages`), so multi-page calendars come free.

```
/wp-json/tribe/events/v1/events?per_page=50&page=N&start_date=…&end_date=…
```

**It sits behind ModSecurity and returns `406 Not Acceptable` to a bare curl.**
Send a browser-like `User-Agent` *and* `Accept: application/json, text/plain, */*`.
Also note the site's own ICS feed (`?ical=1`) typically covers only upcoming
events — the REST API is the complete record.

Caveats of that API: it gives **one start per event, not per distance**; and
`categories` is often empty or holds the whole race title as the "distance", so
be ready to fall back to the title or the RunSignup page.

## Step 2 — Get per-distance start times (the real work)

Calendar feeds usually give **dates only**. Start times come from the linked
RunSignup page, which offers three general patterns (all implemented in
`prosestart.py`, tried in this order):

1. **Event tiles** — `rsuEventTile__header` (name) + `rsuEventTile__description`
   (`"5:30 AM Start"`) **or** `rsuEventTile__time` (`"9:00AM EST"`). The
   authoritative name↔start pairing. Two templates exist in the wild:
   - older: header/description hold the name and a `"<n> AM/PM Start"` phrase
   - newer: header is an `<h2>` and the clock lives in `rsuEventTile__time`
   
   Match both. For `"2:00/4:00 AM Start"` (early/late gun), take the later.
   Tiles are **not date-scoped** — a series page lists every date's tile, so
   filter by any weekday named in the tile, and ignore unmarked tiles when
   weekday-marked ones exist for today.
2. **The `&mdash;` list** — every distance on the site as
   `<b>Name</b> &mdash; Jun 12, 2027 at 8:00am EDT`. Excellent coverage.
3. **Prose** — `Start Time: 6:15pm` (event-tile field) or `H:MM start` inline.

Also parse `<script type="application/ld+json">` `SportsEvent` nodes, which carry
timestamps with UTC offsets when present.

### Distance labels

`distances[]` from the feed is the cleanest source (`{"label": "15K", "miles": 9.32}`),
but the feed uses **sentinels** for non-distance events: `"2P Relay" → 800`,
`"4 Hour" → 900`. Never trust `miles` alone — validate the label:

- reject `relay`, `N Hour`, `"3x2 Mile"` patterns
- `K` → km→mi, `Half Marathon` → 13.1, `Marathon` → 26.2, `N Mile` → N
- a bare trailing number means miles ("Frosty 5")
- **fractions divide**: `1/4 Mile` → 0.25mi, `1/2 Marathon` → 6.55mi
- **`N x M` multiplies**: `3 x 2 Mile` → 6mi

## Step 3 — Build and verify

Always validate before delivering. `icalendar` is usually absent; use a throwaway
venv (PEP 668 blocks `pip install --user` on Homebrew Python):

```bash
python3 -m venv /tmp/icsvenv && /tmp/icsvenv/bin/pip install -q icalendar
/tmp/icsvenv/bin/python -c "
from icalendar import Calendar
import datetime as dt, zoneinfo
TZ=zoneinfo.ZoneInfo('America/New_York')
c=Calendar.from_ical(open('races.ics','rb').read())
evs=[e for e in c.walk('VEVENT')]
print('parsed:',len(evs))
print('all-day:',len([e for e in evs if not isinstance(e.get('DTSTART').dt,dt.datetime)]))
print('over 6h:',[e.get('SUMMARY') for e in evs
                  if (e.get('DTEND').dt-e.get('DTSTART').dt).total_seconds()>6*3600])
for e in sorted(evs,key=lambda e:e.get('DTSTART').dt):
    s=e.get('DTSTART').dt; en=e.get('DTEND').dt
    print(f'{s.astimezone(TZ).strftime(\"%a %Y-%m-%d %H:%M %Z\")} -> {en.astimezone(TZ).strftime(\"%H:%M\")} [{en-s}] {e.get(\"SUMMARY\")}')
"
```

Check: **zero all-day events**, **nothing over 6h**, no event at 00:00, and DST is
right (Dec–Feb `EST`, Mar–Nov `EDT`). The `VTIMEZONE` in `ics_build.py` handles
this; a naive UTC offset breaks it.

## Step 4 — Deliver

Write to `~/Downloads/<name>.ics`. Import by double-clicking into Calendar, or
Fastmail → Settings → Calendars → Import/Export.

## Judgment calls

The user is fine with reasoned calls on ambiguity, but they must be **surfaced,
not silent**. Report them when you deliver:

- A race with no distance ≥5K (e.g. Dirty Snowflake: a 4-Hour timed event plus a
  3x2 Mile and a relay) qualifies for nothing. Say so and either omit it or ask.
- Ambiguous early/late gun times — prefer the main (later) gun.
- Virtual/date-range challenges are not single-day events; omit them.
- Multi-distance pages where prose gives no clear label — fall back to feed
  labels, longest first.

## Site-specific notes

- **Western Reserve Racing**: page is a Squarespace block; data is
  `https://data.westernreserveracing.com/api/calendar`. Each `register_url` is a
  RunSignup page. Run `adapter_wrr.py`.
- **Hermes Sports & Events** (`hermescleveland.com/calendar/list/`, paginated at
  `/page/N/`): WordPress + The Events Calendar. Use the Tribe REST API
  (`adapter_hermes.py`) — the list HTML paginates and the site's `?ical=1` feed
  only carries upcoming events. Distances come from `categories`, then the
  title, then the RunSignup page, in that order.
- `prosestart.py` patterns are RunSignup-wide, not site-specific.

## Gotchas

- **Event tiles are not date-scoped.** A series page lists `10 Mile - Saturday`
  and `10 Mile - Sunday` together; using the earliest across both silently moves
  a Sunday race to Saturday's gun. Weekend-marked tiles need a weekday filter,
  and unmarked tiles must be ignored once weekday-marked ones exist.
- **Two RunSignup tile templates.** Some pages put the name in an `<h2>` and the
  clock in `rsuEventTile__time` (with a nested `<span class="sr-only">Time:</span>`
  that a narrow tag-close regex stops on, capturing the literal word `Time:`).
  Match any tag and search for the clock inside the slice.
- **A category term can be the whole race title** rather than a distance
  ("Cleveland Metroparks Veterans Day 5k presented by …"). Detect that and derive
  a short tag instead of echoing the title into the summary.
- **Fractions and multipliers both exist.** `1/4 Mile` is 0.25mi (not 4mi) and
  `3 x 2 Mile` is 6mi (not a relay). Resolve both before any bare-number match.
- **`N x M <unit>` is a distance that multiplies.** "3 x 2 Mile" (three 2-mile
  loops) is **6mi**, not a relay. Rejecting `\d+x\d+` outright drops a real race;
  the feed's own `miles: 1` for that label is also wrong, so derive it.
- **`rstrip('0')` on a distance loses significant digits.** `"10K".rstrip('0')`
  → `"1K"`, and `"100 Mile"` → `"1mi"`. Only strip a trailing `.0`, never bare
  zeros (`_trim_num` does this correctly).
- **An explicit distance number beats the words "half"/"marathon".**
  "Back Half 50 Mile" is a **50mi** race. Checking `"half" in label` before the
  numeric pattern silently turns it into 13.1mi — which then produced a 2h block
  instead of the correct 6h (capped) one. Order the checks: number first, then
  the words.
- **One parser for distances.** The adapter and the emitter each had their own
  `miles()` and they disagreed. Have the adapter import `distance_tag`.
- **Never compute duration twice.** `merge.py` applies the 30m/5k rule *and* the
  6h cap and writes an explicit `end`; `ics_build.py` must honour that `end`
  rather than recomputing from `miles`. (It didn't, briefly: Burning River came
  out 16h in the ICS while the records file said 6h.)
- **Format times in the calendar's own timezone.** `strftime('%Z')` on a datetime
  parsed from an ISO string with an offset prints `UTC-05:00`, not `EST`;
  `.astimezone(tz)` first.
- Feed `distances[].miles` sentinels (800/900) pass a naive `miles >= 5K` filter.
  Validate the **label**, not just the number.
- The `&mdash;` list name group must allow `</b>` and whitespace before the
  dash — a naive `[A-Za-z0-9]` class silently matches nothing.
- Deduplicate on `(time, label)`, not time alone — several distances share a gun.
