#!/bin/bash
set -e

# Obsidian note sync — links ~/repositories/obsidian-notes to the Obsidian
# Sync remote vault "notes".
#
#   • Linux (headless):   ob CLI (obsidian-headless) + systemd user service
#                         running `ob sync --continuous`, with linger enabled
#                         so it syncs at boot without a login session.
#   • macOS:              nothing to install — the Obsidian desktop app does
#                         the syncing. (Never run headless sync on a machine
#                         where the app syncs the same vault: conflicts.)
#
# Idempotent: every step checks current state first. Safe to re-run anytime.
#
# Interactive bits: `ob login` (email + password + 2FA) and the vault's sync
# encryption password during `ob sync-setup` — both yours to type, both
# skipped when already done.

# --- Colors & helpers ---

reset='\033[0m'
bold='\033[1m'
dim='\033[2m'
italic='\033[3m'

# the palette ✨
pink='\033[38;5;213m'
hotpink='\033[38;5;199m'
lavender='\033[38;5;183m'
lilac='\033[38;5;177m'
purple='\033[38;5;141m'
softpurple='\033[38;5;135m'
periwinkle='\033[38;5;147m'
rose='\033[38;5;211m'
peach='\033[38;5;217m'
mint='\033[38;5;158m'
skyblue='\033[38;5;117m'
white='\033[38;5;255m'
red='\033[38;5;204m'

step() {
  echo ""
  echo -e "  ${pink}━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━${reset}"
  echo -e "  ${bold}${lilac}✿${reset} ${bold}${lavender}$1${reset}"
  echo -e "  ${pink}━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━${reset}"
}

info()    { echo -e "  ${periwinkle}💜${reset} ${white}$1${reset}"; }
success() { echo -e "  ${mint}✨${reset} ${peach}$1${reset}"; }
skip()    { echo -e "  ${dim}${lavender}💤 $1${reset}"; }
warn()    { echo -e "  ${rose}🌸 $1${reset}"; }
err()     { echo -e "  ${red}💔 $1${reset}"; }
prompt()  { echo -en "  ${hotpink}▸${reset} $1"; }
link()    { echo -e "  ${dim}${purple}   $1 → $2${reset}"; }

# --- Constants ---

DOTFILES_DIR="$(cd "$(dirname "$0")" && pwd)"
VAULT_PATH="$HOME/repositories/obsidian-notes"
UNIT_SRC="$DOTFILES_DIR/.config/systemd/user/obsidian-sync.service"
UNIT_DST="$HOME/.config/systemd/user/obsidian-sync.service"
SERVICE="obsidian-sync.service"

if [ -z "$HOME" ]; then
  err "HOME is not set"
  exit 1
fi

OS="$(uname)"

# ============================================================
# macOS — the Obsidian app handles sync; nothing to install
# ============================================================

if [ "$OS" = "Darwin" ]; then
  step "📓 Obsidian sync (macOS — via the Obsidian app)"

  # App installed? (Brewfile cask usually does this already)
  obsidian_app=""
  for p in "$HOME/Applications/Obsidian.app" "/Applications/Obsidian.app"; do
    if [ -d "$p" ]; then obsidian_app="$p"; break; fi
  done
  if [ -n "$obsidian_app" ]; then
    skip "Obsidian app found at $obsidian_app"
  elif command -v brew &>/dev/null; then
    info "Installing Obsidian via Homebrew cask..."
    brew install --cask obsidian
    success "Obsidian app installed!"
  else
    err "Obsidian app not found and Homebrew unavailable — run the macOS dev setup first"
    exit 1
  fi

  if [ -d "$VAULT_PATH" ] && [ -n "$(ls -A "$VAULT_PATH" 2>/dev/null)" ]; then
    skip "Vault already present at $VAULT_PATH"
    manual_open="Open folder as vault → $VAULT_PATH"
  else
    info "No vault at $VAULT_PATH yet — Obsidian will create it:"
    manual_open="Create new vault → name: obsidian-notes, location: $HOME/repositories"
  fi

  warn "Don't run headless 'ob sync' on this Mac — the app owns sync here"
  echo ""
  echo -e "  ${bold}${rose}📝 Manual steps in the Obsidian app:${reset}"
  echo -e "  ${lilac}🌷${reset} Open Obsidian → ${bold}${manual_open}${reset}"
  echo -e "  ${purple}🌷${reset} Settings → ${bold}Sync${reset} → log in with your Obsidian account"
  echo -e "  ${periwinkle}🌷${reset} Connect remote vault ${bold}notes${reset} to the local vault (it merges + downloads)"
  echo ""
  success "macOS syncs through the Obsidian app 🎀"
  exit 0
fi

# ============================================================
# Linux — headless sync via ob + systemd user service
# ============================================================

if [ "$OS" != "Linux" ]; then
  err "Unsupported platform: $OS (this script supports Linux and macOS)"
  exit 1
fi

step "📓 Obsidian sync (Linux — headless)"

# --- ob CLI ---

resolve_ob() {
  if command -v ob &>/dev/null; then
    command -v ob
  elif [ -x "$HOME/.nodenv/shims/ob" ]; then
    echo "$HOME/.nodenv/shims/ob"
  fi
}

OB_BIN="$(resolve_ob || true)"
if [ -z "$OB_BIN" ]; then
  if command -v npm &>/dev/null; then
    info "Installing obsidian-headless via npm..."
    npm install -g obsidian-headless
    if [ -x "$HOME/.nodenv/bin/nodenv" ]; then
      "$HOME/.nodenv/bin/nodenv" rehash
    fi
    OB_BIN="$(resolve_ob || true)"
  fi
fi
if [ -z "$OB_BIN" ]; then
  err "ob CLI not found — run the dev setup script (npm globals) first"
  exit 1
fi
skip "ob CLI at $OB_BIN"

# --- Obsidian account login ---

if [ -s "$HOME/.config/obsidian-headless/auth_token" ]; then
  # </dev/null: if the token were stale and ob tried to prompt, EOF
  # makes it bail instead of hanging in the capture below.
  login_out="$("$OB_BIN" login </dev/null 2>&1 || true)"
else
  login_out=""
fi

if echo "$login_out" | grep -q "Logged in as"; then
  skip "$(echo "$login_out" | head -1)"
else
  warn "Not logged in to Obsidian (required for Sync)."
  prompt "Run 'ob login' now? [Y/n]: "
  read login_answer
  if [[ ! "$login_answer" =~ ^[Nn] ]]; then
    "$OB_BIN" login
  else
    err "Login is required — run 'ob login', then re-run this script"
    exit 1
  fi
fi

# --- Vault + sync configuration ---

mkdir -p "$VAULT_PATH"

sync_out="$("$OB_BIN" sync-status --path "$VAULT_PATH" 2>&1 || true)"
if ! echo "$sync_out" | grep -q "No sync configuration"; then
  skip "Sync already configured for $VAULT_PATH"
  echo "$sync_out" | while read -r line; do
    echo -e "  ${dim}${lavender}$line${reset}"
  done
else
  prompt "Remote Obsidian Sync vault [notes]: "
  read remote_vault
  remote_vault="${remote_vault:-notes}"
  info "Linking $VAULT_PATH to remote vault '$remote_vault'..."
  info "You may be prompted for the vault's sync encryption password 💫"
  "$OB_BIN" sync-setup \
    --vault "$remote_vault" \
    --path "$VAULT_PATH" \
    --device-name "$(hostname) ($(uname))"
  success "Sync configured!"

  info "Initial pull (one-time sync, populates the vault)..."
  "$OB_BIN" sync --path "$VAULT_PATH"
  success "Vault synced!"
fi

# --- Linger (service runs at boot, no login session needed) ---

if loginctl show-user "$USER" --property=Linger 2>/dev/null | grep -q "^Linger=yes"; then
  skip "Linger already enabled for $USER"
else
  info "Enabling linger so sync runs at boot without a login session (needs sudo)..."
  sudo loginctl enable-linger "$USER"
  success "Linger enabled!"
fi

# --- systemd user unit (symlinked from dotfiles) ---

if [ ! -f "$UNIT_SRC" ]; then
  err "Unit file missing from dotfiles: $UNIT_SRC"
  exit 1
fi

unit_changed=false
if [ -L "$UNIT_DST" ] && [ "$(readlink "$UNIT_DST")" = "$UNIT_SRC" ]; then
  skip "Unit already symlinked from dotfiles"
else
  mkdir -p "$(dirname "$UNIT_DST")"
  rm -rf "$UNIT_DST"
  ln -s "$UNIT_SRC" "$UNIT_DST"
  link "$UNIT_DST" "$UNIT_SRC"
  unit_changed=true
fi

# --- Start the service ---

systemctl --user daemon-reload
systemctl --user enable "$SERVICE" >/dev/null 2>&1

if systemctl --user is-active --quiet "$SERVICE"; then
  if [ "$unit_changed" = true ]; then
    systemctl --user restart "$SERVICE"
    success "Service restarted with updated unit"
  else
    skip "Service already running"
  fi
else
  systemctl --user start "$SERVICE"
  success "Service started!"
fi

echo ""
info "Status:  ${bold}systemctl --user status $SERVICE${reset}"
info "Logs:    ${bold}journalctl --user -u $SERVICE -f${reset}"
success "Obsidian sync is running — notes stay in sync at $VAULT_PATH 🪄"
