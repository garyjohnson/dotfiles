# Global agent instructions

Machine-wide rules and reference for every session on this machine (symlinked to `~/.pi/agent/AGENTS.md` and `~/.claude/CLAUDE.md`). Dotfiles-repo-specific instructions live in `~/repositories/dotfiles/AGENTS.md`.

## Personal notes (Obsidian vault)

`~/repositories/obsidian-notes` is the personal knowledge vault (Obsidian). When the user says "notes" — "add this to my notes", "note that", "save to my notes" — they mean this vault, and the note belongs in the right topic folder, not a generic dumping ground.

Before reading or writing anything under `Notes/`, read the vault's own `AGENTS.md` (`~/repositories/obsidian-notes/AGENTS.md`) — it is canonical for folder layout and note conventions. It only auto-loads when a session's working directory is inside the vault, so from any other repo you must read it explicitly.

`Notes/Homelab/IPs.md` is the hostname → IP reference for the homelab; keep it current when host IPs change or are added.

**Homelab notes follow a required format** — one folder per system, a top level note per system with YAML frontmatter (`system`, `kind`, `ip`, `host`, `role`, `setup`, `status`, `ui`) plus Important details / Subnotes / Action log / TODOs. The frontmatter feeds live Obsidian Bases tables in `Notes/Homelab/Homelab.md` and `TODOs.md`, so keep it in sync when IPs or status change. New system notes also need a ⭐ selector added to `.obsidian/snippets/folder-icons.css`. See `~/repositories/dotfiles/agents/HOMELAB_NOTES.md` before creating, editing, or reorganizing anything under `Notes/Homelab/`.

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
- **Use `op run` for 1Password** when given an item — it resolves the secret for one command and nothing lingers in your shell. `op read 'op://<vault>/<item>/<field>'` is the fallback for when `op run` won't fit (e.g. you need the value in a variable). Either way, never echo the value into transcripts, files, or logs.
- Naming a credential in conversation grants access to that credential only, for that task.
- **Wrap the command, not the variable.** `~/.profile-env` stores `op://` references (e.g. `SIGNOZ_API_KEY=op://…`), not the secrets. Use `op run` to resolve them for one command. Inside, the child shell expands the variable, so quote it that way:

  ```bash
  op run -- sh -c 'curl -H "SIGNOZ-API-KEY: $SIGNOZ_API_KEY" …'
  ```

  Don't write `op run -- curl -H "…: $SIGNOZ_API_KEY"` — your shell expands it to the literal `op://` path before `op run` runs, and you get a 401 that looks like a bad key.

## Agent conduct: environment variables and 1Password references

- **`~/.profile-env` is already sourced.** It's sourced at login; every bash subprocess inherits its variables. Never re-source it — it's redundant, and sourcing a file full of secrets can trip tool-guards. Just use the variables; verify presence with a masked print (`"${VAR:0:5}..."`), never the whole value.
- **`op://` values are 1Password references, not secrets.** An env var whose value starts with `op://` resolves through `op read "$VAR"` into a shell variable, or `op run -- <command>` for one-shot injection. Resolve once per script, not once per call — each resolution can prompt the user.
- **Variable names advertise scope.** `COOLIFY_API_TOKEN_READ_ONLY` is read-only; writes fail with a permissions error. Match the operation to the scope the name promises, and when the scope is insufficient, ask for the right credential — don't hunt for alternates.

## Agent conduct: service data and APIs

- **Never modify an application's database directly.** No SQL writes, direct
  row inserts, or editing SQLite/Postgres/other data files to configure or
  change a service — even with a backup, and even when the schema looks simple.
- **Use the official/public interface:** the service's API, CLI, or documented
  UI flow. If that interface is unavailable (missing credentials, feature not
  exposed, no API), **stop and ask the user** before considering any alternative.

## Agent conduct: blocked approvals

- When an operation is blocked waiting for user approval (Touch ID, keychain, SSH-agent, 1Password prompt) or fails/times out on auth: **stop.** Do not hunt for workaround paths — alternate agent sockets, alternate keys, alternate credentials, retry loops, or environment manipulation.
- Say what's blocked and ask the user to approve or retry. They may be away from the machine; that is fine, wait.

