"""Join precision / recall / F1 of the final graph (accepted + LLM-accepted) against the joins the gold SQL uses,
pooled over the databases that have such joins. These are the join numbers in the README.

    python evals/grade_join_f1.py --run hybrid_low spider_stripped bird_obfuscated ...
Reads out/descriptions/<dataset>/<run>/joins/. Needs the JoinGR graphs (README, step 1 and "Score retrieval").
"""
import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "src"), str(ROOT / "evals")]
import labels                                    # noqa: E402
import sparsity_sweep as sw                      # noqa: E402
from grade_beaver import prf, query_joins        # noqa: E402
from grade_joins_all import load_gold            # noqa: E402

ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
ap.add_argument("datasets", nargs="+")
ap.add_argument("--run", default="hybrid_low")
args = ap.parse_args()
for ds in args.datasets:
    files = sorted((ROOT / f"out/descriptions/{ds}/{args.run}/joins").glob("*.json"))
    if not files:
        sys.exit(f"no joins for {ds} run {args.run}: run src/describe_columns.py first")
    _, mapping, _ = load_gold(ds)
    questions = sw.gold_questions(labels.documented(ds))
    tp = predicted = total = n = 0
    for f in files:
        gold = set(query_joins(questions, f.stem.lower()))
        if not gold:
            continue
        edges = {labels.norm_edge(mapping, f.stem, e) for e in json.loads(f.read_text())["graphs"]["llm"]}
        tp, predicted, total, n = tp + len(edges & gold), predicted + len(edges), total + len(gold), n + 1
    print(ds, n, "dbs", json.dumps(prf(tp, predicted, total)))
