"""Log a Telegram account in by QR and store its session in the tgvault (never on disk in clear).

Usage (from the telegram-mcp checkout, so its environment and .env are used):
    uv --directory /path/to/telegram-mcp run /path/to/telegram-mcp-vault/add_account.py <name>
    uv --directory /path/to/telegram-mcp run /path/to/telegram-mcp-vault/add_account.py --remove <name>

Scan the QR in Telegram: Settings > Devices > Link Desktop Device. Saving asks for Touch ID.
The new session shows in Telegram's device list as "telegram-mcp vault".
Restart the vault server (or wait for it to relock) to load the new account.
"""
import asyncio
import io
import json
import os
import subprocess
import sys

import qrcode
from dotenv import dotenv_values
from telethon import TelegramClient
from telethon.errors import SessionPasswordNeededError
from telethon.sessions import StringSession

HERE = os.path.abspath(os.environ.get("TELEGRAM_MCP_DIR", os.getcwd()))
VAULT_DIR = os.environ.get("TGVAULT_DIR", os.path.expanduser("~/.local/share/tgvault"))
TGVAULT = os.path.join(VAULT_DIR, "tgvault")
SEALED = os.path.join(VAULT_DIR, "sessions.sealed")


def store(patch: dict, reason: str) -> None:
    r = subprocess.run([TGVAULT, "update", SEALED, reason], input=json.dumps(patch).encode())
    if r.returncode != 0:
        sys.exit(f"vault update failed (rc={r.returncode})")


async def login(name: str) -> None:
    env = dotenv_values(os.path.join(HERE, ".env"))
    api_id = int(os.environ.get("TELEGRAM_API_ID") or env["TELEGRAM_API_ID"])
    api_hash = os.environ.get("TELEGRAM_API_HASH") or env["TELEGRAM_API_HASH"]
    client = TelegramClient(StringSession(), api_id, api_hash,
                            device_model="telegram-mcp vault", app_version="tgvault 1")
    await client.connect()
    qr = await client.qr_login()
    while True:
        buf = io.StringIO()
        q = qrcode.QRCode(border=1)
        q.add_data(qr.url)
        q.make(fit=True)
        q.print_ascii(out=buf, invert=True)
        print(buf.getvalue())
        print("Telegram > Settings > Devices > Link Desktop Device, scan the code above.")
        try:
            await qr.wait(timeout=60)
            break
        except asyncio.TimeoutError:
            print("Expired, new code:")
            await qr.recreate()
        except SessionPasswordNeededError:
            import getpass
            await client.sign_in(password=getpass.getpass("2FA password (not shown): "))
            break
    me = await client.get_me()
    session = client.session.save()
    await client.disconnect()
    store({name.lower(): session}, f"store Telegram account {name} in the vault")
    session = None
    print(f"OK: @{me.username} (id {me.id}) stored in the vault as '{name.lower()}'.")


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--remove":
        store({sys.argv[2].lower(): None}, f"remove Telegram account {sys.argv[2]} from the vault")
    elif len(sys.argv) == 2 and not sys.argv[1].startswith("-"):
        asyncio.run(login(sys.argv[1]))
    else:
        sys.exit(__doc__)
