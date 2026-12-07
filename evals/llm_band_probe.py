"""RQ3: does LLM adjudication of the band stop false joins on sparse data, and does it pay off with repair?

One perturbation point per database is built in memory as in sparsity_sweep.py (any of its modes, incl. the
medium/hard mixes) and profiled with the pipeline defaults (e rule, zero_missing). Stage 2b runs with repair off and
on (repair_isolated 2, partial overlaps at overlap_min_share .05); Stage 3's adjudication then judges each band.
Graded like the sweep with --gold-sql (equi-join pairs of the gold SQL; recall-only label, so precision is a lower
bound), on three graphs: direct (accepted), stats (accepted + band), llm (accepted + llm_accept).
LLM calls go through describe_columns.Voyager (cached in out/llm_cache).

Usage (from the repo root):
    python evals/llm_band_probe.py --dataset bird_stripped --mode hard [--dry]
"""
import argparse
import json
import sys
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "src"), str(ROOT / "evals")]
import describe_columns as dc                   # noqa: E402
import foreign_keys as fk                       # noqa: E402
import labels                                   # noqa: E402
import primary_keys as pk                       # noqa: E402
import sparsity_sweep as sw                     # noqa: E402
from grade_beaver import prf, query_joins       # noqa: E402
from grade_joins_all import load_gold           # noqa: E402
from profile_columns import DEFAULTS as P       # noqa: E402

OUT = ROOT / "out/eval/sparsity/llm_band"


def adjudicate_retrying(llm, prof, keys, joins, cfg, attempts=4, wait=60):
    """The gateway sometimes answers 500 past Voyager's own retries; finished calls are cached, so a retry resumes."""
    for i in range(attempts):
        try:
            return dc.adjudicate(llm, prof, keys, joins, cfg)   # a failed call leaves every decision unchanged
        except (RuntimeError, OSError, ConnectionError) as e:   # gateway 500s and dropped connections
            if i == attempts - 1:
                raise
            print(f"  retry {i + 1} after: {str(e)[:80]}", flush=True)
            time.sleep(wait)


def grade(joins, gold, mapping, db, graph):
    edges = {labels.norm_edge(mapping, db, e) for e in joins["graphs"][graph]}
    return len(edges & gold), len(edges)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dataset", required=True)
    ap.add_argument("--mode", required=True, choices=sorted({m for m, _ in sw.POINTS}))
    ap.add_argument("--rate", type=float, default=0)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--reasoning-effort", default="low")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--dry", action="store_true", help="count band records per arm; no LLM calls")
    args = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    tag = f"{args.dataset}__{args.mode}_{args.rate}"
    llm_cfg = {**dc.DEFAULTS, "reasoning_effort": args.reasoning_effort, "workers": args.workers}
    llm = None if args.dry else dc.Voyager(llm_cfg, OUT / f"{tag}.calls.jsonl")
    arms = {"plain": {**fk.DEFAULTS}, "repair": {**fk.DEFAULTS, "repair_isolated": 2}}

    base = labels.documented(args.dataset)
    _, mapping, _ = load_gold(args.dataset)
    questions = sw.gold_questions(base)
    tot = {f"{a}/{g}": [0, 0] for a in arms for g in ("direct", "stats", "llm")}
    verdicts_tot = {a: Counter() for a in arms}
    band_gold = {a: [0, 0] for a in arms}       # band records that are gold / all band records
    n_gold = 0
    rows = []
    for d in json.loads((ROOT / f"out/filtered/{args.dataset}/databases.json").read_text()):
        db = d["db_id"]
        clean = json.loads((ROOT / f"out/profiles/{args.dataset}/{db}.json").read_text())
        gold = set(query_joins(questions, db.lower()))
        if base == "fiben":
            nrows = {t.lower(): v["rows"] for t, v in clean["tables"].items()}
            gold = {f for f in gold if all(nrows.get(t, 0) for t, _ in f)}
        if not gold:
            continue
        names = sw.shown_names(clean, mapping, db)
        oriented = [o for o in (sw.orient([names[x] for x in p], clean) for p in gold if all(x in names for x in p)) if o]
        con = sw.copy_db(d["duckdb_file"], d["duckdb_schema"], d["tables"])
        sw.perturb(con, args.mode, args.rate, sorted({t for _, t in oriented}) if args.mode in ("pk_null", "pk_ph", "pk_dup")
                   else sorted({s for s, _ in oriented}), d["tables"], args.seed, oriented)
        prof = sw.profile_database(con, "s", d["tables"], {**P, "seed": args.seed}, db, log=lambda *_: None)
        overlaps = sw.partial_overlaps(con, "s", prof["tables"], P)
        con.close()
        keys = pk.score_database(prof, {**pk.DEFAULTS, "use_names": not args.dataset.endswith("_obfuscated")})
        row = {"db": db, "gold": len(gold)}
        for arm, jcfg in arms.items():
            joins = fk.score_database(prof, keys, {**jcfg, "keys_run": "probe"}, overlaps)
            band = [r for r in joins["candidates"] if r["decision"] == "band"]
            band_gold[arm][0] += sum(labels.norm_edge(mapping, db, r) in gold for r in band)
            band_gold[arm][1] += len(band)
            if args.dry:
                joins["graphs"]["llm"] = joins["graphs"]["direct"]
                verdicts = {}
            else:
                verdicts = adjudicate_retrying(llm, prof, keys, joins, llm_cfg) if band else {}
                if not band:
                    joins["graphs"]["llm"] = joins["graphs"]["direct"]
            verdicts_tot[arm].update(verdicts)
            row[arm] = {"band": len(band), "verdicts": dict(verdicts)}
            for g in ("direct", "stats", "llm"):
                tp, pr = grade(joins, gold, mapping, db, g)
                row[arm][g] = [tp, pr]
                tot[f"{arm}/{g}"][0] += tp
                tot[f"{arm}/{g}"][1] += pr
        n_gold += len(gold)
        rows.append(row)
        print(f"{db}: band plain {row['plain']['band']} {row['plain']['verdicts']} | repair {row['repair']['band']} "
              f"{row['repair']['verdicts']}", flush=True)
    summary = {"dataset": args.dataset, "mode": args.mode, "rate": args.rate, "gold": n_gold, "dry": args.dry,
               **{k: prf(v[0], v[1], n_gold) for k, v in tot.items()},
               "verdicts": {a: dict(v) for a, v in verdicts_tot.items()},
               "band_gold": {a: {"gold": v[0], "band": v[1]} for a, v in band_gold.items()}}
    if not args.dry:
        (OUT / f"{tag}.json").write_text(json.dumps({"summary": summary, "per_db": rows}, indent=1))
    print(json.dumps(summary))


if __name__ == "__main__":
    main()
