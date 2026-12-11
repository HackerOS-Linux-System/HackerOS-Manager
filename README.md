[![bot status](https://sillydev.co.uk/badge/qCX8A4YCNYxnSMUcOKiSdUgucFlsu5uVvnoSs0sa.svg)](https://sillydev.co.uk/?ref=badge)
# HackerOS-Manager

Bot, który zamienia źródła strony HackerOS (pliki `.hcs` z repozytorium
[HackerOS-Website](https://github.com/HackerOS-Linux-System/HackerOS-Website))
w dokumentację w formacie Markdown.

Strona HackerOS jest renderowana przez JavaScript, więc zwykły scraping HTML-a
zwraca pusty szkielet. Bot czyta więc źródła bezpośrednio z repozytorium:

| Źródło                           | Co z niego powstaje                              |
|----------------------------------|--------------------------------------------------|
| `cmd/pages/**/*.hcs`             | strony dokumentacji (stała `PAGE_BODY`)          |
| `cmd/data/docs_t.hcs` + `docs_html.hcs` | główna dokumentacja, po jednym pliku na język |
| `cmd/data/hsharp_sections.hcs`   | dokumentacja języka H#                           |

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

Token nigdy nie trafia do repozytorium - ustaw go tylko w panelu.
