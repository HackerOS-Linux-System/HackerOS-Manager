"""Konwersja źródeł strony HackerOS (.hcs) -> Markdown.

Strona HackerOS jest renderowana przez JS (HTML wstrzykiwany z app.js), więc
zwykły scraping opublikowanego HTML-a zwraca pusty szkielet. Dlatego bot czyta
źródła z repozytorium GitHub i sam składa dokumentację:

  * cmd/pages/**/*.hcs        - stała PAGE_BODY (gotowy HTML strony),
  * cmd/data/docs_t.hcs       - tekst głównej dokumentacji (mkobj, wiele języków),
  * cmd/data/docs_html.hcs    - sekcje "Narzędzia" i "Języki" głównej dokumentacji,
  * cmd/data/hsharp_sections.hcs - sekcje dokumentacji H#.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import signal
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from bs4 import BeautifulSoup, NavigableString
from markdownify import MarkdownConverter

CONVERTER_VERSION = "5"  # zmiana wymusza ponowne wygenerowanie wszystkich dokumentów

PAGES_PREFIX = "cmd/pages/"
DATA_DOCS_T = "cmd/data/docs_t.hcs"
DATA_DOCS_HTML = "cmd/data/docs_html.hcs"
DATA_HSHARP = "cmd/data/hsharp_sections.hcs"
DATA_RELEASES = "cmd/data/releases_t.hcs"

# strony, które nie są dokumentacją albo są budowane z plików danych
SKIP_PAGES = {
    "404", "index", "offline", "Home-page", "download", "releases", "articles",
    "hackeros-team", "tools-docs/index",
    "hackeros-documentation", "h-sharp/docs",
}


@dataclass
class Doc:
    slug: str                 # np. tools-docs/hpm  (unikalny klucz + część URL)
    title: str
    markdown: str
    deps: list[str] = field(default_factory=list)


@dataclass
class Spec:
    slug: str
    deps: list[str]                                   # pliki repo, od których zależy dokument
    build: Callable[[dict[str, str]], "Doc | None"]   # dostaje treści deps

    def signature(self, blob_shas: dict[str, str]) -> str:
        raw = "|".join(f"{d}:{blob_shas.get(d, '')}" for d in sorted(self.deps))
        return hashlib.sha1(f"{CONVERTER_VERSION}|{raw}".encode()).hexdigest()[:12]


# ───────────────────────── HTML -> Markdown ─────────────────────────

class _MD(MarkdownConverter):
    def convert_pre(self, el, text, parent_tags=None, **kw):
        lang = (el.get("data-lang") or "").strip()
        if lang.lower() in {"flow", "text", ""}:
            lang = ""
        code = el.get_text().strip("\n")
        return f"\n\n```{lang}\n{code}\n```\n\n"


_BOX_CLASSES = ("callout", "note", "warn", "tip", "info-card", "alert")


def html_to_markdown(html: str) -> str:
    soup = BeautifulSoup(html, "html.parser")

    for tag in soup(["nav", "script", "style", "footer", "button", "svg"]):
        tag.decompose()
    for sel in (".h2-num", ".sec-num", ".callout-icon", ".note-icon", ".badges",
                ".copy-btn", ".hero-tag"):
        for tag in soup.select(sel):
            tag.decompose()
    for a in soup.select("h1 a, h2 a, h3 a, h4 a"):        # kotwice "#"
        if a.get_text(strip=True) in {"#", "¶"}:
            a.decompose()
    for tag in soup.find_all("ci"):                         # własny tag inline-code
        tag.name = "code"

    # bloki kodu z nagłówkiem pliku: zostaw nazwę pliku nad kodem
    for block in soup.select(".code-block"):
        fn = block.select_one(".code-filename")
        if fn:
            p = soup.new_tag("p")
            em = soup.new_tag("em")
            em.string = fn.get_text(strip=True)
            p.append(em)
            block.insert_before(p)
        for h in block.select(".code-header"):
            h.decompose()

    # ramki (callout/note/warn/tip) -> cytat, z odstępem po tytule
    for box in soup.find_all(["div", "p", "aside"]):
        classes = box.get("class") or []
        if any(c in _BOX_CLASSES for c in classes):
            box.name = "blockquote"
    for t in soup.select(".note-title, .callout-title"):
        t.name = "strong"
    for strong in soup.select("blockquote > strong"):
        nxt = strong.next_sibling
        if isinstance(nxt, NavigableString) and not str(nxt).startswith((" ", "\n")):
            nxt.replace_with(" " + str(nxt))

    md = _MD(heading_style="ATX", bullets="-").convert_soup(soup)
    md = re.sub(r"[ \t]+\n", "\n", md)
    md = re.sub(r"\n{3,}", "\n\n", md)
    return md.strip() + "\n"


# ───────────────────────── parsowanie .hcs ─────────────────────────

_PAGE_BODY_RE = re.compile(r'^let PAGE_BODY: Str = (".*")\s*$', re.M)
_TITLE_RE = re.compile(r'boot_begin\(\s*"[^"]*"\s*,\s*"((?:[^"\\]|\\.)*)"')
_END_LITERAL_RE = re.compile(r'^\s*end (".*")\s*$', re.M)


_STR_TOKEN_RE = re.compile(r'"(?:[^"\\]|\\.)*"', re.S)
_SIMPLE_ESC = {"n": "\n", "t": "\t", "r": "\r", '"': '"', "\\": "\\", "/": "/",
               "b": "\b", "f": "\f", "0": "\0"}


def _unescape(lit: str) -> str:
    """Dekoduje jeden literał \"...\"; nieznane sekwencje (np. \\<) zostają bez zmian."""
    try:
        return json.loads(lit)
    except json.JSONDecodeError:
        pass
    body = lit[1:-1]
    out, i = [], 0
    while i < len(body):
        ch = body[i]
        if ch == "\\" and i + 1 < len(body):
            nxt = body[i + 1]
            if nxt == "u" and re.fullmatch(r"[0-9a-fA-F]{4}", body[i + 2:i + 6]):
                out.append(chr(int(body[i + 2:i + 6], 16)))
                i += 6
                continue
            out.append(_SIMPLE_ESC.get(nxt, "\\" + nxt))
            i += 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _literal(lit: str) -> str | None:
    """Literał napisowy z .hcs, także sklejany operatorem `+` (\"a\" + \"b\")."""
    lit = lit.strip()
    tokens = _STR_TOKEN_RE.findall(lit)
    if not tokens:
        return None
    # poza literałami mogą być wyłącznie plusy i białe znaki
    if _STR_TOKEN_RE.sub("", lit).replace("+", "").strip():
        return None
    return "".join(_unescape(t) for t in tokens)


def extract_page_body(hcs: str) -> str | None:
    m = _PAGE_BODY_RE.search(hcs)
    return _literal(m.group(1)) if m else None


def extract_title(hcs: str, fallback: str) -> str:
    m = _TITLE_RE.search(hcs)
    t = _literal(f'"{m.group(1)}"') if m else None
    return t or fallback


def _split_functions(hcs: str) -> dict[str, str]:
    """nazwa funkcji -> jej ciało (od `fun name(...) [` do następnego `fun `)."""
    parts = re.split(r"^fun (\w+)\(", hcs, flags=re.M)
    return {parts[i]: parts[i + 1] for i in range(1, len(parts) - 1, 2)}


def parse_mkobj(src: str) -> dict:
    """Parser literału `mkobj(["k", v, ...])` z docs_t.hcs -> dict."""
    tok = re.compile(r'\s*(?:(mkobj\()|(\[)|(\])|(\))|(,)|("(?:[^"\\]|\\.)*")|(true|false|null))', re.S)

    def parse(i: int):
        m = tok.match(src, i)
        if not m:
            raise ValueError(f"mkobj: błąd składni przy {i}")
        if m.group(1):
            arr, j = parse(m.end())
            m2 = tok.match(src, j)
            if not (m2 and m2.group(4)):
                raise ValueError("mkobj: brak ')'")
            return dict(zip(arr[::2], arr[1::2])), m2.end()
        if m.group(2):
            out, j = [], m.end()
            while True:
                m3 = tok.match(src, j)
                if not m3:
                    raise ValueError("mkobj: błąd w liście")
                if m3.group(3):
                    return out, m3.end()
                if m3.group(5):
                    j = m3.end()
                    continue
                v, j = parse(j)
                out.append(v)
        if m.group(6):
            return json.loads(m.group(6)), m.end()
        return {"true": True, "false": False, "null": None}[m.group(7)], m.end()

    start = src.index("mkobj(")
    return parse(start)[0]


# ───────────────────────── budowanie dokumentów ─────────────────────────

def _page_doc(path: str):
    slug = re.sub(r"^cmd/pages/|\.hcs$", "", path)

    def build(files: dict[str, str]) -> Doc | None:
        hcs = files[path]
        html = extract_page_body(hcs)
        if not html or not html.strip():
            return None
        title = extract_title(hcs, slug)
        md = html_to_markdown(html)
        if len(md) < 400:                       # szkielet bez treści
            return None
        if not md.lstrip().startswith("# "):
            md = f"# {title}\n\n{md}"
        return Doc(slug, title, md, [path])

    return Spec(slug, [path], build)


_TAB_ORDER = ["introduction", "hardware", "installation", "firstSteps", "environment",
              "configuration", "troubleshooting", "license", "tools", "programming",
              "editions", "gaming", "gallery"]


def _section_html(sec: dict) -> str:
    out: list[str] = []
    for key, val in sec.items():
        if key == "h2":
            out.append(f"<h2>{val}</h2>")
        elif re.match(r"^h[A-Z]", key):
            out.append(f"<h3>{val}</h3>")
        elif isinstance(val, list):
            tag = "ol" if key.startswith("ol") else "ul"
            out.append(f"<{tag}>" + "".join(f"<li>{x}</li>" for x in val) + f"</{tag}>")
        elif isinstance(val, str):
            out.append(f"<p>{val}</p>")
    return "\n".join(out)


def _docs_main(lang: str) -> Spec:
    slug = "hackeros-documentation" + ("" if lang == "pl" else f"-{lang}")

    def build(files: dict[str, str]) -> Doc | None:
        data = parse_mkobj(files[DATA_DOCS_T]).get(lang)
        if not isinstance(data, dict):
            return None
        content = data.get("content")
        if not isinstance(content, dict):       # np. fr/es/it/...: strona używa wtedy angielskiego
            return None
        fns = _split_functions(files[DATA_DOCS_HTML])

        def fragment(fn: str) -> str:
            lits = [_literal(m.group(1)) or "" for m in _END_LITERAL_RE.finditer(fns.get(fn, ""))]
            # w docs_html.hcs kolejność: [en, pl]; inne języki używają wersji angielskiej
            return (lits[1] if lang == "pl" and len(lits) > 1 else lits[0]) if lits else ""

        parts = []
        for key in _TAB_ORDER:
            if key == "tools":
                parts.append(fragment("docs_tools_html"))
            elif key == "programming":
                parts.append(fragment("docs_programming_html"))
            elif key in content:
                parts.append(_section_html(content[key]))
        title = data.get("pageTitle", "HackerOS - Documentation")
        md = html_to_markdown("\n".join(parts))
        return Doc(slug, title, f"# {title}\n\n{md}", [DATA_DOCS_T, DATA_DOCS_HTML])

    return Spec(slug, [DATA_DOCS_T, DATA_DOCS_HTML], build)


def _hsharp_doc() -> Spec:
    def build(files: dict[str, str]) -> Doc | None:
        fns = _split_functions(files[DATA_HSHARP])
        sections = []
        for name, body in fns.items():
            if not name.startswith("hs_sec_"):
                continue
            m = _END_LITERAL_RE.search(body)
            html = _literal(m.group(1)) if m else None
            if not html:
                continue
            num = re.search(r'class="sec-num">\s*(\d+)', html)
            sections.append((int(num.group(1)) if num else 999, name, html))
        if not sections:
            return None
        sections.sort()
        md = html_to_markdown("\n".join(h for _, _, h in sections))
        title = "H# Language — Dokumentacja"
        return Doc("h-sharp/docs", title, f"# {title}\n\n{md}", [DATA_HSHARP])

    return Spec("h-sharp/docs", [DATA_HSHARP], build)


def _inline(text: str) -> str:
    return html_to_markdown(text).strip() if "<" in text else text.strip()


def parse_releases(hcs: str, lang: str) -> tuple[dict, list[dict]] | None:
    """releases_t.hcs -> (dane języka, lista wydań [{version, desc, dates, changelog}])."""
    data = parse_mkobj(hcs).get(lang)
    if not isinstance(data, dict):
        return None
    rel = data.get("releases")
    if not isinstance(rel, list) or not rel:
        return None
    return data, [r for r in rel if isinstance(r, dict) and r.get("version")]


def _releases_doc(lang: str) -> Spec:
    slug = "releases" + ("" if lang == "pl" else f"-{lang}")

    def build(files: dict[str, str]) -> Doc | None:
        parsed = parse_releases(files[DATA_RELEASES], lang)
        if not parsed:
            return None
        data, releases = parsed
        title = data.get("pageTitle", "HackerOS - Releases")
        out = [f"# {title}", ""]
        for r in releases:
            out += [f"## {r['version']}", "", _inline(r.get("desc", "")), ""]
            if r.get("dates"):
                out += [f"**{data.get('releaseDateLabel', 'Release date')}**", ""]
                out += [f"- {_inline(d)}" for d in r["dates"]] + [""]
            if r.get("changelog"):
                out += [f"**{data.get('changelogLabel', 'Changelog')}**", ""]
                out += [f"- {_inline(c)}" for c in r["changelog"]] + [""]
        return Doc(slug, title, "\n".join(out).rstrip() + "\n", [DATA_RELEASES])

    return Spec(slug, [DATA_RELEASES], build)


def discover(repo_paths: list[str], langs: list[str]) -> list[Spec]:
    """Z listy plików repo (drzewo GitHuba) tworzy listę dokumentów do wygenerowania."""
    paths = set(repo_paths)
    specs: list[Spec] = []

    if DATA_DOCS_T in paths and DATA_DOCS_HTML in paths:
        specs += [_docs_main(l) for l in langs]
    if DATA_HSHARP in paths:
        specs.append(_hsharp_doc())
    if DATA_RELEASES in paths:
        specs += [_releases_doc(l) for l in langs]

    for p in sorted(paths):
        if p.startswith(PAGES_PREFIX) and p.endswith(".hcs"):
            slug = re.sub(r"^cmd/pages/|\.hcs$", "", p)
            if slug not in SKIP_PAGES:
                specs.append(_page_doc(p))
    return specs


# ───────────────────────── konfiguracja i logi ─────────────────────────

DEFAULT_REPO = "HackerOS-Linux-System/HackerOS-Website"
DEFAULT_LANGS = "pl,en,de,fr,es,it,ru,uk,zh,ja"   # języki bez treści w docs_t.hcs są pomijane
USER_AGENT = "HackerOS-Manager/1.0 (+https://github.com/HackerOS-Linux-System)"
MANIFEST_NAME = "manifest.json"


def log(msg: str) -> None:
    print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {msg}", flush=True)


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


@dataclass
class Config:
    repo: str = DEFAULT_REPO
    branch: str = "main"
    token: str = ""
    output: Path = Path("output")
    langs: list[str] = field(default_factory=lambda: DEFAULT_LANGS.split(","))
    interval: int = 3600          # sekundy między synchronizacjami
    once: bool = False            # jedna synchronizacja i wyjście
    force: bool = False           # ignoruj sygnatury, wygeneruj wszystko od nowa
    local: str = ""               # ścieżka do lokalnej kopii repo (zamiast GitHuba)
    timeout: int = 30

    @classmethod
    def from_env(cls) -> "Config":
        env = os.environ.get
        return cls(
            repo=env("HOS_REPO", DEFAULT_REPO),
            branch=env("HOS_BRANCH", "main"),
            token=env("GITHUB_TOKEN", ""),
            output=Path(env("HOS_OUTPUT_DIR", "output")),
            langs=[x.strip() for x in env("HOS_LANGS", DEFAULT_LANGS).split(",") if x.strip()],
            interval=max(60, _env_int("HOS_INTERVAL", 3600)),
            once=env("HOS_ONCE", "0").lower() in {"1", "true", "yes"},
            local=env("HOS_LOCAL_SOURCE", ""),
            timeout=max(5, _env_int("HOS_HTTP_TIMEOUT", 30)),
        )


# ───────────────────────── źródła plików ─────────────────────────

class NotModified(Exception):
    """GitHub zwrócił 304 - drzewo repozytorium bez zmian od ostatniego razu."""


class HttpError(Exception):
    def __init__(self, status: int, url: str, detail: str = ""):
        super().__init__(f"HTTP {status} {url} {detail}".strip())
        self.status = status


def git_blob_sha(data: bytes) -> str:
    """SHA bloba tak, jak liczy go git (zgodne z polem `sha` w API GitHuba)."""
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def _decode(data: bytes) -> str:
    return data.decode("utf-8-sig", errors="replace").replace("\r\n", "\n")


def _http_get(url: str, headers: dict[str, str] | None = None,
              timeout: int = 30, retries: int = 3) -> tuple[int, dict[str, str], bytes]:
    last: HttpError | None = None
    for attempt in range(retries):
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, **(headers or {})})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.status, dict(r.headers), r.read()
        except urllib.error.HTTPError as e:
            if e.code == 304:
                return 304, dict(e.headers), b""
            last = HttpError(e.code, url)
            if e.code < 500:                  # 4xx (w tym limit API) - ponawianie nic nie da
                raise last from e
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            last = HttpError(0, url, str(e))
        time.sleep(2 ** attempt)
    assert last is not None
    raise last


def _wanted(path: str) -> bool:
    return path.startswith("cmd/") and path.endswith(".hcs")


class LocalSource:
    """Lokalna kopia repozytorium (do testów lub pracy offline)."""

    def __init__(self, root: str):
        self.root = Path(root)
        self.etag: str | None = None
        self.label = f"local:{self.root}"

    def tree(self) -> dict[str, str]:
        out: dict[str, str] = {}
        for p in sorted((self.root / "cmd").rglob("*.hcs")):
            rel = p.relative_to(self.root).as_posix()
            out[rel] = git_blob_sha(p.read_bytes())
        if not out:
            raise RuntimeError(f"brak plików cmd/**/*.hcs w {self.root}")
        return out

    def read(self, path: str) -> str:
        return _decode((self.root / path).read_bytes())


class GitHubSource:
    """Drzewo przez API GitHuba (z ETag), a gdy API jest niedostępne lub ma
    wyczerpany limit - fallback na archiwum zip z codeload.github.com."""

    def __init__(self, repo: str, branch: str, token: str, timeout: int, etag: str | None):
        self.repo, self.branch, self.token, self.timeout = repo, branch, token, timeout
        self.etag_in = etag
        self.etag: str | None = None
        self.label = f"{repo}@{branch}"
        self._zip: dict[str, bytes] | None = None

    def _api_headers(self) -> dict[str, str]:
        h = {"Accept": "application/vnd.github+json"}
        if self.token:
            h["Authorization"] = f"Bearer {self.token}"
        return h

    def tree(self) -> dict[str, str]:
        try:
            return self._tree_api()
        except NotModified:
            raise
        except (HttpError, ValueError, KeyError) as e:
            log(f"API GitHuba niedostępne ({e}) - pobieram archiwum zip")
            return self._tree_zip()

    def _tree_api(self) -> dict[str, str]:
        url = f"https://api.github.com/repos/{self.repo}/git/trees/{urllib.parse.quote(self.branch)}?recursive=1"
        headers = self._api_headers()
        if self.etag_in:
            headers["If-None-Match"] = self.etag_in
        status, hdrs, body = _http_get(url, headers, self.timeout)
        if status == 304:
            raise NotModified()
        data = json.loads(body)
        if data.get("truncated"):
            raise ValueError("drzewo obcięte przez API")
        self.etag = next((v for k, v in hdrs.items() if k.lower() == "etag"), None)
        return {e["path"]: e["sha"] for e in data["tree"]
                if e.get("type") == "blob" and _wanted(e["path"])}

    def _tree_zip(self) -> dict[str, str]:
        url = f"https://codeload.github.com/{self.repo}/zip/refs/heads/{urllib.parse.quote(self.branch)}"
        _, _, body = _http_get(url, timeout=max(self.timeout, 120))
        files: dict[str, bytes] = {}
        with zipfile.ZipFile(io.BytesIO(body)) as zf:
            for name in zf.namelist():
                rel = name.split("/", 1)[1] if "/" in name else name   # zdejmij katalog główny
                if _wanted(rel):
                    files[rel] = zf.read(name)
        if not files:
            raise RuntimeError("archiwum nie zawiera plików cmd/**/*.hcs")
        self._zip = files
        self.etag = None
        return {p: git_blob_sha(b) for p, b in files.items()}

    def read(self, path: str) -> str:
        if self._zip is not None:
            return _decode(self._zip[path])
        url = f"https://raw.githubusercontent.com/{self.repo}/{urllib.parse.quote(self.branch)}/{urllib.parse.quote(path)}"
        _, _, body = _http_get(url, timeout=self.timeout)
        return _decode(body)


# ───────────────────────── zapis wyników ─────────────────────────

def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    os.replace(tmp, path)


def _doc_path(out: Path, slug: str) -> Path:
    root = out.resolve()
    p = (root / f"{slug}.md").resolve()
    if root not in p.parents:
        raise ValueError(f"niebezpieczny slug: {slug!r}")
    return p


def _prune_empty_dirs(out: Path, start: Path) -> None:
    root = out.resolve()
    d = start.parent
    while d != root and root in d.parents:
        try:
            d.rmdir()
        except OSError:
            break
        d = d.parent


def load_manifest(out: Path) -> dict:
    try:
        data = json.loads((out / MANIFEST_NAME).read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("docs"), dict):
            return data
    except (OSError, json.JSONDecodeError):
        pass
    return {"version": 1, "docs": {}}


def render_index(docs: dict[str, dict], label: str) -> str:
    groups: dict[str, list[tuple[str, dict]]] = {}
    for slug, meta in sorted(docs.items()):
        groups.setdefault(slug.split("/", 1)[0] if "/" in slug else "", []).append((slug, meta))
    lines = ["# HackerOS — dokumentacja (Markdown)", "",
             f"Źródło: `{label}` · dokumentów: {len(docs)}", ""]
    for group in sorted(groups, key=lambda g: (g != "", g)):
        lines += [f"## {group or 'Główne'}", ""]
        for slug, meta in groups[group]:
            lines.append(f"- [{meta.get('title') or slug}]({urllib.parse.quote(slug)}.md)")
        lines.append("")
    return "\n".join(lines)


# ───────────────────────── synchronizacja ─────────────────────────

@dataclass
class Stats:
    added: int = 0
    updated: int = 0
    unchanged: int = 0
    removed: int = 0
    skipped: int = 0     # brak treści (stuby, brak tłumaczenia)
    errors: int = 0
    not_modified: bool = False

    def __str__(self) -> str:
        if self.not_modified:
            return "repozytorium bez zmian (ETag 304)"
        return (f"nowe: {self.added}, zaktualizowane: {self.updated}, bez zmian: {self.unchanged}, "
                f"usunięte: {self.removed}, pominięte: {self.skipped}, błędy: {self.errors}")


def sync(source, cfg: Config) -> Stats:
    out = cfg.output
    manifest = load_manifest(out)
    old_docs: dict[str, dict] = manifest["docs"]
    stats = Stats()

    # szybka ścieżka: to samo drzewo, te same języki i ta sama wersja konwertera
    same_setup = (manifest.get("langs") == cfg.langs
                  and manifest.get("converter") == CONVERTER_VERSION
                  and manifest.get("source") == source.label)
    if isinstance(source, GitHubSource) and same_setup and not cfg.force:
        source.etag_in = manifest.get("tree_etag")
    elif isinstance(source, GitHubSource):
        source.etag_in = None

    try:
        shas = source.tree()
    except NotModified:
        stats.not_modified = True
        return stats

    specs = discover(list(shas), cfg.langs)
    cache: dict[str, str] = {}
    new_docs: dict[str, dict] = {}
    changed = False
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")

    for spec in specs:
        sig = spec.signature(shas)
        prev = old_docs.get(spec.slug)
        try:
            target = _doc_path(out, spec.slug)
            if prev and prev.get("signature") == sig and target.exists() and not cfg.force:
                new_docs[spec.slug] = prev
                stats.unchanged += 1
                continue
            for dep in spec.deps:
                if dep not in cache:
                    cache[dep] = source.read(dep)
            doc = spec.build({d: cache[d] for d in spec.deps})
        except Exception as e:                      # jeden zły dokument nie zatrzymuje reszty
            stats.errors += 1
            log(f"BŁĄD {spec.slug}: {type(e).__name__}: {e}")
            if prev:
                new_docs[spec.slug] = prev          # zachowaj poprzednią wersję
            continue
        if doc is None:
            stats.skipped += 1
            continue
        _atomic_write(target, doc.markdown)
        new_docs[spec.slug] = {"title": doc.title, "signature": sig,
                               "chars": len(doc.markdown), "updated": now}
        stats.updated += 1 if prev else 0
        stats.added += 0 if prev else 1
        changed = True
        log(f"{'zaktualizowano' if prev else 'dodano'}: {spec.slug}.md ({len(doc.markdown)} zn.)")

    # dokumenty, których już nie ma w źródle (usunięta strona / stub / język)
    for slug in set(old_docs) - set(new_docs):
        try:
            p = _doc_path(out, slug)
            p.unlink(missing_ok=True)
            _prune_empty_dirs(out, p)
        except (OSError, ValueError) as e:
            log(f"nie udało się usunąć {slug}: {e}")
            continue
        stats.removed += 1
        changed = True
        log(f"usunięto: {slug}.md")

    manifest.update({"version": 1, "converter": CONVERTER_VERSION, "source": source.label,
                     "langs": cfg.langs, "tree_etag": source.etag, "docs": new_docs})
    if changed or not (out / "index.md").exists():
        manifest["updated"] = now
        _atomic_write(out / "index.md", render_index(new_docs, source.label))
    _atomic_write(out / MANIFEST_NAME, json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
    return stats


def make_source(cfg: Config):
    if cfg.local:
        return LocalSource(cfg.local)
    etag = load_manifest(cfg.output).get("tree_etag")
    return GitHubSource(cfg.repo, cfg.branch, cfg.token, cfg.timeout, etag)


# ───────────────────────── uruchomienie ─────────────────────────

def load_dotenv() -> None:
    """Wczytuje KLUCZ=wartość z pliku .env (obok main.py lub w katalogu roboczym).
    Nie nadpisuje zmiennych ustawionych w panelu. Plik .env jest poza gitem."""
    for base in {Path(__file__).resolve().parent, Path.cwd()}:
        try:
            lines = (base / ".env").read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        for line in lines:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.strip().removeprefix("export ").strip()
            val = val.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = val


def discord_token() -> str:
    """DISCORD_TOKEN ze zmiennej środowiskowej lub z pliku .discord_token."""
    token = os.environ.get("DISCORD_TOKEN", "").strip()
    if token:
        return token
    for base in (Path(__file__).resolve().parent, Path.cwd()):
        try:
            return (base / ".discord_token").read_text(encoding="utf-8").split()[0]
        except (OSError, IndexError):
            continue
    return ""


def parse_args(argv: list[str] | None) -> Config:
    cfg = Config.from_env()
    ap = argparse.ArgumentParser(description="HackerOS-Manager: dokumentacja HackerOS (.hcs) -> Markdown")
    ap.add_argument("--once", action="store_true", help="jedna synchronizacja i wyjście")
    ap.add_argument("--force", action="store_true", help="wygeneruj wszystkie dokumenty od nowa")
    ap.add_argument("--local", metavar="DIR", help="użyj lokalnej kopii repo zamiast GitHuba")
    ap.add_argument("--output", metavar="DIR", help="katalog wyjściowy (domyślnie: output)")
    ap.add_argument("--repo", help=f"repozytorium GitHub (domyślnie: {DEFAULT_REPO})")
    ap.add_argument("--branch", help="gałąź (domyślnie: main)")
    ap.add_argument("--interval", type=int, help="sekundy między synchronizacjami (min. 60)")
    ap.add_argument("--langs", help=f"języki, po przecinku (domyślnie: {DEFAULT_LANGS})")
    a = ap.parse_args(argv)
    if a.once: cfg.once = True
    if a.force: cfg.force = True
    if a.local: cfg.local = a.local
    if a.output: cfg.output = Path(a.output)
    if a.repo: cfg.repo = a.repo
    if a.branch: cfg.branch = a.branch
    if a.interval: cfg.interval = max(60, a.interval)
    if a.langs: cfg.langs = [x.strip() for x in a.langs.split(",") if x.strip()]
    return cfg


def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    cfg = parse_args(argv)
    log("HackerOS-Manager uruchomiony poprawnie")
    log(f"źródło: {'lokalnie ' + cfg.local if cfg.local else cfg.repo + '@' + cfg.branch}"
        f" · wyjście: {cfg.output} · co {cfg.interval}s"
        f"{' · z tokenem GitHub' if cfg.token else ''}")

    token = discord_token()
    if token and not cfg.once:
        try:
            import discord_bot
        except ImportError as e:
            log(f"BŁĄD: brak biblioteki discord.py ({e}) - uruchamiam tylko synchronizację dokumentacji")
        else:
            return discord_bot.run(sys.modules[__name__], cfg, token)
    elif not token:
        log("Brak DISCORD_TOKEN (zmienna, .env lub plik .discord_token) - bot Discord NIE jest uruchomiony, "
            "działa tylko synchronizacja dokumentacji")

    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, lambda *_: stop.set())
        except (ValueError, OSError):
            pass

    exit_code = 0
    while not stop.is_set():
        ok = True
        try:
            stats = sync(make_source(cfg), cfg)
            log(f"synchronizacja zakończona: {stats}")
            ok = stats.errors == 0
        except Exception as e:
            ok = False
            log(f"BŁĄD synchronizacji: {type(e).__name__}: {e}")
        cfg.force = False                      # --force dotyczy tylko pierwszego przebiegu
        if cfg.once:
            exit_code = 0 if ok else 1
            break
        wait = cfg.interval if ok else min(cfg.interval, 600)   # po błędzie próbuj szybciej
        log(f"następna synchronizacja za {wait}s")
        stop.wait(wait)

    log("zatrzymano")
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
