"""Two-step sign-in codes (TOTP, RFC 6238) for the founder (Milestone 6, phase 6.6).

Standard library only: the same 6-digit, 30-second codes as Google Authenticator, Microsoft
Authenticator, 1Password and the like. Off until `FOUNDER_TOTP_SECRET` is set in `.env`; then the
dashboard sign-in needs the token **and** a current code. Required before remote access is switched on
(`REMOTE_ACCESS=true`), see docs/REMOTE_ACCESS.md.

    uv run python -m app.totp setup     # prints a new secret and the otpauth:// link for the app
    uv run python -m app.totp now       # prints the current code (to check the app shows the same)
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import struct
import sys
import time
from urllib.parse import quote

STEP = 30
DIGITS = 6
WINDOW = 1  # also accept the code just before / after (clock drift of a phone)
LAST_KEY = "auth.totp_last"  # settings row: last accepted time step (a code works once)


def new_secret() -> str:
    return base64.b32encode(os.urandom(20)).decode("ascii").rstrip("=")


def _key(secret: str) -> bytes:
    s = secret.strip().replace(" ", "").upper()
    return base64.b32decode(s + "=" * (-len(s) % 8))


def code_at(secret: str, counter: int) -> str:
    mac = hmac.new(_key(secret), struct.pack(">Q", counter), hashlib.sha1).digest()
    off = mac[-1] & 0x0F
    value = struct.unpack(">I", mac[off:off + 4])[0] & 0x7FFFFFFF
    return str(value % 10 ** DIGITS).zfill(DIGITS)


def verify(secret: str, code: str, now: float | None = None, last_counter: int | None = None) -> int | None:
    """The time step the code belongs to, or None. A step at or before `last_counter` is refused (replay)."""
    code = (code or "").strip().replace(" ", "")
    if not (code.isdigit() and len(code) == DIGITS):
        return None
    current = int((time.time() if now is None else now) // STEP)
    for counter in range(current - WINDOW, current + WINDOW + 1):
        if hmac.compare_digest(code_at(secret, counter), code):
            if last_counter is not None and counter <= last_counter:
                return None
            return counter
    return None


def uri(secret: str, account: str = "founder", issuer: str = "AI Company OS") -> str:
    return (f"otpauth://totp/{quote(issuer)}:{quote(account)}?secret={secret}&issuer={quote(issuer)}"
            f"&algorithm=SHA1&digits={DIGITS}&period={STEP}")


def main(argv: list[str]) -> int:
    cmd = argv[0] if argv else ""
    if cmd == "setup":
        s = new_secret()
        print("Add this to .env (never commit it):")
        print(f"FOUNDER_TOTP_SECRET={s}")
        print()
        print("In your authenticator app choose 'enter a setup key' and type the secret above,")
        print("or open this link on the phone:")
        print(uri(s))
        return 0
    if cmd == "now":
        from .config import settings
        s = settings.founder_totp_secret.get_secret_value()
        if not s:
            print("FOUNDER_TOTP_SECRET is not set")
            return 2
        print(code_at(s, int(time.time() // STEP)))
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
