# Scripts

Three general pieces + one site adapter. No per-race hardcoding: every start
time and distance is extracted from the source at run time.

| File | Role |
|---|---|
| `prosestart.py` | **Extraction.** Finds per-distance start times on a RunSignup page via three general strategies: event tiles (`rsuEventTile__*`, authoritative name↔start pairing), the `NAME &mdash; DATE at TIME TZ` list, and prose (`Start Time:`, `H:MM start`). |
| `merge.py` | **Merge rule.** Groups races by overlap; merges overlapping windows into earliest-start + longest-distance, else splits. Applies 30m per 5k, drops <5K, caps at 6h. |
| `ics_build.py` | **Emit.** Records → valid ICS (line folding, VTIMEZONE, UIDs, alarms, dedupe). Honours an explicit `end` if present. |
| `adapter_wrr.py` | **Site adapter** for westernreserveracing.com: pulls the calendar JSON, then runs the extraction + merge. A worked example of the adapter pattern; not needed for other sites. |

## Site-agnostic usage

Any calendar can be turned into an ICS by producing a `records.json` and calling
`ics_build.py`:

```json
[{"name":"Bobcat","location":"Burr Oak State Park, OH","url":"https://…",
  "start":"2027-11-06T08:00:00-04:00","miles":26.2}]
```

`ics_build.py` derives length as 30m per 5k when `end` is absent. Provide `end`
to control it exactly.
