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

## Agent-utility CLIs

Two command-line tools on this machine for web search, scraping, and extraction. Both are agent-friendly (JSON/structured output). Available to **pi** (via `bash`); **not** available to Claude Code.

**`kagi`** — Kagi search CLI, JSON-first output built for agents. Installed via Homebrew (`kagi/0.9.0`), **not in the Brewfile**. Use this instead of scraping Google/DDG or distributor sites directly — those block naive scraping (Cloudflare/bot walls); Kagi does not.

- `kagi search "<query>" --format json` — structured results (title, url, snippet). Other formats: `markdown`, `csv`, `pretty`, `compact`.
- `kagi summarize <url>` / `kagi extract <url>` — summarize a page, or extract full content as markdown
- `kagi quick "<q>"` / `kagi fastgpt "<prompt>"` — Quick Answer / FastGPT
- `kagi assistant` / `kagi ask-page <url>` — Assistant + page Q&A
- `kagi mcp` — run a stdio MCP server exposing Kagi tools
- Also: `news`, `enrich`, `smallweb`, `watch`, `translate`, `notify`, `history`, `site-pref`

**`firecrawl`** — Firecrawl CLI (`firecrawl-cli`, npm global, v1.23.2). Scrape, crawl, map, parse, and search the web with an AI extraction agent. Complements Kagi (search/summarize) with deep page fetching, JS-heavy site renders, full-site crawls, and structured AI extraction.

- `firecrawl scrape <url...>` — scrape URLs concurrently, saved to `.firecrawl/`
- `firecrawl crawl <url>` / `firecrawl map <url>` — full-site crawl / map URLs
- `firecrawl search "<query>"` — web search
- `firecrawl developer "<query>"` — search a coding-agent index (GitHub issues/PRs, repo READMEs, curated docs); express repo/source/language/topic scope in the query text
- `firecrawl research "<query>"` — search ~43M research-paper abstracts (PubMed, bioRxiv, medRxiv, arXiv) + GitHub history; use for biomedical/scientific literature instead of scraping PubMed/Scholar
- `firecrawl parse <file>` — local file (HTML/PDF/DOCX/XLSX…) → markdown/JSON/links
- `firecrawl agent "<prompt>"` / `firecrawl interact` — AI extraction agent / live-browser session against a prior scrape
- `firecrawl --status` / `firecrawl login` — check auth+credits / authenticate

Rule of thumb: **Kagi for search & summaries, Firecrawl for full pages, crawls, parsing, and structured extraction.**

## Personal notes (Obsidian vault)

`~/repositories/obsidian-notes` is the personal knowledge vault (Obsidian). When the user says "notes" — "add this to my notes", "note that", "save to my notes" — they mean this vault, and the note belongs in the right topic folder, not a generic dumping ground.

Content lives under `Notes/` in topic folders: Homelab, House, Career, Test Double, Gaming, Recipes, Trips, Financial, 3D Printing, Drones, Bike, AI + LLM, Ruby + Rails, Personal, Journal, Daily (`Notes/Daily/YYYY/MM/Www/YYYY-MM-DD.md`), Useful Bits.

Conventions:
- Plain markdown, no YAML frontmatter on new notes. Some files carry `apple-notes-id` frontmatter from the Apple Notes migration — leave that alone.
- Filename = note title, descriptive, sentence case. Date-prefix only for one-off events/incidents (`2026-11-15 Cert auto-renewal outage (caddy).md`).
- No `# H1` heading at the top — Obsidian renders the filename as the title. Start with prose.
- Match the style of neighboring notes; code blocks for commands/config.
- If no existing folder fits, ask before creating a new one.
- It's a git repo — never commit unless asked, and never touch unrelated dirty files.

`Notes/Homelab/IPs.md` is the hostname → IP reference for the homelab; keep it current when host IPs change or are added.

## Obsidian note sync

The vault syncs through Obsidian Sync (official service, remote vault `notes`), not git.

- **Linux (headless):** `obsidian-headless` CLI (`ob`, npm global) + systemd user service `obsidian-sync.service` (unit in this repo, symlinked into `~/.config/systemd/user/`) running `ob sync --continuous`. Linger is enabled so it syncs at boot without a login session. Check with `systemctl --user status obsidian-sync`; logs via `journalctl --user -u obsidian-sync`.
- **macOS:** no service — the Obsidian desktop app (Brewfile cask) does the syncing. Never run headless `ob sync` on a machine where the app syncs the same vault (data conflicts).
- Setup is idempotent via `setup-obsidian-sync.sh`; the dev setup scripts offer it after npm globals. Interactive bits: `ob login` and the vault's sync encryption password during `ob sync-setup`.

## SigNoz logs (production)

Production ships logs to the self-hosted SigNoz at `https://signoz.home.usefulbits.io`. There is no CLI; query the REST API with the key from `~/.profile-env` (`SIGNOZ_API_KEY`) in a `SIGNOZ-API-KEY` header (not `Authorization: Bearer`).

```
source ~/.profile-env
SERVICE=spring-cleaning          # the pino `service` field of the app to query
START=$(( $(date +%s%3N) - 86400000 ))  # ms since epoch, adjust window
LIMIT=50
OFFSET=0

curl -s -X POST https://signoz.home.usefulbits.io/api/v5/query_range \
  -H "SIGNOZ-API-KEY: $SIGNOZ_API_KEY" -H "Content-Type: application/json" \
  -d @- <<EOF
{
  "start": $START,
  "end": $(date +%s%3N),
  "requestType": "raw",
  "variables": {},
  "compositeQuery": {
    "queries": [{
      "type": "builder_query",
      "spec": {
        "name": "A",
        "signal": "logs",
        "filter": { "expression": "service = '$SERVICE'" },
        "order": [
          { "key": { "name": "timestamp" }, "direction": "desc" },
          { "key": { "name": "id" }, "direction": "desc" }
        ],
        "offset": $OFFSET,
        "limit": $LIMIT
      }
    }]
  }
}
EOF
```

- Results: `.data.data.results[0].rows[].data` — `body` holds the raw pino JSON line; `attributes_string` / `attributes_number` hold parsed fields (`msg`, `path`, `level`, …).
- Timestamps are ms-since-epoch. If a query returns `0` results unexpectedly, double-check the window and the `service = '…'` filter — a wrong service name filters everything out silently.
- Pagination is classic `offset`/`limit`; the `timestamp,id` desc sort keeps pages stable.
- Don't echo the key into transcripts; keep it in the shell variable.
- Local dev isn't wired up (`SIGNOZ_OTLP_ENDPOINT` empty in the app `.env`s) — production only.

## Homelab service deployments

Before creating CTs, allocating IPs, cloning guests, or deploying services via Coolify/caddy: read `~/repositories/dotfiles/agents/HOMELAB_DEPLOYS.md` in full.

## Agent conduct: credentials

- **Never go looking for credentials.** Don't grep dotfiles, env files, notes, shell history, or keychains hunting for API keys, tokens, or passwords.
- **Ask instead.** When a task needs a credential, say so and ask where it lives (usually 1Password). The user will point to a specific item or paste it.
- **Use `op` for 1Password** when given an item: `op read 'op://<vault>/<item>/<field>'` into a shell variable — never echo the value into transcripts, files, or logs.
- Naming a credential in conversation grants access to that credential only, for that task.

## Agent conduct: blocked approvals

- When an operation is blocked waiting for user approval (Touch ID, keychain, SSH-agent, 1Password prompt) or fails/times out on auth: **stop.** Do not hunt for workaround paths — alternate agent sockets, alternate keys, alternate credentials, retry loops, or environment manipulation.
- Say what's blocked and ask the user to approve or retry. They may be away from the machine; that is fine, wait.

## The vibe

Setup scripts are intentionally cute (pink/lavender/sparkle output). That's on purpose, keep it that way. Changes should be idempotent — running a script twice should be safe and skip what's already done.
