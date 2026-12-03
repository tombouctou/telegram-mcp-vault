#!/bin/bash
# Install telegram-mcp-vault for the current macOS user.
#
#   ./install.sh /path/to/telegram-mcp [--port 8765] [--rebuild] [--register-claude]
#
# - builds tgvault into ~/.local/share/tgvault (only if missing, or with --rebuild)
# - creates the keychain key and the HTTP bearer token (only if missing)
# - installs and (re)starts the LaunchAgent local.tgvault.telegram-mcp
# - with --register-claude: points Claude Code's user-scope "telegram-mcp" server at it
#
# Nothing secret is printed.
set -euo pipefail

TG_DIR=""; PORT=8765; REBUILD=0; REGISTER=0
while [ $# -gt 0 ]; do
  case "$1" in
    --port) PORT="$2"; shift 2 ;;
    --rebuild) REBUILD=1; shift ;;
    --register-claude) REGISTER=1; shift ;;
    -*) echo "unknown option $1" >&2; exit 64 ;;
    *) TG_DIR="$(cd "$1" && pwd)"; shift ;;
  esac
done
[ -n "$TG_DIR" ] && [ -f "$TG_DIR/main.py" ] || { echo "usage: $0 /path/to/telegram-mcp [--port N] [--rebuild] [--register-claude]" >&2; exit 64; }

HERE="$(cd "$(dirname "$0")" && pwd)"
VD="${TGVAULT_DIR:-$HOME/.local/share/tgvault}"
UV="$(command -v uv)"; [ -n "$UV" ] || { echo "uv not found" >&2; exit 1; }
LABEL=local.tgvault.telegram-mcp
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
umask 077
mkdir -p "$VD"; chmod 700 "$VD"

if [ ! -x "$VD/tgvault" ] || [ $REBUILD = 1 ]; then
  echo "building tgvault…"
  swiftc -O -o "$VD/tgvault" "$HERE/tgvault.swift" 2>&1 | grep -v -e deprecated -e '^ *[0-9]* |' -e '^ *|' -e '^$' || true
  [ $REBUILD = 1 ] && echo "NOTE: a rebuilt binary is a new program for the keychain ACL: the first unlock asks for your login password (choose Always Allow)."
fi

if ! security find-generic-password -s tgvault -a master >/dev/null 2>&1; then
  "$VD/tgvault" init
fi

[ -s "$VD/http-token" ] || python3 -c 'import secrets;print(secrets.token_urlsafe(32))' > "$VD/http-token"
chmod 600 "$VD/http-token"

umask 022
mkdir -p "$HOME/Library/LaunchAgents" "$HOME/Library/Logs"
sed -e "s#@UV@#$UV#g" -e "s#@TG_DIR@#$TG_DIR#g" -e "s#@SERVER@#$HERE/vault_server.py#g" \
    -e "s#@PORT@#$PORT#g" -e "s#@LOG@#$HOME/Library/Logs/tgvault.log#g" \
    "$HERE/local.tgvault.telegram-mcp.plist.in" > "$PLIST"
plutil -lint "$PLIST" >/dev/null
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
for _ in $(seq 1 20); do launchctl print "gui/$(id -u)/$LABEL" >/dev/null 2>&1 || break; sleep 0.5; done
launchctl bootstrap "gui/$(id -u)" "$PLIST"
echo "service $LABEL started: http://127.0.0.1:$PORT/mcp (locked); log ~/Library/Logs/tgvault.log"

if [ $REGISTER = 1 ]; then
  claude mcp remove telegram-mcp -s user >/dev/null 2>&1 || true
  python3 -c 'import json,sys;print(json.dumps({"type":"http","url":"http://127.0.0.1:%s/mcp"%sys.argv[1],"headers":{"Authorization":"Bearer "+open(sys.argv[2]).read().strip()}}))' "$PORT" "$VD/http-token" \
    | { read -r J; claude mcp add-json telegram-mcp "$J" -s user >/dev/null; }
  echo "Claude Code (user scope) telegram-mcp -> http://127.0.0.1:$PORT/mcp"
fi
