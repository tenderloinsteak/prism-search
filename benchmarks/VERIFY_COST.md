# Verify cost benchmark (design)

Status: Layer 1 partly built and run on the API-backed categories (see Layer 1 status). Layer 2 not built. Written 2026-12-06. The task file and the decision rule below must be fixed in a commit before any Layer 2 run.

## Question

An agent must confirm facts from a known list of 5–30 URLs. Does one `prism-verify` call give the agent the same facts with fewer context tokens, tool calls and wall time than the agent's own fetch tool?

This benchmark does not ask:

- whether an agent chooses Prism when its own tools are also available (uptake),
- whether Prism improves general question answering for agents that already search,
- whether Prism helps local models without search.

Each of those needs its own benchmark.

## Why the existing evidence does not answer it

- The README demo compares raw HTML (3,759 KB) with the Prism table (4.5 KB). Agents do not read raw HTML. Fetch tools convert pages to Markdown, and some truncate or summarize them. The raw-HTML ratio overstates the saving. The fair baseline is the text the agent's fetch tool actually returns.
- The client A/B diagnostics in [RELEASE_QUALITY.md](RELEASE_QUALITY.md) measured answer correctness on questions that native search already answered. Prism was also optional, and agents called it in a minority of runs. Those results cannot show a cost difference.

## Design overview

| Layer | What it compares | Network | Cost | Answers |
|---|---|---|---|---|
| 1. Tool output | Bytes and tokens that each tool would put into context, and whether the gold facts survive | Replay of recorded responses | Free, deterministic | Upper bound of the saving per fact |
| 2. Agent runs | Whole agent sessions with each tool | Live | Client usage quota | Real saving, including tool schemas, retries and follow-up fetches |

Layer 1 runs first. If Layer 1 shows no saving over the Markdown baselines, Layer 2 does not run.

## Task set

24 tasks = 8 categories × 3 batch sizes (5, 15 and 30 URLs).

| Category | Example facts |
|---|---|
| Package registries | latest version, license, release date (PyPI, npm, crates.io) |
| GitHub repositories | latest release, license, archived status |
| Pricing pages | plan price, currency, billing period |
| Events and exhibitions | dates, active or ended on the capture date |
| Versioned documentation | a version-specific limit or default |
| Redirects and rebrands | final host, current product name |
| JS-heavy pages | one visible fact (render off; Prism is expected to be weak here) |
| Mixed stale pages | expired notices next to current ones |

Rules:

- Each URL carries at least one gold fact. Each task adds one to three trap facts (an expired date, a redirect, a superseded version).
- Gold facts come from the pages themselves. Nobody uses Prism output to build gold facts.
- The task file is committed before the first Prism run. Its commit hash is the pre-registration.
- At least two categories are ones where Prism is expected to lose (JS-heavy pages, facts buried in long prose).

Task record (`benchmarks/verify_cost/tasks.jsonl`):

```json
{
  "id": "pkg-15-01",
  "category": "package_registries",
  "batch_size": 15,
  "goal": "Latest release and license of each package",
  "urls": ["https://pypi.org/project/httpx/", "..."],
  "facts": [
    {
      "id": "f1",
      "question": "Latest httpx release on PyPI",
      "answer_regex": "^0\\.28\\.1$",
      "source_url": "https://pypi.org/project/httpx/",
      "trap": false,
      "captured_at": "2026-12-07T09:00:00Z"
    }
  ]
}
```

## Layer 1: tool output

Capture: `capture.py` fetches every task URL once with Prism's browser headers and stores status, final URL and body. It then runs `verify_urls` live through a recording transport, which stores every request Prism makes, including registry and GitHub API enrichment. Finally it re-reads the gold values and lists facts that changed. Replay serves the recorded responses through `httpx.MockTransport`, as `verify_eval.py` does, with DNS resolution turned off. Snapshots contain third-party content and stay local.

Arms (one output per task, as an agent would receive it):

| Arm | Output |
|---|---|
| `raw` | raw HTML (reference only, not a baseline) |
| `md_full` | whole page converted to Markdown, scripts and styles removed (close to what a fetch tool converts before any summarization) |
| `md` | main-content extraction (trafilatura) to Markdown, full length |
| `md5k` | `md` truncated to 5,000 characters per URL (the default limit of the reference MCP fetch server) |
| `prism_mcp` | the `verify_urls` MCP response text with the verify profile defaults (`expand_hubs: false`, 5 s budget) |
| `prism_table` | the `prism-verify --format table` rendering of the same envelope (CLI only; MCP clients do not receive it) |
| `prism_mcp_nolinks` | what-if: `prism_mcp` without the per-result link lists; not a shipped output |

Metrics per task and arm:

- output bytes and tokens (o200k_base for every arm; bytes reported too),
- fact recall: gold facts whose pattern appears in the text attributed to the fact's source URL / gold facts,
- recall anywhere: the same pattern searched in the whole output (a diagnostic for attribution).

Layer 1 does not measure wrong facts. A page can list older versions next to the current one, so a pattern search cannot tell a wrong claim from a history table. Layer 2 measures wrong facts in the agent's answer.

## Layer 1 status (2026-12-06)

Built: `seeds.json`, `common.py`, `build_tasks.py`, `capture.py`, `layer1.py`. Results: [results/layer1.md](verify_cost/results/layer1.md).

Only the two API-backed categories exist so far: package registries and GitHub repositories (6 tasks, 100 URLs, 150 facts). Prism enriches both from the same APIs that supply the gold facts, so these results are an upper bound for Prism. The six page-text categories still need URLs and gold facts.

Change made after the first run: the GitHub "latest release tag" fact was replaced by the first six words of the repository description. The repository page HTML contained the tag in 1 of 30 pages, so no arm could read it from the given URL. The replacement follows the rule that a gold fact must be on the given page or in the API that the URL maps to. It was not chosen by its effect on any arm.

Results on the API-backed categories. The `prism_mcp` rows show v0.2.0, the link-list fix (Finding 1), 0.3.0, which adds the PyPI fix (Finding 3), the blockquote fix after 0.3.0 (Finding 5), and reading the start of long pages (Finding 6):

| Arm | Tokens | Recall | Tokens per found fact |
|---|---:|---:|---:|
| `md_full` | 1,751,644 | 78% | 14,971 |
| `md` | 290,253 | 39% | 5,004 |
| `md5k` | 63,992 | 28% | 1,524 |
| `prism_mcp`, v0.2.0 | 218,498 | 89% | 1,631 |
| `prism_mcp`, link-list fix only | 58,756 | 89% | 438 |
| `prism_mcp`, 0.3.0 | 61,462 | 94% | 436 |
| `prism_table`, 0.3.0 | 9,611 | 78% | 82 |
| `prism_mcp_nolinks` (what-if), 0.3.0 | 51,735 | 94% | 367 |
| `prism_mcp`, blockquote fix | 63,782 | 99% | 428 |
| `prism_table`, blockquote fix | 9,680 | 79% | 81 |
| `prism_mcp_nolinks` (what-if), blockquote fix | 53,018 | 99% | 356 |
| `prism_mcp`, long-page fix | 65,709 | 99% | 441 |
| `prism_table`, long-page fix | 9,812 | 79% | 82 |
| `prism_mcp_nolinks` (what-if), long-page fix | 54,175 | 99% | 364 |

Findings:

1. In v0.2.0 the MCP response was the largest Prism output. Per-result `signals.outbound_links` and `signals.link_anchors` made up 78% of its characters. Fixed: tool responses now keep at most three links per class and no anchor map; the retained evidence keeps every link. The `verify_urls` response fell from 218,498 to 58,756 tokens (−73%) with the same recall. `search_frontier`, `expand_frontier` and `find_similar` already kept three links per class and now also drop the anchor map.
2. The 4.5 KB table that the README shows reaches CLI users only. MCP clients receive the JSON envelope.
3. PyPI enrichment failed for packages whose JSON API response exceeds the 2 MiB fetch cap (SQLAlchemy 6.0 MB, ruff 6.1 MB, boto3 3.3 MB, matplotlib 2.4 MB, scipy 2.2 MB). Prism then missed their versions. Fixed in 0.3.0: Prism parses the `info` object at the start of the response and reads the upload date from the release endpoint. MCP recall rose from 89% to 94%. The snapshots were captured before the fix, so the release-endpoint requests are replay misses and the replayed responses lack `released_at`; that field is not a gold fact. After 0.3.0 the MCP arm missed 1 npm fact (the snapshot has no `react` registry response) and 8 GitHub facts; Finding 5 explains the GitHub misses.
4. npmjs.com returned HTTP 403 to every page request and crates.io pages are JavaScript shells. Prism still read both through the registry APIs; the Markdown arms could not.
5. Prism failed to read 8 of 30 GitHub repository pages and the ruff PyPI page with `UPSTREAM_BROKEN` ("Could not parse the fetched document"). The structural Markdown converter recursed on a `<blockquote>` element without end, and the `RecursionError` discarded the whole page. Fixed after 0.3.0; MCP recall rose from 94% to 99%. The one remaining miss is the npm `react` fact with no recorded registry response.
6. Six PyPI project pages (pandas, numpy, SQLAlchemy, black, scipy, matplotlib) still fail with "Document exceeds extracted text analysis budget": their extracted text is longer than 128 Ki characters, and Prism rejected the page instead of reading part of it. The registry API supplied their facts, so recall did not change. Fixed after 0.3.0: Prism keeps the first 128 Ki characters and sets `signals.text_truncated: true`. The six pages are now results with page text; the MCP response grew by 1,927 tokens. boto3 still fails earlier because its page is larger than 2 MiB.

## Layer 2: agent runs

Client: Claude Code headless (`claude -p --output-format json`). Codex (`codex exec --json`) joins if it is installed and its usage output passes the pilot.

| Arm | Allowed tools | Blocked |
|---|---|---|
| B (baseline) | the client's own fetch tool (`WebFetch`) | web search, shell, all MCP servers |
| P (Prism) | Prism MCP in `--mode verify` | web search, `WebFetch`, shell, other MCP servers |

Both arms receive the same prompt. Only tool availability differs. Prism is the only fetch path in arm P, so the run measures the tool and not uptake.

Prompt template:

```text
Answer every question below from the listed URLs. Use only the tools you have.
For each question give the value and the URL that supports it.
If no listed page supports an answer, give null.
Return only JSON that matches this schema: {"answers": [{"id": str, "value": str|null, "source_url": str|null}]}

URLs:
{urls}

Questions:
{questions}
```

Run protocol:

1. Run arms B and P for one task back to back, in random order, within 30 minutes.
2. Repeat each task 3 times per arm.
3. After each task, re-check the gold facts on the live pages.
4. Drop facts whose live value changed during the run. Report the number dropped.

Metrics per run:

| Metric | Definition |
|---|---|
| Total input tokens (primary) | input + cache creation + cache read tokens, summed over every model in the session |
| Output tokens | summed over every model |
| Cost | the client's reported cost |
| Fact recall | correct answers / gold facts kept |
| Wrong facts | non-null answers that fail the gold regex |
| Tool calls, turns, wall time | from the session output |

Cache reads count in the primary metric. Fetched text stays in context and is read again on every turn, which is the cost this benchmark measures.

Grading is deterministic: Unicode and whitespace normalization, then the gold regex. No model judges answers. A person who is not an LLM checks a random 20% of graded answers for grader errors.

## Decision rule

Unit of analysis: the task (mean over its repetitions). Confidence intervals: paired bootstrap over tasks, 10,000 resamples, 95%.

Prism **wins** on a client when all three hold:

1. Recall is non-inferior: the lower CI bound of recall(P) − recall(B) is above −5 percentage points.
2. Tokens fall: the median per-task ratio of total input tokens P/B is 0.6 or lower, and its upper CI bound is below 1.0.
3. Errors do not rise: the wrong-fact rate of P is at most 2 percentage points above B.

Prism **loses** when the upper CI bound of the recall difference is below −5 points, or when the lower CI bound of the token ratio is above 1.0.

Any other result is **inconclusive**.

The thresholds (−5 points, 0.6, 2 points) are choices, not facts. Change them before the task file commit if they are wrong. Do not change them after any result is seen.

Report every result by batch size as well. The expected pattern is no saving at 5 URLs and a growing saving at 15 and 30. If the saving does not grow with batch size, the explanation must be investigated before any claim is published.

## Threats to validity

- Live pages change. The drift protocol removes changed facts, but a page can also change between the two arms of one task.
- Rate limits (HTTP 429) can hit one arm and not the other. Record the HTTP status per URL in both arms and report facts lost to it.
- Arm B cannot use the shell. A real agent could use `curl`. This makes B less flexible than real use.
- The fetch tool's own summarization model may not appear in the session usage. If the pilot shows that it does not, B's cost is understated. That bias favors B, so a Prism win stays valid but a tie would need care.
- The Prism developer chooses the tasks. The fixed task commit and the categories where Prism is expected to lose reduce this risk but do not remove it.
- 24 tasks is a small sample. Report the CIs, not only the medians.

## Pilot (before the full run)

Run 4 tasks × 1 repetition × 2 arms on Claude Code. Confirm:

1. The session JSON reports usage for every model, including any model the fetch tool calls.
2. Blocked tools stay blocked in both arms.
3. Every answer parses with the schema.
4. Cost per run, to estimate the full run (24 tasks × 2 arms × 3 repetitions = 144 runs per client).

Pilot runs do not count toward the result.

## Files

Run from the repository root:

```sh
uv run python benchmarks/verify_cost/build_tasks.py
uv run python benchmarks/verify_cost/capture.py
uv run --with tiktoken --with markdownify python benchmarks/verify_cost/layer1.py
```

| File | Purpose | Status |
|---|---|---|
| `benchmarks/verify_cost/seeds.json` | candidate packages and repositories | built |
| `benchmarks/verify_cost/common.py` | gold sources, patterns, URL normalization | built |
| `benchmarks/verify_cost/build_tasks.py` | builds tasks and gold facts from official APIs | built |
| `benchmarks/verify_cost/tasks.jsonl` | tasks and gold facts | API-backed categories only |
| `benchmarks/verify_cost/capture.py` | records responses for Layer 1 | built |
| `benchmarks/verify_cost/layer1.py` | replays snapshots and measures each arm | built |
| `benchmarks/verify_cost/run_agents.py` | runs Layer 2 sessions and stores the raw session JSON | not built |
| `benchmarks/verify_cost/grade.py` | grades answers and computes the bootstrap CIs | not built |
| `benchmarks/verify_cost/results/` | Layer 1 and Layer 2 results, including losing results | Layer 1 only |

## What changes after the result

- Win: replace the raw-HTML ratio in the README with the measured median token ratio against arm B, with its CI and batch size.
- Inconclusive or loss: remove the compression claim from the README headline and record the result in [RELEASE_QUALITY.md](RELEASE_QUALITY.md).
