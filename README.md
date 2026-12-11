# HackerOS-Manager

Bot Discord + generator dokumentacji HackerOS. Dwie części działają w jednym procesie
(`python main.py`):

1. **Bot Discord** - wiadomość powitalna na kanale `#hackeros` oraz ogłoszenia o nowych
   wydaniach na kanale `#announcements` (oba w kategorii `welcome`).
2. **Generator dokumentacji** - zamienia źródła strony na pliki Markdown w `output/`.

Bez tokena Discorda bot **nie pojawi się online** - działa wtedy tylko generator
(patrz „Bot Discord" niżej).

## Bot Discord

### Uruchomienie krok po kroku

1. [Discord Developer Portal](https://discord.com/developers/applications) → *New Application* →
   zakładka **Bot** → *Reset Token* i skopiuj token. Intenty uprzywilejowane **nie są potrzebne**.
2. Zaproś bota: **OAuth2 → URL Generator**, scope `bot`, uprawnienia: *View Channels*,
   *Send Messages*, *Embed Links*, *Read Message History*. Otwórz wygenerowany link i wybierz serwer.
3. Daj botowi dostęp do kanałów `#hackeros` i `#announcements` (jeśli kategoria ma własne uprawnienia).
4. Wpisz token na serwerze (nie w repozytorium!): skopiuj `.env.example` jako `.env` i ustaw
   `DISCORD_TOKEN=...` albo wpisz sam token do pliku `.discord_token`. Oba pliki są w `.gitignore`.
5. Zrestartuj serwer. W logu zobaczysz `Discord: zalogowano jako ...`.

Gdy bot nie znajdzie kanału lub brakuje mu uprawnień, wypisuje w logu dokładnie co (i listę
kanałów, które widzi), zamiast zawieść po cichu.

### Co robi

- **`#hackeros`** - wiadomość powitalna zbudowana ze źródeł strony: wprowadzenie, edycje,
  linki do całej dokumentacji. Przy zmianie źródeł bot **edytuje** swoje wiadomości w miejscu.
- **`#announcements`** - przy nowym wpisie w `releases_t.hcs` publikuje ogłoszenie (wersja, daty,
  changelog). Na pustym kanale ogłasza tylko najnowsze wydanie, bez zalewania historią.
  Opcjonalnie pinguje rolę (`DC_ANNOUNCE_ROLE_ID`).
- Bot **nie trzyma stanu w plikach**: swoje wiadomości rozpoznaje po stopce embeda, więc restart
  i redeploy niczego nie dublują. Nie usuwa cudzych wiadomości.

## Generator dokumentacji

Zamienia źródła strony HackerOS (pliki `.hcs` z repozytorium
[HackerOS-Website](https://github.com/HackerOS-Linux-System/HackerOS-Website))
w dokumentację w formacie Markdown.

Strona HackerOS jest renderowana przez JavaScript, więc zwykły scraping HTML-a
zwraca pusty szkielet. Bot czyta więc źródła bezpośrednio z repozytorium:

| Źródło                           | Co z niego powstaje                              |
|----------------------------------|--------------------------------------------------|
| `cmd/pages/**/*.hcs`             | strony dokumentacji (stała `PAGE_BODY`)          |
| `cmd/data/docs_t.hcs` + `docs_html.hcs` | główna dokumentacja, po jednym pliku na język |
| `cmd/data/hsharp_sections.hcs`   | dokumentacja języka H#                           |
| `cmd/data/releases_t.hcs`        | lista wydań (`releases.md`, po jednym pliku na język) |

## Jak działa

1. Pobiera listę plików repozytorium (API GitHuba z ETag; gdy API ma wyczerpany
   limit - archiwum zip z `codeload.github.com`).
2. Dla każdego dokumentu liczy sygnaturę z SHA plików źródłowych i wersji
   konwertera. Przebudowuje tylko to, co się zmieniło.
3. Zapisuje wynik atomowo do `output/` (`<slug>.md`, `index.md`, `manifest.json`)
   i usuwa dokumenty, których już nie ma w źródle.
4. Powtarza to co `HOS_INTERVAL` sekund aż do SIGTERM/SIGINT.

Jeden uszkodzony dokument nie zatrzymuje reszty: błąd trafia do logu,
a poprzednia wersja pliku zostaje.

## Uruchomienie

```sh
pip install -r requirements.txt
python main.py              # pętla (tak działa na hostingu)
python main.py --once       # jedna synchronizacja i wyjście
python main.py --once --force --local ./HackerOS-Website   # lokalna kopia repo, wszystko od nowa
```

## Konfiguracja

Zmienne środowiskowe (panel hostingu → Startup) lub opcje wiersza poleceń.

| Zmienna             | Opcja         | Domyślnie                                | Opis                                             |
|---------------------|---------------|------------------------------------------|--------------------------------------------------|
| `HOS_REPO`          | `--repo`      | `HackerOS-Linux-System/HackerOS-Website` | repozytorium źródłowe                            |
| `HOS_BRANCH`        | `--branch`    | `main`                                   | gałąź                                            |
| `GITHUB_TOKEN`      | -             | puste                                    | opcjonalny token: większy limit API, bez fallbacku na zip |
| `HOS_OUTPUT_DIR`    | `--output`    | `output`                                 | katalog wyjściowy                                |
| `HOS_LANGS`         | `--langs`     | `pl,en,de,fr,es,it,ru,uk,zh,ja`          | języki głównej dokumentacji (bez treści = pomijane) |
| `HOS_INTERVAL`      | `--interval`  | `3600`                                   | sekundy między synchronizacjami (min. 60)        |
| `HOS_ONCE`          | `--once`      | `0`                                      | jedna synchronizacja i wyjście                   |
| `HOS_LOCAL_SOURCE`  | `--local`     | puste                                    | lokalna kopia repo zamiast GitHuba               |
| `HOS_HTTP_TIMEOUT`  | -             | `30`                                     | timeout HTTP w sekundach                         |

Zmienne bota Discord (`DISCORD_TOKEN`, `DC_*`, `HOS_DISCORD_LANG`, `HOS_SITE_URL`) -
pełna lista w `.env.example`. Wiersz `--once` uruchamia tylko generator (bez Discorda).

Token nigdy nie trafia do repozytorium - ustaw go tylko w panelu.
