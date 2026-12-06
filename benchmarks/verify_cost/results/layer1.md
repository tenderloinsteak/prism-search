# Verify cost benchmark — Layer 1 results

Tool output only, replayed from local snapshots. Tokens use the o200k_base tokenizer.
Recall counts a fact when its gold pattern appears in the text attributed to its source URL.
These categories are API-backed: Prism enriches them from the same registry and GitHub APIs
that supply the gold facts. The result is an upper bound for Prism, not a general result.
`prism_mcp_nolinks` is a what-if arm: the MCP response without per-result link lists.
It drops every link list; Prism 0.3.0 keeps three links per class.

## All tasks

| Arm | Tokens | Facts found | Recall | Tokens per found fact | Median token ratio vs md5k |
|---|---:|---:|---:|---:|---:|
| raw | 11,574,302 | 118/150 | 79% | 98,087 | 178.44 |
| md_full | 1,751,644 | 117/150 | 78% | 14,971 | 12.26 |
| md | 290,253 | 58/150 | 39% | 5,004 | 2.27 |
| md5k | 63,992 | 42/150 | 28% | 1,524 | 1.00 |
| prism_mcp | 61,462 | 141/150 | 94% | 436 | 1.02 |
| prism_table | 9,611 | 117/150 | 78% | 82 | 0.16 |
| prism_mcp_nolinks | 51,735 | 141/150 | 94% | 367 | 0.86 |

## Per task

| Task | URLs | Pages 200 | Arm | Tokens | Found | Found anywhere | Recall |
|---|---:|---:|---|---:|---:|---:|---:|
| pkg-05 | 5 | 3 | raw | 141,775 | 2/5 | 2 | 40% |
| pkg-05 | 5 | 3 | md_full | 40,005 | 2/5 | 2 | 40% |
| pkg-05 | 5 | 3 | md | 3,409 | 2/5 | 2 | 40% |
| pkg-05 | 5 | 3 | md5k | 2,881 | 2/5 | 2 | 40% |
| pkg-05 | 5 | 3 | prism_mcp | 3,033 | 4/5 | 4 | 80% |
| pkg-05 | 5 | 3 | prism_table | 468 | 4/5 | 4 | 80% |
| pkg-05 | 5 | 3 | prism_mcp_nolinks | 2,602 | 4/5 | 4 | 80% |
| pkg-15 | 15 | 10 | raw | 1,174,862 | 5/15 | 5 | 33% |
| pkg-15 | 15 | 10 | md_full | 401,228 | 5/15 | 5 | 33% |
| pkg-15 | 15 | 10 | md | 75,829 | 5/15 | 5 | 33% |
| pkg-15 | 15 | 10 | md5k | 6,640 | 2/15 | 2 | 13% |
| pkg-15 | 15 | 10 | prism_mcp | 8,713 | 15/15 | 15 | 100% |
| pkg-15 | 15 | 10 | prism_table | 1,377 | 15/15 | 15 | 100% |
| pkg-15 | 15 | 10 | prism_mcp_nolinks | 7,582 | 15/15 | 15 | 100% |
| pkg-30 | 30 | 22 | raw | 2,943,816 | 11/30 | 21 | 37% |
| pkg-30 | 30 | 22 | md_full | 899,518 | 11/30 | 21 | 37% |
| pkg-30 | 30 | 22 | md | 133,591 | 11/30 | 12 | 37% |
| pkg-30 | 30 | 22 | md5k | 14,320 | 8/30 | 9 | 27% |
| pkg-30 | 30 | 22 | prism_mcp | 16,103 | 30/30 | 30 | 100% |
| pkg-30 | 30 | 22 | prism_table | 2,554 | 30/30 | 30 | 100% |
| pkg-30 | 30 | 22 | prism_mcp_nolinks | 14,169 | 30/30 | 30 | 100% |
| gh-05 | 5 | 5 | raw | 597,736 | 10/10 | 10 | 100% |
| gh-05 | 5 | 5 | md_full | 31,581 | 10/10 | 10 | 100% |
| gh-05 | 5 | 5 | md | 7,226 | 5/10 | 6 | 50% |
| gh-05 | 5 | 5 | md5k | 4,030 | 3/10 | 3 | 30% |
| gh-05 | 5 | 5 | prism_mcp | 4,006 | 10/10 | 10 | 100% |
| gh-05 | 5 | 5 | prism_table | 632 | 8/10 | 8 | 80% |
| gh-05 | 5 | 5 | prism_mcp_nolinks | 3,288 | 10/10 | 10 | 100% |
| gh-15 | 15 | 15 | raw | 2,351,418 | 30/30 | 30 | 100% |
| gh-15 | 15 | 15 | md_full | 121,428 | 30/30 | 30 | 100% |
| gh-15 | 15 | 15 | md | 32,499 | 15/30 | 22 | 50% |
| gh-15 | 15 | 15 | md5k | 11,866 | 13/30 | 22 | 43% |
| gh-15 | 15 | 15 | prism_mcp | 9,753 | 26/30 | 26 | 87% |
| gh-15 | 15 | 15 | prism_table | 1,520 | 19/30 | 19 | 63% |
| gh-15 | 15 | 15 | prism_mcp_nolinks | 8,171 | 26/30 | 26 | 87% |
| gh-30 | 30 | 30 | raw | 4,364,695 | 60/60 | 60 | 100% |
| gh-30 | 30 | 30 | md_full | 257,884 | 59/60 | 59 | 98% |
| gh-30 | 30 | 30 | md | 37,699 | 20/60 | 37 | 33% |
| gh-30 | 30 | 30 | md5k | 24,255 | 14/60 | 37 | 23% |
| gh-30 | 30 | 30 | prism_mcp | 19,854 | 56/60 | 56 | 93% |
| gh-30 | 30 | 30 | prism_table | 3,060 | 41/60 | 41 | 68% |
| gh-30 | 30 | 30 | prism_mcp_nolinks | 15,923 | 56/60 | 56 | 93% |

## Prism replay diagnostics

| Task | Results | Failed | Needs browser | Deadline reached | Elapsed ms | Replay misses |
|---|---:|---:|---:|---|---:|---:|
| pkg-05 | 4 | 0 | 3 | False | 154 | 1 |
| pkg-15 | 15 | 2 | 10 | False | 1041 | 2 |
| pkg-30 | 30 | 6 | 19 | False | 1089 | 5 |
| gh-05 | 5 | 0 | 0 | False | 151 | 0 |
| gh-15 | 15 | 4 | 0 | False | 467 | 0 |
| gh-30 | 30 | 4 | 0 | False | 1089 | 0 |

Drifted facts excluded: none.
