"""Comprehensive offline unit tests for security.py, temporal.py, and store.py."""

from __future__ import annotations

import datetime as dt
import hashlib
import re
import socket
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from prism_search.contracts import (
    DocumentSignals,
    EmergentSignals,
    ErrorCode,
    FetchedDocument,
    PassageChunk,
    PrismError,
    SourceClass,
    TemporalFacts,
    Temporality,
    TemporalStatus,
    TermCandidate,
)
from prism_search.embedder import PrismEmbedder, cosine_similarity
from prism_search.regions import load_region_pack
from prism_search.security import (
    MAX_REDIRECTS,
    MAX_RESPONSE_BYTES,
    classify_wall_or_spa,
    is_binary_content_type,
    is_pdf_content_type,
    scrub_url_credentials,
    validate_public_url,
)
from prism_search.store import TTL_BY_TEMPORALITY, PrismStore
from prism_search.temporal import extract_temporal_facts

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _fake_addrinfo(*ips: str) -> list[tuple[Any, ...]]:
    rows: list[tuple[Any, ...]] = []
    for ip in ips:
        if ":" in ip:
            rows.append((socket.AF_INET6, socket.SOCK_STREAM, 6, "", (ip, 443, 0, 0)))
        else:
            rows.append((socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 443)))
    return rows


def _make_doc(
    url: str,
    *,
    title: str = "Sample Document",
    text: str = "Sample clean body text for testing.",
    fetched_at: int = 1_700_000_000,
    chunks: list[PassageChunk] | None = None,
    final_url: str | None = None,
) -> FetchedDocument:
    chunk_list = (
        chunks
        if chunks is not None
        else [PassageChunk(chunk_idx=0, char_start=0, char_end=len(text), text=text)]
    )
    return FetchedDocument(
        url=url,
        final_url=final_url or url,
        host="example.com",
        title=title,
        lang="en",
        content_text=text,
        content_sha256=hashlib.sha256(text.encode("utf-8")).hexdigest(),
        fetched_at=fetched_at,
        temporal=TemporalFacts(
            end_date="2026-12-20",
            temporal_status=TemporalStatus.ACTIVE,
        ),
        signals=DocumentSignals(source_class=SourceClass.OFFICIAL_OR_GOV),
        chunks=chunk_list,
        raw_html_bytes=len(text) * 2,
    )


# ---------------------------------------------------------------------------
# 1. security.py tests
# ---------------------------------------------------------------------------


def test_security_constants() -> None:
    assert MAX_REDIRECTS == 5
    assert MAX_RESPONSE_BYTES == 2 * 1024 * 1024


def test_scrub_url_credentials() -> None:
    raw = (
        "https://alice:s3cr3t@example.com:8443/search"
        "?q=prism&api_key=aaa&APIKEY=bbb&token=ccc&access_token=ddd"
        "&auth=eee&password=fff&passwd=ggg&secret=hhh&key=iii&session=jjj&keyword=keepme#top"
    )
    scrubbed = scrub_url_credentials(raw)
    assert scrubbed == "https://example.com:8443/search?q=prism&session=jjj&keyword=keepme#top"

    assert scrub_url_credentials("https://user@example.com/a") == "https://example.com/a"
    assert (
        scrub_url_credentials("http://u:p@[2001:db8::1]:8080/x?Token=1&lang=ko")
        == "http://[2001:db8::1]:8080/x?lang=ko"
    )
    # Clean URL stays identical
    clean = "https://example.com/path?q=hello%20world&page=2"
    assert scrub_url_credentials(clean) == clean
    assert (
        scrub_url_credentials("https://example.com/callback#access_token=secret&view=compact")
        == "https://example.com/callback#view=compact"
    )


@pytest.mark.parametrize(
    "bad_url",
    [
        "",
        "   ",
        "not-a-url",
        "http://",
        "https:///only-path",
        "https://example.com:999999/bad-port",
        "https://example.com/has\nnewline",
    ],
)
def test_validate_public_url_bad_input(bad_url: str) -> None:
    with pytest.raises(PrismError) as exc_info:
        validate_public_url(bad_url, resolve_dns=False)
    assert exc_info.value.code == ErrorCode.BAD_INPUT


@pytest.mark.parametrize(
    "blocked_url",
    [
        # Disallowed schemes
        "file:///etc/passwd",
        "ftp://example.com/file.txt",
        "gopher://127.0.0.1:70/",
        "javascript:alert(1)",
        "data:text/html,<h1>hi</h1>",
        # Localhost & metadata hostnames
        "http://localhost/admin",
        "http://api.localhost:8000/",
        "http://metadata.google.internal/computeMetadata/v1/",
        # Loopback IPv4 & IPv6 + obfuscated IPv4
        "http://127.0.0.1/",
        "http://127.255.0.1:8080/",
        "http://[::1]/",
        "http://2130706433/",
        "http://0x7f000001/",
        "http://127.1/",
        # RFC1918 private
        "http://10.0.0.1/",
        "http://172.16.0.1/",
        "http://172.31.255.254/",
        "http://192.168.1.1/",
        # Link-local / cloud metadata
        "http://169.254.169.254/latest/meta-data/",
        "http://[fe80::1]/",
        # CGNAT
        "http://100.64.0.1/",
        "http://100.127.255.254/",
        # Multicast, unspecified, reserved
        "http://224.0.0.1/",
        "http://[ff02::1]/",
        "http://0.0.0.0/",
        "http://[::]/",
        "http://240.0.0.1/",
        "http://255.255.255.255/",
        # IPv6 ULA
        "http://[fc00::1]/",
        "http://[fd12:3456:789a::1]/",
        # IPv4-mapped IPv6
        "http://[::ffff:127.0.0.1]/",
        "http://[::ffff:10.0.0.1]/",
        "http://[::ffff:169.254.169.254]/",
        "http://[::ffff:100.64.0.1]/",
        # NAT64 embedded private / loopback / metadata IPv4
        "https://[64:ff9b::7f00:1]/",
        "https://[64:ff9b::a9fe:a9fe]/",
    ],
)
def test_validate_public_url_blocks_ssrf_literals_and_schemes(blocked_url: str) -> None:
    with pytest.raises(PrismError) as exc_info:
        validate_public_url(blocked_url, resolve_dns=False)
    assert exc_info.value.code == ErrorCode.SSRF_BLOCKED


def test_validate_public_url_with_mocked_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    # Public IPv4 literal passes without DNS lookup
    assert validate_public_url("https://93.184.216.34/doc", resolve_dns=True) == (
        "https://93.184.216.34/doc"
    )
    assert (
        validate_public_url("https://[2606:2800:220:1:248:1893:25c8:1946]/", resolve_dns=True)
        == "https://[2606:2800:220:1:248:1893:25c8:1946]/"
    )
    # NAT64 synthesized IPv6 wrapping a public IPv4 (20.200.245.247) is allowed
    assert (
        validate_public_url("https://[64:ff9b::14c8:f5f7]/", resolve_dns=False)
        == "https://[64:ff9b::14c8:f5f7]/"
    )

    # Public DNS resolution passes
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *_a, **_kw: _fake_addrinfo("93.184.216.34", "2606:2800:220:1:248:1893:25c8:1946"),
    )
    assert validate_public_url("https://example.org/news", resolve_dns=True) == (
        "https://example.org/news"
    )

    # DNS resolving to private/loopback/metadata/CGNAT/ULA/IPv4-mapped IPv6 is blocked
    for bad_ip in (
        "127.0.0.1",
        "10.1.2.3",
        "172.20.0.5",
        "192.168.0.10",
        "169.254.169.254",
        "100.64.12.34",
        "fd00::1",
        "fe80::1%en0",
        "::ffff:127.0.0.1",
    ):
        monkeypatch.setattr(
            socket, "getaddrinfo", lambda *_a, _ip=bad_ip, **_kw: _fake_addrinfo(_ip)
        )
        with pytest.raises(PrismError) as exc_info:
            validate_public_url("https://rebind.example.com/", resolve_dns=True)
        assert exc_info.value.code == ErrorCode.SSRF_BLOCKED

    # Mixed public + private DNS record must still block
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *_a, **_kw: _fake_addrinfo("93.184.216.34", "10.0.0.5"),
    )
    with pytest.raises(PrismError) as exc_info:
        validate_public_url("https://dual.example.com/", resolve_dns=True)
    assert exc_info.value.code == ErrorCode.SSRF_BLOCKED

    # DNS failure raises UPSTREAM_BROKEN
    def _fail_dns(*_a: Any, **_kw: Any) -> Any:
        raise socket.gaierror("Name or service not known")

    monkeypatch.setattr(socket, "getaddrinfo", _fail_dns)
    with pytest.raises(PrismError) as exc_info:
        validate_public_url("https://nxdomain.invalid/", resolve_dns=True)
    assert exc_info.value.code == ErrorCode.UPSTREAM_BROKEN


def test_is_binary_content_type() -> None:
    for ctype in (
        "image/png",
        "image/webp; charset=binary",
        "audio/mpeg",
        "video/mp4",
        "font/woff2",
        "application/octet-stream",
        "application/zip",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ):
        assert is_binary_content_type(ctype) is True

    for ctype in (
        None,
        "",
        "text/html; charset=utf-8",
        "text/plain",
        "application/pdf",
        "application/xhtml+xml",
        "application/json; charset=utf-8",
        "application/rss+xml",
    ):
        assert is_binary_content_type(ctype) is False

    assert is_pdf_content_type("application/pdf") is True
    assert is_pdf_content_type("application/x-pdf; charset=binary") is True
    assert is_pdf_content_type("text/html") is False


def test_classify_wall_or_spa() -> None:
    # Cloudflare challenge (also includes noscript; must classify as LOGIN_WALL, not JS_REQUIRED)
    cf_html = """
    <html><head><title>Just a moment...</title></head>
    <body><div id="cf-browser-verification">Checking your browser</div>
    <script>window._cf_chl_opt={};</script>
    <noscript>Enable JavaScript and cookies to continue</noscript></body></html>
    """
    assert (
        classify_wall_or_spa(
            cf_html, "Checking if the site connection is secure", "Just a moment..."
        )
        == ErrorCode.LOGIN_WALL
    )

    # Login wall (English + Korean)
    login_html = '<html><head><title>Sign In</title></head><body><form><input type="password"></form></body></html>'
    assert (
        classify_wall_or_spa(login_html, "Please sign in to continue.", "Sign In")
        == ErrorCode.LOGIN_WALL
    )
    assert (
        classify_wall_or_spa(
            "<html><body>로그인이 필요합니다.</body></html>", "로그인이 필요합니다.", "안내"
        )
        == ErrorCode.LOGIN_WALL
    )

    # Empty SPA shells (< 120 chars text)
    for root_id in ("root", "__next", "app"):
        spa_html = (
            f'<html><body><div id="{root_id}"></div><script src="/app.js"></script></body></html>'
        )
        assert classify_wall_or_spa(spa_html, "", "My App") == ErrorCode.JS_REQUIRED

    noscript_html = "<html><body><noscript>You need to enable JavaScript to run this app.</noscript></body></html>"
    assert classify_wall_or_spa(noscript_html, "Loading...", "App") == ErrorCode.JS_REQUIRED

    # Normal readable article discussing Cloudflare/React/login must NOT be flagged
    article_text = (
        "In this engineering deep dive, we explain how Cloudflare protects public websites, "
        "why React mounts into a root container, and how modern authentication and login sessions "
        "work reliably across distributed edge networks with zero downtime for readers."
    )
    article_html = f"<html><head><title>Web Architecture Guide</title></head><body><article>{article_text}</article></body></html>"
    assert classify_wall_or_spa(article_html, article_text, "Web Architecture Guide") is None

    # Giant script-heavy HTML with only short footer text (< 200 chars) classifies as JS_REQUIRED.
    giant_shell = (
        "<html><head><title>Watch</title></head><body>"
        + "<script>window.boot=1;</script>" * 4000
        + "<footer>About Press Copyright Contact us</footer></body></html>"
    )
    assert len(giant_shell) >= 100_000
    assert (
        classify_wall_or_spa(giant_shell, "About Press Copyright Contact us", "Watch")
        == ErrorCode.JS_REQUIRED
    )
    giant_article = (
        "<html><head><title>Long Doc</title></head><body>"
        + "<script>window.boot=1;</script>" * 4000
        + f"<article>{article_text * 3}</article></body></html>"
    )
    assert classify_wall_or_spa(giant_article, article_text * 3, "Long Doc") is None

    # Massive JS app (450+ KB HTML) with only ~500 chars of footer chrome also classifies as JS_REQUIRED.
    huge_footer = "About Press Copyright Contact us Terms Privacy " * 11  # ~517 chars
    huge_shell = (
        "<html><head><title>Video</title></head><body>"
        + "<script>window.ytcfg={};</script>" * 15000
        + f"<footer>{huge_footer}</footer></body></html>"
    )
    assert len(huge_shell) >= 400_000 and 200 <= len(huge_footer.strip()) < 600
    assert classify_wall_or_spa(huge_shell, huge_footer, "Video") == ErrorCode.JS_REQUIRED
    huge_prose = article_text * 5  # ~1,285 chars
    huge_article = (
        "<html><head><title>Long Guide</title></head><body>"
        + "<script>window.boot=1;</script>" * 15000
        + f"<article>{huge_prose}</article></body></html>"
    )
    assert classify_wall_or_spa(huge_article, huge_prose, "Long Guide") is None


# ---------------------------------------------------------------------------
# 2. temporal.py tests
# ---------------------------------------------------------------------------


def test_temporal_korean_formats_and_no_false_closure() -> None:
    kr = load_region_pack("kr")
    today = dt.date(2026, 12, 3)

    f1 = extract_temporal_facts(
        "이벤트 기간: 2026.12.01 ~ 2026.12.20 참여하세요", region=kr, today=today
    )
    assert f1.start_date == "2026-12-01"
    assert f1.end_date == "2026-12-20"
    assert f1.closure_markers == []
    assert f1.temporal_status == TemporalStatus.ACTIVE

    f2 = extract_temporal_facts("진행 기간: 2026년 12월 1일 ~ 12월 15일", region=kr, today=today)
    assert f2.start_date == "2026-12-01"
    assert f2.end_date == "2026-12-15"
    assert f2.temporal_status == TemporalStatus.ACTIVE

    f3 = extract_temporal_facts("응모: 12월 1일 ~ 12월 15일", region=kr, today=today)
    assert f3.start_date == "2026-12-01"
    assert f3.end_date == "2026-12-15"
    assert f3.temporal_status == TemporalStatus.ACTIVE

    f4 = extract_temporal_facts("연말 설문조사 (~12/31)", region=kr, today=today)
    assert f4.start_date is None
    assert f4.end_date == "2026-12-31"
    assert f4.temporal_status == TemporalStatus.ACTIVE

    f5 = extract_temporal_facts("12월 25일까지 참여하면 기프티콘 증정", region=kr, today=today)
    assert f5.end_date == "2026-12-25"
    assert f5.temporal_status == TemporalStatus.ACTIVE

    # Must NOT false-positive closure on "마감일: 2026.12.10" or "마감 12월 20일" or "12월 20일 마감"
    f6 = extract_temporal_facts("마감일: 2026.12.10", region=kr, today=today)
    assert f6.end_date == "2026-12-10"
    assert f6.closure_markers == []
    assert f6.temporal_status == TemporalStatus.ACTIVE

    f7 = extract_temporal_facts("서울시 만족도 설문조사 마감 12월 20일", region=kr, today=today)
    assert f7.end_date == "2026-12-20"
    assert f7.closure_markers == []
    assert f7.temporal_status == TemporalStatus.ACTIVE

    f8 = extract_temporal_facts(
        "12월 20일 마감 예정, 재고 소진 시 조기 종료될 수 있습니다.", region=kr, today=today
    )
    assert f8.end_date == "2026-12-20"
    assert f8.closure_markers == []
    assert f8.temporal_status == TemporalStatus.ACTIVE

    # Scheduled future winner announcement must not false-positive closure
    f9 = extract_temporal_facts(
        "이벤트 기간: 2026.12.01 ~ 2026.12.20 / 당첨자 발표 예정: 2026.12.28",
        region=kr,
        today=today,
    )
    assert f9.closure_markers == []
    assert f9.temporal_status == TemporalStatus.ACTIVE


def test_temporal_japanese_formats() -> None:
    jp = load_region_pack("jp")
    today = dt.date(2026, 12, 3)

    f1 = extract_temporal_facts("応募期間: 2026年12月20日まで", region=jp, today=today)
    assert f1.end_date == "2026-12-20"
    assert f1.closure_markers == []
    assert f1.temporal_status == TemporalStatus.ACTIVE

    f2 = extract_temporal_facts("キャンペーン: 2026/12/01〜2026/12/20", region=jp, today=today)
    assert f2.start_date == "2026-12-01"
    assert f2.end_date == "2026-12-20"
    assert f2.temporal_status == TemporalStatus.ACTIVE

    f3 = extract_temporal_facts("令和8年12月20日まで受付中", region=jp, today=today)
    assert f3.end_date == "2026-12-20"
    assert f3.temporal_status == TemporalStatus.ACTIVE


def test_temporal_us_mdy_vs_eu_dmy_disambiguation() -> None:
    us = load_region_pack("us")
    eu = load_region_pack("eu")
    today = dt.date(2026, 12, 3)

    # US MDY formats
    u1 = extract_temporal_facts(
        "Open Dec 1 - Dec 20, 2026 for all applicants.", region=us, today=today
    )
    assert u1.start_date == "2026-12-01"
    assert u1.end_date == "2026-12-20"
    assert u1.temporal_status == TemporalStatus.ACTIVE

    u2 = extract_temporal_facts("Submit your entry until Dec 20, 2026.", region=us, today=today)
    assert u2.end_date == "2026-12-20"
    assert u2.temporal_status == TemporalStatus.ACTIVE

    u3 = extract_temporal_facts("Application deadline 12/20/2026", region=us, today=today)
    assert u3.end_date == "2026-12-20"
    assert u3.temporal_status == TemporalStatus.ACTIVE

    # EU DMY formats
    e1 = extract_temporal_facts("Frist: 20.12.2026", region=eu, today=today)
    assert e1.end_date == "2026-12-20"
    assert e1.temporal_status == TemporalStatus.ACTIVE

    e2 = extract_temporal_facts("Window: 01/12/2026 - 20/12/2026", region=eu, today=today)
    assert e2.start_date == "2026-12-01"
    assert e2.end_date == "2026-12-20"
    assert e2.temporal_status == TemporalStatus.ACTIVE

    # Critical ambiguity test: 03/04/2026 -> April 3 in EU (DMY), March 4 in US (MDY)
    eu_ambig = extract_temporal_facts(
        "Conference date: 03/04/2026", region=eu, today=dt.date(2026, 1, 10)
    )
    us_ambig = extract_temporal_facts(
        "Conference date: 03/04/2026", region=us, today=dt.date(2026, 1, 10)
    )
    assert eu_ambig.observed_date == "2026-04-03"
    assert us_ambig.observed_date == "2026-03-04"
    assert eu_ambig.end_date is None and us_ambig.end_date is None


@pytest.mark.parametrize(
    ("region_code", "text"),
    [
        ("kr", "종료된 이벤트입니다."),
        ("kr", "본 설문조사는 마감되었습니다."),
        ("kr", "2026년 12월 이벤트 당첨자 발표 안내"),
        ("kr", "[신청 마감] 겨울 해커톤 참가자 모집"),
        ("kr", "[마감] 12월 체험단 모집"),
        ("kr", "본 프로모션은 종료"),
        ("us", "This giveaway has ended."),
        ("us", "Registration is closed."),
        ("us", "This promotional offer has expired."),
        ("jp", "このキャンペーンは終了しました。"),
        ("jp", "受付終了"),
        ("eu", "Die Bewerbungsfrist ist abgelaufen."),
        ("eu", "L'exposition est terminée."),
    ],
)
def test_temporal_closure_markers_mark_expired(region_code: str, text: str) -> None:
    pack = load_region_pack(region_code)
    facts = extract_temporal_facts(text, region=pack, today=dt.date(2026, 12, 3))
    assert len(facts.closure_markers) >= 1
    assert facts.temporal_status == TemporalStatus.EXPIRED


def test_temporal_eu_german_french_and_venue_hours_no_false_closure() -> None:
    eu = load_region_pack("eu")
    us = load_region_pack("us")
    kr = load_region_pack("kr")
    jp = load_region_pack("jp")
    today = dt.date(2026, 12, 3)

    de1 = extract_temporal_facts(
        "Ausstellung vom 1. Oktober bis 31. Dezember 2026", region=eu, today=today
    )
    assert de1.start_date == "2026-10-01"
    assert de1.end_date == "2026-12-31"
    assert de1.temporal_status == TemporalStatus.ACTIVE

    de2 = extract_temporal_facts(
        "Bewerbungsfrist: bis zum 15. Dezember 2026", region=eu, today=today
    )
    assert de2.end_date == "2026-12-15"
    assert de2.date_basis == "deadline"
    assert de2.temporal_status == TemporalStatus.ACTIVE

    de3 = extract_temporal_facts("Ausstellung am 3. Dezember 2026 eröffnet", region=eu, today=today)
    assert de3.observed_date == "2026-12-03"
    assert de3.end_date is None
    assert de3.temporal_status == TemporalStatus.UNKNOWN

    fr1 = extract_temporal_facts(
        "Exposition du 15 octobre 2026 au 14 février 2027", region=eu, today=today
    )
    assert fr1.start_date == "2026-10-15"
    assert fr1.end_date == "2027-02-14"
    assert fr1.temporal_status == TemporalStatus.ACTIVE

    fr2 = extract_temporal_facts(
        "Ouvert du 1er décembre 2026 jusqu'au 31 décembre 2026", region=eu, today=today
    )
    assert fr2.start_date == "2026-12-01"
    assert fr2.end_date == "2026-12-31"
    assert fr2.temporal_status == TemporalStatus.ACTIVE

    # Venue hours and operational caveats must not false-positive as expired exhibitions
    en_venue = extract_temporal_facts(
        "Exhibition Dec 1 - Dec 31, 2026. Open daily. Closed Mondays and Dec 25.",
        region=us,
        today=today,
    )
    assert en_venue.closure_markers == []
    assert en_venue.temporal_status == TemporalStatus.ACTIVE

    kr_venue = extract_temporal_facts(
        "전시 기간: 2026.11.27 ~ 2026.12.25 (입장 마감 20:30, 재료 소진 시 종료)",
        region=kr,
        today=today,
    )
    assert kr_venue.closure_markers == []
    assert kr_venue.temporal_status == TemporalStatus.ACTIVE

    jp_venue = extract_temporal_facts(
        "会期: 2026年9月17日〜2027年3月7日（入館終了 16:30 / なくなり次第終了 / 終了した展覧会一覧）",
        region=jp,
        today=today,
    )
    assert jp_venue.closure_markers == []
    assert jp_venue.temporal_status == TemporalStatus.ACTIVE


def test_venue_closure_dates_do_not_create_an_opening_window() -> None:
    region = load_region_pack("global")
    today = dt.date(2026, 12, 6)
    closed = "The museum is closed 24–26 December."
    facts = extract_temporal_facts(f"Open daily. {closed}", region=region, today=today)
    assert facts.start_date is None and facts.end_date is None
    assert facts.temporal_status == TemporalStatus.UNKNOWN
    assert "closed 24–26 December." in facts.closure_hints

    facts = extract_temporal_facts(
        f"The exhibition runs December 1–20, 2026. {closed}", region=region, today=today
    )
    assert facts.end_date == "2026-12-20"
    assert facts.temporal_status == TemporalStatus.ACTIVE


def test_temporal_status_boundaries_and_freshness() -> None:
    kr = load_region_pack("kr")
    us = load_region_pack("us")
    today = dt.date(2026, 12, 3)

    # Past end_date -> EXPIRED
    expired = extract_temporal_facts("기간: 2026.11.01 ~ 2026.12.02", region=kr, today=today)
    assert expired.temporal_status == TemporalStatus.EXPIRED

    # Future start_date -> UPCOMING
    upcoming = extract_temporal_facts("기간: 2026.12.10 ~ 2026.12.20", region=kr, today=today)
    assert upcoming.temporal_status == TemporalStatus.UPCOMING

    # Closing soon: 0 to 3 days inclusive
    same_day = extract_temporal_facts("마감일: 2026.12.03", region=kr, today=today)
    assert same_day.temporal_status == TemporalStatus.CLOSING_SOON
    three_days = extract_temporal_facts("마감일: 2026.12.06", region=kr, today=today)
    assert three_days.temporal_status == TemporalStatus.CLOSING_SOON
    four_days = extract_temporal_facts("마감일: 2026.12.07", region=kr, today=today)
    assert four_days.temporal_status == TemporalStatus.ACTIVE

    # Stale published_at with no future end_date -> EXPIRED
    stale = extract_temporal_facts(
        "General announcement with no explicit deadline.",
        region=us,
        today=today,
        published_at="2026-10-01",
        freshness_days=30,
    )
    assert stale.temporal_status == TemporalStatus.EXPIRED

    # Fresh published_at within freshness_days -> ACTIVE
    fresh = extract_temporal_facts(
        "General announcement with no explicit deadline.",
        region=us,
        today=today,
        published_at="2026-11-25",
        freshness_days=30,
    )
    assert fresh.temporal_status == TemporalStatus.ACTIVE

    # Stale published_at WITH a future end_date stays ACTIVE (not stale-expired)
    stale_with_future = extract_temporal_facts(
        "Open until Dec 20, 2026 for submissions.",
        region=us,
        today=today,
        published_at="2026-09-01",
        freshness_days=30,
    )
    assert stale_with_future.end_date == "2026-12-20"
    assert stale_with_future.temporal_status == TemporalStatus.ACTIVE

    # Technical "closed-source" / "recommended" / "not expired" must NOT trigger closure
    tech = extract_temporal_facts(
        "Recommended closed-source tool whose license is not expired.",
        region=us,
        today=today,
    )
    assert tech.closure_markers == []
    assert tech.temporal_status == TemporalStatus.UNKNOWN


def test_temporal_bibliography_citations_and_multi_event_roundup() -> None:
    us = load_region_pack("us")
    kr = load_region_pack("kr")
    today = dt.date(2026, 12, 4)

    wiki = extract_temporal_facts(
        "A cascade of Bloom filters on this closed, finite domain returns no false negatives.\n"
        "References\n[\nedit\n]\n↑ Roelleke, Thomas (2022-05-31). Information Retrieval.\n"
        "Works cited\n[\nedit\n]\nCSR 2009, Novosibirsk, August 18–23, 2009, Proceedings.",
        region=us,
        today=today,
        published_at="2004-04-17T14:13:12Z",
    )
    assert wiki.closure_markers == []
    assert wiki.end_date is None
    assert wiki.temporal_status == TemporalStatus.UNKNOWN

    roundup = extract_temporal_facts(
        "청계천 마켓: 2026. 11. 20.(금) ~ 2027. 1. 10.(일)\n"
        "광화문 마켓: 2026. 12. 11.(금) ~ 2027. 1. 31.(일)",
        region=kr,
        today=today,
    )
    assert roundup.start_date == "2026-11-20"
    assert roundup.temporal_status == TemporalStatus.ACTIVE


def test_temporal_weak_closure_hints_do_not_expire_future_ranges() -> None:
    today = dt.date(2026, 12, 4)

    kr = extract_temporal_facts(
        "광화문 마켓 운영 기간 2026.12.11 ~ 2027.01.10. 일부 체험 프로그램은 조기마감",
        region=load_region_pack("kr"),
        today=today,
    )
    assert kr.temporal_status == TemporalStatus.UPCOMING
    assert kr.closure_markers == []
    assert "조기마감" in kr.closure_hints

    eu = extract_temporal_facts(
        "Berlin Christmas market: 23 Nov 2026 – 3 Jan 2027. Closed on 24 December.",
        region=load_region_pack("eu"),
        today=today,
    )
    assert eu.temporal_status == TemporalStatus.ACTIVE
    assert eu.closure_markers == []
    assert eu.closure_hints

    us_pycon = extract_temporal_facts(
        "PyCon US 2027, May 12-18, 2027. The 2026 call for proposals ended.",
        region=load_region_pack("us"),
        today=today,
    )
    assert us_pycon.temporal_status == TemporalStatus.UPCOMING
    assert us_pycon.closure_markers == []

    us_closed = extract_temporal_facts(
        "Registration is closed. The summit runs May 12-18, 2027.",
        region=load_region_pack("us"),
        today=today,
    )
    assert us_closed.temporal_status == TemporalStatus.EXPIRED
    assert us_closed.closure_markers

    kr_expired = extract_temporal_facts(
        "접수가 마감되었습니다. 행사 기간 2027.01.10 ~ 2027.01.20",
        region=load_region_pack("kr"),
        today=today,
    )
    assert kr_expired.temporal_status == TemporalStatus.EXPIRED

    kr_bracket = extract_temporal_facts(
        "[마감] 겨울 캠프 모집 기간 2026.12.01 ~ 2026.12.20",
        region=load_region_pack("kr"),
        today=today,
    )
    assert kr_bracket.temporal_status == TemporalStatus.EXPIRED

    jp = extract_temporal_facts(
        "受付終了 開催期間 2027年1月10日～2027年1月20日",
        region=load_region_pack("jp"),
        today=today,
    )
    assert jp.temporal_status == TemporalStatus.EXPIRED

    us_no_date = extract_temporal_facts(
        "This venue is closed.",
        region=load_region_pack("us"),
        today=today,
    )
    assert us_no_date.temporal_status == TemporalStatus.EXPIRED

    us_past = extract_temporal_facts(
        "Event Nov 1-2, 2026. Doors closed at 9pm.",
        region=load_region_pack("us"),
        today=today,
    )
    assert us_past.temporal_status == TemporalStatus.EXPIRED

    museum = extract_temporal_facts(
        "City museum. Closed on Mondays.", region=load_region_pack("us"), today=today
    )
    assert museum.temporal_status != TemporalStatus.EXPIRED
    assert museum.closure_markers == []
    assert museum.closure_hints == ["closed"]

    shop = extract_temporal_facts(
        "Free shipping on sales over $50.", region=load_region_pack("us"), today=today
    )
    assert shop.closure_markers == []
    assert shop.temporal_status != TemporalStatus.EXPIRED

    sales_done = extract_temporal_facts(
        "Ticket sales are over. The festival runs May 12-18, 2027.",
        region=load_region_pack("us"),
        today=today,
    )
    assert sales_done.temporal_status == TemporalStatus.EXPIRED


# ---------------------------------------------------------------------------
# 3. store.py tests
# ---------------------------------------------------------------------------


def test_store_ttl_constants_and_ephemeral_mode(tmp_path: Path) -> None:
    assert TTL_BY_TEMPORALITY == {
        Temporality.LIVE_WINDOW: 1800,
        Temporality.VERSIONED: 86400,
        Temporality.EVERGREEN: 604800,
    }

    with PrismStore(ephemeral=True) as store:
        st = store.stats()
        assert st["ephemeral"] is True
        assert st["db_path"] == ":memory:"
        doc = _make_doc("https://example.com/ephemeral")
        store.save_document(doc, ttl_seconds=1800)
        loaded = store.get_cached_document(doc.url, now_ts=doc.fetched_at + 100)
        assert loaded is not None
        assert loaded.title == doc.title

    # Ephemeral store wrote nothing to tmp_path
    assert list(tmp_path.iterdir()) == []


def test_store_wal_document_cache_ttl_and_fts(tmp_path: Path) -> None:
    db_file = tmp_path / "prism.sqlite"
    emb = PrismEmbedder(force_lexical=True)

    with PrismStore(db_file) as store:
        # Verify WAL mode on file-backed DB
        mode = store._conn.execute("PRAGMA journal_mode;").fetchone()[0]
        assert str(mode).lower() == "wal"

        doc1 = _make_doc(
            "https://user:secret@example.com/kr-event?api_key=xyz&id=1",
            title="서울시 시민만족도 설문조사",
            text="서울시 시민만족도조사 참여하고 커피 기프티콘 받으세요.",
            fetched_at=1_700_000_000,
            chunks=[
                PassageChunk(
                    chunk_idx=0,
                    char_start=0,
                    char_end=34,
                    text="서울시 시민만족도조사 참여하고 커피 기프티콘 받으세요.",
                )
            ],
        )
        doc2 = _make_doc(
            "https://example.com/python-guide",
            title="Async Python Guide",
            text="Modern Python asyncio event loop and structured concurrency.",
            fetched_at=1_700_000_000,
            chunks=[
                PassageChunk(
                    chunk_idx=0,
                    char_start=0,
                    char_end=60,
                    text="Modern Python asyncio event loop and structured concurrency.",
                )
            ],
        )

        vecs1 = emb.encode([c.text for c in doc1.chunks], kind="passage")
        store.save_document(doc1, ttl_seconds=1800, chunk_embeddings=vecs1)
        store.save_document(doc2, ttl_seconds=86400)

        # Credentials scrubbed on save and lookup
        hit = store.get_cached_document("https://example.com/kr-event?id=1", now_ts=1_700_001_000)
        assert hit is not None
        assert hit.url == "https://example.com/kr-event?id=1"
        assert "secret" not in hit.url
        assert "api_key" not in hit.url
        assert hit.signals.source_class == SourceClass.OFFICIAL_OR_GOV
        assert len(hit.chunks) == 1

        # Expired TTL returns None
        assert (
            store.get_cached_document("https://example.com/kr-event?id=1", now_ts=1_700_001_800)
            is None
        )
        # Longer TTL still cached
        assert (
            store.get_cached_document("https://example.com/python-guide", now_ts=1_700_050_000)
            is not None
        )

        # FTS5 English query + punctuation safety
        en_hits = store.search_chunks_fts("Python asyncio (event-loop)?")
        assert len(en_hits) == 1
        assert en_hits[0]["url"] == "https://example.com/python-guide"
        assert en_hits[0]["score"] > 0

        # FTS5 URL filtering
        assert store.search_chunks_fts("Python", urls=["https://example.com/kr-event?id=1"]) == []
        assert (
            len(store.search_chunks_fts("Python", urls=["https://example.com/python-guide"])) == 1
        )

        # Korean FTS + compound substring fallback ("만족도" inside "시민만족도조사")
        kr_hits = store.search_chunks_fts("기프티콘")
        assert len(kr_hits) == 1
        assert kr_hits[0]["url"] == "https://example.com/kr-event?id=1"

        sub_hits = store.search_chunks_fts("만족도")
        assert len(sub_hits) == 1
        assert sub_hits[0]["url"] == "https://example.com/kr-event?id=1"

        # Empty / punctuation-only queries return [] cleanly
        assert store.search_chunks_fts("   ") == []
        assert store.search_chunks_fts("--- ??? !!!") == []

    # Re-open verifies persistence across sessions
    with PrismStore(db_file) as reopened:
        assert reopened.stats()["documents"] == 2
        assert (
            reopened.get_cached_document("https://example.com/python-guide", now_ts=1_700_000_500)
            is not None
        )


def test_store_frontiers_queries_and_evidence() -> None:
    emb = PrismEmbedder(force_lexical=True)
    with PrismStore(ephemeral=True) as store:
        fid = store.create_frontier(
            goal="2026년 12월 설문조사 이벤트",
            axes={"temporality": Temporality.LIVE_WINDOW, "region": "kr"},
            constraints={"must_be_active": True},
        )
        assert re.fullmatch(r"fr_[0-9a-f]{8}", fid)

        fr = store.get_frontier(fid)
        assert fr is not None
        assert fr["goal"] == "2026년 12월 설문조사 이벤트"
        assert fr["current_ring"] == 0
        assert fr["axes"]["temporality"] == "live_window"
        assert store.get_frontier("fr_deadbeef") is None

        signals = EmergentSignals(
            discovered_terms=[TermCandidate(canonical_en="spotlight effect", confidence=0.9)],
            emergent_phrases=["기프티콘 증정"],
        )
        store.update_frontier(
            fid,
            current_ring=1,
            seen_urls=["https://a.example/1", "https://a.example/1", "https://b.example/2"],
            emergent_signals=signals,
        )
        fr_updated = store.get_frontier(fid)
        assert fr_updated is not None
        assert fr_updated["current_ring"] == 1
        assert fr_updated["seen_urls"] == ["https://a.example/1", "https://b.example/2"]
        assert fr_updated["emergent_signals"]["emergent_phrases"] == ["기프티콘 증정"]

        qvec = emb.encode(["2026년 12월 설문조사 이벤트"], kind="query")[0]
        store.record_frontier_query(
            fid,
            ring=0,
            query_text="2026년 12월 설문조사 이벤트",
            query_embedding=qvec,
            providers=["naver_web", "gnews_rss"],
            hit_count=14,
        )
        store.record_frontier_query(
            fid,
            ring=1,
            query_text="연말 만족도 조사 경품",
            query_embedding=None,
            providers=["bing_web"],
            hit_count=6,
        )

        queries = store.list_frontier_queries(fid)
        assert len(queries) == 2
        assert queries[0]["ring"] == 0
        assert queries[0]["providers"] == ["naver_web", "gnews_rss"]
        assert queries[0]["hit_count"] == 14
        assert isinstance(queries[0]["query_embedding"], np.ndarray)
        assert cosine_similarity(queries[0]["query_embedding"], qvec) > 0.9999
        assert queries[1]["query_embedding"] is None

        # Embedding integrates directly with PrismEmbedder.is_duplicate_query
        is_dup, _ = emb.is_duplicate_query(
            "2026년 12월 설문조사 이벤트",
            [q["query_embedding"] for q in queries if q["query_embedding"] is not None],
        )
        assert is_dup is True

        # Evidence bundle round-trip
        ev_id = store.save_evidence(
            tool_name="search_frontier",
            payload={"valid_count": 5, "urls": ["https://a.example/1"]},
            frontier_id=fid,
        )
        assert re.fullmatch(r"ev_[0-9a-f]{8}", ev_id)
        ev = store.get_evidence(ev_id)
        assert ev is not None
        assert ev["frontier_id"] == fid
        assert ev["tool_name"] == "search_frontier"
        assert ev["payload"]["valid_count"] == 5
        assert store.get_evidence("ev_00000000") is None


def test_store_provider_health_circuit_breaker_and_utc_midnight() -> None:
    base_ts = int(dt.datetime(2026, 12, 3, 15, 30, 0, tzinfo=dt.UTC).timestamp())
    next_midnight_ts = int(dt.datetime(2026, 12, 4, 0, 0, 0, tzinfo=dt.UTC).timestamp())

    with PrismStore(ephemeral=True) as store:
        assert store.is_benched("bing_web", now_ts=base_ts) is False

        # 1st and 2nd timeout failures do not bench yet; 3rd trips circuit breaker
        store.record_failure("bing_web", ErrorCode.TIMEOUT.value, now_ts=base_ts)
        assert store.is_benched("bing_web", now_ts=base_ts) is False
        store.record_failure("bing_web", ErrorCode.TIMEOUT.value, now_ts=base_ts + 1)
        assert store.is_benched("bing_web", now_ts=base_ts + 1) is False
        store.record_failure("bing_web", ErrorCode.TIMEOUT.value, now_ts=base_ts + 2)
        assert store.is_benched("bing_web", now_ts=base_ts + 2) is True

        # Success resets breaker
        store.record_success("bing_web", now_ts=base_ts + 10)
        assert store.is_benched("bing_web", now_ts=base_ts + 10) is False

        # retry_after_s benches immediately for requested window
        store.record_failure(
            "naver_web", ErrorCode.RATE_LIMITED.value, retry_after_s=120, now_ts=base_ts
        )
        assert store.is_benched("naver_web", now_ts=base_ts + 119) is True
        assert store.is_benched("naver_web", now_ts=base_ts + 120) is False

        # OpenAlex UTC midnight benching
        store.record_failure(
            "openalex",
            ErrorCode.RATE_LIMITED.value,
            bench_until_utc_midnight=True,
            now_ts=base_ts,
        )
        assert store.is_benched("openalex", now_ts=next_midnight_ts - 1) is True
        assert store.is_benched("openalex", now_ts=next_midnight_ts) is False


def test_store_lru_prune_and_clear_cache(tmp_path: Path) -> None:
    db_file = tmp_path / "lru.sqlite"
    with PrismStore(db_file, max_cache_mb=1) as store:
        # Save 8 large documents (~80 KB text => ~240 KB stored each => ~1.9 MB > 1 MB cap)
        payload = "PrismSearchCachePayload " * 3_500
        for i in range(8):
            url = f"https://example.com/doc-{i}"
            doc = _make_doc(url, title=f"Doc {i}", text=payload, fetched_at=1_700_000_000 + i * 10)
            store.save_document(doc, ttl_seconds=86400)

        # Touch doc-0 so it becomes MOST recently used and survives LRU eviction
        hot = store.get_cached_document("https://example.com/doc-0", now_ts=1_700_005_000)
        assert hot is not None

        pruned = store.prune_if_needed(now_ts=1_700_005_001)
        assert pruned > 0
        # Recently accessed doc-0 survived while oldest untouched doc-1 was evicted
        assert (
            store.get_cached_document("https://example.com/doc-0", now_ts=1_700_005_002) is not None
        )
        assert store.get_cached_document("https://example.com/doc-1", now_ts=1_700_005_002) is None

        # clear_cache wipes everything
        store.clear_cache()
        st = store.stats()
        assert st["documents"] == 0
        assert st["chunks"] == 0
        assert st["frontiers"] == 0
        assert st["evidence_bundles"] == 0


def test_temporal_yearless_range_follows_newer_year_in_title_or_url() -> None:
    today = dt.date(2026, 12, 6)
    us = load_region_pack("us")
    body = (
        "New York Christmas: 2026 NYC Holiday Season Guide\n"
        "From November 12 through December 24, the Union Square Holiday Market fills the square."
    )
    hint = (
        "New York Christmas: 2026 NYC Holiday Season Guide "
        "https://mychristmasinnewyork.com/new-york-christmas-2026-dates-events/"
    )

    refreshed = extract_temporal_facts(
        body, region=us, today=today, published_at="2024-05-15", year_hint=hint
    )
    assert refreshed.temporal_status == TemporalStatus.ACTIVE
    assert (refreshed.start_date, refreshed.end_date) == ("2026-11-12", "2026-12-24")
    assert refreshed.published_at == "2024-05-15"

    # Without a hint, the publication year still anchors the range.
    stale = extract_temporal_facts(body, region=us, today=today, published_at="2024-05-15")
    assert stale.temporal_status == TemporalStatus.EXPIRED
    assert stale.end_date == "2024-12-24"

    # A season named "2026-2027" anchors to its first year.
    season = extract_temporal_facts(
        "From November 12 through December 24 the market is open.",
        region=us,
        today=today,
        published_at="2024-05-15",
        year_hint="NYC Christmas Markets 2026-2027: Dates",
    )
    assert season.end_date == "2026-12-24"

    # Older years, years after next year and digits inside longer numbers are ignored.
    for ignored in ("Since 2019: holiday guide", "Plans for 2031", "/article/beta202612030067"):
        facts = extract_temporal_facts(
            body.splitlines()[1],
            region=us,
            today=today,
            published_at="2024-05-15",
            year_hint=ignored,
        )
        assert facts.end_date == "2024-12-24", ignored


def test_html_document_uses_title_year_for_yearless_dates() -> None:
    from prism_search.fetcher import parse_html_to_document

    url = "https://guide.example.com/holiday-markets/"
    html = (
        "<html><head><title>2026 Holiday Market Guide</title>"
        '<meta property="article:published_time" content="2024-05-15T09:00:00Z"></head>'
        "<body><article><h1>2026 Holiday Market Guide</h1>"
        "<p>From November 12 through December 24, the Union Square Holiday Market fills the "
        "square with handcrafted gifts, festive food and seasonal drinks for every visitor.</p>"
        "</article></body></html>"
    )
    doc = parse_html_to_document(
        url=url,
        final_url=url,
        html=html,
        region=load_region_pack("us"),
        today=dt.date(2026, 12, 6),
    )
    assert doc.temporal.end_date == "2026-12-24"
    assert doc.temporal.temporal_status == TemporalStatus.ACTIVE
