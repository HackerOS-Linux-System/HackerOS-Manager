# Changelog

## 0.2.0 - 2026-12-14

### Dodano
- **Logowanie do AI**: niezalogowany użytkownik dostaje przycisk logowania; wybór dostawcy (Claude, ChatGPT, Gemini,
  Mistral, DeepSeek, Grok, Groq, OpenRouter), własny klucz API sprawdzany i zapisywany zaszyfrowanie
  (`ai_login.py`, `ai_providers.py`, `ai_accounts.py`, `storage.py`).
- **Komendy slash** (`commands.py`, `modtools.py`, `modstore.py`): dla wszystkich, grupa `/ai`, moderacja `/mod`
  (ostrzeżenia, timeout, kick, ban, purge, slowmode, lock) i administracja `/admin` (status, config, say, blokady AI,
  avatar/baner bota). Rejestracja na serwerze z pomijaniem niezmienionych definicji.
- Trwały katalog `data/` (`HOS_DATA_DIR`), `HOS_SECRET_KEY`, `HOS_AI_REQUIRE_LOGIN`, `HOS_AI_OWN_RATE_PER_HOUR`.

### Zmieniono
- Czat używa konta AI rozmówcy; klucz serwera tylko awaryjnie. Limity osobno dla kont własnych.
- Wymagania: `discord.py>=2.6`, nowe `cryptography>=42`. Wersja 0.2.0 wszędzie.

## 0.1.0 - 2026-12-14

Pierwsze wydanie HackerOS-Manager jako bota społeczności (wcześniej: generator dokumentacji i proste
powitanie/ogłoszenia).

### Dodano
- **Czat AI** (`ai.py`, `chat.py`, `knowledge.py`):
  - `#support` (kategoria `hackeros - linux`): pomoc techniczna HackerOS/Debian w wątkach, czytanie
    załączonych logów, ostrzeżenia przed ryzykownymi komendami,
  - `#talk-about-hackeros`: rozmowa o systemie (wzmianka / reply, albo każda wiadomość w trybie `all`),
  - wiedza z dokumentacji strony oraz z GitHuba na żywo (najnowsze wydanie H#, README, struktura, przykłady),
    tryb długiego poradnika (np. składnia H#), odpowiedzi >5 wiadomości jako plik `.md`,
  - limity na użytkownika, ograniczenie równoległości, brak pingów, brak treści rozmów w logach.
- **Partnerstwa** (`partnerships.py`): wymagania na `#partnership-requirements` oraz tickety z formularzem
  na `#create-partnership` (prywatny kanał, automatyczna weryfikacja zaproszenia, przejmowanie i zamykanie).
- **Regulamin** (`rules.py`) na `#rules`, utrzymywany przez bota.
- **Statystyki** (`stats.py`): kanały głosowe w kategorii `information` (członkowie, online, boosty,
  najnowsze wydanie, edycje, liczba stron dokumentacji).
- **Logi bota** w prywatnym kanale `#manager-logs` (`manager_logs.py`).
- `--version`, wersja w logu startowym, w statusie bota i w User-Agent.
- Testy jednostkowe (`tests/`, 88 testów na atrapach Discorda).

### Zmieniono
- Helpery Discorda wydzielone do `dc_common.py`.
- Bot wymaga intentu MESSAGE CONTENT dla pełnego czatu; bez niego działa w trybie awaryjnym (tylko wzmianki).

### Naprawiono
- `.env.example` był kopią `.gitignore` - zastąpiony prawdziwym przykładem konfiguracji.
