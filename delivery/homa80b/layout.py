"""Install the private placement by fingerprint; the setup code decrypts only the layout."""
import base64
import binascii
import getpass
import hashlib
import os
import re
import sys
import tempfile
import zipfile
from pathlib import Path

from Cryptodome.Cipher import AES


DIGEST = "4cade442ec482f3a8ebab0cf9db79682ee3fe6a0264aeac1e9cf354d3c34eb09"
SIZE = 37376


def valid(raw):
    return len(raw) == SIZE and hashlib.sha256(raw).hexdigest() == DIGEST


def from_local(file):
    if file.name == "placement.json" and file.stat().st_size == SIZE:
        return file.read_bytes()
    if file.name == "Homa-Batch2-3071-3150.zip":
        with zipfile.ZipFile(file) as bundle:
            entry = bundle.getinfo("homa80b/placement.json")
            if entry.file_size == SIZE:
                return bundle.read(entry)
    return b""


def unlock(token, encoded):
    if not re.fullmatch(r"[a-zA-Z0-9_-]{43}", token):
        raise ValueError("Invalid layout setup code.")
    key = base64.b64decode(token + "=", altchars=b"-_", validate=True)
    pack = base64.b64decode(encoded.strip(), validate=True)
    if len(pack) != 12 + 16 + SIZE:
        raise ValueError("Invalid encrypted layout length.")
    cipher = AES.new(key, AES.MODE_GCM, nonce=pack[:12])
    cipher.update(b"homa80b-placement-v1:" + DIGEST.encode())
    return cipher.decrypt_and_verify(pack[28:], pack[12:28])


def main():
    directory = Path(__file__).resolve().parent
    target = directory / "placement.json"
    if target.exists():
        if target.is_symlink() or not valid(from_local(target)):
            raise ValueError("Existing local placement does not match the approved layout.")
        print("Verified local placement file.")
        return
    raw = None
    for name in sys.argv[1:]:
        file = Path(name)
        if file.is_file():
            candidate = from_local(file)
            if valid(candidate):
                raw = candidate
                break
    if raw is None:
        if not sys.stdin.isatty():
            raise ValueError("Open an interactive terminal for the layout setup code.")
        token = getpass.getpass("Layout setup code (hidden): ").strip()
        try:
            raw = unlock(token,(directory / "placement.enc.b64").read_bytes())
        except (ValueError,binascii.Error) as exc:
            raise ValueError("Could not unlock this layout. Check the layout setup code.") from exc
    if not valid(raw):
        raise ValueError("Placement fingerprint mismatch.")
    with tempfile.NamedTemporaryFile(dir=directory,delete=False) as temp:
        path = Path(temp.name)
        try:
            temp.write(raw)
            temp.flush()
            os.fsync(temp.fileno())
            try:
                os.link(path,target)
            except FileExistsError:
                if target.is_symlink() or not valid(from_local(target)):
                    raise ValueError("Different concurrent placement file.")
        finally:
            path.unlink(missing_ok=True)
    print("Verified 80-wallet placement file.")


if __name__ == "__main__":
    try:
        main()
    except (ValueError,OSError,zipfile.BadZipFile,KeyError) as exc:
        raise SystemExit(f"Could not set up placement: {exc}")
