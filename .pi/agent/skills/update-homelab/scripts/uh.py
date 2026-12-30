#!/usr/bin/env python3
"""update-homelab: enumerate homelab services, detect updates, apply, verify.

Subcommands:
  probe   --hosts h1,h2        discover how each host's services are managed
  check   [--only id,id]       detect updates + fetch release notes -> plan JSON
  apply   --plan PATH [--only id,id] [--skip id,id]   run updates, verify health
  verify  --only id,id         health-check only (for post-remediation re-checks)

Stdlib only. Registry: ../services.json
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import json
import os
import re
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parent.parent
REGISTRY = SKILL_DIR / "services.json"
CACHE_DIR = Path.home() / ".cache" / "update-homelab"
GH_CACHE = CACHE_DIR / "gh-cache.json"
GH_CACHE_TTL = 6 * 3600

UA = "update-homelab/1.0 (+pi skill)"
ACCEPT = (
    "application/vnd.oci.image.index.v1+json,"
    "application/vnd.docker.distribution.manifest.list.v2+json,"
    "application/vnd.docker.distribution.manifest.v2+json,"
    "application/vnd.oci.image.manifest.v1+json"
)

# ---------------------------------------------------------------- utilities


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def stamp() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def load_registry() -> dict:
    return json.loads(REGISTRY.read_text())


def http_json(url: str, headers: dict | None = None, timeout: int = 20):
    req = urllib.request.Request(url, headers={"User-Agent": UA, **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


def http_status(url: str, timeout: int = 15) -> int | None:
    """Return HTTP status (any), or None on connection/TLS failure."""
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code
    except Exception:
        return None


def ssh(host: str, script: str, timeout: int = 45, stdin_devnull: bool = False):
    """Run a bash script on host over ssh. Returns (rc, stdout, stderr)."""
    cmd = ssh_argv(host) + ["bash -s"]
    try:
        p = subprocess.run(
            cmd,
            input=script,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        return p.returncode, p.stdout, p.stderr
    except subprocess.TimeoutExpired:
        return 124, "", f"ssh {host} timed out after {timeout}s"
    except FileNotFoundError:
        return 127, "", "ssh not found"


def ssh_argv(host: str) -> list[str]:
    """ssh argv with connection multiplexing.

    One 1Password approval per host instead of one per ssh call: the first
    connection opens a master, later calls (update, health polls) reuse it.
    """
    mux = CACHE_DIR / "ssh-mux"
    mux.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(mux, 0o700)
    except OSError:
        pass
    return [
        "ssh",
        "-o", "BatchMode=yes",
        "-o", "ConnectTimeout=8",
        "-o", "StrictHostKeyChecking=accept-new",
        "-o", "ControlMaster=auto",
        "-o", f"ControlPath={mux}/%C",
        "-o", "ControlPersist=900",
        host,
    ]


PROBE_SCRIPT = r"""
set -u
echo "hostname=$(hostname)"
if [ -r /etc/os-release ]; then . /etc/os-release; echo "os=${PRETTY_NAME:-unknown}"; fi
if [ -f /usr/bin/update ]; then
  echo "cs_slug=$(sed -n 's/^export SCRIPT_SLUG="\([^"]*\)".*/\1/p' /usr/bin/update | head -1)"
fi
for f in /root/update.sh /opt/*/update.sh /root/*update*.sh; do
  [ -f "$f" ] && echo "update_script=$f"
done
if command -v docker >/dev/null 2>&1; then
  docker ps --format '{{.Names}}|{{.Image}}|{{.Status}}' 2>/dev/null | sed 's/^/container=/'
  docker ps --format '{{.Image}}' 2>/dev/null | sort -u | while read -r img; do
    d=$(docker image inspect --format '{{range .RepoDigests}}{{.}} {{end}}' "$img" 2>/dev/null)
    echo "digest=${img}|${d}"
  done
  for f in /root/docker-compose.yml /root/docker-compose.yaml /root/compose.yml /root/compose.yaml \
           /root/*/docker-compose.yml /root/*/docker-compose.yaml /root/*/compose.yml /root/*/compose.yaml \
           /root/*/*/docker-compose.yml /root/*/*/compose.yml \
           /opt/*/compose.yaml /opt/*/compose.yml /opt/*/docker-compose.yml /opt/*/docker-compose.yaml; do
    [ -f "$f" ] && echo "compose=$f"
  done
fi
systemctl list-units --type=service --state=running --no-legend 2>/dev/null | awk '{print $1}' \
  | grep -vE '^(ssh|systemd|dbus|cron|rsyslog|getty|container-|networking|ifup|qemu|chrony|unattended|user@|serial|console|postfix|avahi|rpc|nfs|smartd|zfs|open-iscsi|multipathd|polkit|udisks|ModemManager|irqbalance|dropbear|dnsmasq|kmod|rsync|sysfsutils)' \
  | sed 's/^/unit=/'
# --- version candidates (for services that run natively, no container image) ---
for d in /root/.local/share/uv/tools/*/lib/python*/site-packages/*.dist-info/METADATA; do
  [ -f "$d" ] || continue
  v=$(sed -n 's/^Version: *//p' "$d" | head -1)
  [ -n "$v" ] && echo "pyver=${d}|${v}"
done
for p in /opt/*/package.json /root/*/package.json /opt/*/*/package.json; do
  [ -f "$p" ] || continue
  v=$(sed -n 's/.*"version": *"\([^"]*\)".*/\1/p' "$p" | head -1)
  [ -n "$v" ] && echo "nodever=${p}|${v}"
done
n=0
for c in $(command -v ntfy caddy forgejo forgejo-runner garage 2>/dev/null) /usr/local/bin/* /opt/*/*; do
  [ "$n" -lt 25 ] || break
  [ -x "$c" ] && [ -f "$c" ] || continue
  case "$c" in *update*|*dpkg*|*python*|*/node_modules/*) continue;; esac
  n=$((n+1))
  v=$(timeout 2 "$c" --version 2>/dev/null | head -1 | grep -oE '[0-9]+\.[0-9]+[0-9A-Za-z.+~-]*' | head -1)
  [ -n "$v" ] && echo "binver=${c}|${v}"
done
"""


def probe_host(host: str, timeout: int = 45) -> dict:
    """Probe a host over ssh and return its service-management facts."""
    rc, out, err = ssh(host, PROBE_SCRIPT, timeout=timeout)
    info: dict = {
        "host": host,
        "reachable": rc == 0,
        "error": None if rc == 0 else (err.strip() or f"ssh exit {rc}"),
        "hostname": None,
        "os": None,
        "cs_slug": None,
        "update_scripts": [],
        "compose": [],
        "containers": [],
        "digests": {},
        "units": [],
        "versions": {},
    }
    if rc != 0 and not out.strip():
        return info
    for line in out.splitlines():
        key, _, val = line.partition("=")
        if key == "hostname":
            info["hostname"] = val
        elif key == "os":
            info["os"] = val
        elif key == "cs_slug":
            info["cs_slug"] = val or None
        elif key == "update_script":
            info["update_scripts"].append(val)
        elif key == "compose":
            info["compose"].append(val)
        elif key == "container":
            parts = val.split("|")
            if len(parts) >= 3:
                info["containers"].append(
                    {"name": parts[0], "image": parts[1], "status": "|".join(parts[2:])}
                )
        elif key == "digest":
            img, _, digs = val.partition("|")
            info["digests"][img] = digs.strip()
        elif key == "unit":
            info["units"].append(val)
        elif key in ("pyver", "nodever", "binver"):
            name, _, ver = val.partition("|")
            info["versions"][f"{key}:{name}"] = ver
    return info


# ------------------------------------------------------------ image digests


def parse_image_ref(ref: str):
    """Split an image ref into (registry, repo, tag)."""
    if "@" in ref:
        ref = ref.split("@", 1)[0]
    tag = "latest"
    last = ref.rsplit("/", 1)[-1]
    if ":" in last:
        ref, tag = ref.rsplit(":", 1)
    parts = ref.split("/")
    if len(parts) == 1:
        reg, repo = "docker.io", "library/" + parts[0]
    elif "." in parts[0] or ":" in parts[0]:
        reg, repo = parts[0], "/".join(parts[1:])
    else:
        reg, repo = "docker.io", ref
    return reg, repo, tag


def _registry_auth(reg: str, repo: str) -> str | None:
    if reg in ("docker.io", "index.docker.io"):
        url = (
            "https://auth.docker.io/token?service=registry.docker.io"
            f"&scope=repository:{repo}:pull"
        )
    elif reg == "ghcr.io":
        url = f"https://ghcr.io/token?scope=repository:{repo}:pull"
    elif reg == "quay.io":
        url = f"https://quay.io/v2/auth?service=quay.io&scope=repository:{repo}:pull"
    elif reg == "registry.gitlab.com":
        url = f"https://gitlab.com/jwt/auth?service=container_registry&scope=repository:{repo}:pull"
    else:
        return None
    try:
        data = http_json(url, timeout=20)
        return data.get("token") or data.get("access_token")
    except Exception:
        return None


def remote_digest(ref: str) -> str | None:
    """Digest of the manifest a registry currently serves for ref's tag."""
    reg, repo, tag = parse_image_ref(ref)
    endpoint = "registry-1.docker.io" if reg == "docker.io" else reg
    token = _registry_auth(reg, repo)
    headers = {"User-Agent": UA, "Accept": ACCEPT}
    if token:
        headers["Authorization"] = "Bearer " + token
    url = f"https://{endpoint}/v2/{repo}/manifests/{tag}"
    try:
        req = urllib.request.Request(url, headers=headers, method="HEAD")
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.headers.get("Docker-Content-Digest")
    except urllib.error.HTTPError as e:
        if e.code == 401 and not token:
            return None
        return None
    except Exception:
        return None


def local_repo_digest(digest_field: str, ref: str) -> str | None:
    """Extract the sha256 digest for ref from `docker image inspect` RepoDigests."""
    for part in digest_field.split():
        if "@" in part:
            name, _, d = part.partition("@")
            if name == ref or name.split(":")[0] == ref.split(":")[0]:
                return d
    return None


# --------------------------------------------------------------- releases


def gh_releases(repo: str, limit: int = 30) -> list[dict]:
    """Fetch releases from GitHub (cached). Returns [] on failure."""
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cache = {}
    if GH_CACHE.exists():
        try:
            cache = json.loads(GH_CACHE.read_text())
        except Exception:
            cache = {}
    entry = cache.get(repo)
    if entry and time.time() - entry.get("ts", 0) < GH_CACHE_TTL:
        return entry.get("releases", [])[:limit]

    releases = []
    url = f"https://api.github.com/repos/{repo}/releases?per_page={limit}"
    try:
        # gh CLI first (authenticated, higher rate limit)
        p = subprocess.run(
            ["gh", "api", f"repos/{repo}/releases?per_page={limit}"],
            capture_output=True, text=True, timeout=30,
        )
        if p.returncode == 0 and p.stdout.strip():
            releases = json.loads(p.stdout)
        else:
            releases = http_json(url, headers={"Accept": "application/vnd.github+json"})
    except Exception:
        try:
            releases = http_json(url, headers={"Accept": "application/vnd.github+json"})
        except Exception:
            return entry.get("releases", []) if entry else []

    slim = [
        {
            "tag": r.get("tag_name") or r.get("name") or "",
            "name": r.get("name") or r.get("tag_name") or "",
            "date": (r.get("published_at") or "")[:10],
            "prerelease": bool(r.get("prerelease")),
            "body": r.get("body") or "",
            "url": r.get("html_url") or "",
        }
        for r in releases
    ]
    cache[repo] = {"ts": time.time(), "releases": slim}
    try:
        GH_CACHE.write_text(json.dumps(cache))
    except Exception:
        pass
    return slim[:limit]


def gitea_releases(api: str, limit: int = 30) -> list[dict]:
    try:
        data = http_json(f"{api}?limit={limit}")
    except Exception:
        return []
    return [
        {
            "tag": r.get("tag_name") or r.get("name") or "",
            "name": r.get("name") or r.get("tag_name") or "",
            "date": (r.get("published_at") or r.get("created_at") or "")[:10],
            "prerelease": bool(r.get("prerelease")),
            "body": r.get("body") or "",
            "url": r.get("html_url") or "",
        }
        for r in data
    ]


def vtuple(v: str):
    return tuple(int(x) for x in re.findall(r"\d+", v or "")[:4])


def vgt(a: str, b: str) -> bool:
    return vtuple(a) > vtuple(b)


FLAG_PATTERNS = {
    "breaking": re.compile(
        r"\b(breaking|incompatible|dropped? support|removed (?:in|as of)|no longer supported)\b", re.I
    ),
    "security": re.compile(r"\b(CVE-\d{4}-\d+|security (?:fix|advisory|issue|update)|vulnerab\w*|XSS|RCE)\b", re.I),
    "migration": re.compile(
        r"\b(migrat\w+|action required|manual (?:step|intervention)|upgrade guide|"
        r"requires? (?:a )?(?:database|db) (?:migration|upgrade)|re-?index|breaking change)\b",
        re.I,
    ),
}


def classify(body: str) -> dict:
    """Pull out the lines that matter from a release body."""
    out = {"breaking": [], "security": [], "migration": []}
    for raw in (body or "").splitlines():
        line = raw.strip()
        if not line or line.startswith("<!--"):
            continue
        line = re.sub(r"^[-*+]\s+", "", line)
        line = re.sub(r"^#+\s*", "", line)
        for key, pat in FLAG_PATTERNS.items():
            if pat.search(line) and len(out[key]) < 3:
                out[key].append(line[:220])
    return out


def releases_between(releases: list[dict], current: str | None, max_notes: int = 4) -> list[dict]:
    """Releases newer than `current` (or the newest few if unknown)."""
    sel = []
    cur = (current or "").lstrip("v")
    for r in releases:
        tag = r["tag"]
        if r.get("prerelease"):
            continue
        if cur and not vgt(tag, cur):
            continue
        sel.append(r)
        if len(sel) >= max_notes:
            break
    return sel


def release_summary(rel: dict) -> dict:
    flags = classify(rel.get("body", ""))
    return {
        "tag": rel["tag"],
        "date": rel.get("date"),
        "breaking": flags["breaking"],
        "security": flags["security"],
        "migration": flags["migration"],
        "excerpt": (rel.get("body") or "").strip()[:1800],
    }


# ------------------------------------------------------------- check logic


CS_CACHE = CACHE_DIR / "cs-scripts"


def cs_update_kind(slug: str) -> str:
    """Does community-script ct/<slug>.sh actually update the app?

    Many ct scripts (docker, forgejo, ntfy, ...) only call `run_os_update` in
    update_script — they refresh OS packages / the Docker engine and never
    touch the application. Returns "app", "os-only" or "unknown".
    """
    if not slug:
        return "unknown"
    CS_CACHE.mkdir(parents=True, exist_ok=True)
    path = CS_CACHE / f"{slug}.sh"
    if not path.exists():
        url = f"https://raw.githubusercontent.com/community-scripts/ProxmoxVE/main/ct/{slug}.sh"
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=20) as r:
                path.write_text(r.read().decode())
        except Exception:
            return "unknown"
    try:
        text = path.read_text()
    except Exception:
        return "unknown"
    m = re.search(r"function update_script\(\)\s*\{(.*?)\n\}", text, re.S)
    if not m:
        return "unknown"
    body = m.group(1)
    substantive = [
        ln.strip()
        for ln in body.splitlines()
        if ln.strip()
        and not re.match(
            r"^(header_info|check_container_|msg_|color|exit|fi|done|esac|if\b|then\b|else\b|#)",
            ln.strip(),
        )
        and "run_os_update" not in ln
    ]
    return "app" if substantive else "os-only"


def detect_update_cmd(entry: dict, probe: dict) -> tuple[str | None, str, str]:
    """Return (update_cmd, kind, slug) for a service based on its host probe.

    A community-script whose update_script only runs run_os_update (slug
    "docker", "forgejo", "ntfy", ...) refreshes OS packages / the Docker
    engine and never the application — those must go through an app script or
    compose pull.
    """
    if entry.get("update_cmd"):
        return entry["update_cmd"], "custom", ""

    slug = probe.get("cs_slug") or ""
    if slug and cs_update_kind(slug) != "os-only":
        return "update", "community-script", slug

    # an explicit app update script (e.g. /root/update.sh) wins over bare compose pull
    scripts = probe.get("update_scripts", [])
    if scripts:
        scripts = sorted(scripts, key=lambda s: 0 if s == "/root/update.sh" else 1)
        s = scripts[0]
        return f"cd {os.path.dirname(s)} && bash {s}", "script", ""

    # compose project for this service: prefer one whose path mentions the id
    composes = list(probe.get("compose", []))
    sid = entry["id"].lower()
    composes.sort(key=lambda p: 0 if sid in p.lower() else 1)
    compose = entry.get("compose") or (composes[0] if composes else None)
    if compose:
        return (
            f"docker compose -f {compose} pull && docker compose -f {compose} up -d --remove-orphans",
            "compose",
            "",
        )

    return None, "unknown", ""


def pick_version(entry: dict, probe: dict) -> tuple[str | None, str | None]:
    """Pick a plausible installed version from what the host probe found."""
    cands = probe.get("versions") or {}
    if not cands:
        return None, None
    tokens = [
        re.sub(r"[^a-z0-9]", "", t)
        for t in re.split(r"[\s_\-.]+", (entry["id"] + " " + entry.get("name", "")).lower())
    ]
    tokens = [t for t in tokens if len(t) > 2]

    def score(k: str) -> int:
        norm = re.sub(r"[^a-z0-9]", "", k.lower())
        s = sum(10 for t in tokens if t in norm)
        if k.startswith("binver:"):
            s += 3
        elif k.startswith("nodever:"):
            s += 2
        return s

    best = max(cands, key=score)
    if score(best) == 0 and len(cands) > 1:
        return None, None
    return cands[best], best


def version_of(entry: dict, probe: dict) -> str | None:
    vp = entry.get("version_probe")
    if not vp:
        return None
    if vp.get("type") == "http":
        try:
            data = http_json(vp["url"], timeout=15)
            cur = data
            for key in vp.get("json_path", "").split("."):
                if not key:
                    continue
                cur = cur[key]
            return str(cur)
        except Exception:
            return None
    if vp.get("type") == "ssh":
        rc, out, _ = ssh(entry["host"], vp["cmd"], timeout=20)
        return out.strip().splitlines()[-1] if rc == 0 and out.strip() else None
    return None


def check_service(entry: dict, timeout: int = 45) -> dict:
    sid = entry["id"]
    result = {
        "id": sid,
        "name": entry.get("name", sid),
        "host": entry.get("host"),
        "kind": "unknown",
        "slug": "",
        "current_version": None,
        "version_source": None,
        "latest_version": None,
        "update_available": False,
        "unknown_state": False,
        "update_cmd": None,
        "update_scripts": [],
        "compose": [],
        "images": [],
        "releases": [],
        "health_url": entry.get("health_url"),
        "warnings": [],
        "skipped": None,
    }
    if entry.get("enabled") is False:
        result["skipped"] = entry.get("skip_reason", "disabled in registry")
        return result
    host = entry.get("host")
    if not host:
        result["skipped"] = "no host in registry"
        return result

    probe = probe_host(host, timeout=timeout)
    if not probe["reachable"]:
        err = probe["error"] or "unreachable"
        if "agent refused" in err or "Permission denied" in err or "sign_and_send_pubkey" in err:
            result["warnings"].append("SSH blocked (agent approval / key) — ask user to approve")
        elif "timed out" in err:
            result["warnings"].append(
                "SSH timed out — could be a 1Password approval prompt or a down host; ask user"
            )
        result["skipped"] = f"unreachable: {err.splitlines()[0][:160]}"
        return result

    result["os"] = probe.get("os")
    result["containers"] = probe.get("containers", [])
    result["units"] = probe.get("units", [])

    cmd, kind, slug = detect_update_cmd(entry, probe)
    result["kind"] = kind
    result["slug"] = slug
    result["update_cmd"] = cmd
    result["update_scripts"] = probe.get("update_scripts", [])
    result["compose"] = probe.get("compose", [])
    if probe.get("cs_slug"):
        ck = cs_update_kind(probe["cs_slug"])
        result["cs_update_kind"] = ck
        if ck == "os-only":
            result["warnings"].append(
                f"community-script '{probe['cs_slug']}' update_script only runs OS updates "
                "(run_os_update) — it does not update this app"
            )
    if not cmd:
        result["warnings"].append("no update mechanism detected")

    # image drift (moving tags)
    for c in probe.get("containers", []):
        img = c["image"]
        if not img:
            continue
        local = local_repo_digest(probe["digests"].get(img, ""), img)
        if local is None:
            result["images"].append(
                {"image": img, "local": None, "remote": None, "changed": False,
                 "note": "no registry digest (locally built or unpulled)"}
            )
            continue
        remote = remote_digest(img)
        changed = bool(remote and remote != local)
        result["images"].append(
            {
                "image": img,
                "local": local[:19],
                "remote": (remote or "")[:19] or None,
                "changed": changed,
            }
        )

    installed = version_of(entry, probe)
    result["version_source"] = "version_probe" if installed else None
    if installed is None and not entry.get("version_probe"):
        installed, source = pick_version(entry, probe)
        if installed:
            result["version_source"] = source
    result["current_version"] = installed

    rel_spec = entry.get("release")
    releases = []
    if isinstance(rel_spec, str):
        releases = gh_releases(rel_spec)
    elif isinstance(rel_spec, dict) and rel_spec.get("type") == "gitea":
        releases = gitea_releases(rel_spec["api"])
    elif isinstance(rel_spec, dict) and rel_spec.get("repo"):
        releases = gh_releases(rel_spec["repo"])

    if not releases and rel_spec:
        result["warnings"].append(f"release feed unavailable for {rel_spec}")

    newest = next((r for r in releases if not r.get("prerelease")), None)
    if newest:
        result["latest_version"] = newest["tag"]

    if releases:
        sel = releases_between(releases, installed or None)
        if not sel and newest:
            sel = [newest]
        result["releases"] = [release_summary(r) for r in sel]

    image_changed = any(i.get("changed") for i in result["images"])
    version_changed = bool(
        installed and newest and vgt(newest["tag"], installed)
    )
    result["update_available"] = bool(
        image_changed or version_changed or (cmd and installed is None and image_changed)
    )
    result["unknown_state"] = bool(
        cmd and installed is None and not result["images"] and not version_changed
    )
    if result["unknown_state"]:
        result["warnings"].append(
            "no version probe or container images — update state unknown; "
            "add version_probe to services.json"
        )
    return result


def cmd_check(args) -> int:
    reg = load_registry()
    services = reg["services"]
    if args.only:
        wanted = {s.strip() for s in args.only.split(",") if s.strip()}
        services = [s for s in services if s["id"] in wanted]
    timeout = int(reg.get("defaults", {}).get("ssh_timeout", 45))
    results = []
    with cf.ThreadPoolExecutor(max_workers=args.jobs) as ex:
        futs = {ex.submit(check_service, e, timeout): e["id"] for e in services}
        for fut in cf.as_completed(futs):
            try:
                results.append(fut.result())
            except Exception as e:  # noqa: BLE001
                results.append({"id": futs[fut], "error": str(e), "skipped": f"error: {e}"})
    order = {s["id"]: i for i, s in enumerate(reg["services"])}
    results.sort(key=lambda r: order.get(r["id"], 999))
    plan = {"generated_at": now(), "services": results}
    out = Path(args.json) if args.json else CACHE_DIR / f"plan-{stamp()}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(plan, indent=2))
    if not args.quiet:
        print(render_summary(results))
    print(f"\nPLAN_JSON={out}")
    return 0


def render_summary(results: list[dict]) -> str:
    lines = []
    for r in results:
        if r.get("skipped"):
            lines.append(f"- {r['id']}: SKIP ({r['skipped']})")
            continue
        flags = []
        for rel in r.get("releases", []):
            if rel["breaking"]:
                flags.append("BREAKING")
            if rel["security"]:
                flags.append("SECURITY")
            if rel["migration"]:
                flags.append("MIGRATION")
        flags = sorted(set(flags))
        state = (
            "UPDATE" if r["update_available"]
            else "UNKNOWN" if r.get("unknown_state")
            else "current"
        )
        cur = r.get("current_version") or "?"
        lat = r.get("latest_version") or "?"
        lines.append(
            f"- {r['id']} [{state}] {cur} -> {lat} "
            f"kind={r['kind']} cmd={'yes' if r.get('update_cmd') else 'no'} "
            f"{' '.join(flags)}"
        )
        for w in r.get("warnings", []):
            lines.append(f"    warn: {w}")
    return "\n".join(lines)


# -------------------------------------------------------------- health/apply


def health_state(probe: dict) -> dict:
    """Snapshot of what should be running on a host."""
    return {
        "containers": {
            c["name"]: c["status"] for c in probe.get("containers", [])
        },
        "units": set(probe.get("units", [])),
    }


def health_ok(before: dict, after: dict) -> tuple[bool, list[str]]:
    problems = []
    for name, status in before["containers"].items():
        now_status = after["containers"].get(name)
        if now_status is None:
            problems.append(f"container {name} missing")
        elif "unhealthy" in now_status:
            problems.append(f"container {name} unhealthy")
        elif not now_status.startswith("Up"):
            problems.append(f"container {name} not running ({now_status})")
    for unit in before["units"]:
        if unit not in after["units"]:
            problems.append(f"unit {unit} not active")
    return (not problems), problems


def wait_healthy(entry: dict, host: str, before: dict, deadline: int) -> tuple[bool, list[str], dict]:
    end = time.time() + deadline
    last_problems = ["not checked"]
    while True:
        probe = probe_host(host, timeout=30)
        if probe["reachable"]:
            after = health_state(probe)
            ok, problems = health_ok(before, after)
            if ok and entry.get("health_url"):
                code = http_status(entry["health_url"])
                if code is None or code >= 500:
                    ok = False
                    problems.append(f"health_url {entry['health_url']} -> {code}")
            if ok:
                return True, [], probe
            last_problems = problems
        else:
            last_problems = [f"ssh unreachable: {(probe['error'] or '')[:120]}"]
        if time.time() >= end:
            return False, last_problems, probe
        time.sleep(5)


def apply_one(entry: dict, plan_entry: dict, run_dir: Path, deadline: int,
              update_timeout: int) -> dict:
    sid = entry["id"]
    host = entry["host"]
    log_path = run_dir / f"{sid}.log"
    res = {
        "id": sid,
        "name": entry.get("name", sid),
        "host": host,
        "ok": False,
        "stage": "start",
        "problems": [],
        "log": str(log_path),
    }
    probe = probe_host(host)
    if not probe["reachable"]:
        res["stage"] = "pre-probe"
        res["problems"] = [f"unreachable: {(probe['error'] or '').splitlines()[0][:160]}"]
        return res
    before = health_state(probe)

    cmd, kind, _ = detect_update_cmd(entry, probe)
    if not cmd:
        res["stage"] = "pre-probe"
        res["problems"] = ["no update mechanism detected"]
        return res
    latest = (plan_entry.get("latest_version") or "").lstrip("v")
    if "{latest}" in cmd:
        if not latest:
            res["stage"] = "pre-probe"
            res["problems"] = ["update_cmd needs {latest} but the plan has no latest version"]
            return res
        cmd = cmd.replace("{latest}", latest)
    res["kind"] = kind
    res["command"] = cmd

    full = f"set -o pipefail; {cmd}"
    try:
        p = subprocess.run(
            ssh_argv(host) + [full],
            input="", capture_output=True, text=True, timeout=update_timeout,
        )
        out, rc = (p.stdout or "") + (p.stderr or ""), p.returncode
    except subprocess.TimeoutExpired as e:
        out = (e.stdout or "") + (e.stderr or "") if isinstance(e.stdout, str) else ""
        out += f"\n[update timed out after {update_timeout}s]"
        rc = 124
    log_path.write_text(f"$ {cmd}\n(exit {rc})\n\n{out}")
    res["exit_code"] = rc
    if rc != 0:
        res["stage"] = "update"
        res["problems"] = [f"update command exited {rc}"]
        res["log_tail"] = "\n".join(out.strip().splitlines()[-15:])
        return res

    res["stage"] = "health"
    ok, problems, _ = wait_healthy(entry, host, before, deadline)
    res["ok"] = ok
    res["problems"] = problems
    if not ok:
        tail = "\n".join(out.strip().splitlines()[-10:])
        res["log_tail"] = tail
    return res


def cmd_apply(args) -> int:
    plan = json.loads(Path(args.plan).read_text())
    reg = load_registry()
    by_id = {s["id"]: s for s in reg["services"]}
    plan_by_id = {s["id"]: s for s in plan["services"]}

    selected = []
    for sid in by_id:
        pe = plan_by_id.get(sid)
        if pe is None:
            continue
        if pe.get("skipped"):
            continue
        # explicit --only may force an "unknown_state" service through
        if not pe.get("update_available") and not (args.only and pe.get("update_cmd")):
            continue
        if args.only and sid not in args.only.split(","):
            continue
        if args.skip and sid in args.skip.split(","):
            continue
        selected.append(sid)
    if not selected:
        print("Nothing selected to update.")
        return 0

    run_dir = CACHE_DIR / "logs" / stamp()
    run_dir.mkdir(parents=True, exist_ok=True)
    deadline = int(reg.get("defaults", {}).get("health_deadline", 180))
    update_timeout = int(reg.get("defaults", {}).get("update_timeout", 1200))
    print(f"Updating {len(selected)}: {', '.join(selected)}")

    results = []
    # one service per host at a time; parallel across hosts
    hosts_in_use: dict[str, int] = {}
    with cf.ThreadPoolExecutor(max_workers=args.jobs) as ex:
        futs = {}
        for sid in selected:
            futs[ex.submit(
                apply_one, by_id[sid], plan_by_id[sid], run_dir, deadline, update_timeout
            )] = sid
        for fut in cf.as_completed(futs):
            sid = futs[fut]
            try:
                r = fut.result()
            except Exception as e:  # noqa: BLE001
                r = {"id": sid, "ok": False, "stage": "exception", "problems": [str(e)]}
            results.append(r)
            state = "OK" if r["ok"] else f"FAILED@{r['stage']}"
            print(f"  {sid}: {state}")
            for prob in r.get("problems", []):
                print(f"    - {prob}")
    order = {s["id"]: i for i, s in enumerate(reg["services"])}
    results.sort(key=lambda r: order.get(r["id"], 999))
    out = run_dir / "results.json"
    out.write_text(json.dumps({"applied_at": now(), "results": results}, indent=2))
    print(f"\nRESULTS_JSON={out}")
    failed = [r["id"] for r in results if not r["ok"]]
    if failed:
        print(f"FAILED={','.join(failed)}")
        for r in results:
            if not r["ok"] and r.get("log_tail"):
                print(f"\n--- {r['id']} log tail ---\n{r['log_tail']}")
        return 3
    print("ALL_OK")
    return 0


def cmd_verify(args) -> int:
    reg = load_registry()
    wanted = {s.strip() for s in args.only.split(",") if s.strip()} if args.only else None
    rc_total = 0
    for entry in reg["services"]:
        if wanted and entry["id"] not in wanted:
            continue
        if entry.get("enabled") is False or not entry.get("host"):
            continue
        probe = probe_host(entry["host"])
        if not probe["reachable"]:
            print(f"{entry['id']}: UNREACHABLE ({(probe['error'] or '').splitlines()[0][:120]})")
            rc_total = 3
            continue
        problems = []
        for c in probe.get("containers", []):
            if "unhealthy" in c["status"] or not c["status"].startswith("Up"):
                problems.append(f"container {c['name']} {c['status']}")
        if entry.get("health_url"):
            code = http_status(entry["health_url"])
            if code is None or code >= 500:
                problems.append(f"{entry['health_url']} -> {code}")
        if problems:
            print(f"{entry['id']}: PROBLEM {'; '.join(problems)}")
            rc_total = 3
        else:
            print(f"{entry['id']}: ok ({len(probe.get('containers', []))} containers)")
    return rc_total


def cmd_probe(args) -> int:
    reg = load_registry()
    hosts = [h.strip() for h in args.hosts.split(",")] if args.hosts else sorted(
        {s["host"] for s in reg["services"] if s.get("host")}
    )
    out = {}
    with cf.ThreadPoolExecutor(max_workers=args.jobs) as ex:
        futs = {ex.submit(probe_host, h): h for h in hosts}
        for fut in cf.as_completed(futs):
            h = futs[fut]
            out[h] = fut.result()
    for h in hosts:
        p = out[h]
        if not p["reachable"]:
            print(f"{h}: UNREACHABLE {(p['error'] or '').splitlines()[0][:140]}")
            continue
        print(
            f"{h}: os={p['os']} cs_slug={p['cs_slug']} scripts={p['update_scripts']} "
            f"compose={p['compose']} containers={[c['name'] for c in p['containers']]}"
        )
    if args.json:
        Path(args.json).write_text(json.dumps(out, indent=2))
        print(f"PROBE_JSON={args.json}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(prog="uh.py")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("probe")
    p.add_argument("--hosts")
    p.add_argument("--json")
    p.add_argument("--jobs", type=int, default=1)
    p.set_defaults(func=cmd_probe)

    p = sub.add_parser("check")
    p.add_argument("--only")
    p.add_argument("--json")
    p.add_argument("--jobs", type=int, default=1)
    p.add_argument("--quiet", action="store_true")
    p.set_defaults(func=cmd_check)

    p = sub.add_parser("apply")
    p.add_argument("--plan", required=True)
    p.add_argument("--only")
    p.add_argument("--skip")
    p.add_argument("--jobs", type=int, default=3)
    p.set_defaults(func=cmd_apply)

    p = sub.add_parser("verify")
    p.add_argument("--only")
    p.set_defaults(func=cmd_verify)

    args = ap.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
