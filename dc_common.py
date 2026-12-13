from __future__ import annotations

import re

import discord

BRAND_COLOR = 0x4A9EFF                      # akcent strony HackerOS
MARK = "HackerOS-Manager"
HISTORY_LIMIT = 100
MESSAGE_LIMIT = 2000                        # twardy limit Discorda na treść wiadomości


def norm(text: str) -> str:
    """'📢｜Announcements' -> 'announcements' (do dopasowania nazw z ozdobnikami)."""
    return re.sub(r"[^a-z0-9]+", "", text.casefold())


def clip(text: str, n: int) -> str:
    text = text.strip()
    if len(text) <= n:
        return text
    cut = text[: n - 1]
    i = max(cut.rfind("\n"), cut.rfind(" "))
    if i > n * 0.6:
        cut = cut[:i]
    return cut.rstrip() + "…"


def chunk_lines(lines: list[str], limit: int) -> list[str]:
    chunks, cur = [], ""
    for line in lines:
        line = clip(line, limit)
        if cur and len(cur) + 1 + len(line) > limit:
            chunks.append(cur)
            cur = line
        else:
            cur = f"{cur}\n{line}" if cur else line
    if cur:
        chunks.append(cur)
    return chunks


def find_channel(guild: discord.Guild, category: str, name: str, channel_id: int = 0,
                 log=print) -> discord.TextChannel | None:
    """Kanał po ID albo po nazwie w kategorii (odporne na emoji i ozdobniki w nazwach)."""
    if channel_id:
        ch = guild.get_channel(channel_id)
        return ch if isinstance(ch, discord.TextChannel) else None
    want, cat = norm(name), norm(category)

    def in_cat(c: discord.TextChannel) -> bool:
        return c.category is not None and cat in norm(c.category.name)

    chans = list(guild.text_channels)
    for pred in (lambda c: norm(c.name) == want and in_cat(c),
                 lambda c: want in norm(c.name) and in_cat(c)):
        for c in chans:
            if pred(c):
                return c
    for c in chans:                                   # ostatnia deska ratunku: sama nazwa
        if norm(c.name) == want:
            log(f"[{guild.name}] kanał #{c.name} jest poza kategorią '{category}' - używam go mimo to")
            return c
    return None


def find_category(guild: discord.Guild, name: str, category_id: int = 0) -> discord.CategoryChannel | None:
    """Kategoria po ID albo po nazwie (odporne na wielkość liter i ozdobniki)."""
    if category_id:
        cat = guild.get_channel(category_id)
        return cat if isinstance(cat, discord.CategoryChannel) else None
    want = norm(name)
    cats = list(guild.categories)
    for c in cats:
        if norm(c.name) == want:
            return c
    for c in cats:
        if want in norm(c.name):
            return c
    return None


def find_role(guild: discord.Guild, name: str, role_id: int = 0) -> discord.Role | None:
    """Rola po ID albo po nazwie (np. 'Partnerships Manager')."""
    if role_id:
        return guild.get_role(role_id)
    want = norm(name)
    for r in guild.roles:
        if r.is_default():
            continue
        if norm(r.name) == want:
            return r
    for r in guild.roles:
        if not r.is_default() and want in norm(r.name):
            return r
    return None


_BASE_PERMS = ("view_channel", "send_messages", "embed_links", "read_message_history")


def missing_permissions(channel: discord.abc.GuildChannel, me: discord.Member,
                        need: tuple[str, ...] = _BASE_PERMS) -> list[str]:
    p = channel.permissions_for(me)
    return [k for k in need if not getattr(p, k)]


def split_sections(text: str, limit: int = MESSAGE_LIMIT - 100) -> list[str]:
    """Dzieli długi tekst markdown na wiadomości <= limit znaków.

    Tnie na granicach nagłówków (`# `, `## `), a sekcje pakuje zachłannie. Sekcję dłuższą
    niż limit dzieli po liniach, więc nic nie wyjdzie poza limit Discorda."""
    sections = [s.strip() for s in re.split(r"(?m)^(?=#{1,2} )", text.strip()) if s.strip()]
    out: list[str] = []
    cur = ""
    for sec in sections:
        if len(sec) > limit:
            if cur:
                out.append(cur)
                cur = ""
            out.extend(chunk_lines(sec.split("\n"), limit))
            continue
        if cur and len(cur) + 2 + len(sec) > limit:
            out.append(cur)
            cur = sec
        else:
            cur = f"{cur}\n\n{sec}" if cur else sec
    if cur:
        out.append(cur)
    return out


async def sync_messages(channel: discord.TextChannel, me: discord.abc.Snowflake, want: list[str],
                        log=print) -> str:
    """Utrzymuje na kanale wiadomości tekstowe bota o treści `want` (bez embedów).

    Stateless: własne wiadomości bota rozpoznaje po autorze. Zwraca 'aktualne',
    'zaktualizowane (N wiad.)' albo 'opublikowane (N wiad.)'. Cudzych wiadomości nie rusza,
    nie pinguje (AllowedMentions.none)."""
    none = discord.AllowedMentions.none()
    mine: list[discord.Message] = []
    async for m in channel.history(limit=HISTORY_LIMIT):          # od najnowszych
        if m.author.id == me.id:
            mine.append(m)
    mine.reverse()                                                # od najstarszej

    if [m.content for m in mine] == want:
        return "aktualne"
    if len(mine) == len(want):                                    # ta sama liczba wiadomości: edycja w miejscu
        edited = 0
        for m, text in zip(mine, want):
            if m.content != text:
                await m.edit(content=text, allowed_mentions=none)
                edited += 1
        return f"zaktualizowane ({edited} wiad.)"
    for m in mine:                                                # inny układ: odtwórz w poprawnej kolejności
        try:
            await m.delete()
        except discord.HTTPException as e:
            log(f"nie udało się usunąć wiadomości {m.id}: {e}")
    for text in want:
        await channel.send(content=text, allowed_mentions=none)
    return f"opublikowane ({len(want)} wiad.)"
