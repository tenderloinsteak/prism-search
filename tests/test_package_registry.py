"""Package registries as the primary record for versioned goals (offline)."""

from __future__ import annotations

import asyncio
import json

import httpx

from prism_search.contracts import Authority, DiscoveryMode, Temporality
from prism_search.pipelines.frontier import _is_front_page
from prism_search.providers import build_providers, select_providers_for_axes
from prism_search.providers.base import ProviderQuery
from prism_search.providers.community import GitHubSearchProvider
from prism_search.providers.registry import PackageRegistryProvider, candidate_names
from prism_search.regions import load_region_pack


def test_candidate_names_follow_token_shape_not_vocabulary() -> None:
    assert candidate_names("httpx latest release version") == ["httpx"]
    assert candidate_names("httpx 최신 버전") == ["httpx"]
    assert candidate_names("serde_json latest version") == ["serde_json"]
    assert candidate_names("@tanstack/react-query v5 breaking changes") == ["@tanstack/react-query"]
    assert candidate_names("what changed in React 19 useEffect")[:2] == ["useeffect", "react"]
    assert "httpx" in candidate_names("httpx.AsyncClient(follow_redirects=True) 처음 생긴 버전")
    assert candidate_names("2026 12 31") == []


def _transport() -> httpx.MockTransport:
    pypi = {
        "info": {
            "name": "httpx",
            "version": "0.29.0",
            "summary": "The next generation HTTP client.",
            "project_urls": {
                "Changelog": "https://github.com/encode/httpx/blob/master/CHANGELOG.md",
                "Source": "https://github.com/encode/httpx",
            },
        },
        "urls": [{"upload_time_iso_8601": "2026-11-26T15:58:35Z"}],
    }
    gem = {
        "name": "httpx",
        "version": "1.9.2",
        "version_created_at": "2026-11-25T10:00:00Z",
        "info": "HTTPX, to the future, and beyond",
        "source_code_uri": "https://gitlab.com/os85/httpx",
    }

    def handler(request: httpx.Request) -> httpx.Response:
        host, path = request.url.host, request.url.path
        if host == "pypi.org" and path == "/pypi/httpx/json":
            return httpx.Response(200, json=pypi)
        if host == "rubygems.org" and path == "/api/v1/gems/httpx.json":
            return httpx.Response(200, content=json.dumps(gem).encode())
        return httpx.Response(404)

    return httpx.MockTransport(handler)


def test_registry_hits_carry_observed_release_facts() -> None:
    async def run():
        async with httpx.AsyncClient(transport=_transport()) as client:
            provider = PackageRegistryProvider(client=client)
            pq = ProviderQuery(query="httpx latest version", region=load_region_pack(), langs=[])
            return await provider.search(pq)

    result = asyncio.run(run())
    urls = [h.url for h in result.hits]
    assert "https://pypi.org/project/httpx/" in urls
    assert "https://github.com/encode/httpx/blob/master/CHANGELOG.md" in urls
    assert "https://github.com/encode/httpx/releases" in urls
    assert "https://rubygems.org/gems/httpx/versions" in urls
    pypi_hit = next(h for h in result.hits if h.url.startswith("https://pypi.org"))
    assert pypi_hit.extra["facts"] == {
        "registry": "PyPI",
        "package": "httpx",
        "latest_version": "0.29.0",
        "released_at": "2026-11-26",
        "source": "https://github.com/encode/httpx",
    }
    # Registries are interleaved, so the second ecosystem appears near the top.
    assert any("rubygems" in u for u in urls[:3])


def test_versioned_goals_route_to_registries_not_papers() -> None:
    names = set(build_providers())
    for code in ("kr", "jp", "us", "eu", "global"):
        order = select_providers_for_axes(
            load_region_pack(code),
            temporality=Temporality.VERSIONED,
            authority=Authority.BALANCED,
            discovery_mode=DiscoveryMode.KNOWN_VOCAB,
            available_names=names,
        )
        assert order[0] == "package_registry", code
        assert not {"arxiv", "openalex", "crossref", "pubmed"} & set(order), code


def test_github_hits_report_stars_activity_and_license() -> None:
    body = json.dumps(
        {
            "items": [
                {
                    "html_url": "https://github.com/searxng/searxng",
                    "full_name": "searxng/searxng",
                    "description": "Privacy-respecting metasearch engine",
                    "created_at": "2021-04-01T00:00:00Z",
                    "pushed_at": "2026-12-03T08:00:00Z",
                    "stargazers_count": 21000,
                    "license": {"spdx_id": "AGPL-3.0"},
                    "archived": False,
                    "private": False,
                },
                {
                    "html_url": "https://github.com/acme/private",
                    "full_name": "acme/private",
                    "private": True,
                },
            ]
        }
    ).encode()
    pq = ProviderQuery(query="metasearch", region=load_region_pack(), langs=[])
    hits = GitHubSearchProvider().parse(body, pq).hits
    assert len(hits) == 1
    hit = hits[0]
    assert hit.extra["facts"] == {
        "stars": 21000,
        "last_push": "2026-12-03",
        "license": "AGPL-3.0",
    }


def test_front_page_detection() -> None:
    assert _is_front_page("https://linkareer.com/")
    assert _is_front_page("https://roamseoul.com/ko/")
    assert not _is_front_page("https://roamseoul.com/ko/events/")
    assert not _is_front_page("https://devevent.app/events")


def test_subject_first_plain_word_is_kept_with_identifiers() -> None:
    assert candidate_names("httpx AsyncClient follow_redirects 처음 추가된 버전")[0] == "httpx"
    # A query opening with a stopword adds no plain word.
    assert candidate_names("what changed in React 19 useEffect") == ["useeffect", "react"]


def test_trace_first_version_reads_changelog_sections() -> None:
    from prism_search.providers.registry import code_terms, trace_first_version

    changelog = "\n".join(
        [
            "Changelog",
            "0.22.0 (1st March, 2022)",
            "Fixed follow_redirects with HTTP/2.",
            "0.21.0 (1st Jan, 2022)",
            "Added Client.stream timeout.",
            "0.20.0 (13th October, 2021)",
            "The allow_redirects flag is now follow_redirects and defaults to False.",
            "0.19.0 (1st Sept, 2021)",
            "Initial notes.",
        ]
    )
    terms = code_terms("httpx AsyncClient follow_redirects 처음 생긴 버전")
    assert terms == ["AsyncClient", "follow_redirects"]
    trace = trace_first_version(changelog, terms)
    assert trace == {"follow_redirects": "first under 0.20.0 (2 of 4 listed versions mention it)"}
    # Pages without a version list give nothing.
    assert trace_first_version("follow_redirects is a flag. See 1.2.3.", terms) == {}


def test_trace_warns_when_first_mention_is_the_oldest_listed() -> None:
    from prism_search.providers.registry import trace_first_version

    text = "v2.1.0\nuses fooBar\nv2.0.0\nnothing\nv1.0.0\nadds fooBar"
    assert "may be older" in trace_first_version(text, ["fooBar"])["fooBar"]


async def test_registry_respects_an_explicit_ecosystem_prefix() -> None:
    async with httpx.AsyncClient(transport=_transport()) as client:
        result = await PackageRegistryProvider(client=client).search(
            ProviderQuery(
                query="Python httpx latest release and license",
                region=load_region_pack(),
                langs=[],
            )
        )
    assert any(hit.url == "https://pypi.org/project/httpx/" for hit in result.hits)
    assert {hit.extra["facts"]["registry"] for hit in result.hits} == {"PyPI"}
