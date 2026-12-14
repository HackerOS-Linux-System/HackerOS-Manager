from __future__ import annotations

import base64
import hashlib
import os
import time
from dataclasses import dataclass
from pathlib import Path

try:
    from cryptography.fernet import Fernet, InvalidToken
except ImportError:                                              # bot działa dalej, ale bez zapisu kluczy
    Fernet = None                                                # type: ignore[assignment]
    InvalidToken = Exception                                     # type: ignore[assignment,misc]

from storage import JsonStore


class StoreError(Exception):
    pass


class SecretBox:
    """Szyfrowanie/odszyfrowanie krótkich sekretów."""

    def __init__(self, key_file: Path, env_key: str = "") -> None:
        self.error = ""
        self._fernet = None
        if Fernet is None:
            self.error = "brak biblioteki 'cryptography' (pip install cryptography)"
            return
        try:
            self._fernet = Fernet(self._key(Path(key_file), env_key.strip()))
        except OSError as e:
            self.error = f"nie można odczytać/utworzyć klucza szyfrującego: {e}"

    @staticmethod
    def _key(path: Path, env_key: str) -> bytes:
        if env_key:                                              # dowolne hasło -> poprawny klucz Fernet
            try:
                Fernet(env_key.encode())
                return env_key.encode()
            except (ValueError, TypeError):
                return base64.urlsafe_b64encode(hashlib.sha256(env_key.encode()).digest())
        if path.exists():
            return path.read_bytes().strip()
        path.parent.mkdir(parents=True, exist_ok=True)
        key = Fernet.generate_key()
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(key)
        return key

    @property
    def available(self) -> bool:
        return self._fernet is not None

    def encrypt(self, text: str) -> str:
        if self._fernet is None:
            raise StoreError(self.error or "szyfrowanie niedostępne")
        return self._fernet.encrypt(text.encode("utf-8")).decode("ascii")

    def decrypt(self, token: str) -> str | None:
        if self._fernet is None:
            return None
        try:
            return self._fernet.decrypt(token.encode("ascii")).decode("utf-8")
        except (InvalidToken, ValueError):
            return None                                          # zmieniony klucz szyfrujący = trzeba zalogować się ponownie


@dataclass
class Account:
    user_id: int
    provider: str
    model: str
    key: str
    created: float = 0.0


def mask_key(key: str) -> str:
    return "…" + key[-4:] if len(key) >= 8 else "…"


class AccountStore:
    def __init__(self, data_dir: Path, box: SecretBox, env_key: str = "", log=print) -> None:
        self.box = box
        self.store = JsonStore(Path(data_dir) / "ai_accounts.json", lambda: {"accounts": {}}, log)

    @classmethod
    def open(cls, data_dir: Path, env_key: str = "", log=print) -> "AccountStore":
        data_dir = Path(data_dir)
        return cls(data_dir, SecretBox(data_dir / "secret.key", env_key), env_key, log)

    @property
    def available(self) -> bool:
        return self.box.available

    def get(self, user_id: int) -> Account | None:
        rec = self.store.read()["accounts"].get(str(user_id))
        if not rec:
            return None
        key = self.box.decrypt(rec.get("key", ""))
        if not key:
            return None
        return Account(user_id, rec["provider"], rec.get("model", ""), key, rec.get("created", 0.0))

    def set(self, user_id: int, provider: str, key: str, model: str) -> None:
        enc = self.box.encrypt(key)                              # rzuca StoreError, gdy szyfrowanie niedostępne
        with self.store.edit() as d:
            d["accounts"][str(user_id)] = {"provider": provider, "model": model, "key": enc,
                                           "created": time.time()}

    def set_model(self, user_id: int, model: str) -> bool:
        with self.store.edit() as d:
            rec = d["accounts"].get(str(user_id))
            if not rec:
                return False
            rec["model"] = model
            return True

    def remove(self, user_id: int) -> bool:
        with self.store.edit() as d:
            return d["accounts"].pop(str(user_id), None) is not None

    def count(self) -> int:
        return len(self.store.read()["accounts"])
