# Homelab service deployments — agent guide

Read this in full before creating CTs, allocating IPs, cloning guests, or
deploying services via Coolify/caddy.

## The five rules

1. **Never allocate an IP from a partial view.** Read the entire
   `Notes/Homelab/IPs.md` table — both nodes, CTs *and* VMs. Verify the
   candidate is free by ping from **both** proxmox01 and proxmox02, and make
   the allocation conditional on that check. Never chain "check then act"
   as unconditional commands.
2. **Cloned guests are not clean.** They carry duplicate SSH host keys,
   the source's `authorized_keys` (possibly for a different Coolify team),
   and — worst — docker workloads with restart policies that AUTO-START on
   first boot (duplicate cloudflared tunnels, duplicated databases). Clean
   all three before proceeding.
3. **Pipeline success is not app health.** "Deployment finished" does not
   mean the app is healthy. Verify end-to-end: container healthy,
   healthcheck binary actually present in the image, app answering,
   domain routing.
4. **Gate every action on its own verification.** If a check says OCCUPIED,
   FAILED, or CHANGED — stop and reassess. Do not proceed past a failed
   check.
5. **Static caddy routes are manual.** caddy-private (CT 109) is a binary
   caddy with a hand-edited `/etc/caddy/Caddyfile`. Coolify's domain field
   only feeds the label-driven caddy on the serve nodes — it does nothing
   for `*.home.usefulbits.io`.

## IP allocation procedure

The `.14` subnet (`192.168.14.0/23`, VLAN 2 on vmbr1) is fully allocated
across **both** proxmox nodes. The obsidian note
(`Notes/Homelab/IPs.md`, keep it current when IPs change) is the reference,
but verify it against live state:

- CT IPs: `pct config <id>` (both nodes)
- VM IPs: **invisible to `qm config`** — guest-internal. Query with
  `qm agent <vmid> network-get-interfaces` (NOT `qm guest-agent ...` —
  that subcommand does not exist on some versions and fails silently)
- Confirm a candidate is free, gated:

```bash
if ssh proxmox01 "ping -c1 -W2 $IP" || ssh proxmox02 "ping -c1 -W2 $IP"; then
  echo "OCCUPIED — pick another"
else
  echo "free — allocate"
fi
```

Only then `pct set`. Current allocation frontier: 192.168.14.45 (see the
note's Quirks section for the conflict history).

## Cloned-CT checklist (pct clone)

1. `pct clone <src> <new> --hostname <name> --full 1` — full clone of a
   running CT requires stopping it (linked clones from snapshots couple
   the disks forever; avoid).
2. `pct set <new> --net0 ...hwaddr=<FRESH MAC>...,ip=<verified-free>/23...` —
   always a fresh MAC (clones share the source's). Proxmox syncs Debian's
   `/etc/network/interfaces` automatically; no in-guest edit needed.
3. After first boot: `docker ps -a` — stop/remove every duplicated workload
   inherited from the source (orphan postgres copies, duplicate tunnels).
4. Register the correct Coolify team's SSH pubkey (see below) and only then
   register the server.
5. Move the host key knowledge: a clone shares the source's SSH host keys,
   so `known_hosts` entries keyed by IP collide when IPs change. Clear with
   `ssh-keygen -R <ip>`, reconnect with `accept-new`.

## Coolify deployment (verified on 4.7.10, API)

Order matters. The API's validation errors are verbose and precise — read
them; do not guess fields.

1. **Project**: `POST /api/v1/projects` — descriptions accept only plain
   punctuation (letters, numbers, spaces, `- _ . , ! ? ( ) ' " + = * / @ &`;
   no em-dashes or ×).
2. **Server** (if new): `POST /api/v1/servers` with
   `{name, ip, port, user, private_key_uuid, instant_validate: true}`.
   Key UUIDs + fingerprints: `GET /api/v1/security/keys`.
   Match the pubkey to the target guest by fingerprint (authorized_keys on
   a server that already works is the source).
3. **App**: `POST /api/v1/applications/private-deploy-key` with
   `{name, project_uuid, environment_name, server_uuid, destination_uuid,
   git_repository, git_branch, private_key_uuid, build_pack,
   docker_compose_location, ports_exposes, docker_compose_domains}`.
   - git_repository format: `git@forgejo.app.usefulbits.io:443/user/repo.git`
   - private_key_uuid here = the **git** key ("forgejo"), not the server key
   - compose apps reject the `domains` field; use
     `docker_compose_domains: [{"name": "<service>", "domain": "https://…"}]`
4. **Env vars**: `POST /api/v1/applications/{uuid}/envs`
   `{key, value, is_runtime, is_buildtime}`.
5. **Deploy**: `POST /api/v1/deploy {uuid}` — poll the app status until
   `running:healthy` (not just deployment `finished`).
6. **Logs and state: use the API, never the database.** Do not psql into
   `coolify-db`. Endpoints that cover what you need:
   - `GET /api/v1/applications/{uuid}/logs` — application runtime logs
   - `GET /api/v1/deployments/applications/{uuid}` — deployment history,
     each record embedding its full deployment log
   - `GET /api/v1/deployments/{deployment_uuid}` — single deployment
   - `GET /api/v1/security/keys` — private key UUIDs + fingerprints
   If the API genuinely does not expose something, ask the user — do not
   go around it. If server validation flags go false, fix the underlying
   SSH problem and re-validate; do not edit settings rows directly.

## Routing: which caddy serves what

- `*.home.usefulbits.io` → **caddy-private, CT 109**: static Caddyfile at
  `/etc/caddy/Caddyfile`. Append a block (house style below), then
  `systemctl reload caddy` (inside the CT). Managed by systemd; edit is
  in-place — mirror it wherever the Caddyfile is backed up.

```
<name>.home.usefulbits.io {
    import hometls
    reverse_proxy <ip>:<port>
}
```

- Serve-node (label-driven) caddy handles the Coolify-managed public apps;
  the `docker_compose_domains` field generates its labels.

Verify the route end-to-end after the app serves:
`curl -sk https://<name>.home.usefulbits.io/api/health`.

## Verification gates (in order)

1. Container: `docker ps` on the target — `running`, then `running:healthy`
2. Healthcheck binary exists in the image (e.g. `curl` is NOT in oven/bun
   images — install it or healthcheck via the runtime's own fetch)
3. App answers on its mapped port (default host port in compose:
   `${HOST_PORT:-8188}:3000`)
4. Domain routes and TLS serves (caddy block + reload)
5. Container runtime matches the locally verified runtime — pin images to
   tested versions (oven/bun 1.2 lacks `node:sqlite`; 1.4.2 is verified)

## Known-fragile things

- **forgejo git SSH on :443 is TLS/SSH-multiplexed** (client speaks first).
  `ssh-keyscan` deadlocks on it — a keyscan failure is NOT evidence the
  endpoint is broken. Intermittent SSH failures during deploys usually mean
  an IP conflict or network problem, not forgejo.
- **Mac SSH keys are passphrase-protected, cached in the keychain** — agent
  shells can hold a stale agent with no identities. When SSH/git/op is
  blocked waiting on approval: stop and ask (see the blocked-approvals
  rule in AGENTS.md). Do not hunt for alternate agents or keys.
- **After any IP move**: update the Coolify server record, `~/.ssh/config`,
  and caddy routes together; a partial update leaves three systems
  disagreeing about where the service lives.

## Bookkeeping

- Update `Notes/Homelab/IPs.md` when allocating or moving IPs (never commit
  the vault unless asked).
- The forgejo repo for the service is the deployment source: push before
  deploying, and confirm the push landed — a failed push deploys stale
  code silently.
