---
name: orcaslicer-config
description: Read and evaluate OrcaSlicer printer/filament/process profile settings on this Mac, fully resolved through the profile inheritance chain, via the app's own CLI. Use when the user asks to inspect, evaluate, or compare slicer profiles/settings (e.g. "evaluate my TPU settings in OrcaSlicer").
---

# OrcaSlicer config profiles

Run scripts relative to this skill directory (`~/.agents/skills/orcaslicer-config/scripts/`).

## How profiles are stored

- User profiles (overrides only): `~/Library/Application Support/OrcaSlicer/user/default/{filament,machine,process}/*.json`. They carry `inherits` chains into *system* presets like `Overture TPU @System` → `Overture TPU @base` → `fdm_filament_tpu` → `fdm_filament_common`, so the raw file is NOT the effective config.
- System presets are packed in binary `.opc` containers (custom "ZCRO" format) in `~/Library/Application Support/OrcaSlicer/system/` and in the app bundle. Do NOT parse these by hand.

## Resolving settings (the right way)

Use OrcaSlicer's own CLI, which flattens the whole inheritance chain. It needs a model file to run, so pass the tiny `cube.stl` bundled with this skill:

```bash
python3 scripts/orca_profile.py \
  --machine "Neptune 4 Max (OpenNep4tune)" \
  --filament "Overture TPU - Calibrated (Neptune)" \
  --process "0.20mm Standard @Elegoo N4Max 0.4 nozzle" \
  --keys nozzle_temperature,filament_max_volumetric_speed,pressure_advance
```

- `--keys` — comma-separated keys to print; `<unresolved>` means the key doesn't exist.
- `--dump-full` — entire resolved JSON (786 keys).
- `--list` — enumerate user + system profiles.
- `--filament/--machine/--process` accept a profile name (without `.json`) or an absolute path; separate args are optional.

Under the hood it runs `OrcaSlicer cube.stl --datadir <datadir> --load-filaments ... --load-settings ... --export-settings -`. Requires no GUI and no network.

## Reading the raw override files

For the delta the user actually authored, read the user JSONs directly (`read` tool) — they are small and human-authored. Compare with the resolved dump to see what came from where.

## Evaluation guidance

When asked to evaluate filament settings, sanity-check against vendor spec (e.g. Overture TPU: nozzle 210–230 °C, bed 30–50 °C, speed <250 mm/s) and think about:

- `filament_max_volumetric_speed` — should be low (1–3 mm³/s) for TPU; high caps cause jams.
- `pressure_advance` — small values for flexible filament; flag if disabled.
- `filament_retraction_length` — direct drive: ≤1 mm typical for TPU; >2 mm is aggressive.
- `filament_z_hop` — ideally 0 for TPU.
- Speeds that imply >5 mm³/s with TPU.

Report findings as a table (setting / value / where it came from / verdict) and note when two profiles for different printers diverge in calibration completeness.
