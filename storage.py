from __future__ import annotations

import contextlib
import json
import os
import threading
import time
from pathlib import Path
from typing import Callable, Iterator


class JsonStore:
    def __init__(self, path: Path, default: Callable[[], dict], log: Callable[[str], None] = print) -> None:
        self.path, self._default, self.log = Path(path), default, log
        self._lock = threading.RLock()
        self._data: dict | None = None

    def _load(self) -> dict:
        if self._data is not None:
            return self._data
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError("oczekiwano obiektu JSON")
        except FileNotFoundError:
            data = self._default()
        except (OSError, ValueError) as e:                       # uszkodzony plik: zachowaj kopię i zacznij od nowa
            bad = self.path.with_name(f"{self.path.name}.corrupt-{int(time.time())}")
            try:
                os.replace(self.path, bad)
            except OSError:
                pass
            self.log(f"magazyn {self.path.name}: plik uszkodzony ({e}) - kopia: {bad.name}, zaczynam od pustego")
            data = self._default()
        for k, v in self._default().items():                     # uzupełnij brakujące klucze po aktualizacji bota
            data.setdefault(k, v)
        self._data = data
        return data

    def read(self) -> dict:
        with self._lock:
            return self._load()

    @contextlib.contextmanager
    def edit(self) -> Iterator[dict]:
        """`with store.edit() as d:` - zmiany zapisywane atomowo po wyjściu z bloku (bez wyjątku)."""
        with self._lock:
            data = self._load()
            yield data
            self._save(data)

    def _save(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)   # sekrety: tylko właściciel
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.path)
