# Homelab notes: format and rules

Load this whenever you create, edit, or reorganize anything under
`~/repositories/obsidian-notes/Notes/Homelab/`. It defines the per-system
"top level" note shape so every system reads the same way.

## Layout: one folder per system

```
Notes/Homelab/
  Homelab.md                   # index + embedded Systems.base view
  Systems.base                 # Bases query: reads frontmatter, powers the tables
  IPs.md                       # authoritative inventory — not a system note
  TODOs.md                     # TODO rollup: live search query + curated list
  Backups.md                   # cross-system topic
  <System>/<System>.md         # THE top level note (named after the folder)
  <System>/<sub-note>.md       # detail notes, one topic each
  <System>/2026-12-01 <thing> broke.md    # dated incident note
```

`Homelab.md` and `Systems.base` are infrastructure, not system notes — a new
system gets a folder, not a row in a hand-maintained table. Never rebuild a
manual table of systems; the base already does it.

**Don't prefix note filenames to control sort order.** Obsidian renders the
filename as the note's title, so `_Homelab.md` displays as "_Homelab". If folder
ordering matters, that's a plugin's job (Folder notes, Custom Sort), not the
filename's.

- Folder name = top level note name = the system's common name (`SigNoz`,
  `Plex`, `caddy-public`, `proxmox01`, `TrueNAS`). Match casing used in `IPs.md`.
- A **system** is a host, VM, container, appliance, or a service big enough to
  own its own infrastructure. `caddy-public` is a system. `Caddy Certs` is not —
  it's policy that happens to live on caddy.
- Cross-system topics stay at the Homelab root (`Backups.md`, `TODOs.md`).
- Sub-notes are cheaper than sections. If a section grows past a screen and has
  its own setup/ops story, promote it to a sub-note and leave a one-line pointer.

## Visual marking: the ⭐ on system notes

The file explorer marks every top-level system note with a ⭐ so it's
distinguishable from its sub-notes. This is a CSS snippet, not a filename or
plugin convention:

`.obsidian/snippets/folder-icons.css` (enabled in `appearance.json`)

```css
.nav-file-title[data-path="Notes/Homelab/SigNoz/SigNoz.md"] .nav-file-title-content::before,
… { content: "⭐ "; }
```

**When you create a new system note, add its selector to that snippet.** The
list uses **exact paths**, deliberately not `^=` prefix matching — a prefix would
star the folder's incident and sub-notes too. Append to the existing comma-
separated group in the snippet's Homelab block, and reload Obsidian (`Cmd+R`) to
see it.

Do not "helpfully" add the star to sub-notes or to `Homelab.md`/`IPs.md` — only
`<System>/<System>.md` files, one selector each, same glyph for all. The snippet's
header comment explains the file's intent; keep it accurate.

## The top level note template

Top level notes carry **YAML frontmatter** (this powers the live tables in `Homelab.md`
via `Systems.base`) plus the body structure below. Keep both — the body table is for
reading as plain markdown, the frontmatter is for querying.

```yaml
---
system: "SigNoz"          # matches the folder + filename
kind: service              # hypervisor | network | storage | service | hardware
ip: "192.168.14.31"
host: "proxmox01 — CT 102"
role: "Observability backend (traces/metrics/logs)"
setup: "2026-03"           # YYYY-MM, or "unknown"
status: running            # running | stopped | retired | in progress | broken | unknown
ui: "https://signoz.home.usefulbits.io"   # omit if there is no web UI
---
```

**`ui` is the `.usefulbits.io` hostname, never an IP or an IP:port.** One address,
verified against the Caddyfile — `home.usefulbits.io` names are served by
`caddy-private`, `app.usefulbits.io` names by `caddy-public`. If a system has no
web UI (or no route yet), omit the field rather than writing a placeholder or an
IP. Before adding a `ui` value, confirm the site block exists:

```bash
ssh caddy-private "grep -n '<hostname>' /etc/caddy/Caddyfile"
ssh caddy-public  "grep -n '<hostname>' /etc/caddy/Caddyfile"
```

A system may have several routes (TrueNAS serves a UI plus S3 and an S3 console) —
put the primary UI in `ui:` and the rest in the body's **Access** row.

**`ui` and `Access` do different jobs — don't repeat the URL in both.** `ui` is the
web address; `Access` carries how you get a shell or an API (ssh alias, ports,
secondary routes). If `ui:` already holds it, `Access` should not.

`stack` is deliberately **not** in the frontmatter schema — it's prose, not a
filterable value, and lives only in the body table's `**Stack**` row.

Sub-notes use `system: "<parent>"` + `kind: subnote` (no `ip`/`host`/`status` —
they inherit their parent's identity). Incident notes use
`system: "<parent>"` + `kind: incident` + `date: YYYY-MM-DD`. Only `kind: hypervisor`,
`network`, `storage`, `service`, `hardware` appear in the rollup tables.

**`ip`, `status`, `host`, and `role` must agree between frontmatter and the body
table.** If they ever disagree, the frontmatter wins for queries and the body is wrong —
fix the body. When a system's status or IP changes, update the frontmatter in the same
edit; the rollups are only as accurate as it is.

Preserve any existing `apple-notes-id` frontmatter, along with `created`/`modified` if
present.

No `# H1` (Obsidian renders the filename).

```markdown
One or two sentences: what this is, what it does, why it exists. Prose, no heading.

| | |
|---|---|
| **IP** | 192.168.14.31 (VLAN 2, static) |
| **Host** | proxmox01 — CT 102 |
| **Role** | OpenTelemetry backend for production apps |
| **Stack** | Debian 13 · ClickHouse · ZooKeeper · SigNoz |
| **Set up** | 2026-03 |
| **Access** | `ssh signoz` · OTLP gRPC on `:4317` |
| **UI** | https://signoz.home.usefulbits.io |
| **Status** | running |

## Important details

The non-obvious stuff: architecture, quirks that cost hours, things that will
bite you. This section earns the note its keep. Link out to sub-notes.

## Subnotes

- [[System — Topic]] — one line on what it covers

## Action log

Newest first, one line per event, absolute dates.

- **2026-12-07** — What changed, and the effect.
- **2026-11-02** — ...

## TODOs

- [ ] Next thing, with a link if there's a note for it
```

### Frontmatter table fields

| Field | Rule |
|---|---|
| **IP** | Primary address first, then subnet/VLAN, then static/DHCP. Extra addresses get their own `**IP (x)**` row. Every value here must match `IPs.md`. |
| **Host** | Where it physically runs: `proxmox01 — CT 102`, `proxmox02 — VM 100`, `bare metal`, `UDM-Pro LAN`, `n/a`. |
| **Role** | One line, what it's for. Not a feature list. |
| **Stack** | Base OS/package and the 2–4 things that actually matter. `·` separated. |
| **Set up** | `YYYY-MM`, or `YYYY-MM-DD` if you know the day. Leave as `unknown` rather than guessing — do not invent dates. |
| **Access** | SSH alias, web URL, or `n/a`. Include how to log in if it's not obvious. |
| **Status** | `running` · `stopped` · `retired` · `in progress` · `broken` |
| **UI** | Body row only if there are multiple routes; the frontmatter `ui:` carries the primary one. |

### Action log rules

- **Newest first.** Add to the top.
- **One line per change.** `**YYYY-MM-DD** — what changed.` Add the *why* or the
  effect in the same line if short; link the note for the long version.
- **Absolute dates always.** Never "last week" or "recently".
- **Incidents stay separate.** A date-prefixed incident note keeps its own file
  (see existing convention); record it as a log line + a Subnotes link. Do not
  paste the incident body into the system note.
- **Never delete log lines.** A rollback is its own entry.
- **Prefer the real date.** `git log --follow -- <note>` in the vault, the note's
  filename date, or `created:`/`modified:` frontmatter. If genuinely unknown, use
  the best date you can defend and say so in the line. Do not fabricate.

### TODO rules

- `- [ ]` checkboxes, only. Checked items get moved out or deleted — the list
  should stay actionable.
- System-specific TODOs live here. The Homelab-root `TODOs.md` is a short rollup
  that links to system notes; don't duplicate the detail.
- If a TODO has a whole design note behind it (`[[Cold storage (S3 tiered retention)]]`),
  the checkbox is one line pointing at that note.

## When editing notes: rules of engagement

1. **Read the existing note before writing.** Preserve its hard-won detail;
   restructure it, don't summarize it away. Facts in the old note are more
   valuable than template conformance.
2. **Never invent facts.** Unknown IPs, dates, and versions go as `unknown` or
   get omitted. If a value looks stale or contradictory, flag it — don't silently
   pick one.
3. **`IPs.md` is the source of truth for addresses.** Changing a system's IP
   means updating `IPs.md` *and* the note's frontmatter in the same change.
   A live config example (autofs map, Caddyfile upstream, `authorized_keys`) that
   quotes an old address is **not** just cosmetic — that's how the 2026-12-04 CIFS
   mounts broke. Fix stale addresses in config examples too, but leave historical
   mentions in incident notes alone; they explain what went wrong.
4. **Keep frontmatter and body table in sync.** The rollups in `Homelab.md` and
   `TODOs.md` read the frontmatter; drift there means a silently wrong table.
5. **Cross-link both ways.** A system note links its sub-notes; a sub-note opens
   by naming its parent (`Part of [[SigNoz]].`).
   **A new system note also needs a ⭐ line in `folder-icons.css`** — see
   *Visual marking* above. It's part of creating the note, not an afterthought.
6. **Match the vault's prose style** — plain markdown, no H1, sentence-case
   filenames, tables and code blocks for commands/config.
7. **Don't rename a note just to fit the template** if other notes link to it by
   name; Obsidian links break. Check with `grep -r "\[\[OldName"` first.
8. **Git.** The vault is a git repo. Never commit unless asked, never touch
   unrelated dirty files.

## Converting a messy note into a system note

1. Pull the identity facts (IP, host, role, stack, dates) into the frontmatter table
   *and* the YAML block.
2. Move durable "how it works / why it's weird" prose into **Important details**.
3. Split distinct topics into sub-notes; leave one-line pointers in **Subnotes**.
4. Reconstruct the **Action log** from note frontmatter dates, incident note
   filenames, `git log`, and dated prose. Say `date unconfirmed` when it is.
5. Move remaining open items into **TODOs**.
6. Add the frontmatter block: `system`, `kind`, `ip`, `host`, `role`, `setup`,
   `status`, and `ui` if a `.usefulbits.io` route exists. Add the ⭐ selector to
   `.obsidian/snippets/folder-icons.css`. Then update `IPs.md` and any note that
   linked the old name.
