"""Encrypted off-site copy of the nightly backups (Milestone 6, phase 6.2).

Each `backups\\aico_<stamp>.dump` is encrypted on this PC and copied to `OFFSITE_DIR`, a folder the founder
chose that leaves the PC by itself (for example a Google Drive for desktop folder, or a USB disk). The key is
only in `.env` (`OFFSITE_KEY`); the folder's provider sees only encrypted bytes.

File format (`aico_<stamp>.dump.enc`): `AICOENC1` + 12-byte nonce + AES-256-GCM ciphertext and tag. The file
name is bound into the encryption (associated data), so a copy cannot be renamed to pass as another night.
Every copy is decrypted again and compared before it counts (a copy that does not read back is deleted).

Who runs it: the watchdog, every 5 minutes, when the newest local backup has no copy yet (app/watchdog.py).
The monthly restore test (app/backups.py) tests the newest off-site copy when this is set up, so the copy
itself is proven restorable, not only the local file.

    uv run python -m app.offsite make-key            # prints a new key for .env (keep a second copy safe)
    uv run python -m app.offsite status
    uv run python -m app.offsite sync                # copy what is missing now
    uv run python -m app.offsite decrypt --file aico_<stamp>.dump.enc --out C:\\somewhere\\aico.dump
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

MAGIC = b"AICOENC1"
NONCE = 12
SUFFIX = ".enc"
KEEP = 30           # copies kept in the off-site folder (newest first); local keeps 14 days
MAX_BYTES = 512 * 1024 * 1024  # encrypted in memory; the database dump is well under 1 MB today


class OffsiteError(RuntimeError):
    pass


def make_key() -> str:
    return base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")


def _key(raw: str) -> bytes:
    try:
        k = base64.urlsafe_b64decode(raw.strip().encode("ascii"))
    except Exception as e:  # noqa: BLE001
        raise OffsiteError("OFFSITE_KEY is not a valid key (make one with: python -m app.offsite make-key)") from e
    if len(k) != 32:
        raise OffsiteError("OFFSITE_KEY must be 32 bytes (make one with: python -m app.offsite make-key)")
    return k


def encrypt(data: bytes | bytearray | memoryview, key: str, name: str) -> bytearray:
    """Encrypt into one buffer: no second copy of the ciphertext (the project snapshot is ~140 MB)."""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    nonce = os.urandom(NONCE)
    head = len(MAGIC) + NONCE
    out = bytearray(head + len(data) + 16)
    out[:len(MAGIC)], out[len(MAGIC):head] = MAGIC, nonce
    AESGCM(_key(key)).encrypt_into(nonce, data, MAGIC + name.encode("utf-8"), memoryview(out)[head:])
    return out


def decrypt(blob: bytes | bytearray, key: str, name: str) -> bytearray:
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    if not blob.startswith(MAGIC) or len(blob) < len(MAGIC) + NONCE + 16:
        raise OffsiteError(f"{name}: not an AI Company OS encrypted backup")
    nonce = bytes(blob[len(MAGIC):len(MAGIC) + NONCE])
    body = memoryview(blob)[len(MAGIC) + NONCE:]  # a view, not a copy of the ciphertext
    out = bytearray(len(body) - 16)
    try:
        AESGCM(_key(key)).decrypt_into(nonce, body, MAGIC + name.encode("utf-8"), out)
        return out
    except InvalidTag as e:
        raise OffsiteError(f"{name}: wrong key, or the file was changed or damaged") from e


def plain_name(enc_name: str) -> str:
    return enc_name[:-len(SUFFIX)] if enc_name.endswith(SUFFIX) else enc_name


def configured(offsite_dir: Path | None, key: str) -> bool:
    return bool(offsite_dir) and bool(key)


def _copies(offsite_dir: Path) -> list[Path]:
    return sorted(offsite_dir.glob("aico_*.dump" + SUFFIX), key=lambda p: p.name)


def sync(backup_dir: Path, offsite_dir: Path, key: str, keep: int = KEEP) -> dict[str, Any]:
    """Copy every local backup that has no off-site copy yet (newest last), verify each, prune to `keep`."""
    _key(key)  # a bad key fails before anything is written
    if not offsite_dir.is_dir():
        raise OffsiteError(f"off-site folder {offsite_dir} is not there (is the drive connected / signed in?)")
    have = {plain_name(p.name) for p in _copies(offsite_dir)}
    local = {p.name: p for p in backup_dir.glob("aico_*.dump") if p.is_file()}
    wanted = sorted(have | set(local))[-keep:]  # the newest `keep` nights, wherever they are now
    copied: list[str] = []
    for name in wanted:
        if name in have or name not in local:
            continue
        src = local[name]
        data = src.read_bytes()
        if len(data) > MAX_BYTES:
            raise OffsiteError(f"{src.name} is larger than {MAX_BYTES // 2**20} MB: not copied")
        enc_name = src.name + SUFFIX
        target, tmp = offsite_dir / enc_name, offsite_dir / (enc_name + ".part")
        tmp.write_bytes(encrypt(data, key, enc_name))
        os.replace(tmp, target)
        try:
            back = decrypt(target.read_bytes(), key, enc_name)
        except OffsiteError:
            back = b""
        if hashlib.sha256(back).digest() != hashlib.sha256(data).digest():
            target.unlink(missing_ok=True)
            raise OffsiteError(f"{enc_name} did not read back the same: removed, will try again")
        copied.append(enc_name)
    pruned: list[str] = []
    copies = _copies(offsite_dir)
    for old in copies:
        if plain_name(old.name) not in wanted:
            old.unlink(missing_ok=True)
            pruned.append(old.name)
    return {"copied": copied, "pruned": pruned, "copies": len(copies) - len(pruned)}


def status(backup_dir: Path, offsite_dir: Path | None, key: str) -> dict[str, Any]:
    """`off` (not set up), `ok` (newest local backup has a copy), `behind`, or `unreachable`."""
    if not configured(offsite_dir, key):
        return {"state": "off"}
    assert offsite_dir is not None
    if not offsite_dir.is_dir():
        return {"state": "unreachable", "directory": str(offsite_dir)}
    copies = _copies(offsite_dir)
    local = sorted(p.name for p in backup_dir.glob("aico_*.dump"))
    newest = copies[-1] if copies else None
    out: dict[str, Any] = {"directory": str(offsite_dir), "copies": len(copies),
                           "newest": newest.name if newest else None,
                           "at": datetime.fromtimestamp(newest.stat().st_mtime, timezone.utc).isoformat(
                               timespec="seconds") if newest else None}
    have = {plain_name(p.name) for p in copies}
    out["state"] = "ok" if not local or local[-1] in have else "behind"
    if out["state"] == "behind":
        out["missing"] = local[-1]
    return out


def alerts(st: dict[str, Any]) -> list[dict[str, Any]]:
    if st.get("state") == "unreachable":
        return [{"code": "offsite.unreachable", "directory": st.get("directory")}]
    if st.get("state") == "behind":
        return [{"code": "offsite.behind", "missing": st.get("missing")}]
    return []


def newest_copy(offsite_dir: Path) -> Path | None:
    copies = _copies(offsite_dir)
    return copies[-1] if copies else None


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m app.offsite", description=__doc__.split("\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("make-key", help="print a new key for OFFSITE_KEY in .env")
    sub.add_parser("status")
    sub.add_parser("sync", help="copy the backups that have no off-site copy yet")
    d = sub.add_parser("decrypt", help="decrypt one copy back into a normal .dump file")
    d.add_argument("--file", required=True, help="path of the .dump.enc file")
    d.add_argument("--out", required=True, help="where to write the .dump")
    a = p.parse_args(argv)
    if a.cmd == "make-key":
        print(make_key())
        return 0
    from .config import settings
    key = settings.offsite_key.get_secret_value()
    try:
        if a.cmd == "status":
            print(json.dumps(status(settings.backup_dir, settings.offsite_dir, key), indent=2))
        elif a.cmd == "sync":
            if not configured(settings.offsite_dir, key):
                print("not set up: put OFFSITE_DIR and OFFSITE_KEY in .env")
                return 2
            print(json.dumps(sync(settings.backup_dir, settings.offsite_dir, key)))
        else:
            src = Path(a.file)
            out = Path(a.out)
            if out.exists():
                print(f"{out} already exists: not overwritten")
                return 1
            out.write_bytes(decrypt(src.read_bytes(), key, src.name))
            print(f"written {out}")
    except OffsiteError as e:
        print(str(e))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
