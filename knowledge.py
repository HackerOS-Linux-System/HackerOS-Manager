from __future__ import annotations

import json
import math
import os
import re
import threading
import time
import urllib.parse
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

# ───────────────────────── konfiguracja ─────────────────────────

DEFAULT_REPOS = (
    "HackerOS-Linux-System/H-Sharp=h#|hsharp|h-sharp|h sharp,"
    "HackerOS-Linux-System/hsh=hsh,"
    "HackerOS-Linux-System/hhc=hhc"
)
H_SHARP_REPO = "HackerOS-Linux-System/H-Sharp"
H_SHARP_DOC = "h-sharp/docs"

GUIDE_RE = re.compile(r"poradnik|tutorial|guide|przewodnik|od zera|kurs\b|sk[łl]adni|syntax|krok po kroku|"
                      r"naucz|learn|wyja[śs]nij.*(wszystko|dok[łl]adnie)|pe[łl]n[aey]", re.I)

STOPWORDS = frozenset("""
a i o u w z ze na do od po za to ta ten tej tym te nie tak jak co czy ale lub oraz dla przy jest są być
mi mnie mam masz ma się sie że ze bo gdy jak jaki jakie jaka jest są był była było będzie
the an of to in on at is are was be for and or with by this that it as from how what why do does can
i you my me we your please pls hej cześć czesc witam dzięki dzieki
przez jeśli jesli jeżeli jezeli który która które ktory ktora ktore można mozna mogę moge chcę chce proszę prosze
bardzo tylko też tez już juz nad pod bez gdzie kiedy dlaczego powiedz pokaż pokaz napisz daj zrobić zrobic
please tell show write give make get want need
""".split())

_SKIP_EXT = {".png", ".jpg", ".jpeg", ".gif", ".svg", ".ico", ".webp", ".pdf", ".zip", ".gz", ".xz", ".tar",
             ".bin", ".so", ".o", ".a", ".exe", ".woff", ".woff2", ".ttf", ".mp3", ".mp4", ".iso"}


@dataclass
class KnowledgeConfig:
    repos: str = DEFAULT_REPOS
    cache_ttl: int = 3600
    http_timeout: int = 20
    normal_budget: int = 14_000         # znaków kontekstu przy zwykłym pytaniu
    guide_budget: int = 70_000          # znaków kontekstu przy prośbie o poradnik
    lang: str = "pl"

    @classmethod
    def from_env(cls, lang: str = "pl") -> "KnowledgeConfig":
        env = os.environ.get

        def num(name: str, default: int, lo: int) -> int:
            try:
                return max(lo, int(env(name, "") or default))
            except ValueError:
                return default

        return cls(repos=env("HOS_AI_REPOS", DEFAULT_REPOS) or DEFAULT_REPOS,
                   cache_ttl=num("HOS_AI_CACHE_TTL", cls.cache_ttl, 300),
                   http_timeout=num("HOS_AI_HTTP_TIMEOUT", cls.http_timeout, 5),
                   normal_budget=num("HOS_AI_CONTEXT_CHARS", cls.normal_budget, 2000),
                   guide_budget=num("HOS_AI_GUIDE_CONTEXT_CHARS", cls.guide_budget, 10_000),
                   lang=lang)


def parse_repos(spec: str) -> list[tuple[str, list[str]]]:
    """'owner/repo=alias1|alias2, owner/repo2' -> [(repo, [aliasy])] (nazwa repo też jest aliasem)."""
    out = []
    for part in spec.split(","):
        part = part.strip()
        if not part or "/" not in part.split("=")[0]:
            continue
        repo, _, aliases = part.partition("=")
        repo = repo.strip()
        names = [a.strip().casefold() for a in aliases.split("|") if a.strip()]
        names.append(repo.split("/", 1)[1].casefold())
        out.append((repo, sorted(set(names), key=len, reverse=True)))
    return out


# ───────────────────────── tokenizacja i wyszukiwanie ─────────────────────────

def normalize_query(text: str) -> str:
    """'H#', 'h sharp', 'H-Sharp' -> 'hsharp' (jeden token), żeby wyszukiwanie je łączyło."""
    t = text.casefold()
    t = re.sub(r"(?<![a-z0-9])h\s*#", "hsharp", t)
    t = re.sub(r"(?<![a-z0-9])h[\s-]+sharp(?![a-z0-9])", "hsharp", t)
    return t


def tokenize(text: str) -> list[str]:
    words = re.findall(r"[a-z0-9ąćęłńóśźż]+", normalize_query(text))
    out = []
    for w in words:
        if len(w) < 2 or w in STOPWORDS:
            continue
        out.append(w[:6] if len(w) > 6 else w)                   # prymitywny stemming (instalacja ~ instalować)
    return out


def split_pack(text: str, limit: int) -> list[str]:
    """Dzieli tekst na kawałki <= limit: po pustych liniach, a zbyt długie akapity po liniach/znakach."""
    pieces, cur = [], ""
    for para in re.split(r"\n{2,}", text.strip()):
        while len(para) > limit:                                # pojedynczy gigantyczny akapit
            cut = para.rfind("\n", 0, limit)
            cut = cut if cut > limit // 2 else limit
            if cur:
                pieces.append(cur)
                cur = ""
            pieces.append(para[:cut])
            para = para[cut:].lstrip("\n")
        if cur and len(cur) + 2 + len(para) > limit:
            pieces.append(cur)
            cur = para
        else:
            cur = f"{cur}\n\n{para}" if cur else para
    if cur:
        pieces.append(cur)
    return [p for p in pieces if p.strip()]


@dataclass
class Chunk:
    slug: str
    title: str
    heading: str
    text: str
    tf: Counter = field(default_factory=Counter)
    head_tokens: frozenset = frozenset()


class DocIndex:
    """Indeks fragmentów dokumentacji Markdown (sekcje po nagłówkach, <= `chunk` znaków)."""

    def __init__(self, docs: dict[str, tuple[str, str]], chunk: int = 1800) -> None:
        self.docs = docs                                          # slug -> (tytuł, markdown)
        self.chunks: list[Chunk] = []
        for slug, (title, md) in docs.items():
            for sec in re.split(r"(?m)^(?=#{1,4} )", md):
                sec = sec.strip()
                if not sec:
                    continue
                m = re.match(r"#{1,4}\s+(.+)", sec)
                heading = m.group(1).strip() if m else title
                for piece in split_pack(sec, chunk):
                    c = Chunk(slug, title, heading, piece, Counter(tokenize(piece)),
                              frozenset(tokenize(f"{title} {heading}")))
                    self.chunks.append(c)
        n = max(1, len(self.chunks))
        df: Counter = Counter()
        for c in self.chunks:
            df.update(c.tf.keys())
        self.idf = {t: math.log(1 + n / d) for t, d in df.items()}

    def search(self, query: str, budget: int, exclude: set[str] = frozenset()) -> list[Chunk]:
        q = set(tokenize(query))
        if not q:
            return []
        scored = []
        for c in self.chunks:
            if c.slug in exclude:
                continue
            s = 0.0
            for t in q:
                tf = c.tf.get(t, 0)
                if tf:
                    s += self.idf.get(t, 1.0) * (1 + math.log(tf))
                if t in c.head_tokens:
                    s += 2.0 * self.idf.get(t, 1.0)
            if s > 0:
                scored.append((s, c))
        scored.sort(key=lambda x: -x[0])
        if scored:                                                # odetnij słabe trafienia (< 30% najlepszego wyniku)
            floor = scored[0][0] * 0.3
            scored = [x for x in scored if x[0] >= floor]
        picked, used = [], 0
        for s, c in scored[:40]:
            if used + len(c.text) > budget:
                continue
            picked.append(c)
            used += len(c.text)
        return picked


# ───────────────────────── GitHub ─────────────────────────

@dataclass
class RepoInfo:
    repo: str
    branch: str = "main"
    fetched: float = 0.0
    description: str = ""
    tag: str = ""
    published: str = ""
    notes: str = ""
    readme: str = ""
    release_known: bool = False                                  # czy udało się zapytać API o wydania/tagi
    paths: list[str] = field(default_factory=list)
    files: dict[str, str] = field(default_factory=dict)          # cache plików pobranych z repo


class GitHubKnowledge:
    def __init__(self, cfg: KnowledgeConfig, http_get: Callable, token: str = "", log=print) -> None:
        self.cfg, self.http_get, self.token, self.log = cfg, http_get, token, log
        self.specs = parse_repos(cfg.repos)
        self._info: dict[str, RepoInfo] = {}
        self._failed_at: dict[str, float] = {}
        self._warned: set[str] = set()
        self._lock = threading.Lock()

    # ----- HTTP -----

    def _api(self, path: str) -> dict | list:
        headers = {"Accept": "application/vnd.github+json"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        _, _, body = self.http_get(f"https://api.github.com/{path}", headers, self.cfg.http_timeout, 2)
        return json.loads(body)

    def _raw(self, repo: str, branch: str, path: str) -> str:
        url = f"https://raw.githubusercontent.com/{repo}/{urllib.parse.quote(branch)}/{urllib.parse.quote(path)}"
        _, _, body = self.http_get(url, None, self.cfg.http_timeout, 2)
        return body.decode("utf-8-sig", errors="replace").replace("\r\n", "\n")

    # ----- repozytorium -----

    def match(self, query: str) -> list[str]:
        """Repozytoria wspomniane w pytaniu (po aliasach, jako osobne słowa)."""
        q = query.casefold()
        found = []
        for repo, aliases in self.specs:
            for a in aliases:
                if re.search(rf"(?<![a-z0-9]){re.escape(a)}(?![a-z0-9#])" if not a.endswith("#")
                             else rf"(?<![a-z0-9]){re.escape(a)}", q):
                    found.append(repo)
                    break
        return found

    def get(self, repo: str, force: bool = False) -> RepoInfo | None:
        """Dane repozytorium z cache lub z GitHuba. Przy błędzie: ostatnia dobra kopia albo None."""
        now = time.time()
        with self._lock:
            info = self._info.get(repo)
            if info and not force and now - info.fetched < self.cfg.cache_ttl:
                return info
            if now - self._failed_at.get(repo, 0) < 300:          # po błędzie nie męcz GitHuba częściej niż co 5 min
                return info
        try:
            fresh = self._fetch(repo, info)
        except Exception as e:                                    # noqa: BLE001  (HttpError, JSON, sieć)
            with self._lock:
                self._failed_at[repo] = now
            if repo not in self._warned:
                self._warned.add(repo)
                self.log(f"wiedza GitHub: nie udało się pobrać {repo}: {type(e).__name__}: {e}"
                         f"{' (używam starej kopii)' if info else ''}")
            return info
        with self._lock:
            self._info[repo] = fresh
            self._failed_at.pop(repo, None)
            self._warned.discard(repo)
        return fresh

    def _fetch(self, repo: str, old: RepoInfo | None) -> RepoInfo:
        meta_err: Exception | None = None
        try:
            meta = self._api(f"repos/{repo}")
        except Exception as e:                                    # noqa: BLE001  (limit API / blokada): spróbuj samego raw
            meta, meta_err = {}, e
        branch = meta.get("default_branch") or "main"
        info = RepoInfo(repo=repo, branch=branch, fetched=time.time(),
                        description=meta.get("description") or "")
        if meta_err is None:
            try:                                                  # najnowsze wydanie, a bez wydań - najnowszy tag
                rel = self._api(f"repos/{repo}/releases/latest")
                info.tag = rel.get("tag_name") or ""
                info.published = (rel.get("published_at") or "")[:10]
                info.notes = (rel.get("body") or "").strip()
                info.release_known = True
            except Exception:                                     # noqa: BLE001  (404: brak wydań)
                try:
                    tags = self._api(f"repos/{repo}/tags?per_page=1")
                    info.release_known = True
                    if tags:
                        info.tag = tags[0].get("name", "")
                except Exception:                                 # noqa: BLE001
                    info.release_known = old.release_known if old else False
                    if old:
                        info.tag, info.published, info.notes = old.tag, old.published, old.notes
        if meta_err is None:
            try:
                tree = self._api(f"repos/{repo}/git/trees/{urllib.parse.quote(branch)}?recursive=1")
                info.paths = [e["path"] for e in tree.get("tree", []) if e.get("type") == "blob"]
            except Exception:                                     # noqa: BLE001
                info.paths = old.paths if old else []
        else:
            info.paths = old.paths if old else []
            if old:
                info.tag, info.published, info.notes = old.tag, old.published, old.notes
                info.release_known = old.release_known
        raw_ok = False
        for br in ([branch] if meta_err is None else [branch, "master"]):
            try:
                info.readme, info.branch, raw_ok = self._raw(repo, br, "README.md"), br, True
                break
            except Exception:                                     # noqa: BLE001
                info.readme = old.readme if old else ""
        if meta_err is not None and not raw_ok:
            raise meta_err                                        # ani API, ani raw: sieć/GitHub niedostępne
        if old and old.branch == info.branch:
            info.files = dict(old.files)
        return info

    def read_file(self, info: RepoInfo, path: str, limit: int) -> str:
        if path not in info.files:
            try:
                info.files[path] = self._raw(info.repo, info.branch, path)
            except Exception:                                     # noqa: BLE001
                return ""
        return info.files[path][:limit]

    # ----- kontekst -----

    def blocks(self, repo: str, query: str, guide: bool) -> list[str]:
        info = self.get(repo)
        if info is None:
            return []
        out = []
        head = [f"GitHub repository {repo} (branch {info.branch})"]
        if info.description:
            head.append(info.description)
        if info.tag:
            head.append(f"LATEST RELEASE/TAG: {info.tag}" + (f" (published {info.published})" if info.published else ""))
        elif info.release_known:
            head.append("No published release or tag was found on GitHub.")
        else:
            head.append("The latest release/tag could NOT be checked right now (GitHub API unreachable); do not "
                        "state a version number as current - say it could not be verified.")
        out.append(_block("GitHub", "\n".join(head), info.notes[: (4000 if guide else 1500)] if info.notes else ""))
        if info.readme:
            out.append(_block("GitHub", f"{repo}/README.md", info.readme[: (40_000 if guide else 8000)]))
        summary = structure_summary(info.paths)
        if summary:
            out.append(_block("GitHub", f"{repo} - repository structure (file names only)", summary))
        q = set(tokenize(query))
        docs = [p for p in info.paths if re.search(r"(^|/)docs?/", p) and p.lower().endswith((".md", ".txt"))
                and not p.lower().endswith("readme.md")]
        used = 0
        for p in rank_paths(docs, q)[: (6 if guide else 2)]:
            text = self.read_file(info, p, 12_000 if guide else 3000)
            if text and used + len(text) <= (30_000 if guide else 6000):
                used += len(text)
                out.append(_block("GitHub", f"{repo}/{p}", text))
        ex = [p for p in info.paths if p.startswith("examples/") and Path(p).suffix.lower() not in _SKIP_EXT]
        for p in rank_paths(ex, q)[: (6 if guide else 2)]:
            text = self.read_file(info, p, 3000)
            if text:
                out.append(_block("GitHub", f"{repo}/{p} (example)", text))
        return out


def rank_paths(paths: list[str], q: set[str]) -> list[str]:
    """Ścieżki pasujące do pytania najpierw, potem alfabetycznie (stabilnie)."""
    def score(p: str) -> tuple[int, str]:
        toks = set(tokenize(p.replace("/", " ").replace("_", " ").replace("-", " ").replace(".", " ")))
        return (-len(toks & q), p)
    return sorted(paths, key=score)


def structure_summary(paths: list[str], per_dir: int = 100) -> str:
    """Spis katalogu głównego i zawartość katalogów std/examples/docs (same nazwy plików)."""
    if not paths:
        return ""
    top: dict[str, set[str]] = {}
    root_files = []
    for p in paths:
        parts = p.split("/")
        if len(parts) == 1:
            root_files.append(p)
        else:
            top.setdefault(parts[0], set()).add(parts[1] if len(parts) > 2 else parts[1])
    lines = ["Top level: " + ", ".join(sorted(f"{d}/" for d in top) + sorted(root_files))]
    for d in ("std", "stdlib", "lib", "examples", "docs", "doc", "tests"):
        if d in top:
            names = sorted(top[d])
            extra = f" (+{len(names) - per_dir} more)" if len(names) > per_dir else ""
            lines.append(f"{d}/ ({len(names)} entries): " + ", ".join(names[:per_dir]) + extra)
    return "\n".join(lines)


def _block(origin: str, title: str, body: str) -> str:
    body = body.strip()
    return f"=== [{origin}] {title} ===\n{body}\n" if body else f"=== [{origin}] {title} ===\n"


# ───────────────────────── główna klasa ─────────────────────────

@dataclass
class Context:
    text: str
    sources: list[str]
    guide: bool
    repos: list[str]


class Knowledge:
    def __init__(self, cfg: KnowledgeConfig, docs_dir: Path, http_get: Callable, github_token: str = "",
                 log=print) -> None:
        self.cfg, self.docs_dir, self.log = cfg, Path(docs_dir), log
        self.gh = GitHubKnowledge(cfg, http_get, github_token, log)
        self._index: DocIndex | None = None
        self._index_key: tuple | None = None
        self._lock = threading.Lock()

    # ----- lokalne dokumenty -----

    def _lang_ok(self, slug: str, available: set[str]) -> bool:
        """Z dokumentów wielojęzycznych (hackeros-documentation[-xx], releases[-xx]) bierzemy jeden język."""
        for base in ("hackeros-documentation", "releases"):
            if slug == base or slug.startswith(base + "-"):
                want = base if self.cfg.lang == "pl" else f"{base}-{self.cfg.lang}"
                if want not in available:
                    want = f"{base}-en" if f"{base}-en" in available else base
                return slug == want
        return True

    def index(self) -> DocIndex:
        manifest = self.docs_dir / "manifest.json"
        try:
            key = (manifest.stat().st_mtime_ns, manifest.stat().st_size)
        except OSError:
            key = None
        with self._lock:
            if self._index is not None and self._index_key == key:
                return self._index
            docs: dict[str, tuple[str, str]] = {}
            try:
                meta = json.loads(manifest.read_text(encoding="utf-8")).get("docs", {})
            except (OSError, json.JSONDecodeError, AttributeError):
                meta = {}
            slugs = set(meta)
            for slug, m in meta.items():
                if not self._lang_ok(slug, slugs):
                    continue
                try:
                    root = self.docs_dir.resolve()
                    p = (root / f"{slug}.md").resolve()
                    if root not in p.parents:
                        continue
                    docs[slug] = (str(m.get("title") or slug), p.read_text(encoding="utf-8"))
                except OSError:
                    continue
            self._index, self._index_key = DocIndex(docs), key
            return self._index

    # ----- API -----

    def is_guide(self, query: str) -> bool:
        return bool(GUIDE_RE.search(query))

    def refresh_github(self) -> None:
        """Rozgrzewka cache (np. co godzinę w tle), żeby pierwsze pytanie o H# nie czekało na GitHub."""
        for repo, _ in self.gh.specs:
            if repo == H_SHARP_REPO:
                self.gh.get(repo, force=True)

    def context_for(self, query: str, history_query: str = "", cap: int | None = None) -> Context:
        """Fragmenty źródeł do prompta. `query` = ostatnia wiadomość, `history_query` = poprzednie (dla kontekstu)."""
        full_q = f"{query}\n{history_query}".strip()
        guide = self.is_guide(query)
        budget = self.cfg.guide_budget if guide else self.cfg.normal_budget
        if cap:                                                   # dostawca z małym limitem tokenów
            budget = min(budget, cap)
        repos = self.gh.match(full_q)
        h_sharp = H_SHARP_REPO in repos or "hsharp" in tokenize(full_q)
        if h_sharp and H_SHARP_REPO not in repos and any(r == H_SHARP_REPO for r, _ in self.gh.specs):
            repos.insert(0, H_SHARP_REPO)

        parts: list[str] = []
        sources: list[str] = []
        idx = self.index()
        used = 0

        def add(block: str, label: str, cost_free: bool = False) -> None:
            nonlocal used
            parts.append(block)
            sources.append(label)
            if not cost_free:
                used += len(block)

        for repo in repos:                                        # 1) GitHub (najświeższe)
            for b in self.gh.blocks(repo, full_q, guide):
                add(b, f"github:{repo}")

        if h_sharp and H_SHARP_DOC in idx.docs:                   # 2) dokumentacja H# ze strony
            title, md = idx.docs[H_SHARP_DOC]
            room = max(4000, budget - used)
            add(_block("Website docs", f"{title} (slug {H_SHARP_DOC})", md[: room if guide else min(room, 9000)]),
                f"docs:{H_SHARP_DOC}")

        room = max(0, budget - used)                              # 3) pasujące fragmenty reszty dokumentacji
        if room > 500:
            exclude = {H_SHARP_DOC} if h_sharp else set()
            for c in idx.search(full_q, min(room, 9000 if not guide else 20_000), exclude):
                add(_block("Website docs", f"{c.title} > {c.heading} (slug {c.slug})", c.text), f"docs:{c.slug}")
        text = "\n".join(parts)
        if cap and len(text) > cap:
            text = text[:cap] + "\n[... context shortened to fit the provider's limits ...]"
        return Context(text, sorted(set(sources)), guide, repos)
