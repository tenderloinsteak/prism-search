"""Cross-host title term extraction over small fake document sets."""

import re

from prism_search.signals import extract_title_terms


def test_korean_compound_with_particle_keeps_core_name():
    """A shared Korean compound loses its particle but not its core name."""
    docs = [
        (
            "a.example",
            "하지불안증후군의 원인",
            "하지불안증후군은 밤에 다리에 불편한 감각을 만든다.",
        ),
        ("b.example", "하지불안증후군 치료", "하지불안증후군의 치료법을 정리했다."),
    ]
    terms = extract_title_terms(docs, ["밤에 다리가 저려 잠을 못 자는 이유"])
    surfaces = [surface for surface, _ in terms]
    assert ("하지불안증후군", 2) in terms
    assert "하지불안" not in surfaces
    assert not any(
        surface.startswith("하지불안") and surface != "하지불안증후군" for surface in surfaces
    )


def test_japanese_name_has_no_hiragana_edges():
    """A shared Japanese term is cut free of trailing hiragana particles."""
    docs = [
        ("a.example", "パニック障害とは", "パニック障害は突然の強い不安を伴う。"),
        ("b.example", "パニック障害の原因", "パニック障害の主な原因を解説する。"),
    ]
    terms = extract_title_terms(docs, ["夜中に突然目が覚める理由"])
    assert ("パニック障害", 2) in terms
    hiragana = re.compile(r"[\u3040-\u309f]")
    assert all(
        not hiragana.match(surface[0]) and not hiragana.match(surface[-1]) for surface, _ in terms
    )


def test_unit_on_single_host_is_not_returned():
    """A unit repeated only within one host fails the cross-host requirement."""
    docs = [
        ("a.example", "하지불안증후군 진단기준", "하지불안증후군은 야간 다리 불편감을 만든다."),
        ("a.example", "하지불안증후군 생활관리", "생활관리 방법을 정리한다."),
        ("b.example", "수면무호흡증 자가진단", "수면무호흡증은 코골이와 주간 졸림을 동반한다."),
    ]
    assert extract_title_terms(docs, ["야간 다리 불편감"]) == []


def test_query_terms_and_particle_variants_are_excluded():
    """Titles sharing a query word or its particle variant do not yield terms."""
    docs = [
        ("a.example", "렘수면행동장애 원인과 증상", "렘수면행동장애는 수면 중 행동을 동반한다."),
        ("b.example", "렘수면행동장애 원인과 치료", "렘수면행동장애의 원인과 치료를 다룬다."),
    ]
    terms = extract_title_terms(docs, ["수면 중 행동 이상 원인을 알려줘"])
    surfaces = [surface for surface, _ in terms]
    assert ("렘수면행동장애", 2) in terms
    assert not any("원인" in surface for surface in surfaces)


def test_template_title_absent_from_bodies_is_dropped():
    """A site-label title shared by hosts but missing from bodies yields nothing."""
    docs = [
        ("a.example", "Source", "The Han river carries sediment through the valley."),
        ("b.example", "Source", "Rivers flood in spring and expose the floodplain."),
    ]
    assert extract_title_terms(docs, ["river sediment transport"]) == []


def test_case_insensitive_english_name_returned_once():
    """A multi-word English name shared across hosts is deduplicated case-insensitively."""
    docs = [
        (
            "a.example",
            "Restless Legs Syndrome: causes and relief",
            "Restless Legs Syndrome often worsens at night.",
        ),
        (
            "b.example",
            "Restless legs syndrome in adults",
            "Restless Legs Syndrome affects sleep quality.",
        ),
    ]
    terms = extract_title_terms(docs, ["leg twitching at night"])
    assert len(terms) == 1
    surface, host_count = terms[0]
    assert surface.casefold() == "restless legs syndrome"
    assert host_count == 2


def test_results_ordered_by_host_count_descending():
    """A term supported by three hosts ranks above one supported by two."""
    docs = [
        ("a.example", "Panic Disorder overview", "Panic Disorder brings sudden overwhelming fear."),
        (
            "b.example",
            "Understanding Panic Disorder",
            "Panic Disorder can be treated with therapy.",
        ),
        ("c.example", "Panic Disorder treatment", "Panic Disorder treatment includes therapy."),
        (
            "d.example",
            "Social Anxiety explained",
            "Social Anxiety centers on fear of judgment.",
        ),
        (
            "e.example",
            "Social Anxiety support",
            "Social Anxiety support groups help many people.",
        ),
    ]
    terms = extract_title_terms(docs, ["sudden overwhelming fear and racing heart"])
    assert terms == [("Panic Disorder", 3), ("Social Anxiety", 2)]
