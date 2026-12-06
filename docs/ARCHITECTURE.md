# Architecture Specification — Prism Search (`prism-search`)

- **Version:** 0.3.0-final
- **Date:** 2026-12-03
- **License:** MIT (100% Free Local Package — 0 central servers, 0 hosting cost, 0 paid APIs, 0 Docker)
- **Distribution:** `uvx prism-search` / `uv tool install prism-search` (MCP Server + Standalone CLI + Multi-Agent `SKILL.md`)

---

## 1. Mission & Positioning

**Prism Search** splits one vague, cross-lingual, or time-sensitive intent into regional, temporal, and conceptual wavelengths across keyless open-web sources — then refocuses locally via multilingual ONNX reranking and a zero-repeat progressive frontier.

It is strictly a **Layer 1 Read-Only Discovery & Verification Engine**:
- **Layer 1 (`prism-search`):** Anonymous, keyless, local-ONNX progressive discovery, vocabulary triangulation, regional freshness/repost filtering, and free `find_similar`.
- **Layer 2 (Peer handoff — e.g. `Agent-Reach`):** Platform-specific logged-in readers (YouTube transcripts, Reddit comment trees, Bilibili, Xiaohongshu, GitHub PR discussions).
- **Layer 3 (Agent's own browser tool):** Prism reports JavaScript-only pages (`JS_REQUIRED`) and login walls with their URLs. The host agent decides whether the missing page matters and which available browser tool opens it.

---

## 2. Four Orthogonal Axes (Zero Over-Fitting to Any Single Use Case)

Every real-world search — whether live events, software troubleshooting, policy changes, price comparisons, academic proofs, or nameless concepts — is expressed along **4 domain-agnostic orthogonal axes**:

| Axis | Values | Effect on Routing, Filtering & Ranking |
|---|---|---|
| **`temporality`** | `evergreen` · `versioned` · `live_window` | Controls TTL (`7d` / `24h` / `30m`), date-range/expiry classification, recency boost, and version-token preservation |
| **`authority`** | `primary_official` · `community_voice` · `balanced` | Adjusts provider weights and source-class bonus (`.gov`/`.go.kr`/docs/papers vs. forums/HN/StackExchange/blogs) |
| **`discovery_mode`** | `known_vocab` · `fuzzy_vocab` · `seed_neighborhood` | Enables knowledge-graph reverse-dictionary (`Wikipedia`/`Wikidata`/`OpenAlex`) or 3-signal `find_similar` |
| **`region` & `langs`** | ISO region pack (`kr`, `us`, `jp`, `eu`, `global`, ...) + `langs[]` | Loads declarative `regions/<cc>.yaml` (search pools, date order `YMD`/`MDY`/`DMY`, URL normalizers, timezone) |

*(An `auto` inference layer deduces sensible defaults when a standalone CLI or non-skill MCP client omits axes.)*

---

## 3. Declarative Region Packs (`regions/*.yaml`)

Region Packs in `src/prism_search/regions/<cc>.yaml` declare provider priorities, languages, date order, timezone and URL rewrites. Python supplies locale aliases and script-based defaults for automatic region selection.

```yaml
code: kr
name: South Korea
timezone: Asia/Seoul
default_langs: [ko, en]
date_order: YMD                  # prevents 03/04/2026 ambiguity (KR/JP=YMD, US=MDY, EU=DMY)
official_domain_suffixes: [".go.kr", ".or.kr", ".ac.kr", ".re.kr"]
providers:
  live_window: [naver_web, naver_view, gnews_rss, bing_web]
  concept: [wikipedia, wikidata, bing_web, naver_web, stackexchange, hn_algolia]
  research: [bing_web, github_search, hn_algolia, openalex, arxiv, naver_web]
url_rewrites:
  - match: "^https?://blog\\.naver\\.com/([^/?#]+)/([0-9]+)"
    replace: "https://m.blog.naver.com/\\1/\\2"
    reason: "Desktop Naver Blog renders inside PostView.naver iframe; mobile URL serves readable HTML"
  - match: "^https?://m\\.blog\\.naver\\.com/PostView\\.(?:naver|nhn)"
    keep: true
gnews_params: { hl: ko, gl: KR, ceid: "KR:ko" }
bing_params: { setlang: ko, cc: KR }
```

**Initial Built-In Region Packs (Phase 1):**
- `kr.yaml` — South Korea (`YMD`, `Asia/Seoul`, Naver Web/View + GNews KR + Bing KR, `blog.naver.com` mobile rewrite, `.go.kr`/`.or.kr` official authority)
- `us.yaml` — United States (`MDY`, `America/New_York`, Bing US + GNews US + HN + StackExchange + GitHub + OpenAlex, `.gov`/`.edu`)
- `jp.yaml` — Japan (`YMD`, `Asia/Tokyo`, Yahoo! JAPAN Web + Bing JP + GNews JP + Wikipedia JA + Wikidata, `.go.jp`/`.ac.jp`, Japanese era/date parsing)
- `eu.yaml` — Europe (`DMY`, `Europe/Berlin`, Bing EU + GNews DE/FR/EN + Wikipedia + OpenAlex, `.europa.eu`/`.gov.uk`)
- `global.yaml` — Fallback international pack (`YMD`/`ISO`, `UTC`, English + cross-lingual bridges)

---

## 4. Adaptive Progressive Frontier Loop (`Ring 0 → Ring N`)

```mermaid
flowchart TD
    REQ["User Goal + Orthogonal Axes<br/>(temporality, authority, discovery_mode, region)"] --> CTX

    subgraph CTX["Stage 0: Live Context & Region Pack Anchor (Zero Hardcoding)"]
        C1["System Clock in Region Timezone<br/>date, dow, quarter, month, tz"]
        C2["Declarative Region Pack Loader<br/>pools, date_order, url_rewrites, official_suffixes"]
    end

    CTX --> R0

    subgraph LOOP["Stateful Progressive Frontier (SQLite fr_id)"]
        R0["Ring 0: Seed Retrieval (Quorum + 400ms Grace)"]
        R0 --> PROC["Deterministic Verification & Scoring Pipeline<br/>1. 4-Step SSRF Guard + Region URL Rewrite + Safe Fetch (≤2MiB)<br/>2. Wall / Captcha / SPA (JS_REQUIRED) Filter + trafilatura<br/>3. Region-Aware Temporal Parser (active/closing_soon/expired/unknown)<br/>4. Universal Signal Extractor (source_class, outbound_link_classes, numbers/versions, hubs)<br/>5. Multilingual ONNX Passage Scorer + Semantic Repost Collapse (cos > 0.90)"]
        PROC --> GATE{"Saturation Gate<br/>valid_count >= target_yield?<br/>diversity ok?"}
        GATE -- "YES" --> OUT["Summary-First Output + fr_id / ev_id<br/>• observed passages + universal signals<br/>• emergent terms & hubs (inferred)<br/>• coverage & saturation_diagnosis"]
        GATE -- "NO" --> EMERG["Data-Driven Emergent Signal Harvest<br/>• Co-occurring live phrases across >=2 hosts<br/>• Discovered aggregator hubs (>=5 outbound links)<br/>• Wikidata Q-IDs & ko↔en/ja↔en interwiki aliases<br/>• Bottleneck diagnosis: EXPIRED_HEAVY / VOCAB_MISMATCH / DUPLICATE_SPAM / LOW_YIELD"]
        EMERG --> RN["Ring N+1: Progressive Widening (Auto or expand_frontier)<br/>• Blocked if query cosine > 0.88 vs prior queries<br/>• Seen URLs never re-fetched<br/>• Hard budget: max_rings & wall-clock cap"]
        RN --> PROC
    end
```

---

## 5. Universal Structural Signal Extractor (Domain-Agnostic)

Every fetched document yields normalized, domain-neutral signals:
- **`source_class` (`derived`):** `official_or_gov` | `docs_or_wiki` | `academic` | `code_forge` | `news_rss` | `community_or_forum` | `personal_blog` | `aggregator_hub`
- **`temporal_facts` (`observed` + `derived`):**
  - `published_at`, `date_ranges[]` (parsed across EN, KR, JP, DE, and FR formats respecting Region Pack `date_order` `YMD`/`MDY`/`DMY`), `deadline_spans[]`, `closure_markers[]` (with venue-hours & operational-caveat exclusions so regular closed-weekday/admission-cutoff notices do not mark active events as expired)
  - `temporal_status`: `active` | `closing_soon` | `upcoming` | `expired` | `unknown` (actively filters only when `temporality == "live_window"` or `must_be_active == true`)
- **`outbound_link_classes` (`observed`):**
  - `forms_and_apply[]` (Google/Naver/Typeform/Tally/apply anchors)
  - `repositories[]` (GitHub/GitLab/HuggingFace)
  - `papers_and_docs[]` (arXiv/DOI/official docs)
  - `commerce_and_pricing[]` (pricing/checkout/store anchors)
  - `external_editorial[]` (curated non-nav outbound links — feeds `is_hub` and `find_similar`)
- **`quantitative_snippets` (`observed`):** Detected version strings (`v2.4`, `macOS 15`, `Python 3.12`), currency/price mentions (`₩`, `$`, `¥`, `€`), and percentages preserved verbatim.
- **`structured_facts` (`observed`):** `schema.org` JSON-LD facts (`schema_type`, `price`, `currency`, `availability`, `rating`, `review_count`, `location`, `author`, `updated_at`, `software_version`) extracted from script blocks across all verticals.
- **`link_anchors` (`observed`):** Post-chrome anchor labels keyed by outbound URL (extracted only after UI/nav/footer/modal chrome stripping), feeding goal-gated 2-hop hub expansion. Tool responses omit it and keep at most three `outbound_links` per class; the retained evidence keeps both in full for `inspect_evidence`.
- **`is_hub` (`derived`):** True when page links to `≥ 5` distinct external editorial/resource URLs.
- **`text_truncated` (`derived`):** Present and `true` when Prism kept only the start of a long document: HTML text past 128 Ki characters (cut at a line break), or a PDF stopped early by its page, byte, time or character limit. Dates, closure notices and facts after the cut were not read. Omitted for complete documents.
- **`emergent_phrases` (`inferred`):** Cross-domain high-salience phrases discovered live inside fetched pages (appearing in `≥ 2` distinct hosts and absent from seed queries).
- **`discovered_terms` (`inferred`):** Wikidata/Wikipedia entities plus names harvested from the titles of pages that passed relevance scoring. A title name must appear in titles from `≥ 2` distinct hosts and in the body of at least one supporting page, and must be absent from the query. Korean candidates may drop a trailing 1–3 syllable particle, Japanese/Chinese runs use substrings without hiragana at either edge, and the longest unit per host set wins. Title names carry `provider_hits: ["page_titles"]`. Fresh candidates are deduplicated before the 64-item scoring cap, and all candidates are ranked against the original `goal`/`hyde` (rather than Ring `N+1` expansion queries): neural mode uses `max(name_margin, full_profile_margin)` for knowledge-graph entries (preserving definitions) while keeping the `≥ 0.008` bare-name margin gate for `page_titles` entries; lexical mode combines goal overlap, lexical cosine, body corroboration, and confidence; and `fuzzy_vocab` mode down-ranks bare goal-echo labels.

Source classification and extraction use fixed protocol markers, host classes, link patterns and localized date/closure phrases. These rules help identify what a page contains. Query expansion draws on the current goal and collected evidence instead of a preset topic or seasonal query list. When a page needs JavaScript or authentication, Prism returns its fetch status and URL for a browser the caller can access.

---

## 6. Local Multilingual ONNX Strategy & Zero-Timeout First Run

- **Model:** `intfloat/multilingual-e5-small` (via `fastembed`, quantized ONNX, 384-dim, ~120 MB, CPU-only, `"query: "` / `"passage: "` prefix enforced centrally).
- **Zero-Timeout First-Run Guarantee:**
  1. `initialize` and `tools/list` never load ML weights (`< 200 ms` cold start).
  2. `prism-search setup` pre-downloads the ONNX model and links `SKILL.md` for all detected AI clients.
  3. If a user calls an MCP search tool *before* running `setup` (model not yet cached locally), the call **immediately executes in `lexical_fallback` (`< 2 s`)** and spawns a non-blocking background warmup thread (configurable via `PRISM_AUTO_DOWNLOAD_MODEL=true|false`) — **never timing out the first MCP call!**
  4. All ONNX inference runs off the asyncio event loop via bounded worker threads (`asyncio.to_thread` + serialization lock) with an LRU-bounded per-instance vector cache (`2048` entries) so concurrent HTTP requests never starve and INT8 batch siblings cannot cause score drift across rings.
- **Lexical Fallback (`lexical_fallback`):** Always available offline with zero model weights: SQLite FTS5 BM25 + CJK character bigrams + normalized TF-IDF cosine similarity (still supports repost dedup and query dedup!).
- **Dual Cosine Guards:**
  - **Repost Collapse:** Fetched documents collapse into 1 canonical cluster (preferring higher `source_class` authority over copy-paste blogs). In `lexical_fallback`, pairs with `cosine > 0.90` collapse directly; in neural ONNX mode, `cosine > 0.955` collapses paraphrases directly while `(0.90, 0.955]` requires lexical feature cosine `> 0.55` corroboration so distinct same-topic events are not over-collapsed by E5 anisotropy.
- **`query` Dedup (`is_duplicate_query`):** Proposed Ring `N+1` queries are skipped on exact normalized match or high semantic similarity against prior **non-zero-hit** queries (`cosine > 0.88` in `lexical_fallback`; in neural E5 mode, direct collapse only at `cosine > 0.965` while `(0.88, 0.965]` requires both lexical cosine `> 0.65` and length ratio `>= 0.60` so concise query rewrites of verbose goals are never falsely blocked). Zero-hit verbose queries never block shortened retries.

---

## 7. Keyless Providers + Zero-Cost Official Opt-In Enhancers

### Core Keyless Providers (17 Built-In, 0 Keys)
- **Phase 1 (Core 6):** `naver_web` & `naver_view` (supporting both Naver 2026 `fds-web-doc-root` / `sds-comps` / `flick_bx` DOM scoped to `#main_pack` and classic layouts, with GNB chrome exclusion), `gnews_rss` (`hl`/`gl`/`ceid` per Region Pack), `bing_web` (per-query incoherence guard with `benchable=False` so decoy hits do not starve subsequent queries), `wikipedia` (any lang + cross-lingual `langlinks`, unsegmented CJK/Korean particle-aware `encyclopedia_query`, plus `research` fallback), `wikidata` (`Q-ID` + multilingual aliases).
- **Phase 2+ (Additional 11):** `bing_news_rss` (direct publisher URL unwrapping from `apiclick.aspx` across KR/JP/DE/FR/US/GB markets with 0 JS walls), `hn_algolia`, `stackexchange` (HTTP 400 JSON `throttle_violation` parsed as `RATE_LIMITED`), `github_search`, `package_registry` (keyless PyPI, npm, crates.io, and RubyGems release/changelog/repo discovery plus live GitHub API enrichment in `verify_urls`), `openalex` (with UTC-midnight 429 benching), `arxiv` (`3.0 s` slot pacing), `ddg_reserve` (strict HTTP 202 circuit-breaker), `yahoo_jp_web` (`jp` Region Pack primary with `1.5 s` request spacing), `crossref` (DOI metadata via the public REST API), and `pubmed` (NCBI E-utilities search + summary).

### Strictly Optional Zero-Cost Official Enhancers (Never Required, Never Paid SaaS)
- `NAVER_CLIENT_ID` + `NAVER_CLIENT_SECRET`: Naver Open API (25,000 free calls/day official JSON — bypasses HTML scraping fragility automatically when set!).
- `GH_TOKEN`: Raises GitHub unauthenticated 10 req/min limit to 30 req/min when already configured locally.
- `PRISM_SEARXNG_URL`: Adds a user's own local/self-hosted SearXNG instance to the pool.

---

## 8. Five-Tool MCP Surface (`tools/list < 6 KB`), Tool Profiles & Dual CLI

1. **`search_frontier`** — Start a region- & time-aware progressive search (`goal`, `temporality?`, `authority?`, `discovery_mode?`, `region?`, `langs?`, `queries?`, `hyde?`, `must_be_active?`, `freshness_days?`, `target_yield?`, `auto_rings?`, `exclude_domains?, `include_domains?`, `time_budget_s?` 2–30 s).
2. **`expand_frontier`** — Progressively widen `frontier_id` (`next_queries?`, `strategy`: `widen_adjacent | mine_hubs | bridge_language | deepen_terms`, `extra_sources?`, `relax_constraints?, `time_budget_s?`).
3. **`find_similar`** — Free 3-signal URL/passage neighborhood explorer (`target`, `focus?`, `region?`, `exclude_same_domain?`, `max_results?`).
4. **`verify_urls`** — Parallel bulk URL verifier (`urls` 1–50, `goal?`, `region?`, `temporality?`, `must_be_active?`, `freshness_days?`, `expand_hubs?`, `max_hub_children?`, `enrich_facts?`, `include_domains?`, `exclude_domains?`, `time_budget_s?` 2–45 s): reads HTML and public PDFs (`pypdf`), stores clean structured Markdown (`content_markdown`), supports goal-gated 2-hop hub sweep, zero-key GitHub/PyPI/npm/crates.io/RubyGems enrichment, expired/duplicate filtering, and optional local headless browser fallback (`--render auto`).
5. **`inspect_evidence`** — Zero-network SQLite evidence/frontier inspector (`handle_id`, `view`: `summary | terms | hubs | passages | document | markdown | expired | coverage`, `url?`, `query?`, `offset?`, `limit?`).

**MCP Tool Profiles (`prism-search serve --mode full|search|verify`):**
- `full` (default, 5 tools), `search` (4 search tools), and `verify` (2 tools: `verify_urls` + `inspect_evidence` for coding/research agents that already have native search + browser tools).

The verify-only MCP profile defaults to a five-second budget with hub expansion disabled. Callers can override both parameters. Agents with native web search can pass the few relevant URLs when their source snippets leave a gap.

**Standalone CLIs (`prism-search` & `prism-verify`):**
- `prism-search "your fuzzy or live goal" [--region kr|us|jp|eu|global] [--live] [--fast | --budget S] [--format auto|text|json] [--ephemeral]` — `auto` prints text in a terminal and JSON when piped.
- `prism-verify [url ...] [--url U] [--stdin] [--goal "..."] [--live] [--render off|auto|always] [--format auto|table|markdown|text|json] [--ephemeral]` (alias for `prism-search verify`) — verifies candidate HTML/PDF URLs or piped search results in parallel and renders a Verified Fact Table or structured Markdown.
- `prism-search similar <url-or-text>`
- `prism-search serve [--mode full|search|verify]` — Run MCP stdio server
- `prism-search setup [--force]` — Pre-warm ONNX model + install `SKILL.md` across Claude Code, Cursor, Codex, Antigravity, Gemini CLI, Windsurf, Hermes
- `prism-search doctor` — Verify providers, cache size, model status, and Region Packs
- `prism-search clear-cache` — Wipe local SQLite cache

**Python SDK (`prism_search.search`, `prism_search.verify`, `prism_search.extract`, `prism_search.PrismClient`):** synchronous one-call helpers plus an async client (`asearch`, `aexpand`, `asimilar`, `averify`, `ainspect`, `aextract`) that shares one SQLite store and scorer across calls.

---

## 9. Storage, Cache TTL, Privacy & Security

- **SQLite WAL Store:** `~/.cache/prism-search/store.sqlite` (or `:memory:` when `--ephemeral` / `PRISM_EPHEMERAL=1`).
- **Differential TTL:** `live_window` = `1800 s` (30 min), `versioned` = `86400 s` (24 h), `evergreen` = `604800 s` (7 days).
- **LRU Storage Cap:** Auto-prunes oldest documents/bundles when DB exceeds `256 MiB` (configurable via `PRISM_MAX_CACHE_MB`).
- **4-Step SSRF Guard:** Scheme allowlist (`http`/`https`), DNS resolution IP validation (blocks loopback, RFC1918, link-local/metadata `169.254.169.254`, CGNAT, IPv6 ULA, and validates NAT64/DNS64 `64:ff9b::/96` embedded IPv4 addresses against the IPv4 blocklist) on initial URL AND every redirect (`≤ 5`), streaming byte cap `≤ 2 MiB`, bounded public PDF extraction (`pypdf`), and binary MIME (`binary/`, `application/octet-stream`, etc.) / archive extension abort.
- **Content Wall & Optional Local Browser Rendering:** Rejects login/captcha walls (`LOGIN_WALL`) and empty JS client shells (`<div id="root"></div>` → `JS_REQUIRED`). With `--render auto` (CLI, SDK, or `PRISM_RENDER` for MCP server operators; not an MCP argument), `JS_REQUIRED` URLs fall back locally to system Chrome/Chromium/Edge/Brave or optional `prism-search[browser]` (Playwright). All browser traffic goes through a loopback egress proxy (`egress.py`) that runs the SSRF check on every request and pins the connection to the checked address; a render that touches a private address is refused. Anti-bot CAPTCHAs are never bypassed.

---

## 10. Phased Implementation Plan

| Phase | Scope | Verification Gate |
|---|---|---|
| **Phase 0 (Done)** | External repo audit, live keyless global/KR probes, v0.3 Architecture & Region Pack design | Docs locked in this repository |
| **Phase 1 (Done)** | `pyproject.toml`, MIT `LICENSE`, 5 Region Packs (`kr`/`us`/`jp`/`eu`/`global`), `contracts`, `regions`, `security`, `temporal`, `signals`, `store`, `embedder`, `fetcher`, Provider Router + initial 6 verified providers (`naver_web`, `naver_view`, `gnews_rss`, `bing_web`, `wikipedia`, `wikidata`), full offline fixture test suite | `uv run pytest` 100% pass; SSRF, `blog.naver.com` rewrite, YMD/MDY/DMY date parsing, repost dedup, ephemeral mode, and provider parsers verified offline |
| **Phase 2 (Done)** | Remaining 7 keyless providers (`hn_algolia`, `stackexchange`, `github_search`, `openalex`, `arxiv`, `ddg_reserve`, `yahoo_jp_web`), `frontier.py`, `similar.py`, 4-tool MCP `server.py`, `cli.py` (`serve`/`search`/`similar`/`setup`/`doctor`/`clear-cache`) | Live smoke tests on KR live events, EN/KR nameless concepts, and `find_similar`; `tools/list < 6 KB`; `< 200 ms` cold start |
| **Phase 3 (Done)** | Bundled `skill/SKILL.md` + 7-client installer, 40-case multilingual benchmark (`benchmarks/eval_suite.jsonl` + `run_eval.py`) in lexical & neural modes | Measured Active-Yield@8, Expired-Leak %, Repost-Collapse %, Term Recall@5 vs. single-shot baseline and raw Ring 0 ablation |
| **Phase 4 (Done)** | GitHub CI, EN/KR/JA/ZH READMEs with Before/After demos & SVG logo, PyPI/MCP Registry (`server.json`) prep, wheel/`uvx` smoke & hygiene audit | Fresh `uvx` smoke test, zero personal artifacts, public GitHub release ready |
