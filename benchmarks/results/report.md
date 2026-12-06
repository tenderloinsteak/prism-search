# Paired multilingual benchmark

Collected from 2026-12-04T06:38:12+00:00 to 2026-12-04T06:41:42+00:00 with anonymous providers and the `lexical_fallback` scorer. See [the protocol](../README.md) for definitions and limits.

| Metric | Single shot | Progressive |
|---|---:|---:|
| Active-Yield@8 | 11/72 (15.28%) | 22/72 (30.56%) |
| Expired leak | 0/11 (0.00%) | 0/22 (0.00%) |
| Repost collapse (exact copies) | N/A (0 eligible) | N/A (0 eligible) |
| Term Recall@5 | 10/16 (62.50%) | 10/16 (62.50%) |

| Coverage | Single shot | Progressive |
|---|---:|---:|
| Cases returning a result | 30 | 34 |
| Returned items at 8 | 147 | 183 |
| Documents fetched | 705 | 1155 |
| Provider attempts | 792 | 1718 |
| Cases meeting saturation | 11 | 15 |
| Case-level exceptions | 0 | 0 |

### Raw Ring 0 ablation

These are the first eight successfully fetched candidates in completion order, before relevance, temporal, ranking, and repost filters. Repost suppression uses the entire raw candidate pool. This comparison shares the same upstream requests.

| Metric | Raw Ring 0 | Postprocessed Ring 0 |
|---|---:|---:|
| Active-Yield@8 | 16/72 (22.22%) | 11/72 (15.28%) |
| Expired leak | 20/48 (41.67%) | 0/11 (0.00%) |
| Repost collapse (exact copies) | N/A (0 eligible) | N/A (0 eligible) |

Expansion decisions across the suite: deepen_terms 20, mine_hubs 2, shorten_goal 5, stop 12, widen_adjacent 1.

Per-case cells show the numerator/denominator for each applicable metric, ordered as single shot → progressive. A dash means neither arm has a denominator. The exact observations are available in [observations.json](observations.json).

| Case | Top 8 count | Active slots | Expired items | Copies collapsed | Concepts found |
|---|---:|---:|---:|---:|---:|
| kr-live-01 | 0 → 1 | 0/8 → 1/8 | — → 0/1 | — | — |
| kr-live-02 | 1 → 8 | 1/8 → 8/8 | 0/1 → 0/8 | — | — |
| kr-live-03 | 2 → 4 | 2/8 → 4/8 | 0/2 → 0/4 | — | — |
| kr-fuzzy-01 | 7 → 8 | — | — | — | 0/1 → 0/1 |
| kr-fuzzy-02 | 8 → 8 | — | — | — | 1/1 → 1/1 |
| kr-versioned-01 | 8 → 8 | — | — | — | — |
| kr-versioned-02 | 8 → 8 | — | — | — | — |
| kr-community-01 | 3 → 3 | — | — | — | — |
| us-fuzzy-01 | 4 → 8 | — | — | — | 0/1 → 0/1 |
| us-fuzzy-02 | 1 → 1 | — | — | — | 2/2 → 2/2 |
| us-research-01 | 3 → 3 | — | — | — | — |
| us-research-02 | 1 → 3 | — | — | — | — |
| us-versioned-01 | 4 → 5 | — | — | — | — |
| us-versioned-02 | 0 → 2 | — | — | — | — |
| us-seed-01 | 4 → 6 | — | — | — | — |
| us-seed-02 | 8 → 8 | — | — | — | — |
| jp-live-01 | 8 → 8 | 8/8 → 8/8 | 0/8 → 0/8 | — | — |
| jp-fuzzy-01 | 8 → 8 | — | — | — | 1/1 → 1/1 |
| jp-fuzzy-02 | 0 → 0 | — | — | — | 0/1 → 0/1 |
| jp-tech-01 | 8 → 8 | — | — | — | — |
| eu-live-01 | 0 → 0 | 0/8 → 0/8 | — | — | — |
| eu-policy-01 | 4 → 8 | — | — | — | — |
| eu-multilingual-01 | 3 → 3 | — | — | — | 0/1 → 0/1 |
| eu-multilingual-02 | 8 → 8 | — | — | — | — |
| kr-fuzzy-03 | 8 → 8 | — | — | — | 1/1 → 1/1 |
| kr-fuzzy-04 | 3 → 3 | — | — | — | 1/1 → 1/1 |
| kr-live-04 | 0 → 1 | 0/8 → 1/8 | — → 0/1 | — | — |
| kr-versioned-03 | 8 → 8 | — | — | — | — |
| us-fuzzy-03 | 4 → 5 | — | — | — | 1/1 → 1/1 |
| us-fuzzy-04 | 5 → 7 | — | — | — | 1/1 → 1/1 |
| us-live-01 | 0 → 0 | 0/8 → 0/8 | — | — | — |
| us-versioned-03 | 0 → 4 | — | — | — | — |
| jp-fuzzy-03 | 2 → 2 | — | — | — | 0/1 → 0/1 |
| jp-fuzzy-04 | 8 → 8 | — | — | — | 1/1 → 1/1 |
| jp-live-02 | 0 → 0 | 0/8 → 0/8 | — | — | — |
| jp-versioned-01 | 1 → 1 | — | — | — | — |
| eu-fuzzy-01 | 6 → 8 | — | — | — | 1/1 → 1/1 |
| eu-fuzzy-02 | 0 → 0 | — | — | — | 0/1 → 0/1 |
| eu-live-02 | 0 → 0 | 0/8 → 0/8 | — | — | — |
| eu-versioned-01 | 1 → 1 | — | — | — | — |
