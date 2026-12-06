import string

from prism_search.providers.wikipedia import encyclopedia_query


def test_short_english_name_passes_through():
    """A short English name has too few content words to rewrite."""
    assert encyclopedia_query("Bloom filter") == "Bloom filter"


def test_quoted_phrases_pass_through():
    """Double-quoted phrases count as search syntax and disable rewriting."""
    text = '"bloom filter" how does the probabilistic data structure reduce false positives'
    assert encyclopedia_query(text) == text


def test_long_english_question_becomes_or_query():
    """A long English question is rewritten as an any-word OR query."""
    question = "How does a bloom filter reduce the false positive rate in practice"
    result = encyclopedia_query(question)
    assert " OR " in result
    parts = result.split(" OR ")
    for part in parts:
        assert part in question
        assert len(part) != 1


def test_long_korean_sentence_becomes_or_query():
    """A long Korean sentence is rewritten into parts found in the original."""
    sentence = "고양이는 창문가에 앉아서 바깥을 조용히 바라보고 있다"
    result = encyclopedia_query(sentence)
    assert " OR " in result
    for part in result.split(" OR "):
        assert part in sentence


def test_japanese_sentence_clauses_become_or_parts():
    """A long unsegmented Japanese sentence splits into three OR parts."""
    sentence = "東京は日本の首都です、大阪は大きな都市です、京都は古い都です。"
    result = encyclopedia_query(sentence)
    parts = result.split(" OR ")
    assert len(parts) == 3


def test_repeated_words_are_deduplicated_and_capped():
    """Repeated words appear once and the output never exceeds twelve parts."""
    pairs = list(zip(string.ascii_lowercase, string.ascii_lowercase[1:], strict=False))[:20]
    words = ["alpha" + a + b for a, b in pairs]
    assert len(words) == 20
    text = " ".join(words * 2)
    parts = encyclopedia_query(text).split(" OR ")
    assert len(parts) <= 12
    assert len(parts) == len(set(parts))
    for part in parts:
        assert part in text
