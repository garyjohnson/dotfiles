# DeepInfra model configuration — agent guide

Read this in full before editing `~/.pi/agent/models.json` to add, update, or
troubleshoot DeepInfra models. Covers prompt caching, cache warming, cost fields,
and compaction settings.

The DeepInfra provider config lives at `~/.pi/agent/models.json` (symlinked from
`repositories/dotfiles/.pi/agent/models.json`). Compaction and notice settings
live at `~/.pi/agent/settings.json` (same symlink arrangement).

## Authoritative model metadata

DeepInfra's `/v1/openai/models` endpoint is the source of truth for per-model
pricing, context windows, and feature tags. Query it directly — don't scrape the
website or guess:

```bash
curl -s "https://api.deepinfra.com/v1/openai/models?filter=with_meta&sort_by=pi" \
  | jq '.data[] | select(.id == "zai-org/GLM-5.3").metadata | {context_length, pricing, tags, discount}'
```

The `metadata` block maps to pi config fields:

| DeepInfra metadata | pi config field | Notes |
|---|---|---|
| `context_length` | `contextWindow` | |
| `pricing.input_tokens` | `cost.input` | $/1M tokens |
| `pricing.output_tokens` | `cost.output` | |
| `pricing.cache_read_tokens` | `cost.cacheRead` | |
| `discount` | (informational) | Sale multiplier on listed prices; reconcile cost fields against this |
| `tags` includes `prompt_cache` | → set `promptCache` (see below) | |

There is **no `cache_write_tokens` field** in DeepInfra's metadata. Implicit
prompt caching has no write-tier billing — cache writes are free. Set
`cost.cacheWrite: 0` on every model.

## Prompt caching

DeepInfra has two cache tiers. Understanding the difference is essential.

### Implicit cache (all `prompt_cache` models)

Automatic prefix caching — no request parameters needed beyond a stable prompt
prefix. The cached portion is billed at the model's `cache_read_tokens` rate
(typically 0.1–0.2× the input rate). No write premium.

**TTL: ~5 minutes** (empirically measured; not published). Idle gaps longer
than ~5 min expire the cache, and the next request is a full-price cold start.
This is the tier pi uses by default.

### Explicit retention (select models only)

DeepInfra's retention feature lets you pin a cache entry for 5 minutes or 1 hour
via `prompt_cache_options: {mode: "explicit", ttl: "5m" | "1h"}`. This charges a
write premium (1.25× input for 5m, 2.0× for 1h) but guarantees the cache survives
the window.

**As of Dec 2026, only a few models support this** (NVIDIA Nemotron-3-Ultra,
Kimi-K2.7-Code per the blog). GLM-5.3, GLM-5.2, and most other models silently
ignore `prompt_cache_options` — the request succeeds but `cache_write_tokens`
returns `null`. pi cannot emit DeepInfra's `ttl` values anyway (its
`prompt_cache_retention` field is hardcoded to `"24h"`, which DeepInfra doesn't
accept).

Test whether a model supports retention before relying on it:

```bash
source ~/.profile-env
curl -s -X POST "https://api.deepinfra.com/v1/openai/chat/completions" \
  -H "Authorization: Bearer $DEEPINFRA_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"model":"zai-org/GLM-5.3","messages":[{"role":"user","content":"hi"}],
       "max_tokens":5,"prompt_cache_options":{"mode":"explicit","ttl":"1h"}}' \
  | jq '.usage.prompt_tokens_details.cache_write_tokens'
# null → retention not supported. A number → supported.
```

### prompt_cache_key (session routing)

The `prompt_cache_key` request field tags requests with a cache key so
near-identical prefixes route to the same cache entry. DeepInfra recommends a
session-scoped key for multi-turn workloads. pi sends this automatically when
the provider compat has `promptCacheKeyMode: "enabled"` — already configured on
the `deepinfra` provider:

```jsonc
"compat": {
  ...
  "promptCacheKeyMode": "enabled"
}
```

pi uses a hash of the session ID as the key. This improves hit rates on
consecutive turns where the prefix is identical or near-identical. No downside;
leave it enabled.

## Cache warming and the `promptCache` field

pi has a built-in cache warmer that keeps the prompt cache alive during long
tool executions by re-sending the request with a 1-token output cap before the
cache expires. It fires during active agent runs when a tool is still running at
~90% of the cache TTL.

**The warmer requires a `promptCache` lifetime on the model to know when to
refresh.** Without it, the warmer stops with "cache lifetime unavailable" and
does nothing. This is the default state — and it means any tool that runs longer
than ~5 minutes expires the cache, causing an expensive cold start on the next
turn.

Set `promptCache.short` to 300 (5 minutes, matching DeepInfra's implicit cache
TTL) on every model with the `prompt_cache` tag:

```jsonc
{
  "id": "zai-org/GLM-5.3",
  ...
  "promptCache": { "short": 300 },
  ...
}
```

Do **not** set `promptCache` on models without the `prompt_cache` tag (e.g.
`google/gemma-4-31B-it`) — there's no cache to warm, and the warmer would fire
unnecessary requests.

### How the warmer interacts with long tools

| Tool duration | Cache on next turn | Why |
|---|---|---|
| ≤ 4.5 min | ✅ HIT | Tool finishes before the 4.5-min refresh; warmer timer cancelled by next request |
| 4.5–5 min | ✅ HIT | Warmer fires a ~$0.03–0.09 refresh at 4.5 min, extending the cache |
| > 5 min (no `promptCache`) | ❌ MISS | Cache expired; no warmer to refresh it |
| > 5 min (with `promptCache: 300`) | ✅ HIT | Warmer refreshed at 4.5 min |

The warmer's economics during active runs (continuation probability = 100%):
always worth it. During idle (15% continuation probability): usually below the
$0.05 savings threshold, so the warmer won't fire — which is fine, because
compaction is the right tool for idle gaps, not warming.

## Cost fields

pi computes session cost locally from the `cost` fields — it does not read the
real bill from DeepInfra. Wrong rates mean wrong estimates, not wrong charges.

```jsonc
"cost": {
  "input": 0.90,      // $/1M tokens, non-cached prompt
  "output": 4.00,     // $/1M tokens, completion
  "cacheRead": 0.20,  // $/1M tokens, cached prompt
  "cacheWrite": 0     // always 0 — DeepInfra has no write tier
}
```

DeepInfra runs periodic sales (`discount` field in metadata, e.g. `0.375` means
37.5% off). The listed `pricing.input_tokens` may already reflect the sale or
may not — verify against the actual DeepInfra dashboard if precise cost
tracking matters. `cacheRead` is typically `input × 0.1–0.2`. Don't set
`cacheWrite` to anything other than 0.

## Compaction settings

DeepInfra's implicit cache has no durable TTL (can't be extended to 1h on most
models), so the cost-control strategy is **keep context small** via compaction
rather than trying to keep a large cache alive. Configured in `settings.json`:

```jsonc
"compaction": {
  "modelOverrides": {
    "deepinfra/zai-org/GLM-5.3": { "reserveTokens": 500000 },
    "deepinfra/zai-org/GLM-5.2": { "reserveTokens": 500000 }
  }
}
```

`reserveTokens` controls when auto-compaction triggers:
`contextTokens > contextWindow - reserveTokens`. For a 1M-window model,
`reserveTokens: 500000` compacts above ~549k tokens.

See the two-tier strategy (proactive notice at ~250k via the
`idle-cache-warning` extension, auto-compaction safety net at ~549k) in the
comments in `settings.json`.

## Notices

```jsonc
"notices": {
  "cacheMisses": true,     // TUI warning after a turn re-bills the cache
  "compactionCosts": true, // show compaction/branch-summary costs
  "cacheWarming": true     // show cache-warming request costs
}
```

These are all `false` by default. Enable them to see cache costs in real time.

## Adding or updating a model

1. Fetch the metadata: `curl -s "https://api.deepinfra.com/v1/openai/models?filter=with_meta&sort_by=pi" | jq '.data[] | select(.id == "<model-id>")'`
2. Check `tags` for `prompt_cache` — if present, set `promptCache: { "short": 300 }`
3. Map `pricing` → `cost` fields; set `cacheWrite: 0`
4. Set `reasoning: true` if `tags` includes `reasoning`
5. Set `compat.thinkingFormat` if the model is a known family (see existing
   models — `zai` for GLM, `deepseek` for DeepSeek, etc.)
6. Validate the JSONC: `node -e 'const {stripJsonComments}=require("<pi utils path>"); JSON.parse(stripJsonComments(require("fs").readFileSync("<path>","utf-8")))'`
7. Test cache support with the curl command above

## Verification commands

```bash
# Check which models have prompt_cache and their current config
node -e '
  const { stripJsonComments } = require("/Users/garyjohnson/.pi/agent/install/releases/1.8.0/node_modules/@earendil-works/pi-coding-agent/dist/utils/json.js");
  const fs = require("fs");
  const m = JSON.parse(stripJsonComments(fs.readFileSync(process.env.HOME + "/.pi/agent/models.json", "utf-8")));
  for (const mo of m.providers.deepinfra.models) {
    console.log(`${mo.id.padEnd(42)} promptCache=${JSON.stringify(mo.promptCache ?? "—")} cacheRead=${mo.cost?.cacheRead}`);
  }'

# List all DeepInfra models with prompt_cache support
curl -s "https://api.deepinfra.com/v1/openai/models?filter=with_meta&sort_by=pi" \
  | jq -r '.data[] | select(.metadata.tags | index("prompt_cache")) | "\(.id) input=\(.metadata.pricing.input_tokens) cacheRead=\(.metadata.pricing.cache_read_tokens)"'
```
