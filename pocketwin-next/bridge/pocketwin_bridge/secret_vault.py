"""Encrypted-at-rest storage for the F95 session cookies.

On Windows the blob is protected with DPAPI (the same mechanism Windows uses
for its credential store), so another user account cannot read it. On other
platforms persistence is refused unless an explicit, insecure development
override is set.
"""

from __future__ import annotations

import os
from pathlib import Path

try:  # pywin32
    import win32crypt  # type: ignore
except Exception:  # pragma: no cover - non-Windows
    win32crypt = None  # type: ignore

_ENTROPY = b"PocketWinNext.F95Session.v1"


class SecretVaultError(RuntimeError):
    pass


class SecretVault:
    def __init__(self, path: Path) -> None:
        self.path = path

    def available(self) -> bool:
        return win32crypt is not None or os.environ.get("POCKETWIN_INSECURE_PLAIN") == "1"

    def save(self, data: bytes) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if win32crypt is not None:
            blob = win32crypt.CryptProtectData(data, "PocketWin F95 session", _ENTROPY, None, None, 0)
        elif os.environ.get("POCKETWIN_INSECURE_PLAIN") == "1":
            blob = b"PLAIN1\n" + data
        else:
            raise SecretVaultError(
                "No encrypted secret storage is available on this platform."
            )
        tmp = self.path.with_suffix(".tmp")
        tmp.write_bytes(blob)
        os.replace(tmp, self.path)
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass

    def load(self) -> bytes:
        if not self.path.exists():
            raise FileNotFoundError(self.path)
        blob = self.path.read_bytes()
        if win32crypt is not None and not blob.startswith(b"PLAIN1\n"):
            try:
                _description, data = win32crypt.CryptUnprotectData(blob, _ENTROPY, None, None, 0)
                return data
            except Exception as exc:
                raise SecretVaultError("Stored F95 session could not be decrypted") from exc
        if blob.startswith(b"PLAIN1\n"):
            return blob[len(b"PLAIN1\n") :]
        raise SecretVaultError("Stored F95 session uses an unsupported format")

    def exists(self) -> bool:
        return self.path.exists()
