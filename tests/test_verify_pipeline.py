"""Offline tests for parallel bulk verification, 2-hop hub expansion, and prism-verify."""

from __future__ import annotations

import json
import os
import subprocess
import sys

import httpx
import pytest

import prism_search
from prism_search.contracts import PrismError
from prism_search.embedder import PrismEmbedder
from prism_search.evidence import inspect_evidence
from prism_search.pipelines import frontier, verify
from prism_search.store import PrismStore


def _page(title: str, body: str) -> str:
    return (
        f"<html><head><title>{title}</title></head>"
        f"<body><article><h1>{title}</h1>{body}</article></body></html>"
    )


def _patch_offline_fetch(monkeypatch) -> list[str]:
    fetched: list[str] = []
    original = frontier.fetch_safe_document

    async def offline_fetch(url, **kwargs):
        fetched.append(url)
        return await original(url, resolve_dns=False, **kwargs)

    monkeypatch.setattr(frontier, "fetch_safe_document", offline_fetch)
    return fetched


async def test_versioned_verification_prefers_the_explicit_package_name(monkeypatch):
    _patch_offline_fetch(monkeypatch)
    target = "https://pypi.org/project/river-http/"
    neighbor = "https://pypi.org/project/river-http-cache/"
    goal = "Python river-http latest stable version and release date."

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.startswith("/pypi/"):
            package = path.split("/")[2]
            return httpx.Response(200, json={"info": {"name": package, "version": "1.0.0"}})
        if path == "/project/river-http-cache/":
            return httpx.Response(200, text=_page("river-http-cache", f"<p>{goal}</p>"))
        return httpx.Response(200, text=_page("river-http", "<p>Asynchronous transport.</p>"))

    with PrismStore(ephemeral=True) as store:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            result = await verify.verify_urls(
                [neighbor, target],
                store=store,
                embedder=PrismEmbedder(force_lexical=True),
                goal=goal,
                temporality="versioned",
                expand_hubs=False,
                client=client,
            )

    assert [entry.final_url for entry in result.results] == [target, neighbor]


async def test_verify_urls_batch_partitions_and_caches(monkeypatch):
    fetched = _patch_offline_fetch(monkeypatch)
    active_url = "https://events.example/open-hackathon"
    dup_url = "https://mirror.example/open-hackathon-copy"
    expired_url = "https://events.example/old-hackathon"
    js_url = "https://app.example/spa-only"
    wall_url = "https://private.example/members"
    ssrf_url = "http://127.0.0.1/secret"

    shared_body = (
        "<p>Seoul Weekend AI Hackathon registration period: 2026-12-01 ~ 2027-02-01.</p>"
        "<p>Open to all builders on Saturday and Sunday with team matching and prizes.</p>"
    )
    pages = {
        active_url: (200, _page("Seoul AI Hackathon 2026", shared_body)),
        dup_url: (200, _page("Seoul AI Hackathon Mirror", shared_body)),
        expired_url: (
            200,
            _page(
                "2024 Hackathon",
                "<p>Application period: 2024-01-01 ~ 2024-02-01. Registrations are closed.</p>",
            ),
        ),
        js_url: (
            200,
            "<html><head><title>App</title></head><body><div id='root'></div>"
            "<script>window.__APP__=1;</script><noscript>Please enable JavaScript to continue.</noscript>"
            "</body></html>",
        ),
        wall_url: (403, "<html><body>Sign in required</body></html>"),
    }

    def handler(request: httpx.Request) -> httpx.Response:
        status, text = pages[str(request.url)]
        return httpx.Response(status, text=text, headers={"content-type": "text/html"})

    with PrismStore(ephemeral=True) as store:
        embedder = PrismEmbedder(force_lexical=True)
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            env = await verify.verify_urls(
                [active_url, dup_url, expired_url, js_url, wall_url, ssrf_url],
                store=store,
                embedder=embedder,
                goal="Seoul weekend hackathon",
                region="kr",
                temporality="live_window",
                must_be_active=True,
                expand_hubs=False,
                enrich_facts=False,
                client=client,
            )
            assert env.tool == "verify_urls"
            assert env.evidence_id and env.evidence_id.startswith("ev_")
            assert len(env.results) == 1
            assert env.results[0].final_url == active_url
            assert env.results[0].duplicate_count == 1
            assert env.results[0].hop == 0
            assert env.saturation_diagnosis.filtered_expired_count == 1
            assert env.saturation_diagnosis.filtered_duplicate_count == 1
            assert env.coverage.pages_js_required == 1
            assert env.coverage.pages_rejected_wall == 1
            assert {r["code"] for r in env.next_hops["needs_browser"]} == {
                "JS_REQUIRED",
                "LOGIN_WALL",
            }
            assert any(r["code"] == "SSRF_BLOCKED" for r in env.next_hops["failed"])
            assert env.next_hops["expired"][0]["url"] == expired_url

            # Inspect retained evidence offline for passages, expired, coverage, and document.
            summary = inspect_evidence(env.evidence_id, store=store, view="summary")
            assert summary["result_count"] == 1
            assert inspect_evidence(env.evidence_id, store=store, view="expired")["total"] == 1
            cov = inspect_evidence(env.evidence_id, store=store, view="coverage")
            assert cov["total"] >= 3
            doc_view = inspect_evidence(
                env.evidence_id, store=store, view="document", url=expired_url
            )
            assert "2024-02-01" in doc_view["items"][0]["text"]

            # Second pass reuses the SQLite document cache without re-fetching.
            before_count = len(fetched)
            second = await verify.verify_urls(
                [active_url],
                store=store,
                embedder=embedder,
                goal="Seoul weekend hackathon",
                expand_hubs=False,
                enrich_facts=False,
                client=client,
            )
            assert len(fetched) == before_count
            assert second.coverage.cache_hits == 1
            assert second.coverage.pages_fetched == 0


async def test_verify_urls_2hop_hub_expansion_and_caps(monkeypatch):
    from prism_search.security import is_binary_content_type

    assert is_binary_content_type("binary/octet-stream") is True
    _patch_offline_fetch(monkeypatch)
    hub_url = "https://hub.example/events-directory"
    child_links = [
        "https://alpha.example/hackathon-seoul",
        "https://beta.example/ai-contest",
        "https://gamma.example/other-1",
        "https://delta.example/other-2",
        "https://blocked.example/skip-me",
        "https://epsilon.example/other-3",
        "https://files.example/seoul-hackathon.whl",
        "https://files.example/seoul-hackathon.zip",
    ]
    anchors = "".join(
        f'<li><a href="{u}">Seoul Hackathon Item {i}</a></li>' for i, u in enumerate(child_links)
    )
    pages = {
        hub_url: _page("Events Directory", f"<p>Curated hackathon list.</p><ul>{anchors}</ul>"),
        child_links[0]: _page(
            "Seoul Hackathon Alpha",
            "<p>Apply now for the Seoul hackathon on 2026-12-12 ~ 2026-12-20.</p>",
        ),
        child_links[1]: _page(
            "AI Contest Beta",
            "<p>Submit AI agent prototypes by 2026-12-28.</p>",
        ),
        child_links[2]: _page("Other 1", "<p>General community meetup details.</p>"),
        child_links[3]: _page("Other 2", "<p>General workshop schedule.</p>"),
        child_links[4]: _page("Blocked", "<p>Should not be fetched.</p>"),
        child_links[5]: _page("Other 3", "<p>Extra link.</p>"),
    }

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, text=pages[str(request.url)], headers={"content-type": "text/html"}
        )

    with PrismStore(ephemeral=True) as store:
        embedder = PrismEmbedder(force_lexical=True)
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            expanded = await verify.verify_urls(
                [hub_url],
                store=store,
                embedder=embedder,
                goal="Seoul hackathon",
                expand_hubs=True,
                max_hub_children=3,
                exclude_domains=["blocked.example"],
                enrich_facts=False,
                client=client,
            )
            hop1 = [r for r in expanded.results if r.hop == 1]
            assert 1 <= len(hop1) <= 3
            assert all(r.discovered_from == hub_url for r in hop1)
            assert all("blocked.example" not in r.final_url for r in expanded.results)
            assert all(not r.final_url.endswith((".whl", ".zip")) for r in expanded.results)
            assert expanded.next_hops["hubs_expanded"][0]["children_queued"] == 3

            no_expand = await verify.verify_urls(
                [hub_url],
                store=store,
                embedder=embedder,
                goal="Seoul hackathon",
                expand_hubs=False,
                enrich_facts=False,
                client=client,
            )
            assert all(r.hop == 0 for r in no_expand.results)
            assert no_expand.next_hops["hubs_expanded"] == []


async def test_verify_urls_live_api_enrichment_and_rate_limit(monkeypatch):
    _patch_offline_fetch(monkeypatch)
    gh_a = "https://github.com/acme/alpha"
    gh_b = "https://github.com/acme/beta"
    pypi_url = "https://pypi.org/project/httpx/"
    npm_url = "https://www.npmjs.com/package/@scope/tool"
    crates_url = "https://crates.io/crates/serde_json"
    gems_url = "https://rubygems.org/gems/sinatra"
    changelog_url = "https://docs.example/changelog"

    changelog_html = _page(
        "Changelog",
        "<pre>"
        "## 0.25.0\nAdded minor fixes.\n"
        "## 0.20.0\nAdded follow_redirects parameter to AsyncClient.\n"
        "## 0.15.0\nInitial release.\n"
        "</pre>",
    )
    html_pages = {
        gh_a: _page("acme/alpha", "<p>Open source search engine.</p>"),
        gh_b: _page("acme/beta", "<p>Archived prototype.</p>"),
        pypi_url: _page("httpx", "<p>A next-generation HTTP client for Python.</p>"),
        npm_url: _page("@scope/tool", "<p>JavaScript CLI utility.</p>"),
        crates_url: _page("serde_json", "<p>Strongly typed JSON serialization.</p>"),
        gems_url: _page("sinatra", "<p>Classy web-development dressed in DSL.</p>"),
        changelog_url: changelog_html,
    }

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url in html_pages:
            return httpx.Response(200, text=html_pages[url], headers={"content-type": "text/html"})
        if url == "https://api.github.com/repos/acme/alpha":
            return httpx.Response(
                200,
                json={
                    "private": False,
                    "stargazers_count": 4200,
                    "pushed_at": "2026-12-01T10:00:00Z",
                    "license": {"spdx_id": "MIT"},
                    "archived": False,
                    "language": "Python",
                    "open_issues_count": 12,
                },
            )
        if url == "https://api.github.com/repos/acme/beta":
            return httpx.Response(
                200,
                json={
                    "private": False,
                    "stargazers_count": 15,
                    "pushed_at": "2023-05-04T00:00:00Z",
                    "license": None,
                    "archived": True,
                },
            )
        if url == "https://pypi.org/pypi/httpx/json":
            return httpx.Response(
                200,
                json={
                    "info": {"name": "httpx", "version": "0.28.1"},
                    "urls": [{"upload_time_iso_8601": "2024-12-06T12:00:00Z"}],
                },
            )
        if url == "https://registry.npmjs.org/@scope%2Ftool/latest":
            return httpx.Response(
                200, json={"name": "@scope/tool", "version": "2.1.0", "license": "Apache-2.0"}
            )
        if url == "https://crates.io/api/v1/crates/serde_json":
            return httpx.Response(
                200,
                json={
                    "crate": {
                        "name": "serde_json",
                        "max_stable_version": "1.0.140",
                        "updated_at": "2026-11-20T00:00:00Z",
                    },
                    "versions": [
                        {"num": "1.0.141-beta.1", "created_at": "2026-11-20T00:00:00Z"},
                        {"num": "1.0.140", "created_at": "2026-11-04T00:00:00Z"},
                    ],
                },
            )
        if url == "https://rubygems.org/api/v1/gems/sinatra.json":
            return httpx.Response(
                200,
                json={
                    "name": "sinatra",
                    "version": "4.1.1",
                    "version_created_at": "2026-10-01T00:00:00Z",
                },
            )
        return httpx.Response(404)

    with PrismStore(ephemeral=True) as store:
        embedder = PrismEmbedder(force_lexical=True)
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            env = await verify.verify_urls(
                [gh_a, gh_b, pypi_url, npm_url, crates_url, gems_url, changelog_url],
                store=store,
                embedder=embedder,
                goal="httpx follow_redirects version and license",
                temporality="versioned",
                expand_hubs=False,
                client=client,
            )
            by_url = {r.final_url: r for r in env.results}
            assert by_url[gh_a].source_facts["stars"] == 4200
            assert by_url[gh_a].source_facts["license"] == "MIT"
            assert "license" not in by_url[gh_b].source_facts
            assert by_url[gh_b].source_facts["archived"] is True
            assert by_url[pypi_url].source_facts["latest_version"] == "0.28.1"
            assert by_url[npm_url].source_facts["latest_version"] == "2.1.0"
            assert by_url[crates_url].source_facts["latest_version"] == "1.0.140"
            assert by_url[crates_url].source_facts["released_at"] == "2026-11-04"
            assert by_url[gems_url].source_facts["latest_version"] == "4.1.1"
            assert "follow_redirects" in by_url[changelog_url].version_trace

    # GitHub 403 rate limit skips gracefully without failing the verified document.
    gh_calls = 0

    def rl_handler(request: httpx.Request) -> httpx.Response:
        nonlocal gh_calls
        if str(request.url).startswith("https://api.github.com/"):
            gh_calls += 1
            return httpx.Response(403, headers={"x-ratelimit-remaining": "0"})
        return httpx.Response(
            200, text=html_pages[str(request.url)], headers={"content-type": "text/html"}
        )

    with PrismStore(ephemeral=True) as store:
        embedder = PrismEmbedder(force_lexical=True)
        async with httpx.AsyncClient(transport=httpx.MockTransport(rl_handler)) as client:
            rl_env = await verify.verify_urls(
                [gh_a, gh_b],
                store=store,
                embedder=embedder,
                expand_hubs=False,
                client=client,
            )
            assert len(rl_env.results) == 2
            assert gh_calls == 1


async def test_verify_keeps_unreadable_release_pages_out_of_api_fallback(monkeypatch):
    _patch_offline_fetch(monkeypatch)
    release_urls = [
        "https://github.com/acme/alpha/releases/tag/v1",
        "https://www.npmjs.com/package/@scope/tool/v/1.0.0",
        "https://crates.io/crates/serde_json/1.0.0",
        "https://docs.rs/crate/serde_json/1.0.0",
        "https://rubygems.org/gems/sinatra/versions/3.0.0",
    ]
    api_requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) not in release_urls:
            api_requests.append(str(request.url))
        return httpx.Response(503)

    with PrismStore(ephemeral=True) as store:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            env = await verify.verify_urls(
                release_urls,
                store=store,
                embedder=PrismEmbedder(force_lexical=True),
                expand_hubs=False,
                client=client,
            )

    assert not api_requests
    assert not env.results
    assert {row["url"] for row in env.next_hops["failed"]} == set(release_urls)


@pytest.mark.parametrize("status, expected_provider", [(200, "verify_input"), (403, "verify_api")])
async def test_verify_uses_the_exact_pypi_release_record(monkeypatch, status, expected_provider):
    _patch_offline_fetch(monkeypatch)
    release_url = "https://pypi.org/project/httpx/0.20.0/"

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == release_url:
            return httpx.Response(
                status, text=_page("HTTPX 0.20.0", "<p>Latest upload: November 26, 2026.</p>")
            )
        assert str(request.url) == "https://pypi.org/pypi/httpx/0.20.0/json"
        return httpx.Response(
            200,
            json={
                "info": {"name": "httpx", "version": "0.20.0"},
                "urls": [{"upload_time_iso_8601": "2021-10-13T12:00:00Z"}],
            },
        )

    with PrismStore(ephemeral=True) as store:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            env = await verify.verify_urls(
                [release_url], store=store, expand_hubs=False, client=client
            )

    (result,) = env.results
    assert result.provider == expected_provider
    assert result.source_facts == {
        "registry": "PyPI",
        "package": "httpx",
        "release_version": "0.20.0",
        "released_at": "2021-10-13",
    }
    assert result.temporal.published_at == "2021-10-13"
    assert result.temporal.observed_date is None


async def test_verify_reads_latest_version_from_a_pypi_project_over_the_byte_cap(monkeypatch):
    _patch_offline_fetch(monkeypatch)
    import json as _json

    from prism_search.security import MAX_RESPONSE_BYTES

    page_url = "https://pypi.org/project/bigpkg/"
    filler = "x" * 1024
    releases = {
        f"0.{i}.0": [{"comment_text": filler}] for i in range(MAX_RESPONSE_BYTES // 1024 + 64)
    }
    project_json = _json.dumps(
        {"info": {"name": "bigpkg", "version": "9.1.0"}, "last_serial": 1, "releases": releases}
    )
    assert len(project_json) > MAX_RESPONSE_BYTES
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        requested.append(url)
        if url == page_url:
            return httpx.Response(200, text=_page("bigpkg", "<p>bigpkg on PyPI.</p>"))
        if url == "https://pypi.org/pypi/bigpkg/json":
            return httpx.Response(200, text=project_json)
        assert url == "https://pypi.org/pypi/bigpkg/9.1.0/json"
        return httpx.Response(
            200,
            json={
                "info": {"name": "bigpkg", "version": "9.1.0"},
                "urls": [{"upload_time_iso_8601": "2026-11-30T08:00:00Z"}],
            },
        )

    with PrismStore(ephemeral=True) as store:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            env = await verify.verify_urls(
                [page_url], store=store, expand_hubs=False, client=client
            )

    (result,) = env.results
    assert result.source_facts == {
        "registry": "PyPI",
        "package": "bigpkg",
        "latest_version": "9.1.0",
        "released_at": "2026-11-30",
    }
    assert "https://pypi.org/pypi/bigpkg/9.1.0/json" in requested


def test_verify_validation_and_cli_formatting(monkeypatch, tmp_path, capsys):
    with PrismStore(ephemeral=True) as store, pytest.raises(PrismError, match="urls"):
        import asyncio

        asyncio.run(verify.verify_urls([], store=store))

    from prism_search import cli

    fake_payload = {
        "ok": True,
        "tool": "verify_urls",
        "evidence_id": "ev_1234abcd",
        "results": [
            {
                "rank": 1,
                "url": "https://github.com/encode/httpx",
                "final_url": "https://github.com/encode/httpx",
                "title": "encode/httpx",
                "provider": "verify_input",
                "hop": 0,
                "excerpt": "A next generation HTTP client for Python.",
                "temporal": {"date_basis": "publication", "published_at": "2026-12-01"},
                "source_facts": {
                    "stars": 14000,
                    "license": "BSD-3-Clause",
                    "last_push": "2026-12-02",
                },
                "version_trace": {},
                "signals": {
                    "outbound_links": {"repositories": ["https://github.com/encode/httpx"]}
                },
            },
            {
                "rank": 2,
                "url": "https://pypi.org/project/httpx/",
                "final_url": "https://pypi.org/project/httpx/",
                "title": "httpx",
                "provider": "verify_hub",
                "hop": 1,
                "discovered_from": "https://github.com/encode/httpx",
                "excerpt": "Latest PyPI release.",
                "temporal": {"date_basis": "unknown", "temporal_status": "unknown"},
                "source_facts": {
                    "registry": "PyPI",
                    "package": "httpx",
                    "latest_version": "0.28.1",
                },
                "version_trace": {
                    "follow_redirects": "first under 0.20.0 (2 of 4 listed versions mention it)"
                },
                "signals": {"outbound_links": {}},
            },
        ],
        "coverage": {"scoring_mode": "lexical_fallback", "elapsed_ms": 420},
        "next_hops": {
            "expired": [{"url": "https://old.example/a", "end_date": "2025-01-01"}],
            "needs_browser": [{"url": "https://spa.example/b", "code": "JS_REQUIRED"}],
            "failed": [],
        },
    }

    async def fake_call(self, name, args, *, render=None):
        assert name == "verify_urls"
        return fake_payload

    monkeypatch.setattr(cli.Runtime, "call", fake_call)
    monkeypatch.setenv("PRISM_CACHE_DIR", str(tmp_path))

    rc = cli.verify_main(["--ephemeral", "https://github.com/encode/httpx", "--format", "table"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "| # | Title & Source | Status / Date | Live Facts & Links | Excerpt |" in out
    assert "[2-hop]" in out
    assert "BSD-3-Clause" in out
    assert "Needs browser (1):" in out

    # JSON piped search results on stdin via --stdin.
    import io

    monkeypatch.setattr(
        sys,
        "stdin",
        io.StringIO(json.dumps({"results": [{"url": "https://github.com/encode/httpx"}]})),
    )
    assert cli.main(["verify", "--stdin", "--format", "json"]) == 0
    parsed = json.loads(capsys.readouterr().out)
    assert parsed["evidence_id"] == "ev_1234abcd"

    # Plain newline list on stdin via --stdin.
    monkeypatch.setattr(sys, "stdin", io.StringIO("# comment\nhttps://pypi.org/project/httpx/\n"))
    assert cli.verify_main(["--stdin", "--format", "text"]) == 0
    txt = capsys.readouterr().out
    assert "[2-hop from https://github.com/encode/httpx]" in txt


async def test_sdk_verify_and_cli_help(monkeypatch):
    _patch_offline_fetch(monkeypatch)
    url = "https://sdk.example/release"
    html = _page("SDK Release", "<p>Release 1.2.3 verified cleanly.</p>")
    async with (
        prism_search.PrismClient(ephemeral=True, force_lexical=True) as pc,
        httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda _: httpx.Response(200, text=html, headers={"content-type": "text/html"})
            )
        ) as http,
    ):
        env = await pc.averify([url], expand_hubs=False, enrich_facts=False, client=http)
        assert env["tool"] == "verify_urls"
        assert env["results"][0]["final_url"] == url
        inspected = await pc.ainspect(env["evidence_id"], view="document", url=url)
        assert "1.2.3" in inspected["items"][0]["text"]

    assert hasattr(prism_search, "verify")
    res = subprocess.run(
        [
            sys.executable,
            "-c",
            "from prism_search.cli import verify_main; raise SystemExit(verify_main([]))",
        ],
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        env={**os.environ, "PRISM_FORCE_LEXICAL": "1"},
        timeout=10,
    )
    assert res.returncode == 0
    assert "prism-verify" in res.stdout


async def test_verify_skips_boilerplate_children_and_prioritizes_browser(monkeypatch):
    _patch_offline_fetch(monkeypatch)
    repo_url = "https://github.com/acme/alpha"
    gnews_url = "https://news.google.com/rss/articles/CBMiUkFVX3lxTE123"
    spa_url = "https://app.example/event-signup"

    child_links = [
        "https://github.com/acme/alpha/issues",
        "https://github.com/acme/alpha/pulls",
        "https://github.com/acme/alpha/actions",
        "https://docs.github.com/en/site-policy/privacy-policies/github-general-privacy-statement",
        "https://docs.github.com/en/copilot/how-tos/copilot-on-github/overview",
        "https://spdx.org/licenses/",
        "https://github.com/acme/alpha/blob/main/LICENSE.md",
        "https://alpha-docs.example/guide",
    ]
    anchors = "".join(f'<li><a href="{u}">Link {i}</a></li>' for i, u in enumerate(child_links))
    pages = {
        repo_url: (200, _page("acme/alpha", f"<p>Project overview.</p><ul>{anchors}</ul>")),
        child_links[6]: (200, _page("LICENSE.md", "<p>MIT License Copyright 2026 Acme.</p>")),
        child_links[7]: (200, _page("Alpha Docs", "<p>Getting started with acme/alpha.</p>")),
        gnews_url: (
            200,
            "<html><head><title>Google News</title></head><body><div id='root'></div>"
            "<script>window.__APP__=1;</script><noscript>Please enable JavaScript.</noscript></body></html>",
        ),
        spa_url: (
            200,
            "<html><head><title>Signup</title></head><body><div id='app'></div>"
            "<script>window.__SPA__=1;</script><noscript>Enable JavaScript to register.</noscript></body></html>",
        ),
    }

    def handler(request: httpx.Request) -> httpx.Response:
        status, text = pages.get(str(request.url), (404, "not found"))
        return httpx.Response(status, text=text, headers={"content-type": "text/html"})

    with PrismStore(ephemeral=True) as store:
        embedder = PrismEmbedder(force_lexical=True)
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            env = await verify.verify_urls(
                [repo_url, gnews_url, spa_url],
                store=store,
                embedder=embedder,
                goal="acme alpha license and docs",
                expand_hubs=True,
                enrich_facts=False,
                client=client,
            )
            urls = {r.final_url for r in env.results}
            assert child_links[6] in urls
            assert child_links[7] in urls
            assert all(
                "/issues" not in u and "/pulls" not in u and "/actions" not in u for u in urls
            )
            assert all(
                "site-policy" not in u and "copilot" not in u and "spdx.org" not in u for u in urls
            )
            browser = env.next_hops["needs_browser"]
            assert [b["url"] for b in browser] == [spa_url, gnews_url]
            assert [b["priority"] for b in browser] == ["high", "low"]

            # Explicit issue goal allows GitHub /issues child.
            issue_env = await verify.verify_urls(
                [repo_url],
                store=store,
                embedder=embedder,
                goal="acme alpha open issues",
                expand_hubs=True,
                enrich_facts=False,
                client=client,
            )
            assert any(h["url"] == repo_url for h in issue_env.next_hops["hubs_expanded"])
            assert any(
                f["url"] == "https://github.com/acme/alpha/issues"
                for f in issue_env.next_hops["failed"]
            )


def test_collect_verify_urls_extracts_markdown_and_prose(monkeypatch):
    import io

    from prism_search import cli

    mixed = (
        "# comment line\n"
        "- [HTTPX](https://github.com/encode/httpx), see https://pypi.org/project/httpx/.\n"
        "- Wikipedia: https://en.wikipedia.org/wiki/Python_(programming_language)!\n"
    )
    monkeypatch.setattr(sys, "stdin", io.StringIO(mixed))
    extracted = cli._collect_verify_urls(None, None, True)
    assert extracted == [
        "https://github.com/encode/httpx",
        "https://pypi.org/project/httpx/",
        "https://en.wikipedia.org/wiki/Python_(programming_language)",
    ]


async def test_verify_promotes_blocked_registries_via_api_and_routes_large_empty_spa(monkeypatch):
    _patch_offline_fetch(monkeypatch)
    npm_url = "https://www.npmjs.com/package/zod"
    crates_url = "https://crates.io/crates/serde_json"
    blank_spa_url = "https://aifactory.example/comp/1"
    hub_url = "https://hub.example/mixed"

    footer_links = [
        "https://any-map.example/directions?x=1",
        "https://any-store.example/mobile-app/id1",
        "https://any-consent.example/privacy-form",
    ]
    body_noise = [
        ("https://github.com/acme/alpha/insights", "Repository insights"),
        ("https://unrelated.example/promo-widget", "Download desktop widget"),
        ("https://ref1.example/item-1", "External item 1"),
        ("https://ref2.example/item-2", "External item 2"),
    ]
    on_topic_child = "https://real-event.example/hackathon"
    body_anchors = "".join(
        f'<li><a href="{u}">{label}</a></li>'
        for u, label in [*body_noise, (on_topic_child, "Seoul AI Hackathon Guide")]
    )
    footer_anchors = "".join(
        f'<a href="{u}">Footer item {i}</a>' for i, u in enumerate(footer_links)
    )
    hub_html = (
        "<html><head><title>Hub</title></head><body>"
        f"<main><article><h1>Hub</h1><p>Curated links.</p><ul>{body_anchors}</ul></article></main>"
        f"<footer>{footer_anchors}</footer>"
        "</body></html>"
    )
    large_blank_html = (
        "<html><head><title>AIFactory</title></head><body>"
        + ("<!-- shell -->" * 200)
        + "<div id='app'></div></body></html>"
    )

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == npm_url:
            return httpx.Response(403, text="Forbidden", headers={"content-type": "text/html"})
        if url == crates_url:
            return httpx.Response(
                200,
                text="<html><head><title>crates.io</title></head><body><div id='root'></div>"
                "<script>1</script><noscript>Enable JavaScript</noscript></body></html>",
                headers={"content-type": "text/html"},
            )
        if url == blank_spa_url:
            return httpx.Response(200, text=large_blank_html, headers={"content-type": "text/html"})
        if url == hub_url:
            return httpx.Response(200, text=hub_html, headers={"content-type": "text/html"})
        if url == on_topic_child:
            return httpx.Response(
                200,
                text=_page("Real Hackathon", "<p>Apply now for 2026-12-20.</p>"),
                headers={"content-type": "text/html"},
            )
        if url == "https://registry.npmjs.org/zod/latest":
            return httpx.Response(200, json={"name": "zod", "version": "3.24.1", "license": "MIT"})
        if url == "https://crates.io/api/v1/crates/serde_json":
            return httpx.Response(
                200,
                json={
                    "crate": {
                        "name": "serde_json",
                        "max_stable_version": "1.0.140",
                        "updated_at": "2026-11-20T00:00:00Z",
                    }
                },
            )
        return httpx.Response(404)

    with PrismStore(ephemeral=True) as store:
        embedder = PrismEmbedder(force_lexical=True)
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            env = await verify.verify_urls(
                [npm_url, crates_url, blank_spa_url, hub_url],
                store=store,
                embedder=embedder,
                goal="zod serde_json hackathon",
                expand_hubs=True,
                client=client,
            )
            by_url = {r.final_url: r for r in env.results}
            assert by_url[npm_url].provider == "verify_api"
            assert by_url[npm_url].source_facts["latest_version"] == "3.24.1"
            assert by_url[crates_url].provider == "verify_api"
            assert by_url[crates_url].source_facts["latest_version"] == "1.0.140"
            assert "released_at" not in by_url[crates_url].source_facts
            assert on_topic_child in by_url
            for noise in [*footer_links, *(u for u, _ in body_noise)]:
                assert noise not in by_url
            browser = {row["url"]: row for row in env.next_hops["needs_browser"]}
            assert set(browser) == {blank_spa_url, npm_url, crates_url}
            assert browser[blank_spa_url]["code"] == "JS_REQUIRED"
            assert browser[blank_spa_url]["priority"] == "high"
            assert env.coverage.pages_js_required == 2
            assert env.coverage.pages_rejected_wall == 1
            assert by_url[npm_url].epistemic == "derived"
            assert store.get_cached_document(npm_url) is None
            with pytest.raises(PrismError, match="No readable page"):
                inspect_evidence(env.evidence_id, store=store, view="document", url=npm_url)
            api_passages = inspect_evidence(
                env.evidence_id, store=store, view="passages", url=npm_url
            )
            assert api_passages["items"][0]["source_facts"]["latest_version"] == "3.24.1"


def test_docs_github_not_classified_as_repository_link():
    from prism_search.regions import load_region_pack
    from prism_search.signals import extract_document_signals

    html = (
        '<a href="https://docs.github.com/en/copilot/overview">Copilot</a>'
        '<a href="https://github.com/encode/httpx">Repo</a>'
        '<a href="https://huggingface.co/huggingface">HF Org</a>'
        '<a href="https://huggingface.co/datasets">HF Datasets Root</a>'
        '<a href="https://huggingface.co/docs/transformers">HF Docs</a>'
        '<a href="https://huggingface.co/intfloat/multilingual-e5-small">HF Model</a>'
        '<a href="https://huggingface.co/datasets/org/ds">HF Dataset</a>'
        '<a href="https://gitlab.com/org">GL Org</a>'
        '<a href="https://gitlab.com/org/repo">GL Repo</a>'
    )
    sigs = extract_document_signals(
        "https://example.org/post", html, "Sample post", region=load_region_pack("us")
    )
    assert set(sigs.outbound_links.repositories) == {
        "https://github.com/encode/httpx",
        "https://huggingface.co/intfloat/multilingual-e5-small",
        "https://huggingface.co/datasets/org/ds",
        "https://gitlab.com/org/repo",
    }
    assert "https://huggingface.co/huggingface" not in sigs.outbound_links.repositories
    assert "https://gitlab.com/org" not in sigs.outbound_links.repositories
    assert "https://docs.github.com/en/copilot/overview" in sigs.outbound_links.papers_and_docs


async def test_verify_api_promotes_http_403_failed_registry_and_scores_fairly(monkeypatch):
    _patch_offline_fetch(monkeypatch)
    npm_url = "https://www.npmjs.com/package/zod"
    tax_url = "https://official.example/tax-guide"

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == npm_url:
            return httpx.Response(403, text="Forbidden", headers={"content-type": "text/html"})
        if url == "https://registry.npmjs.org/zod/latest":
            return httpx.Response(200, json={"name": "zod", "version": "3.24.1", "license": "MIT"})
        if url == tax_url:
            return httpx.Response(
                200,
                text=_page(
                    "Tax Exemption Rules",
                    "<p>Capital gains tax exemption threshold and filing deadline rules.</p>",
                ),
                headers={"content-type": "text/html"},
            )
        return httpx.Response(404)

    with PrismStore(ephemeral=True) as store:
        embedder = PrismEmbedder(force_lexical=True)
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            env = await verify.verify_urls(
                [npm_url, tax_url],
                store=store,
                embedder=embedder,
                goal="capital gains tax exemption rules",
                expand_hubs=False,
                client=client,
            )
    assert env.next_hops["failed"] == []
    assert [r.final_url for r in env.results] == [tax_url, npm_url]
    assert env.results[1].provider == "verify_api"
    assert env.results[1].source_facts["latest_version"] == "3.24.1"


def test_evergreen_verify_table_hides_window_status_and_skips_parent_blog_subdomains():
    from prism_search import cli
    from prism_search.fetcher import extract_title_and_text
    from prism_search.signals import _extract_quantitative_snippets

    payload = {
        "evidence_id": "ev_test123",
        "results": [
            {
                "rank": 1,
                "url": "https://github.com/acme/repo",
                "final_url": "https://github.com/acme/repo",
                "title": "acme/repo",
                "provider": "verify_input",
                "hop": 0,
                "excerpt": "A repo README mentioning 2026-12-01 ~ 2027-01-08.",
                "temporal": {
                    "date_basis": "range",
                    "temporal_status": "active",
                    "end_date": "2027-01-08",
                    "observed_deadline_span": "2026-12-01 ~ 2027-01-08",
                },
                "source_facts": {"stars": 100},
                "version_trace": {},
                "signals": {"outbound_links": {}},
            }
        ],
        "coverage": {"scoring_mode": "lexical_fallback", "elapsed_ms": 120},
        "next_hops": {"temporality": "evergreen", "expired": []},
    }
    table = cli._format_verify_table(payload)
    assert "active, until 2027-01-08" not in table

    assert verify._is_boilerplate_child(
        "https://blog.event-us.kr/eventus-solution",
        "https://event-us.kr/gdgseoul/event/140782",
        "Seoul hackathon",
    )
    assert _extract_quantitative_snippets("202024% and 99.5% and 250%") == ["99.5%", "250%"]

    padding = "<!-- pad -->" * 9000
    gh_html = (
        f"<html><head><title>acme/repo</title></head><body>{padding}"
        "<main>"
        "<table><tr><td>Name</td><td>Last commit message</td><td>.devcontainer</td></tr></table>"
        '<article class="markdown-body entry-content">'
        "<h1>acme/repo</h1>"
        "<p>Real README summary describing fast parallel web verification and evidence tables "
        "for AI coding agents without API keys or Docker dependencies.</p>"
        "</article>"
        "</main></body></html>"
    )
    assert len(gh_html) > 96 * 1024
    _, text, _ = extract_title_and_text(gh_html, "https://github.com/acme/repo")
    assert "Real README summary" in text
    assert ".devcontainer" not in text


async def test_universal_schema_org_post_chrome_links_and_anchor_gating(monkeypatch):
    from prism_search import cli
    from prism_search.fetcher import parse_html_to_document
    from prism_search.regions import load_region_pack

    region = load_region_pack("us")
    prod_html = (
        "<html><head><title>Widget Pro</title>"
        '<script type="application/ld+json">'
        '{"@context":"https://schema.org","@type":"Product","name":"Widget Pro",'
        '"offers":{"@type":"Offer","price":49,"priceCurrency":"USD","availability":"https://schema.org/InStock"},'
        '"aggregateRating":{"@type":"AggregateRating","ratingValue":4.7,"reviewCount":88}}'
        "</script></head>"
        "<body><main><article><p>Widget Pro cloud pricing and specs.</p></article></main></body></html>"
    )
    prod_doc = parse_html_to_document(
        url="https://shop.example/widget",
        final_url="https://shop.example/widget",
        html=prod_html,
        region=region,
    )
    assert prod_doc.signals.structured_facts["schema_type"] == "Product"
    assert prod_doc.signals.structured_facts["price"] == 49
    assert prod_doc.signals.structured_facts["currency"] == "USD"
    assert prod_doc.signals.structured_facts["availability"] == "InStock"
    assert prod_doc.signals.structured_facts["rating"] == 4.7
    assert prod_doc.signals.structured_facts["review_count"] == 88

    local_html = (
        "<html><head><title>Cafe</title>"
        '<script type="application/ld+json">'
        '{"@type":["LocalBusiness","SoftwareApplication"],"softwareVersion":"3.1.0",'
        '"location":{"@type":"Place","name":"Seoul Center"}}'
        "</script></head><body><main><p>Cafe software terminal.</p></main></body></html>"
    )
    local_doc = parse_html_to_document(
        url="https://cafe.example/pos",
        final_url="https://cafe.example/pos",
        html=local_html,
        region=region,
    )
    assert local_doc.signals.structured_facts["software_version"] == "3.1.0"
    assert local_doc.signals.structured_facts["location"] == "Seoul Center"

    cell = cli._verify_links_cell(
        {
            "source_facts": {},
            "signals": {
                "structured_facts": prod_doc.signals.structured_facts,
                "outbound_links": {},
            },
        }
    )
    assert "USD 49" in cell and "InStock" in cell and "4.7★ (88)" in cell

    # Post-chrome link extraction & goal-gated 2-hop:
    _patch_offline_fetch(monkeypatch)
    tax_hub = "https://tax.example/hub"
    tax_good = "https://target.example/tax"
    tax_bad_body = "https://other.example/app"
    footer_map = "https://any-random-site.example/map"
    hub_html = (
        "<html><head><title>Tax Hub</title></head><body>"
        "<main><article><p>2026 capital gains tax exemption overview.</p>"
        f'<a href="{tax_good}">2026 capital gains tax exemption guide</a>'
        f'<a href="{tax_bad_body}">Download our mobile app</a>'
        '<a href="https://ref1.example/a">Item 1</a>'
        '<a href="https://ref2.example/b">Item 2</a>'
        '<a href="https://ref3.example/c">Item 3</a>'
        '<a href="https://ref4.example/d">Item 4</a>'
        "</article></main>"
        f'<footer><a href="{footer_map}">Map</a></footer>'
        "</body></html>"
    )
    pages = {
        tax_hub: hub_html,
        tax_good: _page("Tax Guide", "<p>2026 capital gains tax exemption thresholds.</p>"),
        tax_bad_body: _page("App", "<p>Mobile app.</p>"),
        footer_map: _page("Map", "<p>Directions.</p>"),
    }
    parsed_hub = parse_html_to_document(
        url=tax_hub, final_url=tax_hub, html=hub_html, region=region
    )
    assert footer_map not in parsed_hub.signals.outbound_links.external_editorial
    assert tax_good in parsed_hub.signals.outbound_links.external_editorial

    with PrismStore(ephemeral=True) as store:
        embedder = PrismEmbedder(force_lexical=True)
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda r: httpx.Response(
                    200, text=pages[str(r.url)], headers={"content-type": "text/html"}
                )
            )
        ) as client:
            env = await verify.verify_urls(
                [tax_hub],
                store=store,
                embedder=embedder,
                goal="2026 capital gains tax exemption",
                expand_hubs=True,
                enrich_facts=False,
                client=client,
            )
            urls = {r.final_url for r in env.results}
            assert tax_good in urls
            assert tax_bad_body not in urls
            assert footer_map not in urls


async def test_verify_urls_blocks_short_token_host_collision_keeps_brand_host(monkeypatch):
    _patch_offline_fetch(monkeypatch)
    hub_url = "https://hub.example/ev"
    noisy_host = "https://random-ev-05.example.net/promo-app"
    brand_host = "https://stripe.com/"
    anchor_match = "https://detail.example.net/spec"
    hub_html = (
        "<html><head><title>EV Hub</title></head><body><main><article>"
        "<p>NACS J3400 EV charging standard voltage limit and stripe billing docs.</p>"
        f'<a href="{noisy_host}">Install browser widget</a>'
        f'<a href="{brand_host}">Official website</a>'
        f'<a href="{anchor_match}">EV charging voltage guide</a>'
        '<a href="https://r1.example/1">Ref 1</a>'
        '<a href="https://r2.example/2">Ref 2</a>'
        '<a href="https://r3.example/3">Ref 3</a>'
        "</article></main></body></html>"
    )
    pages = {
        hub_url: hub_html,
        noisy_host: _page("App", "<p>Promo app widget.</p>"),
        brand_host: _page("Stripe", "<p>Stripe developer platform.</p>"),
        anchor_match: _page("Charging Guide", "<p>NACS J3400 EV charging up to 1000V.</p>"),
    }
    with PrismStore(ephemeral=True) as store:
        embedder = PrismEmbedder(force_lexical=True)
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda r: httpx.Response(
                    200, text=pages[str(r.url)], headers={"content-type": "text/html"}
                )
            )
        ) as client:
            env = await verify.verify_urls(
                [hub_url],
                store=store,
                embedder=embedder,
                goal="NACS J3400 EV charging voltage limit stripe",
                expand_hubs=True,
                enrich_facts=False,
                client=client,
            )
    urls = {r.final_url for r in env.results}
    assert noisy_host not in urls
    assert anchor_match in urls
    assert brand_host in urls


async def test_verify_urls_preserves_redirect_final_url_on_errors_and_api_promotion(monkeypatch):
    _patch_offline_fetch(monkeypatch)
    redir_spa = "https://redirect.example/abc"
    final_spa = "https://spa.example/app"
    redir_npm = "https://redirect.example/npm-zod"
    final_npm = "https://www.npmjs.com/package/zod"

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == redir_spa:
            return httpx.Response(302, headers={"location": final_spa})
        if url == final_spa:
            return httpx.Response(
                200,
                text="<html><head><title>App</title></head><body><div id='root'></div><script src='/a.js'></script></body></html>",
                headers={"content-type": "text/html"},
            )
        if url == redir_npm:
            return httpx.Response(302, headers={"location": final_npm})
        if url == final_npm:
            return httpx.Response(403, text="Forbidden", headers={"content-type": "text/html"})
        if url == "https://registry.npmjs.org/zod/latest":
            return httpx.Response(200, json={"name": "zod", "version": "3.24.2", "license": "MIT"})
        return httpx.Response(404)

    with PrismStore(ephemeral=True) as store:
        embedder = PrismEmbedder(force_lexical=True)
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            env = await verify.verify_urls(
                [redir_spa, redir_npm],
                store=store,
                embedder=embedder,
                goal="zod typescript schema validation",
                expand_hubs=False,
                client=client,
            )
    assert {row["url"] for row in env.next_hops["needs_browser"]} == {final_spa, final_npm}
    assert env.coverage.pages_rejected_wall == 1
    assert [r.final_url for r in env.results] == [final_npm]
    assert env.results[0].provider == "verify_api"
    assert env.results[0].source_facts["latest_version"] == "3.24.2"


async def test_verify_urls_dedups_trailing_slash_filters_github_tree_blob_and_weak_2hop_wall(
    monkeypatch,
):
    _patch_offline_fetch(monkeypatch)
    gh_repo = "https://github.com/acme/fastweb"
    pypi_slash = "https://pypi.org/project/fastweb/"
    pypi_noslash = "https://pypi.org/project/fastweb"
    tree_noise = f"{gh_repo}/tree/master/docs"
    blob_noise = f"{gh_repo}/blob/master/.python-version"
    blob_changelog = f"{gh_repo}/blob/master/CHANGELOG.md"
    weak_wall = "https://social.example/posts/user-python-testimonial"

    gh_html = (
        "<html><head><title>acme/fastweb</title></head><body><main><article>"
        "<p>fastweb web framework release notes python 3.14 support.</p>"
        f'<a href="{pypi_noslash}">PyPI fastweb</a>'
        f'<a href="{tree_noise}">fastweb tree docs</a>'
        f'<a href="{blob_noise}">fastweb .python-version</a>'
        f'<a href="{blob_changelog}">fastweb release changelog</a>'
        f'<a href="{weak_wall}">User testimonial post</a>'
        '<a href="https://r1.example/1">Ref 1</a>'
        '<a href="https://r2.example/2">Ref 2</a>'
        "</article></main></body></html>"
    )
    pages = {
        gh_repo: gh_html,
        pypi_slash: _page("fastweb PyPI", "<p>fastweb python 3.14 package index release.</p>"),
        tree_noise: _page("docs tree", "<p>Directory listing</p>"),
        blob_noise: _page(".python-version", "<p>3.12</p>"),
        blob_changelog: _page("CHANGELOG", "<p>fastweb 1.0 changelog python 3.14 support.</p>"),
    }

    fetched: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        fetched.append(url)
        if url == weak_wall:
            return httpx.Response(
                403, text="Sign in required", headers={"content-type": "text/html"}
            )
        if url in pages:
            return httpx.Response(200, text=pages[url], headers={"content-type": "text/html"})
        return httpx.Response(404)

    with PrismStore(ephemeral=True) as store:
        embedder = PrismEmbedder(force_lexical=True)
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            env = await verify.verify_urls(
                [gh_repo, pypi_slash],
                store=store,
                embedder=embedder,
                goal="fastweb latest version python 3.14 release",
                expand_hubs=True,
                enrich_facts=False,
                client=client,
            )
    assert pypi_noslash not in fetched
    assert tree_noise not in fetched
    assert blob_noise not in fetched
    assert blob_changelog in {r.final_url for r in env.results}
    assert env.next_hops["needs_browser"] == [
        {
            "url": weak_wall,
            "hop": 1,
            "discovered_from": gh_repo,
            "code": "LOGIN_WALL",
            "priority": "low",
            "hint": "The site blocked an anonymous fetch. Use another source, or open the URL with a browser tool you have if the answer depends on it.",
        }
    ]


async def test_verify_urls_skips_github_pull_commit_noise_from_changelog(monkeypatch):
    _patch_offline_fetch(monkeypatch)
    changelog = "https://docs.example/release-notes/"
    pr_link = "https://github.com/acme/proj/pull/1234"
    commit_link = "https://github.com/acme/proj/commit/abcdef123456"
    guide_link = "https://docs.example/migration-guide"
    changelog_html = (
        "<html><head><title>Release Notes</title></head><body><main><article>"
        "<p>proj 2.0 release notes Python 3.14 compatibility and migration.</p>"
        f'<a href="{pr_link}">proj Python 3.14 update #1234</a>'
        f'<a href="{commit_link}">proj commit abcdef</a>'
        f'<a href="{guide_link}">proj Python 3.14 migration guide</a>'
        '<a href="https://r1.example/1">Ref 1</a>'
        '<a href="https://r2.example/2">Ref 2</a>'
        "</article></main></body></html>"
    )
    pages = {
        changelog: changelog_html,
        pr_link: _page("PR #1234", "<p>PR discussion.</p>"),
        commit_link: _page("Commit", "<p>Commit diff.</p>"),
        guide_link: _page("Migration Guide", "<p>proj Python 3.14 migration notes.</p>"),
    }
    with PrismStore(ephemeral=True) as store:
        embedder = PrismEmbedder(force_lexical=True)
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda r: httpx.Response(
                    200, text=pages[str(r.url)], headers={"content-type": "text/html"}
                )
            )
        ) as client:
            env = await verify.verify_urls(
                [changelog],
                store=store,
                embedder=embedder,
                goal="proj latest version Python 3.14 release",
                expand_hubs=True,
                enrich_facts=False,
                client=client,
            )
            pr_env = await verify.verify_urls(
                [changelog],
                store=store,
                embedder=embedder,
                goal="proj pull request Python 3.14",
                expand_hubs=True,
                enrich_facts=False,
                client=client,
            )
    urls = {r.final_url for r in env.results}
    assert guide_link in urls
    assert pr_link not in urls
    assert commit_link not in urls
    assert pr_link in {r.final_url for r in pr_env.results}


async def test_verify_urls_handles_malformed_ipv6_url_cleanly() -> None:
    with PrismStore(ephemeral=True) as store:
        embedder = PrismEmbedder(force_lexical=True)
        env = await verify.verify_urls(
            ["https://user:private-value@[::1?token=private-value"],
            store=store,
            embedder=embedder,
            expand_hubs=False,
        )
    assert env.ok is True
    assert env.results == []
    assert env.next_hops["failed"][0]["code"] == "BAD_INPUT"
    assert "private-value" not in env.model_dump_json()


async def test_verify_reports_redirects_without_claiming_conflicts(monkeypatch):
    _patch_offline_fetch(monkeypatch)
    from prism_search import cli

    old_brand = "https://old-brand.example/pricing"
    new_brand = "https://acquirer.example/pricing"
    blog_post = "https://review-blog.example/post"
    pypi_pkg = "https://pypi.org/project/demotool/"
    wrapper_url = "https://vertexaisearch.cloud.google.com/grounding-api-redirect/wrap1"
    old_window = "https://old-notice.example/2024"
    active_window = "https://city.example/2026-event"

    pages = {
        old_brand: (302, new_brand),
        new_brand: (
            200,
            _page(
                "Acquirer Pricing",
                "<p>Demotool Pro plan costs $20/mo with Python 3.14 support. "
                "demotool 0.165.1 is required. | Header | |---| Details |</p>"
                + " <!-- pad --> "
                * 400,
            ),
        ),
        blog_post: (
            200,
            _page(
                "Review Blog",
                "<p>Demotool Pro cost $15/mo earlier. Upgrade from demotool 0.118.3.</p>",
            ),
        ),
        active_window: (
            200,
            _page(
                "City Event 2026",
                "<p>Registration open 2026-12-01 ~ 2027-02-01 for demotool summit.</p>",
            ),
        ),
        old_window: (
            200,
            _page(
                "Old Notice",
                "<p>Demotool summit registration period 2024-01-01 ~ 2024-02-01 closed.</p>",
            ),
        ),
        wrapper_url: (302, active_window),
    }

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == "https://pypi.org/pypi/demotool/json":
            return httpx.Response(
                200,
                json={"info": {"name": "demotool", "version": "0.165.1"}, "urls": []},
            )
        if url == pypi_pkg:
            return httpx.Response(
                200,
                text=_page("demotool PyPI", "<p>demotool package index release.</p>"),
                headers={"content-type": "text/html"},
            )
        status, val = pages.get(url, (404, "not found"))
        if status == 302:
            return httpx.Response(302, headers={"location": val})
        return httpx.Response(status, text=val, headers={"content-type": "text/html"})

    with PrismStore(ephemeral=True) as store:
        embedder = PrismEmbedder(force_lexical=True)
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            env = await verify.verify_urls(
                [old_brand, blog_post, pypi_pkg, wrapper_url, old_window],
                store=store,
                embedder=embedder,
                goal="demotool pricing latest version summit",
                temporality="live_window",
                must_be_active=True,
                expand_hubs=False,
                client=client,
            )
    dumped = env.model_dump(mode="json")
    assert dumped["next_hops"]["raw_html_bytes"] > 4096
    assert dumped["next_hops"]["redirects"] == [
        {
            "from_url": old_brand,
            "to_url": new_brand,
            "from_domain": "old-brand.example",
            "to_domain": "acquirer.example",
        }
    ]
    assert not dumped["next_hops"]["conflicts"]
    table = cli._format_verify_table(dumped)
    assert "KB HTML →" in table
    assert "Redirects (1):" in table
    assert "Conflicts (" not in table
    assert "|---|" not in table.splitlines()[4:]  # separator row is line index 3 only
    assert cli._clean_table_excerpt("| Col A | |---| Value B |") == "Col A Value B"


async def test_verify_api_preserves_scope_and_expiration(monkeypatch):
    _patch_offline_fetch(monkeypatch)
    old = "https://pypi.org/project/old-package/"
    redirect = "https://allowed.example/code"
    excluded = "https://www.npmjs.com/package/sample"
    private = "https://github.com/acme/private"
    observed_requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        observed_requests.append(url)
        if url == redirect:
            return httpx.Response(302, headers={"location": excluded})
        if url == "https://api.github.com/repos/acme/private":
            return httpx.Response(200, json={"private": True, "stargazers_count": 42})
        if url == "https://pypi.org/pypi/old-package/json":
            return httpx.Response(
                200,
                json={
                    "info": {"name": "old-package", "version": "1.0"},
                    "urls": [{"upload_time_iso_8601": "2020-01-01T00:00:00Z"}],
                },
            )
        return httpx.Response(429)

    with PrismStore(ephemeral=True) as store:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            env = await verify.verify_urls(
                [old, redirect, excluded, private],
                store=store,
                exclude_domains=["npmjs.com"],
                expand_hubs=False,
                must_be_active=True,
                freshness_days=30,
                embedder=PrismEmbedder(force_lexical=True),
                client=client,
            )
        assert env.results == []
        assert env.next_hops["expired"][0]["url"] == old
        assert any(
            row["url"] == old and row["code"] == "RATE_LIMITED" for row in env.next_hops["failed"]
        )
        assert sum(row["code"] == "EXCLUDED_DOMAIN" for row in env.next_hops["failed"]) == 2
        assert not any("registry.npmjs.org" in url for url in observed_requests)
        assert store.get_cached_document(old) is None


async def test_structured_event_dates_survive_cache_reuse(monkeypatch):
    import datetime as dt

    from prism_search.contracts import SearchHit
    from prism_search.regions import load_region_pack

    _patch_offline_fetch(monkeypatch)
    region = load_region_pack("global")
    today = dt.date.fromisoformat(region.now_context().iso_date)
    start = (today - dt.timedelta(days=5)).isoformat()
    end = (today + dt.timedelta(days=10)).isoformat()
    url = "https://museum.example/exhibition"
    schema = json.dumps(
        {
            "@context": "https://schema.org",
            "@type": "ExhibitionEvent",
            "startDate": start,
            "endDate": end,
        }
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            text=_page(
                "Design Exhibition",
                f'<script type="application/ld+json">{schema}</script>'
                "<p>View the museum collection during our special exhibition.</p>",
            ),
            headers={"content-type": "text/html"},
        )

    with PrismStore(ephemeral=True) as store:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            first, cached = await frontier.retrieve_document(
                SearchHit(url=url, provider="test"), store=store, region=region, client=client
            )
            assert not cached
            second, cached = await frontier.retrieve_document(
                SearchHit(url=url, provider="test"), store=store, region=region, client=client
            )
        assert cached
        assert first.temporal.start_date == start
        assert first.temporal.end_date == end
        assert second.temporal == first.temporal


async def test_verify_response_keeps_few_links_and_evidence_keeps_all(monkeypatch):
    _patch_offline_fetch(monkeypatch)
    url = "https://docs.example.org/guide"
    links = "".join(
        f'<p><a href="https://news{i}.example.net/story-{i}">Story number {i} about the guide</a></p>'
        for i in range(40)
    )
    body = "<p>The guide covers release 2.4 and its configuration options.</p>" + links

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=_page("Release 2.4 guide", body))

    with PrismStore(ephemeral=True) as store:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            result = await verify.verify_urls(
                [url],
                store=store,
                embedder=PrismEmbedder(force_lexical=True),
                goal="release 2.4 configuration guide",
                expand_hubs=False,
                enrich_facts=False,
                client=client,
            )
        retained = store.get_evidence(result.evidence_id)

    signals = result.results[0].signals
    assert signals.link_anchors == {}
    assert all(len(v) <= 3 for v in signals.outbound_links.model_dump().values())
    assert signals.outbound_links.external_editorial
    assert signals.hub_outbound_count >= 40
    kept = retained["payload"]["results"][0]["signals"]
    assert len(kept["outbound_links"]["external_editorial"]) > 3
    assert kept["link_anchors"]
