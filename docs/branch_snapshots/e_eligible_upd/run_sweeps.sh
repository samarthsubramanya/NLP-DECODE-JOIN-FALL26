#!/bin/zsh
# Re-run the sweeps of this branch. Run from the repo root. Edit DBS to a folder of symlinks to the DuckDB files
# (see snapshot.md, "Environment"). Each block writes one results folder under out/eval/sparsity/.
export HF_HUB_OFFLINE=1 DECODE_JOIN_DUCKDB_DIR=${DBS:-$HOME/decode_join_dbs}
PY=/opt/anaconda3/envs/nlp/bin/python
SETS=(spider spider_stripped spider_obfuscated bird bird_stripped bird_obfuscated fiben fiben_stripped fiben_obfuscated)
BEAVER=(beaver beaver_stripped beaver_obfuscated)

run() {   # run <out dir> <modes...> -- <variants...>
  local out=$1; shift; local modes=(); while [[ $1 != -- ]]; do modes+=$1; shift; done; shift
  mkdir -p $out
  for d in $SETS; do rm -f $out/$d.jsonl
    $PY evals/sparsity_sweep.py --datasets $d --variants $@ --modes $modes --out $out/$d.jsonl 2>&1 | grep -E "gold FKs|Error"; done
  for d in $BEAVER; do rm -f $out/$d.jsonl
    $PY evals/sparsity_sweep.py --datasets $d --gold-sql --variants $@ --modes clean:0 --out $out/$d.jsonl 2>&1 | grep -E "gold FKs|Error"; done
}

case ${1:-combo} in
  best90)  run out/eval/sparsity/best90 clean:0 pk_dup:0.05 pk_conf:0.01 pk_conf:0.03 pk_conf:0.1 -- e50 u99 u98 u95 u90 best90 ;;
  contain) run out/eval/sparsity/contain clean:0 -- e50 e50_mixed e50_adapt e50_low ov05_adapt ov05_adapt_mixed ov05_child ov05_both adapt_nu95 ;;
  combo)   run out/eval/sparsity/combo clean:0 -- e50 best90 e50_mixed ov05_adapt_mixed u90 best90_mixed best90_ov05_mixed u90_ov05_mixed ;;
esac
# summary: $PY docs/branch_snapshots/e_eligible_upd/summarize_sweep.py out/eval/sparsity/combo/*.jsonl
