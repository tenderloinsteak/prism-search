# Prism Search <img src="docs/assets/prism.svg" alt="" width="76" align="right">

[English](README.md) · [한국어](README.ko.md) · [日本語](README.ja.md) · [简体中文](README.zh-CN.md)

[![PyPI](https://img.shields.io/pypi/v/prism-search.svg)](https://pypi.org/project/prism-search/) [![CI](https://github.com/tenderloinsteak/prism-search/actions/workflows/ci.yml/badge.svg)](https://github.com/tenderloinsteak/prism-search/actions/workflows/ci.yml) [![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE) [![MCP Registry](https://img.shields.io/badge/MCP%20Registry-io.github.tenderloinsteak%2Fprism--search-0f766e.svg)](https://registry.modelcontextprotocol.io/v0.1/servers?search=prism-search)

![Prism Search — More evidence for AI web search.](docs/assets/social-preview.png)

**Verify up to 50 URLs in parallel and compress megabytes of HTML into one compact fact table — or give local agents free, zero-API-key web search.**

Run locally with [uv](https://docs.astral.sh/uv/) and Python 3.11+. No API key, signup, Docker or model download required. MIT license.

## Try it with uv

Run these commands directly from PyPI with `uvx`. The first run installs dependencies.

Already using Claude Code, Antigravity or Codex? Don’t burn context fetching links one by one. Hand Prism 1–50 candidate URLs to extract excerpts, dates, cross-domain redirects and GitHub/PyPI/npm/crates.io metadata in one call (e.g., 3,759 KB HTML → 4.5 KB table).

```sh
uvx prism-search verify https://github.com/encode/httpx https://pypi.org/project/httpx/ \
  --goal 'Python httpx latest release and license' --no-expand-hubs --fast --format table
```

Running a local model without web search? Send the question directly to Prism and get links and excerpts to pass back to your model.

```sh
uvx prism-search 'Python httpx latest release and license' --temporality versioned --fast
```

[Connect an agent](#use-it-from-your-agent) · [Python SDK](#use-it-from-python) · [Benchmarks](#measured-results)

[![Prism Verify terminal demo. Four input URLs returned 11 pages and a 4.5 KB table, with a redirect from codeium.com to devin.ai.](docs/assets/terminal-demo.svg)](#batch-url-demo)

## Use it from your agent

Choose the verify profile if the agent already searches. It exposes two tools and starts with a five-second budget and the URLs you give it. The agent can turn on hub expansion when it needs to follow more links. Use the full profile for a local MCP host that needs search too.

**Claude Code / Codex**

```sh
claude mcp add prism-search -- uvx prism-search serve --mode verify
codex mcp add prism-search -- uvx prism-search serve --mode verify
```

**Antigravity**

Open MCP Servers → Manage MCP Servers → View raw config in the IDE and merge this entry into the existing configuration.

```json
{
  "mcpServers": {
    "prism-search": {"command": "uvx", "args": ["prism-search", "serve", "--mode", "verify"]}
  }
}
```

[Google Antigravity MCP docs](https://antigravity.google/docs/mcp) · **Claude Desktop / Cursor**

Use the same JSON in Claude Desktop or Cursor. For the full profile, remove the last two arguments.

```sh
uvx prism-search serve
```

Install the optional skill to teach the agent when to call Prism. Name the client (`claude-code`, `cursor`, `codex`, `antigravity`, `gemini-cli`, `windsurf`, `hermes`), or use `--client detected` for every client found on this machine.

```sh
uvx prism-search setup --skill-only --client claude-code
```

## Batch URL demo

In a live run on 4 December 2026, four input URLs returned 11 pages, including seven linked from input pages. Prism rendered 3,759 KB of HTML as a 4.5 KB table and exposed the redirect from codeium.com/pricing to devin.ai/pricing. Timing and results vary with the source. One call accepts up to 50 input URLs.

<details>
<summary>Reproduce the recorded run</summary>

```sh
uvx --from prism-search prism-verify \
  https://codeium.com/pricing \
  https://aisubscriptioncomparison.com/pricing/windsurf/ \
  https://www.verdent.ai/guides/windsurf-vs-cursor-2026 \
  https://usagebar.com/blog/cursor-pricing-and-rate-limits \
  --goal 'Windsurf Pro and Cursor Pro monthly pricing 2026' --format table
```

</details>

## Live-window date filtering (`prism-search`)

Query: `Christmas markets in New York dates`, run on 6 December 2026 (EST).

**A plain keyword search** returns links. Bing's top 8 for an anonymous US request, in order, fetched one minute before the Prism run:

```text
NYC Christmas Markets 2026-2027: Bryant Park & Dates              wonderfulwanderings.com
Christmas & Holiday Markets in New York 2026: Dates & Hours       bestchristmasmarketsusa.com
NYC Holiday Markets 2026: Dates, Hours, Which to Pick             newyorkexplained.com
New York Christmas: 2026 NYC Holiday Season Guide                 mychristmasinnewyork.com
Christmas markets in New York: where to go in 2026                winterfestivalnewyork.com
NYC Christmas Markets 2026: Dates for Every Market                museenyc.com
NYC Holiday Market Calendar 2026: Dates & Hours                   newyork.christmas
Christmas Markets in New York City - Free Tours by Foot           freetoursbyfoot.com
```

Every title names 2026, but a title is not a date. Your agent still has to open each link, find the dates, and decide whether they apply now.

**Prism Search** returns pages it has read, each with the date it found:

```text
$ prism-search "Christmas markets in New York dates" --region us --live --must-be-active
satisfied · 8 results kept (target 8) · 5.3 s · lexical scoring

[1] Christmas & Holiday Markets in New York 2026: Dates & Hours
    https://bestchristmasmarketsusa.com/states/new-york/
    active, until 2027-01-04 (page also says: closed) · via bing_web
    Christmas & Holiday Markets in New York 2026 45 Christmas and holiday markets in New York, 41 with 2026 dates confirmed by the organizer. Most searched: Union Square Christmas Mar…

[5] NYC Holiday Markets 2026: Dates, Hours, Which to Pick
    https://www.newyorkexplained.com/guides/nyc-holiday-markets/
    active, until 2027-01-03 (page also says: closed) · via bing_web
    Where the prices and rules above come from. Check them yourself: - Bryant Park: Bank of America Winter Village — 2026 dates and hours - Grand Central Terminal: Holiday Fair — 2026…

[7] The best holiday markets in NYC to find the perfect gift
    https://www.timeout.com/newyork/shopping/holiday-markets-in-new-york-city
    active, until 2027-01-02 (page also says: closed) · via bing_web
    3. Address: Broadway from 32nd to 36th Streets in Herald Square Dates: Main market opens December 3, 2026 through January 2, 2027. Hours are Monday through Saturday, 11am to 8pm; …
(5 more)

sources: 3 answered, 1 stopped at the time limit
handles: fr_27e093e2 (search) · ev_b2be66bd (evidence)
read: prism-search inspect ev_b2be66bd --view passages
```

The run also recorded what it left out. `prism-search inspect ev_b2be66bd` printed:

```text
filtered: 2 expired, 0 duplicates, 2 login walls, 2 JavaScript-only
```

For a page that covers many markets, `until` is the latest date Prism found on the page, not the end date of one market. `(page also says: closed)` marks a closure word somewhere on the page. On Time Out it came from "closed for Thanksgiving", not from a closed market.

Prism Search can be wrong, so it keeps its decisions inspectable. `prism-search inspect ev_b2be66bd --view expired` lists the two pages it dropped. One is a 2012 Hacker News thread. The other is Bing's fourth result, the "2026 NYC Holiday Season Guide". It gives the Union Square market dates as "November 12 through December 24" with no year, and its page metadata says it was published in 2024. Prism therefore read the range as 2024 and marked the page expired. The year rule is now fixed: a newer year in the title or URL takes precedence, and the same page is kept as `active, until 2026-12-24`. Result 8 of the kept pages was a news article about the Rockefeller Center tree lighting, not a market. See [Known limits](#known-limits).

Region packs also search Korean and Japanese sources. The [Korean README](README.ko.md#마감-필터링-라이브-검색-prism-search) shows the same check for Seoul Christmas markets against Naver's results.

## CLI and retained evidence

```sh
uvx prism-search doctor
uvx prism-search "Python 3.14 what's new" --fast
uvx prism-search "free exhibitions in New York this month" --region us --live --must-be-active
```

`--fast` sets a 5-second search budget. Output is plain text in a terminal and JSON when piped. Every search prints two handles: `fr_…` to widen the same search and `ev_…` to read the stored evidence offline.

Expand or inspect using the handles printed by your own search.

```sh
uvx prism-search expand fr_27e093e2                       # try new wording, links and languages
uvx prism-search inspect ev_b2be66bd --view passages      # read what was kept, no network
uvx prism-search inspect ev_b2be66bd --view expired       # see what was dropped and why
```

## Use it from Python

Install the SDK into a uv project with `uv add prism-search`.

```python
from prism_search import search, verify

result = search("Python 3.14 what's new", time_budget_s=5)
table = verify(
    ["https://github.com/encode/httpx", "https://pypi.org/project/httpx/"], goal="httpx license"
)
for item in table["results"]:
    print(item["title"], item["final_url"], item.get("source_facts", {}))
```

`search()` and `verify()` take the same options as the MCP tools (`region`, `temporality`, `must_be_active`, `expand_hubs`, and others). For several calls or async code, use `PrismClient`: `async with PrismClient() as c: await c.averify(...)`.

## What it does

| | |
|---|---|
| **17 keyless sources** | Naver web and blog, Yahoo! JAPAN, Bing web and news, Google News RSS, DuckDuckGo, Wikipedia, Wikidata, Hacker News, Stack Exchange, GitHub, OpenAlex, Crossref, PubMed, arXiv, and the PyPI, npm, crates.io and RubyGems registries for version questions. A region pack picks a subset of providers for `kr`, `jp`, `us`, `eu` or `global`. |
| **Reads HTML & PDFs before returning** | Fetches HTML and public PDFs (`pypdf`), extracts clean Markdown (`--format markdown`, `inspect --view markdown`) preserving tables, code blocks and links, and flags login walls or JS shells. Add `--render auto` to render JS-only SPAs locally with Chrome or `prism-search[browser]`. |
| **Dates you can check** | When a page provides a date, Prism records the matching text and any derived range. Each result includes a status (`active`, `closing_soon`, `upcoming`, `expired`, `unknown`). With `--must-be-active`, expired pages are filtered out and listed in the `expired` view. |
| **Searches you can widen** | A search is stored in local SQLite. `expand` reuses it with terms, links and other-language names found in the pages, without fetching seen URLs again. |
| **Honest coverage** | Every response reports which sources answered, which were rate-limited, and why the search stopped (`saturation_diagnosis`). A search may return zero results; it says so. |

## Measured results

Two metrics track both core workflows (no domain-specific URL allowlists):

1. **Cross-domain verification benchmark (`benchmarks/verify_eval.py`):** 100 cases across 20 unrelated verticals (`pricing`, `tax`, `opensource`, `health`, `ev`, `ai`, `travel`, `visa`, `grants`, etc.) run on synthetic HTML fixtures with no network requests:

| Metric | Measured Result |
|---|---|
| Cases / Verticals / Crashes | 100 cases / 20 verticals / 0 crashes |
| 2-hop precision (off-topic leaks) | **100.0%** (99/99 on-topic, 0 chrome leaks, 0 off-topic leaks) |
| `schema.org` JSON-LD recall | **100.0%** (100/100) |
| Expired-window leaks (`--must-be-active`) | **0** |
| Empty SPA detection (`JS_REQUIRED`) | **100.0%** (100/100) |

These cases fill one synthetic page template with different subject strings. They are regression checks for the parser and filters, not a measure of accuracy on live pages. The live false-positive rate has not been measured yet.

2. **Progressive search benchmark ([40-case benchmark](benchmarks/README.md)):** Korean, Japanese, US, EU and global questions (live events, versions, nameless concepts), comparing one search (single shot) with one automatic widening step (progressive). Run on 4 December 2026 (UTC), 0 case errors, both runs reproduce from their recorded observations.

| Scorer | Cases with results | Live slots with an active date (of 72) | Expired results returned | Concepts named in the top 5 terms (of 16) |
|---|---|---|---|---|
| Lexical (default, 0 MB) | 30 → 34 | 11 → 22 (30.6%) | 0 of 22 | 10 → 10 (62.5%) |
| Neural (optional ONNX) | 29 → 34 | 15 → 21 (29.2%) | 0 of 21 | 9 → 9 (56.3%) |

For comparison, the first eight pages fetched before Prism's filters (raw Ring 0) contained 20 expired pages out of 48 in the lexical run and 19 out of 46 in the neural run. Dates and closure words come from Prism's own extractor, not from human review, so "0 expired" means "0 pages that Prism itself recognized as expired". Full numerators, denominators and per-case rows are in the [lexical report](benchmarks/results/report.md) and the [neural report](benchmarks/results-neural/report.md).

## Known limits

- **Closure checks use dates and explicit statements.** Phrases such as "Registration is closed" can establish closure. Isolated words such as "closed", "ended" and 조기마감 appear as hints. An unlabelled date is kept as a date mention. A date range without a year takes its year from the page's published date, unless the title or URL names a newer year (up to next year). A page rewritten for a new season with old metadata and no year in its title or URL can still be marked expired. Check `inspect <ev_…> --view expired` to review exclusions.
- **Results change.** Sources rate-limit, reorder and remove pages. The numbers above describe one day.
- **JavaScript rendering is optional (`--render auto`).** Without `--render auto`, Prism reports JavaScript-only pages and login walls with their URLs. With `--render auto`, Prism falls back to your local Chrome/Chromium/Edge/Brave or `prism-search[browser]` (Playwright); anti-bot CAPTCHAs and login walls are never bypassed.
- **`--fast` is a search budget, not a hard wall clock.** With the default lexical scorer it stays close to 5 seconds. The optional neural scorer adds CPU time.
- **Scraped sources can break.** Naver, Yahoo! JAPAN, Bing and DuckDuckGo are read from public HTML or RSS and can change without notice.
- **Some search pages disallow automated access.** The robots.txt files of Bing, Yahoo! JAPAN and Naver search disallow automated clients, and Naver's explicitly names AI retrieval (RAG). Prism reads them with a browser User-Agent, and only when you run a search. If you or your organization want to respect those rules strictly, turn the sources off with `PRISM_DISABLED_SOURCES` (for example `naver_web,naver_view,bing_web,yahoo_jp_web`) or use the official Naver Search API keys below.
- **System proxy settings are ignored.** Each fetch connects to the address that passed the SSRF check, so `HTTP_PROXY` and `HTTPS_PROXY` are not used. Networks that only allow traffic through a proxy cannot fetch pages.

## Optional extras

None of these are required.

| Option | What it adds |
|---|---|
| `prism-search[browser]` | Optional Playwright Chromium fallback when no system Chrome/Chromium/Edge/Brave is installed (`--render auto` / `--render always`). Run `uvx --from 'prism-search[browser]' playwright install chromium` once if using this extra. |
| `prism-search[neural]` | Multilingual ranking with `intfloat/multilingual-e5-small` (about 120 MB). Run `uvx --from 'prism-search[neural]' prism-search setup --model-only` once, then use `--from 'prism-search[neural]'` in your MCP command too. Search answers in lexical mode until the model is ready. |
| `NAVER_CLIENT_ID`, `NAVER_CLIENT_SECRET` | Uses the free official Naver Search API (25,000 calls/day) instead of HTML. |
| `PRISM_DISABLED_SOURCES` | Turns off built-in sources by name, comma-separated (`prism-search doctor` lists them). |
| `GH_TOKEN` | Raises the GitHub search rate limit. |
| `PRISM_SEARXNG_URL` | Adds your own SearXNG instance (JSON output enabled) as a source. |
| `PRISM_CACHE_DIR`, `PRISM_MAX_CACHE_MB` | Moves the cache or changes its 256 MB limit. |

## Privacy and safety

Prism Search runs locally. Discovery sends search queries to the selected providers. Verification contacts the public URLs you supply and can follow related links when hub expansion is on. Fetches resolve DNS and block private, loopback and link-local addresses, follow at most 5 redirects and stop at 2 MiB per page. Credentials in URLs are removed before storage. The cache lives in `~/.cache/prism-search`; use `--ephemeral` to keep a session in memory and `prism-search clear-cache` to delete everything.

More detail: [architecture](docs/ARCHITECTURE.md) · [benchmark protocol](benchmarks/README.md) · [release guide](docs/RELEASE.md) · [changelog](CHANGELOG.md)

[MIT license](LICENSE)

Found a page Prism misread? [Open an issue](https://github.com/tenderloinsteak/prism-search/issues/new/choose) or see [Contributing](CONTRIBUTING.md).

Try it on your own links. If you use Prism, a [GitHub star](https://github.com/tenderloinsteak/prism-search) is appreciated.
