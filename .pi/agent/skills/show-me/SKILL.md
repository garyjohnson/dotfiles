---
name: show-me
description: >-
  Open files in Vim (nvim) in new Herdr tabs when the user says "show me",
  "show me the code", "show me that file", "open X in vim", or similar.
  Obsidian vault notes instead open in the Obsidian app on a desktop.
  Resolves function names, class names, and symbols to file + line via ripgrep.
  Opens multiple tabs for multiple files. Requires HERDR_ENV=1.
---

# Show me

Open files in Vim in new Herdr tabs so the user can see them side-by-side with
the agent conversation. Jump to a specific line when the user asks for a
function, class, or symbol.

## When to use

Trigger when the user asks to see code or files — phrases like:

- "show me", "show me the code", "show me that"
- "open X in vim", "let me see X"
- "show me the function/class/definition for Y"
- "show me those files"

If `HERDR_ENV` is not `1`, say you can't open Herdr tabs and just show the code
inline instead.

## Obsidian notes go to Obsidian, not nvim

If the target is a note in the Obsidian vault (default
`~/repositories/obsidian-notes`) **and** this is a desktop environment, open it
in the Obsidian app. Don't open a markdown file there in nvim — Obsidian is what
renders headings, callouts, links and Bases tables.

Desktop check: `[[ $(uname) == Darwin ]] || [ -n "$DISPLAY" ]` (skip it on a
headless Linux box, where nvim in Herdr is the right answer).

Build a `vault=`/`file=` URI from the vault's registered name rather than
hardcoding it:

```bash
VAULT_DIR="$HOME/repositories/obsidian-notes"
REL="${1#$VAULT_DIR/}"           # path relative to the vault root
REL="${REL%.md}"                  # drop the extension
VAULT_NAME=$(python3 -c 'import json,os,sys
v=json.load(open(os.path.expanduser("~/Library/Application Support/obsidian/obsidian.json")))["vaults"]
for k,d in v.items():
    if os.path.realpath(d["path"])==os.path.realpath(sys.argv[1]):
        print(os.path.basename(d["path"])); break' "$VAULT_DIR")
open "obsidian://open?vault=$VAULT_NAME&file=$(printf %s "$REL" | jq -sRr @uri)"
```

Quote the `file=` value — vault paths contain spaces and `+`, which a raw URI
mangles. If the lookup finds no vault name, fall back to
`vault=obsidian-notes`.

One `open` per note; learning that `obsidian://` can't open several at once is
not worth an extra flag. Report the note name and path, not the URI.

## Resolve what to show

Identify file paths and/or symbols from the user's request and the conversation
context:

- **Explicit file path** → use it directly (e.g. `src/index.ts`).
- **Function, method, class, or symbol name** → find it with ripgrep before
  opening. Search for the definition pattern:

```bash
rg -n '^(export )?(async )?(function |def |class |const |let )?<NAME>\b' --type-add 'web:*.{ts,tsx,js,jsx,py,rb,go,rs,java,c,cpp,h,sh,zsh}' -t web
```

Adjust the pattern for the language. If the first search is too narrow, fall
back to a looser search:

```bash
rg -n '<NAME>' <project-dir>
```

Take the first match (or the most relevant one if the name is ambiguous —
prefer the definition line over a call site). Use the line number for the `+N`
nvim argument.

- **Multiple files** → open each in its own tab.

If you can't resolve a file path or find a symbol, say so and ask the user to
clarify.

## Open in a new Herdr tab

For each file, create a new tab in the current workspace and launch nvim in it:

```bash
# 1. Create a new tab — get the pane ID from the JSON response
PANE=$(herdr tab create \
  --workspace "$HERDR_WORKSPACE_ID" \
  --cwd "$PWD" \
  --label "$(basename <file>)" \
  | jq -r '.result.root_pane.pane_id')

# 2. Launch nvim in the new tab (with optional line number)
herdr pane run "$PANE" "nvim <file> +<line>"
```

For a file with no specific line, omit `+<line>`:

```bash
herdr pane run "$PANE" "nvim <file>"
```

Use absolute or `$PWD`-relative paths so nvim opens the right file regardless
of the tab's shell cwd.

## Multiple files

Loop over each file, creating one tab per file. The tabs open in sequence and
appear in the tab bar. Example for two files:

```bash
for f in src/index.ts src/utils.ts; do
  PANE=$(herdr tab create --workspace "$HERDR_WORKSPACE_ID" --cwd "$PWD" \
    --label "$(basename "$f")" | jq -r '.result.root_pane.pane_id')
  herdr pane run "$PANE" "nvim $PWD/$f"
done
```

If the user asked for a specific function in each file, resolve the line
numbers first, then open each at its line: `nvim <file> +<line>`.

## Rules

- One tab per file. Never open multiple files in one nvim instance (no
  `nvim -p` or `:tabe`).
- Use `nvim`, not `vim` or `vi`.
- Keep focus in the agent pane — don't steal focus to the new tab. The user
  will switch to it when ready. (The `herdr tab create` default is no-focus,
  which is correct.)
- Label each tab with the basename of the file (e.g. `settings.json`).
- If the user says "show me" without specifying what, look at the most recent
  file you read or modified in the conversation and show that.
- If the file doesn't exist, say so — don't open an empty nvim buffer.
- Quote file paths that contain spaces.
