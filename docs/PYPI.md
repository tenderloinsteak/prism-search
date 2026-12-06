# Prism Search

Prism Search verifies up to 50 URLs in parallel and compresses megabytes of HTML into a compact fact table (excerpts, dates, redirects, and GitHub/PyPI/npm/crates.io metadata), and provides free zero-API-key web search for local agents. Run it via CLI, MCP or Python with no API key, signup, Docker or model download.

```sh
# Get source evidence for links you already have.
uvx prism-search verify https://pypi.org/project/httpx/ --no-expand-hubs --fast --format table

# Search directly when your agent has no web tool.
uvx prism-search "Python httpx latest release and license" --temporality versioned --fast
```

The verifier accepts up to 50 input URLs (HTML pages and public PDFs), emits compact fact tables or structured Markdown (`--format markdown`, `inspect --view markdown`), can follow relevant links from hub pages, optionally renders JS-only SPAs with local Chrome or `prism-search[browser]` (`--render auto`), and adds metadata from public GitHub repositories and package registries when available. It keeps excerpts and fetch outcomes in local SQLite so you can inspect them by handle. Pass `--ephemeral` for in-memory evidence.

Prism Search also discovers results with 17 built-in providers that need no API keys. A Region Pack selects a subset for each search. Install the optional `neural` extra to use multilingual ONNX ranking.

## MCP and Python

For MCP, set the command to `uvx` and the arguments to `["prism-search", "serve"]`. Add `"--mode", "verify"` for a two-tool profile for agents that already search. It starts with a five-second budget and reads the input URLs.

```python
from prism_search import verify

result = verify(["https://github.com/encode/httpx", "https://pypi.org/project/httpx/"])
```

The package also installs a `prism-verify` command, the same as `prism-search verify`. To run it with uvx, use `uvx --from prism-search prism-verify`; the separate `prism-verify` package on PyPI is a different project.

Python 3.11+. MIT license. The README, terminal demo, benchmark protocol and client setup are at https://github.com/tenderloinsteak/prism-search.

<!-- mcp-name: io.github.tenderloinsteak/prism-search -->
