# DECODE-JOIN

**Training-free understanding of undocumented databases for JoinGR**

© 2026 Samarth Agasthya Mandya Subramanya, Suhas Reddy Donthi Reddy, Ushnesha Daripa, Abbhijit Venkatachalam, Hetvi Pradip Patel

Developed as a course project for **CSE 576: Topics in NLP, Fall 2026**, at **Arizona State University**.
Course instructor: **Dr. Vivek Gupta**. Mentor: Abhijit Chakraborty.

Our code is under the [Apache License 2.0](LICENSE). Datasets and models keep their own licenses; see [License](#license).

**Contents:** [What it does](#what-it-does) · [Results](#results) · [Setup](#setup) · [Data access](#data-access) · [Example](#example-one-small-database) · [Reproduce the main results](#reproduce-the-main-results) · [Troubleshooting](#troubleshooting) · [Code map](#code-map) · [License](#license)

## What it does

[JoinGR](https://anonymous.4open.science/r/JoinGR-E656) finds the tables needed to answer a question by walking a graph of joins. It needs declared keys, readable names and descriptions, which real databases often lack.

DECODE-JOIN takes the raw tables and builds the graph JoinGR expects. JoinGR is not modified, nothing is trained, and the LLM is frozen.

| Stage | What it does | LLM |
|---|---|---|
| 1. Profile | Statistics for every column, and which columns' values are contained in others | no |
| 2a. Keys | Scores each column as a primary key | no |
| 2b. Joins | Scores candidate joins. Clear ones are accepted, uncertain ones go to the LLM | no |
| 3. Review and describe | The LLM accepts, rejects or abstains on uncertain joins, and cannot add its own. Then it names and describes every column, marked resolved, tentative or unresolved | yes |
| 4. Refine and export | One pass over the weak descriptions, then JoinGR's graph format | yes |

We test five benchmarks (Spider, BIRD, KaggleDBQA, BEAVER, FIBEN) in two undocumented settings. **Stripped** has no keys or descriptions. **Obfuscated** also replaces column names with `col_001`, `col_002` and so on. **Documented** is JoinGR on its own full graph, for reference.

## Results

**Retrieval:** share of questions with every needed table in the top 15 (PR@15), using the `bge` encoder. "JoinGR alone" is its dense search, because without joins its graph walk returns nothing. "Ours" is JoinGR's walk on our graph plus the top 2 dense results (`merged`).

| Benchmark | Questions | Documented | Stripped: JoinGR alone → ours | Obfuscated: JoinGR alone → ours |
|---|---|---|---|---|
| Spider | 459 | .998 | .998 → 1.000 | .996 → 1.000 |
| BIRD | 1,171 | .963 | .949 → .989 | .893 → .986 |
| KaggleDBQA | 44 | 1.000 | 1.000 → 1.000 | 1.000 → 1.000 |
| FIBEN | 300 | .827 | .053 → .763 | .027 → .673 |
| BEAVER (`dw`) | 120 | .492 | .308 → .392 | .158 → .400 |

"Documented" is the better of JoinGR's dense search and walk.

On BEAVER, a real enterprise data warehouse, our pipeline raises PR@15 in both settings, and on obfuscated data it more than doubles it (.158 → .400).

**Join discovery:** final joins compared with the joins the gold SQL uses.

| Benchmark | Stripped P / R / F1 | Obfuscated P / R / F1 |
|---|---|---|
| Spider | .72 / .91 / .806 | .50 / .77 / .607 |
| BIRD | .70 / .82 / .758 | .57 / .80 / .669 |
| KaggleDBQA | .75 / .55 / .632 | .67 / .55 / .600 |
| FIBEN | .63 / .57 / .597 | .61 / .63 / .623 |
| BEAVER | .13 / .54 / .207 | .08 / .39 / .133 |


## Setup

Python 3.11 or later. Stages 1–2b run on a laptop without an LLM or a GPU.

```bash
git clone https://github.com/samarthsubramanya/NLP-DECODE-JOIN-FALL26.git code/decode-join-repo
cd code/decode-join-repo
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
```

Main dependencies: DuckDB, sqlglot, PyTorch, sentence-transformers and FAISS. The full list is in [requirements.txt](requirements.txt).

Data and JoinGR sit **next to** the repository:

```text
code/
  decode-join-repo/          this repository (any name works)
  data/decode-join-duckdb/   benchmark DuckDB files
  JoinGR-E656/               JoinGR, unchanged (grading and retrieval)
  datasets/                  raw KaggleDBQA and FIBEN files (grading and retrieval)
```

**LLM access (Stages 3 and 4).** We use `glm-5-3` on ASU Research Computing's Voyager gateway, which needs an ASU key and the [ASU VPN](#troubleshooting). Put the key in a `.env` file in the repository root. Git ignores that file; never commit it.

```text
VOYAGER_API_KEY=...
```

Replies are cached in `out/llm_cache/`, so repeating a run is free and gives the same answer. The cache is not in the repository, so a fresh clone calls the model and its wording can differ from ours.

**Without ASU access.** Stages 1–2b need no key or VPN, so you can still profile the data and find keys and joins. For Stages 3 and 4, use any OpenAI-compatible endpoint that supports JSON-schema output and the `reasoning_effort` setting: change `base_url` in `DEFAULTS` in [src/describe_columns.py](src/describe_columns.py), pass your model with `--model` to both stages, and put your key in `VOYAGER_API_KEY`. Results will differ from ours with another model.

## Data access

**1. Benchmark databases (about 20 GB).** All five benchmarks in all settings are on Hugging Face at [SuhxsReddy/decode-join-duckdb](https://huggingface.co/datasets/SuhxsReddy/decode-join-duckdb). The dataset is gated: log in, accept the access request on that page, then download.

```bash
hf auth login
hf download SuhxsReddy/decode-join-duckdb --repo-type dataset --local-dir ../data/decode-join-duckdb
```

To try one benchmark, skip the download. Each file is fetched when first used. Set `DECODE_JOIN_DUCKDB_DIR` to keep the files somewhere else.

**2. JoinGR**, for grading and retrieval:

```bash
curl -fL https://anonymous.4open.science/api/repo/JoinGR-E656/zip -o /tmp/JoinGR-E656.zip
mkdir ../JoinGR-E656
python -m zipfile -e /tmp/JoinGR-E656.zip ../JoinGR-E656
```

**3. Raw KaggleDBQA and FIBEN files**, for grading and retrieval on those two. IBM has taken the original FIBEN repository offline, so its link no longer works. You don't need it: our converted DuckDB files are enough to run the pipeline, and the two original files used for grading are in `data/fiben/`.

```bash
git clone https://github.com/Chia-Hsuan-Lee/KaggleDBQA.git ../datasets/KaggleDBQA
mkdir -p ../datasets/fiben-benchmark
cp data/fiben/FIBEN.sql data/fiben/FIBEN_Queries.json ../datasets/fiben-benchmark/
```

**What is already in the repository:** the list of databases per benchmark (`out/filtered/`), gold columns (`gold/`), and saved scores (`out/eval/`). Don't re-run the filter for KaggleDBQA.

Original sources: [Spider](https://yale-lily.github.io/spider), [BIRD](https://bird-bench.github.io/), [KaggleDBQA](https://github.com/Chia-Hsuan-Lee/KaggleDBQA), [BEAVER](https://huggingface.co/collections/beaverbench/beaver-dataset), FIBEN (IBM, no longer available online).

## Example: one small database

StudentMathScore from KaggleDBQA, obfuscated: three tables whose columns are only called `col_001`, `col_002` and so on.

```bash
EX="--dataset kaggledbqa_obfuscated --databases StudentMathScore"
python src/profile_columns.py $EX --force
python src/profile_columns.py $EX --overlaps
python src/primary_keys.py $EX --no-names --run example
python src/foreign_keys.py $EX --keys-run example --run example
python src/describe_columns.py $EX --joins-run example --run example --reasoning-effort low
python src/export_joingr.py $EX --stage3-run example --run example --reasoning-effort low
```

In zsh, the macOS default, write `${=EX}` instead of `$EX`.

In our run, statistics accept two joins, and both are the ones the gold SQL uses. The LLM rejects a third and leaves one column undescribed. The outputs are:

- `out/descriptions/kaggledbqa_obfuscated/example/joins/StudentMathScore.json`: every candidate join, its decision and the LLM's reason
- `out/joingr/kaggledbqa_obfuscated/example/StudentMathScore.refined.json`: names and descriptions
- `out/joingr/kaggledbqa_obfuscated/example/StudentMathScore.json`: the graph JoinGR reads

## Reproduce the main results

Datasets are `spider`, `bird`, `kaggledbqa`, `beaver` and `fiben`, each with `_stripped` or `_obfuscated`. Run everything from the repository root.

**1. Keys and joins (no LLM):**

```bash
DS=kaggledbqa_stripped
python src/profile_columns.py --dataset $DS --force
python src/profile_columns.py --dataset $DS --overlaps
python src/primary_keys.py --dataset $DS --run hybrid        # obfuscated datasets: add --no-names
python src/foreign_keys.py --dataset $DS --keys-run hybrid --run hybrid
```

Add `--databases <id> ...` to any stage to run only some databases. `--overlaps` must run before the last step, because Stage 2b uses it to find candidates for tables left without a join.

**2. LLM review, descriptions and export:**

```bash
python src/describe_columns.py --dataset $DS --joins-run hybrid --run hybrid_low --reasoning-effort low
python src/export_joingr.py --dataset $DS --stage3-run hybrid_low --run hybrid_full --reasoning-effort low
```

**3. Prepare JoinGR, once per benchmark.** JoinGR ships graphs for Spider, BIRD and BEAVER, so `build_graph` is only for `kaggledbqa` and `fiben`. The first `index` run downloads the encoders.

```bash
python -m baselines.build_graph --dataset kaggledbqa
python -m baselines.settings --dataset kaggledbqa --setting documented stripped
python -m baselines.index --dataset kaggledbqa --setting documented
python -m baselines.index --dataset kaggledbqa --setting stripped
```

**4. Score:**

```bash
python evals/grade_join_f1.py --run hybrid_low $DS            # join table above
python evals/score_joingr.py pipeline $DS hybrid_full         # retrieval table, ours
python evals/score_joingr.py alone kaggledbqa stripped        # retrieval table, JoinGR alone
```

`score_joingr.py` prints `vanilla` (dense search), `heuristic` (graph walk) and `merged` for two encoders.

**Other experiments:**

| Experiment | Where |
|---|---|
| Sparsity: nulls, placeholders, missing rows, duplicated keys | **[Current results](out/eval/sparsity/hybrid_damage/rq3_tables.md)**, `evals/sparsity_sweep.py`; earlier: [docs/rq3_results.md](docs/rq3_results.md), [docs/sparsity_hp_results.md](docs/sparsity_hp_results.md) |
| Questions and answers for sparsified databases | [docs/sparse_gold.md](docs/sparse_gold.md) |
| Component ablation | **[Current results](out/eval/ablation_hybrid/rq1_tables.md)**, `evals/ablation/`; earlier: [docs/ablation_hp.md](docs/ablation_hp.md) |
| Truncated tables | `evals/run_truncation.sh`, [docs/beaver_repair_2026-11-06.md](docs/beaver_repair_2026-11-06.md) |
| Memorization | `evals/memorization/`, `evals/perturb_values.py` |

The tables marked "Current results" use the current Stage 2b rules. The write-ups in `docs/` are dated and most describe earlier rules, so their numbers can differ.

**Tests:**

```bash
python -m pytest tests -q
```

## Troubleshooting

Stages 3 and 4 call the LLM through ASU's Voyager gateway. Stages 1–2b don't use it.

**Cannot connect to Voyager (timeout or host not found).** The gateway needs the ASU VPN. Connect to it and run the command again. For VPN setup and connection problems, see [ASU Research Computing's Cisco VPN guide](https://docs.rc.asu.edu/troubleshooting-ciscovpn/).

**`VOYAGER_API_KEY is not set`, or HTTP 401.** Create a key in the Voyager portal under Keys, and put it in `.env` as shown in [Setup](#setup).

**`Voyager HTTP 503; retrying in ...`.** The gateway is temporarily unavailable. We saw this during our own runs, and the automatic retries handled it, so no action is needed. Each request is retried up to four times, after 5, 10, 20 and 40 seconds. Other temporary errors (429, 500, 502, 504, 524) are also retried.

**The run stops with `Voyager 503` after all retries.** Wait a few minutes and run the same command again. Finished replies are cached in `out/llm_cache/`, so they are not requested again.

**PyTorch, FAISS or scikit-learn crash on macOS.** Run `python evals/share_openmp_macos.py` once in the active environment. It makes them share one OpenMP library and keeps backups.

## Code map

```text
src/                 the pipeline, one file per stage
  duckdb_driver.py     opens the benchmark files (local copy or Hugging Face)
  profile_columns.py   Stage 1   -> out/profiles/, out/overlaps/
  primary_keys.py      Stage 2a  -> out/keys/
  foreign_keys.py      Stage 2b  -> out/joins/
  describe_columns.py  Stage 3   -> out/descriptions/
  export_joingr.py     Stage 4   -> out/joingr/
baselines/           adapter around JoinGR: graphs, indexes, retrieval
evals/               grading, sparsity, ablation and memorization experiments
data/                loaders and name mappings for each benchmark
gold/                gold columns extracted from the gold SQL
poc/                 the first prototype; Stages 3 and 4 still use its LLM client and exporter
docs/                design notes and results for each stage
tests/               unit tests
licenses/            licenses of the datasets and the LLM
```

Each stage reads the previous stage's JSON files, so any stage can be rerun or inspected on its own. Declared keys, gold SQL and shipped descriptions are used only for grading, never by the pipeline.

## License

- **Our code and documentation:** [Apache License 2.0](LICENSE), with the copyright notice in [NOTICE](NOTICE). This covers `src/`, `baselines/`, `evals/`, `poc/`, `tests/`, `docs/` and the Python loaders in `data/`.
- **Dataset content is not covered by our license.** Files derived from the benchmarks in `data/`, `gold/` and `out/`, and the DuckDB copies on Hugging Face, stay under each dataset's license. Spider, BIRD and KaggleDBQA are CC BY-SA 4.0, BEAVER is MIT and FIBEN is Apache 2.0.
- **GLM-5.3** is under its own GLM-5.3 License. We call it through a gateway and include no weights.
- **JoinGR and DBAutoDoc** are used but not included.

License texts, sources and the changes we made are in [licenses/](licenses/README.md).
