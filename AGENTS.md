# AGENTS.md — prism-search

> **Prism Search (`prism-search`)** — Zero-API-key, zero-Docker, zero-hardcoded-keywords, MIT-licensed **Adaptive Progressive Frontier Web Search MCP + CLI + Agent Skill**.
> Canonical architecture: `docs/ARCHITECTURE.md` (v0.3 Final). External audit: `docs/EXTERNAL_REFERENCES.md`.

## Project Identity & Non-Negotiables

1. **100% Free Core Forever (Zero Paywall Invariant):**
   - Out-of-the-box workflows MUST run with **0 API keys**, **0 paid SaaS accounts**, **0 logins**, and **0 Docker containers**.
   - Paid SaaS search APIs are permanently excluded. Strictly optional **zero-cost official enhancers** (`NAVER_CLIENT_ID`/`NAVER_CLIENT_SECRET` 25k/day free, local `GH_TOKEN`, local `PRISM_SEARXNG_URL`) may be opted into for reliability without ever being required.
2. **Zero Hardcoded Domain Keyword Lists:**
   - Never hardcode domain or seasonal word tables inside the engine.
   - Use **Live Context Anchoring (`now_context`)** + **Declarative Region Packs (`regions/*.yaml`)** + **Host LLM / Server-Side Emergent Signal Expansion** to widen search frontiers dynamically.
3. **Domain-Agnostic 4 Orthogonal Axes:**
   - Never over-fit to a single vertical (e.g., survey events). Parameterize every search by 4 orthogonal axes: `temporality`, `authority`, `discovery_mode`, and `region/langs`.
4. **Compact MCP Surface & Instant Cold Start:**
   - Keep default MCP surface to **5 tools** (`search_frontier`, `expand_frontier`, `find_similar`, `verify_urls`, `inspect_evidence`; `tools/list < 6 KB`), plus `--mode verify` (`verify_urls`, `inspect_evidence`) and `--mode search` profiles, and the `prism-verify` CLI entrypoint.
   - Cold start `< 200 ms`. Never block the first MCP tool call on a 120 MB ONNX download — answer immediately in `lexical_fallback` while warming ONNX asynchronously (or pre-warm via `prism-search setup`).
5. **Evidence & Epistemic Honesty (Adopted from REA & Craft Anything):**
   - Enforce **summary-first + retained SQLite handles (`ev_<id>` / `fr_<id>`)**.
   - Tag every field clearly as `observed` (verbatim excerpt, URL, date span, SHA-256), `derived` (scores, `temporal_status`, `source_class`, Q-IDs), or `inferred` (emergent terms & hubs).
   - Always emit `coverage` and `saturation_diagnosis`. Never silently drop rate-limited, expired, or `JS_REQUIRED` pages.
6. **Security, Privacy & Public Repo Hygiene:**
   - Enforce 4-step DNS-resolved SSRF blocking, `≤ 5` redirects, `≤ 2 MiB` streaming cap, login/captcha/SPA shell filtering, credential scrubbing, differential TTL, 256 MB LRU cache cap, and `--ephemeral` mode.
   - Keep 100% offline-testable via recorded HTTP fixtures and completely free of personal paths or internal references.

## Canonical Documents

- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) — v0.3 Final Engineering Specification
- [docs/EXTERNAL_REFERENCES.md](docs/EXTERNAL_REFERENCES.md) — Verified OSS & Live Keyless Probe Audit
- [docs/SKILL_DRAFT.md](docs/SKILL_DRAFT.md) — Companion Multi-Agent Skill Specification
