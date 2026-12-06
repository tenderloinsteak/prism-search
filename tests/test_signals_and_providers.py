"""Comprehensive offline tests for Phase 1 universal signals and 6 keyless providers."""

from __future__ import annotations

import base64

import httpx
import pytest

from prism_search.contracts import ErrorCode, PrismError, SourceClass
from prism_search.providers import (
    BingWebProvider,
    GoogleNewsRssProvider,
    NaverViewProvider,
    NaverWebProvider,
    ProviderQuery,
    SearchProvider,
    WikidataProvider,
    WikipediaProvider,
    build_phase1_providers,
    run_providers_quorum,
)
from prism_search.providers.bing import parse_bing_html, unwrap_bing_url
from prism_search.providers.gnews import parse_gnews_rss
from prism_search.providers.naver import parse_naver_html, parse_naver_openapi_json
from prism_search.providers.wikidata import parse_wikidata_response
from prism_search.providers.wikipedia import parse_wikipedia_response
from prism_search.regions import load_region_pack
from prism_search.signals import extract_document_signals, extract_emergent_phrases

# ---------------------------------------------------------------------------
# Universal Document Signals Tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("url", "region_code", "expected"),
    [
        ("https://www.seoul.go.kr/news/notice", "kr", SourceClass.OFFICIAL_OR_GOV),
        ("https://www.kisa.or.kr/notice/1", "kr", SourceClass.OFFICIAL_OR_GOV),
        ("https://www.nist.gov/ai", "us", SourceClass.OFFICIAL_OR_GOV),
        ("https://web.mit.edu/research", "us", SourceClass.OFFICIAL_OR_GOV),
        ("https://www.mhlw.go.jp/stf/index.html", "jp", SourceClass.OFFICIAL_OR_GOV),
        ("https://commission.europa.eu/strategy", "eu", SourceClass.OFFICIAL_OR_GOV),
        ("https://ko.wikipedia.org/wiki/인공지능", "kr", SourceClass.DOCS_OR_WIKI),
        ("https://en.wikipedia.org/wiki/Search_engine", "global", SourceClass.DOCS_OR_WIKI),
        ("https://www.wikidata.org/wiki/Q11660", "global", SourceClass.DOCS_OR_WIKI),
        ("https://docs.python.org/3/library/re.html", "global", SourceClass.DOCS_OR_WIKI),
        ("https://httpx.readthedocs.io/en/latest/", "us", SourceClass.DOCS_OR_WIKI),
        ("https://arxiv.org/abs/2401.12345", "global", SourceClass.ACADEMIC),
        ("https://openalex.org/works/W123", "global", SourceClass.ACADEMIC),
        ("https://doi.org/10.1145/123456", "global", SourceClass.ACADEMIC),
        ("https://www.nature.com/articles/s41586", "us", SourceClass.ACADEMIC),
        ("https://ieeexplore.ieee.org/document/999", "global", SourceClass.ACADEMIC),
        ("https://dl.acm.org/doi/10.1145/999", "global", SourceClass.ACADEMIC),
        ("https://pubmed.ncbi.nlm.nih.gov/12345678/", "us", SourceClass.ACADEMIC),
        ("https://github.com/astral-sh/uv", "us", SourceClass.CODE_FORGE),
        ("https://gitlab.com/org/project", "us", SourceClass.CODE_FORGE),
        ("https://huggingface.co/intfloat/multilingual-e5-small", "us", SourceClass.CODE_FORGE),
        ("https://pypi.org/project/httpx/", "global", SourceClass.CODE_FORGE),
        ("https://www.npmjs.com/package/mcp", "us", SourceClass.CODE_FORGE),
        ("https://news.google.com/articles/CBMi", "us", SourceClass.NEWS_RSS),
        ("https://www.reuters.com/technology/ai", "us", SourceClass.NEWS_RSS),
        ("https://www.yna.co.kr/view/AKR202612030001", "kr", SourceClass.NEWS_RSS),
        ("https://www.bbc.co.uk/news/technology-123", "eu", SourceClass.NEWS_RSS),
        ("https://news.ycombinator.com/item?id=123", "us", SourceClass.COMMUNITY_OR_FORUM),
        ("https://stackoverflow.com/questions/123", "us", SourceClass.COMMUNITY_OR_FORUM),
        ("https://math.stackexchange.com/questions/123", "us", SourceClass.COMMUNITY_OR_FORUM),
        ("https://www.reddit.com/r/LocalLLaMA/", "us", SourceClass.COMMUNITY_OR_FORUM),
        ("https://cafe.naver.com/mycafe/123", "kr", SourceClass.COMMUNITY_OR_FORUM),
        ("https://www.clien.net/service/board/park/1", "kr", SourceClass.COMMUNITY_OR_FORUM),
        ("https://gall.dcinside.com/board/view/?id=ai", "kr", SourceClass.COMMUNITY_OR_FORUM),
        ("https://www.v2ex.com/t/100000", "global", SourceClass.COMMUNITY_OR_FORUM),
        ("https://qiita.com/user/items/abc", "jp", SourceClass.COMMUNITY_OR_FORUM),
        ("https://zenn.dev/user/articles/xyz", "jp", SourceClass.COMMUNITY_OR_FORUM),
        ("https://blog.naver.com/tester/223344", "kr", SourceClass.PERSONAL_BLOG),
        ("https://m.blog.naver.com/tester/223344", "kr", SourceClass.PERSONAL_BLOG),
        ("https://devlog.tistory.com/42", "kr", SourceClass.PERSONAL_BLOG),
        ("https://velog.io/@dev/post", "kr", SourceClass.PERSONAL_BLOG),
        ("https://medium.com/@author/story", "us", SourceClass.PERSONAL_BLOG),
        ("https://newsletter.substack.com/p/issue-1", "us", SourceClass.PERSONAL_BLOG),
        ("https://brunch.co.kr/@writer/10", "kr", SourceClass.PERSONAL_BLOG),
        ("https://example.com/article", "us", SourceClass.GENERAL_WEB),
    ],
)
def test_source_class_classification(
    url: str,
    region_code: str,
    expected: SourceClass,
) -> None:
    region = load_region_pack(region_code)
    sig = extract_document_signals(
        url, "<html><body><p>hello</p></body></html>", "hello", region=region
    )
    assert sig.source_class == expected


def test_outbound_links_classification_and_exclusions() -> None:
    region = load_region_pack("kr")
    page_url = "https://example.com/guide/2026"
    html = """
    <html><body>
      <!-- Internal / relative links -->
      <a href="/pricing">Pro Plans</a>
      <a href="/about#team">About Us</a>
      <a href="https://www.example.com/contact">Contact</a>

      <!-- Form & apply links (known hosts + CTA anchors) -->
      <a href="https://forms.gle/abc123">설문</a>
      <a href="https://docs.google.com/forms/d/e/1FAIpQL/viewform">Google Form</a>
      <a href="https://naver.me/xyz999">네이버 폼</a>
      <a href="https://form.naver.com/response/123">Naver Form</a>
      <a href="https://moaform.com/q/111">Moaform</a>
      <a href="https://walla.my/survey/222">Walla</a>
      <a href="https://demo.typeform.com/to/333">Typeform</a>
      <a href="https://tally.so/r/444">Tally</a>
      <a href="https://www.surveymonkey.com/r/555">SurveyMonkey</a>
      <a href="https://org.qualtrics.com/jfe/form/666">Qualtrics</a>
      <a href="https://events.partner.io/kr-meetup">지금 참여하기</a>
      <a href="https://summit.partner.io/pass">Register Now</a>
      <a href="https://workshop.partner.io/seat">Sign up for event</a>

      <!-- Repositories -->
      <a href="https://github.com/astral-sh/ruff">Ruff</a>
      <a href="https://github.com/login">GitHub Login (not a repo)</a>
      <a href="https://gitlab.com/group/my-repo">GitLab Repo</a>
      <a href="https://huggingface.co/intfloat/multilingual-e5-small">HF Model</a>

      <!-- Papers & docs -->
      <a href="https://arxiv.org/abs/2402.05672">arXiv Paper</a>
      <a href="https://doi.org/10.1000/xyz123">DOI</a>
      <a href="https://docs.pydantic.dev/latest/">Pydantic Docs</a>
      <a href="https://trafilatura.readthedocs.io/en/latest/">Trafilatura Docs</a>

      <!-- Commerce & pricing -->
      <a href="https://vendor.io/plans">View Plans</a>
      <a href="https://store.vendor.io/shop/item-1">Shop Item</a>
      <a href="https://saas.kr/guide">요금제 안내</a>
      <a href="https://shop.vendor.io/detail">가격 비교</a>

      <!-- Excluded social share / login / privacy / non-http -->
      <a href="https://twitter.com/intent/tweet?text=hi">Tweet</a>
      <a href="https://www.facebook.com/sharer/sharer.php?u=x">FB Share</a>
      <a href="https://www.instagram.com/brand/">Instagram</a>
      <a href="https://sharer.kakao.com/talk/friends/picker/link">Kakao Share</a>
      <a href="https://other.io/login">Login</a>
      <a href="https://other.io/privacy">Privacy Policy</a>
      <a href="mailto:hi@example.com">Email</a>
      <a href="javascript:void(0)">No-op</a>
    </body></html>
    """
    sig = extract_document_signals(page_url, html, "", region=region)
    links = sig.outbound_links

    assert "https://forms.gle/abc123" in links.forms_and_apply
    assert "https://docs.google.com/forms/d/e/1FAIpQL/viewform" in links.forms_and_apply
    assert "https://naver.me/xyz999" in links.forms_and_apply
    assert "https://form.naver.com/response/123" in links.forms_and_apply
    assert "https://moaform.com/q/111" in links.forms_and_apply
    assert "https://walla.my/survey/222" in links.forms_and_apply
    assert "https://demo.typeform.com/to/333" in links.forms_and_apply
    assert "https://tally.so/r/444" in links.forms_and_apply
    assert "https://www.surveymonkey.com/r/555" in links.forms_and_apply
    assert "https://org.qualtrics.com/jfe/form/666" in links.forms_and_apply
    assert "https://events.partner.io/kr-meetup" in links.forms_and_apply
    assert "https://summit.partner.io/pass" in links.forms_and_apply
    assert "https://workshop.partner.io/seat" in links.forms_and_apply

    assert links.repositories == [
        "https://github.com/astral-sh/ruff",
        "https://gitlab.com/group/my-repo",
        "https://huggingface.co/intfloat/multilingual-e5-small",
    ]
    assert links.papers_and_docs == [
        "https://arxiv.org/abs/2402.05672",
        "https://doi.org/10.1000/xyz123",
        "https://docs.pydantic.dev/latest/",
        "https://trafilatura.readthedocs.io/en/latest/",
    ]
    assert "https://example.com/pricing" in links.commerce_and_pricing
    assert "https://vendor.io/plans" in links.commerce_and_pricing
    assert "https://store.vendor.io/shop/item-1" in links.commerce_and_pricing
    assert "https://saas.kr/guide" in links.commerce_and_pricing
    assert "https://shop.vendor.io/detail" in links.commerce_and_pricing

    # Social share, login, privacy, same-host, mailto, javascript must be excluded from external_editorial
    for forbidden in (
        "https://example.com/pricing",
        "https://example.com/about",
        "https://www.example.com/contact",
        "https://twitter.com/intent/tweet?text=hi",
        "https://www.facebook.com/sharer/sharer.php?u=x",
        "https://www.instagram.com/brand/",
        "https://sharer.kakao.com/talk/friends/picker/link",
        "https://other.io/login",
        "https://other.io/privacy",
        "mailto:hi@example.com",
        "javascript:void(0)",
    ):
        assert forbidden not in links.external_editorial


def test_hub_detection_and_source_class_upgrade() -> None:
    region = load_region_pack("kr")

    four_links_html = "".join(
        f'<a href="https://ext{i}.example.net/event">Event {i}</a>' for i in range(4)
    )
    sig_blog_small = extract_document_signals(
        "https://m.blog.naver.com/curator/1", four_links_html, "", region=region
    )
    assert sig_blog_small.hub_outbound_count == 4
    assert sig_blog_small.is_hub is False
    assert sig_blog_small.source_class == SourceClass.PERSONAL_BLOG

    five_links_html = "".join(
        f'<a href="https://ext{i}.example.net/event">Event {i}</a>' for i in range(5)
    )
    sig_blog_hub = extract_document_signals(
        "https://m.blog.naver.com/curator/2", five_links_html, "", region=region
    )
    assert sig_blog_hub.hub_outbound_count == 5
    assert sig_blog_hub.is_hub is True
    assert sig_blog_hub.source_class == SourceClass.AGGREGATOR_HUB

    sig_general_hub = extract_document_signals(
        "https://awesome-list.example.com/", five_links_html, "", region=region
    )
    assert sig_general_hub.is_hub is True
    assert sig_general_hub.source_class == SourceClass.AGGREGATOR_HUB

    # Official/gov stays OFFICIAL_OR_GOV even when is_hub is True
    sig_gov_hub = extract_document_signals(
        "https://www.seoul.go.kr/events", five_links_html, "", region=region
    )
    assert sig_gov_hub.is_hub is True
    assert sig_gov_hub.hub_outbound_count == 5
    assert sig_gov_hub.source_class == SourceClass.OFFICIAL_OR_GOV


def test_quantitative_snippets_dedup_and_cap() -> None:
    region = load_region_pack("us")
    text = (
        "Released v1.2.3 supporting Python 3.12 on macOS 15 and iOS 18. "
        "Repeat v1.2.3 and Python 3.12. "
        "Pricing starts at ₩50,000 (or 50,000원), $29/mo, ¥3,000, and €19. "
        "Benchmarks improved by 75% and latency dropped 12.5%. "
        "Extra items: v2.0.0, v2.1.0, v2.2.0, 99.9%, $199/yr."
    )
    sig = extract_document_signals("https://example.com/release", "", text, region=region)
    quants = sig.quantitative_snippets

    assert len(quants) == 12
    assert len(quants) == len(set(quants))
    for expected in (
        "v1.2.3",
        "Python 3.12",
        "macOS 15",
        "iOS 18",
        "₩50,000",
        "50,000원",
        "$29/mo",
        "¥3,000",
        "€19",
        "75%",
        "12.5%",
    ):
        assert expected in quants


def test_extract_emergent_phrases_multilingual_and_ranking() -> None:
    docs = [
        (
            "alpha.example.com",
            "Flash Attention enables fast inference. Use paged kv cache for long context. "
            "성수동 팝업 스토어 사전 예약 이벤트 안내. 東京 イベント 募集 案内.",
        ),
        (
            "beta.example.org",
            "Benchmarking flash attention with paged kv cache in production. "
            "성수동 팝업 스토어 사전 예약 후기. 東京 イベント 募集 詳細.",
        ),
        (
            "gamma.example.net",
            "Production deployments rely on paged kv cache for memory efficiency. "
            "Single host noise phrase noise phrase noise phrase.",
        ),
        (
            "gamma.example.net",
            "Same host gamma repeating single host noise phrase again and again.",
        ),
    ]
    phrases = extract_emergent_phrases(
        docs,
        seed_queries=["Flash Attention benchmark", "팝업 스토어"],
        top_k=12,
    )
    lowered = [p.lower() for p in phrases]

    # Seed query phrases must be excluded (case-insensitive)
    assert "flash attention" not in lowered
    assert "팝업 스토어" not in lowered

    # Single-host phrase must be excluded
    assert "noise phrase" not in lowered

    # 3-host phrase "paged kv cache" must outrank 2-host phrases
    assert lowered[0] == "paged kv cache"

    # Cross-host Korean and Japanese phrases must be discovered
    assert any("사전 예약" in p for p in phrases)
    assert any("東京 イベント" in p or "イベント 募集" in p for p in phrases)


# ---------------------------------------------------------------------------
# Naver Provider Tests
# ---------------------------------------------------------------------------


NAVER_WEB_HTML = """
<html><body>
  <ul class="lst_total">
    <li class="bx ad_area">
      <a class="link_tit" href="https://adcr.naver.com/ad?id=1">스폰서 광고</a>
    </li>
    <li class="bx">
      <div class="total_wrap">
        <a class="link_tit" href="https://www.seoul.go.kr/events/2026">서울 겨울 축제 안내</a>
        <div class="dsc_txt">2026년 12월 서울광장에서 열리는 공식 축제 일정입니다.</div>
      </div>
    </li>
    <li class="bx">
      <div class="total_wrap">
        <a class="link_tit" href="https://example.kr/popup">성수 팝업 캘린더</a>
        <div class="dsc_txt">이번 주 사전예약 가능한 팝업 목록 모음.</div>
      </div>
    </li>
  </ul>
</body></html>
"""

NAVER_VIEW_HTML = """
<html><body>
  <ul class="lst_view">
    <li class="bx">
      <div class="view_wrap">
        <a class="title_link" href="https://blog.naver.com/seoulfan/22334455">성수동 팝업스토어 방문 후기</a>
        <a class="dsc_link" href="https://blog.naver.com/seoulfan/22334455">사전예약 링크와 현장 대기시간 정리했습니다.</a>
        <span class="sub">2026.12.02.</span>
      </div>
    </li>
    <li class="bx">
      <div class="view_wrap">
        <a class="title_link" href="https://search.naver.com/search.naver?query=internal">내부 링크</a>
      </div>
    </li>
  </ul>
</body></html>
"""

NAVER_OPENAPI_PAYLOAD = {
    "lastBuildDate": "Thu, 03 Dec 2026 12:00:00 +0900",
    "total": 2,
    "start": 1,
    "display": 2,
    "items": [
        {
            "title": "<b>서울</b> 팝업 &amp; 전시 가이드",
            "link": "https://blog.naver.com/writer/999",
            "description": "<b>사전예약</b> 방법과 &quot;무료&quot; 입장 팁",
            "bloggername": "서울러",
            "postdate": "20261201",
        },
        {
            "title": "공식 <b>행사</b> 페이지",
            "link": "https://www.seoul.go.kr/event/10",
            "description": "공식 일정 확인",
        },
    ],
}


def test_parse_naver_html_web_and_view() -> None:
    web_hits = parse_naver_html(NAVER_WEB_HTML, "naver_web", limit=5)
    assert len(web_hits) == 2
    assert web_hits[0].url == "https://www.seoul.go.kr/events/2026"
    assert web_hits[0].title == "서울 겨울 축제 안내"
    assert "서울광장" in web_hits[0].snippet
    assert web_hits[0].provider == "naver_web"
    assert web_hits[0].rank == 1

    view_hits = parse_naver_html(NAVER_VIEW_HTML, "naver_view", limit=5)
    assert len(view_hits) == 1
    assert view_hits[0].url == "https://blog.naver.com/seoulfan/22334455"
    assert view_hits[0].published_at == "2026.12.02."
    assert view_hits[0].provider == "naver_view"


def test_parse_naver_openapi_json_strips_bold_and_entities() -> None:
    hits = parse_naver_openapi_json(NAVER_OPENAPI_PAYLOAD, "naver_view", limit=10)
    assert len(hits) == 2
    assert hits[0].title == "서울 팝업 & 전시 가이드"
    assert hits[0].snippet == '사전예약 방법과 "무료" 입장 팁'
    assert "<b>" not in hits[0].title
    assert "</b>" not in hits[0].snippet
    assert hits[0].published_at == "2026-12-01"
    assert hits[0].extra["bloggername"] == "서울러"
    assert hits[1].rank == 2


async def test_naver_providers_openapi_optin_and_keyless_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    kr = load_region_pack("kr")
    pq = ProviderQuery(query="서울 팝업", region=kr, langs=["ko"], limit=5)
    seen_requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_requests.append(request)
        if request.url.host == "openapi.naver.com":
            assert request.headers["X-Naver-Client-Id"] == "test-id"
            assert request.headers["X-Naver-Client-Secret"] == "test-secret"
            return httpx.Response(200, json=NAVER_OPENAPI_PAYLOAD)
        where = request.url.params.get("where")
        body = NAVER_WEB_HTML if where == "web" else NAVER_VIEW_HTML
        return httpx.Response(200, text=body)

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        # 1) Keyless fallback when env vars are absent
        monkeypatch.delenv("NAVER_CLIENT_ID", raising=False)
        monkeypatch.delenv("NAVER_CLIENT_SECRET", raising=False)
        res_web = await NaverWebProvider(client=client).search(pq)
        res_view = await NaverViewProvider(client=client).search(pq)
        assert len(res_web.hits) == 2
        assert len(res_view.hits) == 1
        assert seen_requests[0].url.host == "search.naver.com"
        assert seen_requests[0].url.params["where"] == "web"
        assert seen_requests[1].url.params["where"] == "view"

        # 2) Opt-in Open API when both env vars are set
        monkeypatch.setenv("NAVER_CLIENT_ID", "test-id")
        monkeypatch.setenv("NAVER_CLIENT_SECRET", "test-secret")
        res_web_api = await NaverWebProvider(client=client).search(pq)
        res_view_api = await NaverViewProvider(client=client).search(pq)
        assert len(res_web_api.hits) == 2
        assert len(res_view_api.hits) == 2
        assert seen_requests[2].url.path == "/v1/search/webkr.json"
        assert seen_requests[3].url.path == "/v1/search/blog.json"


async def test_naver_429_maps_to_rate_limited(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NAVER_CLIENT_ID", raising=False)
    monkeypatch.delenv("NAVER_CLIENT_SECRET", raising=False)
    kr = load_region_pack("kr")
    pq = ProviderQuery(query="테스트", region=kr, langs=["ko"])

    transport = httpx.MockTransport(
        lambda _req: httpx.Response(429, headers={"Retry-After": "45"}, text="Too Many Requests")
    )
    async with httpx.AsyncClient(transport=transport) as client:
        with pytest.raises(PrismError) as exc_info:
            await NaverWebProvider(client=client).search(pq)
    assert exc_info.value.code == ErrorCode.RATE_LIMITED
    assert exc_info.value.retry_after_s == 45


# ---------------------------------------------------------------------------
# Google News RSS Provider Tests
# ---------------------------------------------------------------------------


GNEWS_RSS_XML = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>Google News</title>
    <item>
      <title>서울시, 12월 겨울 페스티벌 개최 - 연합뉴스</title>
      <link>https://news.google.com/rss/articles/CBMi12345</link>
      <pubDate>Wed, 03 Dec 2026 08:30:00 GMT</pubDate>
      <description>&lt;a href="https://news.google.com/rss/articles/CBMi12345"&gt;서울시, 12월 겨울 페스티벌 개최&lt;/a&gt;&amp;nbsp;&amp;nbsp;&lt;font color="#6f6f6f"&gt;연합뉴스&lt;/font&gt;</description>
      <source url="https://www.yna.co.kr">연합뉴스</source>
    </item>
    <item>
      <title>AI Search Benchmark Released - Tech Daily</title>
      <link>https://news.google.com/rss/articles/CBMi67890</link>
      <pubDate>Tue, 02 Dec 2026 15:00:00 GMT</pubDate>
      <description>&lt;p&gt;New open-source &lt;b&gt;multilingual&lt;/b&gt; evaluation suite.&lt;/p&gt;</description>
      <source url="https://techdaily.example.com">Tech Daily</source>
    </item>
  </channel>
</rss>
"""


def test_parse_gnews_rss_strips_html_and_parses_dates() -> None:
    hits = parse_gnews_rss(GNEWS_RSS_XML, limit=5)
    assert len(hits) == 2
    assert hits[0].title == "서울시, 12월 겨울 페스티벌 개최 - 연합뉴스"
    assert hits[0].url == "https://news.google.com/rss/articles/CBMi12345"
    assert hits[0].published_at == "2026-12-03T08:30:00Z"
    assert "<a " not in hits[0].snippet
    assert "<font" not in hits[0].snippet
    assert hits[0].snippet == "서울시, 12월 겨울 페스티벌 개최 연합뉴스"
    assert hits[0].extra["source_name"] == "연합뉴스"
    assert hits[0].extra["source_url"] == "https://www.yna.co.kr"
    assert hits[1].snippet == "New open-source multilingual evaluation suite."


async def test_gnews_provider_uses_region_params() -> None:
    kr = load_region_pack("kr")
    pq = ProviderQuery(query="겨울 페스티벌", region=kr, langs=["ko"], limit=5)
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, text=GNEWS_RSS_XML)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        res = await GoogleNewsRssProvider(client=client).search(pq)

    assert len(res.hits) == 2
    assert res.hits[0].lang == "ko"
    assert captured[0].url.params["hl"] == "ko"
    assert captured[0].url.params["gl"] == "KR"
    assert captured[0].url.params["ceid"] == "KR:ko"
    assert captured[0].url.params["q"] == "겨울 페스티벌"


# ---------------------------------------------------------------------------
# Bing Web Provider Tests
# ---------------------------------------------------------------------------


def _make_bing_ck_url(target: str) -> str:
    encoded = base64.urlsafe_b64encode(target.encode("utf-8")).decode("ascii").rstrip("=")
    return f"https://www.bing.com/ck/a?!&&p=abc123&ptn=3&ver=2&u=a1{encoded}&ntb=1"


def test_unwrap_bing_url_base64_and_safety() -> None:
    target = "https://docs.python.org/3/whatsnew/3.12.html?highlight=typing"
    wrapped = _make_bing_ck_url(target)
    assert unwrap_bing_url(wrapped) == target

    # Non-Bing URL passes through untouched
    direct = "https://example.com/page"
    assert unwrap_bing_url(direct) == direct

    # Corrupted base64 or non-http payload returns original safely without raising
    bad_b64 = "https://www.bing.com/ck/a?!&&u=a1!!!not-valid-base64!!!"
    assert unwrap_bing_url(bad_b64) == bad_b64

    js_payload = base64.urlsafe_b64encode(b"javascript:alert(1)").decode("ascii").rstrip("=")
    bad_scheme = f"https://www.bing.com/ck/a?!&&u=a1{js_payload}"
    assert unwrap_bing_url(bad_scheme) == bad_scheme

    missing_u = "https://www.bing.com/ck/a?!&&p=123"
    assert unwrap_bing_url(missing_u) == missing_u


def test_parse_bing_html_unwraps_links_and_extracts_snippets() -> None:
    target1 = "https://github.com/modelcontextprotocol/python-sdk"
    target2 = "https://arxiv.org/abs/2402.05672"
    bing_html = f"""
    <html><body>
      <ol id="b_results">
        <li class="b_algo">
          <h2><a href="{_make_bing_ck_url(target1)}">MCP Python SDK</a></h2>
          <div class="b_caption">
            <p class="b_lineclamp2">Official Python SDK for Model Context Protocol servers.</p>
          </div>
        </li>
        <li class="b_algo">
          <h2><a href="{target2}">Multilingual E5 Technical Report</a></h2>
          <div class="b_caption">
            <p><span class="news_dt">2026-11-15</span> Dense retrieval across 100 languages.</p>
          </div>
        </li>
      </ol>
    </body></html>
    """
    hits = parse_bing_html(bing_html, limit=5)
    assert len(hits) == 2
    assert hits[0].url == target1
    assert hits[0].title == "MCP Python SDK"
    assert "Model Context Protocol" in hits[0].snippet
    assert hits[0].extra["wrapped"] is True
    assert hits[1].url == target2
    assert hits[1].published_at == "2026-11-15"


async def test_bing_provider_uses_region_params() -> None:
    jp = load_region_pack("jp")
    pq = ProviderQuery(query="東京 イベント", region=jp, langs=["ja"], limit=5)
    captured: list[httpx.Request] = []
    target = "https://www.metro.tokyo.lg.jp/event"
    html = f'<html><body><li class="b_algo"><h2><a href="{_make_bing_ck_url(target)}">東京イベント</a></h2><div class="b_caption"><p>最新情報</p></div></li></body></html>'

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, text=html)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        res = await BingWebProvider(client=client).search(pq)

    assert len(res.hits) == 1
    assert res.hits[0].url == target
    assert res.hits[0].lang == "ja"
    assert captured[0].url.params["setlang"] == "ja"
    assert captured[0].url.params["cc"] == "JP"


# ---------------------------------------------------------------------------
# Wikipedia Provider Tests
# ---------------------------------------------------------------------------


WIKIPEDIA_KO_RESPONSE = {
    "query": {
        "pages": {
            "202": {
                "pageid": 202,
                "index": 2,
                "title": "정보 검색",
                "fullurl": "https://ko.wikipedia.org/wiki/%EC%A0%95%EB%B3%B4_%EA%B2%80%EC%83%89",
                "extract": "정보 검색은 정보 자원의 집합에서 필요한 정보를 찾는 활동이다.",
                "langlinks": [{"lang": "en", "*": "Information retrieval"}],
            },
            "101": {
                "pageid": 101,
                "index": 1,
                "title": "검색 증강 생성",
                "fullurl": "https://ko.wikipedia.org/wiki/%EA%B2%80%EC%83%89_%EC%A6%9D%EA%B0%95_%EC%83%9D%EC%84%B1",
                "extract": "검색 증강 생성(RAG)은 대규모 언어 모델이 외부 지식을 참조하도록 하는 기법이다.",
                "langlinks": [
                    {"lang": "en", "*": "Retrieval-augmented generation"},
                    {"lang": "ja", "*": "検索拡張生成"},
                ],
            },
        }
    }
}

WIKIPEDIA_EN_V2_RESPONSE = {
    "query": {
        "pages": [
            {
                "pageid": 500,
                "index": 1,
                "title": "Reciprocal rank fusion",
                "fullurl": "https://en.wikipedia.org/wiki/Reciprocal_rank_fusion",
                "extract": "A method for combining multiple ranked result lists.",
                "langlinks": [
                    {"lang": "ko", "title": "상호 순위 융합"},
                    {"lang": "ja", "title": "逆順位融合"},
                ],
            }
        ]
    }
}


def test_parse_wikipedia_response_ko_en_and_ja_en_bridges() -> None:
    hits, terms = parse_wikipedia_response(WIKIPEDIA_KO_RESPONSE, lang="ko", limit=5)
    assert len(hits) == 2
    assert len(terms) == 2
    # Sorted by index (101 before 202)
    assert hits[0].title == "검색 증강 생성"
    assert hits[0].rank == 1
    assert terms[0].canonical_local == "검색 증강 생성"
    assert terms[0].canonical_en == "Retrieval-augmented generation"
    assert "検索拡張生成" in terms[0].aliases
    assert terms[0].provider_hits == ["wikipedia"]
    assert "외부 지식" in terms[0].definition_snippet

    assert terms[1].canonical_local == "정보 검색"
    assert terms[1].canonical_en == "Information retrieval"

    # EN -> KO bridge with formatversion=2 list format
    en_hits, en_terms = parse_wikipedia_response(WIKIPEDIA_EN_V2_RESPONSE, lang="en", limit=5)
    assert len(en_hits) == 1
    assert en_terms[0].canonical_en == "Reciprocal rank fusion"
    assert en_terms[0].canonical_local == "상호 순위 융합"
    assert "逆順位融合" in en_terms[0].aliases

    # JA -> EN bridge
    ja_data = {
        "query": {
            "pages": {
                "77": {
                    "pageid": 77,
                    "index": 1,
                    "title": "検索拡張生成",
                    "fullurl": "https://ja.wikipedia.org/wiki/検索拡張生成",
                    "extract": "検索拡張生成は外部知識を用いる手法である。",
                    "langlinks": [{"lang": "en", "*": "Retrieval-augmented generation"}],
                }
            }
        }
    }
    _ja_hits, ja_terms = parse_wikipedia_response(ja_data, lang="ja", limit=5)
    assert ja_terms[0].canonical_local == "検索拡張生成"
    assert ja_terms[0].canonical_en == "Retrieval-augmented generation"


async def test_wikipedia_provider_requests_langlinks() -> None:
    kr = load_region_pack("kr")
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        if request.url.host == "ko.wikipedia.org":
            return httpx.Response(200, json=WIKIPEDIA_KO_RESPONSE)
        return httpx.Response(200, json=WIKIPEDIA_EN_V2_RESPONSE)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = WikipediaProvider(client=client)

        res_ko = await provider.search(
            ProviderQuery(query="검색 증강 생성", region=kr, langs=["ko", "en"], limit=5)
        )
        assert len(res_ko.terms) == 2
        assert captured[0].url.host == "ko.wikipedia.org"
        assert captured[0].url.params["lllang"] == "en"
        assert captured[0].url.params["generator"] == "search"

        res_en = await provider.search(
            ProviderQuery(query="Reciprocal rank fusion", region=kr, langs=["en", "ko"], limit=5)
        )
        assert res_en.terms[0].canonical_local == "상호 순위 융합"
        assert captured[1].url.host == "en.wikipedia.org"
        assert captured[1].url.params["lllang"] == "ko"


# ---------------------------------------------------------------------------
# Wikidata Provider Tests
# ---------------------------------------------------------------------------


WIKIDATA_RESPONSE = {
    "search": [
        {
            "id": "Q11660",
            "label": "인공지능",
            "description": "기계가 인간처럼 학습하고 추론하는 기술",
            "aliases": ["AI", "인공 지능", "Artificial Intelligence"],
            "match": {"type": "alias", "language": "en", "text": "Artificial Intelligence"},
        },
        {
            "id": "Q2539",
            "label": "기계 학습",
            "description": "경험을 통해 자동으로 개선하는 컴퓨터 알고리즘 연구",
            "aliases": ["머신러닝", "ML"],
        },
    ],
    "success": 1,
}


def test_parse_wikidata_response_qid_aliases_and_url() -> None:
    hits, terms = parse_wikidata_response(WIKIDATA_RESPONSE, lang="ko")
    assert len(hits) == 2
    assert len(terms) == 2

    assert hits[0].url == "https://www.wikidata.org/wiki/Q11660"
    assert hits[0].title == "인공지능"
    assert hits[0].extra["wikidata_qid"] == "Q11660"

    assert terms[0].wikidata_qid == "Q11660"
    assert terms[0].canonical_local == "인공지능"
    assert terms[0].canonical_en == "Artificial Intelligence"
    assert "AI" in terms[0].aliases
    assert "인공 지능" in terms[0].aliases
    assert terms[0].definition_snippet == "기계가 인간처럼 학습하고 추론하는 기술"
    assert terms[0].provider_hits == ["wikidata"]

    assert hits[1].url == "https://www.wikidata.org/wiki/Q2539"
    assert terms[1].wikidata_qid == "Q2539"
    assert terms[1].aliases == ["머신러닝", "ML"]


async def test_wikidata_provider_wbsearchentities() -> None:
    kr = load_region_pack("kr")
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, json=WIKIDATA_RESPONSE)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        res = await WikidataProvider(client=client).search(
            ProviderQuery(query="인공지능", region=kr, langs=["ko", "en"], limit=5)
        )

    assert len(res.hits) == 2
    assert len(res.terms) == 2
    assert captured[0].url.host == "www.wikidata.org"
    assert captured[0].url.params["action"] == "wbsearchentities"
    assert captured[0].url.params["language"] == "ko"


# ---------------------------------------------------------------------------
# Phase 1 Registry & Quorum Integration Test
# ---------------------------------------------------------------------------


async def test_build_phase1_providers_and_quorum_runner(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("NAVER_CLIENT_ID", raising=False)
    monkeypatch.delenv("NAVER_CLIENT_SECRET", raising=False)

    bing_target = "https://example.com/bing-hit"
    bing_html = (
        f'<html><body><li class="b_algo">'
        f'<h2><a href="{_make_bing_ck_url(bing_target)}">인공지능 검색 Bing Hit</a></h2>'
        f'<div class="b_caption"><p>인공지능 검색 Snippet</p></div>'
        f"</li></body></html>"
    )

    def router(request: httpx.Request) -> httpx.Response:
        host = request.url.host
        if host == "search.naver.com":
            where = request.url.params.get("where")
            return httpx.Response(200, text=NAVER_WEB_HTML if where == "web" else NAVER_VIEW_HTML)
        if host == "news.google.com":
            return httpx.Response(200, text=GNEWS_RSS_XML)
        if host == "www.bing.com":
            return httpx.Response(200, text=bing_html)
        if host.endswith(".wikipedia.org"):
            return httpx.Response(200, json=WIKIPEDIA_KO_RESPONSE)
        if host == "www.wikidata.org":
            return httpx.Response(200, json=WIKIDATA_RESPONSE)
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(router)) as client:
        providers = build_phase1_providers(client=client)
        assert set(providers.keys()) == {
            "naver_web",
            "naver_view",
            "gnews_rss",
            "bing_web",
            "wikipedia",
            "wikidata",
        }
        for name, prov in providers.items():
            assert isinstance(prov, SearchProvider)
            assert prov.name == name
            assert prov.supports_terms is (name in {"wikipedia", "wikidata"})

        kr = load_region_pack("kr")
        pq = ProviderQuery(query="인공지능 검색", region=kr, langs=["ko", "en"], limit=5)
        hits, terms, attempts = await run_providers_quorum(
            list(providers.values()),
            pq,
            quorum_providers=6,
            quorum_hits=100,
        )

    assert len(attempts) == 6
    assert all(a.status == "ok" for a in attempts)
    assert len(hits) >= 9
    assert any(t.wikidata_qid == "Q11660" for t in terms)
    assert any(t.canonical_en == "Retrieval-augmented generation" for t in terms)


def test_xml_markup_emits_no_bs4_warning_and_wikipedia_strips_disambiguator() -> None:
    import warnings

    from bs4 import XMLParsedAsHTMLWarning

    kr = load_region_pack("kr")
    xml_body = '<?xml version="1.0" encoding="utf-8"?><html xmlns="http://www.w3.org/1999/xhtml"><body><a href="https://example.org/item">apply</a></body></html>'
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        sig = extract_document_signals("https://example.org/", xml_body, "apply", region=kr)
    assert not [w for w in caught if issubclass(w.category, XMLParsedAsHTMLWarning)]
    assert sig.outbound_links.external_editorial == []

    _, wiki_terms = parse_wikipedia_response(
        {
            "query": {
                "pages": {
                    "1": {
                        "index": 1,
                        "title": "Queue (abstract data type)",
                        "extract": "A FIFO data structure.",
                        "langlinks": [{"lang": "ko", "title": "큐 (자료 구조)"}],
                    }
                }
            }
        },
        lang="en",
        limit=5,
    )
    assert wiki_terms[0].canonical_en == "Queue (abstract data type)"
    assert "Queue" in wiki_terms[0].aliases
    assert "큐" in wiki_terms[0].aliases


def test_encyclopedia_query_splits_japanese_and_trims_korean_particles() -> None:
    from prism_search.providers.wikipedia import encyclopedia_query

    jp_q = encyclopedia_query(
        "紙がめくれる音や特定の生活音が異常に苦手でイライラする症状の正式名称を探す"
    )
    assert " OR " in jp_q
    assert "生活音" in jp_q and "症状" in jp_q

    ko_q = encyclopedia_query(
        "밤에 누우면 다리가 저절로 움찔거리고 참을 수 없이 움직이고 싶은 증상의 병명과 원인을 찾아라"
    )
    assert " OR " in ko_q
    assert "다리" in ko_q and "증상" in ko_q and "다리가" not in ko_q

    assert encyclopedia_query("Bloom filter") == "Bloom filter"
