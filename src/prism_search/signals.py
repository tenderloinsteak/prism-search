"""Universal domain-agnostic document signal extractor and cross-host emergent phrase miner."""

from __future__ import annotations

import math
import re
import warnings
from collections import Counter, defaultdict
from urllib.parse import unquote, urljoin, urlsplit, urlunsplit

from bs4 import BeautifulSoup, XMLParsedAsHTMLWarning

from prism_search.contracts import DocumentSignals, OutboundLinkClasses, SourceClass
from prism_search.regions import RegionPack
from prism_search.security import scrub_url_credentials

# ---------------------------------------------------------------------------
# Source-class domain catalogs
# ---------------------------------------------------------------------------

_DOCS_WIKI_DOMAINS = (
    "wikipedia.org",
    "wikidata.org",
    "readthedocs.io",
    "readthedocs.org",
)

_ACADEMIC_DOMAINS = (
    "arxiv.org",
    "openalex.org",
    "doi.org",
    "nature.com",
    "ieee.org",
    "acm.org",
)

_CODE_FORGE_DOMAINS = (
    "github.com",
    "gitlab.com",
    "huggingface.co",
    "pypi.org",
    "npmjs.com",
)

_NEWS_DOMAINS = (
    "news.google.com",
    "reuters.com",
    "yna.co.kr",
)

_COMMUNITY_DOMAINS = (
    "news.ycombinator.com",
    "stackoverflow.com",
    "stackexchange.com",
    "reddit.com",
    "cafe.naver.com",
    "m.cafe.naver.com",
    "clien.net",
    "dcinside.com",
    "v2ex.com",
    "qiita.com",
    "zenn.dev",
)

_BLOG_DOMAINS = (
    "blog.naver.com",
    "m.blog.naver.com",
    "tistory.com",
    "velog.io",
    "medium.com",
    "substack.com",
    "brunch.co.kr",
)

_UNIVERSAL_OFFICIAL_SUFFIXES = (".gov", ".go.kr", ".go.jp", ".edu")

# ---------------------------------------------------------------------------
# Outbound link classification catalogs
# ---------------------------------------------------------------------------

_FORM_DOMAINS = (
    "forms.gle",
    "naver.me",
    "form.naver.com",
    "moaform.com",
    "walla.my",
    "typeform.com",
    "tally.so",
    "surveymonkey.com",
    "qualtrics.com",
)

_CTA_KO_SUBSTRINGS = (
    "참여하기",
    "설문 바로가기",
    "신청하기",
    "응모",
)

_CTA_EN_RE = re.compile(
    r"\b(?:apply(?:\s+now)?|register(?:\s+now)?|sign\s*up\s+for\s+event)\b",
    re.IGNORECASE,
)

_GITHUB_NON_REPO_FIRST_SEGMENTS = frozenset(
    {
        "about",
        "account",
        "collections",
        "contact",
        "customer-stories",
        "enterprise",
        "events",
        "explore",
        "features",
        "issues",
        "join",
        "login",
        "logout",
        "marketplace",
        "new",
        "notifications",
        "orgs",
        "password_reset",
        "pricing",
        "pulls",
        "search",
        "security",
        "settings",
        "signup",
        "site",
        "sponsors",
        "team",
        "topics",
        "trending",
    }
)

_FORGE_NON_REPO_FIRST_SEGMENTS = frozenset(
    {"explore", "join", "login", "pricing", "search", "settings", "signup", "users"}
)
_HF_NON_REPO_FIRST_SEGMENTS = _FORGE_NON_REPO_FIRST_SEGMENTS | {
    "docs",
    "blog",
    "models",
    "papers",
    "posts",
    "collections",
    "tasks",
    "enterprise",
    "inference-endpoints",
    "chat",
}

_COMMERCE_PATH_TOKENS = ("/pricing", "/plans", "/buy", "/shop")
_COMMERCE_ANCHOR_KO_TOKENS = ("가격", "요금제")
_COMMERCE_ANCHOR_EN_RE = re.compile(r"(?:/(?:pricing|plans|buy|shop)|\b(?:pricing|plans)\b)", re.I)

_EXCLUDED_SOCIAL_HOSTS = (
    "twitter.com",
    "x.com",
    "t.co",
    "facebook.com",
    "fb.com",
    "instagram.com",
    "pinterest.com",
    "tiktok.com",
    "threads.net",
    "sharer.kakao.com",
    "story.kakao.com",
    "accounts.kakao.com",
    "kauth.kakao.com",
    "share.naver.com",
    "nid.naver.com",
    "social-plugins.line.me",
    "addtoany.com",
    "sharethis.com",
    "addthis.com",
)

_EXCLUDED_PATH_FRAGMENTS = (
    "/sharer",
    "/share?",
    "/intent/tweet",
    "/intent/post",
    "/dialog/share",
    "/sharearticle",
    "/login",
    "/signin",
    "/sign-in",
    "/logout",
    "/oauth",
    "/nidlogin",
    "/privacy",
    "/terms",
    "/tos",
    "/cookie",
    "/cookies",
    "/legal",
    "/gdpr",
)

# ---------------------------------------------------------------------------
# Quantitative snippet extractor
# ---------------------------------------------------------------------------

_QUANT_RE = re.compile(
    r"(?:"
    # Semver / v-prefixed versions (e.g. v1.2.3, v2.4, v0.3.0-final)
    r"\bv\d+(?:\.\d+){1,3}(?:-[0-9A-Za-z.-]+)?\b"
    r"|"
    # Named software / OS / runtime versions (e.g. Python 3.12, macOS 15, iOS 18)
    r"\b(?:Python|Node(?:\.js)?|React|Next\.js|Rust|Go|Java|TypeScript|Django|FastAPI|"
    r"PostgreSQL|Ubuntu|macOS|iOS|iPadOS|Android|Windows|Chrome|Safari|CUDA|PyTorch|"
    r"TensorFlow|GPT|Claude|Gemini|Llama)\s+\d+(?:\.\d+){0,2}\b"
    r"|"
    # Prefix currency amounts (e.g. ₩50,000, $29/mo, ¥3,000, €19)
    r"(?:₩|\$|¥|€|£)\s?\d+(?:,\d{3})*(?:\.\d{1,2})?(?:\s?(?:[KMBkmb]|만|억))?"
    r"(?:/(?:mo|month|yr|year|월|년))?"
    r"|"
    # Suffix currency amounts (e.g. 50,000원, 3만원, 3,000円)
    r"(?<![0-9.,])\d+(?:,\d{3})*(?:\.\d{1,2})?\s?(?:만\s?원|억\s?원|천\s?원|원|円|KRW|USD|JPY|EUR)"
    r"(?:/(?:월|년|mo|yr))?"
    r"|"
    # Percentages (e.g. 75%, 12.5%, 250%)
    r"(?<![0-9.])\d{1,3}(?:\.\d{1,2})?%"
    r")",
    re.IGNORECASE,
)

# ---------------------------------------------------------------------------
# Multilingual emergent phrase mining
# ---------------------------------------------------------------------------

_SEGMENT_SPLIT_RE = re.compile(r"[\n\r.!?;:()\[\]{}\"'`「」『』【】<>|/·•—–,、。！？]+")
_HIRAGANA_RE = re.compile(r"[\u3040-\u309f]")
_JP_SCRIPT_TOKEN_RE = re.compile(
    r"[\u4e00-\u9fff]{2,}|[\u30a0-\u30ffー]{2,}|[A-Za-z0-9][A-Za-z0-9_-]+"
)
_GENERAL_TOKEN_RE = re.compile(r"[A-Za-z0-9\uac00-\ud7a3]+(?:-[A-Za-z0-9\uac00-\ud7a3]+)?")

_STOPWORDS_EN = frozenset(
    {
        "a",
        "about",
        "after",
        "all",
        "also",
        "an",
        "and",
        "any",
        "are",
        "as",
        "at",
        "be",
        "been",
        "before",
        "being",
        "between",
        "but",
        "by",
        "can",
        "com",
        "could",
        "did",
        "do",
        "does",
        "down",
        "during",
        "for",
        "from",
        "had",
        "has",
        "have",
        "he",
        "here",
        "how",
        "html",
        "http",
        "https",
        "i",
        "if",
        "in",
        "into",
        "is",
        "it",
        "its",
        "just",
        "may",
        "might",
        "more",
        "most",
        "my",
        "net",
        "no",
        "not",
        "of",
        "on",
        "only",
        "or",
        "org",
        "other",
        "our",
        "out",
        "over",
        "she",
        "should",
        "so",
        "some",
        "such",
        "than",
        "that",
        "the",
        "their",
        "then",
        "there",
        "these",
        "they",
        "this",
        "those",
        "through",
        "to",
        "up",
        "very",
        "was",
        "we",
        "were",
        "what",
        "when",
        "where",
        "which",
        "who",
        "why",
        "will",
        "with",
        "would",
        "www",
        "you",
        "your",
    }
)

_STOPWORDS_KO = frozenset(
    {
        "가능",
        "가장",
        "거기",
        "것",
        "경우",
        "공지",
        "관련",
        "관한",
        "그",
        "그것",
        "그러나",
        "그리고",
        "내일",
        "너무",
        "다음",
        "대한",
        "대해",
        "더",
        "더보기",
        "되는",
        "등",
        "따라",
        "때문",
        "또한",
        "매우",
        "모든",
        "모두",
        "무엇인가요",
        "뭐라고",
        "바로",
        "보기",
        "보통",
        "수",
        "안내",
        "알려줘",
        "알려주세요",
        "어떤",
        "어디",
        "어제",
        "언제",
        "여기",
        "오늘",
        "위한",
        "위해",
        "이",
        "이것",
        "이번",
        "인가요",
        "입니다",
        "있나요",
        "있다",
        "있는",
        "있으면",
        "자세히",
        "저",
        "정말",
        "주세요",
        "지난",
        "직접",
        "진짜",
        "찾아라",
        "찾아줘",
        "찾아주세요",
        "클릭",
        "통해",
        "하나요",
        "하는",
        "하지만",
        "함께",
        "합니다",
        "확인",
        "및",
    }
)

_STOPWORDS_JP = frozenset(
    {
        "あの",
        "ある",
        "あれ",
        "いる",
        "および",
        "から",
        "ここ",
        "こと",
        "この",
        "これ",
        "しかし",
        "した",
        "して",
        "する",
        "そこ",
        "その",
        "それ",
        "ただし",
        "ため",
        "です",
        "として",
        "など",
        "なる",
        "について",
        "における",
        "による",
        "また",
        "ました",
        "ます",
        "まで",
        "もの",
        "よう",
        "より",
        "られる",
        "れる",
        "あそこ",
    }
)

_STOPWORDS_EU = frozenset(
    {
        "am",
        "au",
        "auf",
        "aus",
        "aux",
        "avec",
        "bei",
        "ce",
        "ces",
        "cette",
        "dans",
        "das",
        "de",
        "dem",
        "den",
        "der",
        "des",
        "die",
        "du",
        "ein",
        "eine",
        "einen",
        "einer",
        "eines",
        "en",
        "est",
        "et",
        "für",
        "fuer",
        "im",
        "in",
        "können",
        "la",
        "le",
        "les",
        "mit",
        "ne",
        "oder",
        "ou",
        "par",
        "pas",
        "peut",
        "pour",
        "que",
        "quel",
        "quelles",
        "quels",
        "qui",
        "sans",
        "se",
        "sind",
        "sont",
        "sur",
        "un",
        "und",
        "une",
        "vom",
        "von",
        "warum",
        "was",
        "welche",
        "welcher",
        "welches",
        "wie",
        "zu",
        "zum",
        "zur",
        "über",
    }
)

_ALL_STOPWORDS = _STOPWORDS_EN | _STOPWORDS_KO | _STOPWORDS_JP | _STOPWORDS_EU


def _matches_domain(host: str, domain: str) -> bool:
    return host == domain or host.endswith(f".{domain}")


def _strip_www(host: str) -> str:
    return host[4:] if host.startswith("www.") else host


def _classify_source_class(host: str, region: RegionPack) -> SourceClass:
    """Classify a host into a universal SourceClass.

    Specific known platforms (wiki/docs, academic, code forges, news, forums, blogs)
    are checked before broad regional suffixes (such as `.kr` or `.org`) so that e.g.
    `yna.co.kr`, `brunch.co.kr`, `en.wikipedia.org`, `arxiv.org`, and `pubmed.ncbi.nlm.nih.gov`
    retain their precise class instead of being absorbed by generic suffix rules.
    """
    if not host:
        return SourceClass.GENERAL_WEB

    if (
        any(_matches_domain(host, d) for d in _DOCS_WIKI_DOMAINS)
        or host.startswith("docs.")
        or ".docs." in host
        or "readthedocs" in host
    ):
        return SourceClass.DOCS_OR_WIKI

    if any(_matches_domain(host, d) for d in _ACADEMIC_DOMAINS) or "pubmed" in host:
        return SourceClass.ACADEMIC

    if any(_matches_domain(host, d) for d in _CODE_FORGE_DOMAINS):
        return SourceClass.CODE_FORGE

    if (
        any(_matches_domain(host, d) for d in _NEWS_DOMAINS)
        or host.startswith("bbc.")
        or ".bbc." in host
    ):
        return SourceClass.NEWS_RSS

    if any(_matches_domain(host, d) for d in _COMMUNITY_DOMAINS):
        return SourceClass.COMMUNITY_OR_FORUM

    if any(_matches_domain(host, d) for d in _BLOG_DOMAINS):
        return SourceClass.PERSONAL_BLOG

    if host.endswith(_UNIVERSAL_OFFICIAL_SUFFIXES) or region.is_official_host(host):
        return SourceClass.OFFICIAL_OR_GOV

    return SourceClass.GENERAL_WEB


def _is_excluded_external_url(link_host: str, path_and_query_lower: str) -> bool:
    if any(_matches_domain(link_host, h) for h in _EXCLUDED_SOCIAL_HOSTS):
        return True
    if _matches_domain(link_host, "linkedin.com") and (
        "/share" in path_and_query_lower
        or "/login" in path_and_query_lower
        or "/signup" in path_and_query_lower
    ):
        return True
    if _matches_domain(link_host, "line.me") and (
        "/r/msg" in path_and_query_lower or "/share" in path_and_query_lower
    ):
        return True
    return any(frag in path_and_query_lower for frag in _EXCLUDED_PATH_FRAGMENTS)


def _is_form_or_apply_link(
    link_host: str, path_lower: str, anchor_text: str, is_external: bool
) -> bool:
    if any(_matches_domain(link_host, d) for d in _FORM_DOMAINS):
        return True
    if _matches_domain(link_host, "docs.google.com") and path_lower.startswith("/forms"):
        return True
    if is_external and anchor_text:
        if any(tok in anchor_text for tok in _CTA_KO_SUBSTRINGS):
            return True
        if _CTA_EN_RE.search(anchor_text):
            return True
    return False


def _is_repository_link(link_host: str, path: str) -> bool:
    segs = [s for s in path.split("/") if s]
    if link_host in {"github.com", "www.github.com"}:
        return len(segs) >= 2 and segs[0].lower() not in _GITHUB_NON_REPO_FIRST_SEGMENTS
    if link_host in {"gitlab.com", "www.gitlab.com"}:
        return len(segs) >= 2 and segs[0].lower() not in _FORGE_NON_REPO_FIRST_SEGMENTS
    if link_host in {"huggingface.co", "www.huggingface.co"}:
        if segs and segs[0].lower() in {"datasets", "spaces"}:
            return len(segs) >= 3
        return len(segs) >= 2 and segs[0].lower() not in _HF_NON_REPO_FIRST_SEGMENTS
    return False


def _is_paper_or_docs_link(link_host: str, path_lower: str) -> bool:
    if _matches_domain(link_host, "arxiv.org") or _matches_domain(link_host, "doi.org"):
        return True
    if _matches_domain(link_host, "docs.google.com") and path_lower.startswith("/forms"):
        return False
    if link_host.startswith("docs.") or ".docs." in link_host:
        return True
    return _matches_domain(link_host, "readthedocs.io") or _matches_domain(
        link_host, "readthedocs.org"
    )


def _is_commerce_or_pricing_link(path_lower: str, anchor_text: str) -> bool:
    decoded_path = unquote(path_lower)
    if any(tok in decoded_path for tok in _COMMERCE_PATH_TOKENS):
        return True
    if any(tok in decoded_path for tok in _COMMERCE_ANCHOR_KO_TOKENS):
        return True
    if anchor_text:
        if any(tok in anchor_text for tok in _COMMERCE_ANCHOR_KO_TOKENS):
            return True
        if _COMMERCE_ANCHOR_EN_RE.search(anchor_text):
            return True
    return False


def _extract_quantitative_snippets(text: str, *, limit: int = 12) -> list[str]:
    if not text:
        return []
    snippets: list[str] = []
    seen: set[str] = set()
    for match in _QUANT_RE.finditer(text):
        item = " ".join(match.group(0).split()).strip()
        if item and item not in seen:
            seen.add(item)
            snippets.append(item)
            if len(snippets) >= limit:
                break
    return snippets


def _html_soup(markup: str) -> BeautifulSoup:
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)
        return BeautifulSoup(markup, "lxml")


def extract_document_signals(
    url: str,
    html: str,
    text: str,
    *,
    region: RegionPack,
    structured_facts: dict[str, str | int | float | bool] | None = None,
) -> DocumentSignals:
    """Extract universal structural signals from a fetched document."""
    page_host = (urlsplit(url).hostname or "").lower().rstrip(".")
    page_host_norm = _strip_www(page_host)
    source_class = _classify_source_class(page_host, region)

    forms_and_apply: list[str] = []
    repositories: list[str] = []
    papers_and_docs: list[str] = []
    commerce_and_pricing: list[str] = []
    external_editorial: list[str] = []
    link_anchors: dict[str, str] = {}

    seen_forms: set[str] = set()
    seen_repos: set[str] = set()
    seen_papers: set[str] = set()
    seen_commerce: set[str] = set()
    seen_editorial: set[str] = set()

    if html:
        soup = _html_soup(html)
        for anchor in soup.find_all("a", href=True):
            raw_href = str(anchor.get("href") or "").strip()
            if not raw_href or raw_href.startswith("#"):
                continue
            low_href = raw_href.lower()
            if low_href.startswith(("javascript:", "mailto:", "tel:", "data:")):
                continue

            try:
                parts = urlsplit(scrub_url_credentials(urljoin(url, raw_href)))
                _ = parts.port  # Skip malformed authorities in the source HTML.
            except ValueError:
                continue
            if parts.scheme not in {"http", "https"} or not parts.hostname:
                continue

            canonical = urlunsplit((parts.scheme, parts.netloc, parts.path, parts.query, ""))
            link_host = parts.hostname.lower().rstrip(".")
            is_external = _strip_www(link_host) != page_host_norm
            path_lower = parts.path.lower()
            path_and_query_lower = (
                f"{path_lower}?{parts.query.lower()}" if parts.query else path_lower
            )
            anchor_text = " ".join(anchor.get_text(" ", strip=True).split())
            excluded_social = _is_excluded_external_url(link_host, path_and_query_lower)

            if not excluded_social and anchor_text:
                clean_anchor = anchor_text[:120]
                prev = link_anchors.get(canonical, "")
                if len(clean_anchor) > len(prev) and (
                    canonical in link_anchors or len(link_anchors) < 120
                ):
                    link_anchors[canonical] = clean_anchor

            if (
                not excluded_social
                and _is_form_or_apply_link(link_host, path_lower, anchor_text, is_external)
                and canonical not in seen_forms
            ):
                seen_forms.add(canonical)
                forms_and_apply.append(canonical)

            if _is_repository_link(link_host, parts.path) and canonical not in seen_repos:
                seen_repos.add(canonical)
                repositories.append(canonical)

            if _is_paper_or_docs_link(link_host, path_lower) and canonical not in seen_papers:
                seen_papers.add(canonical)
                papers_and_docs.append(canonical)

            if _is_commerce_or_pricing_link(path_lower, anchor_text) and (
                canonical not in seen_commerce
            ):
                seen_commerce.add(canonical)
                commerce_and_pricing.append(canonical)

            if is_external and not excluded_social and canonical not in seen_editorial:
                seen_editorial.add(canonical)
                external_editorial.append(canonical)

    outbound = OutboundLinkClasses(
        forms_and_apply=forms_and_apply,
        repositories=repositories,
        papers_and_docs=papers_and_docs,
        commerce_and_pricing=commerce_and_pricing,
        external_editorial=external_editorial,
    )

    quant_source = text
    if not quant_source and html:
        quant_source = _html_soup(html).get_text(" ", strip=True)
    quantitative_snippets = _extract_quantitative_snippets(quant_source, limit=12)

    hub_outbound_count = len(external_editorial)
    is_hub = hub_outbound_count >= 5
    if is_hub and source_class in {SourceClass.GENERAL_WEB, SourceClass.PERSONAL_BLOG}:
        source_class = SourceClass.AGGREGATOR_HUB

    return DocumentSignals(
        source_class=source_class,
        outbound_links=outbound,
        link_anchors=link_anchors,
        structured_facts=dict(structured_facts or {}),
        quantitative_snippets=quantitative_snippets,
        is_hub=is_hub,
        hub_outbound_count=hub_outbound_count,
    )


def _tokenize_segment(segment: str) -> list[str]:
    """Tokenize a single sentence/clause segment for EN, KR, and JP phrase extraction."""
    tokens: list[str] = []
    for chunk in segment.split():
        if not chunk:
            continue
        if _HIRAGANA_RE.search(chunk) or re.search(r"[\u30a0-\u30ff\u4e00-\u9fff]", chunk):
            sub_tokens = _JP_SCRIPT_TOKEN_RE.findall(chunk)
            if sub_tokens:
                tokens.extend(sub_tokens)
                continue
        tokens.extend(_GENERAL_TOKEN_RE.findall(chunk))
    return tokens


def _is_valid_token(token: str) -> bool:
    low = token.lower()
    return not (low.isascii() and len(low) < 2)


def _is_valid_phrase(tokens: list[str]) -> bool:
    lows = [t.lower() for t in tokens]
    if any(not _is_valid_token(t) for t in tokens):
        return False
    if lows[0] in _ALL_STOPWORDS or lows[-1] in _ALL_STOPWORDS:
        return False
    if len(lows) == 2 and any(t in _ALL_STOPWORDS for t in lows):
        return False
    if all(t.isdigit() for t in lows):
        return False
    # Reject degenerate repeated tokens like "foo foo"
    return len(set(lows)) > 1


def extract_emergent_phrases(
    docs: list[tuple[str, str]],
    seed_queries: list[str],
    *,
    top_k: int = 12,
) -> list[str]:
    """Extract high-salience 2-3 word multilingual phrases appearing across >= 2 distinct hosts."""
    if len(docs) < 2 or top_k <= 0:
        return []

    seed_norms = [" ".join(q.lower().split()) for q in seed_queries if q and q.strip()]

    phrase_hosts: dict[str, set[str]] = defaultdict(set)
    phrase_doc_counts: dict[str, dict[int, int]] = defaultdict(lambda: defaultdict(int))
    phrase_surface_counts: dict[str, Counter[str]] = defaultdict(Counter)
    doc_total_ngrams: list[int] = []
    distinct_hosts_all: set[str] = set()

    for doc_idx, (raw_host, clean_text) in enumerate(docs):
        host = _strip_www((raw_host or "").strip().lower().rstrip("."))
        if not host or not clean_text:
            doc_total_ngrams.append(0)
            continue
        distinct_hosts_all.add(host)

        doc_ngram_count = 0
        for segment in _SEGMENT_SPLIT_RE.split(clean_text):
            tokens = _tokenize_segment(segment)
            if len(tokens) < 2:
                continue
            n_toks = len(tokens)
            for n in (2, 3):
                if n_toks < n:
                    continue
                for i in range(n_toks - n + 1):
                    window = tokens[i : i + n]
                    if not _is_valid_phrase(window):
                        continue
                    surface = " ".join(window)
                    key = surface.lower()
                    if any(key in sq for sq in seed_norms):
                        continue
                    phrase_hosts[key].add(host)
                    phrase_doc_counts[key][doc_idx] += 1
                    phrase_surface_counts[key][surface] += 1
                    doc_ngram_count += 1

        doc_total_ngrams.append(doc_ngram_count)

    if len(distinct_hosts_all) < 2:
        return []

    num_docs = sum(1 for c in doc_total_ngrams if c > 0)
    if num_docs < 2:
        return []

    scored: list[tuple[int, float, int, str]] = []
    for key, hosts in phrase_hosts.items():
        host_count = len(hosts)
        if host_count < 2:
            continue
        doc_counts = phrase_doc_counts[key]
        df = len(doc_counts)
        idf = math.log((num_docs + 1.0) / (df + 0.5)) + 1.0
        salience = 0.0
        for doc_idx, cnt in doc_counts.items():
            denom = math.sqrt(max(1, doc_total_ngrams[doc_idx]))
            salience += ((1.0 + math.log(cnt)) / denom) * idf
        best_surface = phrase_surface_counts[key].most_common(1)[0][0]
        scored.append((host_count, salience, len(key.split()), best_surface))

    scored.sort(key=lambda item: (-item[0], -item[1], -item[2], item[3].lower()))
    return [item[3] for item in scored[:top_k]]


def content_terms(text: str) -> set[str]:
    """Surface terms for literal overlap, with CJK bigrams for unsegmented text."""
    terms = set()
    for word in re.findall(r"[^\W_]+", text.casefold()):
        if len(word) < 2 or word in _ALL_STOPWORDS:
            continue
        if word.isascii() and len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
            word = word[:-1]
        terms.add(word)
        for run in re.findall(r"[가-힣ぁ-ヿ一-鿿]{2,}", word):
            terms.update(run[i : i + 2] for i in range(len(run) - 1))
    return terms


_HANGUL_WORD_RE = re.compile(r"^[가-힣]+$")
_UNSEGMENTED_RE = re.compile(r"[぀-ヿ㐀-鿿]")
# Title separators, including full-width forms and a spaced hyphen ("Name - Site").
_TITLE_SPLIT_RE = re.compile(
    r"\s[-\u2013\u2014|]\s|[\n\r.!?;:()\[\]{}\"'`\u300c-\u3011<>|/\u00b7\u2022,\u3001\u3002"
    r"\uff01\uff08\uff09\uff0f\uff1a\uff1b\uff1c\uff1e\uff1f\uff3b\uff3d\uff5c\u3003]+"
)
_EDGE_PUNCT = "\"'`.,;:!?()[]{}<>«»“”‘’#*~_+=…"


def _title_units(segment: str) -> set[str]:
    """Surface units of one title segment.

    Spaced scripts yield word n-grams. A Hangul word may also drop a trailing
    particle of one to three syllables. Unsegmented Japanese or Chinese runs yield
    substrings that do not start or end with hiragana.
    """
    units: set[str] = set()
    words = [w.strip(_EDGE_PUNCT) for w in segment.split()]
    words = [w for w in words if w]
    for i, word in enumerate(words):
        if _UNSEGMENTED_RE.search(word) and not _HANGUL_WORD_RE.match(word):
            for start in range(len(word)):
                for end in range(start + 2, min(len(word), start + 16) + 1):
                    piece = word[start:end]
                    kana_edge = _HIRAGANA_RE.match(piece[0]) or _HIRAGANA_RE.match(piece[-1])
                    all_kana = len(piece) >= 3 and all(_HIRAGANA_RE.match(c) for c in piece)
                    if kana_edge and not all_kana:
                        continue
                    units.add(piece)
            continue
        for n in (1, 2, 3):
            if i + n > len(words):
                break
            head, last = words[i : i + n - 1], words[i + n - 1]
            if any(_UNSEGMENTED_RE.search(w) and not _HANGUL_WORD_RE.match(w) for w in head):
                break
            variants = [last]
            if _HANGUL_WORD_RE.match(last):
                variants += [last[:-k] for k in (1, 2, 3) if len(last) - k >= 2]
            for v in variants:
                lows = [w.casefold() for w in (*head, v)]
                if lows[0] in _ALL_STOPWORDS or lows[-1] in _ALL_STOPWORDS:
                    continue
                if all(w.isdigit() for w in lows):
                    continue
                if n == 1 and v.isascii() and len(v) < 4:
                    continue
                units.add(" ".join((*head, v)))
    return units


def extract_title_terms(
    docs: list[tuple[str, str, str]],
    queries: list[str],
    *,
    top_k: int = 8,
) -> list[tuple[str, int]]:
    """Name candidates that titles from at least two hosts share and the queries lack.

    A search phrased as a description cannot contain the name it is looking for.
    Pages that answer it often put that name in their titles. Agreement between
    hosts, not a word list, separates the name from one site's boilerplate. A
    name must also occur in the body of a supporting page, which rules out
    template titles such as a site or section label.
    `docs` holds (host, title, body) triples. Returns (surface, host_count)
    pairs, most corroborated first.
    """
    hosts_by_key: dict[str, set[str]] = defaultdict(set)
    surfaces: dict[str, Counter[str]] = defaultdict(Counter)
    in_body: set[str] = set()
    for raw_host, title, body in docs:
        host = _strip_www((raw_host or "").strip().lower().rstrip("."))
        if not host or not title:
            continue
        for segment in _TITLE_SPLIT_RE.split(title):
            for unit in _title_units(segment):
                key = unit.casefold()
                hosts_by_key[key].add(host)
                surfaces[key][unit] += 1
                if key in (body or "").casefold():
                    in_body.add(key)
    query_text = " ".join(q.casefold() for q in queries if q)
    query_words = set(re.findall(r"[^\W_]+", query_text))
    ranked = []
    for key, hosts in hosts_by_key.items():
        if len(hosts) < 2 or key not in in_body or key in query_text:
            continue
        words = re.findall(r"[^\W_]+", key)
        if words and all(w in query_words or w in _ALL_STOPWORDS for w in words):
            continue
        # The query may hold the same Hangul word with another one-syllable particle.
        if (
            _HANGUL_WORD_RE.match(words[-1] if words else "")
            and len(key) > 2
            and key[:-1] in query_text
        ):
            continue
        ranked.append((key, hosts))
    # Keep the longest unit for each host set: a particle-free name, not its fragments.
    closed = [
        (key, hosts)
        for key, hosts in ranked
        if not any(key != other and key in other and hosts <= h for other, h in ranked)
    ]
    closed.sort(key=lambda kh: (-len(kh[1]), -len(kh[0]), kh[0]))
    return [(surfaces[key].most_common(1)[0][0], len(hosts)) for key, hosts in closed[:top_k]]
