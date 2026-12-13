from __future__ import annotations

import threading
from collections import deque
from datetime import datetime
from typing import Callable

import discord

from dc_common import chunk_lines, clip

CODE_LIMIT = 1900          # miejsce na ``` ... ``` w wiadomości 2000 znaków
LINE_LIMIT = 500


class LogMirror:
    def __init__(self, base_log: Callable[[str], None], maxlen: int = 1000) -> None:
        self._base = base_log                      # oryginalne core.log (konsola)
        self._buf: deque[str] = deque(maxlen=maxlen)
        self._lock = threading.Lock()
        self.dropped = 0

    # ----- zapis (dowolny wątek) -----

    def log(self, msg: str) -> None:
        """Konsola + kanał logów."""
        self._base(msg)
        stamp = datetime.now().strftime("%H:%M:%S")
        for line in str(msg).splitlines() or [""]:
            with self._lock:
                if len(self._buf) == self._buf.maxlen:
                    self.dropped += 1
                self._buf.append(f"{stamp} {clip(line.replace('```', '´´´'), LINE_LIMIT)}")

    def quiet(self, msg: str) -> None:
        """Tylko konsola (np. 'wszystko aktualne', błędy samego mirrora)."""
        self._base(msg)

    # ----- odczyt (pętla Discorda) -----

    def pending(self) -> int:
        with self._lock:
            return len(self._buf)

    def _take(self) -> list[str]:
        with self._lock:
            lines = list(self._buf)
            self._buf.clear()
            dropped, self.dropped = self.dropped, 0
        if dropped:
            lines.insert(0, f"{datetime.now():%H:%M:%S} … pominięto {dropped} najstarszych linii (bufor pełny)")
        return lines

    def _put_back(self, lines: list[str]) -> None:
        with self._lock:
            for line in reversed(lines):
                if len(self._buf) == self._buf.maxlen:
                    self.dropped += 1
                    continue
                self._buf.appendleft(line)

    async def flush(self, channels: list[discord.TextChannel]) -> int:
        """Wysyła zbuforowane linie do kanałów logów. Zwraca liczbę wysłanych linii.

        Gdy żaden kanał nie przyjmie wiadomości, linie wracają do bufora."""
        if not channels:
            return 0
        lines = self._take()
        if not lines:
            return 0
        chunks = chunk_lines(lines, CODE_LIMIT)
        delivered = False
        for ch in channels:
            try:
                for chunk in chunks:
                    await ch.send(f"```\n{chunk}\n```", allowed_mentions=discord.AllowedMentions.none())
                delivered = True
            except discord.HTTPException as e:
                self.quiet(f"manager-logs: nie udało się wysłać logów do #{ch.name}: {e}")
        if not delivered:
            self._put_back(lines)
            return 0
        return len(lines)
