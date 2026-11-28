#!/usr/bin/env bash
# Run from the repository root. Re-score saved predictions; no pipeline or LLM calls.
set -euo pipefail
for sparse_case in beaver_stripped__fk_null_0.5_s0 fiben_obfuscated__fk_null_0.37_s999; do
  gold_dataset="${sparse_case%%__*}"
  evaluation_dir="out/eval/sparsity/current_sparse_gold/$sparse_case"
  conda run -n nlp --no-capture-output python evals/score_sparse_retrieval.py \
    --gold "out/sparse_filtered/$gold_dataset" \
    --conditions "out/sparse_filtered/$gold_dataset/conditions/$sparse_case" \
    --graph "$evaluation_dir/graph.json" \
    --predictions "$evaluation_dir/predictions.jsonl" \
    --out "$evaluation_dir/scores.json" > "$evaluation_dir/summary.json"
  printf 'Scored %s: %s/scores.json\n' "$sparse_case" "$evaluation_dir"
done
