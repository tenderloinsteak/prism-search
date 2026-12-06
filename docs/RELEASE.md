# Release guide

This guide prepares the GitHub source, wheel, source distribution and MCP Registry entry. Replace `OWNER` with the GitHub account or organization that will own the public repository. The project does not publish anything automatically.

## Release quality gate

Complete the [release quality checks](../benchmarks/RELEASE_QUALITY.md) on the exact candidate before publishing. The 100-case offline suite and local packaging checks pass. The live false-positive bound (< 5% over 100 audited checks) has not been measured, and the Linux, macOS and Windows CI matrix has not run yet. Run the CI matrix on the clean single-commit snapshot before tagging and uploading to PyPI and the MCP Registry, and record whether the release ships before the live audit.

## 1. Set the version and contact URL

1. Set the same version in `pyproject.toml` (`version`) and `src/prism_search/__init__.py` (`__version__`).
2. Check that `PROJECT_URL` in `src/prism_search/__init__.py` points to the public repository. Prism includes it as the contact URL in its User-Agent for public APIs such as Wikimedia.
3. Run the offline checks:

```sh
uv sync --locked --extra dev
uv run ruff format --check .
uv run ruff check .
uv run pytest -W error
uv run python benchmarks/verify_eval.py --offline
```

## 2. Build and smoke-test the distributions

```sh
uv build --out-dir dist
uv run --no-project python tests/smoke_distribution.py dist
```

Build the exact commit that will receive the release tag, using a directory with one wheel and one source distribution for the candidate. The smoke test checks both artifacts outside the checkout. It checks the two entry points, Region Packs, MIT license, bundled skill installation, and stdout-only MCP frames for the full and verify profiles. The [CI workflow](../.github/workflows/ci.yml) runs the same check after the test matrix passes.

## 3. GitHub and PyPI

Set the repository description and topics. Enable Issues and private vulnerability reporting. Upload [the social preview](assets/social-preview.png) in the repository settings. Push the exact release candidate to the private staging repository and check CI before making it public.

Clone the single-commit first-release bundle into a separate directory. Use that checkout for the initial push, CI and version tag. After the repository goes public, verify that the README's source commands work from a fresh directory without a PyPI release.

The long description comes from `docs/PYPI.md`. The README files use relative image links that PyPI does not render. Check PyPI name availability before the first upload. Use `prism-search` as the distribution name for both console commands.

Keep the MCP Registry ownership line in `docs/PYPI.md` before building. It must match `server.json` and the GitHub account that will publish the Registry entry.

The [release workflow](../.github/workflows/release.yml) automates PyPI OIDC Trusted Publishing and the GitHub Release when a `v*` tag is pushed. Register a PyPI Pending Trusted Publisher matching:

- Owner: `tenderloinsteak`
- Repository: `prism-search`
- Workflow: `release.yml`
- Environment: `pypi`

Or upload manually with a PyPI API token or trusted publisher:

```sh
uv publish dist/*
```

Check the public installation before announcing the release:

```sh
uvx --isolated prism-search --version
uvx --isolated --from prism-search prism-verify --version
uvx --isolated --from prism-search prism-verify https://pypi.org/project/httpx/ --no-expand-hubs --format table
```

The verifier executable is provided by `prism-search`. The `prism-verify` distribution on PyPI belongs to another project.

## 4. MCP Registry

Use the checked-in [server.json](../server.json). Its package version and publisher namespace need to match the release. The `runtimeHint` is `uvx`. The `serve` positional argument starts the stdio server.

Then publish with the registry's `mcp-publisher` CLI:

```sh
mcp-publisher login github
mcp-publisher publish
```

The `name` namespace `io.github.OWNER` must match the GitHub account used to log in. The package `identifier` and `version` must match the PyPI release.

## 5. Final hygiene check

In the separate release checkout, search the snapshot for personal paths and local tool state before the first public push:

```sh
git ls-files -z | xargs -0 rg -l '/(Users|home)/[^/ ]+/|Desktop[/]dev'
git rev-list --count HEAD
```

Review each match for local paths. The first-release snapshot must have one commit. Keep `.env` files, local SQLite caches, model caches and benchmark checkpoints out of the snapshot.
