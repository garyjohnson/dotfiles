#!/usr/bin/env python3
"""Rank DeepInfra-hosted coding models from public benchmarks and reconcile Pi/OpenWebUI.

Sources (no API key required):
  https://api.deepinfra.com/models/list
  https://artificialanalysis.ai/providers/deepinfra
  https://artificialanalysis.ai/evaluations/frontiercode-2-0

Local task results are deliberately NOT ranking inputs. Benchmark/model coverage is
kept separate from provider-cost coverage: unknown data is never scored as zero.
"""
from __future__ import annotations

import argparse, datetime, json, os, re, subprocess, sys, time, urllib.request
from copy import deepcopy
from pathlib import Path
from typing import Any

SKILL = Path(__file__).resolve().parents[1]
CACHE = Path.home() / '.cache' / 'sync-deepinfra-models'
DEEPINFRA_URL = 'https://api.deepinfra.com/models/list'
PLAN_SCHEMA = 'sync-deepinfra-models/plan/v1'
AA_PROVIDER_URL = 'https://artificialanalysis.ai/providers/deepinfra'
AA_FRONTIER_URL = 'https://artificialanalysis.ai/evaluations/frontiercode-2-0'
AA_TERMINAL_URL = 'https://artificialanalysis.ai/evaluations/terminalbench-4-1'
OPENHANDS_HOST = os.environ.get('OPENHANDS_SSH_HOST', 'openhands')
OPENHANDS_PROFILES_REMOTE = '~/.openhands/profiles'
OPENHANDS_SETTINGS_REMOTE = '~/.openhands/settings.json'
TARGETS = ('pi', 'openwebui', 'openhands')
DEFAULT_TARGETS = TARGETS


def log(s: str) -> None: print(s)
def warn(s: str) -> None: print('WARN:', s, file=sys.stderr)
def die(s: str, code: int = 1) -> None: print('ERROR:', s, file=sys.stderr); raise SystemExit(code)


def fetch(url: str, cache_name: str, *, offline: bool, refresh: bool) -> str:
    path = CACHE / cache_name
    if path.exists() and (offline or (cache_name.startswith('hf/') and not refresh)):
        return path.read_text()
    if offline:
        die(f'offline and no cached source: {path}')
    req = urllib.request.Request(url, headers={'User-Agent': 'sync-deepinfra-models/2.0 (public benchmark sync)'})
    try:
        with urllib.request.urlopen(req, timeout=60) as response:
            text = response.read().decode()
    except Exception as exc:
        if path.exists():
            warn(f'{url} failed ({exc}); using cached copy')
            return path.read_text()
        die(f'failed to fetch {url}: {exc}')
    if len(text) < 1000:
        die(f'suspiciously short response from {url}')
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return text


def try_fetch(url: str, cache_name: str, *, offline: bool, refresh: bool) -> str | None:
    """Fetch a source that is useful but not required for a catalog."""
    try:
        return fetch(url, cache_name, offline=offline, refresh=refresh)
    except SystemExit:
        warn(f'{url} unavailable; continuing without it')
        return None


def next_flight_text(html: str) -> str:
    """Decode the public Next.js RSC strings into searchable JSON-bearing text."""
    chunks = []
    for match in re.finditer(r'self\.__next_f\.push\((.*?)\)</script>', html, re.S):
        try:
            value = json.loads(match.group(1))
            chunks.append(str(value[1]))
        except (ValueError, IndexError, TypeError):
            continue
    result = ''.join(chunks)
    if len(result) < 1000:
        die('Artificial Analysis page structure changed: no Next.js data found')
    return result


def parse_provider_records(text: str) -> list[dict]:
    records, seen = [], set()
    decoder = json.JSONDecoder()
    for match in re.finditer(r'\{"label":"', text):
        try:
            obj, _ = decoder.raw_decode(text, match.start())
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict) or not obj.get('hostApiId') or not obj.get('model', {}).get('scores'):
            continue
        key = obj['hostApiId'] + '|' + obj['label']
        if key not in seen:
            seen.add(key); records.append(obj)
    if len(records) < 20:
        die(f'Artificial Analysis provider parse returned only {len(records)} records; refusing to sync')
    return records


def scan_eval_rows(text: str, field: str) -> dict[str, dict[str, dict]]:
    """Extract per-model scores from one public AA evaluation payload.

    AA serves the score for the evaluation a page is about under a generic
    `score` field (alongside `intelligenceIndex`), not under a
    benchmark-specific key, so the caller names the field it wants it read as.
    Returns slug -> {model id: row}.
    """
    decoder = json.JSONDecoder()
    rows: dict[str, dict[str, dict]] = {}
    for match in re.finditer(r'"slug":"([a-z0-9.\-]+)"', text):
        slug = match.group(1)
        start = text.rfind('{"id":', 0, match.start())
        if start < 0: continue
        try:
            obj, _ = decoder.raw_decode(text, start)
        except json.JSONDecodeError:
            continue
        if obj.get('slug') != slug: continue
        value = obj.get('score')
        if not isinstance(value, (int, float)): continue
        rows.setdefault(slug, {}).setdefault(obj.get('id'), {
            'id': obj.get('id'), 'slug': slug, 'effort': obj.get('effort'), field: value,
        })
    return rows


def parse_benchmark_records(frontier_text: str, terminal_text: str | None = None) -> dict[str, list[dict]]:
    """Join FrontierCode-AA 2.0 and Terminal-Bench 4.1 scores per model.

    AA now splits what used to be a single combined benchmark payload across
    two evaluation pages. A comparable capability mean needs *both* scores, so
    models present on only one page are dropped rather than scored as zero.
    """
    if terminal_text is None:
        return {}
    frontier = scan_eval_rows(frontier_text, 'frontierCode20')
    terminal = scan_eval_rows(terminal_text, 'terminalBench41')
    joined: dict[str, list[dict]] = {}
    for slug in sorted(set(frontier) & set(terminal)):
        frows, trows = frontier[slug], terminal[slug]
        for model_id in sorted(set(frows) & set(trows)):
            row = dict(frows[model_id])
            row['terminalBench41'] = trows[model_id]['terminalBench41']
            joined.setdefault(slug, []).append(row)
        if not joined.get(slug):
            # Same slug released under different row ids: fall back to a
            # one-to-one pairing only, never a cross-product of variants.
            if len(frows) == 1 and len(trows) == 1:
                row = dict(next(iter(frows.values())))
                row['terminalBench41'] = next(iter(trows.values()))['terminalBench41']
                joined[slug] = [row]
    return joined


def env_value(name: str) -> str | None:
    """Read a credential/config value from the process environment only.

    Never scrape shell rc files, profile env files or shell history for
    credentials: if a variable is missing, report it and let the operator
    supply it.
    """
    return os.environ.get(name) or None


def quant_details(value: Any) -> list[dict]:
    found = []
    if isinstance(value, dict):
        for key, child in value.items():
            if key == 'quantization_config' and isinstance(child, dict): found.append(child)
            else: found.extend(quant_details(child))
    elif isinstance(value, list):
        for child in value: found.extend(quant_details(child))
    return found


def release_dtype(config: dict) -> str:
    text = config.get('text_config') or {}
    return str(config.get('torch_dtype') or config.get('dtype') or text.get('torch_dtype') or text.get('dtype') or '')


def infer_fidelity(mid: str, service_quant: Any, policy: dict, *, offline: bool, refresh: bool) -> dict:
    overrides = policy.get('fidelity_overrides', {})
    if mid in overrides: return dict(overrides[mid])
    service = str(service_quant or '').lower().replace('bfloat16', 'bf16')
    if not service:
        return {'kind': 'unknown', 'detail': 'DeepInfra serving precision undisclosed', 'source': DEEPINFRA_URL}
    path = CACHE / 'hf' / (mid.replace('/', '__') + '.json')
    url = f'https://huggingface.co/{mid}/raw/main/config.json'
    config = None
    if offline and not path.exists():
        return {'kind': 'unknown', 'detail': f'serving={service_quant}; release precision not cached', 'source': url}
    try:
        config = json.loads(fetch(url, 'hf/' + path.name, offline=offline, refresh=refresh))
    except SystemExit:
        # A gated/missing model repo is not evidence of conversion. Crucially, do
        # not abort a whole sync for supplementary precision metadata.
        pass
    if config is None:
        return {'kind': 'unknown', 'detail': f'serving={service_quant}; release precision unavailable', 'source': url}
    qs = quant_details(config)
    qtext = json.dumps(qs).lower()
    dtype = release_dtype(config).lower().replace('bfloat16', 'bf16')
    source = url
    if service in ('bf16', 'fp16') and qs:
        return {'kind': 'upcast', 'detail': f'{service} upcast of release checkpoint', 'source': source}
    if service == 'fp8' and 'fp8' in qtext:
        return {'kind': 'native', 'detail': 'native FP8', 'source': source}
    if service == 'mxfp4' and 'mxfp4' in qtext:
        return {'kind': 'native', 'detail': 'native MXFP4', 'source': source}
    if service == 'fp4' and ('nvfp4' in qtext or 'mxfp4' in qtext):
        return {'kind': 'native', 'detail': 'native 4-bit checkpoint', 'source': source}
    if service in ('fp4', 'mxfp4') and (qs or dtype in ('bf16', 'fp16')):
        if qs and 'fp4' not in qtext and 'nvfp4' not in qtext and 'mxfp4' not in qtext or dtype in ('bf16', 'fp16'):
            return {'kind': 'converted_fp4', 'detail': f'{dtype or "release"} → {service}', 'source': source}
    if service == 'fp8' and not qs and dtype in ('bf16', 'fp16'):
        return {'kind': 'converted_fp8', 'detail': f'{dtype} → FP8', 'source': source}
    if service == 'fp4' and qs and 'fp8' in qtext:
        return {'kind': 'converted_fp4', 'detail': 'release FP8 → FP4', 'source': source}
    if not qs:
        if service == dtype:
            return {'kind': 'native', 'detail': f'native {dtype}', 'source': source}
        if service in ('fp8', 'fp4', 'mxfp4') and dtype in ('bf16', 'fp16'):
            kind = 'converted_fp8' if service == 'fp8' else 'converted_fp4'
            return {'kind': kind, 'detail': f'{dtype} → {service}', 'source': source}
    return {'kind': 'unknown', 'detail': f'serving={service_quant}; release precision unclear', 'source': source}


def prices(model: dict) -> dict:
    p = model.get('pricing') or {}
    if p.get('type') != 'tokens': raise ValueError('not token priced')
    discount = float(p.get('discount') or 0)
    if not 0 <= discount < 1: raise ValueError(f'invalid discount {discount}')
    multiplier = 1 - discount
    inp = float(p['cents_per_input_token']) * 1e4 * multiplier
    output = float(p['cents_per_output_token']) * 1e4 * multiplier
    cache_mult = p.get('rate_per_input_token_cached')
    cache_write_mult = p.get('rate_per_input_token_cache_write')
    return {
        'input': round(inp, 8),
        'output': round(output, 8),
        'cacheRead': round(inp * float(cache_mult), 8) if cache_mult is not None else 0,
        'cacheWrite': round(inp * float(cache_write_mult), 8) if cache_write_mult is not None else 0,
        '_discounted_input': inp,
        '_discount': discount,
        '_has_cache': cache_mult is not None,
    }


def candidates(policy: dict, offline: bool, refresh: bool) -> tuple[list[dict], list[dict], dict]:
    catalog_raw = fetch(DEEPINFRA_URL, 'deepinfra-models.json', offline=offline, refresh=refresh)
    catalog_list = json.loads(catalog_raw)
    catalog = {m['model_name']: m for m in catalog_list}
    provider_html = fetch(AA_PROVIDER_URL, 'aa-deepinfra.html', offline=offline, refresh=refresh)
    benchmark_html = fetch(AA_FRONTIER_URL, 'aa-frontiercode.html', offline=offline, refresh=refresh)
    terminal_html = try_fetch(AA_TERMINAL_URL, 'aa-terminalbench.html', offline=offline, refresh=refresh)
    providers = parse_provider_records(next_flight_text(provider_html))
    benchmark = parse_benchmark_records(
        next_flight_text(benchmark_html),
        next_flight_text(terminal_html) if terminal_html else None,
    )
    if terminal_html is None:
        warn('Terminal-Bench 4.1 source missing; benchmark aliases cannot resolve')
    aliases = policy.get('model_aliases', {})
    by_id: dict[str, list[dict]] = {}
    for obj in providers:
        by_id.setdefault(obj['hostApiId'], []).append(obj)

    scored = []
    for mid in sorted(by_id):
        model = catalog.get(mid)
        if not eligible(model, policy): continue
        # Prefer the highest capability representation, but retain its exact provider cost.
        options = []
        for obj in by_id[mid]:
            s = obj['model']['scores']
            f, t = s.get('frontiercode-2-0'), s.get('terminalbench-4-1')
            if isinstance(f, (int, float)) and isinstance(t, (int, float)):
                options.append((f * 50 + t * 50, obj))
        if options:
            raw, obj = max(options, key=lambda pair: pair[0])
            record = make_record(mid, model, raw, obj, policy, offline, refresh)
            scored.append(record)

    # Exact benchmark aliases close gaps for new models not yet present in the
    # provider dataset. Their *provider cost coverage* remains unknown and is not
    # allowed into the value table as zero/free.
    for mid in sorted(aliases):
        if any(r['id'] == mid for r in scored) or not eligible(catalog.get(mid), policy): continue
        choices = benchmark.get(aliases[mid], [])
        choices = [x for x in choices if isinstance(x.get('frontierCode20'), (int, float)) and isinstance(x.get('terminalBench41'), (int, float))]
        if not choices: continue
        obj = max(choices, key=lambda x: (
            x['frontierCode20'] + x['terminalBench41'],
            1 if isinstance(x.get('effort'), dict) and x['effort'].get('slug') == 'max' else 0,
        ))
        raw = (obj['frontierCode20'] + obj['terminalBench41']) * 50
        scored.append(make_record(mid, catalog[mid], raw, None, policy, offline, refresh))

    # Recent endpoints without a comparable pair are reported, not assigned zero.
    challengers = []
    covered = {r['id'] for r in scored}
    for mid, model in sorted(catalog.items()):
        if not eligible(model, policy) or mid in covered: continue
        if model.get('is_partner') or model.get('deprecated'): continue
        created = model.get('create_ts') or ''
        if created:
            challengers.append({'id': mid, 'created': created, 'reason': 'no comparable external benchmark pair'})
    manual = []
    for mid in policy.get('manual_keep', []):
        if mid in covered: continue
        model = catalog.get(mid)
        if not eligible(model, policy):
            warn(f'manual_keep model unavailable or ineligible: {mid}')
            continue
        manual.append(manual_record(mid, model, policy, offline, refresh))
    ranked = sorted(scored, key=lambda r: (-r['adjusted'], r['id']))
    sources = {'deepinfra': DEEPINFRA_URL, 'provider': AA_PROVIDER_URL, 'benchmarks': AA_FRONTIER_URL}
    return ranked, challengers, {'catalog': catalog, 'sources': sources, 'manual_keep': manual}


def eligible(model: dict | None, policy: dict) -> bool:
    if not model or model.get('type') != 'text-generation' or model.get('is_partner') or model.get('deprecated'): return False
    tags = model.get('tags') or []
    if 'tools' not in tags: return False
    if int(model.get('max_tokens') or 0) < int(policy['min_context']): return False
    if (model.get('pricing') or {}).get('type') != 'tokens': return False
    return True


def make_record(mid: str, model: dict, raw: float, provider: dict | None, policy: dict, offline: bool, refresh: bool) -> dict:
    fidelity = infer_fidelity(mid, model.get('quantization'), policy, offline=offline, refresh=refresh)
    weight = float(policy['quant_weights'][fidelity['kind']])
    cost = (provider or {}).get('pricing', {}).get('costPerTask')
    if not isinstance(cost, (int, float)) or cost <= 0: cost = None
    token_price = prices(model)
    performance = (provider or {}).get('performance', {})
    return {
        'id': mid, 'raw': raw, 'adjusted': raw * weight,
        'frontiercode': None if provider is None else provider['model']['scores'].get('frontiercode-2-0') * 100,
        'terminalbench': None if provider is None else provider['model']['scores'].get('terminalbench-4-1') * 100,
        'fidelity_kind': fidelity['kind'], 'fidelity_weight': weight, 'fidelity_detail': fidelity['detail'], 'fidelity_source': fidelity['source'],
        'cost_task': cost, 'value': raw * weight / cost if cost else None,
        'price': token_price, 'model': model, 'speed': performance.get('outputSpeed'),
    }


def manual_record(mid: str, model: dict, policy: dict, offline: bool, refresh: bool) -> dict:
    fidelity = infer_fidelity(mid, model.get('quantization'), policy, offline=offline, refresh=refresh)
    return {
        'id': mid, 'raw': None, 'adjusted': float('-inf'), 'frontiercode': None, 'terminalbench': None,
        'fidelity_kind': fidelity['kind'], 'fidelity_weight': policy['quant_weights'][fidelity['kind']],
        'fidelity_detail': fidelity['detail'], 'fidelity_source': fidelity['source'],
        'cost_task': None, 'value': None, 'price': prices(model), 'model': model, 'speed': None,
        'manual_keep': True,
    }


def select(ranked: list[dict], top_n: int, min_value_quality: float) -> tuple[list[dict], list[dict], list[dict]]:
    capability = ranked[:top_n]
    eligible_values = [r for r in ranked if r['cost_task'] is not None and r['raw'] >= min_value_quality]
    values = sorted(eligible_values, key=lambda r: (-r['value'], r['id']))[:top_n]
    by_id, selected = set(), []
    for r in capability + values:
        if r['id'] not in by_id: selected.append(r); by_id.add(r['id'])
    return capability, values, selected


def label(mid: str) -> str:
    base = mid.split('/', 1)[-1]
    base = re.sub(r'-(it|instruct|turbo)$', '', base, flags=re.I).replace('_', ' ').replace('-', ' ')
    base = re.sub(r'\s+', ' ', base).strip()
    for a, b in [('glm','GLM'),('kimi','Kimi'),('deepseek','DeepSeek'),('qwen','Qwen'),('mimo','MiMo'),('minimax','MiniMax'),('inkling','Inkling'),('nemotron','Nemotron'),('hy4','Hy4'),('gemma','Gemma'),('muse','Muse')]:
        base = re.sub(rf'\b{a}\b', b, base, flags=re.I)
    return base + ' (DeepInfra)'


def model_entry(c: dict, policy: dict) -> dict:
    mid, model, price = c['id'], c['model'], c['price']
    tags = model.get('tags') or []
    reasoning = 'reasoning' in tags and 'non-reasoning' not in tags
    context = int(model.get('max_tokens') or 0)
    entry = {
        'id': mid, 'name': label(mid), 'reasoning': reasoning,
        'input': ['text'] + (['image'] if 'multimodal' in tags else []),
        'contextWindow': context, 'maxTokens': min(context, int(policy['max_output_tokens'])),
        'cost': {k: price[k] for k in ('input', 'output', 'cacheRead', 'cacheWrite')},
    }
    if price['_has_cache']: entry['promptCache'] = {'short': int(policy['prompt_cache_short_seconds'])}
    low = mid.lower()
    fmt = 'deepseek' if 'deepseek' in low else 'zai' if 'glm' in low or 'zai-org' in low else 'qwen' if 'qwen' in low else None
    if reasoning and fmt: entry['compat'] = {'thinkingFormat': fmt}
    return entry


# JSONC-preserving helpers: only the DeepInfra provider's models array is replaced.
def matching_delimiter(text: str, start: int, opening: str, closing: str) -> int:
    depth, i = 1, start + 1
    while i < len(text):
        if text[i] == '"':
            i += 1
            while i < len(text) and text[i] != '"':
                i += 2 if text[i] == '\\' else 1
        elif text[i] == '/' and i + 1 < len(text) and text[i + 1] == '/':
            end = text.find('\n', i + 2); i = len(text) if end < 0 else end
        elif text[i] == '/' and i + 1 < len(text) and text[i + 1] == '*':
            end = text.find('*/', i + 2)
            if end < 0: die('unterminated comment in models.json')
            i = end + 2
        elif text[i] == opening: depth += 1
        elif text[i] == closing:
            depth -= 1
            if depth == 0: return i
        i += 1
    die(f'unterminated {opening}{closing} block in models.json')


def validate_jsonc(text: str) -> dict:
    no_comments = re.sub(r'^\s*//.*$', '', text, flags=re.M)
    no_trailing = re.sub(r',(\s*[}\]])', r'\1', no_comments)
    return json.loads(no_trailing)


def replace_deepinfra_models(text: str, models: list[dict]) -> str:
    match = re.search(r'\n(\s*)"deepinfra"\s*:\s*\{', text)
    if not match: die('no DeepInfra provider in models.json')
    provider_end = matching_delimiter(text, match.end() - 1, '{', '}')
    block = text[match.end() - 1:provider_end + 1]
    models_match = re.search(r'\n(\s*)"models"\s*:\s*\[', block)
    if not models_match: die('no models array in DeepInfra provider')
    array_open = match.end() - 1 + models_match.end() - 1
    array_end = matching_delimiter(text, array_open, '[', ']')
    indent = models_match.group(1) + '  '
    rendered = json.dumps(models, indent=2)
    rendered = '\n'.join((indent + line if line else line) for line in rendered.splitlines())
    replacement = '\n' + models_match.group(1) + '"models": ' + rendered
    new_text = text[:match.end() - 1 + models_match.start()] + replacement + text[array_end + 1:]
    validate_jsonc(new_text)
    return new_text


def default_record(values: list[dict]) -> dict:
    if not values: die('no value-ranked model available for default selection')
    return max(values, key=lambda r: (r['adjusted'], -r['cost_task']))


def backup(path: Path) -> None:
    target = Path(str(path) + '.bak')
    target.write_text(path.read_text())


def plan_pi(selected: list[dict], default: dict, models_path: Path, settings_path: Path, policy: dict) -> dict:
    """Compute the full Pi change set without touching disk."""
    raw = models_path.read_text()
    old = validate_jsonc(raw)
    previous = {m['id'] for m in old['providers']['deepinfra'].get('models', [])}
    wanted = [model_entry(r, policy) for r in sorted(selected, key=lambda r: r['id'].lower())]
    new_text = replace_deepinfra_models(raw, wanted)
    new_ids = {m['id'] for m in wanted}
    settings_before = settings_path.read_text()
    settings_after = sync_settings_preview(settings_before, selected, default)
    return {
        'models_added': sorted(new_ids - previous), 'models_removed': sorted(previous - new_ids),
        'models_changed': [m['id'] for m in wanted if model_metadata_changed(m, old['providers']['deepinfra']['models'])],
        'count': len(wanted), 'settings': settings_after,
        'models_changed_on_disk': new_text != raw,
        'previous_default': old.get('defaultModel'),
        'models_path': models_path, 'settings_path': settings_path,
        'settings_before': settings_before, 'new_text': new_text,
        'settings_text': settings_after_text(settings_before, selected, default),
    }


def settings_after_text(settings_before: str, selected: list[dict], default: dict) -> str:
    """Render the post-apply settings document exactly as commit_pi would write it."""
    cfg = json.loads(settings_before)
    apply_settings(cfg, selected, default)
    return json.dumps(cfg, indent=2) + '\n'


def commit_pi(plan: dict, selected: list[dict], default: dict) -> None:
    models_path, settings_path = plan['models_path'], plan['settings_path']
    if plan['models_changed_on_disk']:
        backup(models_path); models_path.write_text(plan['new_text'])
    if plan['settings']['changed']:
        backup(settings_path)
        cfg = json.loads(plan['settings_before'])
        apply_settings(cfg, selected, default)
        settings_path.write_text(json.dumps(cfg, indent=2) + '\n')


def change_count(plan: dict) -> int:
    return len(plan['models_added']) + len(plan['models_removed']) + len(plan['models_changed']) + (1 if plan['settings']['changed'] else 0)


def model_metadata_changed(new: dict, old_models: list[dict]) -> bool:
    for old in old_models:
        if old['id'] == new['id']: return old != new
    return False


def scope_plan(cfg: dict, selected: list[dict], default: dict) -> list[str]:
    cycle = [default['id']] + [r['id'] for r in sorted(selected, key=lambda r: (-r['adjusted'], r['id'])) if r['id'] != default['id']]
    enabled = cfg.get('enabledModels')
    preserved = [x for x in enabled if not x.startswith('deepinfra/')] if isinstance(enabled, list) else []
    return ['deepinfra/' + mid for mid in cycle] + preserved


def apply_settings(cfg: dict, selected: list[dict], default: dict) -> None:
    chosen = {r['id'] for r in selected}
    cfg['enabledModels'] = scope_plan(cfg, selected, default)
    if cfg.get('defaultProvider') == 'deepinfra' and cfg.get('defaultModel') not in chosen: cfg['defaultModel'] = default['id']
    compaction = cfg.get('compaction', {}).get('modelOverrides', {})
    for key in list(compaction):
        if key.startswith('deepinfra/') and key.split('/', 1)[1] not in chosen: del compaction[key]


def sync_settings_preview(raw: str, selected: list[dict], default: dict) -> dict:
    old = json.loads(raw)
    cfg = deepcopy(old)
    old_enabled = old.get('enabledModels') or []
    old_default = old.get('defaultModel')
    old_compaction = set(old.get('compaction', {}).get('modelOverrides', {}))
    apply_settings(cfg, selected, default)
    return {
        'scoped': [x for x in cfg['enabledModels'] if x.startswith('deepinfra/')],
        'removed_scopes': [x for x in old_enabled if x.startswith('deepinfra/') and x not in cfg['enabledModels']],
        'default_from': old_default if old_default != cfg.get('defaultModel') else None,
        'default_to': cfg['defaultModel'] if old_default != cfg.get('defaultModel') else None,
        'removed_compaction': sorted(old_compaction - set(cfg.get('compaction', {}).get('modelOverrides', {}))),
        'changed': cfg != old,
    }


def openhands_profile_stem(mid: str, taken: set[str]) -> str:
    base = re.sub(r'[^A-Za-z0-9._-]+', '-', mid.split('/', 1)[-1]).strip('-') or 'model'
    name = base
    if name in taken:
        parent = re.sub(r'[^A-Za-z0-9._-]+', '-', mid.split('/', 1)[0]).strip('-') or 'deepinfra'
        name = f'{parent}-{base}'
    candidate, i = name, 2
    while candidate in taken:
        candidate = f'{name}-{i}'; i += 1
    return candidate


def openhands_profile_for_record(record: dict, template: dict, policy: dict) -> dict:
    """Build an OpenHands LLM profile from a selected DeepInfra record.

    Mirrors pi's DeepInfra values: contextWindow -> max_input_tokens,
    maxTokens (policy cap) -> max_output_tokens, per-million costs / 1e6 ->
    per-token costs, and no reasoning_effort/extended thinking budget (pi sets
    supportsReasoningEffort false for DeepInfra).
    """
    mid, model, price = record['id'], record['model'], record['price']
    context = int(model.get('max_tokens') or 0)
    profile = deepcopy(template)
    profile['model'] = 'deepinfra/' + mid
    profile['max_input_tokens'] = context
    profile['max_output_tokens'] = min(context, int(policy['max_output_tokens']))
    profile['input_cost_per_token'] = round(price['input'] / 1e6, 12)
    profile['output_cost_per_token'] = round(price['output'] / 1e6, 12)
    profile['reasoning_effort'] = None
    profile['extended_thinking_budget'] = None
    profile.setdefault('schema_version', 1)
    return profile


def _openhands_snapshot_script() -> str:
    return r"""
import json, os
from pathlib import Path
base = Path.home() / '.openhands'
profiles = {}
pdir = base / 'profiles'
if pdir.is_dir():
    for path in sorted(pdir.glob('*.json')):
        profiles[path.name] = json.loads(path.read_text())
settings = {'exists': False}
sp = base / 'settings.json'
if sp.exists():
    d = json.loads(sp.read_text())
    llm = ((d.get('agent_settings') or {}).get('llm') or {})
    fields = ('model', 'max_input_tokens', 'max_output_tokens',
              'input_cost_per_token', 'output_cost_per_token',
              'reasoning_effort', 'extended_thinking_budget')
    settings = {'exists': True, 'active_profile': d.get('active_profile'),
                'llm': {k: llm.get(k) for k in fields}}
print(json.dumps({'profiles': profiles, 'settings': settings}))
"""


def _openhands_apply_script() -> str:
    return r"""
import json, os, sys
from pathlib import Path
payload = json.load(sys.stdin)
base = Path.home() / '.openhands'
pdir = base / 'profiles'
pdir.mkdir(parents=True, exist_ok=True)
for write in payload.get('writes') or []:
    path = pdir / write['name']
    if write.get('existed') and path.exists():
        Path(str(path) + '.bak').write_text(path.read_text())
    path.write_text(write['new_text'])
    try: path.chmod(0o600)
    except OSError: pass
if payload.get('settings_changed') and payload.get('settings_patch'):
    sp = base / 'settings.json'
    if sp.exists():
        doc = json.loads(sp.read_text())
        if doc.get('active_profile') != payload.get('settings_active_profile'):
            print('WARN: OpenHands active_profile changed since plan; skipping settings.json patch', file=sys.stderr)
        else:
            llm = ((doc.get('agent_settings') or {}).get('llm'))
            if not isinstance(llm, dict):
                print('WARN: OpenHands settings.json has no agent_settings.llm', file=sys.stderr)
            else:
                Path(str(sp) + '.bak').write_text(sp.read_text())
                llm.update(payload['settings_patch'])
                sp.write_text(json.dumps(doc, indent=2) + '\n')
                try: sp.chmod(0o600)
                except OSError: pass
print(json.dumps({'applied': True}))
"""


def _ssh_openhands(host: str, script: str) -> str:
    cmd = ['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=15', host, 'python3', '-']
    result = subprocess.run(cmd, input=script, capture_output=True, text=True, timeout=120)
    if result.returncode != 0:
        raise RuntimeError((result.stderr or result.stdout).strip()[:500] or f'ssh {host} failed')
    return result.stdout


def fetch_openhands_snapshot(host: str) -> dict:
    out = _ssh_openhands(host, _openhands_snapshot_script())
    try: return json.loads(out)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f'invalid OpenHands snapshot from {host}: {out[:200]}') from exc


def plan_openhands_snapshot(selected: list[dict], snapshot: dict, policy: dict, *,
                            host: str | None = None,
                            profiles_dir: str = OPENHANDS_PROFILES_REMOTE,
                            settings_path: str = OPENHANDS_SETTINGS_REMOTE) -> dict:
    """Plan OpenHands profile updates/additions from a snapshot without writing."""
    profiles = snapshot.get('profiles') or {}
    existing: dict[str, dict] = {}
    for filename, data in sorted(profiles.items()):
        if not isinstance(data, dict): continue
        model = data.get('model') or ''
        mid = model.split('/', 1)[1] if model.startswith('deepinfra/') else model
        existing.setdefault(mid, {'name': filename, 'stem': Path(filename).stem, 'data': data})

    settings = snapshot.get('settings') or {}
    active_profile = settings.get('active_profile')

    template = None
    if active_profile:
        for entry in existing.values():
            if entry['stem'] == active_profile and entry['data'].get('provider_connection_id'):
                template = entry['data']; break
    if template is None and 'zai-org/GLM-5.3' in existing and existing['zai-org/GLM-5.3']['data'].get('provider_connection_id'):
        template = existing['zai-org/GLM-5.3']['data']
    if template is None:
        for entry in existing.values():
            if entry['data'].get('provider_connection_id'):
                template = entry['data']; break
    if template is None:
        raise RuntimeError('no OpenHands profile with provider_connection_id to use as template')

    taken = {entry['stem'] for entry in existing.values()}
    writes, added, updated, unchanged = [], [], [], []
    updated_profiles: dict[str, dict] = {}
    for record in sorted(selected, key=lambda r: r['id'].lower()):
        mid = record['id']
        if mid in existing:
            entry = existing[mid]
            old = entry['data']
            new = openhands_profile_for_record(record, old, policy)
            if new != old:
                writes.append({'name': entry['name'], 'existed': True,
                               'new_text': json.dumps(new, indent=2) + '\n'})
                updated.append(entry['stem'])
            else:
                unchanged.append(entry['stem'])
            updated_profiles[entry['stem']] = new
        else:
            stem = openhands_profile_stem(mid, taken); taken.add(stem)
            name = f'{stem}.json'
            new = openhands_profile_for_record(record, template, policy)
            writes.append({'name': name, 'existed': False,
                           'new_text': json.dumps(new, indent=2) + '\n'})
            added.append(stem); updated_profiles[stem] = new

    settings_patch = None
    settings_changed = False
    settings_active = None
    if active_profile and active_profile in updated_profiles and settings.get('exists'):
        llm = settings.get('llm') or {}
        prof = updated_profiles[active_profile]
        fields = ('model', 'max_input_tokens', 'max_output_tokens',
                  'input_cost_per_token', 'output_cost_per_token',
                  'reasoning_effort', 'extended_thinking_budget')
        patch = {k: prof.get(k) for k in fields}
        if any(llm.get(k) != v for k, v in patch.items()):
            settings_patch = patch
            settings_changed = True
            settings_active = active_profile

    return {
        'host': host, 'profiles_dir': profiles_dir, 'settings_path': settings_path,
        'profiles_added': sorted(added), 'profiles_updated': sorted(updated),
        'profiles_unchanged': sorted(unchanged), 'writes': writes,
        'settings_patch': settings_patch, 'settings_changed': settings_changed,
        'settings_active_profile': settings_active,
        'changed': bool(writes) or settings_changed,
    }


def plan_openhands(selected: list[dict], host: str, policy: dict) -> dict:
    return plan_openhands_snapshot(selected, fetch_openhands_snapshot(host), policy, host=host)


def apply_openhands_local(plan: dict, profiles_dir: Path, settings_path: Path) -> None:
    """Local apply helper (used by tests); remote path uses commit_openhands."""
    if not plan or not plan.get('changed'): return
    profiles_dir.mkdir(parents=True, exist_ok=True)
    for write in plan.get('writes') or []:
        path = profiles_dir / write['name']
        if write.get('existed') and path.exists(): backup(path)
        path.write_text(write['new_text'])
        try: path.chmod(0o600)
        except OSError: pass
    if plan.get('settings_changed') and plan.get('settings_patch') and settings_path.exists():
        doc = json.loads(settings_path.read_text())
        if doc.get('active_profile') != plan.get('settings_active_profile'):
            warn(f'OpenHands active_profile changed since plan ({doc.get("active_profile")!r}); skipping settings.json patch')
            return
        llm = ((doc.get('agent_settings') or {}).get('llm'))
        if not isinstance(llm, dict):
            raise RuntimeError('OpenHands settings.json has no agent_settings.llm')
        backup(settings_path)
        llm.update(plan['settings_patch'])
        settings_path.write_text(json.dumps(doc, indent=2) + '\n')
        try: settings_path.chmod(0o600)
        except OSError: pass


def commit_openhands(plan: dict) -> None:
    if not plan or not plan.get('changed'): return
    if plan.get('host'):
        payload = {k: plan.get(k) for k in ('writes', 'settings_patch', 'settings_changed', 'settings_active_profile')}
        script = _openhands_apply_script().replace(
            'payload = json.load(sys.stdin)',
            f'payload = json.loads({json.dumps(payload)!r})', 1)
        out = _ssh_openhands(plan['host'], script)
        if not out.strip(): raise RuntimeError(f'OpenHands apply on {plan["host"]} returned no output')
        return
    apply_openhands_local(plan, Path(plan.get('profiles_dir') or OPENHANDS_PROFILES_REMOTE),
                          Path(plan.get('settings_path') or OPENHANDS_SETTINGS_REMOTE))


def owui_token() -> str:
    token = env_value('OPENWEBUI_API_KEY')
    if token: return token
    result = subprocess.run(['op', 'read', 'op://Development - Agent/ve2zsdw2mzs7gewrcnxlelq2ee/credential'], capture_output=True, text=True, timeout=30)
    if result.returncode == 0 and result.stdout.strip(): return result.stdout.strip()
    die('OpenWebUI API key unavailable (OPENWEBUI_API_KEY or the documented 1Password item)')


def owui_call(base: str, token: str, path: str, data: dict | None = None) -> dict:
    req = urllib.request.Request(base.rstrip('/') + path, data=json.dumps(data).encode() if data is not None else None, headers={'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'}, method='POST' if data is not None else 'GET')
    with urllib.request.urlopen(req, timeout=30) as response: return json.loads(response.read().decode())


def balanced_pins(capability: list[dict], values: list[dict], each: int = 3) -> list[dict]:
    """Balanced pin set: the top `each` of both lists, deduplicated.

    Both lists are unioned in full (at most 2 x `each` models) rather than
    truncated to a fixed count. A hard cap discarded whichever model ranked
    lowest on adjusted capability, which is usually the cheap value leader --
    the one model the balanced policy exists to keep. Overlap normally makes
    the union five models or fewer anyway.
    """
    by_id = {}
    for record in capability[:each] + values[:each]: by_id.setdefault(record['id'], record)
    return sorted(by_id.values(), key=lambda r: (-r['adjusted'], r['id']))


def merge_model_order(existing: list[str], selected_ids: list[str], default_id: str) -> list[str]:
    """Prepend managed DeepInfra models without deleting anyone else's order."""
    deduped = list(dict.fromkeys([default_id] + selected_ids))
    return deduped + [mid for mid in existing if mid not in set(deduped)]


def backup_openwebui(configs: dict[str, dict]) -> Path:
    stamp = datetime.datetime.now(datetime.UTC).strftime('%Y%m%dT%H%M%SZ')
    directory = CACHE / 'openwebui-backups'
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    try: directory.chmod(0o700)
    except OSError: pass
    for name, value in configs.items():
        path = directory / f'{stamp}-{name}.json'
        path.write_text(json.dumps(value, indent=2) + '\n')
        path.chmod(0o600)
    return directory


def plan_openwebui(selected: list[dict], default: dict, *, pins: list[dict] | None = None) -> dict:
    """Read OpenWebUI config and compute the change set; no writes."""
    base = (env_value('OPENWEBUI_BASE_URL') or 'https://openwebui.app.usefulbits.io').rstrip('/')
    token = owui_token()
    cfg = owui_call(base, token, '/openai/config')
    urls = cfg.get('OPENAI_API_BASE_URLS') or []
    idx = next((i for i, url in enumerate(urls) if 'deepinfra.com' in url), None)
    if idx is None: return {'skipped': 'no DeepInfra connection'}
    configs = cfg.get('OPENAI_API_CONFIGS') or {}
    ids = [r['id'] for r in sorted(selected, key=lambda r: (-r['adjusted'], r['id']))]
    current = (configs.get(str(idx)) or {}).get('model_ids') or []
    before = owui_call(base, token, '/api/v1/configs/models')
    pin_records = pins if pins is not None else [{'id': mid, 'adjusted': r['adjusted']} for mid, r in zip(ids, sorted(selected, key=lambda r: (-r['adjusted'], r['id'])))]
    pins = [r['id'] for r in pin_records]
    old_order = before.get('MODEL_ORDER_LIST') or []
    model_order = merge_model_order(old_order, ids, default['id'])
    added = sorted(set(ids) - set(current)); removed = sorted(set(current) - set(ids))
    changed = set(current) != set(ids) or before.get('DEFAULT_PINNED_MODELS') != ','.join(pins) or before.get('MODEL_ORDER_LIST') != model_order or before.get('DEFAULT_MODELS') != default['id']
    return {'added': added, 'removed': removed, 'count': len(ids), 'pinned': pins,
            'order_before': len(old_order), 'order_after': len(model_order), 'default': default['id'],
            'changed': changed, 'base': base, 'token': token, 'cfg': cfg, 'configs': configs, 'idx': idx,
            'urls': urls, 'before': before, 'ids': ids, 'model_order': model_order}


def commit_openwebui(plan: dict) -> None:
    if plan.get('skipped') or not plan['changed']: return
    base, token = plan['base'], plan['token']
    cfg, configs = plan['cfg'], plan['configs']
    before = plan['before']
    backup_openwebui({'openai': cfg, 'models': before})
    entry = dict(configs.get(str(plan['idx'])) or {})
    entry['model_ids'] = plan['ids']; configs[str(plan['idx'])] = entry
    owui_call(base, token, '/openai/config/update', {
        'ENABLE_OPENAI_API': cfg.get('ENABLE_OPENAI_API', True),
        'OPENAI_API_BASE_URLS': plan['urls'], 'OPENAI_API_KEYS': cfg.get('OPENAI_API_KEYS') or [], 'OPENAI_API_CONFIGS': configs,
    })
    owui_call(base, token, '/api/v1/configs/models', {
        'DEFAULT_MODELS': plan['default'],
        'DEFAULT_PINNED_MODELS': ','.join(plan['pinned']),
        'MODEL_ORDER_LIST': plan['model_order'],
        'DEFAULT_MODEL_METADATA': before.get('DEFAULT_MODEL_METADATA'),
        'DEFAULT_MODEL_PARAMS': before.get('DEFAULT_MODEL_PARAMS'),
    })


def notify(summary: str, title: str = 'DeepInfra models synced') -> None:
    server, topic, token = env_value('NTFY_SERVER'), env_value('NTFY_TOPIC'), env_value('NTFY_ACCESS_TOKEN')
    if not (server and topic): return
    headers = {'Title': title, 'Tags': 'robot', 'Priority': '3'}
    if token: headers['Authorization'] = 'Bearer ' + token
    req = urllib.request.Request(server.rstrip('/') + '/' + topic, data=summary.encode(), headers=headers, method='POST')
    urllib.request.urlopen(req, timeout=15).close()


def print_rankings(capability: list[dict], values: list[dict]) -> None:
    log('\nCAPABILITY (benchmark mean × fidelity; costs are separate evidence)')
    for i, r in enumerate(capability, 1):
        log(f' {i:2}. {r["adjusted"]:6.2f}  {r["id"]:<47} {r["fidelity_kind"]:<13} ${r["price"]["input"]}/{r["price"]["output"]} per M')
    log('\nVALUE (adjusted capability / AA DeepInfra cost per Index task)')
    for i, r in enumerate(values, 1):
        log(f' {i:2}. {r["value"]:7.2f}  {r["id"]:<47} adj={r["adjusted"]:.2f} cost=${r["cost_task"]:.4f}')


def print_plan(pi_plan: dict | None, owui_plan: dict | None, oh_plan: dict | None) -> None:
    log('\nPENDING CHANGES')
    if pi_plan is None:
        log('  Pi: skipped (not selected)')
    elif change_count(pi_plan) == 0:
        log('  Pi: no changes')
    else:
        s = pi_plan['settings']
        log(f'  Pi models.json: {pi_plan["count"]} entries')
        if pi_plan['models_added']: log(f'    + {len(pi_plan["models_added"])} added:  ' + ', '.join(pi_plan['models_added']))
        if pi_plan['models_removed']: log(f'    - {len(pi_plan["models_removed"])} removed: ' + ', '.join(pi_plan['models_removed']))
        if pi_plan['models_changed']: log(f'    ~ {len(pi_plan["models_changed"])} metadata updated: ' + ', '.join(pi_plan['models_changed']))
        if s['default_from'] is not None: log(f'    default: {s["default_from"]} -> {s["default_to"]}')
        if s['removed_compaction']: log('    compaction refs removed: ' + ', '.join(s['removed_compaction']))
        log(f'    scoped DeepInfra models: {len(s["scoped"])}')
    if owui_plan is None:
        log('  OpenWebUI: skipped (not selected)')
    elif owui_plan.get('skipped'):
        log(f'  OpenWebUI: {owui_plan["skipped"]}')
    elif not owui_plan['changed']:
        log('  OpenWebUI: no changes')
    else:
        log(f'  OpenWebUI: {owui_plan["count"]} model ids')
        if owui_plan['added']: log(f'    + {len(owui_plan["added"])} added:  ' + ', '.join(owui_plan['added']))
        if owui_plan['removed']: log(f'    - {len(owui_plan["removed"])} removed: ' + ', '.join(owui_plan['removed']))
        log('    default: ' + owui_plan['default'])
        log('    pinned:  ' + ', '.join(owui_plan['pinned']))
    if oh_plan is None:
        log('  OpenHands: skipped (not selected)')
    elif not oh_plan.get('changed'):
        log('  OpenHands: no changes')
    else:
        log(f'  OpenHands: {len(oh_plan["profiles_added"])} added, {len(oh_plan["profiles_updated"])} updated')
        if oh_plan['profiles_added']:
            log('    + added:  ' + ', '.join(oh_plan['profiles_added']))
        if oh_plan['profiles_updated']:
            log('    ~ updated: ' + ', '.join(oh_plan['profiles_updated']))
        if oh_plan.get('settings_changed'):
            log('    settings.json active profile synced: ' + str(oh_plan.get('settings_active_profile')))


TARGET_ALIASES = {
    'pi': 'pi',
    'openwebui': 'openwebui', 'webui': 'openwebui', 'open-webui': 'openwebui',
    'openhands': 'openhands', 'open-hands': 'openhands', 'oh': 'openhands',
}


def parse_targets(raw: str) -> list[str]:
    chosen: list[str] = []
    for part in raw.replace(';', ',').split(','):
        value = part.strip().lower()
        if not value: continue
        if value in ('all', '*'):
            return list(TARGETS)
        if value.isdigit():
            idx = int(value)
            if not 1 <= idx <= len(TARGETS): die(f'invalid target number: {value}')
            target = TARGETS[idx - 1]
        elif value in TARGET_ALIASES:
            target = TARGET_ALIASES[value]
        else:
            die(f'unknown target {value!r} (choose from {", ".join(TARGETS)} or "all")')
        if target not in chosen: chosen.append(target)
    if not chosen: die('no targets selected')
    return chosen


def prompt_targets(default: tuple[str, ...] = DEFAULT_TARGETS) -> list[str]:
    log('\nSelect targets to update:')
    for i, target in enumerate(TARGETS, 1):
        log(f'  {i}) {target}')
    default_label = 'all' if tuple(default) == TARGETS else ','.join(default)
    try:
        answer = input(f'Targets (comma-separated names/numbers or "all") [{default_label}]: ').strip()
    except (EOFError, KeyboardInterrupt):
        print()
        die('aborted: no targets selected', 2)
    if not answer:
        return list(default)
    return parse_targets(answer)


def confirm(prompt: str = 'Apply these changes? [y/N] ') -> bool:
    """Interactive Y/N gate. Non-TTY stdin means no consent."""
    if not sys.stdin.isatty():
        return False
    try:
        answer = input(prompt).strip().lower()
    except (EOFError, KeyboardInterrupt):
        print()
        return False
    return answer in ('y', 'yes')


def plan_payload(pi_plan: dict | None, owui_plan: dict | None, oh_plan: dict | None, selected: list[dict], default: dict) -> dict:
    """Serialize an approved change set as literal write payloads.

    No credentials are included: OpenWebUI values are the model config only, and the
    connection API keys are re-read from the live config at apply time. ``write_plan``
    refuses to emit a plan whose embedded config text carries a literal credential.
    """
    return {
        'schema': PLAN_SCHEMA,
        'created_at': datetime.datetime.now(datetime.UTC).isoformat(timespec='seconds'),
        'default': default['id'],
        'selected': [r['id'] for r in sorted(selected, key=lambda r: (-r['adjusted'], r['id']))],
        'pi': None if pi_plan is None else {
            'models_path': str(pi_plan['models_path']),
            'settings_path': str(pi_plan['settings_path']),
            'models_changed_on_disk': pi_plan['models_changed_on_disk'],
            'new_models_text': pi_plan['new_text'],
            'settings_changed': pi_plan['settings']['changed'],
            'new_settings_text': pi_plan['settings_text'],
            'count': pi_plan['count'],
            'models_added': pi_plan['models_added'],
            'models_removed': pi_plan['models_removed'],
            'models_changed': pi_plan['models_changed'],
        },
        'openwebui': None if (owui_plan is None or owui_plan.get('skipped')) else {
            'base': owui_plan['base'],
            'changed': owui_plan['changed'],
            'default': owui_plan['default'],
            'pinned': owui_plan['pinned'],
            'ids': owui_plan['ids'],
            'model_order': owui_plan['model_order'],
            'added': owui_plan['added'],
            'removed': owui_plan['removed'],
            'count': owui_plan['count'],
        },
        'openhands': None if oh_plan is None else {
            'host': oh_plan.get('host'),
            'profiles_dir': oh_plan['profiles_dir'],
            'settings_path': oh_plan['settings_path'],
            'profiles_added': oh_plan['profiles_added'],
            'profiles_updated': oh_plan['profiles_updated'],
            'profiles_unchanged': oh_plan['profiles_unchanged'],
            'writes': oh_plan['writes'],
            'settings_patch': oh_plan['settings_patch'],
            'settings_changed': oh_plan['settings_changed'],
            'settings_active_profile': oh_plan['settings_active_profile'],
            'changed': oh_plan['changed'],
        },
    }


def assert_no_inline_secrets(payload: dict) -> None:
    """Fail closed if a plan would embed a literal credential.

    ``$ENV_VAR`` references are fine; literal-looking key/token values are not.
    Scans the *decoded* strings, since the nested config text carries escaped quotes.
    """
    pattern = re.compile(r'"(?:apiKey|api_key|apiKeyValue|token|accessToken|secret)"\s*:\s*"(?![$<])([^"]{12,})"')

    def walk(value):
        if isinstance(value, str):
            yield value
        elif isinstance(value, dict):
            for item in value.values(): yield from walk(item)
        elif isinstance(value, list):
            for item in value: yield from walk(item)

    for text in walk(payload):
        if pattern.search(text):
            die('refusing to write plan: a literal credential value appears in the pending config'
                ' (use an environment-variable reference instead)')


def write_plan(path: Path, payload: dict) -> None:
    assert_no_inline_secrets(payload)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + '\n')
    try: path.chmod(0o600)
    except OSError: pass


def load_plan(path: Path) -> dict:
    if not path.exists(): die(f'plan file not found: {path}')
    try: payload = json.loads(path.read_text())
    except json.JSONDecodeError as exc: die(f'plan file is not valid JSON ({exc}): {path}')
    if payload.get('schema') != PLAN_SCHEMA:
        die(f'unsupported plan schema {payload.get("schema")!r} (expected {PLAN_SCHEMA!r})')
    for key in ('default', 'selected', 'pi', 'openwebui'):
        if key not in payload: die(f'plan file missing required key: {key}')
    return payload


def apply_plan(payload: dict, *, no_ntfy: bool = False) -> None:
    """Execute a previously approved plan verbatim. Re-rankings are never consulted."""
    pi_part, owui_part = payload['pi'], payload['openwebui']
    oh_part = payload.get('openhands')
    applied = []
    if pi_part:
        models_path = Path(pi_part['models_path'])
        settings_path = Path(pi_part['settings_path'])
        if pi_part['models_changed_on_disk']:
            backup(models_path)
            validate_jsonc(pi_part['new_models_text'])
            models_path.write_text(pi_part['new_models_text'])
            applied.append('pi models.json')
        if pi_part['settings_changed']:
            json.loads(pi_part['new_settings_text'])
            backup(settings_path)
            settings_path.write_text(pi_part['new_settings_text'])
            applied.append('pi settings.json')
        log(f'  Pi: {", ".join(a for a in applied if a.startswith("pi")) if applied else "no changes"}')
    owui_state = 'skipped'
    if owui_part and owui_part.get('changed'):
        try:
            base = owui_part['base']
            token = owui_token()
            cfg = owui_call(base, token, '/openai/config')
            configs = dict(cfg.get('OPENAI_API_CONFIGS') or {})
            urls = cfg.get('OPENAI_API_BASE_URLS') or []
            idx = next((i for i, url in enumerate(urls) if 'deepinfra.com' in url), None)
            if idx is None: raise RuntimeError('no DeepInfra connection on the live OpenWebUI config')
            before = owui_call(base, token, '/api/v1/configs/models')
            backup_openwebui({'openai': cfg, 'models': before})
            entry = dict(configs.get(str(idx)) or {})
            entry['model_ids'] = owui_part['ids']
            configs[str(idx)] = entry
            owui_call(base, token, '/openai/config/update', {
                'ENABLE_OPENAI_API': cfg.get('ENABLE_OPENAI_API', True),
                'OPENAI_API_BASE_URLS': urls, 'OPENAI_API_KEYS': cfg.get('OPENAI_API_KEYS') or [],
                'OPENAI_API_CONFIGS': configs,
            })
            owui_call(base, token, '/api/v1/configs/models', {
                'DEFAULT_MODELS': owui_part['default'],
                'DEFAULT_PINNED_MODELS': ','.join(owui_part['pinned']),
                'MODEL_ORDER_LIST': owui_part['model_order'],
                'DEFAULT_MODEL_METADATA': before.get('DEFAULT_MODEL_METADATA'),
                'DEFAULT_MODEL_PARAMS': before.get('DEFAULT_MODEL_PARAMS'),
            })
            owui_state = 'applied'
            log(f'  OpenWebUI: applied ({owui_part["count"]} model ids)')
        except Exception as exc:
            owui_state = 'failed'
            warn(f'OpenWebUI apply failed: {exc}')
    oh_state = 'skipped'
    if oh_part and oh_part.get('changed'):
        try:
            commit_openhands(oh_part)
            oh_state = 'applied'
            log(f'  OpenHands: applied ({len(oh_part.get("writes") or [])} profile writes)')
        except Exception as exc:
            oh_state = 'failed'
            warn(f'OpenHands apply failed: {exc}')
    log('\nApplied.')
    if not no_ntfy:
        summary = (f'{len(payload["selected"])} models selected from public benchmarks'
                   f'; default {payload["default"]}; OpenWebUI {owui_state}; OpenHands {oh_state}')
        if owui_state == 'failed': summary += '; see log for the OpenWebUI error'
        if oh_state == 'failed': summary += '; see log for the OpenHands error'
        try: notify(summary)
        except Exception as exc: warn(f'NTFY failed: {exc}')
    log('Sync complete')


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--dry-run', action='store_true', help='plan and print the table, never prompt or write')
    ap.add_argument('--plan', type=Path, metavar='PATH', help='write the planned change set to PATH and exit (no writes, no prompt)')
    ap.add_argument('--apply', type=Path, metavar='PATH', dest='apply_plan_path', help='apply a previously approved --plan file verbatim; never re-ranks')
    ap.add_argument('--yes', '-y', action='store_true', help='skip the interactive Y/N confirmation (scripted re-runs only)')
    ap.add_argument('--offline', action='store_true', help='use cached public source data only')
    ap.add_argument('--refresh', action='store_true', help='bypass cached source files')
    ap.add_argument('--skip-pi', action='store_true', help='partial run: do not touch Pi')
    ap.add_argument('--skip-openwebui', action='store_true', help='partial run: do not touch OpenWebUI')
    ap.add_argument('--skip-openhands', action='store_true', help='partial run: do not touch OpenHands')
    ap.add_argument('--targets', metavar='LIST', help='comma-separated targets: pi,openwebui,openhands (or all)')
    ap.add_argument('--no-ntfy', action='store_true', help='partial run: do not send a notification')
    ap.add_argument('--top-n', type=int)
    ap.add_argument('--pi-models', type=Path, default=Path.home() / '.pi/agent/models.json')
    ap.add_argument('--pi-settings', type=Path, default=Path.home() / '.pi/agent/settings.json')
    ap.add_argument('--openhands-host', default=OPENHANDS_HOST, help='ssh host for OpenHands (default: openhands)')
    args = ap.parse_args()
    if args.apply_plan_path and args.dry_run: die('--apply cannot be combined with --dry-run')
    if args.plan and args.dry_run: die('--plan cannot be combined with --dry-run (--plan never writes config already)')
    if args.apply_plan_path:
        payload = load_plan(args.apply_plan_path)
        log(f'Applying plan {args.apply_plan_path} (created {payload["created_at"]})')
        log(f'  default: {payload["default"]}')
        apply_plan(payload, no_ntfy=args.no_ntfy)
        return
    skip_flags = {'pi': args.skip_pi, 'openwebui': args.skip_openwebui, 'openhands': args.skip_openhands}
    if args.targets is not None:
        targets = parse_targets(args.targets)
    elif any(skip_flags.values()):
        targets = [t for t in TARGETS if not skip_flags[t]]
    elif sys.stdin.isatty():
        targets = prompt_targets()
    else:
        targets = list(DEFAULT_TARGETS)
    targets = [t for t in targets if not skip_flags.get(t)]
    if not targets: die('no targets selected')

    policy = json.loads((SKILL / 'policy.json').read_text())
    top_n = args.top_n or int(policy['top_n'])
    ranked, challengers, meta = candidates(policy, args.offline, args.refresh)
    capability, values, selected = select(ranked, top_n, float(policy['min_raw_capability_for_value']))
    selected_ids = {r['id'] for r in selected}
    manual = [r for r in meta.get('manual_keep', []) if r['id'] not in selected_ids]
    selected.extend(manual)
    print_rankings(capability, values)
    if manual:
        log('\nMANUAL KEEP (unranked; retained by policy):')
        for r in manual: log(f'   {r["id"]} — {r["fidelity_kind"]}, ${r["price"]["input"]}/{r["price"]["output"]} per M')
    log('\nNEW/UNCOVERED CHALLENGERS (no comparable external pair; not zero-scored):')
    for c in sorted(challengers, key=lambda x: x['created'], reverse=True)[:10]: log(f'   {c["id"]} ({c["created"][:10]})')
    log(f'\nSelected union: {len(selected)} models')
    default = default_record(values)
    if policy['default_model'] != 'best-capability-in-value':
        default = next((r for r in selected if r['id'] == policy['default_model']), default)

    # Plan every target first so the operator approves one complete table.
    pi_plan = None
    if 'pi' in targets:
        pi_plan = plan_pi(selected, default, args.pi_models, args.pi_settings, policy)
    owui_plan = None
    if 'openwebui' in targets:
        try:
            owui_plan = plan_openwebui(selected, default, pins=balanced_pins(capability, values))
        except Exception as exc:
            warn(f'OpenWebUI planning failed: {exc}')
    oh_plan = None
    if 'openhands' in targets:
        try:
            oh_plan = plan_openhands(selected, args.openhands_host, policy)
        except Exception as exc:
            warn(f'OpenHands planning failed: {exc}')
    print_plan(pi_plan, owui_plan, oh_plan)

    pending = ((pi_plan is not None and change_count(pi_plan) > 0)
               or (owui_plan is not None and owui_plan.get('changed'))
               or (oh_plan is not None and oh_plan.get('changed')))
    if args.dry_run:
        log('\nDRY RUN: no configuration changed')
        return
    if args.plan:
        if not pending:
            log('\nNothing to apply: configuration already matches the ranking')
            return
        write_plan(args.plan, plan_payload(pi_plan, owui_plan, oh_plan, selected, default))
        log(f'\nPlan written to {args.plan} (no changes applied)')
        log(f'Review it, then apply with: {Path(sys.argv[0]).name} --apply {args.plan}')
        return
    if not pending:
        log('\nNothing to apply: configuration already matches the ranking')
        return
    if not args.yes and not confirm():
        if not sys.stdin.isatty():
            log('\nAborted: no changes applied (stdin is not a TTY, so consent could not be asked)')
            log(f'Use --plan {CACHE / "plan.json"} to write the change set for review, then --apply it.')
            sys.exit(2)
        log('\nAborted: no changes applied')
        return

    if pi_plan is not None: commit_pi(pi_plan, selected, default)
    owui_state = 'skipped'
    if owui_plan is not None:
        try:
            commit_openwebui(owui_plan)
            owui_state = 'applied' if owui_plan.get('changed') else 'no changes'
        except Exception as exc:
            owui_state = 'failed'
            warn(f'OpenWebUI apply failed: {exc}')
    oh_state = 'skipped'
    if oh_plan is not None:
        try:
            commit_openhands(oh_plan)
            oh_state = 'applied' if oh_plan.get('changed') else 'no changes'
        except Exception as exc:
            oh_state = 'failed'
            warn(f'OpenHands apply failed: {exc}')
    log('\nApplied.')
    if not args.no_ntfy:
        summary = (f'{len(selected)} models selected from public benchmarks; default {default["id"]}'
                   f'; OpenWebUI {owui_state}; OpenHands {oh_state}')
        if owui_state == 'failed': summary += '; see log for the OpenWebUI error'
        if oh_state == 'failed': summary += '; see log for the OpenHands error'
        try: notify(summary)
        except Exception as exc: warn(f'NTFY failed: {exc}')
    log('Sync complete')


if __name__ == '__main__': main()
