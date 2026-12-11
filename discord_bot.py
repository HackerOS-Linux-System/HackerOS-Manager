"""Bot Discord HackerOS-Manager.

Robi dwie rzeczy na serwerze (kategoria `welcome`):

  * kanał `hackeros`      - wiadomość powitalna: czym jest HackerOS, edycje i linki do
                            dokumentacji (budowane ze źródeł strony, aktualizowane w miejscu),
  * kanał `announcements` - ogłoszenia o nowych wydaniach (nowy wpis w releases_t.hcs).

Bot NIE trzyma stanu w plikach (redeploy może czyścić dysk). Własne wiadomości
rozpoznaje po stopce embeda i na tej podstawie edytuje powitanie oraz ustala,
które wydania zostały już ogłoszone - dzięki temu restart niczego nie dubluje.

Moduł dostaje `core` (czyli main.py) jako argument, żeby nie ładować go drugi raz.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import signal
import threading
import time
import urllib.parse
from dataclasses import dataclass

import discord

BRAND_COLOR = 0x4A9EFF                      # akcent strony HackerOS
MARK = "HackerOS-Manager"
RELEASE_MARK = f"{MARK} · release"
WELCOME_RE = re.compile(rf"{re.escape(MARK)} · welcome (\d+)/(\d+) · ([0-9a-f]{{6}})")
HISTORY_LIMIT = 100
EMBED_TOTAL_LIMIT = 5800                    # twardy limit Discorda to 6000 znaków na wiadomość

LABELS = {
    "pl": {
        "welcome_title": "Witaj w społeczności HackerOS!",
        "docs": "Dokumentacja",
        "docs_intro": "Pełna dokumentacja (strona projektu):",
        "main": "Główne",
        "new_release": "Nowe wydanie",
        "dates": "Data wydania",
        "changes": "Zmiany",
        "cont": "cd.",
    },
    "en": {
        "welcome_title": "Welcome to the HackerOS community!",
        "docs": "Documentation",
        "docs_intro": "Full documentation (project website):",
        "main": "Main",
        "new_release": "New release",
        "dates": "Release date",
        "changes": "Changes",
        "cont": "cont.",
    },
}

EDITION_NAMES = {
    "official": "Official", "hydra": "Hydra", "gnome": "GNOME", "xfce": "Xfce", "blue": "Blue",
    "gaming": "Gaming", "cybersec": "Cybersecurity", "cybersecdefault": "Cybersecurity Default",
    "lts": "LTS", "atomic": "Atomic", "server": "Server", "nvidia": "NVIDIA", "container": "Container",
}


# ───────────────────────── konfiguracja ─────────────────────────

def _int(name: str) -> int:
    try:
        return int(os.environ.get(name, "0") or 0)
    except ValueError:
        return 0


@dataclass
class DiscordConfig:
    category: str = "welcome"
    docs_channel: str = "hackeros"
    announce_channel: str = "announcements"
    docs_channel_id: int = 0            # opcjonalnie: ID zamiast nazwy
    announce_channel_id: int = 0
    guild_id: int = 0                   # 0 = wszystkie serwery, na których jest bot
    role_id: int = 0                    # opcjonalnie: rola pingowana przy nowym wydaniu
    lang: str = "pl"
    site_url: str = "https://hackeros-linux-system.github.io/HackerOS-Website"
    check_interval: int = 900           # co ile sekund sprawdzać wydania i powitanie

    @classmethod
    def from_env(cls) -> "DiscordConfig":
        env = os.environ.get
        return cls(
            category=env("DC_CATEGORY", "welcome"),
            docs_channel=env("DC_DOCS_CHANNEL", "hackeros"),
            announce_channel=env("DC_ANNOUNCE_CHANNEL", "announcements"),
            docs_channel_id=_int("DC_DOCS_CHANNEL_ID"),
            announce_channel_id=_int("DC_ANNOUNCE_CHANNEL_ID"),
            guild_id=_int("DISCORD_GUILD_ID"),
            role_id=_int("DC_ANNOUNCE_ROLE_ID"),
            lang=env("HOS_DISCORD_LANG", "pl"),
            site_url=env("HOS_SITE_URL", cls.site_url).rstrip("/"),
            check_interval=max(60, _int("DC_INTERVAL") or 900),
        )


# ───────────────────────── pomocnicze ─────────────────────────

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


def labels(lang: str) -> dict[str, str]:
    return LABELS.get(lang, LABELS["en"])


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


def missing_permissions(channel: discord.TextChannel, me: discord.Member) -> list[str]:
    p = channel.permissions_for(me)
    need = {"view_channel": p.view_channel, "send_messages": p.send_messages,
            "embed_links": p.embed_links, "read_message_history": p.read_message_history}
    return [k for k, ok in need.items() if not ok]


def embed_digest(embeds: list[discord.Embed]) -> str:
    raw = json.dumps([e.to_dict() for e in embeds], sort_keys=True, ensure_ascii=False)
    return hashlib.sha1(raw.encode()).hexdigest()[:6]


# ───────────────────────── budowanie treści ─────────────────────────

def pick_lang(parsed: dict, lang: str, need: str) -> tuple[str, dict]:
    """Dane żądanego języka, a gdy brak `need` (np. content=null) - angielskie."""
    d = parsed.get(lang)
    if isinstance(d, dict) and d.get(need):
        return lang, d
    return "en", parsed["en"]


def build_welcome(core, docs_hcs: str, manifest_docs: dict, dcfg: DiscordConfig) -> list[list[discord.Embed]]:
    parsed = core.parse_mkobj(docs_hcs)
    lang, data = pick_lang(parsed, dcfg.lang, "content")
    L, content, site = labels(lang), data["content"], dcfg.site_url
    pages: list[list[discord.Embed]] = []

    # 1) wprowadzenie
    intro = dict(content.get("introduction") or {})
    intro.pop("h2", None)
    md = core.html_to_markdown(core._section_html(intro)).strip()
    pages.append([discord.Embed(title=L["welcome_title"], description=clip(md, 3900),
                                url=site + "/", color=BRAND_COLOR)])

    # 2) edycje
    ed = content.get("editions") or {}
    tabs = data.get("tabs") or []
    ed_title = tabs[10] if len(tabs) > 10 else "Editions"

    def make_editions(limit: int) -> discord.Embed:
        emb = discord.Embed(title=ed_title, url=f"{site}/hackeros-documentation.html", color=BRAND_COLOR)
        for key, label in EDITION_NAMES.items():
            if isinstance(ed.get(key), str):
                emb.add_field(name=label, value=clip(core.html_to_markdown(ed[key]).strip(), limit), inline=False)
        if isinstance(ed.get("releaseCycleP"), str):
            emb.add_field(name=ed.get("releaseCycleH", "Release cycle"),
                          value=clip(core.html_to_markdown(ed["releaseCycleP"]).strip(), 1000), inline=False)
        return emb

    if ed:
        limit = 380
        emb = make_editions(limit)
        while len(emb) > EMBED_TOTAL_LIMIT and limit > 100:
            limit -= 40
            emb = make_editions(limit)
        if emb.fields:
            pages.append([emb])

    # 3) linki do dokumentacji (z manifestu wygenerowanego przez synchronizację)
    if manifest_docs:
        groups: dict[str, list[str]] = {}
        for slug, meta in sorted(manifest_docs.items()):
            group = slug.split("/", 1)[0] if "/" in slug else ""
            title = str(meta.get("title") or slug).replace("[", "(").replace("]", ")")
            groups.setdefault(group, []).append(f"• [{title}]({site}/{urllib.parse.quote(slug)}.html)")
        lines = [L["docs_intro"] + f" {site}/", ""]
        for group in sorted(groups, key=lambda g: (g != "", g)):
            lines += [f"**{group or L['main']}**"] + groups[group] + [""]
        for i, chunk in enumerate(chunk_lines(lines, 3800)):
            pages.append([discord.Embed(title=L["docs"] + (f" ({i + 1})" if i else ""),
                                        description=chunk, color=BRAND_COLOR)])

    total = len(pages)
    for n, page in enumerate(pages, 1):
        page[-1].set_footer(text=f"{MARK} · welcome {n}/{total} · {embed_digest(page)}")
    return pages


def build_releases(core, rel_hcs: str, dcfg: DiscordConfig) -> list[tuple[str, discord.Embed]]:
    """Wydania od najnowszego: [(wersja, embed)]."""
    parsed = core.parse_mkobj(rel_hcs)
    lang, data = pick_lang(parsed, dcfg.lang, "releases")
    L = labels(lang)
    out = []
    for r in data["releases"]:
        if not isinstance(r, dict) or not r.get("version"):
            continue
        emb = discord.Embed(title=r["version"], description=clip(core._inline(r.get("desc", "")), 1500),
                            url=f"{dcfg.site_url}/releases.html", color=BRAND_COLOR)
        if r.get("dates"):
            emb.add_field(name=data.get("releaseDateLabel", L["dates"]),
                          value=clip("\n".join(core._inline(d) for d in r["dates"]), 1000), inline=False)
        items = [f"• {core._inline(c)}" for c in r.get("changelog") or []]
        for i, chunk in enumerate(chunk_lines(items, 1000)[:3]):
            name = data.get("changelogLabel", L["changes"]) + (f" ({L['cont']})" if i else "")
            emb.add_field(name=name, value=chunk, inline=False)
        emb.set_footer(text=RELEASE_MARK)
        out.append((r["version"], emb))
    return out


# ───────────────────────── operacje na kanałach ─────────────────────────

async def ensure_welcome(channel: discord.TextChannel, me: discord.abc.Snowflake,
                         pages: list[list[discord.Embed]], log=print) -> str:
    """Utrzymuje wiadomości powitalne: wysyła, edytuje zmienione, sprząta duplikaty."""
    total = len(pages)
    existing: dict[int, tuple[discord.Message, str, int]] = {}
    dupes: list[discord.Message] = []
    async for m in channel.history(limit=HISTORY_LIMIT):          # od najnowszych
        if m.author.id != me.id:
            continue
        for e in m.embeds:
            mt = WELCOME_RE.search(e.footer.text or "") if e.footer else None
            if mt:
                n = int(mt[1])
                if n in existing:
                    dupes.append(m)
                else:
                    existing[n] = (m, mt[3], int(mt[2]))
                break

    complete = set(existing) == set(range(1, total + 1)) and all(t == total for _, _, t in existing.values())
    for m in dupes:
        await _safe_delete(m, log)
    if not complete:
        for m, _, _ in existing.values():       # niepełny/stary układ: odtwórz w poprawnej kolejności
            await _safe_delete(m, log)
        for page in pages:
            await channel.send(embeds=page)
        return f"wysłano powitanie ({total} wiad.)"

    edited = 0
    for n, page in enumerate(pages, 1):
        msg, digest, _ = existing[n]
        if digest != WELCOME_RE.search(page[-1].footer.text)[3]:     # hash treści w stopce
            await msg.edit(embeds=page)
            edited += 1
    return f"powitanie zaktualizowane ({edited} wiad.)" if edited else "powitanie aktualne"


async def _safe_delete(m: discord.Message, log) -> None:
    try:
        await m.delete()
    except discord.HTTPException as e:
        log(f"nie udało się usunąć wiadomości {m.id}: {e}")


def pick_new_releases(seen_versions: list[str], versions: list[str]) -> list[int]:
    """Indeksy wydań do ogłoszenia (od najstarszego). `versions` jest od najnowszego.
    Brak ogłoszeń na kanale -> tylko najnowsze (bez zalewania historią)."""
    idx = [versions.index(v) for v in seen_versions if v in versions]
    if not idx:
        return [0] if versions else []
    return list(range(min(idx) - 1, -1, -1))


async def announce_releases(channel: discord.TextChannel, me: discord.abc.Snowflake,
                            releases: list[tuple[str, discord.Embed]], role_id: int, lang: str,
                            log=print) -> int:
    versions = [v for v, _ in releases]
    seen: list[str] = []
    async for m in channel.history(limit=HISTORY_LIMIT):
        if m.author.id != me.id:
            continue
        for e in m.embeds:
            if e.footer and (e.footer.text or "").startswith(RELEASE_MARK) and e.title:
                seen.append(e.title)
    todo = pick_new_releases(seen, versions)
    for i in todo:
        version, emb = releases[i]
        head = f"📢 {labels(lang)['new_release']}: **{version}**"
        if role_id:
            await channel.send(content=f"<@&{role_id}> {head}", embed=emb,
                               allowed_mentions=discord.AllowedMentions(roles=[discord.Object(id=role_id)]))
        else:
            await channel.send(content=head, embed=emb, allowed_mentions=discord.AllowedMentions.none())
        log(f"[{channel.guild.name}] ogłoszono wydanie: {version}")
    return len(todo)


# ───────────────────────── klient ─────────────────────────

class Manager(discord.Client):
    def __init__(self, core, cfg, dcfg: DiscordConfig):
        super().__init__(intents=discord.Intents.default(), activity=discord.Game("HackerOS"))
        self.core, self.cfg, self.dcfg = core, cfg, dcfg
        self.log = core.log
        self._runner: asyncio.Task | None = None

    async def setup_hook(self) -> None:
        self._runner = asyncio.create_task(self._loop())

    async def on_ready(self) -> None:
        names = ", ".join(g.name for g in self.guilds) or "(brak serwerów - zaproś bota!)"
        self.log(f"Discord: zalogowano jako {self.user} · serwery: {names}")

    def _sync_docs(self) -> None:
        try:
            self.log(f"synchronizacja dokumentacji: {self.core.sync(self.core.make_source(self.cfg), self.cfg)}")
        except Exception as e:                                    # noqa: BLE001
            self.log(f"BŁĄD synchronizacji: {type(e).__name__}: {e}")

    def _load(self):
        src = self.core.make_source(self.cfg)
        docs_hcs, rel_hcs = src.read(self.core.DATA_DOCS_T), src.read(self.core.DATA_RELEASES)
        manifest = self.core.load_manifest(self.cfg.output).get("docs", {})
        return (build_welcome(self.core, docs_hcs, manifest, self.dcfg),
                build_releases(self.core, rel_hcs, self.dcfg))

    async def _loop(self) -> None:
        await self.wait_until_ready()
        last_sync = 0.0
        while not self.is_closed():
            try:
                if not last_sync or time.monotonic() - last_sync >= self.cfg.interval:
                    await asyncio.to_thread(self._sync_docs)
                    last_sync = time.monotonic()
                pages, releases = await asyncio.to_thread(self._load)
                for guild in self.guilds:
                    if self.dcfg.guild_id and guild.id != self.dcfg.guild_id:
                        continue
                    await self._process(guild, pages, releases)
            except asyncio.CancelledError:
                raise
            except Exception as e:                                # noqa: BLE001
                self.log(f"BŁĄD cyklu: {type(e).__name__}: {e}")
            await asyncio.sleep(self.dcfg.check_interval)

    async def _process(self, guild: discord.Guild, pages, releases) -> None:
        d = self.dcfg
        jobs = (
            ("powitanie", d.docs_channel, d.docs_channel_id,
             lambda ch: ensure_welcome(ch, self.user, pages, self.log)),
            ("ogłoszenia", d.announce_channel, d.announce_channel_id,
             lambda ch: announce_releases(ch, self.user, releases, d.role_id, d.lang, self.log)),
        )
        for what, name, cid, action in jobs:
            ch = find_channel(guild, d.category, name, cid, self.log)
            if ch is None:
                have = ", ".join(f"#{c.name}" for c in guild.text_channels) or "brak"
                self.log(f"[{guild.name}] nie znaleziono kanału '{name}' w kategorii '{d.category}' "
                         f"({what}). Dostępne: {have}")
                continue
            missing = missing_permissions(ch, guild.me)
            if missing:
                self.log(f"[{guild.name}] #{ch.name}: brak uprawnień: {', '.join(missing)} ({what} pominięte)")
                continue
            try:
                result = await action(ch)
                if what == "powitanie":
                    self.log(f"[{guild.name}] #{ch.name}: {result}")
            except discord.HTTPException as e:
                self.log(f"[{guild.name}] #{ch.name}: błąd Discorda przy '{what}': {e}")


def run(core, cfg, token: str) -> int:
    dcfg = DiscordConfig.from_env()
    core.log(f"Discord: kategoria '{dcfg.category}', kanały #{dcfg.docs_channel} i #{dcfg.announce_channel}, "
             f"język {dcfg.lang}, sprawdzanie co {dcfg.check_interval}s")
    stop = threading.Event()
    delay = 15

    while not stop.is_set():
        client = Manager(core, cfg, dcfg)

        async def runner() -> None:
            loop = asyncio.get_running_loop()

            def shutdown() -> None:
                stop.set()
                asyncio.ensure_future(client.close())

            for sig in (signal.SIGINT, signal.SIGTERM):
                try:
                    loop.add_signal_handler(sig, shutdown)
                except (NotImplementedError, RuntimeError):
                    pass
            async with client:
                await client.start(token)

        try:
            asyncio.run(runner())
            break                                   # zamknięty normalnie (SIGTERM/SIGINT)
        except discord.LoginFailure:
            core.log("BŁĄD: Discord odrzucił token (DISCORD_TOKEN). Zresetuj token w Developer Portal i wpisz nowy.")
            return 1
        except Exception as e:                      # noqa: BLE001  (sieć, DNS, 5xx Discorda)
            core.log(f"BŁĄD połączenia z Discordem: {type(e).__name__}: {e} - ponawiam za {delay}s")
        for sig in (signal.SIGINT, signal.SIGTERM):  # asyncio.run zdejmuje handlery - załóż ponownie na czas przerwy
            try:
                signal.signal(sig, lambda *_: stop.set())
            except (ValueError, OSError):
                pass
        stop.wait(delay)
        delay = min(delay * 2, 300)

    core.log("zatrzymano")
    return 0
