---
name: new-app
description: Walk the user through standing up a new standalone application via appfactory — one question at a time (name, description, database, feature brief, dry-run vs live) — then fire the signed webhook trigger that provisions and deploys it. Use when the user asks to create/build/make/stand up a new app or application ("make me an app that...", "stand up a new app", "spin up a little tool that...").
---

# new-app — provision a new standalone application

Appfactory turns one request into a deployed standalone app: rendered scaffold with tests → private Forgejo repo (`useful-bits/<name>`) → Coolify deployment at `https://<name>.sparebits.app` → factory enrollment + issue #1 for the initial feature. The provisioning is fully deterministic — your only job here is to interview the user and fire the trigger.

## Interview rules (strict)

- Ask **one question at a time**. Never batch questions. Wait for each answer before asking the next.
- No credential, token, or secret beyond the trigger HMAC ever enters the conversation. Never print `APPFACTORY_TRIGGER_SECRET`.
- If the user answers several things at once, confirm what you heard and continue one question at a time.

### The questions, in order

1. **Name** — "What should the app be called?"
   - Must be kebab-case (`^[a-z0-9]+(-[a-z0-9]+)*$`); it becomes the repo name, the domain `<name>.sparebits.app`, and the service name.
   - If they give a title like "Bike Mileage Tracker", propose `bike-mileage-tracker` and confirm.
2. **Description** — "One sentence describing what the app is."
3. **Database** — "Does it need a database (Postgres), or is it fine keeping state in memory/on-disk?"
   - Single-purpose pages/tools usually don't need one; anything that accumulates records probably does.
4. **Feature brief** — "What should the first version do? This becomes issue #1 that the factory builds against."
   - Preserve the user's own words; light editing for clarity only if they ask. "Skip" is a valid answer → `null`.
5. **Mode + confirmation** — Restate the full spec (name, description, database, brief) as a short summary, then ask: "Dry-run first (full local verification, nothing deployed), or straight to a live deploy?"
   - Recommend dry-run first. Live deploys are one-shot: if provisioning fails midway, cleanup is manual. Require an explicit "go live" before firing a real run.

## Fire the trigger

Write the spec to a temp file, then sign + POST with this exact snippet — only fill in the JSON:

```bash
cat > /tmp/newapp-spec.json <<'EOF'
{"name": "<kebab-name>", "description": "<one sentence>", "database": false, "feature_brief": null}
EOF
NEWAPP_DRY=true python3 - <<'PY'
import hashlib, hmac, json, os, urllib.request
try:
    secret = os.environ["APPFACTORY_TRIGGER_SECRET"]
except KeyError:
    raise SystemExit("APPFACTORY_TRIGGER_SECRET is not in the environment "
                     "- it lives in ~/.profile-env; the user may need to start "
                     "a new session for it to be picked up")
spec = json.load(open("/tmp/newapp-spec.json"))
dry = os.environ.get("NEWAPP_DRY") == "true"
body = json.dumps({"type": "app.request", "dry_run": dry, "spec": spec}).encode()
sig = hmac.new(secret.encode(), msg=body, digestmod=hashlib.sha256).hexdigest()
req = urllib.request.Request(
    "https://openhands.home.usefulbits.io/api/automation/v1/events/"
    "46d09c5c-7d7d-585f-8c37-a6b45a3de738/appfactory",
    data=body, method="POST",
    headers={"Content-Type": "application/json", "X-Signature-256": sig})
with urllib.request.urlopen(req, timeout=30) as r:
    print(r.status, r.read().decode()[:200])
PY
rm -f /tmp/newapp-spec.json
```

- `database: true` for the Postgres variant; `feature_brief` is a string or `null`.
- `NEWAPP_DRY=true` for a dry-run, `NEWAPP_DRY=false` for a live deploy.
- Success looks like `{"received": true, "matched": 1, "runs_created": ["<run-id>"]}`. If the signature is rejected (403), do not retry repeatedly — tell the user.

## After firing

- Report the run id and tell the user their **phone gets an ntfy**: "dry-run verified" (green), "<name> is live" (deploy finished and smoke-tested), or "FAILED".
- After a green dry-run, ask: "Fire the live run?" — then repeat the snippet with `NEWAPP_DRY=false` and the same spec.
- There is deliberately no run-status API access from this machine's sessions. If no ntfy arrives within ~10 minutes, offer to investigate on the VM.
- A FAILED notification means scaffold verification broke — the rendered scaffold is kept in `/tmp/appfactory-<name>-*` on the VM for inspection.
- For a live app that finished: mention the app URL, the repo (`useful-bits/<name>`), and that issue #1 (the feature brief) is ready for the factory — the user can label it `state/todo` when they want the build to start.
