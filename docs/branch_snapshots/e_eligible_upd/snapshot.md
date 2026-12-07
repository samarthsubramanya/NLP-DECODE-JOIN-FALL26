# Branch snapshot: `ush_paper/e_eligible_upd`

Snapshot taken 2026-12-07, when the branch was parked.

| | |
| --- | --- |
| Branch | `ush_paper/e_eligible_upd` (first created as `ush/trunc_2`, renamed) |
| Branched from | `samarth/trunc_2` at `491b337` ("truncation, dup and cutoff by median", 2026-11-29) |
| Commits on top of the base | one: the parking commit that adds this file |
| Tests | 72 pass (`python -m pytest -q tests`) |
| Default behaviour | unchanged: every new rule is an option that is off by default |

To see everything this branch changed: `git diff 491b337 -- src evals tests docs data`.

## Goal of the work

BEAVER (`dw`) scores far below Spider, BIRD and FIBEN on join discovery. The work looked for causes in the data
(duplicate rows, keys repeated on differing rows, truncated tables, type mismatches) and tested fixes in Stage 1
(which columns count as key targets, which pairs get compared) and Stage 2b (containment handling). All fixes
were tuned and measured with `evals/sparsity_sweep.py` on Spider, BIRD, FIBEN and BEAVER, each in named,
stripped and obfuscated versions.

## Code changes

### `src/profile_columns.py` (Stage 1)

| Change | Default | What it does |
| --- | --- | --- |
| `key_u_min` (`--key-u-min`), `key_u_min_rows` | 1.0 (exact), 20 | e rule uniqueness becomes `u = distinct_real / (rows − missing − copy_rows) ≥ key_u_min`, in tables of at least 20 rows. Same `u` as Stage 2a's score. |
| `key_best_min` (`--key-best-min`), `key_best_tie` | off, .002 | Per-table rule: a table where no column passes the e rule admits its most unique key-family column(s) when that `u ≥ key_best_min`. Flags them `best_key`. In `mark_e_eligible`. |
| `column_u(prof)` | | Helper: the `u` above. |
| `mixed_int_text` | off | Containment and `partial_overlaps` also pair an int column with a text column, compared as trimmed text. |
| `join_family(fa, fb, mixed)` | | The family two columns are compared in, or None. |
| Distribution ranking per family | | `containment()` keeps one `_dist_rank_<fam>` temp table per comparison family. A bug fix needed once mixed pairs exist; no effect when `mixed_int_text` is off. |

### `src/foreign_keys.py` (Stage 2b)

- The `incompatible_types` penalty (×0.5) now uses `join_family(..., True)`. An int/text pair is no longer
  penalised. Inert unless Stage 1 wrote such pairs (`mixed_int_text`).

### `src/duckdb_driver.py`

- `db_path(filename)`: a DuckDB file is taken from the folder in `DECODE_JOIN_DUCKDB_DIR` (or the local data
  folder) before Hugging Face. `open_db` uses it.

### `evals/grade_joins_all.py`

- `load_gold` reads the documented graph only when it is needed. BEAVER `--gold-sql` runs no longer need
  `artifacts/graphs/beaver/documented/` (the `../decode-join` checkout).

### `evals/sparsity_sweep.py`

- `copy_db` resolves files through `db_path`.
- New mode `pk_conf`: a share of each gold target key is set to another row's value, so keys repeat on rows that
  differ elsewhere (not whole-row copies). Points `pk_conf:0.01`, `0.03`, `0.1`.
- Superset profile: `key_u_min` .9 (`SUPER_KEY_U`) and `mixed_int_text` on. Each variant re-marks its own flags
  and filters pairs, so existing variants give the same results as before.
- `variant_profile(..., key_u_min, key_best_min, mixed)`.
- New variants:

| Variant | Rule |
| --- | --- |
| `u99`, `u98`, `u95`, `u90` | `key_u_min` = .99 / .98 / .95 / .90 |
| `best90` | per-table rule, `key_best_min` .90 |
| `e50_mixed` | `mixed_int_text` |
| `ov05_adapt_mixed` | `ov05_adapt` + `mixed_int_text` |
| `best90_mixed` | `best90` + `mixed_int_text` |
| `best90_ov05_mixed` | `best90` + `mixed_int_text` + `ov05_adapt` |
| `u90_ov05_mixed` | `u90` + `mixed_int_text` + `ov05_adapt` |

Older variants used in the comparisons: `e50` (the default), `e50_nu95`, `e50_low`, `e50_adapt`, `ov05_adapt`,
`ov05_child`, `ov05_both`, `adapt_nu95` (see the `VARIANTS` list).

### Tests

- `tests/test_missing_share.py`: `key_u_min`, `key_best_min`, `mixed_int_text`, `join_family`, and the regression
  test for the distribution ranking (a same-family and a mixed source into one target).
- `tests/test_sweep_modes.py`: `pk_conf`, the `key_u_min` variant, the `best90` variant.

### Other files

- `data/beaver/show_duplicate_rows.py`: prints every physical copy of duplicated rows in BEAVER `dw` tables
  (`-t`, `-n`, `--sample`, `--csv-dir`, `--width`).
- `docs/column_profiling.md`: §3.6 (target definition) and changelog entries dated 2026-12-06 and 2026-12-07 hold
  every result below in more detail.
- `docs/branch_snapshots/e_eligible_upd/`: this file and the scripts listed under "Reproducing".

## Results

All results are on clean data unless a mode is named. BEAVER is graded against gold-SQL joins (99 for `dw`), the
other datasets against declared foreign keys. Named and stripped gave identical results on every dataset.

### Keys repeated on differing rows (`out/eval/sparsity/key_u/`, `out/eval/sparsity/best90/`)

Gold joins never proposed, under `pk_conf` at 1% / 3% / 10%:

| Variant | Spider (of 63) | BIRD (of 104) | FIBEN (of 48) |
| --- | --- | --- | --- |
| `e50` | 56 / 56 / 56 | 102 / 102 / 102 | 44 / 44 / 44 |
| `u95` | 46 / 46 / 56 | 7 / 7 / 97 | 3 / 3 / 41 |
| `u90` | 46 / 46 / 49 | 7 / 7 / 38 | 3 / 3 / 14 |
| `best90` | 50 / 50 / 50 | 76 / 79 / 90 | 19 / 19 / 26 |

- On clean data `u95` costs one accepted false positive on FIBEN (P .800 → .750) and some band precision on
  BIRD (.513 → .478). `best90` is identical to `e50` on clean Spider, BIRD and FIBEN.
- `best90` recovers less under `pk_conf` because the test damages only the key. Most tables keep another exactly
  unique column, so the per-table rule does not fire.

### Why BEAVER misses 48 of 99 gold joins under `e50`

From `beaver_missing_joins.py` (the more unique end taken as the target):

| Cause | Joins |
| --- | --- |
| Neither column close to unique: not a key-to-key join | 18 |
| Target nearly unique (u .90–.9999), containment ≥ .5: fixable by a uniqueness rule | 6 |
| Target nearly unique, containment < .5 | 10 |
| Target exactly unique, containment < .5 (truncated parent) | 10 |
| Source column entirely NULL in the extract (SUBJECT_OFFERED.MEET_PLACE, RESPONSIBLE_FACULTY_MIT_ID) | 2 |
| Int column vs text column never compared (SPACE_DETAIL.BUILDING_KEY → BUILDINGS.BUILDING_KEY) | 1 |
| Target role inferred as free_text (TIP_MATERIAL_KEY) | 1 |

### Combined variants (`out/eval/sparsity/combo/`)

BEAVER `dw`:

| Variant | Never proposed | Accepted P / R / F1 | Band recall | Obfuscated F1 |
| --- | --- | --- | --- | --- |
| `e50` | 48 | .101 / .283 / .149 | .444 | .106 |
| `best90` | 47 | .104 / .293 / .153 | .455 | .110 |
| `e50_mixed` | 47 | .102 / .283 / .150 | .455 | .098 |
| `best90_mixed` | 46 | .105 / .293 / .155 | .465 | .101 |
| `best90_ov05_mixed` | 44 | .104 / .303 / .155 | .495 | .099 |
| `u90_ov05_mixed` | 40 | .088 / .323 / .139 | .535 | .082 |

Cost on clean Spider, BIRD and FIBEN:

- `e50_mixed` and `best90_mixed`: Spider gains one join (accepted F1 .735 → .746; obfuscated .574 → .584). BIRD
  and FIBEN unchanged.
- Anything with `ov05_adapt`: Spider accepted P .800 → .772, BIRD F1 .777 → .767 (obfuscated .758 → .732), FIBEN
  band P .679 → .633.
- `u90_ov05_mixed`: the largest cost (BIRD band P .513 → .424, FIBEN accepted P .800 → .750).

The containment variants alone are in `out/eval/sparsity/contain/`. They move about 4 BEAVER joins into the
candidates and none into accepted.

## Where things stand

- Best candidate default: `best90_mixed`. Never worse than `e50` on named or stripped data, better on Spider, best
  BEAVER F1. Weak spot: BEAVER obfuscated (.101 vs `e50` .106).
- Not recommended as defaults: the containment variants (`ov05_*`, `e50_low`) and `u90` / `u95`. They cost
  precision on clean data for little BEAVER gain.
- BEAVER is close to what its extract allows: even the most aggressive combination leaves 40 of 99 gold joins
  unproposed.

## Open decisions and next steps

- [ ] Decide whether `best90_mixed` (`key_best_min` .9 and `mixed_int_text` on) becomes the default.
- [ ] Report BEAVER recall over its 81 key-to-key gold joins too, so the 18 non-key joins are not counted as failures.
- [ ] Decide whether to model joins with no unique end (shared values between two fact tables).
- [ ] TIP_MATERIAL_KEY: Stage 1 infers role `free_text` for a key column (separate role-inference issue).
- [ ] The shared write-up still recommends keeping `best90` off; update it if the default changes:
  [BEAVER join discovery: what we tried and what it showed](https://claude.ai/artifact/76HkTKp1ua9pf8TPzmjNCV).

## Reproducing

### Environment

- Python: `/opt/anaconda3/envs/nlp/bin/python` (the only env with duckdb), with `HF_HUB_OFFLINE=1`.
- DuckDB files: make a folder of symlinks and point `DECODE_JOIN_DUCKDB_DIR` at it. The HF cache's `refs/main`
  snapshot holds only one file, so offline lookups of the others fail without this.
  - From HF snapshot `ff3ca828…`: `decode_join.duckdb`, `decode_join_bird_dev.duckdb`,
    `decode_join_bird_dev_stripped.duckdb`, `bird_dev_obfuscated.duckdb`, `decode_join_fiben.duckdb`,
    `decode_join_kaggledbqa.duckdb`.
  - From HF snapshot `44a3d0b0…`: `decode_join_fiben_stripped.duckdb`, `decode_join_stripped.duckdb` (Spider and
    BEAVER stripped, downloaded 2026-12-07).
  - From `../data/decode-join-duckdb/`: `decode_join_obfuscated.duckdb` and the `fiben/` folder (FIBEN obfuscated).
- Clean profiles the sweep reads: `out/profiles/<dataset>/` (gitignored). Rebuild any missing one with
  `python src/profile_columns.py --dataset <dataset>`.
- The shell is zsh: pass argparse lists inline, not through an unquoted variable.
- Disk was nearly full (about 3 GB free). The sweep copies tables in memory, so it is safe; one run stopped once
  without an error, and rerunning the missing databases with `--databases` completed it.

### Scripts in this folder

| Script | Use |
| --- | --- |
| `run_sweeps.sh [best90 / contain / combo]` | Re-runs one results folder. Set `DBS` to the symlink folder. A run takes 30–40 minutes. |
| `summarize_sweep.py <jsonl files>` | Accepted and band P / R / F1 and never-proposed counts per dataset, mode and variant. |
| `beaver_missing_joins.py` | Classifies each never-proposed BEAVER gold join by cause. About 6 minutes. |
| `beaver_trace_joins.py` | Traces three BEAVER joins through Stage 1, 2a and 2b. |
