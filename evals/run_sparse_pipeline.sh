#!/bin/bash
# DECODE-JOIN Stages 1-4 on one sparse copy, in an isolated working copy so out/ here is not touched
# (Stage 1 profiles are per dataset, so each copy needs its own tree). Needs the LLM for Stages 3-4.
#   evals/run_sparse_pipeline.sh <work_dir> <dataset variant> <sparse duckdb> [documented duckdb]
#   e.g. evals/run_sparse_pipeline.sh out/sparse_eval/bird_stripped/pk_null_0.1_s0 bird_stripped \
#          out/sparse_runs/bird_stripped/pk_null_0.1_s0/databases/decode_join_bird_dev_stripped.duckdb \
#          data/bird/decode_join_bird_dev.duckdb
# The sparse file is linked under the name the dataset's preset reads; the documented file (questions,
# labels) is linked next to it. Graphs end in <work_dir>/quartile/out/joingr/<dataset>/ddb_full.
set -eu
root=$(pwd); py=${PYTHON:-python}
work=$(mkdir -p "$1" && cd "$1" && pwd); ds=$2; sparse=$(cd "$(dirname "$3")" && pwd)/$(basename "$3")
documented=${4:-}
copy=$work/quartile
export HF_HUB_OFFLINE=${HF_HUB_OFFLINE:-1} TOKENIZERS_PARALLELISM=false DECODE_JOIN_DUCKDB_DIR=$work/db
mkdir -p "$copy/out/filtered" "$work/db"
cp -R src poc evals baselines gold "$copy/"
ln -sf "$root/.env" "$copy/.env"; ln -sfn "$root/artifacts" "$copy/artifacts"
cp -R "out/filtered/$ds" "$copy/out/filtered/"
base=${ds%_stripped}; base=${base%_obfuscated}   # join grading reads the documented labels
[ "$base" != "$ds" ] && [ -d "out/filtered/$base" ] && cp -R "out/filtered/$base" "$copy/out/filtered/"
want=$($py -c "import json;print(json.load(open('out/filtered/$ds/summary.json'))['settings']['db_file'])")
ln -sf "$sparse" "$work/db/$want"
if [ -n "$documented" ]; then
  ln -sf "$(cd "$(dirname "$documented")" && pwd)/$(basename "$documented")" "$work/db/$(basename "$documented")"
fi
flag=""; [[ $ds == *_obfuscated ]] && flag="--no-names"
cd "$copy"
echo "== stage 1 profile";      $py src/profile_columns.py --dataset "$ds" --force
echo "== stage 2a keys";        $py src/primary_keys.py --dataset "$ds" --run ddb $flag
echo "== stage 2b joins";       $py src/foreign_keys.py --dataset "$ds" --keys-run ddb --run ddb
echo "== stage 3 describe";     $py src/describe_columns.py --dataset "$ds" --joins-run ddb --run ddb_low \
                                    --reasoning-effort low --workers 8
echo "== stage 4 export";       $py src/export_joingr.py --dataset "$ds" --stage3-run ddb_low --run ddb_full \
                                    --reasoning-effort low --workers 8
echo "== joins graded";         $py evals/grade_joins_all.py --dataset "$ds" --run ddb_low || true
echo "done: $copy/out/joingr/$ds/ddb_full"
