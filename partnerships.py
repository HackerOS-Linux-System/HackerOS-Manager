from __future__ import annotations

import asyncio
import hashlib
import json
import re
from typing import Callable

import discord

from dc_common import (BRAND_COLOR, HISTORY_LIMIT, MARK, clip, find_category, find_channel,
                       find_role, split_sections, sync_messages)

PANEL_RE = re.compile(rf"{re.escape(MARK)} · partnership-panel · ([0-9a-f]{{6}})")
TOPIC_PREFIX = "HackerOS-Manager partnership-ticket"
OWNER_RE = re.compile(r"owner:(\d+)")
INVITE_RE = re.compile(r"(?:discord\.gg|discord(?:app)?\.com/invite)/([A-Za-z0-9-]+)", re.I)
MIN_MEMBERS = 20

OPEN_ID = "hos:partner:open"
CLOSE_ID = "hos:partner:close"
CLAIM_ID = "hos:partner:claim"

# Dokładnie ten tekst publikuje bot na #partnership-requirements. Dwa miejsca są podmieniane na
# prawdziwe wzmianki, jeśli bot znajdzie rolę/kanał: `#create-partnership` i **@Partnerships Manager**.
REQUIREMENTS_TEXT = """\
# **🤝 Wymagania dotyczące partnerstw – HackerOS**

Chcesz nawiązać współpracę z projektem HackerOS? Świetnie! Jesteśmy otwarci na współpracę z różnorodnymi społecznościami, projektami oraz twórcami.

Aby uzyskać partnerstwo, należy spełnić poniższe wymagania.

## **📋 Wymagania**

1. **Aktywność serwera** – serwer Discord musi być aktywny i regularnie rozwijany.

2. **Liczba członków** – minimum 20 użytkowników na serwerze.

3. **Profesjonalizm** – serwer musi posiadać odpowiednią strukturę kanałów i regulamin.

4. **Tematyka** – akceptujemy serwery o dowolnej tematyce, **z wyłączeniem** serwerów o tematyce anime oraz NSFW.

5. **Brak szkodliwych treści** – serwer nie może promować oszustw, malware'u, scamów ani nielegalnych działań.

6. **Wzajemność** – wymagamy umieszczenia reklamy HackerOS na partnerskim serwerze.

7. **Estetyka reklamy** – reklama musi być czytelna, aktualna i zawierać poprawny link zaproszeniowy.

8. **Zaangażowanie** – oczekujemy uczciwej i długoterminowej współpracy.

## **📩 Jak zgłosić się do partnerstwa?**

Aby nawiązać współpracę, możesz skorzystać z jednej z dwóch opcji:

* **Otwórz ticket:** Przejdź na kanał `#create-partnership` i utwórz zgłoszenie w odpowiedniej kategorii.
* **Napisz wiadomość prywatną (PV):** Skontaktuj się bezpośrednio z osobą posiadającą rolę **@Partnerships Manager**.

## **⚖️ Zasady partnerstwa**

* Administracja HackerOS zastrzega sobie prawo do odrzucenia zgłoszenia bez podania przyczyny.

* Partnerstwo może zostać zerwane w przypadku naruszenia ustalonych zasad.

* Usunięcie reklamy HackerOS lub opuszczenie serwera przez osobę reprezentującą serwer partnerski zostanie automatycznie uznane za rezygnację z partnerstwa.

* Obie strony zobowiązują się do przestrzegania ustaleń partnerskich.

* Każde partnerstwo może zostać zweryfikowane przez administrację.

## **🏆 Co oferujemy partnerom?**

* Wzajemną promocję serwerów.

* Możliwość dotarcia do nowych użytkowników.

* Długoterminową współpracę.

* Promocję ciekawych projektów i społeczności.
"""

NO_MENTIONS = discord.AllowedMentions.none()


# ───────────────────────── czyste funkcje (testowalne bez Discorda) ─────────────────────────

def render_requirements(create_channel: discord.abc.GuildChannel | None,
                        role: discord.Role | None) -> list[str]:
    """Treść wymagań podzielona na wiadomości <= 2000 znaków; wzmianki tylko gdy cel istnieje."""
    text = REQUIREMENTS_TEXT
    if create_channel is not None:
        text = text.replace("`#create-partnership`", create_channel.mention)
    if role is not None:
        text = text.replace("**@Partnerships Manager**", f"**{role.mention}**")
    return split_sections(text)


def parse_members(raw: str) -> int | None:
    """'1 200', '1,200', '20+', 'ok. 150' -> liczba; brak cyfr -> None."""
    m = re.search(r"\d[\d\s.,_]*", raw or "")
    if not m:
        return None
    digits = re.sub(r"\D", "", m.group(0))
    return int(digits) if digits else None


def channel_slug(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.casefold()).strip("-")
    return slug[:30] or "user"


def ticket_owner(channel: discord.abc.GuildChannel) -> int | None:
    topic = getattr(channel, "topic", None) or ""
    if not topic.startswith(TOPIC_PREFIX):
        return None
    m = OWNER_RE.search(topic)
    return int(m[1]) if m else None


def panel_embed(req_mention: str | None) -> discord.Embed:
    where = f"w {req_mention}" if req_mention else "na kanale `#partnership-requirements`"
    emb = discord.Embed(
        title="📩 Zgłoszenie partnerstwa z HackerOS",
        description=(
            "Chcesz nawiązać partnerstwo z projektem HackerOS?\n\n"
            f"1. Zapoznaj się z wymaganiami {where}.\n"
            "2. Kliknij przycisk **Otwórz ticket** poniżej.\n"
            "3. Odpowiedz na kilka pytań o Twój serwer - zajmie to chwilę.\n"
            "4. Po wysłaniu formularza powstanie prywatny kanał, w którym "
            "**Partnerships Manager** poda dalsze kroki.\n\n"
            "Masz prawo mieć naraz jeden otwarty ticket."
        ),
        color=BRAND_COLOR,
    )
    emb.set_footer(text=f"{MARK} · partnership-panel · {_digest(emb)}")
    return emb


def _digest(emb: discord.Embed) -> str:
    d = emb.to_dict()
    d.pop("footer", None)
    return hashlib.sha1(json.dumps(d, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:6]


# ───────────────────────── widoki i formularz ─────────────────────────

class PanelView(discord.ui.View):
    """Trwały widok panelu - jeden przycisk otwierający formularz."""

    def __init__(self, svc: "PartnershipService") -> None:
        super().__init__(timeout=None)
        self.svc = svc

    @discord.ui.button(label="Otwórz ticket", emoji="📩", style=discord.ButtonStyle.primary, custom_id=OPEN_ID)
    async def open_ticket(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self.svc.on_open_clicked(interaction)

    async def on_error(self, interaction: discord.Interaction, error: Exception, item) -> None:
        await self.svc.report_error(interaction, "panel partnerstw", error)


class TicketView(discord.ui.View):
    """Trwały widok ticketu: zamknięcie i przejęcie zgłoszenia."""

    def __init__(self, svc: "PartnershipService") -> None:
        super().__init__(timeout=None)
        self.svc = svc

    @discord.ui.button(label="Przejmij", emoji="🙋", style=discord.ButtonStyle.secondary, custom_id=CLAIM_ID)
    async def claim(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self.svc.on_claim(interaction)

    @discord.ui.button(label="Zamknij ticket", emoji="🔒", style=discord.ButtonStyle.danger, custom_id=CLOSE_ID)
    async def close(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self.svc.on_close_clicked(interaction)

    async def on_error(self, interaction: discord.Interaction, error: Exception, item) -> None:
        await self.svc.report_error(interaction, "ticket partnerstwa", error)


class ConfirmCloseView(discord.ui.View):
    def __init__(self, svc: "PartnershipService") -> None:
        super().__init__(timeout=60)
        self.svc = svc

    @discord.ui.button(label="Tak, zamknij", style=discord.ButtonStyle.danger)
    async def yes(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self.svc.close_ticket(interaction)
        self.stop()

    @discord.ui.button(label="Anuluj", style=discord.ButtonStyle.secondary)
    async def no(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.edit_message(content="Anulowano - ticket zostaje otwarty.", view=None)
        self.stop()


class PartnershipModal(discord.ui.Modal, title="Zgłoszenie partnerstwa"):
    server_name = discord.ui.TextInput(
        label="Nazwa Twojego serwera", placeholder="np. Linux Polska", max_length=100)
    invite = discord.ui.TextInput(
        label="Stały link zaproszeniowy do serwera", placeholder="https://discord.gg/...", max_length=100)
    members = discord.ui.TextInput(
        label="Ile osób jest na serwerze? (min. 20)", placeholder="np. 150", max_length=10)
    topic = discord.ui.TextInput(
        label="Tematyka serwera i regulamin", style=discord.TextStyle.paragraph, max_length=800,
        placeholder="Czym zajmuje się serwer? Czy ma regulamin i uporządkowane kanały? (bez anime i NSFW)")
    pitch = discord.ui.TextInput(
        label="Reklama HackerOS i dlaczego partnerstwo?", style=discord.TextStyle.paragraph, max_length=800,
        placeholder="Czy umieścisz reklamę HackerOS na swoim serwerze? Co chcesz osiągnąć dzięki współpracy?")

    def __init__(self, svc: "PartnershipService") -> None:
        super().__init__()
        self.svc = svc

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await self.svc.create_ticket(interaction, {
            "server": str(self.server_name), "invite": str(self.invite), "members": str(self.members),
            "topic": str(self.topic), "pitch": str(self.pitch),
        })

    async def on_error(self, interaction: discord.Interaction, error: Exception) -> None:
        await self.svc.report_error(interaction, "formularz partnerstwa", error)


# ───────────────────────── usługa ─────────────────────────

class PartnershipService:
    def __init__(self, client: discord.Client, dcfg, log: Callable[[str], None],
                 quiet: Callable[[str], None] | None = None) -> None:
        self.client, self.d, self.log = client, dcfg, log
        self.quiet = quiet or log                 # komunikaty powtarzane co cykl: tylko konsola

    # ----- wyszukiwanie -----

    def role(self, guild: discord.Guild) -> discord.Role | None:
        return find_role(guild, self.d.partner_role, self.d.partner_role_id)

    def category(self, guild: discord.Guild) -> discord.CategoryChannel | None:
        return find_category(guild, self.d.partner_category)

    def is_staff(self, member: discord.Member, guild: discord.Guild) -> bool:
        role = self.role(guild)
        perms = member.guild_permissions
        return bool(perms.administrator or perms.manage_channels or (role and role in member.roles))

    def open_ticket_of(self, guild: discord.Guild, user_id: int) -> discord.TextChannel | None:
        for ch in guild.text_channels:
            if ticket_owner(ch) == user_id:
                return ch
        return None

    # ----- kanał z wymaganiami -----

    async def ensure_requirements(self, channel: discord.TextChannel, me: discord.abc.Snowflake) -> str:
        guild = channel.guild
        create_ch = find_channel(guild, self.d.partner_category, self.d.partner_create_channel,
                                 self.d.partner_create_channel_id, self.quiet)
        want = render_requirements(create_ch, self.role(guild))

        return "wymagania " + await sync_messages(channel, me, want, self.log)

    # ----- panel w #create-partnership -----

    async def ensure_panel(self, channel: discord.TextChannel, me: discord.abc.Snowflake) -> str:
        guild = channel.guild
        req = find_channel(guild, self.d.partner_category, self.d.partner_req_channel,
                           self.d.partner_req_channel_id, self.quiet)
        emb = panel_embed(req.mention if req else None)
        digest = PANEL_RE.search(emb.footer.text)[1]

        found: list[tuple[discord.Message, str]] = []
        async for m in channel.history(limit=HISTORY_LIMIT):
            if m.author.id != me.id:
                continue
            for e in m.embeds:
                mt = PANEL_RE.search(e.footer.text or "") if e.footer else None
                if mt:
                    found.append((m, mt[1]))
                    break

        for m, _ in found[1:]:                                        # duplikaty (najnowszy zostaje)
            try:
                await m.delete()
            except discord.HTTPException as e:
                self.log(f"nie udało się usunąć wiadomości {m.id}: {e}")
        if not found:
            await channel.send(embed=emb, view=PanelView(self))
            return "panel partnerstw opublikowany"
        msg, old = found[0]
        if old != digest:
            await msg.edit(embed=emb, view=PanelView(self))
            return "panel partnerstw zaktualizowany"
        return "panel partnerstw aktualny"

    # ----- otwieranie ticketu -----

    async def on_open_clicked(self, interaction: discord.Interaction) -> None:
        if interaction.guild is None or not isinstance(interaction.user, discord.Member):
            await interaction.response.send_message("Tego przycisku można użyć tylko na serwerze.", ephemeral=True)
            return
        existing = self.open_ticket_of(interaction.guild, interaction.user.id)
        if existing:
            await interaction.response.send_message(
                f"Masz już otwarty ticket: {existing.mention}. Dokończ go albo poproś o zamknięcie.", ephemeral=True)
            return
        await interaction.response.send_modal(PartnershipModal(self))

    async def inspect_invite(self, link: str) -> tuple[list[str], str | None]:
        """Automatyczne sprawdzenie linku: (linie raportu, nazwa serwera z zaproszenia)."""
        m = INVITE_RE.search(link or "")
        if not m:
            return ["⚠️ Nie rozpoznano linku zaproszeniowego (oczekiwano discord.gg/… lub discord.com/invite/…)."], None
        try:
            inv = await asyncio.wait_for(self.client.fetch_invite(m[1], with_counts=True, with_expiration=True), 10)
        except Exception:                                             # noqa: BLE001  (wygasłe, 404, sieć)
            return ["⚠️ Nie udało się zweryfikować zaproszenia - jest nieprawidłowe, wygasło albo Discord nie odpowiada."], None
        lines, name = [], getattr(inv.guild, "name", None)
        lines.append(f"✅ Zaproszenie działa - serwer: **{discord.utils.escape_markdown(name)}**" if name
                     else "✅ Zaproszenie działa.")
        count = getattr(inv, "approximate_member_count", None)
        if count is not None:
            ok = count >= MIN_MEMBERS
            lines.append(f"{'✅' if ok else '⚠️'} Liczba członków wg Discorda: **{count}** (minimum {MIN_MEMBERS}).")
        if inv.expires_at:
            lines.append(f"⚠️ Zaproszenie wygasa {discord.utils.format_dt(inv.expires_at, 'R')} - poproś o stały link.")
        else:
            lines.append("✅ Zaproszenie bezterminowe.")
        return lines, name

    async def create_ticket(self, interaction: discord.Interaction, a: dict[str, str]) -> None:
        guild, user = interaction.guild, interaction.user
        await interaction.response.defer(ephemeral=True, thinking=True)
        if guild is None or not isinstance(user, discord.Member):
            await interaction.followup.send("Tego formularza można użyć tylko na serwerze.", ephemeral=True)
            return
        # mogło się coś otworzyć w międzyczasie (dwa szybkie kliknięcia)
        existing = self.open_ticket_of(guild, user.id)
        if existing:
            await interaction.followup.send(f"Masz już otwarty ticket: {existing.mention}.", ephemeral=True)
            return
        category = self.category(guild)
        if category is None:
            self.log(f"[{guild.name}] BŁĄD: brak kategorii '{self.d.partner_category}' - nie można utworzyć ticketu "
                     f"dla {user} ({user.id})")
            await interaction.followup.send(
                "Nie mogę teraz utworzyć ticketu (brak kategorii partnerstw). Napisz do administracji.", ephemeral=True)
            return

        role = self.role(guild)
        me = guild.me
        member_perms = discord.PermissionOverwrite(view_channel=True, send_messages=True,
                                                   read_message_history=True, attach_files=True, embed_links=True)
        overwrites: dict[discord.abc.Snowflake, discord.PermissionOverwrite] = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False),
            user: member_perms,
            me: discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True,
                                            embed_links=True, manage_channels=True),
        }
        if role is not None:
            overwrites[role] = discord.PermissionOverwrite(view_channel=True, send_messages=True,
                                                           read_message_history=True, attach_files=True,
                                                           embed_links=True, manage_messages=True)
        try:
            channel = await guild.create_text_channel(
                name=f"ticket-{channel_slug(user.name)}", category=category, overwrites=overwrites,
                topic=f"{TOPIC_PREFIX} | owner:{user.id}",
                reason=f"Ticket partnerstwa: {user} ({user.id})")
        except discord.Forbidden:
            self.log(f"[{guild.name}] BŁĄD: brak uprawnień do tworzenia kanałów w kategorii '{category.name}' "
                     f"(Manage Channels + dostęp do kategorii) - ticket dla {user} nie powstał")
            await interaction.followup.send("Bot nie ma uprawnień do utworzenia ticketu. Napisz do administracji.",
                                            ephemeral=True)
            return
        except discord.HTTPException as e:
            self.log(f"[{guild.name}] BŁĄD tworzenia ticketu dla {user}: {e}")
            await interaction.followup.send("Nie udało się utworzyć ticketu. Spróbuj za chwilę.", ephemeral=True)
            return

        report, _ = await self.inspect_invite(a["invite"])
        declared = parse_members(a["members"])
        embeds = [self._welcome_embed(user, role), self._answers_embed(user, a, declared, report)]
        mentions = discord.AllowedMentions(users=[user], roles=[role] if role else [])
        head = user.mention + (f" {role.mention}" if role else "")
        try:
            await channel.send(content=head, embeds=embeds, view=TicketView(self), allowed_mentions=mentions)
        except discord.HTTPException as e:
            self.log(f"[{guild.name}] BŁĄD wysyłki wiadomości w nowym tickecie #{channel.name}: {e}")
        self.log(f"[{guild.name}] 🎫 ticket partnerstwa otwarty: #{channel.name} · {user} ({user.id}) · "
                 f"serwer: {clip(a['server'], 60)}")
        await interaction.followup.send(f"Gotowe! Twój ticket: {channel.mention}", ephemeral=True)

    def _welcome_embed(self, user: discord.Member, role: discord.Role | None) -> discord.Embed:
        who = f"**{role.name}**" if role else "administracja"
        return discord.Embed(
            title="🤝 Dziękujemy za zgłoszenie partnerstwa!",
            description=(f"Cześć {user.mention}! Dostaliśmy Twój formularz - {who} odpowie tutaj, gdy tylko będzie mógł.\n\n"
                         "W międzyczasie:\n"
                         "• przygotuj miejsce na reklamę HackerOS na swoim serwerze (czytelna, aktualna, z poprawnym linkiem),\n"
                         "• nie usuwaj zaproszenia, które nam podałeś/aś.\n\n"
                         "Administracja może odrzucić zgłoszenie bez podania przyczyny."),
            color=BRAND_COLOR)

    def _answers_embed(self, user: discord.Member, a: dict[str, str], declared: int | None,
                       report: list[str]) -> discord.Embed:
        emb = discord.Embed(title="📋 Odpowiedzi z formularza", color=BRAND_COLOR)
        emb.add_field(name="Nazwa serwera", value=clip(a["server"], 1000) or "-", inline=True)
        emb.add_field(name="Link zaproszeniowy", value=clip(a["invite"], 1000) or "-", inline=True)
        if declared is None:
            members = f"{clip(a['members'], 100) or '-'} ⚠️ (nie rozpoznano liczby)"
        else:
            members = f"{declared}" + ("" if declared >= MIN_MEMBERS else f" ⚠️ (poniżej minimum {MIN_MEMBERS})")
        emb.add_field(name="Liczba członków (deklaracja)", value=members, inline=True)
        emb.add_field(name="Tematyka i regulamin", value=clip(a["topic"], 1000) or "-", inline=False)
        emb.add_field(name="Reklama HackerOS i motywacja", value=clip(a["pitch"], 1000) or "-", inline=False)
        emb.add_field(name="🔎 Automatyczna weryfikacja", value=clip("\n".join(report), 1000), inline=False)
        emb.set_footer(text=f"Zgłasza: {user} ({user.id})")
        return emb

    # ----- zamykanie / przejmowanie -----

    def _ticket_context(self, interaction: discord.Interaction) -> tuple[int | None, bool]:
        owner = ticket_owner(interaction.channel) if interaction.channel else None
        user = interaction.user
        staff = isinstance(user, discord.Member) and interaction.guild is not None and self.is_staff(user, interaction.guild)
        return owner, staff

    async def on_close_clicked(self, interaction: discord.Interaction) -> None:
        owner, staff = self._ticket_context(interaction)
        if owner is None:
            await interaction.response.send_message("To nie jest ticket partnerstwa.", ephemeral=True)
            return
        if not (staff or interaction.user.id == owner):
            await interaction.response.send_message("Ticket może zamknąć tylko jego autor lub Partnerships Manager.",
                                                    ephemeral=True)
            return
        await interaction.response.send_message("Na pewno zamknąć ticket? Kanał zostanie usunięty.",
                                                view=ConfirmCloseView(self), ephemeral=True)

    async def close_ticket(self, interaction: discord.Interaction) -> None:
        owner, staff = self._ticket_context(interaction)
        channel = interaction.channel
        if owner is None or not (staff or interaction.user.id == owner):   # ponowna weryfikacja przy potwierdzeniu
            await interaction.response.edit_message(content="Brak uprawnień.", view=None)
            return
        await interaction.response.edit_message(content="Zamykam ticket…", view=None)
        name, guild = channel.name, interaction.guild
        self.log(f"[{guild.name}] 🔒 ticket zamknięty: #{name} · przez {interaction.user} ({interaction.user.id}) "
                 f"· właściciel: {owner}")
        try:
            await channel.send(f"🔒 Ticket zamknięty przez {interaction.user.mention}. "
                               "Kanał zostanie usunięty za 5 sekund.", allowed_mentions=NO_MENTIONS)
            await asyncio.sleep(5)
            await channel.delete(reason=f"Ticket partnerstwa zamknięty przez {interaction.user} ({interaction.user.id})")
        except discord.HTTPException as e:
            self.log(f"[{guild.name}] BŁĄD usuwania ticketu #{name}: {e}")

    async def on_claim(self, interaction: discord.Interaction) -> None:
        owner, staff = self._ticket_context(interaction)
        if owner is None:
            await interaction.response.send_message("To nie jest ticket partnerstwa.", ephemeral=True)
            return
        if not staff:
            await interaction.response.send_message("Zgłoszenie może przejąć tylko Partnerships Manager.", ephemeral=True)
            return
        await interaction.response.send_message(f"🙋 {interaction.user.mention} przejął/ęła to zgłoszenie.",
                                                allowed_mentions=NO_MENTIONS)
        self.log(f"[{interaction.guild.name}] 🙋 ticket #{interaction.channel.name} przejęty przez "
                 f"{interaction.user} ({interaction.user.id})")

    # ----- błędy interakcji -----

    async def report_error(self, interaction: discord.Interaction, what: str, error: Exception) -> None:
        self.log(f"BŁĄD interakcji ({what}): {type(error).__name__}: {error}")
        msg = "Coś poszło nie tak. Spróbuj ponownie za chwilę albo napisz do administracji."
        try:
            if interaction.response.is_done():
                await interaction.followup.send(msg, ephemeral=True)
            else:
                await interaction.response.send_message(msg, ephemeral=True)
        except discord.HTTPException:
            pass
