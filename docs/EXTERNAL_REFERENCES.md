# External References & Evidence Audit

All architectural decisions in `docs/ARCHITECTURE.md` (v0.3, `prism-search`) are grounded in direct source-code inspection of existing open-source repositories, MCP framework patterns, and live keyless HTTP endpoint probes conducted on **2026-12-03**.

---

## 1. Open-Source Projects Inspected (Direct Source Evidence)

### 1.1 `sweetcornna/free-search-mcp` (Rust 1.0, MIT, 193 stars)
- **Inspected artifacts:** Repository tree, `README.md`, `docs/HOW_IT_WORKS.md`.
- **Observed strengths we adopt:**
  - Compact MCP surface (`3 tools`, `tools/list ≤ 6,800 B`) — prevents tool-schema token bloat.
  - Quorum + `400 ms` early-stop grace window + reserve hedging for fast parallel fan-out.
  - Persisted SQLite circuit breaker (`health_state`) + OpenAlex 429 benching until UTC midnight.
  - 4-layer SSRF guard (scheme allowlist, DNS IP validation, redirect cap, payload caps).
  - Locale-aware source routing (`ko` → Naver/Korean web; `en` → global web).
- **Observed gaps (our differentiation):**
  - Strictly lexical ranking (Weighted RRF + `rapidfuzz::token_set_ratio` + CJK bigrams). **Zero neural embeddings and zero semantic repost dedup.**
  - **No stateful progressive frontier widening (`Ring 0 → Ring N`)** driven by emergent phrases, discovered hubs, or expiration saturation.
  - **No temporal/deadline eligibility parser** (`active` / `closing_soon` / `expired`) or structural action-link extractor (`forms.gle`, `naver.me`, etc.).
  - **No reverse-dictionary concept triangulation** (`ko ↔ en` Wikidata interwiki bridge) and **no free `find_similar`**.

### 1.2 `tobi/qmd` (TypeScript, MIT, 31,816 stars)
- **Inspected artifacts:** `README.md` (architecture diagram, CLI/MCP tool list).
- **Observed strengths we adopt:**
  - **Typed query expansion (`lex` / `vec` / `hyde`)** routed cleanly to lexical vs. vector backends, then fused via RRF and reranked.
- **Observed gaps (our differentiation):**
  - Local Markdown / document files only; **zero live web search, zero temporal filtering, zero online frontier widening.**
  - Requires `node-llama-cpp` + local GGUF LLM weights — whereas we delegate dynamic situational query generation to the **host AI agent via `SKILL.md` at $0 extra RAM/API cost**, and keep only a tiny multilingual ONNX encoder on CPU.

### 1.3 `Panniantong/Agent-Reach` (Python 1.6.1, MIT, locally installed)
- **Inspected artifacts:** `SKILL.md`, `docs/install.md`, `agent_reach/runtime/result.py`, `agent_reach/runtime/public_web.py`.
- **Observed strengths we adopt:**
  - Unified JSON result envelope (`{schema_version, ok, ..., meta, error}`) with crisp `error.code` + actionable `error.hint` taxonomy.
  - Conservative `_readable()` filter rejecting login walls, captcha shells, and title-only stubs (`public_web.py`).
  - Single-command multi-agent skill installer (`~/.agents/skills/` + symlinks to Claude Code, Cursor, Codex, Gemini CLI, Hermes).
- **Observed gaps (our differentiation):**
  - Assumes the user already knows exact platform + keyword/URL.
  - Relies on Chrome cookie reuse / dedicated browser sessions; **zero semantic discovery, zero progressive frontier widening, zero deadline validation.**
  - **Composable:** `prism-search` serves as Layer 1 (anonymous progressive discovery) and hands off discovered URLs/terms to `Agent-Reach` (Layer 2) or to whatever browser tool the host agent has (Layer 3).

### 1.4 `exa-labs/exa-mcp-server` (Commercial SaaS MCP)
- **Inspected artifacts:** `README.md` (tool definitions, hosted endpoint `https://mcp.exa.ai/mcp`).
- **Observed limitations we eliminate:**
  - Closed proprietary index behind rate-limited freemium / paid API keys; single-shot search without stateful progressive frontier widening or active-event eligibility verification.

### 1.5 `adam-hanna/semantic-search-mcp` (Python, MIT) & `QuantumGitHub/searxng-rank-mcp`
- **Takeaways:**
  - `FastEmbed` (ONNX Runtime) + SQLite FTS5 + RRF runs cleanly via `uv` with zero Docker and zero API keys.
  - `searxng-rank-mcp` requires Docker containers for SearXNG + Qdrant, creating heavy setup friction that we completely eliminate.

---

## 2. MCP Engineering Craft Adopted from REA (`6.10.1`) & Craft Anything (`0.6.1`)

Both `rea` (v6.10.1) and `craft-anything-cli` (v0.6.1) were installed on the development host during the audit.
Per both tools' own `SKILL.md` rules (*"Skip REA for ordinary source-repository architecture analysis"* / *"If you have the source code and the question is about the source, read the source instead"*), open-source repositories were audited directly from source while adopting their highest-leverage MCP disciplines:

1. **Summary-First + Retained Evidence Handles (`ev_<id>` / `fr_<id>`):** Keep full fetched bodies, expired items, and frontier logs in local SQLite for zero-network drill-down via `inspect_evidence`.
2. **Observe / Derive / Infer Epistemic Separation:** Tag verbatim excerpts & deadlines as `observed`, scores/statuses/Q-IDs as `derived`, and candidate terms/hubs as `inferred`.
3. **"Absence Is Not Proof" Coverage Ledger:** Explicitly report `providers_ok`, `providers_degraded`, `providers_failed`, `pages_rejected_wall`, `filtered_expired_count`, and `scoring_mode`.
4. **Format-Aware Content Validation:** Validate real readable body text, date spans, and action links rather than trusting HTTP 200 status alone.

---

## 3. Live Zero-API-Key Endpoint Probe Log (2026-12-03)

Direct unauthenticated HTTP `GET` probes run from macOS with zero API keys and zero cookies:

### 3.1 Knowledge, Community, Code & Academic Hubs

| Endpoint | HTTP Status | Payload | Latency | Decision |
|---|---|---|---|---|
| `en.wikipedia.org/w/api.php` (`list=search`) | `200` | 1,445 B | 906 ms | **Primary (`concept`)** |
| `ko.wikipedia.org/w/api.php` (`list=search`) | `200` | 71 B | 677 ms | **Primary (`concept` + interwiki)** |
| `www.wikidata.org/w/api.php` (`wbsearchentities`) | `200` | 432 B | 708 ms | **Primary (`concept`)** |
| `api.openalex.org/works` | `200` | 38,517 B | 884 ms | **Primary (`research`)** + 429 benching |
| `hn.algolia.com/api/v1/search` | `200` | 9,778 B | 447 ms | **Primary (`research`/`concept`/`find_similar`)** |
| `api.stackexchange.com/2.3/search/advanced` | `200` | 1,400 B | 317 ms | **Primary (`concept`/`research`)** |
| `api.github.com/search/repositories` | `200` | 10,974 B | 392 ms | **Primary (`research`)** + strict 10/min bucket |

### 3.2 Korean & Global Live Open-Web Endpoints

| Endpoint | HTTP Status | Payload | Latency | Decision |
|---|---|---|---|---|
| `search.naver.com` (`where=web`, KR query) | `200` | 1,156 KB | 459 ms | **Primary (`ko` live web)** |
| `search.naver.com` (`where=view`, KR query) | `200` | 1,155 KB | 724 ms | **Primary (`ko` community/events)** + ONNX repost dedup |
| `news.google.com/rss/search` (`hl=ko&gl=KR`) | `200` | 34 KB | 837 ms | **Primary (`ko` fresh/dated RSS)** |
| `news.google.com/rss/search` (`hl=en-US&gl=US`) | `200` | 11.8 KB | 677 ms | **Primary (`en` fresh/dated RSS)** |
| `www.bing.com/search` (`setlang=ko`) | `200` | 119 KB | 185 ms | **Primary (fast global & KR SERP)** |
| `lite.duckduckgo.com` / `html.duckduckgo.com` | `202` (challenge) | 15 KB | 401–481 ms | **Reserve only** (instant circuit-break on 202) |
| `search.daum.net` | `200` (296 B JS stub) | 296 B | 102 ms | **Excluded** (requires JS redirect) |
| `www.mojeek.com/search` | `403 Forbidden` | — | — | **Excluded** |
| `www.reddit.com/search.json` | `403 Blocked` | — | — | **Excluded** (delegate to `Agent-Reach`) |

### 3.3 Follow-Up Regional & EU/Global Search Probe Log (2026-12-04)

Direct unauthenticated HTTP `GET` probes run from macOS (same client IP) to evaluate Japanese and EU/global general web search candidates:

| Candidate | Observed Result | Decision |
|---|---|---|
| `search.yahoo.co.jp/search` (`yahoo_jp_web`) | `200`, clean HTML result cards | **Primary (`jp` Region Pack, ahead of `bing_web`)** — process-wide `1.5 s` request spacing (`MIN_INTERVAL_S`), `3.0 s` queue cap, `1800 s` bench on HTTP 429 without `Retry-After` |
| Brave Search HTML | `200`, 20 results | **Deferred** — links use `/go/v1/...` tracking redirects requiring a follow-up request per hit; automated collection ToS unverified |
| Mojeek | `200` Captcha page | **Excluded** |
| Qwant | `"Service unavailable"` (regional IP block suspected) | **Excluded** |
| Startpage | Empty response (no title) | **Excluded** |
| Ecosia, Yep | `403` | **Excluded** |
| DuckDuckGo (`html`/`lite`) | `202` challenge | **Reserve only** (`ddg_reserve`) |
| Yandex | Captcha redirect | **Excluded** |
| Marginalia public API | Public key `public` returns `429` (QPM exceeded); small-web index | **Excluded** |
| Seznam | `200` with results | **Excluded** — Czech-only index unsuitable for default EU languages (`en`/`de`/`fr`) |
| Swisscows | `200` with minimal HTML (JS-rendered) | **Excluded** |

| `www.bing.com/news/search?format=rss` (`bing_news_rss`) | `200`, direct publisher `url=` query param in `apiclick.aspx`, working across `ko-KR`/`en-US`/`fr-FR`/`ja-JP` | **Added (14th built-in keyless provider)** — provides direct readable publisher HTML without Google News `c-wiz` JS walls |
| `news.search.yahoo.com/rss` | `500` | **Excluded** |

**Conclusion:** `bing_news_rss` gives every Region Pack direct-publisher live news without JS walls alongside `naver_web`/`naver_view` (`kr`), `yahoo_jp_web` (`jp`), `bing_web`, `wikipedia` (both `concept` and `research`), and scholarly/developer hubs.
