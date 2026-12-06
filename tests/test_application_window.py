"""A labelled sign-up window outranks unlabelled dates elsewhere on the page.

Examples come from different kinds of pages (contest, job post, CFP, grant), so the
rule is not tied to one vertical.
"""

from __future__ import annotations

import datetime as dt

from prism_search.contracts import TemporalStatus
from prism_search.regions import load_region_pack
from prism_search.temporal import extract_temporal_facts

TODAY = dt.date(2026, 12, 4)


def test_kr_contest_page_own_window_beats_sidebar_listing() -> None:
    text = (
        "| 참가대상 | 대학생 , 일반인 |\n| 접수기간 | 2026.10.05 ~ 2026.11.08 |\n"
        "| 심사기간 | 2026.11.21 |\n다른 공모전\n접수 12.01~01.05 심사 01.06~01.20"
    )
    f = extract_temporal_facts(text, region=load_region_pack("kr"), today=TODAY)
    assert (f.start_date, f.end_date) == ("2026-10-05", "2026-11-08")
    assert f.temporal_status == TemporalStatus.EXPIRED


def test_kr_job_post_deadline_label() -> None:
    text = "서류 접수 마감: 2026.11.30 까지\n근무 기간 2027.01.02 ~ 2027.06.30"
    f = extract_temporal_facts(text, region=load_region_pack("kr"), today=TODAY)
    assert f.end_date == "2026-11-30"
    assert f.temporal_status == TemporalStatus.EXPIRED


def test_en_cfp_window_beats_conference_dates() -> None:
    text = (
        "PyData Example 2027 takes place 2027-04-10 to 2027-04-12.\n"
        "Call for Proposals: 2026-10-01 to 2026-12-20. Submit your talk."
    )
    f = extract_temporal_facts(text, region=load_region_pack("us"), today=TODAY)
    # The conference range comes first in reading order but is not labelled.
    assert (f.start_date, f.end_date) == ("2026-10-01", "2026-12-20")
    assert f.temporal_status == TemporalStatus.ACTIVE


def test_jp_grant_application_period() -> None:
    text = "事業実施期間 2027年4月1日〜2028年3月31日\n募集期間：2026年11月1日〜2026年11月28日"
    f = extract_temporal_facts(text, region=load_region_pack("jp"), today=TODAY)
    assert f.end_date == "2026-11-28"
    assert f.temporal_status == TemporalStatus.EXPIRED


def test_label_followed_by_other_numbers_is_not_bound() -> None:
    # "등록 3,000명" is a count, not a window; the event range must still win.
    text = "누적 등록 3,000명 돌파! 행사 기간 2026.12.10 ~ 2026.12.12"
    f = extract_temporal_facts(text, region=load_region_pack("kr"), today=TODAY)
    assert (f.start_date, f.end_date) == ("2026-12-10", "2026-12-12")
    assert f.temporal_status == TemporalStatus.UPCOMING


def test_no_label_keeps_previous_behaviour() -> None:
    text = "이벤트 기간: 2026.12.01 ~ 2026.12.20 참여하세요"
    f = extract_temporal_facts(text, region=load_region_pack("kr"), today=TODAY)
    assert (f.start_date, f.end_date) == ("2026-12-01", "2026-12-20")


def test_package_release_date_is_not_an_expiration() -> None:
    from prism_search.fetcher import parse_html_to_document

    url = "https://pypi.org/project/example-package/"
    doc = parse_html_to_document(
        url=url,
        final_url=url,
        html=(
            "<html><head><title>Example Package</title></head><body><main>"
            "<p>Released: Nov 26, 2026</p><p>Latest release of Example Package.</p>"
            "</main></body></html>"
        ),
        region=load_region_pack("us"),
        today=TODAY,
    )
    assert doc.temporal.temporal_status == TemporalStatus.UNKNOWN
    assert doc.temporal.date_basis == "publication"
    assert doc.temporal.published_at == "2026-11-26"
    assert doc.temporal.end_date is None


def test_unlabelled_dates_do_not_prove_an_active_window() -> None:
    region = load_region_pack("us")
    for date in ("2026-11-26", "2026-12-06", "2027-02-05"):
        facts = extract_temporal_facts(f"Report index: {date}", region=region, today=TODAY)
        assert facts.date_basis == "standalone"
        assert facts.observed_date_span == date
        assert facts.end_date is None
        assert facts.observed_deadline_span is None
        assert facts.temporal_status == TemporalStatus.UNKNOWN


def test_technical_closure_word_does_not_expire_the_source() -> None:
    facts = extract_temporal_facts(
        "Connections are closed by the caller.",
        region=load_region_pack("us"),
        today=TODAY,
        published_at="2026-11-26",
    )
    assert facts.temporal_status == TemporalStatus.UNKNOWN
    assert facts.closure_markers == []
    assert "closed" in facts.closure_hints
