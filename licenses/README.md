# Third-party licenses

The root [LICENSE](../LICENSE) covers our own code and documentation only. Everything below keeps its own license.

## Datasets

Files derived from these datasets are in `data/`, `gold/`, `out/filtered/`, `out/sparse_filtered/` and `out/eval/`. They stay under the dataset's license, as do the DuckDB copies on Hugging Face.

| Dataset | License | File |
|---|---|---|
| [Spider](https://yale-lily.github.io/spider) | CC BY-SA 4.0 | [spider-CC-BY-SA-4.0.txt](spider-CC-BY-SA-4.0.txt) |
| [BIRD](https://bird-bench.github.io/) | CC BY-SA 4.0 | [bird-CC-BY-SA-4.0.txt](bird-CC-BY-SA-4.0.txt) |
| [KaggleDBQA](https://github.com/Chia-Hsuan-Lee/KaggleDBQA) | CC BY-SA 4.0; each source database has its own terms, listed in the file | [kaggledbqa-CC-BY-SA-4.0.md](kaggledbqa-CC-BY-SA-4.0.md) |
| [BEAVER](https://huggingface.co/collections/beaverbench/beaver-dataset) | MIT, declared on Hugging Face; no license file upstream | [beaver-MIT.txt](beaver-MIT.txt) |
| FIBEN (IBM) | Apache 2.0 | [fiben-Apache-2.0.txt](fiben-Apache-2.0.txt) |

## Models (not included in this repository)

| Model | Used for | License |
|---|---|---|
| [GLM-5.3](https://huggingface.co/zai-org/GLM-5.3) (`glm-5-3` on ASU's Voyager gateway) | join review, descriptions, refinement | GLM-5.3 License: [glm-5.3-LICENSE.txt](glm-5.3-LICENSE.txt) |
| [all-MiniLM-L6-v2](https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2) | retrieval encoder | Apache 2.0 |
| [bge-large-en-v1.5](https://huggingface.co/BAAI/bge-large-en-v1.5) | retrieval encoder | MIT |

## Software we run but do not include

| Software | Used for | License |
|---|---|---|
| [JoinGR](https://anonymous.4open.science/r/JoinGR-E656) | retrieval and its metrics, imported unchanged | none stated in the archive, so we do not redistribute it |
| [DBAutoDoc](https://www.npmjs.com/package/@memberjunction/db-auto-doc) 6.2.5 | comparison baseline | BUSL-1.1 |

Python packages are listed in [requirements.txt](../requirements.txt) and keep their own licenses.
