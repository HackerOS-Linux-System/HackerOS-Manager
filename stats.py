from __future__ import annotations

import discord

from dc_common import find_category, missing_permissions

STAT_KEYS = ("members", "online", "boosts", "release", "editions", "docs")

STAT_LABELS = {
    "pl": {
        "members": ("👥", "Członkowie"),
        "online": ("🟢", "Online"),
        "boosts": ("💎", "Boosty"),
        "release": ("🚀", "Najnowsze wydanie"),
        "editions": ("🖥️", "Edycje HackerOS"),
        "docs": ("📚", "Strony dokumentacji"),
    },
    "en": {
        "members": ("👥", "Members"),
        "online": ("🟢", "Online"),
        "boosts": ("💎", "Boosts"),
        "release": ("🚀", "Latest release"),
        "editions": ("🖥️", "HackerOS editions"),
        "docs": ("📚", "Documentation pages"),
    },
}


def stat_prefix(key: str, lang: str) -> str:
    emoji, label = STAT_LABELS.get(lang, STAT_LABELS["en"])[key]
    return f"{emoji} {label}:"


def stat_name(key: str, value: str, lang: str) -> str:
    return f"{stat_prefix(key, lang)} {value}"[:100]            # limit Discorda: 100 znaków


def compute_values(member_count: int | None, online: int | None, boosts: int | None,
                   facts: dict | None) -> dict[str, str]:
    """Wartości statystyk, które da się teraz ustalić (brakujące są pomijane, nie zerowane)."""
    out: dict[str, str] = {}
    if member_count:
        out["members"] = str(member_count)
    if online is not None:
        out["online"] = str(online)
    if boosts is not None:
        out["boosts"] = str(boosts)
    facts = facts or {}
    if facts.get("release"):
        out["release"] = str(facts["release"])
    if facts.get("editions"):
        out["editions"] = str(facts["editions"])
    if facts.get("docs"):
        out["docs"] = str(facts["docs"])
    return out


def find_stat_channels(category: discord.CategoryChannel) -> dict[str, discord.VoiceChannel]:
    """Istniejące kanały statystyk w kategorii (rozpoznane po prefiksie w dowolnym języku)."""
    found: dict[str, discord.VoiceChannel] = {}
    for ch in category.voice_channels:
        name = ch.name.casefold()
        for key in STAT_KEYS:
            if key in found:
                continue
            if any(name.startswith(stat_prefix(key, lang).casefold()) for lang in STAT_LABELS):
                found[key] = ch
                break
    return found


class StatsService:
    NEED = ("view_channel", "manage_channels", "connect")

    def __init__(self, dcfg, log, quiet=None) -> None:
        self.d, self.log = dcfg, log
        self.quiet = quiet or log

    def category(self, guild: discord.Guild) -> discord.CategoryChannel | None:
        return find_category(guild, self.d.info_category)

    async def update(self, guild: discord.Guild, values: dict[str, str]) -> tuple[int, int]:
        """Tworzy brakujące i przemianowuje zmienione kanały. Zwraca (utworzone, przemianowane)."""
        cat = self.category(guild)
        if cat is None:
            raise LookupError(f"brak kategorii '{self.d.info_category}'")
        miss = missing_permissions(cat, guild.me, self.NEED)
        if miss:
            raise PermissionError(f"w kategorii '{cat.name}' botowi brakuje: {', '.join(miss)}")

        existing = find_stat_channels(cat)
        created = renamed = 0
        for key in STAT_KEYS:
            if key not in values:
                continue
            want = stat_name(key, values[key], self.d.lang)
            ch = existing.get(key)
            if ch is None:
                overwrites = {
                    guild.default_role: discord.PermissionOverwrite(view_channel=True, connect=False),
                    guild.me: discord.PermissionOverwrite(view_channel=True, connect=True, manage_channels=True),
                }
                await guild.create_voice_channel(name=want, category=cat, overwrites=overwrites,
                                                 reason="HackerOS-Manager: kanał statystyk")
                created += 1
                self.log(f"[{guild.name}] 📊 utworzono kanał statystyk: {want}")
            elif ch.name != want:
                await ch.edit(name=want, reason="HackerOS-Manager: aktualizacja statystyk")
                renamed += 1
                self.quiet(f"[{guild.name}] 📊 statystyki: {ch.name} -> {want}")
        return created, renamed
