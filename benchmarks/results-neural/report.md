# Paired multilingual benchmark

Collected from 2026-12-04T06:41:43+00:00 to 2026-12-04T06:51:31+00:00 with anonymous providers and the `onnx:intfloat/multilingual-e5-small` scorer. See [the protocol](../README.md) for definitions and limits.

| Metric | Single shot | Progressive |
|---|---:|---:|
| Active-Yield@8 | 15/72 (20.83%) | 21/72 (29.17%) |
| Expired leak | 0/15 (0.00%) | 0/21 (0.00%) |
| Repost collapse (exact copies) | N/A (0 eligible) | N/A (0 eligible) |
| Term Recall@5 | 9/16 (56.25%) | 9/16 (56.25%) |

| Coverage | Single shot | Progressive |
|---|---:|---:|
| Cases returning a result | 29 | 34 |
| Returned items at 8 | 145 | 195 |
| Documents fetched | 247 | 392 |
| Provider attempts | 762 | 1976 |
| Cases meeting saturation | 8 | 15 |
| Case-level exceptions | 0 | 0 |

### Raw Ring 0 ablation

These are the first eight successfully fetched candidates in completion order, before relevance, temporal, ranking, and repost filters. Repost suppression uses the entire raw candidate pool. This comparison shares the same upstream requests.

| Metric | Raw Ring 0 | Postprocessed Ring 0 |
|---|---:|---:|
| Active-Yield@8 | 13/72 (18.06%) | 15/72 (20.83%) |
| Expired leak | 19/46 (41.30%) | 0/15 (0.00%) |
| Repost collapse (exact copies) | N/A (0 eligible) | N/A (0 eligible) |

Expansion decisions across the suite: deepen_terms 26, mine_hubs 1, shorten_goal 4, stop 9.

Per-case cells show the numerator/denominator for each applicable metric, ordered as single shot → progressive. A dash means neither arm has a denominator. The exact observations are available in [observations.json](observations.json).

| Case | Top 8 count | Active slots | Expired items | Copies collapsed | Concepts found |
|---|---:|---:|---:|---:|---:|
| kr-live-01 | 0 → 1 | 0/8 → 1/8 | — → 0/1 | — | — |
| kr-live-02 | 2 → 5 | 2/8 → 5/8 | 0/2 → 0/5 | — | — |
| kr-live-03 | 3 → 4 | 3/8 → 4/8 | 0/3 → 0/4 | — | — |
| kr-fuzzy-01 | 8 → 8 | — | — | — | 0/1 → 0/1 |
| kr-fuzzy-02 | 8 → 8 | — | — | — | 0/1 → 0/1 |
| kr-versioned-01 | 8 → 8 | — | — | — | — |
| kr-versioned-02 | 4 → 4 | — | — | — | — |
| kr-community-01 | 6 → 6 | — | — | — | — |
| us-fuzzy-01 | 0 → 0 | — | — | — | 0/1 → 0/1 |
| us-fuzzy-02 | 3 → 3 | — | — | — | 2/2 → 2/2 |
| us-research-01 | 3 → 3 | — | — | — | — |
| us-research-02 | 1 → 4 | — | — | — | — |
| us-versioned-01 | 0 → 4 | — | — | — | — |
| us-versioned-02 | 0 → 3 | — | — | — | — |
| us-seed-01 | 6 → 8 | — | — | — | — |
| us-seed-02 | 1 → 7 | — | — | — | — |
| jp-live-01 | 7 → 8 | 7/8 → 8/8 | 0/7 → 0/8 | — | — |
| jp-fuzzy-01 | 3 → 3 | — | — | — | 1/1 → 1/1 |
| jp-fuzzy-02 | 0 → 0 | — | — | — | 0/1 → 0/1 |
| jp-tech-01 | 0 → 0 | — | — | — | — |
| eu-live-01 | 0 → 0 | 0/8 → 0/8 | — | — | — |
| eu-policy-01 | 3 → 6 | — | — | — | — |
| eu-multilingual-01 | 0 → 5 | — | — | — | 0/1 → 0/1 |
| eu-multilingual-02 | 3 → 3 | — | — | — | — |
| kr-fuzzy-03 | 8 → 8 | — | — | — | 1/1 → 1/1 |
| kr-fuzzy-04 | 8 → 8 | — | — | — | 1/1 → 1/1 |
| kr-live-04 | 1 → 1 | 1/8 → 1/8 | 0/1 → 0/1 | — | — |
| kr-versioned-03 | 7 → 8 | — | — | — | — |
| us-fuzzy-03 | 0 → 5 | — | — | — | 1/1 → 1/1 |
| us-fuzzy-04 | 8 → 8 | — | — | — | 1/1 → 1/1 |
| us-live-01 | 0 → 0 | 0/8 → 0/8 | — | — | — |
| us-versioned-03 | 6 → 8 | — | — | — | — |
| jp-fuzzy-03 | 8 → 8 | — | — | — | 0/1 → 0/1 |
| jp-fuzzy-04 | 8 → 8 | — | — | — | 0/1 → 0/1 |
| jp-live-02 | 2 → 2 | 2/8 → 2/8 | 0/2 → 0/2 | — | — |
| jp-versioned-01 | 2 → 8 | — | — | — | — |
| eu-fuzzy-01 | 2 → 6 | — | — | — | 1/1 → 1/1 |
| eu-fuzzy-02 | 8 → 8 | — | — | — | 1/1 → 1/1 |
| eu-live-02 | 0 → 0 | 0/8 → 0/8 | — | — | — |
| eu-versioned-01 | 8 → 8 | — | — | — | — |
