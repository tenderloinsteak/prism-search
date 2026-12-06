# Multilingual frontier benchmark

The suite pairs a one-query search with one optional expansion on the same frontier. The original goal and its four search axes are the only inputs to retrieval. Expected terms, alias groups and editorial notes stay in the evaluator.

## Running and replaying

From a checkout with the project installed:

```sh
uv run python benchmarks/run_eval.py --live --jobs 2 --output benchmarks/results
python3 benchmarks/run_eval.py --replay benchmarks/results/observations.json --output /tmp/prism-replay
```

To resume an interrupted collection, pass the same `--checkpoint /path/to/checkpoint` to both live invocations. The runner checks case, suite, engine and protocol fingerprints before reusing cases. Concurrent collector processes should use different checkpoint directories. A fresh directory starts a separate measurement. Replay uses the standard library and makes no network requests.

`--scoring` selects the scorer. The default, `lexical`, uses literal term overlap and needs no model. `neural` uses the optional multilingual ONNX model. Cache it first with `uv run --extra neural prism-search setup --model-only`. The runner never downloads the model during a run. A checkpoint records its scorer and cannot resume a run with a different one.

```sh
uv run --extra neural python benchmarks/run_eval.py --live --scoring neural --jobs 2 --output benchmarks/results-neural
```

The [measured report](results/report.md) contains aggregate values and per-case numerators and denominators. [summary.json](results/summary.json) contains machine-readable totals. [observations.json](results/observations.json) retains URL fingerprints, content hashes, parsed dates, short entity names, and provider outcome counts. A content hash identifies an extracted document version. It does not make a mutable web page reproducible online.

## Paired protocol

1. Run Ring 0 with one literal query, the case's region/languages and axes, a target of eight, and the scorer selected by `--scoring` (`lexical` by default). Live-window cases additionally request current participation. The provider router, reserve provider, anonymous access controls, verification, ranking, and duplicate collapse run normally.
2. Retain the full Ring 0 evidence. Its top eight are the single-shot baseline.
3. Stop when the frontier is satisfied. Otherwise choose one expansion using inferred terms, discovered hubs, emergent phrases or deferred candidates, in that order. If those signals are empty, try the four longest content words from the user's own query in their original order. If there is no distinct follow-up, retain the first result. A duplicate proposal may result in a ring with no new requests.
4. Score the resulting top eight against the same rules. A successful baseline survives a failed expansion in the single-shot column. A failed arm contributes zero slots or zero named-concept hits where those denominators are fixed. The report counts exceptions separately from successful searches with no results.

Both arms share the original discovery and returned evidence. The progressive arm can spend an additional ring budget. Compare provider attempt and fetched-document counts alongside quality. Each case has an in-memory document cache and query history. Provider cooldowns apply across the run. API credentials and proxy environment variables are disabled. Search candidates are public and can change with locale, time, upstream quotas and network conditions.

The raw Ring 0 comparison uses the first eight successfully retrieved documents in verification completion order. It measures the effect of filtering, ranking and duplicate collapse together. Results from unfetched network candidates cannot enter this comparison. Its duplicate counts use all fetched documents. Its temporal checks use the same facts as both search arms.

## Metrics

| Metric | Population | Numerator | Denominator |
|---|---|---|---|
| Active-Yield@8 | Live-window cases, up to eight returned items each | Items whose explicit date range or deadline covers the capture date and whose derived status is active or closing soon | Eight slots per live case, including empty slots |
| Expired leak | Returned live-window items at ranks 1–8 | Items with a recorded closure marker, a past end date or an expired status | Returned live-window items, including undated items |
| Repost collapse | All eligible fetched candidates before result truncation | Identified exact-body copies removed by collapse | Same-SHA-256 copies beyond the first distinct final URL in each group |
| Term Recall@5 | Cases annotated with one or more named concepts | Distinct gold concepts matched by a canonical label or alias among the first five inferred term candidates | Distinct gold concepts across the annotated cases |

The scorer normalizes Unicode, case, punctuation and whitespace before exact alias matching. One gold concept receives at most one hit even if several languages match. Open-ended research, community and ordinary fuzzy questions without named gold concepts are excluded from term recall. Passage text and provider snippets do not substitute for a surfaced term candidate.

An empty denominator appears as `null` in JSON and N/A in the report. Percentages are pooled counts across the eligible cases. Identical content reached through redirects to one final URL does not count as an independent repost. The exact-body criterion misses paraphrases and near-duplicates. The collector also preserves the engine's count of exact or semantic collapses as a diagnostic.

Active dates and closure markers come from the engine's extraction, not external human adjudication. The benchmark therefore measures behavior against recorded temporal evidence. A future closing date alone can support deadline-based eligibility, but cannot establish that all activities on a page are already operating. Use the regional capture date to interpret live windows. Rerunning a fixed-date goal in another month measures a different retrieval task. Search-frontier comparisons cover all cases, including seed-described goals; they do not evaluate the separate `find_similar` tool.
