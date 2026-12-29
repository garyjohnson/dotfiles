# dotfiles

Machine setup scripts for macOS and Debian. One command per platform to install everything, symlink configs, and print what's left to do manually.

## Scripts

- **`setup-dev-macos.sh`** — Full macOS dev setup: Homebrew, Brewfile, dotfile symlinks, nodenv, rbenv, Claude Code, SSH/GitHub, VPN, macOS defaults, iTerm2
- **`setup-dev-debian.sh`** — Headless Debian dev setup: apt bootstrap, Linuxbrew, Brewfile, dotfile symlinks, nodenv, rbenv, Claude Code, npm globals (codex, firecrawl-cli), pi (managed installer), skills, SSH/GitHub
- **`setup-llm-server-macos-headless.sh`** — Apple Silicon LLM server setup: GPU memory split, sleep prevention, SSH, auto-login, LM Studio, dock config

The Brewfile is the source of truth for brew packages — shared across platforms with `OS.mac?` guards for Mac-only casks.

## How it works

Run the appropriate script on a fresh machine. It installs dependencies, symlinks dotfiles into `$HOME`, sets up dev toolchains (node via nodenv, ruby via rbenv), configures SSH/GitHub, and prints manual steps at the end.

## Key design decisions

**Homebrew path differs by platform.** On macOS it lives at `~/homebrew` (intentional — multi-user safe, everything under `$HOME`). On Linux it's at `/home/linuxbrew/.linuxbrew` (standard Linuxbrew location). The `.zshrc` detects platform via `$OSTYPE` and sources the right one.

**Machine-specific config goes in `~/.profile-env`**, which is sourced by .zshrc but not checked into this repo. Git identity, API keys, machine-specific env vars live there. Scripts gracefully skip if it doesn't exist.

**Configs in this repo are symlinked, not copied.** Changes to .zshrc, .gitconfig, .tmux.conf, nvim config, oh-my-posh themes are symlinked from the dotfiles dir into `$HOME`. Edit them here.

**1Password gets special treatment on Mac** — it must live in `/Applications` (not `~/Applications`) because it's picky about that.

**pi is installed by its managed installer, not npm.** `curl -fsSL https://pi.dev/install.sh | sh` pins all dependencies under `~/.pi/agent/install/releases/<version>` and symlinks the launcher into `~/.local/bin` (already on PATH via .zshrc, so the installer never needs to touch the shell rc). Update later with `pi update`. The setup scripts purge any legacy npm-global pi before installing — the installer's own migrate flow can't remove nodenv shims and would abort.

**Agent instructions are split by scope.** `agents/AGENTS.md` is the machine-wide instruction file, symlinked to `~/.pi/agent/AGENTS.md` (and `~/.claude/CLAUDE.md`) so it applies in every session on this machine. This file (`AGENTS.md`) is the dotfiles repo's own instructions and is not symlinked into `$HOME`.

## What's in .local/bin

A handful of small utilities symlinked individually (not the whole directory). Cross-platform: `until-fail`, `until-success`, `sync-deepinfra-langfuse.sh`. macOS-only: `allow-exec`, `iterm-open`, `headless`. Typo/alias symlinks: `gti` → git, `vi`/`vim` → nvim. Ask before touching anything else in .local — most of it is legacy.

`sync-deepinfra-langfuse.sh` pulls model token pricing from DeepInfra's `GET /models/list` for the models you've actually used (via `GET /payment/usage`) and upserts them as custom Langfuse model definitions (`unit=TOKENS`, with a `cache_read_input_tokens` price) through the public API. Idempotent; dry-run with `--dry-run`, sync all with `--all`. Needs `DEEPINFRA_API_KEY` + `LANGFUSE_BASE_URL/PUBLIC_KEY/SECRET_KEY` (sourced from `~/.profile-env` if unset). See `README-sync-deepinfra-langfuse.md`.

## Local LLM (llama.cpp router)

`llama.cpp` (brew) runs as a launchd user agent — `com.garyjohnson.llama-router` (plist in this repo, symlinked into `~/Library/LaunchAgents`) — serving a multi-model router on `127.0.0.1:9931`. Manage the service with the `llama-router` zsh function (`start|stop|restart|status|log`).

Model weights live in `~/models/` (multimodal models in subdirs with their mmproj alongside). Per-model router options live in `com.garyjohnson.llama-router.models.ini` (INI sections keyed by model id, keys = `llama-server` args without dashes) — currently it attaches the standalone MTP draft head to Qwen3.8-27B. Gotcha: the ggml-org GGUFs ship the MTP head as a **separate file** (only Unsloth UD / LM Studio builds bundle it), so `mtp-Qwen3.8-27B-Q8_0.gguf` must sit next to the main GGUF and be wired via `spec-draft-model` in the INI — without it the model fails to load with "model doesn't contain MTP layers".

pi connects via its built-in `llama.cpp` provider (`LLAMA_BASE_URL=http://127.0.0.1:9931` in `~/.profile-env`, or `/login llama.cpp` once) — load/unload/download models via pi's `/llama`, select via `/model`. Currently: Qwen3.8-27B Q4_K_M (Apache 2.0) served with MTP speculative decoding (`--spec-type draft-mtp --spec-draft-n-max 4`), 131k context, f16 KV cache, `--reasoning-effort low` (the model's `xhigh` default massively overthinks), and it sleeps after 30 min idle. Measured on the M2 Max: ~20–26 tok/s decode, ~110 tok/s prefill.

## Tea CLI for Forgejo

[tea](https://gitea.com/gitea/tea) is the command-line tool for interacting with Forgejo (Gitea-compatible) repos — issues, PRs, releases, labels, milestones, and more. Think of it as `gh` but for Forgejo.

Installed via the Brewfile alongside `gh`. After `brew bundle`, run `tea login add` to authenticate against `https://forgejo.app.usefulbits.io`. The setup scripts handle this interactively on first run.

Common commands:

- `tea login list` — show configured logins
- `tea issues` — list repo issues (from `$PWD` context)
- `tea pulls` — list / create pull requests
- `tea releases` — create / list releases
- `tea repos` — show repo details
- `tea open` — open the repo in a browser

Note: `tea` is **not** the same as the Debian `tea` apt package (a GUI text editor). The Debian setup script intentionally omits the apt `tea` package — the real CLI comes from Homebrew.

## Obsidian note sync

The vault syncs through Obsidian Sync (official service, remote vault `notes`), not git.

- **Linux (headless):** `obsidian-headless` CLI (`ob`, npm global) + systemd user service `obsidian-sync.service` (unit in this repo, symlinked into `~/.config/systemd/user/`) running `ob sync --continuous`. Linger is enabled so it syncs at boot without a login session. Check with `systemctl --user status obsidian-sync`; logs via `journalctl --user -u obsidian-sync`.
- **macOS:** no service — the Obsidian desktop app (Brewfile cask) does the syncing. Never run headless `ob sync` on a machine where the app syncs the same vault (data conflicts).
- Setup is idempotent via `setup-obsidian-sync.sh`; the dev setup scripts offer it after npm globals. Interactive bits: `ob login` and the vault's sync encryption password during `ob sync-setup`.

## The vibe

Setup scripts are intentionally cute (pink/lavender/sparkle output). That's on purpose, keep it that way. Changes should be idempotent — running a script twice should be safe and skip what's already done.
