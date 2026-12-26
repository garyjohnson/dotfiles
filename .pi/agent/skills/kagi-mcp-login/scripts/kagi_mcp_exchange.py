#!/usr/bin/env python3
"""Finish a Kagi MCP OAuth sign-in from the browser's redirect URL.

    kagi_mcp_exchange.py 'http://127.0.0.1:<port>/callback?code=...&state=...'

`pi mcp login kagi` leaves a pending record in ~/.pi/agent/mcp-auth.json with the
PKCE verifier and the state it expects. This checks the redirect's state, swaps
the code for tokens at account.kagi.com/oauth/v2/token, and writes the tokens
into the same record in pi's shape.

Kagi's token endpoint advertises S256 PKCE but validates it in plain mode: it
compares code_verifier to the stored code_challenge instead of to
S256(verifier). The standard exchange is tried first (in case Kagi fixes it),
then the plain fallback; the code is still redeemable after the failed first
attempt.
"""

import base64
import hashlib
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

STORE = os.path.expanduser("~/.pi/agent/mcp-auth.json")
TOKEN_URL = "https://account.kagi.com/oauth/v2/token"
CLIENT_ID = "393794653092071821"


def b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def post_token(params: dict) -> tuple[int, dict]:
    data = urllib.parse.urlencode(params).encode()
    req = urllib.request.Request(
        TOKEN_URL, data=data, headers={"Content-Type": "application/x-www-form-urlencoded"}
    )
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def main() -> int:
    if len(sys.argv) < 2:
        print("usage: kagi_mcp_exchange.py '<redirect-url>'", file=sys.stderr)
        return 2

    redirect = sys.argv[1].strip()
    q = urllib.parse.parse_qs(urllib.parse.urlparse(redirect).query)
    code = (q.get("code") or [""])[0]
    state = (q.get("state") or [""])[0]
    if not code or not state:
        print("redirect URL has no code/state", file=sys.stderr)
        return 2

    with open(STORE) as f:
        store = json.load(f)
    keys = [k for k in store if k.startswith("mcp__kagi|")]
    if not keys:
        print("no pending kagi record in mcp-auth.json — run `pi mcp login kagi` first",
              file=sys.stderr)
        return 1
    key = keys[0]
    rec = store[key]
    verifier = rec.get("codeVerifier")
    if not verifier:
        print("no pending codeVerifier in the store — run `pi mcp login kagi` first",
              file=sys.stderr)
        return 1
    if rec.get("oauthState") != state:
        print("state mismatch: the redirect belongs to a different sign-in", file=sys.stderr)
        return 1

    challenge = b64url(hashlib.sha256(verifier.encode()).digest())
    base = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": redirect.split("?", 1)[0],
        "client_id": CLIENT_ID,
    }

    # 1. Proper S256 exchange. 2. Kagi's plain-PKCE fallback.
    status, body = post_token({**base, "code_verifier": verifier})
    if status != 200:
        first = body.get("error_description", "")
        print(f"S256 exchange failed ({status}: {first}); retrying with challenge as verifier")
        status, body = post_token({**base, "code_verifier": challenge})
    if status != 200:
        print(f"token exchange failed ({status}): {body}", file=sys.stderr)
        return 1

    tokens = {
        k: body[k]
        for k in ("access_token", "refresh_token", "token_type", "scope", "id_token", "expires_in")
        if k in body
    }
    rec["tokens"] = tokens
    if "expires_in" in body:
        rec["tokensExpireAt"] = int(time.time() * 1000) + int(body["expires_in"]) * 1000
    else:
        rec.pop("tokensExpireAt", None)
    rec.pop("oauthState", None)
    rec.pop("codeVerifier", None)
    store[key] = rec

    tmp = STORE + ".tmp"
    with open(tmp, "w") as f:
        f.write(json.dumps(store, indent=2) + "\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, STORE)

    print(f"tokens saved for {key} "
          f"(refresh_token: {'yes' if 'refresh_token' in tokens else 'no'})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
