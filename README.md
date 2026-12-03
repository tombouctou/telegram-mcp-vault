# telegram-mcp-vault

A Touch ID lock and encrypted session storage for
[chigwell/telegram-mcp](https://github.com/chigwell/telegram-mcp) on macOS.

A Telegram session string *is* the account: whoever holds it can read and write as you,
with no SMS code and no 2FA password, and using it does not show up as a new login.
telegram-mcp normally keeps it in a plain `.env` and starts a separate copy for every MCP
client. This wrapper changes that:

- **Encrypted at rest.** Session strings live in one AES-256-GCM file. The key is in the
  login keychain, and its access list trusts only the `tgvault` helper: any other program
  that asks for it gets a keychain password prompt. `.env` keeps only the API id and hash.
- **Locked by default.** The server starts without connecting to Telegram. The first tool
  call asks for Touch ID (or your Mac password) and connects the accounts for 8 hours;
  then it disconnects and forgets them. `vault_lock` locks at once.
- **Deletions need a fresh Touch ID.** Every `delete_*` tool asks again, even while
  unlocked, and shows what it is about to delete. Cancel and nothing is deleted.
- **One process for all clients.** It runs once as a LaunchAgent and serves Streamable
  HTTP on `127.0.0.1` behind a bearer token, so every Claude Code (or other MCP client)
  session shares one connection per account. Several copies of one session string
  running at once from different IPs is what makes Telegram revoke it with
  `AUTH_KEY_DUPLICATED`.

## Parts

| File | What it is |
|---|---|
| `tgvault.swift` | Helper: LocalAuthentication prompt, keychain key, AES-GCM vault (`init`, `update`, `unlock`, `labels`, `confirm`) |
| `vault_server.py` | Runs telegram-mcp's tools behind the lock over local HTTP; adds `vault_status`, `vault_unlock`, `vault_lock` |
| `add_account.py` | QR login straight into the vault; the session never touches disk in clear |
| `install.sh`, `local.tgvault.telegram-mcp.plist.in` | Build, key, token, LaunchAgent, optional Claude Code registration |

## Install

Requirements: macOS with Touch ID (the Mac password works too), Xcode command line tools
(`swiftc`), [uv](https://docs.astral.sh/uv/), a working telegram-mcp checkout with
`TELEGRAM_API_ID` and `TELEGRAM_API_HASH` in its `.env`.

```bash
git clone https://github.com/tombouctou/telegram-mcp-vault
./telegram-mcp-vault/install.sh /path/to/telegram-mcp --register-claude
```

Add accounts. Scan the QR in Telegram → Settings → Devices → Link Desktop Device. The
new session is listed there as "telegram-mcp vault".

```bash
uv --directory /path/to/telegram-mcp run "$PWD/telegram-mcp-vault/add_account.py" work
uv --directory /path/to/telegram-mcp run "$PWD/telegram-mcp-vault/add_account.py" --remove work
```

Then remove every `TELEGRAM_SESSION_STRING*` line from telegram-mcp's `.env`; the server
refuses to start while one is there. Moving an old string into the vault is possible
(`tgvault update`), but a fresh QR login is better: end the old session in Telegram's
device list and the copy that sat in plain text is worthless.

## Use

Call any Telegram tool. When locked, a Touch ID prompt appears on the Mac. If nobody
confirms it within about two minutes, the call fails with "Telegram MCP is locked".

- `vault_status`: locked or unlocked, which accounts, when it locks again
- `vault_unlock`: ask for Touch ID now
- `vault_lock`: disconnect everything now

Settings (environment of the LaunchAgent): `TGVAULT_UNLOCK_HOURS` (default 8),
`TGVAULT_PORT` (default 8765), `TGVAULT_DIR` (default `~/.local/share/tgvault`),
`TELEGRAM_MCP_DIR`. Log: `~/Library/Logs/tgvault.log` (tool names and the arguments
of confirmed or refused deletions; never session data).

## Limits

- While unlocked, the session keys are in the server's memory, and any program running
  as you can call the local server if it can read the token file. The unlock period and
  the per-deletion prompt limit what that buys.
- The keychain trusts the `tgvault` binary by its code signature. Rebuilding it (an
  ad-hoc signed build changes) makes the keychain ask for your login password once;
  choose Always Allow.
- `vault_server.py` uses telegram-mcp internals (`runtime.clients`, `_build_client`, the
  MCP `CallToolRequest` handler). It was built against telegram-mcp at `cf20e55`, and those
  names are still present on its current `main`.

## License

Apache-2.0, as telegram-mcp.
