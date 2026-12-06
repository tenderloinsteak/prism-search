"""Public APIs need a contact URL in the client User-Agent (Wikimedia answers HTTP 403 without one)."""

import re

from prism_search import CLIENT_USER_AGENT, __version__
from prism_search.providers import build_providers, wikidata, wikipedia
from prism_search.providers._endpoint import EndpointProvider

POLICY = re.compile(r"^prism-search/(?P<version>\S+) \((?P<contact>https://\S+)\)")


def test_client_user_agent_names_version_and_contact_url():
    match = POLICY.match(CLIENT_USER_AGENT)
    assert match and match["version"] == __version__


def test_wikimedia_providers_send_the_client_user_agent():
    for module in (wikipedia, wikidata):
        assert module._WIKIMEDIA_HEADERS["User-Agent"] == CLIENT_USER_AGENT


def test_endpoint_providers_send_the_client_user_agent():
    endpoints = [p for p in build_providers().values() if isinstance(p, EndpointProvider)]
    assert endpoints
    for provider in endpoints:
        assert provider.request_headers()["User-Agent"] == CLIENT_USER_AGENT
