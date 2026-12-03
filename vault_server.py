"""telegram-mcp behind a Touch ID lock, served once over local HTTP.

- Session strings live only in the AES-GCM vault (tgvault); .env keeps API id/hash.
- Starts LOCKED: no Telegram connection at all. The first tool call (or vault_unlock)
  asks for Touch ID, then connects the accounts for UNLOCK_HOURS (default 8).
- When the time is up the clients are disconnected and forgotten.
- Every delete_* tool asks for Touch ID again, even while unlocked.
- Listens on 127.0.0.1 only and requires the bearer token from TOKEN_FILE.

Run from the telegram-mcp checkout (uv picks up its environment):
    uv --directory /path/to/telegram-mcp run /path/to/telegram-mcp-vault/vault_server.py
TELEGRAM_MCP_DIR overrides the checkout location (default: the current directory).
"""

from __future__ import annotations

import asyncio
import hmac
import json
import os
import sys
import time

HOME = os.path.expanduser("~")
VAULT_DIR = os.environ.get("TGVAULT_DIR", os.path.join(HOME, ".local/share/tgvault"))
TGVAULT = os.path.join(VAULT_DIR, "tgvault")
SEALED = os.path.join(VAULT_DIR, "sessions.sealed")
TOKEN_FILE = os.path.join(VAULT_DIR, "http-token")
HOST = "127.0.0.1"
PORT = int(os.environ.get("TGVAULT_PORT", "8765"))
UNLOCK_SECONDS = float(os.environ.get("TGVAULT_UNLOCK_HOURS", "8")) * 3600
CONFIRM_PREFIXES = ("delete_",)
TOUCH_TIMEOUT = 130

# Never take sessions from the environment or .env: only from the vault.
for k in list(os.environ):
    if k.startswith(("TELEGRAM_SESSION_STRING", "TELEGRAM_SESSION_NAME")):
        del os.environ[k]


def _placeholder_session() -> str:
    # runtime.py exits at import time when no account is configured; give it a
    # syntactically valid dummy that is removed (never connected) right after import.
    from telethon.crypto import AuthKey
    from telethon.sessions import StringSession

    s = StringSession()
    s.set_dc(2, "127.0.0.1", 1)
    s.auth_key = AuthKey(bytes(256))
    return s.save()


os.environ["TELEGRAM_SESSION_STRING___VAULT_PLACEHOLDER"] = _placeholder_session()
TELEGRAM_MCP_DIR = os.path.abspath(os.environ.get("TELEGRAM_MCP_DIR", os.getcwd()))
sys.path.insert(0, TELEGRAM_MCP_DIR)

from dotenv import dotenv_values  # noqa: E402

for k, v in dotenv_values(os.path.join(TELEGRAM_MCP_DIR, ".env")).items():
    if v and k.startswith(("TELEGRAM_SESSION_STRING", "TELEGRAM_SESSION_NAME")) \
            and os.environ.get("TGVAULT_TEST_IGNORE_ENV") != "1":
        raise SystemExit(f"{k} is still in .env — move it into the vault first")

from telegram_mcp import runtime  # noqa: E402
import telegram_mcp.tools  # noqa: E402,F401  (registers tools)
from telethon.sessions import StringSession  # noqa: E402
from mcp.types import CallToolRequest, CallToolResult, ServerResult, TextContent  # noqa: E402

del os.environ["TELEGRAM_SESSION_STRING___VAULT_PLACEHOLDER"]
runtime.clients.clear()  # the dict object is shared with every tool module: mutate, never rebind

mcp = runtime.mcp
log = runtime.logging.getLogger("tgvault")


def say(msg: str) -> None:
    print(time.strftime("%Y-%m-%d %H:%M:%S ") + msg, file=sys.stderr, flush=True)


class Vault:
    def __init__(self) -> None:
        self.until = 0.0
        self.lock = asyncio.Lock()

    @property
    def unlocked(self) -> bool:
        return bool(runtime.clients) and time.time() < self.until

    async def _tgvault(self, *args: str) -> tuple[int, bytes, str]:
        p = await asyncio.create_subprocess_exec(
            TGVAULT, *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
        )
        try:
            out, err = await asyncio.wait_for(p.communicate(), TOUCH_TIMEOUT)
        except asyncio.TimeoutError:
            p.kill()
            return 2, b"", "timeout"
        return p.returncode, out, err.decode(errors="replace").strip()

    async def unlock(self, why: str) -> str | None:
        """Returns None on success, else a reason."""
        async with self.lock:
            if self.unlocked:
                return None
            hours = UNLOCK_SECONDS / 3600
            rc, out, err = await self._tgvault(
                "unlock", SEALED, f"unlock Telegram MCP for {hours:g} h ({why})"
            )
            if rc != 0:
                say(f"unlock refused: rc={rc} {err}")
                return f"Touch ID not confirmed ({err or rc})"
            sessions: dict[str, str] = json.loads(out)
            out = b""
            if not sessions:
                return "the vault holds no accounts"
            ok, bad = {}, []
            for label, s in sessions.items():
                label, cl = label.lower(), None
                try:
                    cl = runtime._build_client(StringSession(s), label)
                    await cl.connect()
                    if not await cl.is_user_authorized():
                        raise RuntimeError("not authorized")
                    await cl.get_dialogs()  # warm entity cache, as runner.py does
                    ok[label] = cl
                except Exception as e:  # keep the other accounts working
                    bad.append(f"{label}: {type(e).__name__}")
                    try:
                        if cl is not None:
                            await cl.disconnect()
                    except Exception:
                        pass
            sessions.clear()
            if not ok:
                return "no account connected: " + "; ".join(bad)
            runtime.clients.update(ok)
            self.until = time.time() + UNLOCK_SECONDS
            say(f"unlocked: {', '.join(ok)} until {time.strftime('%H:%M', time.localtime(self.until))}"
                + (f"; failed: {'; '.join(bad)}" if bad else ""))
            return None

    async def relock(self, reason: str) -> None:
        async with self.lock:
            cls = list(runtime.clients.values())
            runtime.clients.clear()
            runtime._last_conn_verified.clear()
            self.until = 0.0
            await asyncio.gather(*(c.disconnect() for c in cls), return_exceptions=True)
            if cls:
                say(f"locked ({reason})")

    async def confirm(self, reason: str) -> str | None:
        rc, _, err = await self._tgvault("confirm", reason)
        return None if rc == 0 else f"Touch ID not confirmed ({err or rc})"

    async def watchdog(self) -> None:
        while True:
            await asyncio.sleep(30)
            if runtime.clients and time.time() >= self.until:
                await self.relock("unlock period expired")


vault = Vault()


@mcp.tool()
async def vault_status() -> str:
    """Telegram MCP lock state: locked/unlocked, accounts, when it locks again."""
    if not vault.unlocked:
        return "locked (the next Telegram tool call asks for Touch ID on the Mac)"
    left = int(vault.until - time.time())
    return (f"unlocked: {', '.join(runtime.clients)}; locks at "
            f"{time.strftime('%H:%M', time.localtime(vault.until))} (in {left // 3600}h{left % 3600 // 60:02d}m)")


@mcp.tool()
async def vault_lock() -> str:
    """Lock Telegram MCP now: disconnect all accounts and forget the keys."""
    await vault.relock("vault_lock tool")
    return "locked"


@mcp.tool()
async def vault_unlock() -> str:
    """Ask for Touch ID on the Mac and connect the Telegram accounts for the unlock period."""
    err = await vault.unlock("vault_unlock")
    return f"error: {err}" if err else await vault_status()


_OWN_TOOLS = {"vault_status", "vault_lock", "vault_unlock"}


def _short_args(args: dict) -> str:
    parts = []
    for k, v in (args or {}).items():
        s = str(v)
        parts.append(f"{k}={s[:40] + '…' if len(s) > 40 else s}")
    return ", ".join(parts)[:200]


def _error(text: str) -> ServerResult:
    return ServerResult(CallToolResult(content=[TextContent(type="text", text=text)], isError=True))


def _install_gate() -> None:
    inner = mcp._mcp_server.request_handlers[CallToolRequest]

    async def gated(req: CallToolRequest):
        name = req.params.name
        args = req.params.arguments or {}
        if name not in _OWN_TOOLS:
            if not vault.unlocked:
                if runtime.clients:
                    await vault.relock("unlock period expired")
                err = await vault.unlock(f"call {name}")
                if err:
                    return _error(f"Telegram MCP is locked: {err}. Confirm Touch ID on the Mac and retry.")
            if name.startswith(CONFIRM_PREFIXES):
                err = await vault.confirm(f"Telegram: {name} ({_short_args(args)})")
                if err:
                    say(f"refused {name}: {err}")
                    return _error(f"Deletion not confirmed: {err}. Nothing was deleted.")
                say(f"confirmed {name} ({_short_args(args)})")
        return await inner(req)

    mcp._mcp_server.request_handlers[CallToolRequest] = gated


_install_gate()


def _auth_middleware(app, token: bytes):
    async def wrapped(scope, receive, send):
        if scope["type"] == "http":
            got = dict(scope.get("headers") or []).get(b"authorization", b"")
            if not hmac.compare_digest(got, b"Bearer " + token):
                await send({"type": "http.response.start", "status": 401,
                            "headers": [(b"content-type", b"text/plain")]})
                await send({"type": "http.response.body", "body": b"unauthorized"})
                return
        await app(scope, receive, send)

    return wrapped


async def amain() -> None:
    import uvicorn

    token = open(TOKEN_FILE, "rb").read().strip()
    if len(token) < 32:
        raise SystemExit("token file too short")
    mcp.settings.host, mcp.settings.port = HOST, PORT
    app = _auth_middleware(mcp.streamable_http_app(), token)
    server = uvicorn.Server(uvicorn.Config(app, host=HOST, port=PORT, log_level="warning", lifespan="on"))
    asyncio.create_task(vault.watchdog())
    say(f"telegram-mcp vault listening on http://{HOST}:{PORT}/mcp (locked)")
    try:
        await server.serve()
    finally:
        await vault.relock("shutdown")


if __name__ == "__main__":
    runtime._configure_allowed_roots_from_cli(sys.argv[1:])
    asyncio.run(amain())
