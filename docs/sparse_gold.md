# Sparse gold: questions and answers for sparsified databases

Moved here from the README. Run every command from the repository root.

Use `out/sparse_filtered/<benchmark>_<variant>/` for the original
benchmark natural-language questions, with SQL and labels mapped to stripped or
obfuscated schemas. The natural language is preserved verbatim.

Build the frozen question sets once, using the `nlp` environment and cached data:

```bash
conda activate nlp
python evals/build_sparse_nl_gold.py
```

The builder uses the original sources configured by `out/filtered/*/summary.json`
(or the existing filtered question file). A compact, source-attributed copy of
KaggleDBQA's original questions is in `data/kaggledbqa/questions.jsonl`. Questions
must read at least two real tables, resolve against the documented schema, and
bind in DuckDB. Rejections, including dialect/type incompatibilities, are saved in
`rejected.jsonl`. Selection never depends on a sparse answer or a model output.
The same question IDs and NL are used for stripped and obfuscated variants;
scope-aware renaming changes physical SQL columns while preserving CTE/output aliases.

Each variant has one fixed `questions.jsonl` and `manifest.json`. Rebuilding an
identical question set is a no-op; changing it requires a new versioned `--out`.
Do not overwrite the question set to accommodate a particular rate or seed.

Generate sparse gold answers from the frozen NL/SQL questions and the actual
sparse database. Sparsification mode, rate, and seed are not inputs to this step:

```bash
conda activate nlp
python evals/observe_sparse_nl_gold.py \
  --gold out/sparse_filtered/beaver_stripped \
  --db-dir out/sparse_runs/beaver_stats_matrix_s0/beaver_stripped/fk_null_0.5_s0/databases
```

Use the matching stripped/obfuscated gold. The database filenames and schemas must
match `out/filtered/<variant>/databases.json`. The gold directory contains the
fixed `questions.jsonl` and its integrity/provenance manifest. Every retained SQL
query is executed against the supplied sparse records to compute its reference
answer; original clean answers are not copied to the sparse benchmark. Original
NL, SQL, table labels, and join labels remain in the frozen questions file.

New `conditions.jsonl` rows link to those questions with `query_id` and contain the
actual expected SQL result, execution status, dataset, and database `snapshot_id`.
They have no `mode`, `rate`, or `seed` fields or placeholders. The answer manifest
uses `format: "sparse_sql_answers_v1"` and `input_snapshot: {dataset, snapshot_id}`.
The snapshot is derived from database file hashes and logical DB/schema mappings.
By default, the output folder takes the sparse input directory name. For the
standard `<dataset>/<copy>/databases` layout, it becomes `<dataset>__<copy>`.
The example writes `beaver_stripped/conditions/beaver_stripped__fk_null_0.5_s0/`.
Use `--name` to set a different dataset label, or `--out` for an explicit path.
Snapshot fingerprints remain the identity used for evaluation.

The observer reads databases read-only. It requires neither `condition.json` nor
sparsification metadata, and does not infer injection percentages from NULL
counts. Known generator settings can be retained as optional manifest provenance
and used for impact annotations. Original question selection and expected SQL
answers never depend on those settings. Use a fresh `--out` to regenerate answers;
existing observations are not overwritten.

```text
out/sparse_filtered/beaver_stripped/
  questions.jsonl                         # fixed original NL, SQL, tables, joins
  manifest.json                           # frozen questions hash and provenance
  rejected.jsonl
  conditions/
    beaver_stripped__fk_null_0.5_s0/
      conditions.jsonl                    # sparse answers linked by query_id
      manifest.json                       # gold and database fingerprints
```

To observe multiple sparse copies using the same fixed question files, create a
JSON plan with `jobs`, each containing `gold`, `db_dir`, and optional `name`/`out`.
Paths are absolute or relative to the working directory. Run the saved plan
for the two currently available local copies:

```bash
python evals/observe_sparse_nl_gold.py \
  --batch out/sparse_filtered/observation_jobs.json --resume
```

The batch checks that all requested inputs exist before executing SQL, then writes
one answer directory per sparse copy. Its `.results.json` index maps dataset names
to gold and answer paths for downstream evaluation. `--resume` verifies completed
answers against frozen gold, actual database hashes, and execution limits before
reusing them. Five copies of each of five benchmarks require 25 answer files and
five fixed question files per schema variant; both variants require 50 answer
files and ten question files. The current plan uses only the two saved local
copies explicitly selected for observation.

The scorer/retriever also read historical condition files. Graphs evaluated
against new answer files must carry the matching `input_snapshot` from the answer
manifest; fresh pipeline runs attach it automatically. Mode/rate/seed remain
parameters of synthetic data generation and pipeline experiments.

Each condition retains **every frozen question**, including empty results and SQL
execution failures. Successful references contain result row counts, typed sample
rows, and exact multiset/order hashes. Duplicate result rows are preserved.
Timeouts, result-size limits, and errors have separate statuses and are never
treated as empty or correct answers. Defaults are 5 seconds and 100,000 result
rows per query; adjust `--timeout` and `--max-rows` when needed. `zero_answer` means
an empty result set; a scalar aggregate of zero is recorded as `scalar_zero`.
Floating-point tolerance and ordering within ties require separate evaluation;
an exact fingerprint is not a general semantic SQL-equivalence judge.

Potential impact is the intersection of SQL column lineage and the actual
generator's selected perturbation columns (or sampled tables). With an unknown
external mask, impact stays unknown and the gold remains usable. `--mask` can
supply JSON with `columns: [[db, table, shown_column], ...]` and
`tables: [[db, table], ...]`. Optional `--reference <clean-observation-directory>`
records whether successful results differ from the clean reference. Neither
impact nor changed/empty results filters the question set.

The corpus inherits original benchmark SQL semantics over the available records.
It does not automatically rewrite joins or claim to recover information removed
by sparsification. Completeness wording is flagged for domain review. Join
metrics exclude queries whose full requirements cannot be represented as exact
equality pairs (for example non-equality joins, alternative predicates, and
ambiguous/repeated table references); their table metrics remain available.

The existing scorer/retriever accept a separate `--conditions` directory:

```bash
python evals/retrieve_sparse_gold.py \
  --gold out/sparse_filtered/beaver_stripped \
  --conditions out/sparse_filtered/beaver_stripped/conditions/beaver_stripped__fk_null_0.5_s0 \
  --graph /path/to/graph_for_this_sparse_copy.json \
  --encoder minilm --method merged --out out/eval/natural_sparse_retrieval.jsonl
```

The pipeline runner also supports portable gold and creates its condition file
automatically after materialization. Portable runs default to
`out/sparse_runs/nl/<dataset>/<condition>/`, separate from older template runs.
For example, a previously unlisted rate and seed:

```bash
python evals/run_sparse_pipeline.py --dataset beaver_obfuscated \
  --gold out/sparse_filtered/beaver_obfuscated \
  --mode fk_null --rate 0.75 --seed 7 --encoder minilm --method merged \
  --no-llm
```

Omit `--no-llm` to include LLM adjudication/descriptions/refinement. Building or
observing the gold requires no LLM calls. Retrieval scores still measure schema
recovery; generating SQL and comparing its execution is a separate task.

The BEAVER matrix also uses the portable NL corpora by default:

```bash
python evals/run_sparse_matrix.py --include-clean --jobs 2
```

It generates a separate condition file in each run and saves comparisons under
`out/eval/sparsity/beaver_nl_matrix_s0/` (workspaces under
`out/sparse_runs/beaver_nl_matrix_s0/`). Earlier template predictions are not
reused for the NL question set.

Add `--reuse-inputs` to reuse existing materialized BEAVER copies read-only while
rerunning key/join inference and NL evaluation. The runner checks the condition
and original source/mask contract before linking the input directory. Stage 1
profiles are reused only when the profiler/driver code, original command, seed,
DuckDB version, schema coverage, and input timestamps still match; otherwise
profiling reruns. Cache provenance is saved in `profile_cache.json`.
Standalone runs accept `--input-dir <existing-databases-directory>` for the same
purpose. Raw single-query encodings are cached across conditions; repeated graph
scores are memoized without changing JoinGR's formulas or rankings.

Compare the old NL/SQL gold and portable gold after completing that matrix:

```bash
python evals/compare_sparse_gold.py
```

This compares the original 7,961-question filtered pool, the historical 120-query
DW retrieval benchmark, and the new 6,068-question corpus on identical saved
graphs with the same 381-table pool. It reuses existing rankings and only ranks
additional question texts. Outputs under
`out/eval/sparsity/beaver_old_vs_sparse_gold_s0/` include precision, recall, F1,
all-table recovery, shared-question differences, corpus/label audits, and counts
of table-complete questions that still lack required join edges. Different
full-cohort scores reflect selection/composition; shared-question results and
added join diagnostics should be used to assess evaluation improvements.

Shared schema and sparsification helpers live in `evals/sparse_gold_common.py`.
The former template builder and generated template corpora have been retired.
Original source/mask metadata for existing sparse inputs is preserved under
`out/sparse_filtered/provenance/`; saved inputs and condition observations refer
to those records. Historical template scores and run snapshots remain as records
of those experiments. Use the portable NL commands above for new evaluations.

