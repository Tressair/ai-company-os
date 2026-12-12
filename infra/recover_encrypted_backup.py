"""Verify or recover an AICOENC1 backup using an independently held key."""

import argparse
import base64
import getpass
import hashlib
import io
import json
import sys
import warnings
import zipfile
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM


MAGIC = b"AICOENC1"
MAX_BYTES = 513 * 1024 * 1024


def recover(ciphertext, filename, key):
    decoded = base64.b64decode(key.strip(), altchars=b"-_", validate=True)
    if len(decoded) != 32 or not ciphertext.startswith(MAGIC) or len(ciphertext) < 36:
        raise ValueError("Invalid archive or key format")
    plain = AESGCM(decoded).decrypt(ciphertext[8:20], ciphertext[20:], MAGIC + filename.encode("utf-8"))
    if filename.endswith(".zip.enc"):
        with zipfile.ZipFile(io.BytesIO(plain)) as archive:
            manifest = json.loads(archive.read("manifest-sha256.json"))
            names = archive.namelist()
            if len(names) != len(manifest) + 1 or set(names) != set(manifest) | {"manifest-sha256.json"}:
                raise ValueError("Archive member list mismatch")
            for name, digest in manifest.items():
                with archive.open(name) as member:
                    if hashlib.file_digest(member, "sha256").hexdigest() != digest:
                        raise ValueError("Archive member digest mismatch")
    return plain


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--out", type=Path, help="Optional new, local plaintext file")
    args = parser.parse_args()
    try:
        if args.archive.stat().st_size > MAX_BYTES:
            raise ValueError("Archive size exceeds supported maximum")
        # Refuse the fallback prompt on systems where input would be echoed.
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            key = getpass.getpass("Enter the independently stored backup key: ")
        ciphertext = args.archive.read_bytes()
        plain = recover(ciphertext, args.archive.name, key)
        del key
        if args.out:
            with args.out.open("xb") as file:
                file.write(plain)
        print("Authentication passed.")
        print("Ciphertext SHA-256:", hashlib.sha256(ciphertext).hexdigest())
        print("Plaintext SHA-256:", hashlib.sha256(plain).hexdigest())
    except Exception as error:
        print(f"Recovery check failed: {type(error).__name__}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
