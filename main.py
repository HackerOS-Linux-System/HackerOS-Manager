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

import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Callable

from bs4 import BeautifulSoup, NavigableString
from markdownify import MarkdownConverter

CONVERTER_VERSION = "3"  # zmiana wymusza ponowne wygenerowanie wszystkich dokumentów

PAGES_PREFIX = "cmd/pages/"
DATA_DOCS_T = "cmd/data/docs_t.hcs"
DATA_DOCS_HTML = "cmd/data/docs_html.hcs"
DATA_HSHARP = "cmd/data/hsharp_sections.hcs"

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


def _literal(lit: str) -> str | None:
    try:
        return json.loads(lit)       # w .hcs używane są tylko \" \n \\
    except json.JSONDecodeError:
        return None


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
        if not data:
            return None
        content = data["content"]
        fns = _split_functions(files[DATA_DOCS_HTML])

        def fragment(fn: str) -> str:
            lits = [_literal(m.group(1)) or "" for m in _END_LITERAL_RE.finditer(fns[fn])]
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


def discover(repo_paths: list[str], langs: list[str]) -> list[Spec]:
    """Z listy plików repo (drzewo GitHuba) tworzy listę dokumentów do wygenerowania."""
    paths = set(repo_paths)
    specs: list[Spec] = []

    if DATA_DOCS_T in paths and DATA_DOCS_HTML in paths:
        specs += [_docs_main(l) for l in langs]
    if DATA_HSHARP in paths:
        specs.append(_hsharp_doc())

    for p in sorted(paths):
        if p.startswith(PAGES_PREFIX) and p.endswith(".hcs"):
            slug = re.sub(r"^cmd/pages/|\.hcs$", "", p)
            if slug not in SKIP_PAGES:
                specs.append(_page_doc(p))
    return specs


if __name__ == "__main__":
    print("HackerOS-Manager uruchomiony poprawnie", flush=True)
