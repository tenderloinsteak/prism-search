"""Keyless search provider registry and exports."""

from __future__ import annotations

import os

import httpx

from prism_search.providers.base import (
    ProviderQuery,
    ProviderResult,
    SearchProvider,
    run_providers_quorum,
    select_providers_for_axes,
)
from prism_search.providers.bing import BingWebProvider
from prism_search.providers.bing_news import BingNewsRssProvider
from prism_search.providers.community import (
    GitHubSearchProvider,
    HackerNewsProvider,
    StackExchangeProvider,
)
from prism_search.providers.ddg import DuckDuckGoReserveProvider
from prism_search.providers.gnews import GoogleNewsRssProvider
from prism_search.providers.naver import NaverViewProvider, NaverWebProvider
from prism_search.providers.registry import PackageRegistryProvider
from prism_search.providers.research import (
    ArxivProvider,
    CrossrefProvider,
    OpenAlexProvider,
    PubMedProvider,
)
from prism_search.providers.searxng import SearxngProvider
from prism_search.providers.wikidata import WikidataProvider
from prism_search.providers.wikipedia import WikipediaProvider
from prism_search.providers.yahoo_jp import YahooJapanWebProvider


def build_phase1_providers(
    client: httpx.AsyncClient | None = None,
) -> dict[str, SearchProvider]:
    """Instantiate all 6 Phase 1 keyless providers keyed by provider name."""
    providers: list[SearchProvider] = [
        NaverWebProvider(client=client),
        NaverViewProvider(client=client),
        GoogleNewsRssProvider(client=client),
        BingWebProvider(client=client),
        WikipediaProvider(client=client),
        WikidataProvider(client=client),
    ]
    return {provider.name: provider for provider in providers}


def build_providers(client: httpx.AsyncClient | None = None) -> dict[str, SearchProvider]:
    """Instantiate the full keyless registry, including the optional reserve source."""
    providers = build_phase1_providers(client)
    for cls in (
        BingNewsRssProvider,
        HackerNewsProvider,
        StackExchangeProvider,
        GitHubSearchProvider,
        OpenAlexProvider,
        CrossrefProvider,
        PubMedProvider,
        ArxivProvider,
        DuckDuckGoReserveProvider,
        YahooJapanWebProvider,
        PackageRegistryProvider,
    ):
        provider = cls(client=client)
        providers[provider.name] = provider
    if base_url := os.environ.get("PRISM_SEARXNG_URL", "").strip():
        providers[SearxngProvider.name] = SearxngProvider(base_url, client)
    for name in disabled_sources():
        providers.pop(name, None)
    return providers


def disabled_sources() -> set[str]:
    """Source names switched off with ``PRISM_DISABLED_SOURCES`` (comma or space separated).

    Lets an operator turn off any built-in source, for example one whose site terms they do not
    want to rely on, without touching Region Packs.
    """
    raw = os.environ.get("PRISM_DISABLED_SOURCES", "")
    return {part.strip() for part in raw.replace(",", " ").split() if part.strip()}


__all__ = [
    "ArxivProvider",
    "CrossrefProvider",
    "DuckDuckGoReserveProvider",
    "GitHubSearchProvider",
    "HackerNewsProvider",
    "OpenAlexProvider",
    "PackageRegistryProvider",
    "PubMedProvider",
    "StackExchangeProvider",
    "build_providers",
    "BingNewsRssProvider",
    "BingWebProvider",
    "GoogleNewsRssProvider",
    "NaverViewProvider",
    "NaverWebProvider",
    "ProviderQuery",
    "ProviderResult",
    "SearchProvider",
    "WikidataProvider",
    "WikipediaProvider",
    "YahooJapanWebProvider",
    "build_phase1_providers",
    "disabled_sources",
    "run_providers_quorum",
    "select_providers_for_axes",
]
