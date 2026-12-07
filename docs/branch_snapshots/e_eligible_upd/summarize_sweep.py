# Summarise sweep jsonl files: python summarize_sweep.py out/eval/sparsity/<run>/*.jsonl
import json, sys
from collections import defaultdict

ORDER = ["e50", "e50_nu95", "u99", "u98", "u95", "u90", "best90", "e50_mixed", "e50_adapt", "e50_low", "ov05_adapt", "ov05_adapt_mixed", "ov05_child", "ov05_both", "adapt_nu95", "best90_mixed", "best90_ov05_mixed", "u90_ov05_mixed"]
agg = defaultdict(lambda: defaultdict(int))
for path in sys.argv[1:]:
    for line in open(path):
        r = json.loads(line)
        a = agg[(r["dataset"], r["mode"], r["rate"], r["variant"])]
        a["gold"] += r["gold"]
        for g in ("direct", "stats"):
            a[g + "_tp"] += r[g]["tp"]; a[g + "_pred"] += r[g]["predicted"]
        a["missing"] += r["gold_status"].get("missing", 0)

def prf(tp, pred, gold):
    p = tp / pred if pred else 0; r = tp / gold if gold else 0
    return p, r, (2 * p * r / (p + r) if p + r else 0)

last = None
for key in sorted(agg, key=lambda k: (k[0], k[1] != "clean", k[1], k[2], ORDER.index(k[3]) if k[3] in ORDER else 99)):
    ds, mode, rate, v = key
    if (ds, mode, rate) != last:
        print(f"\n{ds}  {mode} {rate}   (gold {agg[key]['gold']})")
        print(f"  {'variant':9} {'accepted P / R / F1':>24} {'+LLM band P / R / F1':>24} {'never proposed':>15}")
        last = (ds, mode, rate)
    a = agg[key]
    d = prf(a["direct_tp"], a["direct_pred"], a["gold"]); s = prf(a["stats_tp"], a["stats_pred"], a["gold"])
    print(f"  {v:9} {d[0]:7.3f} {d[1]:7.3f} {d[2]:7.3f}  {s[0]:7.3f} {s[1]:7.3f} {s[2]:7.3f}  {a['missing']:>12}")
