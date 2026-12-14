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

from dc_common import (BRAND_COLOR, HISTORY_LIMIT, MARK, chunk_lines, clip, find_channel,  # noqa: F401
                       missing_permissions, norm)
from manager_logs import LogMirror
from partnerships import PartnershipService, PanelView, TicketView
from ai import AIConfig
from chat import ChatService
from ai_accounts import AccountStore
from ai_login import LoginPromptView, LoginService
from commands import register_commands
from modstore import ModStore
from storage import JsonStore
from pathlib import Path
from discord import app_commands
from knowledge import Knowledge, KnowledgeConfig
from rules import ensure_rules
from stats import StatsService, compute_values
from version import VERSION

RELEASE_MARK = f"{MARK} · release"
WELCOME_RE = re.compile(rf"{re.escape(MARK)} · welcome (\d+)/(\d+) · ([0-9a-f]{{6}})")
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
    # czat AI (kategoria `hackeros - linux`)
    support_category: str = "hackeros - linux"
    support_channel: str = "support"
    support_channel_id: int = 0
    talk_channel: str = "talk-about-hackeros"
    talk_channel_id: int = 0
    talk_mode: str = "mention"          # mention = tylko wzmianka/reply do bota, all = każda wiadomość
    message_content: bool = True        # uprzywilejowany intent; bez niego bot reaguje tylko na wzmianki
    # regulamin (kategoria `welcome`)
    rules_channel: str = "rules"
    rules_channel_id: int = 0
    # statystyki: kanały głosowe w kategorii `information`
    info_category: str = "information"
    stats_interval: int = 600           # sekundy; Discord limituje zmiany nazw kanałów (2 / 10 min)
    # partnerstwa
    partner_category: str = "place for partnerships"
    partner_create_channel: str = "create-partnership"
    partner_req_channel: str = "partnership-requirements"
    partner_create_channel_id: int = 0
    partner_req_channel_id: int = 0
    partner_role: str = "Partnerships Manager"
    partner_role_id: int = 0
    # logi bota (prywatny kanał administracji)
    log_category: str = "administration room"
    log_channel: str = "manager-logs"
    log_channel_id: int = 0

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
            support_category=env("DC_SUPPORT_CATEGORY", "hackeros - linux"),
            support_channel=env("DC_SUPPORT_CHANNEL", "support"),
            support_channel_id=_int("DC_SUPPORT_CHANNEL_ID"),
            talk_channel=env("DC_TALK_CHANNEL", "talk-about-hackeros"),
            talk_channel_id=_int("DC_TALK_CHANNEL_ID"),
            talk_mode="all" if env("DC_TALK_MODE", "mention").strip().lower() == "all" else "mention",
            message_content=env("DC_MESSAGE_CONTENT", "1").strip().lower() not in {"0", "false", "no"},
            rules_channel=env("DC_RULES_CHANNEL", "rules"),
            rules_channel_id=_int("DC_RULES_CHANNEL_ID"),
            info_category=env("DC_INFO_CATEGORY", "information"),
            stats_interval=max(300, _int("DC_STATS_INTERVAL") or 600),
            partner_category=env("DC_PARTNER_CATEGORY", "place for partnerships"),
            partner_create_channel=env("DC_PARTNER_CREATE_CHANNEL", "create-partnership"),
            partner_req_channel=env("DC_PARTNER_REQ_CHANNEL", "partnership-requirements"),
            partner_create_channel_id=_int("DC_PARTNER_CREATE_CHANNEL_ID"),
            partner_req_channel_id=_int("DC_PARTNER_REQ_CHANNEL_ID"),
            partner_role=env("DC_PARTNER_ROLE", "Partnerships Manager"),
            partner_role_id=_int("DC_PARTNER_ROLE_ID"),
            log_category=env("DC_LOG_CATEGORY", "administration room"),
            log_channel=env("DC_LOG_CHANNEL", "manager-logs"),
            log_channel_id=_int("DC_LOG_CHANNEL_ID"),
        )


# ───────────────────────── pomocnicze ─────────────────────────

def labels(lang: str) -> dict[str, str]:
    return LABELS.get(lang, LABELS["en"])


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


def build_facts(core, docs_hcs: str, manifest_docs: dict, releases: list[tuple[str, discord.Embed]],
                dcfg: DiscordConfig) -> dict:
    """Fakty o systemie do kanałów statystyk: najnowsze wydanie, liczba edycji i stron dokumentacji."""
    facts: dict = {"docs": len(manifest_docs or {})}
    if releases:
        facts["release"] = releases[0][0]
    try:
        _, data = pick_lang(core.parse_mkobj(docs_hcs), dcfg.lang, "content")
        ed = (data.get("content") or {}).get("editions") or {}
        present = [label for key, label in EDITION_NAMES.items() if isinstance(ed.get(key), str)]
        facts["editions"] = len(present)
        facts["edition_names"] = present
    except Exception:                                             # noqa: BLE001  (brak edycji nie psuje reszty)
        pass
    return facts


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
    LOG_FLUSH_EVERY = 5                 # sekundy między wysyłkami logów do #manager-logs

    def __init__(self, core, cfg, dcfg: DiscordConfig, mirror: LogMirror):
        intents = discord.Intents.default()
        intents.message_content = dcfg.message_content            # czat AI czyta wiadomości (intent uprzywilejowany)
        super().__init__(intents=intents, activity=discord.Game(f"HackerOS Manager v{VERSION}"))
        self.core, self.cfg, self.dcfg, self.mirror = core, cfg, dcfg, mirror
        self.log = mirror.log                                     # konsola + #manager-logs
        self.partners = PartnershipService(self, dcfg, self.log, self.mirror.quiet)
        self._runner: asyncio.Task | None = None
        self._log_task: asyncio.Task | None = None
        self._stats_task: asyncio.Task | None = None
        self.stats = StatsService(dcfg, self.log, self.mirror.quiet)
        self.facts: dict | None = None                            # wypełniane w _loop (fakty o systemie)
        self.ai_cfg = AIConfig.from_env()
        self.knowledge = Knowledge(KnowledgeConfig.from_env(dcfg.lang), cfg.output, core._http_get,
                                   cfg.token, self.mirror.quiet)
        data_dir = Path(os.environ.get("HOS_DATA_DIR", "").strip() or "data")
        self.accounts = AccountStore.open(data_dir, os.environ.get("HOS_SECRET_KEY", "").strip(), self.mirror.quiet)
        self.modstore = ModStore(data_dir, self.mirror.quiet)
        self.login_svc = LoginService(self.accounts, self.log)   # NIE "login": to metoda discord.Client
        self.cmd_state = JsonStore(data_dir / "commands.json", lambda: {"guilds": {}}, self.mirror.quiet)
        self.chat = ChatService(self, dcfg, self.ai_cfg, self.knowledge, self.log, self.mirror.quiet,
                                lambda: self.facts, self.accounts, self.modstore, self.login_svc)
        self.started_at = time.time()
        self.releases: list = []                                  # [(wersja, embed)] od najnowszego
        self._wake = asyncio.Event()
        self._force_sync = False
        self.tree: app_commands.CommandTree = register_commands(self)
        self._knowledge_task: asyncio.Task | None = None
        self._warned: set[tuple] = set()

    async def setup_hook(self) -> None:
        # widoki trwałe: przyciski działają także na wiadomościach sprzed restartu
        self.add_view(PanelView(self.partners))
        self.add_view(TicketView(self.partners))
        self.add_view(LoginPromptView(self.login_svc))
        self._runner = asyncio.create_task(self._loop())
        self._log_task = asyncio.create_task(self._log_loop())
        self._stats_task = asyncio.create_task(self._stats_loop())
        self._knowledge_task = asyncio.create_task(self._knowledge_loop())

    async def on_message(self, message: discord.Message) -> None:
        try:
            await self.chat.handle(message)
        except asyncio.CancelledError:
            raise
        except Exception as e:                                    # noqa: BLE001  (jedna wiadomość nie zatrzyma bota)
            self.log(f"BŁĄD czatu: {type(e).__name__}: {e}")

    async def _knowledge_loop(self) -> None:
        """Rozgrzewa cache GitHuba (np. najnowszy H#) i odświeża go co `cache_ttl`."""
        await self.wait_until_ready()
        while not self.is_closed():
            try:
                await asyncio.to_thread(self.knowledge.refresh_github)
            except asyncio.CancelledError:
                raise
            except Exception as e:                                # noqa: BLE001
                self.mirror.quiet(f"wiedza GitHub: błąd odświeżania: {type(e).__name__}: {e}")
            await asyncio.sleep(self.knowledge.cfg.cache_ttl)

    async def on_ready(self) -> None:
        names = ", ".join(g.name for g in self.guilds) or "(brak serwerów - zaproś bota!)"
        self.log(f"Discord: zalogowano jako {self.user} · HackerOS-Manager v{VERSION} · serwery: {names}")
        if not self.accounts.available:
            self._warn_once(("accounts",), "UWAGA: logowanie do AI własnym kluczem jest niedostępne - "
                            f"{self.accounts.box.error or 'brak biblioteki cryptography (pip install cryptography)'}")
        for guild in self._guilds():
            await self.sync_commands(guild)

    async def on_guild_join(self, guild: discord.Guild) -> None:
        self.log(f"Discord: dołączono do serwera {guild.name}")
        self._wake.set()
        await self.sync_commands(guild)

    # ----- komendy slash -----

    async def sync_commands(self, guild: discord.Guild, force: bool = False) -> bool:
        """Rejestruje komendy na serwerze (natychmiast, bez godzinnego cache globalnych).
        Pomija wywołanie API, gdy definicje się nie zmieniły (Discord limituje tworzenie komend)."""
        try:
            self.tree.copy_global_to(guild=guild)
            digest = hashlib.sha1(json.dumps([c.to_dict(self.tree) for c in self.tree.get_commands(guild=guild)],
                                             sort_keys=True).encode()).hexdigest()
            if not force and self.cmd_state.read()["guilds"].get(str(guild.id)) == digest:
                return True
            synced = await self.tree.sync(guild=guild)
            with self.cmd_state.edit() as st:
                st["guilds"][str(guild.id)] = digest
            self.log(f"[{guild.name}] zarejestrowano komendy slash: {len(synced)}")
            return True
        except discord.Forbidden:
            self._warn_once((guild.id, "cmds"), f"[{guild.name}] brak zgody na komendy slash - zaproś bota ponownie "
                            "z zakresem 'applications.commands' (OAuth2 → URL Generator)")
        except Exception as e:                                    # noqa: BLE001
            self.log(f"[{guild.name}] BŁĄD rejestracji komend: {type(e).__name__}: {e}")
        return False

    def trigger_refresh(self) -> None:
        self._force_sync = True
        self._wake.set()

    def log_channels(self) -> list[discord.TextChannel]:
        return self._log_channels()

    async def close(self) -> None:
        if self.is_closed():
            return
        self.log("Discord: bot się zatrzymuje")
        try:
            await self._flush_logs()                              # ostatnie linie przed rozłączeniem
        except Exception as e:                                    # noqa: BLE001
            self.mirror.quiet(f"manager-logs: nie udało się wysłać końcowych logów: {e}")
        await super().close()

    # ----- logi w kanale -----

    def _guilds(self):
        return [g for g in self.guilds if not self.dcfg.guild_id or g.id == self.dcfg.guild_id]

    def _log_channels(self) -> list[discord.TextChannel]:
        d, out = self.dcfg, []
        for g in self._guilds():
            ch = find_channel(g, d.log_category, d.log_channel, d.log_channel_id, self.mirror.quiet)
            key = (g.id, "logs")
            if ch is None:
                if key not in self._warned:
                    self._warned.add(key)
                    self.mirror.quiet(f"[{g.name}] nie znaleziono kanału logów '{d.log_channel}' w kategorii "
                                      f"'{d.log_category}' - logi czekają w buforze (tylko konsola)")
                continue
            miss = missing_permissions(ch, g.me, ("view_channel", "send_messages"))
            if miss:
                if (g.id, "logs-perm") not in self._warned:
                    self._warned.add((g.id, "logs-perm"))
                    self.mirror.quiet(f"[{g.name}] #{ch.name}: brak uprawnień: {', '.join(miss)} (logi tylko w konsoli)")
                continue
            self._warned.discard(key)
            self._warned.discard((g.id, "logs-perm"))
            out.append(ch)
        return out

    async def _flush_logs(self) -> None:
        if self.mirror.pending():
            await self.mirror.flush(self._log_channels())

    async def _log_loop(self) -> None:
        await self.wait_until_ready()
        while not self.is_closed():
            try:
                await self._flush_logs()
            except asyncio.CancelledError:
                raise
            except Exception as e:                                # noqa: BLE001
                self.mirror.quiet(f"manager-logs: błąd wysyłki logów: {type(e).__name__}: {e}")
            await asyncio.sleep(self.LOG_FLUSH_EVERY)

    # ----- dokumentacja i główna pętla -----

    def _sync_docs(self) -> None:
        try:
            self.log(f"synchronizacja dokumentacji: {self.core.sync(self.core.make_source(self.cfg), self.cfg)}")
        except Exception as e:                                    # noqa: BLE001
            self.log(f"BŁĄD synchronizacji: {type(e).__name__}: {e}")

    def _load(self):
        src = self.core.make_source(self.cfg)
        docs_hcs, rel_hcs = src.read(self.core.DATA_DOCS_T), src.read(self.core.DATA_RELEASES)
        manifest = self.core.load_manifest(self.cfg.output).get("docs", {})
        releases = build_releases(self.core, rel_hcs, self.dcfg)
        return (build_welcome(self.core, docs_hcs, manifest, self.dcfg), releases,
                build_facts(self.core, docs_hcs, manifest, releases, self.dcfg))

    async def _loop(self) -> None:
        await self.wait_until_ready()
        last_sync = 0.0
        while not self.is_closed():
            try:
                if not last_sync or self._force_sync or time.monotonic() - last_sync >= self.cfg.interval:
                    self._force_sync = False
                    await asyncio.to_thread(self._sync_docs)
                    last_sync = time.monotonic()
                pages, releases, self.facts = await asyncio.to_thread(self._load)
                self.releases = releases
                for guild in self._guilds():
                    await self._process(guild, pages, releases)
            except asyncio.CancelledError:
                raise
            except Exception as e:                                # noqa: BLE001
                self.log(f"BŁĄD cyklu: {type(e).__name__}: {e}")
            self._wake.clear()
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=self.dcfg.check_interval)
            except asyncio.TimeoutError:
                pass

    # ----- statystyki (kanały głosowe) -----

    async def _stats_loop(self) -> None:
        await self.wait_until_ready()
        await asyncio.sleep(20)                                   # daj pierwszemu cyklowi wczytać fakty o systemie
        while not self.is_closed():
            for guild in self._guilds():
                try:
                    await self._update_stats(guild)
                except asyncio.CancelledError:
                    raise
                except (LookupError, PermissionError) as e:       # konfiguracja: ostrzeż raz, nie co cykl
                    self._warn_once((guild.id, "stats"), f"[{guild.name}] statystyki pominięte: {e}")
                except Exception as e:                            # noqa: BLE001
                    self.log(f"[{guild.name}] BŁĄD statystyk: {type(e).__name__}: {e}")
                else:
                    self._warned.discard((guild.id, "stats"))
            await asyncio.sleep(self.dcfg.stats_interval)

    async def update_stats(self, guild: discord.Guild) -> None:
        await self.stats.update(guild, await self.collect_stats(guild))

    _update_stats = update_stats

    async def collect_stats(self, guild: discord.Guild) -> dict[str, str]:
        members, online = guild.member_count, None
        try:                                                      # liczba online bez uprzywilejowanych intentów
            full = await self.fetch_guild(guild.id, with_counts=True)
            online = full.approximate_presence_count
            members = full.approximate_member_count or members
        except discord.HTTPException as e:
            self.mirror.quiet(f"[{guild.name}] nie udało się pobrać liczby online: {e}")
        return compute_values(members, online, guild.premium_subscription_count, self.facts)

    def _warn_once(self, key: tuple, msg: str) -> None:
        """Ostrzeżenie o konfiguracji raz (nie co cykl), do czasu aż problem zniknie."""
        if key not in self._warned:
            self._warned.add(key)
            self.log(msg)

    async def _process(self, guild: discord.Guild, pages, releases) -> None:
        d = self.dcfg
        # (nazwa, kategoria, kanał, id, akcja, wymagane uprawnienia)
        base = ("view_channel", "send_messages", "embed_links", "read_message_history")
        jobs = (
            ("powitanie", d.category, d.docs_channel, d.docs_channel_id,
             lambda ch: ensure_welcome(ch, self.user, pages, self.log), base),
            ("ogłoszenia", d.category, d.announce_channel, d.announce_channel_id,
             lambda ch: announce_releases(ch, self.user, releases, d.role_id, d.lang, self.log), base),
            ("regulamin", d.category, d.rules_channel, d.rules_channel_id,
             lambda ch: ensure_rules(ch, self.user, d, self.mirror.quiet), base),
            ("wymagania partnerstw", d.partner_category, d.partner_req_channel, d.partner_req_channel_id,
             lambda ch: self.partners.ensure_requirements(ch, self.user), base),
            ("panel partnerstw", d.partner_category, d.partner_create_channel, d.partner_create_channel_id,
             lambda ch: self.partners.ensure_panel(ch, self.user), base),
        )
        for what, category, name, cid, action, need in jobs:
            nf_key, perm_key = (guild.id, what, "notfound"), (guild.id, what, "perms")
            ch = find_channel(guild, category, name, cid, self.mirror.quiet)
            if ch is None:
                have = ", ".join(f"#{c.name}" for c in guild.text_channels) or "brak"
                self._warn_once(nf_key, f"[{guild.name}] nie znaleziono kanału '{name}' w kategorii '{category}' "
                                        f"({what}). Dostępne: {have}")
                continue
            self._warned.discard(nf_key)
            missing = missing_permissions(ch, guild.me, need)
            if missing:
                self._warn_once(perm_key, f"[{guild.name}] #{ch.name}: brak uprawnień: {', '.join(missing)} "
                                          f"({what} pominięte)")
                continue
            self._warned.discard(perm_key)
            try:
                result = await action(ch)
            except discord.HTTPException as e:
                self.log(f"[{guild.name}] #{ch.name}: błąd Discorda przy '{what}': {e}")
                continue
            if isinstance(result, str):                           # 'aktualne' tylko w konsoli, zmiany także w kanale logów
                (self.mirror.quiet if result.endswith(("aktualne", "aktualny")) else self.log)(
                    f"[{guild.name}] #{ch.name}: {result}")
        self._check_ticket_setup(guild)
        self._check_chat_setup(guild)

    def _check_chat_setup(self, guild: discord.Guild) -> None:
        """Ostrzeżenia (raz) o konfiguracji czatu AI: kanały, uprawnienia, klucz API."""
        d = self.dcfg
        if not self.ai_cfg.enabled:
            self._warn_once((guild.id, "ai-key"), "UWAGA: brak ANTHROPIC_API_KEY - czat AI na #support i "
                            f"#{d.talk_channel} jest wyłączony (bot odpisze, że AI nie jest skonfigurowane)")
        else:
            self._warned.discard((guild.id, "ai-key"))
        needs = {"support": ("view_channel", "send_messages", "read_message_history", "create_public_threads",
                             "send_messages_in_threads"),
                 "talk": ("view_channel", "send_messages", "read_message_history")}
        for kind, need in needs.items():
            ch = self.chat._channel(guild, kind)
            key = (guild.id, "chat", kind)
            if ch is None:
                name = d.support_channel if kind == "support" else d.talk_channel
                self._warn_once(key, f"[{guild.name}] nie znaleziono kanału '{name}' w kategorii "
                                     f"'{d.support_category}' (czat AI)")
                continue
            miss = missing_permissions(ch, guild.me, need)
            if miss:
                self._warn_once(key, f"[{guild.name}] #{ch.name}: botowi brakuje: {', '.join(miss)} (czat AI)")
            else:
                self._warned.discard(key)

    def _check_ticket_setup(self, guild: discord.Guild) -> None:
        """Ostrzeżenie (raz), gdy bot nie utworzy ticketów: brak kategorii lub uprawnień."""
        cat = self.partners.category(guild)
        key = (guild.id, "ticket-setup")
        if cat is None:
            self._warn_once(key, f"[{guild.name}] UWAGA: brak kategorii '{self.dcfg.partner_category}' - "
                                 f"tickety partnerstw nie będą powstawać")
            return
        miss = missing_permissions(cat, guild.me, ("view_channel", "manage_channels", "send_messages",
                                                   "embed_links", "read_message_history", "attach_files"))
        if miss:
            self._warn_once(key, f"[{guild.name}] UWAGA: w kategorii '{cat.name}' botowi brakuje: "
                                 f"{', '.join(miss)} - tickety partnerstw mogą się nie utworzyć")
        else:
            self._warned.discard(key)


def run(core, cfg, token: str) -> int:
    dcfg = DiscordConfig.from_env()
    mirror = LogMirror(core.log)
    core.log = mirror.log          # od teraz także logi z main.py (synchronizacja) trafiają do #manager-logs
    core.log(f"HackerOS-Manager v{VERSION} · Discord: kategoria '{dcfg.category}', kanały #{dcfg.docs_channel} i #{dcfg.announce_channel}, "
             f"język {dcfg.lang}, sprawdzanie co {dcfg.check_interval}s")
    core.log(f"Czat AI: kategoria '{dcfg.support_category}', kanały #{dcfg.support_channel} i #{dcfg.talk_channel} "
             f"(tryb rozmowy: {dcfg.talk_mode}), model {AIConfig.from_env().model}")
    core.log(f"Regulamin: #{dcfg.rules_channel} · statystyki: kategoria '{dcfg.info_category}', "
             f"odświeżanie co {dcfg.stats_interval}s")
    core.log(f"Partnerstwa: kategoria '{dcfg.partner_category}', kanały #{dcfg.partner_req_channel} i "
             f"#{dcfg.partner_create_channel}, rola '{dcfg.partner_role}' · logi: '{dcfg.log_category}' / "
             f"#{dcfg.log_channel}")
    stop = threading.Event()
    delay = 15

    while not stop.is_set():
        client = Manager(core, cfg, dcfg, mirror)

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
        except discord.PrivilegedIntentsRequired:
            if not dcfg.message_content:
                core.log("BŁĄD: Discord odrzucił intenty bota - sprawdź ustawienia w Developer Portal")
                return 1
            dcfg.message_content = False                # tryb awaryjny: bot działa, ale czat tylko na wzmianki
            core.log("UWAGA: włącz 'MESSAGE CONTENT INTENT' (Developer Portal -> Bot -> Privileged Gateway Intents). "
                     "Do tego czasu czat AI odpowiada tylko na wzmianki bota (@HackerOS Manager).")
            delay = 5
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
