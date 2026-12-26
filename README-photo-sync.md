# photo-sync

Backs up an Apple Photos library to an SMB share with
[osxphotos](https://github.com/RhetTbull/osxphotos). One Python file
(`photo-sync`, stdlib only, `/usr/bin/python3`) in this repo; `install`
symlinks it to `~/.local/bin/photo-sync` (already on PATH) and installs the
LaunchAgent.

The export itself is incremental and idempotent (`--update --overwrite
--alt-copy` + a local export database). Runs are singleton: a kernel `flock`
on `~/osxphotos_state/sync.lock` means a manual run and a scheduled run can
never overlap.

## Usage

```bash
./photo-sync install        # interactive setup: config, mount point, LaunchAgent
./photo-sync status         # what's it doing, exported/total/remaining, errors
./photo-sync status --watch # live refresh (every 5s)
./photo-sync doctor         # full diagnostics, prints the fix for anything broken
./photo-sync doctor --fix   # apply the safe automatic fixes (mount point, bootstrap)
./photo-sync logs           # tail the newest sync log (use -f to follow)
./photo-sync logs -n 200    # last 200 lines, no follow
./photo-sync logs -l        # the launchd log instead
./photo-sync logs --report  # summary of the latest export report CSV
./photo-sync logs --errors  # only the problem rows from that report
./photo-sync sync           # kick off a sync now (via launchd, no overlap)
./photo-sync stop           # stop a running sync (SIGTERM → osxphotos child too)
./photo-sync run            # foreground worker (launchd invokes this)
./photo-sync power status   # power source, lid, SleepDisabled, acwake
./photo-sync power on       # stay awake with lid closed + no display (AC only)
./photo-sync power off      # revert
./photo-sync power auto     # toggle SleepDisabled only during sync runs
./photo-sync heartbeat      # send a test heartbeat to the Uptime Kuma push monitor
./photo-sync config         # show effective config (password masked)
./photo-sync fda            # open Full Disk Access pane + copy the python path
./photo-sync uninstall      # remove the LaunchAgent (keeps config/state)
```

`install` symlinks the repo file to `~/.local/bin/photo-sync`, so
`photo-sync` works from any shell (no sudo, nothing copied).

## Config

`~/.config/photo-sync/config.json` (0600 — holds the SMB password). Written
by `install`; re-run `install` to change anything (it recalls previous answers
as defaults).

| Key | Default | Meaning |
|---|---|---|
| `server` / `share` | — | SMB host + share name |
| `mount_point` | `~/mnt/photos-backup` | where the share is mounted (under `$HOME`, so the CLI can `mkdir -p` it itself — no sudo, and it survives reboots) |
| `sub_dir` | `osxphotos` | export folder inside the share |
| `photos_library` | `~/Photos/Photos Library.photoslibrary` | the Photos library |
| `state_dir` | `~/osxphotos_state` | local state (export DB, lock) |
| `log_dir` | `~/osxphotos_logs` | per-run logs + export report CSVs |
| `smb_user` / `smb_pass` | — | SMB credentials |
| `sync_interval_seconds` | `18000` (5h) | launchd `StartInterval` |
| `power` | `off` | `off` / `on` / `auto` (auto = toggle `SleepDisabled` during runs; needs the sudoers rule printed by `photo-sync power auto`) |
| `kuma_push_url` | — | optional Uptime Kuma **push** monitor URL (`…/api/push/<token>`); holds a token, so `photo-sync config` masks it |

## Uptime Kuma heartbeat

Set `kuma_push_url` to a push monitor's URL and every run reports to it:

- `status=up` once the share is mounted (proves the LaunchAgent actually
  fired) and again at a clean exit, with the run duration as the message,
- `status=down` on any abort (`NAS unreachable`, missing library, …), on
  `osxphotos` exiting non-zero, and when a run is stopped by a signal.

A push monitor alerts on *absence* of a heartbeat, so it catches the failure
mode that matters here: the LaunchAgent not being loaded at all (the Mac can
be up and answering pings while nothing has synced for days).

Size the monitor's **Heartbeat Interval** a bit above `sync_interval_seconds`
(6h for the default 5h). Note that `StartInterval` does not fire while the
Mac sleeps, so a sleeping laptop reads as down — use `photo-sync power on`
if the machine is meant to be always-on. Test with `photo-sync heartbeat`
(add `--status down` to see the alert path).

## What a sync run does

1. Takes the lock; exits 0 ("another sync running") if one is already going.
2. Checks the Photos library and `Photos.sqlite` exist.
3. Mounts the SMB share if needed — waits for `server:445` (up to
   `SMB_WAIT_SECONDS`, default 120), retries `mount_smbfs` 3× — and leaves it
   mounted afterwards.
4. Runs `osxphotos export` under `caffeinate -i -m -s` with:
   - `--update --overwrite` — only new/changed assets (incremental)
   - `--alt-copy` — `shutil` copies instead of NSFileManager, the documented
     SMB/NAS fix (no EEXIST failures on overwrite)
   - `--export-by-date` — `DEST/YYYY/MM/DD/`
   - `--sidecar xmp` — metadata sidecars
   - no `--download-missing` — iCloud-only assets are skipped and reported as
     `missing` in the report CSV instead of pulling originals from Photos.app
     via AppleScript (that path loops and restarts Photos on failure)
   - `--exportdb ~/osxphotos_state/osxphotos_export.db` — local state DB
     (kept off the share on purpose; sqlite over SMB is a corruption risk).
     osxphotos warns that the DB is outside the export destination — harmless,
     expected.
   - `--retry 3` for transient file errors
   - `--report ~/osxphotos_logs/export-report-YYYY-MM-DD.csv`
5. If the share dropped mid-export (export failed and the mount is gone),
   re-mounts and retries the export once — `--update` + the export DB resume
   where it left off.
6. Rotates logs (30 days sync logs, 90 days reports).

## Full Disk Access (required)

osxphotos must read the Photos library database, which is TCC-protected.
When run by launchd, grant **Full Disk Access** to the Python binary
osxphotos runs under. `install` prints the path and `photo-sync doctor`
checks it (`osxphotos` is a pipx `/bin/sh` wrapper, so the interpreter is on
line 2, not the shebang):

```bash
ls "$HOME/Library/Application Support/pipx/venvs/osxphotos/bin/python"
```

Add that binary under **System Settings → Privacy & Security → Full Disk
Access**.

## Staying awake with the lid closed

`photo-sync power on` sets `pmset -c disablesleep 1` (AC power only) and
`pmset -a acwake 1` (wake when power returns). It's sticky across reboots, so
`power off` to revert. Closed-lid/no-display machines can't cool well — keep
it on a hard surface, not in a bag. `doctor` warns if `SleepDisabled` is on
while power mode is `off`, if `acwake` is off, or if auto-login isn't set
(a reboot won't run the LaunchAgent until someone logs in).

## Resuming from a prior icloudpd backup?

No clean resume — start fresh in a new directory. osxphotos and icloudpd use
different filenames and different export-state tracking, so pointing osxphotos
at an existing icloudpd directory causes duplicates rather than a resume.
