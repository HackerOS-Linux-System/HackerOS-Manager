# HackerOS-Manager

Bot Discord + generator dokumentacji HackerOS. Dwie części działają w jednym procesie
(`python main.py`):

1. **Bot Discord** - wiadomość powitalna na kanale `#hackeros` oraz ogłoszenia o nowych
   wydaniach na kanale `#announcements` (oba w kategorii `welcome`), **system partnerstw**
   (wymagania + tickety, kategoria `place for partnerships`), **regulamin** na `#rules`, **kanały głosowe ze
   statystykami** (kategoria `information`) i **logi bota** w prywatnym kanale
   `#manager-logs` (kategoria `administration room`).
2. **Generator dokumentacji** - zamienia źródła strony na pliki Markdown w `output/`.

Bez tokena Discorda bot **nie pojawi się online** - działa wtedy tylko generator
(patrz „Bot Discord" niżej).

## Bot Discord

### Uruchomienie krok po kroku

1. [Discord Developer Portal](https://discord.com/developers/applications) → *New Application* →
   zakładka **Bot** → *Reset Token* i skopiuj token. Intenty uprzywilejowane **nie są potrzebne**.
2. Zaproś bota: **OAuth2 → URL Generator**, scope `bot`, uprawnienia: *View Channels*,
   *Send Messages*, *Embed Links*, *Read Message History*, *Attach Files*, *Connect* oraz **Manage Channels**
   (tworzenie i usuwanie ticketów partnerstw oraz kanałów statystyk). Otwórz wygenerowany link i wybierz serwer.
3. Daj botowi dostęp do kanałów `#hackeros`, `#announcements`, `#partnership-requirements`,
   `#create-partnership`, `#rules` i `#manager-logs` (jeśli kategorie mają własne uprawnienia).
   W kategorii `information` bot potrzebuje *Manage Channels*, *View Channel* i *Connect*. W kategorii
   `place for partnerships` bot potrzebuje dodatkowo *Manage Channels*, a kanał `#manager-logs`
   w `administration room` powinien być widoczny tylko dla administracji **i bota**.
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
- **`#rules`** (kategoria `welcome`) - regulamin serwera (po angielsku), utrzymywany przez bota. Gdy
  zmienisz tekst w `rules.py` albo ktoś zmieni/usunie wiadomość bota, przy najbliższym cyklu bot przywraca
  właściwą treść. Link do strony budowany jest z `HOS_SITE_URL`, a nazwa `#partnership-requirements` w pkt 3
  zamienia się na klikalną wzmiankę. Tekst edytujesz w stałej `RULES_TEXT`.
- **Kategoria `information`** - bot **sam tworzy i aktualizuje kanały głosowe** ze statystykami (widoczne dla
  wszystkich, ale nie można do nich dołączyć): 👥 Członkowie, 🟢 Online, 💎 Boosty, 🚀 Najnowsze wydanie,
  🖥️ Edycje HackerOS, 📚 Strony dokumentacji. Dane o systemie (wydanie, edycje, liczba stron) pochodzą z tych
  samych źródeł co dokumentacja. Kanały rozpoznawane są po prefiksie nazwy, a nazwa zmieniana tylko, gdy
  wartość się zmieniła (Discord limituje zmiany nazw do 2 na 10 minut, stąd domyślne odświeżanie co 10 min).
  „Online” pochodzi z przybliżonej liczby z API Discorda, więc **nie wymaga uprzywilejowanych intentów**.
  Zmiany nazw nie trafiają do `#manager-logs` (byłby spam), tworzenie kanałów i błędy już tak.
- **`#partnership-requirements`** - wiadomość „Wymagania dotyczące partnerstw - HackerOS”
  (dzielona na wiadomości ≤ 2000 znaków). Gdy tekst się zmieni, bot edytuje wiadomości w miejscu.
  Jeśli istnieją kanał `#create-partnership` i rola `Partnerships Manager`, bot zamienia ich nazwy
  w tekście na klikalne wzmianki (bez pingowania).
- **`#create-partnership`** - panel z przyciskiem **📩 Otwórz ticket**. Przycisk otwiera formularz z pytaniami
  (nazwa serwera, link zaproszeniowy, liczba członków, tematyka i regulamin, reklama HackerOS i motywacja).
  Po wysłaniu powstaje **prywatny kanał** `ticket-<nazwa>` w kategorii partnerstw, widoczny dla zgłaszającego
  i roli `Partnerships Manager`. W tickecie bot wkleja odpowiedzi oraz **automatyczną weryfikację**:
  czy zaproszenie działa, jaka jest liczba członków wg Discorda (minimum 20) i czy link jest bezterminowy.
  Zgłoszenia nie są odrzucane automatycznie - decyzja należy do administracji. Przyciski w tickecie:
  **🙋 Przejmij** i **🔒 Zamknij ticket** (autor lub manager, z potwierdzeniem; kanał jest usuwany).
  Jeden użytkownik = jeden otwarty ticket. Przyciski działają po restarcie bota.
- **`#manager-logs`** (kategoria `administration room`) - bot zapisuje tu **wszystkie swoje logi**, czyli to samo,
  co wypisuje w konsoli: start/stop, synchronizację dokumentacji, zmiany powitania i wymagań, ogłoszenia,
  tickety (otwarcie, przejęcie, zamknięcie) i błędy. Linie są wysyłane wsadowo co kilka sekund. Gdy kanału
  nie ma albo bot nie ma uprawnień, logi czekają w buforze (do 1000 linii) i trafiają do konsoli.
  Komunikaty „wszystko aktualne” zostają tylko w konsoli, żeby nie zaśmiecać kanału.
- Bot **nie trzyma stanu w plikach**: swoje wiadomości rozpoznaje po stopce embeda (panel, powitanie, wydania) albo
  po treści (wymagania), a właściciela ticketu po temacie kanału, więc restart i redeploy niczego nie dublują. Nie usuwa cudzych wiadomości.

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
pełna lista w `.env.example`. Nazwy kategorii, kanałów i roli partnerstw/logów można zmienić zmiennymi
`DC_PARTNER_*`, `DC_LOG_*`, `DC_RULES_*` i `DC_INFO_CATEGORY` / `DC_STATS_INTERVAL` (albo podać ID). Wiersz `--once` uruchamia tylko generator (bez Discorda).

Token nigdy nie trafia do repozytorium - ustaw go tylko w panelu.

## Testy

```sh
python -m unittest discover -s tests -v
```

Testy działają na atrapach Discorda (bez tokena i bez internetu): wymagania, regulamin, panel, formularz
i tickety, uprawnienia zamykania, kanały statystyk (tworzenie, zmiana nazw, brak zbędnych wywołań API)
i mirror logów (wsady, bufor, ponawianie po błędzie).
