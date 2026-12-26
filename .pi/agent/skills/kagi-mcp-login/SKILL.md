---
name: kagi-mcp-login
description: >-
  Sign in, or re-authenticate, the Kagi MCP server (https://mcp.kagi.com/mcp) for
  pi when `pi mcp login kagi` fails. Use when the kagi server shows "needs
  sign-in", when OAuth login dies with `invalid_grant` / `invalid code_verifier`,
  or when the browser doing the approval is on another machine and cannot reach
  the callback on this one. Kagi's token endpoint validates PKCE as plain even
  though it advertises S256, so stock pi login never completes.
---

# Kagi MCP sign-in

Kagi's hosted MCP server (`https://mcp.kagi.com/mcp`, OAuth client
`393794653092071821`, no secret, no dynamic client registration) has two
non-obvious failure modes that make `pi mcp login kagi` fail. Work around both
in this order.

## What goes wrong

1. **Plain-PKCE validation.** `account.kagi.com` advertises
   `code_challenge_methods_supported: ["S256"]`, but its token endpoint compares
   `code_verifier` to the stored `code_challenge` directly (plain mode). Pi sends
   the correctly hashed verifier, so the exchange fails with
   `{"error":"invalid_grant","error_description":"invalid code_verifier"}`. The
   code is still redeemable afterwards if you send the raw `code_challenge` as
   `code_verifier`.
2. **Remote browser.** If the approval browser is on a different machine (e.g.
   pi on dev3, browser on the laptop), the redirect to `127.0.0.1:<port>/callback`
   never reaches pi. Pi's interactive login can accept a pasted redirect URL, but
   the exchange still hits problem 1.

## Procedure

Run everything from this machine (where `~/.pi/agent/mcp-auth.json` lives). You
need one approval from the user's browser.

1. Make sure no other `pi mcp login kagi` is running — two logins overwrite the
   pending `codeVerifier` in the store and break each other:

   ```bash
   pgrep -af "mcp login kagi" || true
   ```

   Kill any leftovers. `pi mcp logout kagi` first if the store has stale pending
   state (it also clears old tokens — that's fine, they're dead anyway).

2. Start pi's login detached. It writes `discovery`, `codeVerifier` and
   `oauthState` into `~/.pi/agent/mcp-auth.json` and prints the authorize URL
   (it also tries to open a browser; harmless if that fails). Note:
   `pi mcp login` does **not** accept `--oauth-callback-port` (only `add` does).

   ```bash
   nohup pi mcp login kagi --timeout 900 > /tmp/kagi-login.log 2>&1 &
   sleep 8; cat /tmp/kagi-login.log
   ```

3. Give the user the `https://account.kagi.com/oauth/v2/authorize?...` URL from
   that output and ask them to approve and paste back the redirect URL from the
   address bar (`http://127.0.0.1:<port>/callback?code=...&state=...`). Tell them
   not to run `pi mcp login kagi` themselves and not to hit the callback URL.

4. Do **not** curl the local callback — that hands the code to pi, which burns it
   on the broken S256 exchange. Instead run the skill's exchange script with the
   pasted URL:

   ```bash
   python3 "$SKILL_DIR/scripts/kagi_mcp_exchange.py" 'http://127.0.0.1:PORT/callback?code=...&state=...'
   ```

   where `$SKILL_DIR` is this skill's directory
   (`~/.pi/agent/skills/kagi-mcp-login`). The script checks `state` against the
   store, tries the proper S256 exchange, falls back to `code_verifier =
   code_challenge`, and writes `tokens` + `tokensExpireAt` into the store
   (`mcp__kagi|https://mcp.kagi.com/mcp`), dropping the pending verifier/state.

5. Kill the detached login process (its listener is now pointless) and verify:

   ```bash
   pkill -f "mcp login kagi"    # careful: this also matches your own shell if its command line contains the phrase
   pi mcp list
   ```

   Success looks like:

   ```
   kagi: connected, 2 tools (codemode, global)
     https://mcp.kagi.com/mcp
     tools: kagi_search_fetch, kagi_extract
     offers resources
   ```

## Notes

- Refresh tokens are exchanged without PKCE, so normal token renewal works once
  the initial tokens are stored. Only a fresh sign-in needs this skill.
- `pi mcp logout kagi` deletes the stored credentials; the next sign-in needs
  this procedure again.
- No `mcp_key_creation_not_allowed` so far — if it appears, the account is a
  team member, not the owner: ask the owner for a Kagi API key and use
  `Authorization: Bearer ${KAGI_API_KEY}` instead of the `oauth` block (drop
  `oauth`, add `headers`, e.g. via `pi mcp add kagi --url ... --bearer-token-env-var KAGI_API_KEY`).
- If the authorize page refuses the client, or the plain fallback stops working,
  check `account.kagi.com` device flow: `POST
  https://account.kagi.com/oauth/v2/device_authorization` with the client id is
  advertised and may be a path around the PKCE bug.
- Full findings, evidence and the web search for existing reports are in the
  Obsidian note `Notes/AI + LLM/Kagi MCP OAuth sign-in.md`.
