# Changelog

All notable changes are listed here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses [Semantic Versioning](https://semver.org/). Versions before 1.0 can change the tool and CLI contracts between minor releases.

## [Unreleased]

## [0.3.1] — 2026-12-06

### Fixed

- A page whose main content held a `<blockquote>` failed with `UPSTREAM_BROKEN` ("Could not parse the fetched document") whenever the structural Markdown converter ran, for example on pages with code blocks. The converter called itself on the same element without end. It now converts the quote's children, and the page keeps its text and Markdown. On the verify cost benchmark this affected 8 of 30 GitHub repository pages and the ruff PyPI page.

### Changed

- A page whose extracted text is longer than 128 Ki characters is no longer rejected with `UPSTREAM_BROKEN` ("Document exceeds extracted text analysis budget"). Prism keeps the start of the text, cut at a line break, and sets `signals.text_truncated: true` on the result. PDFs that stop early at a page, byte, time or character limit get the same flag. The table and Markdown CLI views mark these results as "start of page only". Dates, closure notices and facts after the cut are not read. Long PyPI project pages (pandas, numpy, SQLAlchemy, black, scipy and matplotlib on the verify cost benchmark) are now read instead of rejected.

## [0.3.0] — 2026-12-06

### Fixed

- A date range without a year no longer takes its year from an old publication date when the page title or URL names a newer year (up to next year). A "2026 NYC Holiday Season Guide" published in 2024 listed "November 12 through December 24"; Prism read it as 2024 and dropped the page as expired. It now reads 2026.
- `verify_urls` now reports the latest version of PyPI projects whose JSON API response is larger than the 2 MiB fetch cap (SQLAlchemy, ruff, boto3, matplotlib and scipy among them). Prism reads the `info` object at the start of the response and takes the upload date from the much smaller release endpoint. Before this change it returned no registry facts for these packages.

### Changed

- Tool responses keep at most three outbound links per class and no per-link anchor map. The retained evidence (`inspect_evidence`) still holds every link. On the verify cost benchmark's API-backed tasks the `verify_urls` response fell from 218,498 to 58,756 tokens with the same fact recall ([benchmarks/VERIFY_COST.md](benchmarks/VERIFY_COST.md)).

## [0.2.0] — 2026-12-06

First public release.

### Added

- `verify_urls` MCP tool, `prism-search verify` and `prism-verify` CLI commands, and the `verify()` / `PrismClient.averify()` SDK. Verify up to 50 input URLs (HTML and public PDFs via `pypdf`), follow relevant hub links, extract schema.org facts, add public GitHub and registry metadata, and retain the evidence for later inspection.
- Clean structured Markdown extraction (`content_markdown` stored in SQLite, `prism-verify --format markdown`, and `inspect_evidence --view markdown`) preserving GFM tables, fenced code blocks, headings, and resolved links.
- Optional local headless browser fallback (`--render auto|always`, `PRISM_RENDER`, and the SDK `render=` argument) using system Chrome/Chromium/Edge/Brave or the optional `prism-search[browser]` Playwright extra. Every browser request, including redirect hops, subresources and script requests, goes through a loopback egress proxy that applies the same SSRF check and connects to the checked address. A render that reaches a private or non-public address is refused (`SSRF_BLOCKED`). The browser runs with a temporary profile. `render` is not an MCP argument: a host model or page text cannot switch the browser on; MCP server operators can set `PRISM_RENDER`.
- MCP tool profiles via `--mode full|search|verify` on `prism-search serve` (`prism-verify serve` defaults to `verify`, exposing only `verify_urls` and `inspect_evidence` for agents that already have web search).
- `package_registry` source (17 built-in keyless sources total): for `versioned` goals, queries PyPI, npm, crates.io and RubyGems (0 keys) to read official registry pages, changelogs and release lists.
- `source_facts` and `version_trace` on verified results and versioned searches (`source says: …`, `page shows: …`).
- Python SDK: `prism_search.search()`, `prism_search.verify()`, `prism_search.extract()` and `prism_search.PrismClient` with async methods (`asearch`, `aexpand`, `asimilar`, `averify`, `ainspect`, `aextract`).
- Time budget for searches: `time_budget_s` (`2–30 s`) on `search_frontier` and `expand_frontier` (`2–45 s` on `verify_urls`), and `--budget S` / `--fast` (`5 s`) in the CLI.
- `include_domains` (`--include-domain`) to keep only selected sites.
- Keyless research sources `crossref` and `pubmed` alongside `package_registry`.
- Offline decoding of Google News RSS article links to publisher URLs, `schema.org` event date range extraction, and Naver request spacing with mobile-page fallback.
- CLI `--format auto` (default: text or Markdown table in a terminal, JSON when piped), readable `inspect` text views, `--help` text + examples, and hints for `fr_`/`ev_` handles and JS/login walls.
- `CHANGELOG.md` and 100-case / 20-vertical cross-domain verification benchmark (`benchmarks/verify_eval.py`, `benchmarks/verify_suite_100.jsonl`).

### Security

- HTML wall and SPA-shell classifiers, temporal date/closure scans, and title/suffix regexes now run in linear time. Before this change, a 40 KB page of repeated `<div id="root" ` tags kept a five-second `verify_urls` call busy for about 42 seconds, and a 20 KB Korean whitespace flood could stall temporal parsing. A 1–2 MiB flood of any tested pattern now finishes in well under 0.2 s.
- Text hidden from human readers by inline style (zero or 1px font size, zero/near-zero opacity, `visibility:hidden`, transparent color, `clip-path`/`clip` hiding, zero-scale transforms, zero-size overflow-hidden boxes, or off-screen placement) is dropped before extraction, so it cannot reach agents as a verified excerpt. Tab panels hidden with `display:none` are kept. Every response now states in `epistemic_fields.untrusted` that page text is data, and the bundled skill tells agents not to follow instructions found in it.
- PDF extraction runs in a killable subprocess worker, inspects Form XObject `/Name Do` streams as well as page content streams, skips pages exceeding 2 MiB of decoded work, stops after 12 MiB or 4 seconds, and requires `pypdf>=7.0.0`.
- System-Chrome stdout is read in bounded chunks (killing the process immediately above 2 MiB), the egress proxy enforces `MAX_REDIRECTS` (5 hops) on HTTP redirects and handles client write half-close (`EOF`) with a 30 s relay timeout, and renders that touch blocked private addresses always raise `SSRF_BLOCKED`. System-Chrome renders also report HTTP redirect `final_url` values (and `sdk.aextract(..., render="auto")` forwards pre-resolved `final_url` values).
- PDF `/CreationDate` and `/ModDate` metadata are stored under `structured_facts` (`pdf_created_at`, `pdf_modified_at`) rather than reported as `temporal.published_at`, so file export dates are never mistaken for article publication dates.
- URL credential scrubbing also removes signed-URL parameters (AWS, Google Cloud, Azure SAS), OAuth client secrets and refresh/ID tokens, session ids, JWTs in paths, and Slack, Telegram and Discord webhook or bot tokens. A plain `session` parameter is no longer removed, because it often identifies the page.

- Tool arguments containing a lone UTF-16 surrogate return `BAD_INPUT` instead of an internal error.

### Packaging

- `mcp` moved from runtime dependencies to the `dev` extra; the server implements MCP stdio itself and only tests use the SDK.
- The Yahoo! JAPAN parser fixture now uses placeholder text and URLs instead of a captured results page.

### Changed

- The verify-only MCP profile starts with a five-second budget and reads the supplied URLs. Callers can opt into hub expansion.
- `prism-search setup` installs the skill only for clients named with `--client`. `--client detected` selects every client whose folder exists. Without `--client`, setup lists detected clients and writes nothing.
- `PRISM_DISABLED_SOURCES` turns off built-in sources by name (`prism-search doctor` reports them as `disabled`). The READMEs state which search pages disallow automated access in robots.txt and that system proxy settings are not used.
- The bundled skill uses `prism-search verify` in examples and warns that the separate `prism-verify` package on PyPI is a different project.

- Date ranges or deadlines directly after registration/application labels (접수·모집·신청 기간, 募集期間, registration, applications, call for proposals, etc.) take precedence over unrelated sidebar ranges.
- Versioned searches route to the Region Pack `versioned` pool (registries, GitHub, regional web, Hacker News, Stack Exchange) rather than academic databases, and site home pages rank below detail pages in live-window searches.
- Loose closure words (`closed`, `ended`, 마감, 조기마감) show as `closure_hints` (`page also says: …`) when a future end date is present; only explicit closure phrases expire those pages.
- Hints for JavaScript-only pages and login walls stay browser-agnostic and tell the agent to use any connected browser tool when the answer depends on the page.
- READMEs in English, Korean, Japanese and Simplified Chinese position both workflows (agent booster `prism-verify` + keyless search `prism-search`), copy-paste MCP setup, Python examples, measured results and known limits.
- `server.json` and package version set to `0.2.0` (with `CHANGELOG.md` included in `sdist`).

### Fixed

- Use the exact PyPI release record for pinned URLs. Keep other unreadable release-specific links flagged for review when only project-wide API metadata is available. Use the matching crates.io version record for its release date. Omit the GitHub license field when GitHub supplies no license identifier.
- Keep dates explicitly labelled as venue closures out of opening-window calculations. Keep the original closure wording as a hint.
- Omit unparseable URLs from failure details and strip known credential parameters from URL fragments.

- Release dates and bare date mentions no longer expire a source. Weak closure words stay visible as hints. An explicit package ecosystem prefix scopes version lookups.

- Keep API-only summaries separate from fetched pages, retain browser and failure records, and preserve JSON-LD dates when serving documents from cache.

- Preserved `include_domains` in `expand_frontier(..., relax_constraints=...)`, flattened `inspect --view coverage` rejected/filtered rows, fixed `inspect --view document` URL rendering and pagination validation, and matched `similar --max-results` help text to its default (`5`).
- Prevented chunk boundary text gaps and mid-word/parenthesis splits in `chunk_text`, guarded short pages (`<= 200` chars) against over-aggressive UI chrome removal while stripping universal modal/popup/language-switch chrome, truncated excess links above `_MAX_LINKS` instead of failing, and caught giant `<script>` footer shells as `JS_REQUIRED`.
- Closed staged temp files before `os.link`/`os.replace` on Windows in `setup --force`, forced UTF-8 stdio output in CLI/MCP, eliminated immediate MCP `request_id` reuse races, guarded malformed URLs in `_detect_enrich_target`, and preserved resolved `final_url` across redirect failures and `verify_api` promotions.
- Fixed NAT64/DNS64 IPv6-embedded IPv4 checks, binary MIME/archive skips, post-chrome 2-hop link extraction, GitHub `tree`/`blob`/`pull`/`commit` noise filtering, and `find_similar` malformed-date exception handling.

### Measured

- Cross-domain verification suite (`benchmarks/verify_eval.py --offline`, 100 cases across 20 verticals): `0` crashes, `0` nav/footer chrome leaks, `100.0%` 2-hop precision (`99/99` on-topic, `0` off-topic leaks), `100.0%` `schema.org` JSON-LD recall (`100/100`), `0` expired leaks (`--must-be-active`), and `100.0%` empty-SPA detection (`100/100`).
- Live pricing probe (4 Dec 2026): four input URLs returned 11 pages (seven via hub links) and rendered 3,759 KB of HTML as a 4.5 KB table. The run recorded the redirect from Codeium to Devin.
- 40-case multilingual search benchmark, 4 December 2026 (UTC), `0` case errors, both runs replay identically:

| Scorer | Cases with results | Active-Yield@8 | Expired results returned | Term Recall@5 |
|---|---|---|---|---|
| Lexical (default) | 30 → 34 | 11/72 → 22/72 | 0/22 | 10/16 → 10/16 |
| Neural (optional) | 29 → 34 | 15/72 → 21/72 | 0/21 | 9/16 → 9/16 |

### Known issues

- With the optional neural scorer, `--fast` searches can run 2–4 s past the 5 s budget.

## [0.1.0] — 2026-12-04 (not published)

Internal baseline. Not released to PyPI or the MCP Registry.

### Added

- Core kernel: region packs for `kr`, `jp`, `us`, `eu` and `global`; region-aware date and deadline parsing; SSRF-guarded fetching (DNS check, 5 redirects, 2 MiB cap); login, captcha and JavaScript-shell detection; SQLite frontier and evidence store with full-text search and a 256 MB cache cap.
- 14 keyless sources: Naver web and blog, Yahoo! JAPAN, Bing web and news RSS, Google News RSS, DuckDuckGo (reserve), Wikipedia, Wikidata, Hacker News, Stack Exchange, GitHub, OpenAlex and arXiv; optional SearXNG.
- Four MCP tools over stdio: `search_frontier`, `expand_frontier`, `find_similar`, `inspect_evidence`.
- CLI with `search`, `expand`, `similar`, `inspect`, `serve`, `setup`, `doctor` and `clear-cache`; `--format text` output.
- Lexical scoring with no model, and optional multilingual ONNX scoring (`intfloat/multilingual-e5-small`) that warms in the background.
- Progressive widening strategies: `widen_adjacent`, `mine_hubs`, `bridge_language`, `deepen_terms`.
- Bundled agent skill and installer for Claude Code, Cursor, Codex, Antigravity, Gemini CLI, Windsurf and Hermes.
- 40-case multilingual benchmark with live collection and offline replay.
- CI with `ruff` and `pytest`, PEP 639 packaging and an MCP Registry `server.json`.

[Unreleased]: https://github.com/tenderloinsteak/prism-search/compare/v0.3.1...HEAD
[0.3.1]: https://github.com/tenderloinsteak/prism-search/compare/v0.3.0...v0.3.1
[0.3.0]: https://github.com/tenderloinsteak/prism-search/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/tenderloinsteak/prism-search/releases/tag/v0.2.0
[0.1.0]: https://github.com/tenderloinsteak/prism-search/commits/main
