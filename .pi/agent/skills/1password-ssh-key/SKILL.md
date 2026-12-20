---
name: 1password-ssh-key
description: Create an SSH key stored in 1Password (using the op CLI with --ssh-generate-key) and wire it into the local SSH config for the 1Password SSH agent. Use when the user asks to create, generate, or set up an SSH key (e.g. "create an SSH key for <host>", "set up a new SSH key", "generate an SSH key and store it in 1Password").
---

# Create an SSH key in 1Password

This machine uses the **1Password SSH agent** for all SSH keys — private keys live in 1Password, not on disk. The `op` CLI generates the keypair and stores the private key directly in 1Password; only the public key is written to `~/.ssh/`.

## Prerequisites

- `op` CLI installed and authenticated (`op whoami` confirms). If not signed in, run `op signin` and have the user approve the Touch ID / password prompt.
- Read access to `~/.ssh/config` (to add the Host entry).

## Step 1 — Generate the key in 1Password

```bash
op item create \
  --category=ssh_key \
  --title="<Descriptive Name>" \
  --vault="Private" \
  --ssh-generate-key=ed25519 \
  --tags=<tag1>,<tag2>
```

- `--vault="Private"` is required — all SSH keys live in the **Private** vault. Without it `op` picks a default vault (often not Private) and the key ends up somewhere the 1Password SSH agent won't find it.

- `--ssh-generate-key=ed25519` is the key type. Always use `ed25519` unless the user asks for RSA (then `--ssh-generate-key=rsa4096`).
- `--title` should be descriptive, naming the host/service it's for (e.g. "OpenWebUI SSH Key", "Forgejo CI SSH Key").
- `--tags` is optional but useful for grouping (e.g. `homelab`, `openwebui`).
- The private key is stored directly in 1Password — it never touches the filesystem.
- The command output includes the **public key** (`ssh-ed25519 AAAA…`), the fingerprint, and the item ID.

## Step 2 — Save the public key locally

Write the public key from the `op item create` output to `~/.ssh/<name>_ed25519.pub`:

```
ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAI...
```

- Filename convention: `<shortname>_ed25519.pub` (e.g. `openwebui_ed25519.pub`). No private key file is created — the 1Password SSH agent provides it at signing time.
- The `.pub` file is a convenience for copying to remote `authorized_keys`; it's not read by SSH during auth.

## Step 3 — Add the SSH config entry

Append a `Host` block to `~/.ssh/config`. Match the pattern of existing entries:

```
Host <alias>
  HostName <ip-or-fqdn>
  User <username>
  IdentityFile ~/.ssh/<name>_ed25519.pub
```

Key points about this machine's SSH config:
- The **1Password SSH agent** is configured globally via `Host *` at the top of `~/.ssh/config` — it sets `IdentityAgent` to the 1Password socket and `IdentitiesOnly yes`. Every signature requires Touch ID approval.
- `IdentityFile` points to the **public key** file (`.pub`). The agent matches it to the private key stored in 1Password by public key fingerprint. Do NOT create a private key file on disk.
- Do not add `IdentityAgent`, `AddKeysToAgent`, or `UseKeychain` to individual Host blocks — the global `Host *` section already sets these.

## Step 4 — Install the public key on the remote host

Copy the public key to the target host's `~/.ssh/authorized_keys`:

```bash
ssh-copy-id -i ~/.ssh/<name>_ed25519.pub <user>@<host>
```

Or, if the host is only reachable via a jump host (e.g. a Proxmox LXC container accessed via `pct exec`), push it manually:

```bash
PUBKEY=$(cat ~/.ssh/<name>_ed25519.pub)
ssh <jump-host> "pct exec <ct-id> -- bash -c 'mkdir -p ~/.ssh && echo \"$PUBKEY\" >> ~/.ssh/authorized_keys && sort -u -o ~/.ssh/authorized_keys ~/.ssh/authorized_keys'"
```

## Step 5 — Verify

```bash
ssh <alias> 'whoami && hostname'
```

The user will need to approve the Touch ID prompt from 1Password on first connect.

## Summary of what goes where

| Artifact | Location | Notes |
|---|---|---|
| Private key | 1Password item (SSH_KEY category) | Never written to disk; served by 1Password SSH agent |
| Public key | `~/.ssh/<name>_ed25519.pub` | Used for `ssh-copy-id` and SSH agent matching |
| SSH config | `~/.ssh/config` Host block | `IdentityFile` points to the `.pub` file |
| Remote authorized_keys | `~/.ssh/authorized_keys` on target | Added via `ssh-copy-id` or manually |
