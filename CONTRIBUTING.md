# Contributing

## Ground rules

1. **No fabricated literature.** Every candidate, edge, path hop and merge decision must
   point at a real source response or at a local file with a locator. If a value is not
   known, leave it empty and report it in `status` / `coverage.gaps`.
2. **Direction comes from data.** Only assert `backward`/`forward` when the source states
   the reference relation. Unknown means unknown.
3. **De-duplication stays visible.** A merge keeps `versions`, `alternate_ids` and the
   rule that produced it; a same-title-but-different-work case is a recorded conflict,
   never a silent merge.
4. **Honest status beats a pretty result.** `partial` with clear gaps is preferred over a
   result that hides truncation.

## Layout

| Path | What belongs here |
|---|---|
| `scripts/ctcore.py` | HTTP cache, identifier normalisation, contract projection, audit log |
| `scripts/ctsources.py` | one adapter per data source; add a new source here |
| `scripts/ctgraph.py` | graph model, expansion, de-duplication, related work, paths, network metrics |
| `scripts/cttrace.py` | CLI + pipeline orchestration + report/artefact writing |
| `scripts/benchmark.py` | self-evaluation harness (not a scorer) |
| `references/` | method notes, schema, case formats, sources, troubleshooting, benchmark list |
| `tests/` | offline regression tests + fixtures |

## Adding a data source

1. Implement `parse(payload) -> rec` returning `ctcore.blank_record()` filled with only
   the fields the source actually returned, and put the source URL/id in `rec["sources"]`.
2. Add the lookup methods you need (`work`, `search`, `citations`, `references`, …).
3. Wire it into `cttrace.resolve_seed` (identification) and/or `ctgraph.Expander`
   (graph expansion), always through `ctcore.Http` so caching and budgets apply.
4. Add an offline fixture under `tests/fixtures/` and a regression case in
   `tests/run_tests.py` before touching live sources.

## Changing thresholds

Expansion budgets, de-duplication similarity, relevance weights and the stop rules live in
`scripts/ctgraph.py`. If you change one:

- update `references/method.md` (the table and the rationale),
- keep the rule name stable (`R4_title_version`, …) so existing results stay comparable,
- re-run `python3 tests/run_tests.py` and, if you can, `python3 scripts/benchmark.py`.

## Before opening a change

```bash
python3 tests/run_tests.py                    # offline, deterministic, must be 0 failures
python3 scripts/inspect_case.py --case <case> --offline   # diagnostics still work
python3 scripts/benchmark.py --out /tmp/bench.md          # optional: live self-evaluation
```

Do not commit generated run outputs (`result.json`, `run_log.jsonl`, caches) — they are
git-ignored. Do not commit credentials or an `OPENALEX_API_KEY`.
