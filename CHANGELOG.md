# Changelog

All notable changes to this skill. Versions follow the `SKILL.md` frontmatter `name`
plus the `SKILL_VERSION` constant in `scripts/cttrace.py`.

## 1.1.0 — 2026-12-08 (not submitted; local revision after the first scored attempt)

Motivated by the first platform result (69.67/100, `outcome: partial`): the graded run
stopped at the node budget and the result had no shortlist for "where did the method or
data come from". Changes, all verified locally:

- **Coverage budget** — default node cap 400 → **600**, time budget 240 s → **300 s**;
  seed-level forward page 40 → **50**. A *leftover pass* now keeps expanding the frontier
  nodes that a stage cap skipped, instead of leaving the remaining budget unused.
  Measured on the Attention seed: 346 → 648 nodes, 383 → 828 edges, same ~140 s cold.
- **Case constraints actually applied** — `constraints.max_results` now sets `--top-k`
  (and `max_depth` / `per_node_forward` are honoured), with CLI still winning over the
  case and the case winning over the default. The applied value and its source are
  logged to `run_log.jsonl` and echoed in `status.budget`.
- **Seed version unification** — `find_seed_versions()` looks for other indexed versions
  of the seed (preprint / proceedings / journal), merges them into the seed node
  (`R6_seed_version_alias`, with evidence) and expands citations of those versions too.
  This addresses version fragmentation hiding forward citations behind a different
  record. Discovered versions are reported in `seed.versions_discovered`.
- **Method/data provenance shortlist** — new `key_prior_works` block: backward works that
  are in the seed's first ten references or carry a data/software keyword hint, each with
  its criterion and a "shortlist only" caveat. Rendered as a table in `report.md`.
- **Self-evaluation benchmark** — `scripts/benchmark.py` + `references/benchmark-cases.json`:
  runs the pipeline on two seeds with hand-curated key works, compares against a plain
  search baseline, and writes `docs/benchmark-report.md`. Matching is by DOI, OpenAlex id
  or title similarity ≥ 0.95, so a hit does not depend on which record came back.
  Result at revision time: recall **5/6** on both seeds, baseline 0/6, all misses
  explained as source-level gaps rather than silent omissions.
- **Project hygiene** — `LICENSE` (MIT), this changelog, `CONTRIBUTING.md`, and the
  benchmark report; version bumped to 1.1.0 throughout.

## 1.0.0 — 2026-12-08 (submitted as attempt 150539, scored 69.67/100)

- Staged direction-aware expansion, identity de-duplication (R0–R5 + conflicts),
  co-citation / bibliographic-coupling / author-institution related discovery,
  path explanation with reciprocal-citation handling, Louvain clusters + Brandes bridges,
  honest status machine (`ok|partial|no_seed|no_data`), output_contract projection,
  `selfcheck.py`, `inspect_case.py`, 40 offline regression tests, docs and examples.
