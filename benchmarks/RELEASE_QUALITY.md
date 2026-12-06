# Release quality checks

Status as of 2026-12-06: gate 2 (offline suite) and local packaging pass. Gate 1 (three-OS CI) has not run. Gate 3 (live false-positive bound) has not been measured. The offline suite fills one synthetic page template per case; it is a regression check, not a live accuracy measure.

This gate measures Prism's own tool output, packaging integrity, and false-positive rate directly. Client-side standalone skill comparisons are recorded below as non-gating diagnostics.

## Tool-output release gate

1. **Test matrix & packaging**
   - `ruff format --check .`, `ruff check .`, and `pytest -W error` pass on Linux, macOS, and Windows across Python 3.11–3.13.
   - Isolated `uvx` wheel smoke tests pass for `prism-search`, `prism-verify`, `setup --skill-only`, and stdio MCP (`tools/list < 6 KB`, `stderr == 0 B`).
2. **Offline cross-domain verifier suite (`benchmarks/verify_eval.py --offline`, 100 cases / 20 verticals)**
   - 0 crashes, 0% off-topic / UI-chrome / expired-window leaks (`--must-be-active`), 100% `schema.org` extraction, and 100% `JS_REQUIRED` detection.
3. **Live tool-output false-positive bound (`< 5%`)**
   - On live audited verification checks, tool-level false positives (wrong verified date, version, price, subject, redirect, or active/expired status emitted by Prism as verified) must stay below 5% (`< 5 / 100`).
   - Any confirmed false positive discovered in testing or user reports is fixed with an offline regression test before the next release tag.
4. **Keyless discovery benchmark (`benchmarks/README.md`, 40-case suite)**
   - Runs with zero API keys, deterministic replay (`--replay` 0 diff), and explicit `coverage` and `saturation_diagnosis` reporting.

## Diagnostic notes (non-gating)

These observations document client behavior and known limits. Diagnostic cases do not count toward the acceptance set.

- **Built-in commercial search vs. Prism:** Commercial agents that already ship paid web search (Claude Code, Codex, Antigravity) answer many general queries directly from native search without calling an external MCP search tool. Prism's primary value is (a) keyless web search for local agents, scripts, and CLI/Python workflows without built-in search, (b) parallel batch verification and HTML-to-table compression for 1–50 candidate URLs (`prism-verify`), and (c) live-window date/closure filtering (`--live --must-be-active`).
- **Pilot & client follow-ups (2026-12-04):**
  - Initial 5-topic pilot across Codex CLI, Antigravity CLI, Claude Code CLI, and local MLX Qwen2.5-0.5B confirmed that headless approval policies and account usage limits can block MCP execution, and small local models can omit citations or misread excerpt dates unless dates are surfaced near the lead.
  - Subsequent engine fixes resolved closure-word false positives on future-dated events, excluded linked preview cards from target-page date extraction, prioritized explicitly requested packages in versioned results, and surfaced verbatim date spans in compact excerpts.
  - Standalone skill diagnostics (Prism MCP disconnected) showed query-planning differences on multi-part travel questions (e.g., separating municipal transit from museum hours), while special-notice discovery (such as a separately ticketed evening event) still varied across host model runs.

Primary references used during diagnostic verification: [RFC 9110 §9.3.1](https://www.rfc-editor.org/rfc/rfc9110.html#section-9.3.1), [HTTPX on PyPI](https://pypi.org/project/httpx/), [official Seoul tourism listing](https://korean.visitseoul.net/eventsx/2026GwanghwamunMarket/KOP0rc1ic), [MIT's copy of Shannon's paper](https://web.mit.edu/6.441/spring05/reading/shannon1948.pdf), [Codeium](https://codeium.com/pricing) → [Devin](https://devin.ai/pricing), and [Taipei museum notice](https://www.npm.gov.tw/News-Content.aspx?idstr=MDMwMDAwOTY%3D&l=1&sno=04014655&type=03000096).

### Standalone skill follow-up on 2026-12-05

Three diagnostic questions ran in each of Codex, Antigravity, and Claude Code with native search only. Both arms answered the required Go 1.24 tool commands and SQLite RETURNING limitations in all three clients. For the Louvre dates, the Codex baseline found the seasonal reservation requirement and the skill arm omitted it. Both Claude Code arms found it. Antigravity surfaced it in the skill arm but did not qualify the exceptions listed in the notice. After adding an explicit check for date-specific access and booking requirements to the bundled skill, a Codex repeat recovered the reservation requirement. The repeated question remains a regression check and contributes no acceptance wins.

### Fresh diagnostic pairs

Three additional questions covered [PostgreSQL 15 constraints](https://www.postgresql.org/docs/15/ddl-constraints.html), [Docker multi-platform builds](https://docs.docker.com/build/building/multi-platform/), and [The Met's admission rules](https://www.metmuseum.org/plan-your-visit). The required facts and reference URLs were recorded before running native search in both arms. All nine final pairs completed. Initial Claude Code treatment runs loaded an older global skill and were excluded. A workspace-only test name let Claude Code load the exact candidate instructions, and Antigravity was rerun with that name as well.

No strict win was established. Claude Code's treatment answer lost a required fact in the Met case. Its baseline correctly said that a New Jersey non-student adult could buy a regular ticket online. With the candidate skill, the answer said that point remained unverified. The museum's direct page returned HTTP 429 in both Claude Code arms. Its official visit page confirms regular tickets are available online. In the PostgreSQL pair, Claude Code preserved the core facts but used less direct version-specific evidence than the baseline. These diagnostics do not enter the 100-question acceptance set.

### 2026-12-06 diagnostic checks

Three new pairs covered Python `itertools.batched`, GitHub Actions fork defaults, and the Natural History Museum's December closure, hours and booking. Codex returned equivalent required facts in all three pairs. The trace confirmed the installed candidate skill was read for the museum pair. Claude Code returned answers with and without the instruction text. Its usage output did not confirm native search in either arm. Antigravity completed the Python pair and timed out on one or both arms of the other pairs. No strict win was established. [Python 3.13 reference](https://docs.python.org/3.13/library/itertools.html#itertools.batched) · [GitHub Actions reference](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows) · [Museum admissions policy](https://www.nhm.ac.uk/about-us/visitor-admissions-policy.html)

A separate live verifier probe found two scope errors. PyPI's historical HTTPX page also listed newer uploads, and a museum closure range was treated as an opening window. The verifier now reads the exact PyPI release endpoint for pinned URLs and retains closure ranges as hints. The probe is a set of targeted regression checks. It does not establish the 100-check false-positive bound. [PyPI release API](https://docs.pypi.org/api/json/#get-a-release) · [Museum admissions policy](https://www.nhm.ac.uk/about-us/visitor-admissions-policy.html)
