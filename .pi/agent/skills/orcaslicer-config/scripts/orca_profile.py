#!/usr/bin/env python3
"""Read OrcaSlicer profile settings, fully resolved, via the app's own CLI.

Wraps:
  OrcaSlicer <model.stl> --datadir <datadir> \
    --load-filaments <filament.json> --load-settings <machine.json;process.json> \
    --export-settings -     # stdout

The CLI flattens the whole inheritance chain (user -> @System -> @base ->
fdm template), so what you get is exactly what the slicer would use. No
.opc decoding, no fetching upstream sources.

Profile JSONs are looked up by name in <datadir>/user/default/{filament,machine,process},
or given as paths.

Examples:
  orca_profile.py --machine "Neptune 4 Max (OpenNep4tune)" --filament "Overture TPU - Calibrated (Neptune)" --keys nozzle_temperature,pressure_advance
  orca_profile.py --dump-full machine "Neptune 4 Max (OpenNep4tune)"
  orca_profile.py --list
"""
import argparse
import json
import os
import subprocess
import sys

APP = "/Applications/OrcaSlicer.app/Contents/MacOS/OrcaSlicer"
DEFAULT_DATADIR = os.path.expanduser("~/Library/Application Support/OrcaSlicer")
CUBE_STL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "cube.stl")
KIND_DIRS = {"filament": "filament", "machine": "machine", "process": "process"}


def resolve_profile_path(datadir, kind, name):
    """Name (sans .json) or explicit path -> absolute path."""
    if os.path.isfile(name):
        return name
    path = os.path.join(datadir, "user", "default", KIND_DIRS[kind], name + ".json")
    if not os.path.isfile(path):
        sys.exit(f"profile not found: {name} (looked for {path})")
    return path


def list_profiles(datadir):
    base = os.path.join(datadir, "user", "default")
    for kind, sub in KIND_DIRS.items():
        print(f"== {kind} ==")
        d = os.path.join(base, sub)
        for f in sorted(os.listdir(d)):
            if f.endswith(".json"):
                print(f"  {f[:-5]}")
    # system profiles are cached .opc; available through the CLI resolution
    sysdir = os.path.join(datadir, "system")
    if os.path.isdir(sysdir):
        print("== system (.opc, read via CLI only) ==")
        for f in sorted(os.listdir(sysdir)):
            if f.endswith(".opc"):
                print(f"  {f}")


def resolved(datadir, filament=None, machine=None, process=None, model=CUBE_STL):
    """Run the CLI and return the fully-resolved settings dict."""
    loads = []
    if filament:
        loads += ["--load-filaments", resolve_profile_path(datadir, "filament", filament)]
    pairs = [("machine", machine), ("process", process)]
    ms = [str(resolve_profile_path(datadir, k, n)) for k, n in pairs if n]
    if ms:
        loads += ["--load-settings", ";".join(ms)]
    cmd = [APP, model, "--datadir", datadir] + loads + ["--export-settings", "-"]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        sys.exit(f"OrcaSlicer CLI failed ({r.returncode}):\n{r.stderr}")
    # settings JSON is the stdout block; stderr/warnings go elsewhere
    start = r.stdout.find("{")
    if start < 0:
        sys.exit(f"no settings JSON on stdout:\n{r.stdout[:400]}\n{r.stderr[:400]}")
    return json.loads(r.stdout[start:r.stdout.rfind("}") + 1])


def iter_paths(d, prefix=""):
    for k, v in d.items():
        key = f"{prefix}.{k}" if prefix else k
        if isinstance(v, dict):
            yield from iter_paths(v, key)
        else:
            yield key, v


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--datadir", default=DEFAULT_DATADIR)
    ap.add_argument("--filament", help="filament profile name or path")
    ap.add_argument("--machine", help="machine/printer profile name or path")
    ap.add_argument("--process", help="process profile name or path")
    ap.add_argument("--keys", help="comma-separated keys or dotted paths to print")
    ap.add_argument("--dump-full", action="store_true", help="print entire resolved JSON")
    ap.add_argument("--list", action="store_true", help="list available profiles")
    ap.add_argument("--model", default=CUBE_STL, help="model file to satisfy the CLI")
    args = ap.parse_args()

    if args.list:
        list_profiles(args.datadir)
        return

    d = resolved(args.datadir, args.filament, args.machine, args.process, args.model)

    if args.dump_full:
        print(json.dumps(d, indent=2))
        return
    if not args.keys:
        wanted = ["filament_settings_id", "printer_settings_id", "print_settings_id",
                  "filament_type", "nozzle_temperature", "nozzle_temperature_initial_layer",
                  "filament_max_volumetric_speed", "filament_flow_ratio",
                  "pressure_advance", "filament_retraction_length"]
    else:
        wanted = [k.strip() for k in args.keys.split(",") if k.strip()]
    lookup = dict(iter_paths(d))
    for key in wanted:
        val = lookup.get(key, d.get(key, "<unresolved>"))
        print(f"{key} = {json.dumps(val)}")


if __name__ == "__main__":
    main()
