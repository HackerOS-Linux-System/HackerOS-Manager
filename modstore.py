from __future__ import annotations

import time
from pathlib import Path

from storage import JsonStore


class ModStore:
    def __init__(self, data_dir: Path, log=print) -> None:
        self.store = JsonStore(Path(data_dir) / "moderation.json",
                               lambda: {"next_id": 1, "warnings": {}, "ai_blocked": {}}, log)

    # ----- ostrzeżenia (guild_id -> user_id -> lista) -----

    def add_warning(self, guild_id: int, user_id: int, mod_id: int, reason: str) -> dict:
        with self.store.edit() as d:
            wid = d["next_id"]
            d["next_id"] = wid + 1
            rec = {"id": wid, "mod": mod_id, "reason": reason, "ts": int(time.time())}
            d["warnings"].setdefault(str(guild_id), {}).setdefault(str(user_id), []).append(rec)
            return dict(rec)

    def warnings(self, guild_id: int, user_id: int) -> list[dict]:
        return [dict(w) for w in self.store.read()["warnings"].get(str(guild_id), {}).get(str(user_id), [])]

    def delete_warning(self, guild_id: int, warning_id: int) -> bool:
        with self.store.edit() as d:
            for uid, lst in d["warnings"].get(str(guild_id), {}).items():
                for w in lst:
                    if w["id"] == warning_id:
                        lst.remove(w)
                        return True
        return False

    def clear_warnings(self, guild_id: int, user_id: int) -> int:
        with self.store.edit() as d:
            return len(d["warnings"].get(str(guild_id), {}).pop(str(user_id), []))

    # ----- blokada AI -----

    def block_ai(self, user_id: int, mod_id: int, reason: str) -> None:
        with self.store.edit() as d:
            d["ai_blocked"][str(user_id)] = {"by": mod_id, "reason": reason, "ts": int(time.time())}

    def unblock_ai(self, user_id: int) -> bool:
        with self.store.edit() as d:
            return d["ai_blocked"].pop(str(user_id), None) is not None

    def ai_block(self, user_id: int) -> dict | None:
        rec = self.store.read()["ai_blocked"].get(str(user_id))
        return dict(rec) if rec else None
