# Contributing to Prism Search

A reproducible URL, query or parser fixture is a useful contribution. Open an issue when a provider stops returning results, Prism misses a date, or the evidence differs from the page.

## Run the checks

Install Python 3.11+ and [uv](https://docs.astral.sh/uv/). From the repository:

```sh
uv sync --locked --extra dev
uv run ruff format --check .
uv run ruff check .
uv run pytest -W error
uv run python benchmarks/verify_eval.py --offline
```

Tests use local fixtures or mocked HTTP, so the baseline runs without API credentials, a browser, Docker or an ONNX model. Use the smallest public or synthetic fixture that captures the behavior. Remove credentials, private URLs and account identifiers.

## Add or adjust a Region Pack

1. Start from [an existing pack](src/prism_search/regions/global.yaml) in `src/prism_search/regions/`.
2. Set the region's timezone, languages, date order and provider priorities. Keep site-specific URL rewrites in the pack when applicable.
3. Add an offline test for changed routing or URL rewrites. In the PR, include one representative query and describe what changed.

For a new provider, include a public endpoint reference, an offline sample response and any observed rate limits. The default configuration must work without API keys or paid services.

## Open a pull request

Use the PR template to describe the behavior, reproduction and verification. For user-visible CLI or MCP changes, update the corresponding examples.

Please report potential security issues privately through GitHub's **Security** tab when private reporting is enabled. A public issue can omit security-sensitive reproduction details.
