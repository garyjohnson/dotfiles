---
name: sync-deepinfra-models
description: Refresh Pi, OpenWebUI, and OpenHands with top-ranked DeepInfra agentic-coding models using public coding benchmarks, provider-specific cost data, native-precision preferences, and discounted pricing. Prompts which targets to update (pi, openwebui, openhands). Use when the user asks to discover, rank, sync, or scope DeepInfra models, or apply the curated capability/value model lists.
allowed-tools:
  - Bash(python3 *)
  - Bash(curl *)
  - Bash(op read *)
---

# sync-deepinfra-models

Ranks DeepInfra-hosted coding models with **public external benchmarks**, then reconciles **Pi, OpenWebUI, and OpenHands** — prompting which targets to update — and sends an ntfy notification. No custom benchmark suite or LLM-authored quality scores are used.

## Run it, approve the table

One command does the whole job in a fixed sequence:

1. Ask which targets to update — `pi`, `openwebui`, `openhands` (comma-separated names or numbers; blank/all = all three). Non-interactive runs use `--targets` (or default to all three).
2. Fetch sources and rank the top 10 capability and top 10 value models.
3. Print the full table **and** the complete pending diff for every selected target.
4. Ask for approval (`[y/N]` at a terminal, or `--plan`/`--apply` when no TTY is attached).
5. On approval: write Pi `models.json` + `settings.json`, reconcile OpenWebUI (model ids, default, **pinned models**, model order), reconcile OpenHands profiles + active settings snapshot, then push the ntfy notification.

```bash
# Human at a terminal — prompts for targets, then shows the diff and asks to apply.
python3 ~/.pi/agent/skills/sync-deepinfra-models/scripts/sync.py

# Explicit targets (agent / non-TTY flow):
python3 ~/.pi/agent/skills/sync-deepinfra-models/scripts/sync.py --plan ~/.cache/sync-deepinfra-models/plan.json --targets pi,openwebui,openhands
```

All targets are **planned** before anything is written, so the diff that gets approved is exactly what gets applied. You do not need a separate dry-run pass.

### Two ways to approve

The script never writes without consent. Which mechanism you use depends on whether a human has a terminal attached.

**Human at a terminal:** run the command plain. It first asks `Targets (comma-separated names/numbers or "all") [all]:` (blank = all three), prints the table and pending diff for the selected targets, then asks `Apply these changes? [y/N]`. Nothing is touched until `y`.

**Agent flow:** ask the user which targets to update (pi, openwebui, openhands) and pass `--targets pi,openwebui,openhands` (or the subset they chose). Never guess a target selection.

**Agent, background job, or CI (no TTY):** use the two-step plan/apply flow. The interactive prompt cannot work here, and the script will not fall through to writing — a non-TTY run without consent exits **2** with `Aborted: no changes applied (stdin is not a TTY, so consent could not be asked)`.

```bash
# 1. Write the planned change set. No config is written, no prompt, no notification.
python3 ~/.pi/agent/skills/sync-deepinfra-models/scripts/sync.py --plan ~/.cache/sync-deepinfra-models/plan.json

# 2. Show the plan to the user and wait for an explicit yes.

# 3. Apply exactly that plan, verbatim. Does not re-rank.
python3 ~/.pi/agent/skills/sync-deepinfra-models/scripts/sync.py --apply ~/.cache/sync-deepinfra-models/plan.json
```

The plan file is what the user approved: it holds the literal text destined for Pi `models.json` / `settings.json`, the exact OpenWebUI ids/default/pins, and the exact OpenHands profile file texts plus the active `settings.json` field patch (OpenHands secrets are never embedded — its settings file is re-read live at apply time). `--apply` never re-queries benchmarks, so an upstream change between plan and apply cannot slip through. It is written mode `0600`, carries no credentials, and refuses (exits 1) if the pending config would embed a literal key — OpenWebUI keys are re-read live at apply time.

Never pass `--yes` as an agent shortcut. It exists for scripted re-runs of an already-approved configuration, and it skips the only gate protecting a shared instance.

OpenWebUI needs `OPENWEBUI_API_KEY` (or the documented 1Password item) and reaches the shared instance at `OPENWEBUI_BASE_URL`. OpenHands is reached over SSH (`openhands` by default; `--openhands-host` / `OPENHANDS_SSH_HOST`) and reads/writes `~/.openhands/profiles` + `~/.openhands/settings.json`. If OpenWebUI or OpenHands planning fails, the script warns and continues with the other selected targets — report that, do not silently retry. ntfy is skipped with a warning when `NTFY_SERVER`/`NTFY_TOPIC` are unset.

`--yes` skips the prompt for scripted re-runs only. Prefer `--plan` / `--apply` in every agent-driven case.

Exit codes: `0` success/no-op, `1` error (bad plan, missing credential, failed source), `2` consent could not be obtained (non-TTY without `--yes`).

Opt-out flags exist for deliberate partial runs only — never as the routine invocation:

| Flag | Purpose |
|---|---|
| `--dry-run` | Rank and print the table plus diff, never prompt or write |
| `--plan PATH` | Write the planned change set to PATH and exit; no config writes, no prompt |
| `--apply PATH` | Apply a previously approved plan verbatim; never re-ranks |
| `--yes`, `-y` | Skip the interactive Y/N confirmation (scripted re-runs only) |
| `--offline` | Use cached source data; HF metadata gaps become `unknown` |
| `--refresh` | Refresh all sources, including cached Hugging Face configs |
| `--top-n N` | Override the policy's ten entries per list |
| `--targets LIST` | Explicit targets: `pi,openwebui,openhands` (names, numbers 1–3, or `all`) |
| `--skip-pi` | Do not touch Pi (partial run) |
| `--skip-openwebui` | Do not touch OpenWebUI (partial run) |
| `--skip-openhands` | Do not touch OpenHands (partial run) |
| `--no-ntfy` | Do not send a notification (partial run) |
| `--pi-models PATH` | Alternate models.json for testing |
| `--pi-settings PATH` | Alternate settings.json for testing |
| `--openhands-host HOST` | SSH host for OpenHands (default `openhands` or `OPENHANDS_SSH_HOST`) |

Online runs refresh DeepInfra and Artificial Analysis by default. If a request fails and a cached copy exists, the script warns and uses the cached source. It aborts rather than producing a partial catalog if core parsing fails.

## Ranking method

### Eligibility

Only active, non-partner DeepInfra text-generation endpoints with tool support, token pricing, and the configured minimum context are eligible.

### Join to public evidence

- [DeepInfra model list](https://api.deepinfra.com/models/list): exact endpoint id, availability, tags, context, current serving precision, base pricing and discounts.
- [Artificial Analysis DeepInfra provider data](https://artificialanalysis.ai/providers/deepinfra): exact `hostApiId`, model benchmark scores, provider-specific cost per Intelligence Index task and endpoint performance.
- [FrontierCode-AA 2.0](https://artificialanalysis.ai/evaluations/frontiercode-2-0) and [Terminal-Bench 4.1](https://artificialanalysis.ai/evaluations/terminalbench-4-1): coding/agentic capability, one evaluation page each.

Both benchmark pages serve a per-model score under a **generic `score` key** — not under a benchmark-specific field such as `frontierCode20` — so `scan_eval_rows` names the field when it reads a page. AA previously served both benchmarks in one payload; a comparable capability mean therefore still requires joining the two pages by model id, and a model scored on only one page is `uncovered`, never scored as zero.
- Explicit `model_aliases` in `policy.json`: models present in benchmark data but absent from DeepInfra's provider-cost dataset. These can enter the capability list, but their provider cost remains unknown and they cannot enter the value list.

Do not use benchmark rows with different versions as interchangeable evidence. Do not assign hypothetical scores from parent models or dated siblings. Never use article sentiment or search-result snippets as a numeric quality score.

### Capability list

```text
raw capability = 100 × mean(FrontierCode-AA 2.0, Terminal-Bench 4.1)
adjusted capability = raw capability × fidelity weight
```

`top_n` defaults to ten.

### Value list

Only models with **both** benchmark scores and a matching numeric DeepInfra cost measurement qualify:

```text
value = adjusted capability / measured DeepInfra cost per Intelligence Index task
```

Require raw capability ≥10 (configurable), then take the ten highest values. This is not the old local-fixture cost metric; it represents external Intelligence Index task economics.

Missing model benchmark coverage and missing provider cost coverage are different states. Neither is scored as zero.

### New / uncovered models

Recent models without a comparable benchmark pair are printed as `NEW/UNCOVERED CHALLENGERS`, not ranked at the bottom. A model with capability evidence but no DeepInfra task-cost measurement is `unranked in value`, not free.

`manual_keep` in `policy.json` retains a liked model even when it lacks comparable rankings. It does not give that model a synthetic rank or make it a value/default candidate. Currently GLM-5.2 is explicitly retained this way.

## Native precision preference

DeepInfra's serving `quantization` is compared with the released Hugging Face configuration. Explicit `fidelity_overrides` handle gated repositories or documented mixed formats.

| Kind | Default weight | Intent |
|---|---:|---|
| `native` | 1.00 | Matches released checkpoint precision |
| `upcast` | 1.00 | Higher-precision runtime of a quantized checkpoint; no further release downgrade |
| `converted_fp8` | 0.95 | Provider-side FP8 conversion of a higher-precision release |
| `converted_fp4` | 0.85 | Provider-side FP4 conversion of a higher-precision release |
| `unknown` | 1.00 | Insufficient evidence; shown explicitly, never penalized for missing metadata |

These are **policy preferences**, not universal claims about how much quality a numeric format loses. Tune them in `policy.json`. Do not hide unknown precision values. GLM-5.3 and GLM-5.3-Flash are identified as release FP8 → serving FP4; both retain that penalty. Kimi K3.1 Pro's serving precision is visibly marked unknown.

## OpenWebUI reconciliation

This runs on every normal sync, immediately after the Pi write, and is part of the default path. The script:

1. Sets the DeepInfra connection's `model_ids` to the selected union via `/openai/config/update`.
2. Round-trips and updates `/api/v1/configs/models`:
   - `DEFAULT_MODELS`: balanced default
   - `DEFAULT_PINNED_MODELS`: balanced union of each list's top three (usually five unique models; six when the lists do not overlap), ordered by adjusted capability
   - `MODEL_ORDER_LIST`: managed DeepInfra models first, then the entire pre-existing order of every other model
   - preserves model metadata and params

The balanced pin policy includes both capability and value leaders; it does not blindly omit the best cheap model merely because it ranks sixth on raw capability. `balanced_pins` deduplicates the union of each list's top three and is **not** truncated to a fixed count — a hard cap dropped whichever model sorted lowest by adjusted capability, which is normally the cheap value leader. The union is currently Kimi K3.1 Pro, DeepSeek V4.1 Flash 1214, Hy4, MiMo V2.6 Pro, MiMo V2.6 Flash and Hy4-flash.

The approved diff always includes the pin set, so the operator sees exactly which models become pinned before answering the Y/N prompt.

OpenWebUI's default pins affect users who have not customized pins. The script does not overwrite individual users' custom pin lists. Preserve the existing non-DeepInfra `MODEL_ORDER_LIST`; never replace it with only DeepInfra ids. Never round-trip API keys into logs. Before applying, full API config snapshots (including any connection keys) are stored only under `~/.cache/sync-deepinfra-models/openwebui-backups/` with mode 0600 files in a mode 0700 directory. OpenWebUI has no equivalent of Pi's pricing/caching metadata.

If OpenWebUI planning fails (missing key, unreachable host, no DeepInfra connection), the script emits a warning and continues with the Pi portion. Report the warning in your summary — do not re-run silently or claim a full sync.

## OpenHands reconciliation

When `openhands` is a selected target, the script plans profile updates over SSH to the OpenHands VM (default host `openhands`; `--openhands-host` / `OPENHANDS_SSH_HOST`):

1. Reads `~/.openhands/profiles/*.json` and the safe fields of `~/.openhands/settings.json` (`active_profile` + `agent_settings.llm` model/limits/costs/reasoning).
2. **Updates** every existing profile whose `model` is `deepinfra/<selected id>`:
   - `max_input_tokens` = DeepInfra `max_tokens` (context window)
   - `max_output_tokens` = `min(context, policy.max_output_tokens)` — 131072, matching pi's `maxTokens` and avoiding OpenHands's 16384 fallback cap
   - `input_cost_per_token` / `output_cost_per_token` = pi's effective per-million cost ÷ 1,000,000
   - `reasoning_effort: null`, `extended_thinking_budget: null` (pi sets `supportsReasoningEffort: false` for DeepInfra)
   - preserves `provider_connection_id`, auth, cache/retry and other fields.
3. **Extends** by creating a profile for every selected model that has no existing profile, named after the model basename (e.g. `Hy4.json`, `GLM-5.3-Flash.json`, `DeepSeek-V4.1-Flash-1214.json`), copying the active/`factory-glm53` profile as the template and setting the same fields. Existing profiles for models no longer selected are left untouched (never delete factory profiles).
4. If `settings.json`'s `active_profile` is one of the updated profiles, patches that same field set in `agent_settings.llm` (preserving encrypted API keys) so `/api/settings` stays in sync. If the active profile changed between plan and apply, the settings patch is skipped with a warning.

Planning is side-effect free; existing profile and settings files are backed up to `<file>.bak` before writing, and new profiles are mode 0600. `--plan` stores the exact profile file texts and the settings field patch (no secret values) and `--apply` replays them verbatim. A failed SSH/planning step warns and continues with the other selected targets.

## ntfy notification

After a successful apply the script POSTs a one-line summary to `NTFY_SERVER`/`NTFY_TOPIC` (bearer `NTFY_ACCESS_TOKEN` when set). A failure warns but does not roll back config. If `NTFY_SERVER` or `NTFY_TOPIC` is unset the step is skipped — mention that in the summary rather than pretending a notification went out.

## Pi reconciliation

### DeepInfra `models.json`

Only the DeepInfra provider's `models` array is replaced. Other providers, provider-level compatibility settings and comments remain unchanged. The final set is:

- capability top 10
- value top 10
- deduplicated union
- plus policy manual keeps

Every entry refreshes:

- id, display name, reasoning/text+image inputs
- context window and conservative output cap (DeepInfra's `max_tokens` is context, not an output limit)
- costs
- `promptCache.short` only when DeepInfra reports cached-input pricing
- known family thinking formats (`deepseek`, `zai`, `qwen`)

Other families fall back to Pi's DeepInfra behavior rather than guessed overrides.

### Pricing calculation

`cents_per_*_token` is actually USD/token ×100, so convert to USD/M with `×1e4`. Apply advertised discounts and then cache multipliers:

```text
effective input  = base input  × 1e4 × (1 - discount)
effective output = base output × 1e4 × (1 - discount)
cache read       = effective input × rate_per_input_token_cached
cache write      = effective input × rate_per_input_token_cache_write (when supplied; otherwise 0)
```

Example: DeepSeek V4.1 Flash 1017 base $0.20/$0.60 with `discount=0.51` becomes **$0.098/$0.294 per M**. The previous list price must not remain stale in Pi.

The script declares a conservative 300s short prompt-cache lifetime only where DeepInfra provides a cache-read rate. Cache routing comes from the existing provider-level `promptCacheKeyMode: "enabled"` comment/config, which is preserved. Standard pricing is used; priority/flex tiers are not substituted.

### `settings.json` and scoped models

Pi's `/scoped-models` UI reads **`enabledModels`**; there is no separate `scopedModels` key.

The script replaces only `deepinfra/...` entries in `enabledModels`, preserving non-DeepInfra scopes such as llama.cpp. Scope order is:

1. balanced default
2. remaining ranked union by adjusted capability
3. unranked manual keeps
4. preserved non-DeepInfra scopes

The default is the highest **adjusted-capability** member of the value list (`best-capability-in-value`). A current model default is changed only when it no longer exists in the selected union. Current intended default: `deepseek-ai/DeepSeek-V4.1-Flash-1017`.

Stale DeepInfra compaction overrides are removed. GLM-5.2 and GLM-5.3 overrides are retained because both models are retained.

## Backups and validation

Before every write, the previous file is saved beside the target as `<filename>.bak` (Pi, OpenHands profiles and settings). The JSONC provider array is revalidated before writing; Pi/OpenHands settings must parse as JSON. Planning is side-effect free: `plan_pi` / `plan_openwebui` / `plan_openhands` compute the full change set and only `commit_*` touches disk, SSH or OpenWebUI, so the table shown in the Y/N prompt is exactly what gets applied. Tests:

```bash
cd ~/.pi/agent/skills/sync-deepinfra-models
python3 scripts/test_sync.py

# Full read-only integration test (never prompts, never writes, never notifies):
python3 scripts/sync.py --dry-run --offline
```

Verify after an apply:

```bash
pi --offline --list-models deepinfra
python3 scripts/sync.py --dry-run --offline
```

The second command should show no material add/remove/default/pin changes when rerun without an upstream change. Check the actual settings, the `pi --list-models` output and OpenWebUI's pinned models before declaring success. Model availability through each endpoint/tool loop is a separate final gate, not a benchmark-quality score.

## Credentials

| Purpose | Source |
|---|---|
| DeepInfra API calls / Pi operation | `DEEPINFRA_API_KEY` |
| OpenWebUI | `OPENWEBUI_API_KEY`, else documented 1Password item in `scripts/sync.py` |
| OpenWebUI base URL | `OPENWEBUI_BASE_URL`, default `https://openwebui.app.usefulbits.io` |
| OpenHands SSH host | `OPENHANDS_SSH_HOST` or `--openhands-host`, default `openhands` (uses existing SSH config; no secret in the skill) |
| NTFY (notification step) | `NTFY_SERVER`, `NTFY_TOPIC`, `NTFY_ACCESS_TOKEN` |

Every value comes from the **process environment** only. The script reads no shell rc file, profile env file or shell history — it expects the variables to already be exported in the shell that runs it. If one is missing it says so and exits; supply it in the calling shell (or let the operator export it) rather than hunting for it.

Ranking and config generation need no model API call and no DeepInfra key. Credentials are never included in generated ranking files or printed config diffs.

## Files

- `scripts/sync.py`: discovery, ranking, reconciliation
- `scripts/test_sync.py`: regression tests
- `policy.json`: top-N, fidelity policy, aliases and manual keeps
- `~/.cache/sync-deepinfra-models/`: raw public sources, HF metadata cache and OpenWebUI pre-apply snapshots
- OpenHands (remote): `~/.openhands/profiles/*.json` + `~/.openhands/settings.json` on `--openhands-host`

No local task results influence ranks. A short real Pi tool-loop check may be run before enabling an endpoint, but it is an integration gate, not another capability input.
