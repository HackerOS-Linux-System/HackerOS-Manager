from __future__ import annotations

import asyncio
import re
from typing import Callable

import discord

from ai import AIError
from ai_accounts import AccountStore, StoreError, mask_key
from ai_providers import PROVIDERS, Provider, validate_key
from dc_common import BRAND_COLOR, clip

LOGIN_ID = "hos:ai:login"


def clean_key(raw: str) -> str:
    """Usuwa cudzysłowy, spacje i prefiks 'Bearer ' wklejone razem z kluczem."""
    key = raw.strip().strip("`'\"").strip()
    key = re.sub(r"^(bearer|authorization:\s*bearer)\s+", "", key, flags=re.I)
    return re.sub(r"\s+", "", key)


def intro_embed(accounts_ok: bool) -> discord.Embed:
    emb = discord.Embed(title="🔐 Logowanie do AI", color=BRAND_COLOR)
    emb.description = (
        "Aby rozmawiać z botem, połącz **własne konto u dostawcy AI** (Claude, ChatGPT, Gemini i inni).\n\n"
        "**Jak to działa**\n"
        "1. Wybierz dostawcę z listy poniżej.\n"
        "2. Wklej swój **klucz API** (formularz widzisz tylko Ty).\n"
        "3. Bot sprawdzi klucz i wybierze model. Gotowe - pisz na `#support` i `#talk-about-hackeros`.\n\n"
        "**Dlaczego klucz API, a nie hasło?** Boty nie mogą logować się na konta Google/OpenAI/Anthropic "
        "(te firmy nie udostępniają takiego logowania aplikacjom zewnętrznym). Bot **nigdy nie widzi Twojego hasła**.\n\n"
        "**Bezpieczeństwo:** klucz jest szyfrowany, nie trafia do logów ani na kanały, a usuniesz go w każdej "
        "chwili: `/ai logout`. Rozmowy rozliczane są na Twoim koncie u dostawcy, więc ustaw tam limit wydatków. "
        "Klucza nie wklejaj nigdzie indziej na serwerze.")
    if not accounts_ok:
        emb.add_field(name="⚠️ Logowanie niedostępne", inline=False,
                      value="Bot nie może teraz bezpiecznie zapisywać kluczy (błąd konfiguracji). Napisz do administracji.")
    return emb


def success_embed(p: Provider, model: str, key: str, note: str) -> discord.Embed:
    emb = discord.Embed(title=f"✅ Zalogowano: {p.label}", color=0x2ECC71)
    emb.add_field(name="Model", value=f"`{model}`", inline=True)
    emb.add_field(name="Klucz", value=f"`{mask_key(key)}`", inline=True)
    emb.description = (note + "\n\n" if note else "") + \
        "Możesz już pisać do bota. Zmiana modelu: `/ai model`, wylogowanie: `/ai logout`."
    return emb


class LoginService:
    def __init__(self, accounts: AccountStore, log: Callable[[str], None], timeout: int = 25) -> None:
        self.accounts, self.log, self.timeout = accounts, log, timeout

    async def start(self, interaction: discord.Interaction) -> None:
        ok = self.accounts.available
        view = ProviderSelectView(self) if ok else None
        kw = {"view": view} if view else {}
        await interaction.response.send_message(embed=intro_embed(ok), ephemeral=True, **kw)

    async def finish(self, interaction: discord.Interaction, provider: Provider, raw_key: str, model: str) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        key = clean_key(raw_key)
        if len(key) < 16:
            await interaction.followup.send("❌ Ten klucz wygląda na zbyt krótki. Skopiuj go w całości od dostawcy.",
                                            ephemeral=True)
            return
        try:
            chosen, note = await asyncio.to_thread(validate_key, provider, key, self.timeout)
        except AIError as e:
            self.log(f"🔐 logowanie do {provider.id} nieudane dla użytkownika {interaction.user.id}: HTTP {e.status or '-'}")
            if e.status in (401, 403):
                msg = f"❌ {provider.label} odrzucił ten klucz. Sprawdź, czy jest poprawny i aktywny ({provider.key_url})."
            else:
                msg = f"❌ Nie udało się zweryfikować klucza: {clip(str(e), 200)}"
            await interaction.followup.send(msg, ephemeral=True)
            return
        model = model.strip() or chosen
        try:
            self.accounts.set(interaction.user.id, provider.id, key, model)
        except StoreError as e:
            self.log(f"🔐 BŁĄD zapisu konta AI: {e}")
            await interaction.followup.send("❌ Nie mogę bezpiecznie zapisać klucza (błąd konfiguracji bota). "
                                            "Napisz do administracji.", ephemeral=True)
            return
        self.log(f"🔐 użytkownik {interaction.user.id} zalogował się do AI: {provider.id} ({model})")
        await interaction.followup.send(embed=success_embed(provider, model, key, note), ephemeral=True)

    async def report_error(self, interaction: discord.Interaction, error: Exception) -> None:
        self.log(f"BŁĄD logowania AI: {type(error).__name__}")      # bez szczegółów: mogłyby zawierać fragment klucza
        msg = "Coś poszło nie tak. Spróbuj ponownie."
        try:
            if interaction.response.is_done():
                await interaction.followup.send(msg, ephemeral=True)
            else:
                await interaction.response.send_message(msg, ephemeral=True)
        except discord.HTTPException:
            pass


class LoginPromptView(discord.ui.View):
    """Trwały widok z przyciskiem pod wiadomością „zaloguj się do AI”."""

    def __init__(self, svc: LoginService) -> None:
        super().__init__(timeout=None)
        self.svc = svc

    @discord.ui.button(label="Zaloguj do AI", emoji="🔐", style=discord.ButtonStyle.primary, custom_id=LOGIN_ID)
    async def login(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self.svc.start(interaction)

    async def on_error(self, interaction: discord.Interaction, error: Exception, item) -> None:
        await self.svc.report_error(interaction, error)


class ProviderSelect(discord.ui.Select):
    def __init__(self, svc: LoginService) -> None:
        self.svc = svc
        super().__init__(placeholder="Wybierz dostawcę AI…", min_values=1, max_values=1, options=[
            discord.SelectOption(label=p.label[:100], value=p.id, emoji=p.emoji, description=p.note[:100])
            for p in PROVIDERS.values()])

    async def callback(self, interaction: discord.Interaction) -> None:
        provider = PROVIDERS[self.values[0]]
        await interaction.response.send_modal(KeyModal(self.svc, provider))


class ProviderSelectView(discord.ui.View):
    def __init__(self, svc: LoginService) -> None:
        super().__init__(timeout=300)
        self.svc = svc
        self.add_item(ProviderSelect(svc))

    async def on_error(self, interaction: discord.Interaction, error: Exception, item) -> None:
        await self.svc.report_error(interaction, error)


class KeyModal(discord.ui.Modal):
    def __init__(self, svc: LoginService, provider: Provider) -> None:
        super().__init__(title=f"Logowanie: {provider.label}"[:45])
        self.svc, self.provider = svc, provider
        self.key = discord.ui.TextInput(label="Klucz API", style=discord.TextStyle.short, min_length=10,
                                        max_length=400, placeholder="Wklej klucz (widoczny tylko dla Ciebie)")
        self.model = discord.ui.TextInput(label="Model (opcjonalnie)", style=discord.TextStyle.short, required=False,
                                          max_length=100, placeholder=f"puste = automatycznie (np. {provider.default_model})")
        self.add_item(self.key)
        self.add_item(self.model)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await self.svc.finish(interaction, self.provider, str(self.key), str(self.model))

    async def on_error(self, interaction: discord.Interaction, error: Exception) -> None:
        await self.svc.report_error(interaction, error)
