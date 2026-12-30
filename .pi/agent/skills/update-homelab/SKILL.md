---
name: update-homelab
description: Check every homelab service for available updates, read the release notes for breaking changes, security fixes and migration steps, present a compact all-enabled-by-default checklist, then run the detected updater (community-scripts `update`, captured update.sh, or docker compose pull) and verify each service comes back healthy — stopping to ask before any remediation. Use when the user asks to update homelab services, check for homelab app updates, or runs /update-homelab.
---

# update-homelab

One pass over the homelab service inventory: **detect → summarize → select → update → verify**.
Never remediate a failure on your own — stop and ask.

Paths below are relative to this skill directory
(`~/.pi/agent/skills/update-homelab/`, symlinked to the dotfiles repo):

- `services.json` — inventory (ssh alias, upstream release feed, health URL, enabled flag)
- `scripts/uh.py` — the whole tool (`probe`, `check`, `apply`, `verify`)

## 1. Check for updates

```bash
python3 ~/.pi/agent/skills/update-homelab/scripts/uh.py check
```

This SSHes to each enabled host, detects its updater (`/usr/bin/update` community-script,
`/root/update.sh` or compose-file update script, else `docker compose pull && up -d`),
compares local image digests against the registry, probes installed versions where a
probe exists, and pulls upstream release notes (GitHub API via `gh`, or the Forgejo API).
It writes a plan JSON to `~/.cache/update-homelab/plan-<ts>.json` and prints its path as
`PLAN_JSON=…`.

Read that JSON. Then **summarize the release notes yourself** — the plan holds the raw
bodies (`releases[].excerpt`) plus pre-extracted `breaking` / `security` / `migration`
lines; condense them to one short phrase each. Do not paste whole release bodies.

If SSH reports `agent refused operation` / `Permission denied` for a host, that is the
1Password SSH agent waiting on approval — **stop and tell the user**, do not retry or
work around it.

### 1Password prompts

Every guest has its own SSH key, so each host needs one approval. The script keeps an
SSH ControlMaster per host (`ControlPersist=900`) and `check`/`probe` default to
`--jobs 1`, so prompts arrive **one at a time** and the update + health polling that
follows reuse the same connection without prompting again. If the user cannot keep up
with prompts, run with `--only` on a subset of hosts, or suggest they set the
1Password SSH agent to allow for the session.

## 2. Present the checklist

Every update with `update_available: true` is **enabled by default**. Use the
`checklist` tool (from the `checklist` extension in `~/.pi/agent/extensions/`) so the
user toggles rows with space and confirms with enter — do not print a markdown list and
ask for numbers:

```
checklist(
  title: "Homelab updates — 5 available",
  items: [
    { id: "cap",       label: "cap        0.4.2 → 0.5.0",  detail: "⚠ breaking: env var renamed · 🔒 CVE-2026-1234 · ✨ timeline UI" },
    { id: "openwebui", label: "openwebui  0.5.10 → 0.5.12", detail: "✨ new search filters" },
    { id: "ntfy",      label: "ntfy       2.11 → 2.12",   detail: "⚠ migration: run schema step" },
    { id: "uptimekuma",label: "uptimekuma 1.23.15 → 1.23.16", detail: "no notable notes" }
  ]
)
```

Keep labels and details to one short line each. Flags: `⚠ breaking` (or `⚠ migration`
with the step), `🔒 security`, `✨ features`. Services with no update are **not** items —
summarize them in one sentence (`current: 12 services`). Services the check could not
judge (`unknown_state: true`) are not items either; mention them separately and offer to
force them.

The tool returns the selected ids. Pass them to `apply --only <ids>` (or
`--skip` for the complement). If the tool reports the UI is unavailable (non-TUI),
fall back to a compact markdown list with `[x]` boxes and ask the user to reply with
what to skip.

Wait for the user's answer before touching anything.

## 3. Apply the selected updates

```bash
python3 ~/.pi/agent/skills/update-homelab/scripts/uh.py apply \
  --plan ~/.cache/update-homelab/plan-<ts>.json --skip 3
```

(use `--only 1,2` when the user picked a subset instead of skipping). `apply`:

- runs the detected updater per service, one at a time per host, 3 hosts in parallel
  (community-script → `update`; compose script → `sh update.sh`; else `docker compose pull && up -d`),
- logs each command to `~/.cache/update-homelab/logs/<ts>/<id>.log`,
- health-checks after each update: every container that was running before must still be
  running (and not `unhealthy`), every systemd unit that was active must still be active,
  and the registry `health_url` (if any) must answer below HTTP 500 — retried for
  `health_deadline` seconds (180s).

Exit 0 = all healthy (`ALL_OK`), exit 3 = at least one failed (`FAILED=id,id` with log
tails and `RESULTS_JSON=…`).

## 4. If something failed — stop and ask

On exit 3, **do not** restart containers, re-run updates, roll back, or edit compose
files on your own. Report to the user:

- which service failed and at which stage (`update` = the updater exited non-zero,
  `health` = update ran but the service did not come back),
- the problems list and the last ~15 log lines,
- the log path and a one-line suggested next step.

Wait for their decision, then act on what they say. After a fix, re-verify with:

```bash
python3 ~/.pi/agent/skills/update-homelab/scripts/uh.py verify --only <id>
```

## 5. Bookkeeping (only if the user wants it)

After a successful update, offer to add an Action log line to the system's note
(`~/repositories/obsidian-notes/Notes/Homelab/<System>/<System>.md`), absolute date,
newest first — follow `agents/HOMELAB_NOTES.md`. Don't edit the vault unasked.

## Maintaining the inventory

- New service → add an entry to `services.json` (`id`, `name`, `host` = ssh alias,
  `release` = `owner/repo` or Forgejo `{"type":"gitea","api":…}`, optional `health_url`,
  `version_probe`).
- Excluded on purpose (`enabled: false`): Coolify-managed apps and build servers,
  Plex/Jellyfin/TrueNAS/Home Assistant (own updaters), dev boxes.
- `uh.py probe --hosts cap,openwebui` prints what the detector sees per host.
- `version_probe` (`{"type":"http","url":…,"json_path":"version"}` or
  `{"type":"ssh","cmd":…}`) lets a service show `installed → latest` instead of digest
  drift. Add one only after confirming it returns a plain version string. When no probe
  is set, the host probe falls back to scanning `dist-info/METADATA`, `package.json` and
  binary `--version` output (`version_source` in the plan says where the number came from).
- `update_cmd` in the registry overrides auto-detection and may use `{latest}` (the plan's
  latest upstream version, no leading `v`) — e.g. caddy-private's binary install.
- The registry mirrors `~/repositories/obsidian-notes/Notes/Homelab/IPs.md` for which
  guests exist; `~/repositories/infra` owns the release ledger and Renovate flow, so
  don't duplicate version pinning here.
