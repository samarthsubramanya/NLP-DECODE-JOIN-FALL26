# DECODE-JOIN

**Training-free understanding of undocumented databases for JoinGR**

© 2026 Samarth Agasthya Mandya Subramanya, Suhas Reddy Donthi Reddy, Ushnesha Daripa, Abbhijit Venkatachalam, Hetvi Pradip Patel

Developed as a course project for **CSE 576: Topics in NLP, Fall 2026**, at **Arizona State University**.
Course instructor: **Dr. Vivek Gupta**. Mentor: Abhijit Chakraborty.

Our code is under the [Apache License 2.0](LICENSE). Datasets and models keep their own licenses; see [License](#license).

**Contents:** [What it does](#what-it-does) · [Results](#results) · [Setup](#setup) · [Data access](#data-access) · [Demo](#demo) · [Reproduce the main results](#reproduce-the-main-results) · [Code map](#code-map) · [Status](#status) · [License](#license)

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

**Join discovery:** final joins compared with the joins the gold SQL uses.

| Benchmark | Stripped P / R / F1 | Obfuscated P / R / F1 |
|---|---|---|
| Spider | .72 / .91 / .806 | .50 / .77 / .607 |
| BIRD | .70 / .82 / .758 | .57 / .80 / .669 |
| KaggleDBQA | .75 / .55 / .632 | .67 / .55 / .600 |
| FIBEN | .63 / .57 / .597 | .61 / .63 / .623 |
| BEAVER (`dw`) | .13 / .54 / .207 | .08 / .39 / .133 |

Limits to keep in mind:
- **BEAVER is not solved.** Most of the joins we predict there are not used by the gold SQL, and retrieval stays below JoinGR's documented graph.
- **Spider and KaggleDBQA have almost no room to improve** on table retrieval, so they say little about the method.
- **The 2 dense slots in `merged` were chosen on these same questions**, so those scores may be slightly optimistic.
- **A description marked resolved can still be wrong.** In the demo, a Census state code is described as a FIPS code.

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

**LLM access (Stages 3 and 4).** We use `glm-5-3` on ASU Research Computing's Voyager gateway, which needs an ASU key. Put it in a `.env` file in the repository root. Git ignores that file; never commit it.

```text
VOYAGER_API_KEY=...
```

Replies are cached in `out/llm_cache/`, so repeating a run is free and gives the same answer. The cache is not in the repository, so a fresh clone calls the model and its wording can differ from ours.

**macOS crash.** If PyTorch, FAISS and scikit-learn crash together, run `python evals/share_openmp_macos.py` once in the active environment. It makes them share one OpenMP library and keeps backups.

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

**3. Raw KaggleDBQA and FIBEN files**, for grading and retrieval on those two. IBM's FIBEN repository is no longer public, so we keep the two files we need in `data/fiben/`.

```bash
git clone https://github.com/Chia-Hsuan-Lee/KaggleDBQA.git ../datasets/KaggleDBQA
mkdir -p ../datasets/fiben-benchmark
cp data/fiben/FIBEN.sql data/fiben/FIBEN_Queries.json ../datasets/fiben-benchmark/
```

**What is already in the repository:** the list of databases per benchmark (`out/filtered/`), gold columns (`gold/`), and saved scores (`out/eval/`). Don't re-run the filter for KaggleDBQA: 4 of its 8 databases were added by hand to match JoinGR's table pool, and the filter would drop them.

Original sources: [Spider](https://yale-lily.github.io/spider), [BIRD](https://bird-bench.github.io/), [KaggleDBQA](https://github.com/Chia-Hsuan-Lee/KaggleDBQA), [BEAVER](https://huggingface.co/collections/beaverbench/beaver-dataset), FIBEN (IBM).

## Demo

One small database, start to finish: three tables whose columns are only called `col_001`, `col_002` and so on. It prints the input, each stage and the output. Press Enter to move on.

```bash
python demo/demo.py
```

It recovers both joins the gold SQL uses. The LLM rejects one false join and leaves one column blank. It takes a few seconds with cached replies. Without them, Stage 3 needs the key and a few minutes.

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
| Sparsity: nulls, placeholders, missing rows, duplicated keys | `evals/sparsity_sweep.py`, [docs/rq3_results.md](docs/rq3_results.md), [docs/sparsity_hp_results.md](docs/sparsity_hp_results.md) |
| Questions and answers for sparsified databases | [docs/sparse_gold.md](docs/sparse_gold.md) |
| Component ablation | `evals/ablation/`, [docs/ablation_hp.md](docs/ablation_hp.md) |
| Truncated tables | `evals/run_truncation.sh`, [docs/beaver_repair_2026-11-06.md](docs/beaver_repair_2026-11-06.md) |
| Memorization | `evals/memorization/`, `evals/perturb_values.py` |

Those write-ups are dated, and most describe runs from before the current Stage 2b rules, so their numbers can differ from the tables above.

**Tests:**

```bash
python -m pytest tests -q
```

## Code map

```text
src/                 the pipeline, one file per stage
  duckdb_driver.py     opens the benchmark files (local copy or Hugging Face)
  profile_columns.py   Stage 1   -> out/profiles/, out/overlaps/
  primary_keys.py      Stage 2a  -> out/keys/
  foreign_keys.py      Stage 2b  -> out/joins/
  describe_columns.py  Stage 3   -> out/descriptions/
  export_joingr.py     Stage 4   -> out/joingr/
demo/                the demo and its transcript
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

## Status

**Complete:** all four stages on five benchmarks in both undocumented settings, join grading, JoinGR retrieval, the sparsity sweep without the LLM, and the test suite.

**In progress:** comparing our descriptions with [DBAutoDoc](https://www.npmjs.com/package/@memberjunction/db-auto-doc)'s on KaggleDBQA, the same comparison on the other benchmarks, and carrying the sparsity tests through to retrieval.

## License

- **Our code and documentation:** [Apache License 2.0](LICENSE), with the copyright notice in [NOTICE](NOTICE). This covers `src/`, `demo/`, `baselines/`, `evals/`, `poc/`, `tests/`, `docs/` and the Python loaders in `data/`.
- **Dataset content is not covered by our license.** Files derived from the benchmarks in `data/`, `gold/` and `out/`, and the DuckDB copies on Hugging Face, stay under each dataset's license. Spider, BIRD and KaggleDBQA are CC BY-SA 4.0, BEAVER is MIT and FIBEN is Apache 2.0.
- **GLM-5.3** is under its own GLM-5.3 License. We call it through a gateway and include no weights.
- **JoinGR and DBAutoDoc** are used but not included.

License texts, sources and the changes we made are in [licenses/](licenses/README.md).
