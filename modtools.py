from __future__ import annotations

import re
from datetime import timedelta

import discord

MAX_TIMEOUT = timedelta(days=28)                               # limit Discorda
_UNIT = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}
_PART = re.compile(r"(\d+)\s*([smhdw])", re.I)


def parse_duration(text: str) -> timedelta | None:
    """'10m', '2h', '1d12h', '1w' -> timedelta (1 s ... 28 dni); niepoprawny zapis -> None."""
    text = (text or "").strip().lower().replace(" ", "")
    if not text or "".join(m.group(0) for m in _PART.finditer(text)) != text:
        return None
    seconds = sum(int(n) * _UNIT[u] for n, u in _PART.findall(text))
    if seconds < 1 or seconds > MAX_TIMEOUT.total_seconds():
        return None
    return timedelta(seconds=seconds)


def fmt_duration(td: timedelta) -> str:
    s = int(td.total_seconds())
    parts = []
    for name, size in (("d", 86400), ("h", 3600), ("m", 60), ("s", 1)):
        if s >= size:
            parts.append(f"{s // size}{name}")
            s %= size
    return " ".join(parts) or "0s"


def has_perm(member, *names: str, any_of: bool = True) -> bool:
    """Administrator ma zawsze; inaczej wymagane uprawnienia serwerowe (dowolne albo wszystkie)."""
    p = member.guild_permissions
    if p.administrator:
        return True
    flags = [bool(getattr(p, n, False)) for n in names]
    return any(flags) if any_of else all(flags)


def target_error(guild, invoker, target, me) -> str | None:
    """Tekst błędu, gdy moderator nie może wykonać akcji na `target`; None = można.

    Chroni przed: akcją na sobie, na bocie, na właścicielu serwera oraz na osobach z równą lub wyższą rolą
    (dotyczy to i moderatora, i samego bota - Discord i tak odrzuciłby takie żądanie)."""
    if target.id == invoker.id:
        return "Nie możesz wykonać tej akcji na sobie."
    if target.id == getattr(me, "id", None):
        return "Nie wykonam tej akcji na sobie."
    if target.id == getattr(guild, "owner_id", None):
        return "Nie można wykonać tej akcji na właścicielu serwera."
    if isinstance(target, discord.Member):
        if target.top_role >= me.top_role:
            return "Moja rola jest zbyt niska, żeby to zrobić (przesuń rolę bota wyżej w ustawieniach serwera)."
        if invoker.id != guild.owner_id and target.top_role >= invoker.top_role:
            return "Ta osoba ma rolę równą lub wyższą od Twojej."
    return None
