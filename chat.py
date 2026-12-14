from __future__ import annotations

import asyncio
import io
import re
import time
from collections import deque
from typing import Callable

import discord

from ai import AIClient, AIConfig, AIError, build_system, merge_turns
from ai_accounts import AccountStore
from ai_login import LoginPromptView, LoginService
from ai_providers import PROVIDERS, ProviderClient
from modstore import ModStore
from dc_common import clip, find_channel
from knowledge import Knowledge

HISTORY_MESSAGES = 30                   # ile ostatnich wiadomości wątku trafia do modelu
REPLY_CHAIN_DEPTH = 6                   # głębokość łańcucha odpowiedzi w #talk
MAX_USER_CHARS = 4000                   # dłuższe wiadomości są przycinane
MAX_ATTACHMENTS = 3
MAX_ATTACHMENT_BYTES = 200_000
MAX_CHUNKS = 5                          # dłuższa odpowiedź idzie jako plik .md
REPLY_LIMIT = 1900
THREAD_ARCHIVE_MIN = 1440               # 24 h bezczynności

TEXT_EXT = (".log", ".txt", ".conf", ".cfg", ".ini", ".json", ".yaml", ".yml", ".md", ".sh", ".list", ".service")
def disclaimer(label: str) -> str:
    return (f"-# 🤖 Odpowiedź wygenerowana przez AI ({label}) - sprawdź komendy przed uruchomieniem "
            "i zrób kopię ważnych danych.")


def friendly_error(e: AIError, own: bool, label: str) -> str:
    """Komunikat dla użytkownika po błędzie dostawcy (bez szczegółów technicznych i bez kluczy)."""
    if e.status in (401, 403):
        return ("🔑 Twój klucz API został odrzucony przez dostawcę (wygasł, usunięty albo bez uprawnień). "
                "Zaloguj się ponownie: `/ai login`." if own else
                "⚠️ Klucz AI serwera jest nieprawidłowy. Daj znać administracji.")
    if e.status == 429:
        return "⏳ Dostawca AI odrzucił zapytanie (limit lub brak środków na Twoim koncie). Spróbuj później albo sprawdź konto."
    if e.status in (400, 404) and own:
        return f"🤖 Model ({label}) jest niedostępny lub odrzucił zapytanie. Zmień model: `/ai models` i `/ai model`."
    return "⚠️ Nie udało mi się teraz uzyskać odpowiedzi od AI. Spróbuj ponownie za chwilę."


# ───────────────────────── czyste funkcje ─────────────────────────

def split_reply(text: str, limit: int = REPLY_LIMIT) -> list[str]:
    """Dzieli odpowiedź na wiadomości <= limit, nie rozcinając bloków kodu.

    Gdy cięcie wypada wewnątrz ``` ... ```, kawałek jest domykany, a następny otwierany tym samym
    znacznikiem (z językiem), więc Markdown się nie sypie."""
    text = text.strip()
    if len(text) <= limit:
        return [text] if text else []
    chunks: list[str] = []
    cur: list[str] = []
    size = 0
    fence: str | None = None                                    # otwarty znacznik, np. "```bash"
    reserve = 8                                                 # miejsce na domknięcie "\n```"

    def flush() -> None:
        nonlocal cur, size
        if not cur:
            return
        body = "\n".join(cur).strip("\n")
        if fence:
            body += "\n```"
        if body.strip():
            chunks.append(body)
        cur = [fence] if fence else []
        size = len(fence) + 1 if fence else 0

    for raw in text.split("\n"):
        # linia dłuższa niż limit: tnij twardo
        pieces = [raw[i:i + limit - reserve - 10] for i in range(0, len(raw), limit - reserve - 10)] or [""]
        for line in pieces:
            if size + len(line) + 1 > limit - reserve and cur:
                flush()
            cur.append(line)
            size += len(line) + 1
            m = re.match(r"^\s*(```[^\s`]*)", line)
            if m:
                fence = None if fence else m.group(1)
    body = "\n".join(cur).strip("\n")
    if body.strip() and not (len(cur) == 1 and cur[0] == fence):
        chunks.append(body)
    return chunks


def strip_bot_mention(text: str, bot_id: int, bot_name: str) -> str:
    text = re.sub(rf"<@!?{bot_id}>", "", text)
    if bot_name:
        text = text.replace(f"@{bot_name}", "")
    return text.strip()


def thread_title(text: str) -> str:
    first = re.sub(r"\s+", " ", text.strip().split("\n", 1)[0])
    first = re.sub(r"<[@#!&]+\d+>", "", first).strip() or "pytanie"
    return "🛠️ " + clip(first, 80)


class RateLimiter:
    """Limit wiadomości do AI na użytkownika: odstęp (cooldown) + liczba na godzinę. W pamięci."""

    def __init__(self, per_hour: int, cooldown: float, clock: Callable[[], float] = time.monotonic) -> None:
        self.per_hour, self.cooldown, self.clock = per_hour, cooldown, clock
        self._hits: dict[int, deque] = {}

    def check(self, user_id: int) -> float:
        """0 = można; >0 = ile sekund czekać. Zalicza trafienie tylko, gdy można."""
        now = self.clock()
        q = self._hits.setdefault(user_id, deque())
        while q and now - q[0] > 3600:
            q.popleft()
        if q and now - q[-1] < self.cooldown:
            return self.cooldown - (now - q[-1])
        if len(q) >= self.per_hour:
            return 3600 - (now - q[0])
        q.append(now)
        if len(self._hits) > 5000:                              # sprzątanie nieaktywnych
            for uid in [u for u, d in self._hits.items() if not d or now - d[-1] > 3600]:
                self._hits.pop(uid, None)
        return 0.0


def fmt_wait(seconds: float) -> str:
    s = int(seconds) + 1
    return f"{s} s" if s < 90 else f"{s // 60 + 1} min"


# ───────────────────────── usługa czatu ─────────────────────────

class ChatService:
    def __init__(self, client: discord.Client, dcfg, ai_cfg: AIConfig, knowledge: Knowledge,
                 log: Callable[[str], None], quiet: Callable[[str], None] | None = None,
                 get_facts: Callable[[], dict | None] = lambda: None,
                 accounts: AccountStore | None = None, modstore: ModStore | None = None,
                 login: LoginService | None = None) -> None:
        self.accounts, self.modstore, self.login = accounts, modstore, login
        self.limiter_own = RateLimiter(ai_cfg.own_rate_per_hour, ai_cfg.cooldown)
        self.client, self.d, self.cfg, self.kb = client, dcfg, ai_cfg, knowledge
        self.log, self.quiet, self.get_facts = log, quiet or log, get_facts
        self.ai = AIClient(ai_cfg) if ai_cfg.enabled else None
        self.limiter = RateLimiter(ai_cfg.rate_per_hour, ai_cfg.cooldown)
        self.sem = asyncio.Semaphore(ai_cfg.concurrency)
        self._locks: dict[int, asyncio.Lock] = {}
        self._starters: dict[int, int | None] = {}              # wątek -> ID autora pierwszej wiadomości
        self._notice_at: dict[tuple, float] = {}

    # ----- routing -----

    def _channel(self, guild: discord.Guild, kind: str) -> discord.TextChannel | None:
        d = self.d
        if kind == "support":
            return find_channel(guild, d.support_category, d.support_channel, d.support_channel_id, self.quiet)
        return find_channel(guild, d.support_category, d.talk_channel, d.talk_channel_id, self.quiet)

    def route(self, message: discord.Message) -> str | None:
        """'support' | 'support_thread' | 'talk' | None."""
        ch, guild = message.channel, message.guild
        if guild is None:
            return None
        if self.d.guild_id and guild.id != self.d.guild_id:
            return None
        if isinstance(ch, discord.Thread):
            parent = ch.parent
            sup = self._channel(guild, "support")
            return "support_thread" if parent is not None and sup is not None and parent.id == sup.id else None
        if isinstance(ch, discord.TextChannel):
            sup, talk = self._channel(guild, "support"), self._channel(guild, "talk")
            if sup is not None and ch.id == sup.id:
                return "support"
            if talk is not None and ch.id == talk.id:
                return "talk"
        return None

    def _mentioned(self, message: discord.Message) -> bool:
        me = self.client.user
        return me is not None and any(u.id == me.id for u in message.mentions)

    async def _is_reply_to_bot(self, message: discord.Message) -> bool:
        ref = message.reference
        if ref is None or ref.message_id is None:
            return False
        target = ref.resolved if isinstance(ref.resolved, discord.Message) else None
        if target is None:
            try:
                target = await message.channel.fetch_message(ref.message_id)
            except discord.HTTPException:
                return False
        me = self.client.user
        return me is not None and target.author.id == me.id

    async def _thread_starter(self, thread: discord.Thread) -> int | None:
        """Autor pierwszej wiadomości, z której powstał wątek (None, gdy nieznany/usunięta)."""
        if thread.id in self._starters:
            return self._starters[thread.id]
        uid: int | None = None
        if thread.parent is not None and thread.owner_id == (self.client.user.id if self.client.user else 0):
            try:
                uid = (await thread.parent.fetch_message(thread.id)).author.id
            except discord.HTTPException:
                uid = None
        if len(self._starters) > 2000:
            self._starters.clear()
        self._starters[thread.id] = uid
        return uid

    # ----- wejście -----

    async def handle(self, message: discord.Message) -> None:
        if message.author.bot or message.type not in (discord.MessageType.default, discord.MessageType.reply):
            return
        kind = self.route(message)
        if kind is None:
            return
        me = self.client.user
        text = strip_bot_mention(message.content or "", me.id if me else 0,
                                 message.guild.me.display_name if message.guild and message.guild.me else "")
        mentioned = self._mentioned(message)

        if kind == "support":
            if not (text or message.attachments):
                return
        elif kind == "support_thread":
            starter = await self._thread_starter(message.channel)
            if not (mentioned or message.author.id == starter):
                return
            if not (text or message.attachments):
                return
        else:                                                   # talk
            if not text:
                return
            if self.d.talk_mode != "all" and not (mentioned or await self._is_reply_to_bot(message)):
                return

        uid = message.author.id
        block = self.modstore.ai_block(uid) if self.modstore else None
        if block:
            await self._notice(message, "ai-block", 600, "🚫 Masz zablokowany dostęp do AI na tym serwerze.",
                               per_user=True)
            return
        ai_client, own = self._client_for(uid)
        if ai_client is None:
            if self.accounts is not None and self.accounts.available and self.login is not None:
                await self._notice(message, "login", 120,
                                   "🔐 Żeby rozmawiać z AI, najpierw **zaloguj się** własnym kontem u dostawcy "
                                   "(Claude, ChatGPT, Gemini i inni). Kliknij przycisk poniżej, a potem napisz ponownie.",
                                   per_user=True, view=LoginPromptView(self.login), delete_after=180)
            else:
                await self._notice(message, "ai-off", 600,
                                   "🤖 Moduł AI nie jest jeszcze skonfigurowany (brak klucza API). Napisz do administracji.")
            return
        wait = (self.limiter_own if own else self.limiter).check(uid)
        if wait > 0:
            await self._notice(message, "limit", 60,
                               f"⏳ Zwolnij trochę - spróbuj ponownie za {fmt_wait(wait)}.", per_user=True)
            return

        lock = self._locks.setdefault(message.channel.id, asyncio.Lock())
        if len(self._locks) > 2000:
            self._locks = {k: v for k, v in self._locks.items() if v.locked()}
        async with lock:                                        # kolejne wiadomości w jednym wątku po kolei
            await self._answer(message, kind, text, ai_client, own)

    def _client_for(self, user_id: int):
        """(klient, czy_własny_klucz). Własne konto użytkownika ma pierwszeństwo; klucz serwera tylko gdy
        logowanie jest wyłączone (HOS_AI_REQUIRE_LOGIN=0) albo bot nie umie zapisywać kluczy."""
        if self.accounts is not None:
            acct = self.accounts.get(user_id)
            if acct and acct.provider in PROVIDERS:
                p = PROVIDERS[acct.provider]
                return ProviderClient(p, acct.key, acct.model or p.default_model, self.cfg.timeout), True
        can_login = self.accounts is not None and self.accounts.available
        if self.ai is not None and (not self.cfg.require_login or not can_login):
            return self.ai, False
        return None, False

    async def _notice(self, message: discord.Message, key: str, every: float, text: str,
                      per_user: bool = False, view: discord.ui.View | None = None,
                      delete_after: float | None = None) -> None:
        k = (key, message.author.id if per_user else message.channel.id)
        now = time.monotonic()
        if now - self._notice_at.get(k, -1e9) < every:
            return
        self._notice_at[k] = now
        try:
            kw = {}
            if view is not None:
                kw["view"] = view
            if delete_after:
                kw["delete_after"] = delete_after
            await message.reply(text, mention_author=False, allowed_mentions=discord.AllowedMentions.none(), **kw)
        except discord.HTTPException:
            pass

    # ----- odpowiedź -----

    async def _answer(self, message: discord.Message, kind: str, text: str, ai_client, own: bool = False) -> None:
        label = getattr(ai_client, "label", "AI")
        cap = ai_client.provider.context_cap if own else None
        guild = message.guild
        started = time.monotonic()
        target: discord.abc.Messageable = message.channel
        new_thread = False
        if kind == "support":                                   # nowe pytanie -> nowy wątek
            try:
                target = await message.create_thread(name=thread_title(text or "załącznik"),
                                                     auto_archive_duration=THREAD_ARCHIVE_MIN,
                                                     reason="HackerOS support")
                new_thread = True
                self._starters[target.id] = message.author.id
            except discord.HTTPException as e:
                self.log(f"[{guild.name}] support: nie utworzono wątku ({e}) - odpowiadam w kanale. "
                         f"Nadaj botowi Create Public Threads i Send Messages in Threads")

        try:
            async with target.typing():
                turns = await self._conversation(message, kind, text)
                if not turns:
                    return
                user_turns = [t for r, t in turns if r == "user"]
                ctx = await asyncio.to_thread(self.kb.context_for, user_turns[-1], "\n".join(user_turns[-3:-1]), cap)
                system = build_system("support" if kind != "talk" else "talk", self.get_facts(), ctx.text)
                max_tokens = self.cfg.guide_max_tokens if ctx.guide else self.cfg.max_tokens
                async with self.sem:                            # ograniczenie równoległych zapytań do AI
                    result = await asyncio.to_thread(ai_client.complete, system, merge_turns(turns), max_tokens)
        except AIError as e:
            who = "konto użytkownika" if own else "klucz serwera"
            self.log(f"[{guild.name}] AI ({who}, {label}): błąd {clip(str(e), 160)}"
                     + (" - sprawdź ANTHROPIC_API_KEY" if e.status in (401, 403) and not own else ""))
            await self._send_error(message, target, friendly_error(e, own, label))
            return
        except Exception as e:                                  # noqa: BLE001
            self.log(f"[{guild.name}] BŁĄD czatu ({kind}): {type(e).__name__}: {e}")
            await self._send_error(message, target)
            return

        reply = result.text
        if result.truncated:
            reply += "\n\n*(odpowiedź została skrócona - napisz „dalej”, a ją dokończę)*"
        if kind != "talk" and (new_thread or kind == "support"):
            reply += "\n\n" + disclaimer(label)
        # odpowiedź "reply" tylko tam, gdzie nie ma wątku (talk / awaryjnie support); w wątku zwykła wiadomość
        await self._send(message, target, reply, as_reply=(kind == "talk" or (kind == "support" and not new_thread)))
        ms = int((time.monotonic() - started) * 1000)
        self.log(f"[{guild.name}] 💬 {kind}: użytkownik {message.author.id} · {label} · {result.input_tokens}→{result.output_tokens} tok. "
                 f"· {ms} ms · źródła: {len(ctx.sources)}{' · poradnik' if ctx.guide else ''}")

    async def _conversation(self, message: discord.Message, kind: str, text: str) -> list[tuple[str, str]]:
        me_id = self.client.user.id if self.client.user else 0
        if kind == "support_thread":
            thread = message.channel
            # w wątku założonym z wiadomości pierwsze pytanie NIE jest w historii wątku (to wiadomość
            # systemowa "thread starter"), więc dołączamy je osobno z kanału nadrzędnego
            hist = [m async for m in thread.history(limit=HISTORY_MESSAGES)
                    if m.type in (discord.MessageType.default, discord.MessageType.reply)]
            hist.reverse()
            if not any(m.id == message.id for m in hist):
                hist.append(message)
            if thread.parent is not None and not any(m.id == thread.id for m in hist):
                try:
                    hist.insert(0, await thread.parent.fetch_message(thread.id))
                except discord.HTTPException:
                    pass                                        # pytanie usunięte - działamy na samej historii wątku
        elif kind == "talk":
            hist, cur, depth = [message], message, 0
            while cur.reference and cur.reference.message_id and depth < REPLY_CHAIN_DEPTH:
                prev = cur.reference.resolved if isinstance(cur.reference.resolved, discord.Message) else None
                if prev is None:
                    try:
                        prev = await message.channel.fetch_message(cur.reference.message_id)
                    except discord.HTTPException:
                        break
                hist.append(prev)
                cur, depth = prev, depth + 1
            hist.reverse()
        else:
            hist = [message]

        humans = {m.author.id for m in hist if m.author.id != me_id}
        multi = len(humans) > 1
        turns: list[tuple[str, str]] = []
        for m in hist:
            if m.author.id == me_id:
                turns.append(("assistant", re.sub(r"\n*-# 🤖.*$", "", m.content or "", flags=re.S).strip()))
                continue
            body = m.content or ""
            body = strip_bot_mention(body, me_id, message.guild.me.display_name if message.guild and message.guild.me else "")
            body = clip(body, MAX_USER_CHARS) if body else ""
            extra = await self._attachments(m)
            full = "\n\n".join(x for x in (body, extra) if x)
            if multi and full:
                full = f"{m.author.display_name}: {full}"
            turns.append(("user", full))
        return turns

    async def _attachments(self, m: discord.Message) -> str:
        """Treść małych plików tekstowych (logi!) dołączonych do wiadomości."""
        out = []
        for att in m.attachments[:MAX_ATTACHMENTS]:
            name = att.filename or "plik"
            is_text = (att.content_type or "").startswith("text/") or name.lower().endswith(TEXT_EXT)
            if not is_text:
                out.append(f"[załącznik: {name} - nieobsługiwany typ pliku]")
                continue
            if att.size > MAX_ATTACHMENT_BYTES:
                out.append(f"[załącznik: {name} - za duży ({att.size // 1024} KB), poproś o fragment z błędem]")
                continue
            try:
                raw = (await att.read()).decode("utf-8", errors="replace")
            except discord.HTTPException:
                continue
            if len(raw) > 12_000:                               # początek + koniec (w logach koniec bywa najważniejszy)
                raw = raw[:5000] + "\n[... środek pominięty ...]\n" + raw[-6000:]
            out.append(f"[załącznik: {name}]\n```\n{raw.replace('```', '´´´')}\n```")
        return "\n\n".join(out)

    # ----- wysyłka -----

    async def _send(self, message: discord.Message, target: discord.abc.Messageable, text: str,
                    as_reply: bool) -> None:
        none = discord.AllowedMentions.none()
        chunks = split_reply(text)
        file = None
        if len(chunks) > MAX_CHUNKS:                            # za długie na czat: początek + plik
            file = discord.File(io.BytesIO(text.encode("utf-8")), filename="hackeros-answer.md")
            chunks = chunks[:1] + ["📎 Pełna odpowiedź jest zbyt długa na czat - znajdziesz ją w załączonym pliku."]
        try:
            for i, chunk in enumerate(chunks):
                kw = {"allowed_mentions": none}
                if file is not None and i == len(chunks) - 1:
                    kw["file"] = file
                if i == 0 and as_reply:
                    await message.reply(chunk, mention_author=False, **kw)
                else:
                    await target.send(chunk, **kw)
        except discord.Forbidden:
            if file is not None:                                # brak Attach Files: wyślij kolejne kawałki zamiast pliku
                self.log(f"[{message.guild.name}] brak uprawnienia Attach Files - wysyłam odpowiedź w częściach")
                for chunk in split_reply(text)[:MAX_CHUNKS + 3]:
                    await target.send(chunk, allowed_mentions=none)
            else:
                raise

    async def _send_error(self, message: discord.Message, target: discord.abc.Messageable,
                          msg: str = "⚠️ Nie udało mi się teraz uzyskać odpowiedzi. Spróbuj ponownie za chwilę "
                                     "albo zawołaj administrację.") -> None:
        try:
            if target is message.channel:
                await message.reply(msg, mention_author=False, allowed_mentions=discord.AllowedMentions.none())
            else:
                await target.send(msg)
        except discord.HTTPException:
            pass
