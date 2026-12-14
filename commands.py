from __future__ import annotations

import asyncio
import dataclasses
import platform
import time
from datetime import datetime, timedelta, timezone

import discord
from discord import app_commands

from ai_accounts import mask_key
from ai_providers import PROVIDERS, list_models
from ai import AIError
from dc_common import BRAND_COLOR, clip, find_category, find_channel, find_role
from knowledge import H_SHARP_REPO
from modtools import fmt_duration, has_perm, parse_duration, target_error
from stats import STAT_KEYS, STAT_LABELS
from version import VERSION

NO_MENTIONS = discord.AllowedMentions.none()
RED, GREEN, ORANGE = 0xE74C3C, 0x2ECC71, 0xF39C12

HELP = {
    "user": ("👤 Dla wszystkich", [
        ("/help", "ta lista"), ("/ai login", "zaloguj się do AI (Claude, ChatGPT, Gemini i inni)"),
        ("/ai status", "Twoje konto AI"), ("/ai model · /ai models", "zmień / zobacz modele"),
        ("/ai logout", "usuń swój klucz API"), ("/docs <fraza>", "szukaj w dokumentacji HackerOS"),
        ("/release", "najnowsze wydanie HackerOS"), ("/hsharp", "najnowsza wersja H# z GitHuba"),
        ("/stats", "statystyki serwera i systemu"), ("/rules", "regulamin"),
        ("/partnership", "jak zostać partnerem"), ("/report <osoba> <powód>", "zgłoś naruszenie moderatorom"),
        ("/serverinfo · /userinfo · /avatar", "informacje o serwerze i użytkownikach"),
        ("/ping · /about", "stan i wersja bota")]),
    "mod": ("🛡️ Moderatorzy", [
        ("/mod warn · warnings · delwarn · clearwarnings", "ostrzeżenia"),
        ("/mod timeout · untimeout", "wyciszenie (do 28 dni)"), ("/mod kick · ban · unban", "wyrzucanie i bany"),
        ("/mod purge <ile> [osoba]", "kasowanie wiadomości (do 100)"),
        ("/mod slowmode · lock · unlock", "tryb powolny i blokada kanału")]),
    "admin": ("⚙️ Administracja", [
        ("/admin status · config", "diagnostyka i konfiguracja bota"),
        ("/admin refresh · resync", "odśwież kanały / zarejestruj komendy od nowa"),
        ("/admin say <kanał> <tekst>", "wyślij wiadomość jako bot"),
        ("/admin aiblock · aiunblock · ailogout · aiusers", "zarządzanie dostępem do AI"),
        ("/admin avatar · banner", "profil bota (także animowany GIF - patrz opis komendy)")]),
}


def _ok(embed: discord.Embed | None = None, **kw):
    return {"ephemeral": True, **({"embed": embed} if embed else {}), **kw}


def _ts(dt: datetime | None, style: str = "R") -> str:
    return discord.utils.format_dt(dt, style) if dt else "-"


def register_commands(bot) -> app_commands.CommandTree:
    """Tworzy drzewo komend powiązane z `bot` (Manager). Zwraca CommandTree (jeszcze niezsynchronizowane)."""
    tree = app_commands.CommandTree(bot)
    d = bot.dcfg

    # ───────────── kontrola uprawnień ─────────────

    def needs(*names: str, any_of: bool = True):
        async def predicate(i: discord.Interaction) -> bool:
            if isinstance(i.user, discord.Member) and has_perm(i.user, *names, any_of=any_of):
                return True
            raise app_commands.MissingPermissions(list(names))
        return app_commands.check(predicate)

    def is_admin():
        return needs("administrator", "manage_guild")

    @tree.error
    async def on_error(i: discord.Interaction, error: app_commands.AppCommandError) -> None:
        if isinstance(error, app_commands.MissingPermissions):
            msg = "🚫 Nie masz uprawnień do tej komendy."
        elif isinstance(error, app_commands.CommandOnCooldown):
            msg = f"⏳ Spróbuj ponownie za {error.retry_after:.0f} s."
        else:
            cause = getattr(error, "original", error)
            bot.log(f"BŁĄD komendy /{i.command.qualified_name if i.command else '?'}: {type(cause).__name__}: {clip(str(cause), 200)}")
            msg = "⚠️ Coś poszło nie tak. Spróbuj ponownie za chwilę."
        try:
            if i.response.is_done():
                await i.followup.send(msg, ephemeral=True)
            else:
                await i.response.send_message(msg, ephemeral=True)
        except discord.HTTPException:
            pass

    def audit(i: discord.Interaction, action: str, target, detail: str = "") -> None:
        name = getattr(target, "id", target)
        bot.log(f"[{i.guild.name}] 🔨 {action}: {i.user} ({i.user.id}) → {name}" + (f" · {clip(detail, 150)}" if detail else ""))

    async def dm(user: discord.abc.User, text: str) -> bool:
        try:
            await user.send(text)
            return True
        except discord.HTTPException:
            return False

    # ───────────── komendy dla wszystkich ─────────────

    @tree.command(name="help", description="Lista komend bota")
    async def help_cmd(i: discord.Interaction) -> None:
        emb = discord.Embed(title=f"📖 HackerOS Manager v{VERSION} - komendy", color=BRAND_COLOR)
        for key, (title, rows) in HELP.items():
            if key == "mod" and not (isinstance(i.user, discord.Member) and has_perm(i.user, "moderate_members", "kick_members", "ban_members", "manage_messages")):
                continue
            if key == "admin" and not (isinstance(i.user, discord.Member) and has_perm(i.user, "administrator", "manage_guild")):
                continue
            emb.add_field(name=title, value="\n".join(f"`{c}` - {t}" for c, t in rows), inline=False)
        await i.response.send_message(**_ok(emb))

    @tree.command(name="ping", description="Sprawdź, czy bot działa i jakie ma opóźnienie")
    async def ping(i: discord.Interaction) -> None:
        await i.response.send_message(f"🏓 Pong! {bot.latency * 1000:.0f} ms", ephemeral=True)

    @tree.command(name="about", description="Wersja i informacje o bocie")
    async def about(i: discord.Interaction) -> None:
        up = timedelta(seconds=int(time.time() - bot.started_at))
        emb = discord.Embed(title=f"🤖 HackerOS Manager v{VERSION}", color=BRAND_COLOR,
                            description="Bot społeczności HackerOS: dokumentacja, partnerstwa, support AI, statystyki i moderacja.")
        emb.add_field(name="Działa od", value=fmt_duration(up), inline=True)
        emb.add_field(name="Serwery", value=str(len(bot.guilds)), inline=True)
        emb.add_field(name="Wersje", value=f"Python {platform.python_version()} · discord.py {discord.__version__}", inline=False)
        emb.add_field(name="Linki", inline=False, value=f"[Strona HackerOS]({d.site_url.rstrip('/')}/Home-page.html) · "
                                                          "[GitHub](https://github.com/HackerOS-Linux-System)")
        await i.response.send_message(**_ok(emb))

    @tree.command(name="serverinfo", description="Informacje o serwerze")
    @app_commands.guild_only()
    async def serverinfo(i: discord.Interaction) -> None:
        g = i.guild
        emb = discord.Embed(title=g.name, color=BRAND_COLOR)
        emb.add_field(name="Właściciel", value=f"<@{g.owner_id}>", inline=True)
        emb.add_field(name="Członkowie", value=str(g.member_count), inline=True)
        emb.add_field(name="Utworzony", value=_ts(g.created_at, "D"), inline=True)
        emb.add_field(name="Kanały", value=f"{len(g.text_channels)} tekstowych · {len(g.voice_channels)} głosowych · {len(g.categories)} kategorii", inline=False)
        emb.add_field(name="Role", value=str(len(g.roles)), inline=True)
        emb.add_field(name="Boosty", value=f"{g.premium_subscription_count} (poziom {g.premium_tier})", inline=True)
        if g.icon:
            emb.set_thumbnail(url=g.icon.url)
        emb.set_footer(text=f"ID: {g.id}")
        await i.response.send_message(**_ok(emb))

    @tree.command(name="userinfo", description="Informacje o użytkowniku")
    @app_commands.describe(user="Osoba (domyślnie Ty)")
    @app_commands.guild_only()
    async def userinfo(i: discord.Interaction, user: discord.Member | None = None) -> None:
        u = user or i.user
        emb = discord.Embed(title=str(u), color=u.color if u.color.value else BRAND_COLOR)
        emb.set_thumbnail(url=u.display_avatar.url)
        emb.add_field(name="Konto utworzone", value=_ts(u.created_at, "D"), inline=True)
        emb.add_field(name="Dołączył", value=_ts(u.joined_at, "D"), inline=True)
        roles = [r.mention for r in reversed(u.roles) if not r.is_default()]
        emb.add_field(name=f"Role ({len(roles)})", value=clip(" ".join(roles[:15]) or "-", 1000), inline=False)
        if u.timed_out_until:
            emb.add_field(name="Wyciszony do", value=_ts(u.timed_out_until), inline=True)
        if isinstance(i.user, discord.Member) and has_perm(i.user, "moderate_members"):
            emb.add_field(name="Ostrzeżenia", value=str(len(bot.modstore.warnings(i.guild.id, u.id))), inline=True)
        emb.set_footer(text=f"ID: {u.id}")
        await i.response.send_message(**_ok(emb))

    @tree.command(name="avatar", description="Pokaż avatar użytkownika")
    @app_commands.describe(user="Osoba (domyślnie Ty)")
    async def avatar(i: discord.Interaction, user: discord.User | None = None) -> None:
        u = user or i.user
        emb = discord.Embed(title=f"Avatar: {u}", color=BRAND_COLOR).set_image(url=u.display_avatar.url)
        await i.response.send_message(**_ok(emb))

    @tree.command(name="stats", description="Statystyki serwera i systemu HackerOS")
    @app_commands.guild_only()
    async def stats(i: discord.Interaction) -> None:
        await i.response.defer(ephemeral=True)
        values = await bot.collect_stats(i.guild)
        lang = d.lang
        emb = discord.Embed(title="📊 Statystyki", color=BRAND_COLOR)
        for key in STAT_KEYS:
            if key in values:
                emoji, label = STAT_LABELS.get(lang, STAT_LABELS["en"])[key]
                emb.add_field(name=f"{emoji} {label}", value=values[key], inline=True)
        await i.followup.send(embed=emb, ephemeral=True)

    @tree.command(name="release", description="Najnowsze wydanie HackerOS")
    async def release(i: discord.Interaction) -> None:
        rel = getattr(bot, "releases", None)
        if not rel:
            await i.response.send_message("Nie mam jeszcze danych o wydaniach (trwa pierwsza synchronizacja).", ephemeral=True)
            return
        await i.response.send_message(**_ok(rel[0][1].copy()))

    @tree.command(name="hsharp", description="Najnowsza wersja języka H# (z GitHuba)")
    async def hsharp(i: discord.Interaction) -> None:
        await i.response.defer(ephemeral=True)
        info = await asyncio.to_thread(bot.knowledge.gh.get, H_SHARP_REPO)
        if info is None:
            await i.followup.send("Nie udało się teraz pobrać danych z GitHuba. Spróbuj za chwilę.", ephemeral=True)
            return
        emb = discord.Embed(title="H# (H-Sharp)", url=f"https://github.com/{H_SHARP_REPO}", color=BRAND_COLOR,
                            description=info.description or "Język programowania HackerOS.")
        if info.tag:
            emb.add_field(name="Najnowsza wersja", value=f"`{info.tag}`" + (f" ({info.published})" if info.published else ""), inline=True)
        else:
            emb.add_field(name="Najnowsza wersja", value="nie udało się ustalić", inline=True)
        emb.add_field(name="Gałąź", value=f"`{info.branch}`", inline=True)
        if info.notes:
            emb.add_field(name="Notatki wydania", value=clip(info.notes, 900), inline=False)
        emb.set_footer(text="Poradnik składni: napisz do bota na #talk-about-hackeros, np. „napisz poradnik o składni H#”")
        await i.followup.send(embed=emb, ephemeral=True)

    @tree.command(name="docs", description="Szukaj w dokumentacji HackerOS")
    @app_commands.describe(query="Czego szukasz, np. instalacja pakietów")
    async def docs(i: discord.Interaction, query: app_commands.Range[str, 2, 100]) -> None:
        hits = await asyncio.to_thread(lambda: bot.knowledge.index().search(query, 3000))
        if not hits:
            await i.response.send_message("Nic nie znalazłem w dokumentacji. Spróbuj innych słów albo zapytaj na #support.", ephemeral=True)
            return
        emb = discord.Embed(title=f"📚 Dokumentacja: {clip(query, 80)}", color=BRAND_COLOR)
        for c in hits[:4]:
            body = c.text.split("\n", 1)[1] if c.text.startswith("#") and "\n" in c.text else c.text
            emb.add_field(name=clip(f"{c.title} › {c.heading}", 250), value=clip(body, 350) or "-", inline=False)
        emb.set_footer(text="Pełna dokumentacja na stronie HackerOS. Pytania? Zapytaj bota AI na #support.")
        await i.response.send_message(**_ok(emb))

    @tree.command(name="rules", description="Gdzie jest regulamin serwera")
    @app_commands.guild_only()
    async def rules(i: discord.Interaction) -> None:
        ch = find_channel(i.guild, d.category, d.rules_channel, d.rules_channel_id, bot.mirror.quiet)
        await i.response.send_message(f"📜 Regulamin: {ch.mention}" if ch else "Nie znalazłem kanału z regulaminem.", ephemeral=True)

    @tree.command(name="partnership", description="Jak zostać partnerem HackerOS")
    @app_commands.guild_only()
    async def partnership(i: discord.Interaction) -> None:
        req = find_channel(i.guild, d.partner_category, d.partner_req_channel, d.partner_req_channel_id, bot.mirror.quiet)
        cr = find_channel(i.guild, d.partner_category, d.partner_create_channel, d.partner_create_channel_id, bot.mirror.quiet)
        role = find_role(i.guild, d.partner_role, d.partner_role_id)
        lines = ["🤝 **Partnerstwo z HackerOS**"]
        if req:
            lines.append(f"1. Przeczytaj wymagania: {req.mention}")
        if cr:
            lines.append(f"2. Otwórz ticket: {cr.mention}")
        if role:
            lines.append(f"Możesz też napisać prywatnie do osoby z rolą **{role.name}**.")
        await i.response.send_message("\n".join(lines), ephemeral=True)

    reports: dict[int, float] = {}

    @tree.command(name="report", description="Zgłoś naruszenie regulaminu moderatorom")
    @app_commands.describe(user="Kogo dotyczy zgłoszenie", reason="Co się stało")
    @app_commands.guild_only()
    async def report(i: discord.Interaction, user: discord.Member, reason: app_commands.Range[str, 5, 500]) -> None:
        now = time.monotonic()
        if now - reports.get(i.user.id, -1e9) < 60:
            await i.response.send_message("⏳ Zgłoszenie możesz wysłać raz na minutę.", ephemeral=True)
            return
        channels = bot.log_channels()
        if not channels:
            await i.response.send_message("Nie mogę teraz przekazać zgłoszenia - napisz do moderatora.", ephemeral=True)
            return
        reports[i.user.id] = now
        emb = discord.Embed(title="🚨 Nowe zgłoszenie", color=RED, timestamp=datetime.now(timezone.utc))
        emb.add_field(name="Zgłasza", value=f"{i.user.mention} ({i.user.id})", inline=True)
        emb.add_field(name="Dotyczy", value=f"{user.mention} ({user.id})", inline=True)
        emb.add_field(name="Kanał", value=i.channel.mention if hasattr(i.channel, "mention") else "-", inline=True)
        emb.add_field(name="Powód", value=clip(reason, 1000), inline=False)
        for ch in channels:
            try:
                await ch.send(embed=emb, allowed_mentions=NO_MENTIONS)
            except discord.HTTPException:
                pass
        bot.log(f"[{i.guild.name}] 🚨 zgłoszenie: {i.user.id} → {user.id}")
        await i.response.send_message("✅ Dziękujemy, zgłoszenie trafiło do moderatorów.", ephemeral=True)

    # ───────────── /ai ─────────────

    ai = app_commands.Group(name="ai", description="Twoje konto AI (logowanie, model)", guild_only=True)

    @ai.command(name="login", description="Zaloguj się do AI: Claude, ChatGPT, Gemini i inni")
    async def ai_login(i: discord.Interaction) -> None:
        await bot.login_svc.start(i)

    @ai.command(name="logout", description="Usuń swój klucz API z bota")
    async def ai_logout(i: discord.Interaction) -> None:
        removed = bot.accounts.remove(i.user.id)
        if removed:
            bot.log(f"🔐 użytkownik {i.user.id} wylogował się z AI")
        await i.response.send_message("✅ Wylogowano - Twój klucz został usunięty." if removed else "Nie byłeś zalogowany.", ephemeral=True)

    @ai.command(name="status", description="Pokaż swoje konto AI")
    async def ai_status(i: discord.Interaction) -> None:
        acct = bot.accounts.get(i.user.id)
        emb = discord.Embed(title="🤖 Twoje konto AI", color=BRAND_COLOR)
        if acct and acct.provider in PROVIDERS:
            p = PROVIDERS[acct.provider]
            emb.add_field(name="Dostawca", value=p.label, inline=True)
            emb.add_field(name="Model", value=f"`{acct.model or p.default_model}`", inline=True)
            emb.add_field(name="Klucz", value=f"`{mask_key(acct.key)}`", inline=True)
        else:
            emb.description = "Nie jesteś zalogowany. Użyj `/ai login`."
        block = bot.modstore.ai_block(i.user.id)
        if block:
            emb.add_field(name="🚫 Dostęp do AI", value="zablokowany przez administrację", inline=False)
        await i.response.send_message(**_ok(emb))

    @ai.command(name="model", description="Ustaw model AI dla swojego konta")
    @app_commands.describe(name="Nazwa modelu (lista: /ai models)")
    async def ai_model(i: discord.Interaction, name: app_commands.Range[str, 2, 100]) -> None:
        ok = bot.accounts.set_model(i.user.id, name.strip())
        await i.response.send_message(f"✅ Model ustawiony: `{name.strip()}`" if ok else "Najpierw zaloguj się: `/ai login`.", ephemeral=True)

    @ai.command(name="models", description="Lista modeli dostępnych dla Twojego klucza")
    async def ai_models(i: discord.Interaction) -> None:
        acct = bot.accounts.get(i.user.id)
        if not acct or acct.provider not in PROVIDERS:
            await i.response.send_message("Najpierw zaloguj się: `/ai login`.", ephemeral=True)
            return
        await i.response.defer(ephemeral=True)
        try:
            models = await asyncio.to_thread(list_models, PROVIDERS[acct.provider], acct.key)
        except AIError as e:
            await i.followup.send(f"❌ Nie udało się pobrać listy modeli: {clip(str(e), 200)}", ephemeral=True)
            return
        shown = "\n".join(f"{'▶ ' if m == acct.model else '  '}{m}" for m in sorted(models)[:60])
        await i.followup.send(f"Modele dla **{PROVIDERS[acct.provider].label}** (▶ = aktualny, ustaw: `/ai model`):\n```\n{clip(shown, 1800)}\n```", ephemeral=True)

    @ai.command(name="providers", description="Obsługiwani dostawcy AI i skąd wziąć klucz")
    async def ai_providers(i: discord.Interaction) -> None:
        emb = discord.Embed(title="🔌 Dostawcy AI", color=BRAND_COLOR,
                            description="Zaloguj się: `/ai login`. Klucz API wygenerujesz u dostawcy:")
        for p in PROVIDERS.values():
            emb.add_field(name=f"{p.emoji} {p.label}", value=f"{p.note}\n[Wygeneruj klucz]({p.key_url})", inline=False)
        await i.response.send_message(**_ok(emb))

    tree.add_command(ai)

    # ───────────── /mod ─────────────

    mod = app_commands.Group(name="mod", description="Narzędzia moderatora", guild_only=True,
                             default_permissions=discord.Permissions(moderate_members=True))

    def check_target(i: discord.Interaction, target) -> str | None:
        return target_error(i.guild, i.user, target, i.guild.me)

    @mod.command(name="warn", description="Ostrzeż użytkownika (zapisane na stałe)")
    @app_commands.describe(user="Kogo ostrzec", reason="Powód")
    @needs("moderate_members", "kick_members", "ban_members")
    async def mod_warn(i: discord.Interaction, user: discord.Member, reason: app_commands.Range[str, 1, 300] = "Brak podanego powodu") -> None:
        if (err := check_target(i, user)):
            await i.response.send_message(f"🚫 {err}", ephemeral=True)
            return
        rec = bot.modstore.add_warning(i.guild.id, user.id, i.user.id, reason)
        total = len(bot.modstore.warnings(i.guild.id, user.id))
        sent = await dm(user, f"⚠️ Otrzymałeś ostrzeżenie na serwerze **{i.guild.name}**.\nPowód: {reason}")
        audit(i, f"warn #{rec['id']}", user, reason)
        await i.response.send_message(f"✅ Ostrzeżenie #{rec['id']} dla {user.mention} (łącznie: {total})." +
                                      ("" if sent else " Nie udało się wysłać wiadomości prywatnej."), ephemeral=True, allowed_mentions=NO_MENTIONS)

    @mod.command(name="warnings", description="Pokaż ostrzeżenia użytkownika")
    @needs("moderate_members", "kick_members", "ban_members")
    async def mod_warnings(i: discord.Interaction, user: discord.Member) -> None:
        ws = bot.modstore.warnings(i.guild.id, user.id)
        if not ws:
            await i.response.send_message(f"{user.mention} nie ma ostrzeżeń.", ephemeral=True, allowed_mentions=NO_MENTIONS)
            return
        lines = [f"`#{w['id']}` {discord.utils.format_dt(datetime.fromtimestamp(w['ts'], timezone.utc), 'd')} · <@{w['mod']}> · {clip(w['reason'], 120)}" for w in ws[-15:]]
        emb = discord.Embed(title=f"Ostrzeżenia: {user} ({len(ws)})", description="\n".join(lines), color=ORANGE)
        await i.response.send_message(**_ok(emb), allowed_mentions=NO_MENTIONS)

    @mod.command(name="delwarn", description="Usuń jedno ostrzeżenie po numerze")
    @app_commands.describe(warning_id="Numer ostrzeżenia (z /mod warnings)")
    @needs("moderate_members", "kick_members", "ban_members")
    async def mod_delwarn(i: discord.Interaction, warning_id: int) -> None:
        ok = bot.modstore.delete_warning(i.guild.id, warning_id)
        if ok:
            audit(i, f"delwarn #{warning_id}", "-")
        await i.response.send_message("✅ Usunięto." if ok else "Nie ma takiego ostrzeżenia.", ephemeral=True)

    @mod.command(name="clearwarnings", description="Usuń wszystkie ostrzeżenia użytkownika")
    @needs("kick_members", "ban_members")
    async def mod_clearwarnings(i: discord.Interaction, user: discord.Member) -> None:
        n = bot.modstore.clear_warnings(i.guild.id, user.id)
        audit(i, "clearwarnings", user, f"{n} szt.")
        await i.response.send_message(f"✅ Usunięto {n} ostrzeżeń.", ephemeral=True)

    @mod.command(name="timeout", description="Wycisz użytkownika na określony czas")
    @app_commands.describe(user="Kogo wyciszyć", duration="Czas: 10m, 2h, 1d, 1w (maks. 28 dni)", reason="Powód")
    @needs("moderate_members")
    async def mod_timeout(i: discord.Interaction, user: discord.Member, duration: str, reason: app_commands.Range[str, 1, 300] = "Brak podanego powodu") -> None:
        td = parse_duration(duration)
        if td is None:
            await i.response.send_message("❌ Zły czas. Przykłady: `10m`, `2h`, `1d12h`, `1w` (maks. 28 dni).", ephemeral=True)
            return
        if (err := check_target(i, user)):
            await i.response.send_message(f"🚫 {err}", ephemeral=True)
            return
        await user.timeout(td, reason=f"{i.user}: {reason}")
        await dm(user, f"🔇 Zostałeś wyciszony na **{fmt_duration(td)}** na serwerze **{i.guild.name}**.\nPowód: {reason}")
        audit(i, f"timeout {fmt_duration(td)}", user, reason)
        await i.response.send_message(f"✅ {user.mention} wyciszony na {fmt_duration(td)}.", ephemeral=True, allowed_mentions=NO_MENTIONS)

    @mod.command(name="untimeout", description="Zdejmij wyciszenie")
    @needs("moderate_members")
    async def mod_untimeout(i: discord.Interaction, user: discord.Member) -> None:
        if (err := check_target(i, user)):
            await i.response.send_message(f"🚫 {err}", ephemeral=True)
            return
        await user.timeout(None, reason=f"{i.user}: zdjęcie wyciszenia")
        audit(i, "untimeout", user)
        await i.response.send_message(f"✅ Zdjęto wyciszenie z {user.mention}.", ephemeral=True, allowed_mentions=NO_MENTIONS)

    @mod.command(name="kick", description="Wyrzuć użytkownika z serwera")
    @needs("kick_members")
    async def mod_kick(i: discord.Interaction, user: discord.Member, reason: app_commands.Range[str, 1, 300] = "Brak podanego powodu") -> None:
        if (err := check_target(i, user)):
            await i.response.send_message(f"🚫 {err}", ephemeral=True)
            return
        await dm(user, f"👢 Zostałeś wyrzucony z serwera **{i.guild.name}**.\nPowód: {reason}")
        await user.kick(reason=f"{i.user}: {reason}")
        audit(i, "kick", user, reason)
        await i.response.send_message(f"✅ Wyrzucono {user}.", ephemeral=True)

    @mod.command(name="ban", description="Zbanuj użytkownika (także spoza serwera po ID)")
    @app_commands.describe(user="Kogo zbanować", reason="Powód", delete_days="Ile dni wiadomości usunąć (0-7)")
    @needs("ban_members")
    async def mod_ban(i: discord.Interaction, user: discord.User, reason: app_commands.Range[str, 1, 300] = "Brak podanego powodu",
                      delete_days: app_commands.Range[int, 0, 7] = 0) -> None:
        member = i.guild.get_member(user.id) or user
        if (err := check_target(i, member)):
            await i.response.send_message(f"🚫 {err}", ephemeral=True)
            return
        await dm(user, f"🔨 Zostałeś zbanowany na serwerze **{i.guild.name}**.\nPowód: {reason}")
        await i.guild.ban(user, reason=f"{i.user}: {reason}", delete_message_seconds=delete_days * 86400)
        audit(i, "ban", user, reason)
        await i.response.send_message(f"✅ Zbanowano {user}.", ephemeral=True)

    @mod.command(name="unban", description="Odbanuj użytkownika po ID")
    @app_commands.describe(user_id="ID użytkownika", reason="Powód")
    @needs("ban_members")
    async def mod_unban(i: discord.Interaction, user_id: str, reason: app_commands.Range[str, 1, 300] = "Brak podanego powodu") -> None:
        if not user_id.strip().isdigit():
            await i.response.send_message("❌ Podaj numeryczne ID użytkownika.", ephemeral=True)
            return
        try:
            await i.guild.unban(discord.Object(id=int(user_id)), reason=f"{i.user}: {reason}")
        except discord.NotFound:
            await i.response.send_message("Ten użytkownik nie jest zbanowany.", ephemeral=True)
            return
        audit(i, "unban", user_id, reason)
        await i.response.send_message("✅ Odbanowano.", ephemeral=True)

    @mod.command(name="purge", description="Usuń ostatnie wiadomości na kanale (do 100)")
    @app_commands.describe(count="Ile wiadomości przejrzeć (1-100)", user="Usuń tylko wiadomości tej osoby")
    @needs("manage_messages")
    async def mod_purge(i: discord.Interaction, count: app_commands.Range[int, 1, 100], user: discord.Member | None = None) -> None:
        ch = i.channel
        if not hasattr(ch, "purge"):
            await i.response.send_message("Tej komendy nie da się użyć na tym kanale.", ephemeral=True)
            return
        if not ch.permissions_for(i.guild.me).manage_messages:
            await i.response.send_message("🚫 Bot nie ma tu uprawnienia *Manage Messages*.", ephemeral=True)
            return
        await i.response.defer(ephemeral=True)
        deleted = await ch.purge(limit=count, check=(lambda m: m.author.id == user.id) if user else (lambda m: True),
                                 reason=f"{i.user}: purge")
        audit(i, "purge", getattr(ch, "id", "-"), f"{len(deleted)} wiad." + (f" od {user.id}" if user else ""))
        await i.followup.send(f"🧹 Usunięto {len(deleted)} wiadomości.", ephemeral=True)

    @mod.command(name="slowmode", description="Ustaw tryb powolny kanału (0 = wyłącz)")
    @app_commands.describe(seconds="Sekundy między wiadomościami (0-21600)")
    @needs("manage_channels", "manage_messages")
    async def mod_slowmode(i: discord.Interaction, seconds: app_commands.Range[int, 0, 21600]) -> None:
        if not isinstance(i.channel, discord.TextChannel):
            await i.response.send_message("Tylko na zwykłych kanałach tekstowych.", ephemeral=True)
            return
        await i.channel.edit(slowmode_delay=seconds, reason=f"{i.user}: slowmode")
        audit(i, "slowmode", i.channel.id, f"{seconds}s")
        await i.response.send_message(f"🐢 Tryb powolny: {seconds} s." if seconds else "✅ Tryb powolny wyłączony.", ephemeral=True)

    async def set_lock(i: discord.Interaction, locked: bool) -> None:
        ch = i.channel
        if not isinstance(ch, discord.TextChannel):
            await i.response.send_message("Tylko na zwykłych kanałach tekstowych.", ephemeral=True)
            return
        everyone = i.guild.default_role
        ow = ch.overwrites_for(everyone)
        ow.send_messages = False if locked else None
        await ch.set_permissions(everyone, overwrite=ow, reason=f"{i.user}: {'lock' if locked else 'unlock'}")
        audit(i, "lock" if locked else "unlock", ch.id)
        await i.response.send_message("🔒 Kanał zablokowany." if locked else "🔓 Kanał odblokowany.")

    @mod.command(name="lock", description="Zablokuj pisanie na tym kanale")
    @needs("manage_channels")
    async def mod_lock(i: discord.Interaction) -> None:
        await set_lock(i, True)

    @mod.command(name="unlock", description="Odblokuj pisanie na tym kanale")
    @needs("manage_channels")
    async def mod_unlock(i: discord.Interaction) -> None:
        await set_lock(i, False)

    tree.add_command(mod)

    # ───────────── /admin ─────────────

    admin = app_commands.Group(name="admin", description="Administracja botem", guild_only=True,
                               default_permissions=discord.Permissions(administrator=True))

    @admin.command(name="status", description="Diagnostyka: wersja, kanały, uprawnienia, AI, GitHub")
    @is_admin()
    async def admin_status(i: discord.Interaction) -> None:
        g = i.guild
        up = timedelta(seconds=int(time.time() - bot.started_at))
        emb = discord.Embed(title=f"⚙️ HackerOS Manager v{VERSION}", color=BRAND_COLOR)
        emb.add_field(name="Działa od", value=fmt_duration(up), inline=True)
        emb.add_field(name="Opóźnienie", value=f"{bot.latency * 1000:.0f} ms", inline=True)
        emb.add_field(name="Intent wiadomości", value="włączony" if bot.intents.message_content else "wyłączony (tylko wzmianki)", inline=True)
        q = bot.quiet if hasattr(bot, "quiet") else bot.mirror.quiet
        checks = [("powitanie", d.category, d.docs_channel, d.docs_channel_id), ("ogłoszenia", d.category, d.announce_channel, d.announce_channel_id),
                  ("regulamin", d.category, d.rules_channel, d.rules_channel_id),
                  ("wymagania partnerstw", d.partner_category, d.partner_req_channel, d.partner_req_channel_id),
                  ("panel partnerstw", d.partner_category, d.partner_create_channel, d.partner_create_channel_id),
                  ("support", d.support_category, d.support_channel, d.support_channel_id),
                  ("talk", d.support_category, d.talk_channel, d.talk_channel_id), ("logi", d.log_category, d.log_channel, d.log_channel_id)]
        rows = []
        for what, cat, name, cid in checks:
            ch = find_channel(g, cat, name, cid, q)
            rows.append(f"{'✅' if ch else '❌'} {what}" + (f" {ch.mention}" if ch else f" - brak `{name}` w `{cat}`"))
        rows.append(f"{'✅' if find_category(g, d.info_category) else '❌'} kategoria statystyk `{d.info_category}`")
        emb.add_field(name="Kanały", value="\n".join(rows), inline=False)
        gh = bot.knowledge.gh._info.get(H_SHARP_REPO)
        ai_lines = [f"Konta użytkowników: **{bot.accounts.count()}**" + ("" if bot.accounts.available else f" (⚠️ zapis kluczy niedostępny: {bot.accounts.box.error})"),
                    f"Klucz serwera: {'tak' if bot.ai_cfg.enabled else 'nie'} · wymagane logowanie: {'tak' if bot.ai_cfg.require_login else 'nie'}",
                    f"H# z GitHuba: {('`' + gh.tag + '`') if gh and gh.tag else 'brak danych'}"]
        emb.add_field(name="AI i wiedza", value="\n".join(ai_lines), inline=False)
        emb.add_field(name="Logi w buforze", value=str(bot.mirror.pending()), inline=True)
        await i.response.send_message(**_ok(emb))

    @admin.command(name="config", description="Pokaż skuteczną konfigurację (bez sekretów)")
    @is_admin()
    async def admin_config(i: discord.Interaction) -> None:
        cfg = dataclasses.asdict(d)
        cfg = {k: v for k, v in cfg.items() if v not in ("", 0, None)}
        ai_cfg = {"model": bot.ai_cfg.model, "max_tokens": bot.ai_cfg.max_tokens, "rate/h": bot.ai_cfg.rate_per_hour,
                  "own_rate/h": bot.ai_cfg.own_rate_per_hour, "require_login": bot.ai_cfg.require_login}
        text = "\n".join(f"{k}: {v}" for k, v in {**cfg, **{f"ai.{k}": v for k, v in ai_cfg.items()}}.items())
        await i.response.send_message(f"```\n{clip(text, 1850)}\n```", ephemeral=True)

    @admin.command(name="refresh", description="Odśwież teraz powitanie, regulamin, partnerstwa i statystyki")
    @is_admin()
    async def admin_refresh(i: discord.Interaction) -> None:
        await i.response.defer(ephemeral=True)
        bot.trigger_refresh()
        try:
            await bot.update_stats(i.guild)
        except (LookupError, PermissionError) as e:
            await i.followup.send(f"Odświeżam kanały i dokumentację. Statystyki pominięte: {e}", ephemeral=True)
            return
        audit(i, "refresh", "-")
        await i.followup.send("✅ Odświeżanie uruchomione (dokumentacja, kanały, statystyki).", ephemeral=True)

    @admin.command(name="resync", description="Zarejestruj komendy slash od nowa")
    @is_admin()
    async def admin_resync(i: discord.Interaction) -> None:
        await i.response.defer(ephemeral=True)
        ok = await bot.sync_commands(i.guild, force=True)
        await i.followup.send("✅ Komendy zarejestrowane ponownie." if ok else "❌ Nie udało się - szczegóły w logach.", ephemeral=True)

    @admin.command(name="say", description="Wyślij wiadomość jako bot")
    @app_commands.describe(channel="Gdzie wysłać", text="Treść (bez pingów)")
    @is_admin()
    async def admin_say(i: discord.Interaction, channel: discord.TextChannel, text: app_commands.Range[str, 1, 1900]) -> None:
        await channel.send(text, allowed_mentions=NO_MENTIONS)
        audit(i, "say", channel.id)
        await i.response.send_message("✅ Wysłano.", ephemeral=True)

    @admin.command(name="aiblock", description="Zablokuj użytkownikowi dostęp do AI")
    @is_admin()
    async def admin_aiblock(i: discord.Interaction, user: discord.Member, reason: app_commands.Range[str, 1, 200] = "Nadużycie") -> None:
        bot.modstore.block_ai(user.id, i.user.id, reason)
        audit(i, "aiblock", user, reason)
        await i.response.send_message(f"🚫 {user.mention} nie może już używać AI.", ephemeral=True, allowed_mentions=NO_MENTIONS)

    @admin.command(name="aiunblock", description="Odblokuj użytkownikowi dostęp do AI")
    @is_admin()
    async def admin_aiunblock(i: discord.Interaction, user: discord.Member) -> None:
        ok = bot.modstore.unblock_ai(user.id)
        if ok:
            audit(i, "aiunblock", user)
        await i.response.send_message("✅ Odblokowano." if ok else "Ta osoba nie była zablokowana.", ephemeral=True)

    @admin.command(name="ailogout", description="Usuń zapisany klucz AI użytkownika (np. po wycieku)")
    @is_admin()
    async def admin_ailogout(i: discord.Interaction, user: discord.Member) -> None:
        ok = bot.accounts.remove(user.id)
        if ok:
            audit(i, "ailogout", user)
        await i.response.send_message("✅ Klucz usunięty." if ok else "Ta osoba nie miała zapisanego klucza.", ephemeral=True)

    @admin.command(name="aiusers", description="Ilu użytkowników jest zalogowanych do AI")
    @is_admin()
    async def admin_aiusers(i: discord.Interaction) -> None:
        await i.response.send_message(f"Zalogowanych: **{bot.accounts.count()}**", ephemeral=True)

    async def read_image(i: discord.Interaction, image: discord.Attachment) -> bytes | None:
        if image.content_type not in ("image/png", "image/jpeg", "image/gif", "image/webp"):
            await i.followup.send("❌ Obsługiwane formaty: PNG, JPG, GIF, WEBP.", ephemeral=True)
            return None
        if image.size > 10 * 1024 * 1024:
            await i.followup.send("❌ Plik jest za duży (maks. 10 MB).", ephemeral=True)
            return None
        return await image.read()

    @admin.command(name="avatar", description="Ustaw avatar bota (PNG/JPG/GIF; animacja zależy od Discorda)")
    @app_commands.describe(image="Obraz; GIF = próba ustawienia animowanego avatara")
    @is_admin()
    async def admin_avatar(i: discord.Interaction, image: discord.Attachment) -> None:
        await i.response.defer(ephemeral=True)
        data = await read_image(i, image)
        if data is None:
            return
        try:
            await bot.user.edit(avatar=data)
        except discord.HTTPException as e:
            await i.followup.send(f"❌ Discord odrzucił avatar: {clip(str(e), 300)}\n(Zmiany avatara są limitowane - spróbuj za godzinę.)", ephemeral=True)
            return
        audit(i, "avatar", "-", image.content_type)
        await i.followup.send(f"✅ Avatar zmieniony ({image.content_type}). Jeśli to GIF, a Discord pokazuje statyczny obraz, "
                              "animacja nie jest dostępna dla tego bota.", ephemeral=True)

    @admin.command(name="banner", description="Ustaw baner bota (PNG/JPG/GIF; animacja zależy od Discorda)")
    @app_commands.describe(image="Obraz banera, najlepiej 680x240")
    @is_admin()
    async def admin_banner(i: discord.Interaction, image: discord.Attachment) -> None:
        await i.response.defer(ephemeral=True)
        data = await read_image(i, image)
        if data is None:
            return
        try:
            await bot.user.edit(banner=data)
        except TypeError:
            await i.followup.send("❌ Ta wersja discord.py nie obsługuje banerów bota. Zaktualizuj: `pip install -U discord.py`.", ephemeral=True)
            return
        except discord.HTTPException as e:
            await i.followup.send(f"❌ Discord odrzucił baner: {clip(str(e), 300)}", ephemeral=True)
            return
        audit(i, "banner", "-", image.content_type)
        await i.followup.send(f"✅ Baner zmieniony ({image.content_type}).", ephemeral=True)

    tree.add_command(admin)
    return tree
