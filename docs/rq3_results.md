# RQ3 results: null injection (statistics only)

Run 2026-11-11. This is step 2 of [rq3_plan.md](rq3_plan.md): Stages 1, 2a and 2b only, no LLM. Step 4 (abstention under sparsity, with the LLM) has not been run yet.

**RQ3:** how fast does join recovery degrade on sparse columns, and does abstaining stop false joins?

## Bottom line

- **Nulls in the FK column cost little.** On Spider and BIRD, 86–95% of the joins found on clean data survive 50% nulls, and F1 barely moves. Names make no difference: the obfuscated runs degrade the same way.
- **One null in the key column removes almost every join into it**, in all six settings. Stage 1 only pairs a column with a target that has no nulls at all, so the result is a cliff, not a slope: the 0.1%, 1% and 10% rates give the same numbers.
- **The pipeline does not abstain when its evidence goes; it guesses.** After the cliff it still outputs 15 to 420 edges per dataset at precision .005–.088. Together with the abstention counts in [rq3_plan.md §2](rq3_plan.md) (44 abstained pairs, 43 of them false, against 1,182 false joins that got through), the answer to the second half of RQ3 is: abstaining is accurate but rare, and it does not engage under sparsity.

## What was run

`evals/sparsity_sweep.py` copies each database into a scratch DuckDB file, nulls a share of the non-null rows in the chosen columns, then reruns profiling, Stage 2a and Stage 2b with the same defaults as the `ddb` runs. Named datasets use names, obfuscated ones `--no-names`. Gold FKs choose the columns; the pipeline never sees them.

| Mode | Columns nulled | Rates |
|---|---|---|
| `fk_null` | every gold FK source column (the column that points) | .1 .3 .5 .7 .9 |
| `pk_null` | every gold FK target column (the key pointed to) | .001 .01 .1 |

- A rate above 0 nulls `ceil(rate × non-null rows)` rows, so every chosen column gets at least one null.
- Rows are picked by a hash of row id, table, real column name and seed. A named and an obfuscated copy therefore lose the same rows.
- 3 seeds (0, 1, 2). Seeds differ by at most .05 in any cell below.
- Gold: declared FKs for BIRD (104) and Spider (63). For FIBEN, the 48 FKs from `FIBEN.sql` whose two tables have rows, the same subset `grade_joins_all.py` grades. Obfuscated datasets are graded on their documented gold.
- Metric "kept": of the gold FKs in the statistics graph (accepted + LLM band) on clean data, the share still in it after nulling.

**Rate-0 check.** With nothing nulled, every dataset reproduces its `ddb_low` statistics graph exactly, so the harness itself changes nothing:

| Dataset | Gold FKs found / edges predicted / gold | Matches `ddb_low` |
|---|---|---|
| Spider | 60 / 106 / 63 | yes |
| Spider obfuscated | 53 / 124 / 63 | yes |
| BIRD | 99 / 198 / 104 | yes |
| BIRD obfuscated | 100 / 532 / 104 | yes |
| FIBEN | 34 / 59 / 48 | yes |
| FIBEN obfuscated | 41 / 95 / 48 | yes |

## Results

**Share of the clean-data gold FKs still found** (mean of 3 seeds):

| Dataset | `fk_null` .1 | .3 | .5 | .7 | .9 | `pk_null` (any rate) |
|---|---|---|---|---|---|---|
| Spider | .99 | .99 | .94 | .73 | .17 | .06 |
| Spider obfuscated | .99 | .99 | .95 | .74 | .19 | .04 |
| BIRD | 1.00 | .90 | .86 | .77 | .70 | .01 |
| BIRD obfuscated | 1.00 | .95 | .95 | .90 | .87 | .02 |
| FIBEN | .50 | .47 | .50 | .42 | .42 | .03 |
| FIBEN obfuscated | .44 | .44 | .44 | .44 | .44 | .02 |

**Join F1 of the statistics graph** (accepted + band):

| Dataset | Clean | `fk_null` .5 | `fk_null` .9 | `pk_null` |
|---|---|---|---|---|
| Spider | .710 | .737 | .256 | .077 |
| Spider obfuscated | .567 | .568 | .231 | .073 |
| BIRD | .656 | .637 | .603 | .011 |
| BIRD obfuscated | .315 | .319 | .306 | .008 |
| FIBEN | .635 | .408 | .362 | .032 |
| FIBEN obfuscated | .573 | .336 | .360 | .025 |

**After the `pk_null` cliff, false joins remain** (rate .01, mean of 3 seeds):

| Dataset | Edges predicted, clean → `pk_null` | Precision, clean → `pk_null` |
|---|---|---|
| Spider | 106 → 49 | .566 → .088 |
| Spider obfuscated | 124 → 55 | .427 → .079 |
| BIRD | 198 → 81 | .500 → .012 |
| BIRD obfuscated | 532 → 420 | .188 → .005 |
| FIBEN | 59 → 15 | .576 → .067 |
| FIBEN obfuscated | 95 → 31 | .432 → .032 |

## Why the joins are lost

Each line of `out/eval/sparsity/sweep.jsonl` records where every gold FK ended (`gold_fate`).

- **`pk_null`:** 55 of Spider's 63 gold FKs, 101 of BIRD's 104 and 46 of FIBEN's 48 end as "no pair: target not key-like", in both settings. `key_like` (`profile_columns.py:227`) and Stage 2a's `hard_reject` both require zero nulls, so the target is never offered as a candidate. The few FKs that survive are links Stage 1 can pair the other way round: since a record's target must be key-like, the gold source column, which is unique, serves as the target.
- **`fk_null` at .9 on Spider:** Spider's tables are tiny, so 90% nulls leaves the source column with 0 or 1 distinct values. 28 FKs fail the "fewer than 2 distinct values" prefilter. 21 lose their pair entirely, because a column with 0–1 values is profiled as boolean and skipped as a source. BIRD's larger tables keep enough values, so it degrades more slowly (.70 kept at .9).
- **FIBEN `fk_null` loses half its joins already at .1, and this is the key cliff, not source sparsity.** 7 of FIBEN's 48 source columns are subclass keys that are also the target of another gold FK. Nulling them as sources makes them non-key-like, and 27 gold FKs then end as "no pair: target not key-like". Report it this way, or FIBEN will look fragile to source nulls.

## What this means for RQ3

1. **Degradation:** gentle and name-independent for missing FK values. A step to near zero for missing key values. The step comes from one design choice, a hard zero-null rule on targets, not from the scoring.
2. **Abstention:** it does not protect against sparsity. When the real target disappears, the pipeline keeps its other candidates, and their precision falls to about 1–9%. Abstention only applies to LLM-band records, and the false joins here are mostly auto-accepted.
3. **Fix B** in [rq3_plan.md §5](rq3_plan.md) (null-tolerant targets: uniqueness among non-null values ≥ .95, with the existing ×0.7 null penalty) is now justified. Choose it on Spider and the Spider no-names run, freeze it, then report it once on BIRD and FIBEN.

## Caveats

- Injected nulls are random. Real sparsity is not, so treat these as controlled stress tests. The row-sampling results in `out/eval/truncation/` and FIBEN's empty tables are the realistic cases.
- The three `pk_null` rates are identical because a single null is enough. Report the mode as "first null", not as a curve.
- Only the statistics graph is graded. The LLM was not run, so `graphs.llm` under sparsity is unknown; that is step 4.
- Obfuscated BIRD keeps more FKs than named BIRD at 90% FK nulls (.87 vs .70). Not investigated.
- **Data files:** Spider obfuscated and FIBEN obfuscated were downloaded from Hugging Face at revision `44a3d0b` into `../data/decode-join-duckdb/`. The other four datasets came from the local Hugging Face cache at revision `ff3ca82`. The exact rate-0 match on all six shows the files agree.

## Reproduce

From the repo root, with the `nlp` conda Python. No LLM calls. Spider takes under a minute; FIBEN is the slowest, as a single 150-table database.

```bash
HF_HUB_OFFLINE=1 python evals/sparsity_sweep.py \
    --datasets spider spider_obfuscated bird bird_obfuscated fiben fiben_obfuscated \
    --seeds 0 1 2 --workers 4
python -m pytest tests/test_sparsity_sweep.py      # each mode nulls what it should; rate 0 changes nothing
```

Points already in `out/eval/sparsity/sweep.jsonl` are skipped, so delete the file, or pass `--out`, to rerun from scratch.
