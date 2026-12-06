"""Term candidates: one slot per concept, and names rather than article titles."""

from contextlib import contextmanager
from dataclasses import dataclass, field

import httpx
import numpy as np

from prism_search.contracts import SearchHit, TermCandidate
from prism_search.embedder import PrismEmbedder
from prism_search.pipelines import frontier
from prism_search.pipelines.frontier import _distinct_terms, _is_goal_echo, _is_name
from prism_search.providers import ProviderResult
from prism_search.store import PrismStore


def test_case_and_source_copies_fold_into_the_first_candidate():
    ranked = [
        TermCandidate(canonical_en="Derealization", wikidata_qid="Q1", confidence=0.6),
        TermCandidate(
            canonical_local="derealization", provider_hits=["page_titles"], confidence=0.7
        ),
        TermCandidate(canonical_en="Depersonalization", aliases=["depersonalisation"]),
        TermCandidate(canonical_en="Derealization.", aliases=["Entfremdungserleben"]),
    ]
    out = _distinct_terms(ranked)
    assert [t.canonical_en for t in out] == ["Derealization", "Depersonalization"]
    assert out[0].wikidata_qid == "Q1"
    assert out[0].confidence == 0.7
    assert out[0].aliases == ["Entfremdungserleben"]
    assert out[0].provider_hits == ["page_titles"]


def test_shared_local_name_merges_and_keeps_other_labels_as_aliases():
    ranked = [
        TermCandidate(canonical_local="빛"),
        TermCandidate(canonical_en="Light", canonical_local="빛", wikidata_qid="Q9128"),
        TermCandidate(canonical_en="Refraction", canonical_local="굴절"),
    ]
    out = _distinct_terms(ranked)
    assert len(out) == 2
    assert out[0].canonical_en == "Light" and out[0].wikidata_qid == "Q9128"
    assert out[1].canonical_local == "굴절"


def test_alias_overlap_alone_does_not_merge_distinct_concepts():
    ranked = [
        TermCandidate(canonical_en="Panic disorder", aliases=["panic"]),
        TermCandidate(canonical_en="Panic attack", aliases=["panic"]),
    ]
    assert len(_distinct_terms(ranked)) == 2


def test_article_titles_are_not_names():
    title = (
        "Phänologie und Populationsdynamik der Kurzflügeligen Beißschrecke "
        "(Metrioptera brachyptera) entlang eines Höhengradienten"
    )
    assert not _is_name(TermCandidate(canonical_local=title))
    assert _is_name(TermCandidate(canonical_en="Depersonalization-derealization disorder"))
    assert _is_name(TermCandidate(canonical_en=title, canonical_local="Phänologie"))
    assert not _is_name(TermCandidate())


def test_goal_echo_detection_respects_boundaries_and_qualifiers():
    kr_goal = "물 밖에서 볼 때 물속의 곧은 빨대가 수면에서 꺾여 보인다. 빛이 두 물질의 경계를 지날 때 생기는 현상은?"
    assert _is_goal_echo(TermCandidate(canonical_local="빛", canonical_en="Light"), kr_goal)
    assert not _is_goal_echo(TermCandidate(canonical_local="음"), "처음 배운 단어")
    assert not _is_goal_echo(
        TermCandidate(canonical_local="굴절", canonical_en="Refraction"), kr_goal
    )

    en_goal = "starting a new word experience"
    assert not _is_goal_echo(TermCandidate(canonical_en="art"), en_goal)
    assert _is_goal_echo(TermCandidate(canonical_en="experience"), en_goal)

    de_goal = "Wann Pflanzen blühen, Blätter treiben und Früchte reifen"
    assert not _is_goal_echo(
        TermCandidate(canonical_en="Phenology", canonical_local="Phänologie"), de_goal
    )
    assert _is_goal_echo(TermCandidate(canonical_local="Pflanzen (Biologie)"), de_goal)


@dataclass
class _FakeTermsProvider:
    urls: dict[str, list[str]]
    terms_by_query: dict[str, list[TermCandidate]] = field(default_factory=dict)
    name: str = "bing_web"

    async def search(self, pq):
        return ProviderResult(
            self.name,
            [SearchHit(url=u, provider=self.name) for u in self.urls.get(pq.query, [])],
            self.terms_by_query.get(pq.query, []),
        )


def _html(text: str) -> str:
    return (
        f"<html><head><title>Doc</title></head><body><article><p>{text}</p></article></body></html>"
    )


@contextmanager
def _offline_deps(monkeypatch, provider, embedder):
    original = frontier.fetch_safe_document

    async def offline_fetch(url, **kwargs):
        return await original(url, resolve_dns=False, **kwargs)

    monkeypatch.setattr(frontier, "fetch_safe_document", offline_fetch)
    with PrismStore(ephemeral=True) as store:
        yield {"store": store, "embedder": embedder, "providers": {provider.name: provider}}


async def test_lexical_expansion_keeps_goal_matching_term_in_top_5(monkeypatch):
    goal = "temps du français avec auxiliaire au présent et participe passé"
    url0 = "https://grammar.example/passe-compose"
    url1 = "https://grammar.example/conjugaison"
    gold = TermCandidate(
        canonical_en="Passé composé",
        canonical_local="Passé composé en français",
        definition_snippet="Temps du français qui associe auxiliaire au présent et participe passé.",
        confidence=0.65,
    )
    ring1_noise = [
        TermCandidate(
            canonical_en=f"Tangent topic {i}",
            definition_snippet="Unrelated lexical entry from follow up.",
            confidence=0.95 - 0.01 * i,
        )
        for i in range(6)
    ]
    provider = _FakeTermsProvider(
        urls={goal: [url0], "Conjugaison": [url1]},
        terms_by_query={goal: [gold], "Conjugaison": ring1_noise},
    )
    pages = {
        url0: "Le passé composé associe un auxiliaire au présent et un participe passé.",
        url1: "La terminologie grammaticale et tangent topic 0 1 2 3 4 5 en conjugaison.",
    }
    with _offline_deps(monkeypatch, provider, PrismEmbedder(force_lexical=True)) as deps:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda r: httpx.Response(200, text=_html(pages[str(r.url)]))
            )
        ) as client:
            first = await frontier.search_frontier(
                goal, discovery_mode="fuzzy_vocab", target_yield=3, client=client, **deps
            )
            second = await frontier.expand_frontier(
                first.frontier_id, next_queries=["Conjugaison"], client=client, **deps
            )
    top5 = [t.canonical_en for t in second.emergent_signals.discovered_terms[:5]]
    assert "Passé composé" in top5


class _DeterministicNeuralEmbedder(PrismEmbedder):
    """Offline stub mimicking E5 margins where definitions match the goal better than bare names."""

    def __init__(self, vectors: dict[str, list[float]]) -> None:
        super().__init__(force_lexical=False)
        self._vectors = {k: np.asarray(v, dtype=np.float32) for k, v in vectors.items()}

    @property
    def scoring_mode(self) -> str:
        return "fake-onnx"

    def for_search(self) -> "_DeterministicNeuralEmbedder":
        return self

    def encode(self, texts: list[str], *, kind: str = "passage") -> np.ndarray:
        rows = []
        for text in texts:
            vec = self._vectors.get("__EMPTY__") if text == "" else None
            if vec is None:
                for key, arr in self._vectors.items():
                    if key != "__EMPTY__" and key in text:
                        vec = arr
                        break
            if vec is None:
                vec = np.asarray([0.0, 0.0, 1.0], dtype=np.float32)
            norm = float(np.linalg.norm(vec))
            rows.append((vec / norm) if norm > 0 else vec)
        return np.stack(rows, axis=0)


async def test_neural_ranking_uses_definition_and_downranks_goal_echo(monkeypatch):
    goal = "Wann Pflanzen blühen, Blätter treiben und Früchte reifen; 빛이 꺾이는 현상"
    url = "https://science.example/phenology"
    target_concept = TermCandidate(
        canonical_en="Phenology",
        canonical_local="Phänologie",
        definition_snippet="Forschungsgebiet zu Blüte, Blattaustrieb und Fruchtreife.",
        confidence=0.70,
    )
    bare_echo = TermCandidate(
        canonical_en="Light",
        canonical_local="빛",
        definition_snippet="Visible electromagnetic radiation.",
        confidence=0.90,
    )
    noise_leaf = TermCandidate(
        canonical_en="Leaf",
        canonical_local="Blatt (Pflanze)",
        definition_snippet="Organ der Photosynthese.",
        confidence=0.88,
    )
    # Vector axes: [goal_match, empty_query_bias, neutral]
    vectors = {
        "__EMPTY__": [0.0, 1.0, 0.0],
        goal: [1.0, 0.0, 0.0],
        "Forschungsgebiet zu Blüte": [0.90, 0.05, 0.43],  # full_margin = 0.85
        "Phänologie": [0.20, 0.05, 0.98],  # bare name_margin = 0.15
        "Visible electromagnetic": [0.22, 0.05, 0.97],  # echo full_margin = 0.17
        "빛": [0.40, 0.05, 0.91],  # bare name_margin = 0.35 (higher than bare Phänologie!)
        "Organ der Photosynthese": [0.25, 0.05, 0.97],  # full_margin = 0.20
        "Blatt": [0.42, 0.05, 0.90],  # bare name_margin = 0.37
        "Phänologie und Blatt": [0.90, 0.05, 0.43],
    }
    emb = _DeterministicNeuralEmbedder(vectors)
    provider = _FakeTermsProvider(
        urls={goal: [url]},
        terms_by_query={goal: [bare_echo, noise_leaf, target_concept]},
    )
    with _offline_deps(monkeypatch, provider, emb) as deps:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda r: httpx.Response(
                    200,
                    text=_html("Phänologie und Blatt beschreiben Pflanzen, Blüte und 빛."),
                )
            )
        ) as client:
            out = await frontier.search_frontier(
                goal, discovery_mode="fuzzy_vocab", target_yield=1, client=client, **deps
            )
    ordered = [t.canonical_en for t in out.emergent_signals.discovered_terms]
    assert ordered[0] == "Phenology"
    assert ordered.index("Leaf") < ordered.index("Light")


async def test_pre_cap_dedup_prevents_duplicate_terms_crowding_out_new_concepts(monkeypatch):
    goal = "mnemonic clues"
    url0 = "https://study.example/one"
    url1 = "https://study.example/two"
    dup_flood = [
        TermCandidate(canonical_en="Repeated Concept", confidence=0.95 - 0.001 * i)
        for i in range(65)
    ]
    novel = TermCandidate(canonical_en="Retrieval practice", confidence=0.50)
    provider = _FakeTermsProvider(
        urls={goal: [url0], "follow up": [url1]},
        terms_by_query={goal: [], "follow up": [*dup_flood, novel]},
    )
    pages = {
        url0: "Mnemonic clues help students recall material.",
        url1: "Mnemonic clues with retrieval practice and repeated concept improve memory.",
    }
    with _offline_deps(monkeypatch, provider, PrismEmbedder(force_lexical=True)) as deps:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda r: httpx.Response(200, text=_html(pages[str(r.url)]))
            )
        ) as client:
            first = await frontier.search_frontier(
                goal, discovery_mode="fuzzy_vocab", target_yield=3, client=client, **deps
            )
            second = await frontier.expand_frontier(
                first.frontier_id, next_queries=["follow up"], client=client, **deps
            )
    names = [t.canonical_en for t in second.emergent_signals.discovered_terms]
    assert "Retrieval practice" in names
    assert names.count("Repeated Concept") == 1


async def test_corroborated_wiki_term_keeps_definition_margin_and_filters_meta_titles(monkeypatch):
    import numpy as np

    goal = "siren pitch drops after ambulance passes physics phenomenon"
    wiki_url = "https://en.wikipedia.org/wiki/Doppler_effect"
    other_url = "https://en.wikipedia.org/wiki/Thermodynamics"

    class _CorrobEmbedder(PrismEmbedder):
        scoring_mode = "fake-onnx"
        _vectors = {
            goal: [1.0, 0.0, 0.0],
            "": [0.3, 0.9, 0.0],
            # Bare Doppler effect name alone has smaller margin than Thermodynamics,
            # EXCEPT its rich definition_snippet has strong semantic alignment (+0.45 margin)!
            "Doppler effect": [0.35, 0.90, 0.25],
            "Thermodynamics": [0.55, 0.80, 0.20],
            "List of ambulances": [0.95, 0.10, 0.0],
            "Siren (disambiguation)": [0.95, 0.10, 0.0],
            "Doppler effect Change in wave frequency when moving source siren passes": [
                0.90,
                0.20,
                0.30,
            ],
            "Thermodynamics Heat transfer and equilibrium": [0.55, 0.80, 0.20],
        }

        def for_search(self):
            return self

        def encode(self, texts, *, kind="passage"):
            rows = []
            for t in texts:
                vec = self._vectors.get(t)
                if vec is None:
                    for key, cand in self._vectors.items():
                        if key and key in t:
                            vec = cand
                            break
                if vec is None:
                    vec = [0.4, 0.85, 0.1]
                arr = np.asarray(vec, dtype=np.float32)
                rows.append(arr / float(np.linalg.norm(arr)))
            return np.stack(rows, axis=0)

    corrob_term = TermCandidate(
        canonical_en="Doppler effect",
        definition_snippet="Change in wave frequency when moving source siren passes",
        confidence=0.88,
        provider_hits=["wikipedia", "page_titles"],
    )
    broad_term = TermCandidate(
        canonical_en="Thermodynamics",
        definition_snippet="Heat transfer and equilibrium",
        confidence=0.85,
        provider_hits=["wikipedia"],
    )
    list_term = TermCandidate(
        canonical_en="List of ambulances",
        definition_snippet="List of ambulance models.",
        confidence=0.90,
        provider_hits=["wikipedia"],
    )
    disambig_term = TermCandidate(
        canonical_en="Siren (disambiguation)",
        definition_snippet="Disambiguation links.",
        confidence=0.90,
        provider_hits=["wikipedia"],
    )
    provider = _FakeTermsProvider(
        urls={goal: [wiki_url, other_url]},
        terms_by_query={goal: [broad_term, corrob_term, list_term, disambig_term]},
    )
    pages = {
        wiki_url: "Doppler effect explains why an ambulance siren pitch drops as it passes.",
        other_url: "Thermodynamics describes heat transfer.",
    }
    with _offline_deps(monkeypatch, provider, _CorrobEmbedder(force_lexical=False)) as deps:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda r: httpx.Response(200, text=_html(pages[str(r.url)]))
            )
        ) as client:
            out = await frontier.search_frontier(
                goal, discovery_mode="fuzzy_vocab", target_yield=1, client=client, **deps
            )
    ordered = [t.canonical_en for t in out.emergent_signals.discovered_terms]
    assert ordered[0] == "Doppler effect"
    assert "List of ambulances" not in ordered
    assert "Siren (disambiguation)" not in ordered
