"""Sparsity sweep (rq3_plan Step 2, mentor 2026-11-11: make the existing datasets as sparse as possible and
measure how far the method sits from its thresholds). No LLM; nothing is written to out/ except the results.

Each database is copied into an in-memory DuckDB, one perturbation is applied, then Stage 1, 2a and 2b run and
graphs.direct (accepted) and graphs.stats (accepted + LLM band) are graded against the declared FKs.

Modes (gold picks the columns, the pipeline never sees it; rows chosen by hash(rowid, seed)):
    clean       no change
    pk_null     null max(1, rate x rows) rows of every gold FK target column
    fk_null     null max(1, rate x rows) rows of every gold FK source column
    row_sample  keep ceil(rate x rows) rows of every table, independently (truncation: breaks referential integrity)
    pk_dup      append a copy of max(1, rate x rows) rows of every gold FK target table (keys no longer unique:
                denormalized or re-appended extracts)
    pk_ph       set max(1, rate x rows) rows of every gold FK target column to a placeholder ('N/A'; 0 for numbers)
    fk_ph       the same for every gold FK source column
    rand_null   null rate x rows rows of every column of every table (rows drawn per column)
    consistent  keep ceil(rate x rows) rows of every gold FK target table, then delete the source rows whose value
                is no longer in the target (a consistent subset extract: smaller tables, joins still valid)

Variants, scored on the same profile. Nulls are handled by the e rule only (missing share e = (nulls +
placeholder rows) / rows; a key-like column is key family, unique among non-missing values, e <= cap; Stage 2a
multiplies the score by (1 - e)). The variants differ in the cap and the Stage 2b options:
    strict      cap 0: a key target has no missing value at all (and the empty-or-zero reject at .5)
    e20         cap 0.2
    e50         cap 0.5, the pipeline default
    e_none      no cap
    e50_adapt   e50 + containment into an int target divided by the target's id density (floor .5), so a parent
                missing rows is not gated by G6 / the orphan penalty

Threshold distance: for every gold FK, the best record's decision and its score minus the accept cutoff (60).
"missing" = no containment pair at all (the target was not key-like, or containment fell under .5).

Usage (from the repo root):
    python evals/sparsity_sweep.py --datasets spider bird fiben spider_obfuscated bird_obfuscated fiben_obfuscated
Writes out/eval/sparsity/sweep.jsonl (one line per dataset x db x mode x rate x variant).
"""
import argparse
import copy
import json
import math
import statistics
import sys
import time
from collections import Counter
from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "src"), str(ROOT / "evals")]
import foreign_keys as fk                       # noqa: E402
import labels                                   # noqa: E402
import primary_keys as pk                       # noqa: E402
from duckdb_driver import LOCAL_DIR             # noqa: E402
from grade_beaver import prf                    # noqa: E402
from grade_beaver import query_joins            # noqa: E402
from grade_joins_all import load_gold           # noqa: E402
from profile_columns import DEFAULTS as P_DEFAULTS, key_like, mark_e_eligible, mark_fallback_key, mark_near_unique, partial_overlaps, profile_database, q  # noqa: E402

# combined levels (rate ignored): rows kept per table, then cells nulled. medium/hard drop rows per table independently
# (truncation); the _c versions keep the rows that surviving children reference (consistent sampling)
MIXES = {"medium": [("row_sample", 0.7), ("rand_null", 0.1)], "hard": [("row_sample", 0.5), ("rand_null", 0.3)],
         "medium_c": [("consistent", 0.7), ("rand_null", 0.1)], "hard_c": [("consistent", 0.5), ("rand_null", 0.3)]}
POINTS = [("clean", 0)] + [("pk_null", r) for r in (0.001, 0.01, 0.1)] + \
         [("fk_null", r) for r in (0.5, 0.9)] + [("row_sample", r) for r in (0.5, 0.1)] + \
         [("pk_ph", 0.1), ("fk_ph", 0.5)] + [("rand_null", r) for r in (0.1, 0.3, 0.5)] + \
         [("consistent", r) for r in (0.7, 0.5, 0.3, 0.1)] + [("row_sample", r) for r in (0.7, 0.3)] + [(m, 0) for m in MIXES] + \
         [("pk_dup", r) for r in (0.01, 0.05, 0.2)]
RANK = {"accepted": 0, "band": 1, "llm_accept": 1, "llm_reject": 1, "llm_abstain": 1, "rejected_score": 2, "rejected_gate": 3}   # llm_*: band records after Stage 3
OUT = ROOT / "out/eval/sparsity/sweep.jsonl"


def gold_questions(base):
    """Our gold set's questions (baselines/gold_columns.py) in the form grade_beaver.query_joins reads."""
    import re
    import sqlglot
    from baselines.gold_columns import DIALECTS, DOUBLE_QUOTED_STRINGS, SQL_FIELDS
    from baselines.joingr import load_source_graph
    out = []
    for q_ in load_source_graph(base)["queries"]:
        sql = next((q_[f] for f in SQL_FIELDS if q_.get(f)), "")
        if base in DOUBLE_QUOTED_STRINGS:
            sql = re.sub(r'"([^"]*)"', r"'\1'", sql)
        try:
            sqlglot.parse_one(sql, read=DIALECTS[base])
        except sqlglot.errors.SqlglotError:      # query_joins only catches ParseError
            continue
        out.append({"db_id": (q_.get("db_id") or "dw").lower(), "gold_sql": sql, "dialect": DIALECTS[base]})
    return out


def orient(pair, prof):
    """(source, target) of an unordered gold pair, in profile names: the unique end is the target; two unique
    ends: the table with more rows is the target. None if a column is missing from the profile."""
    a, b = sorted(pair, key=lambda x: (x[0], x[1]))
    pa, pb = (prof["tables"].get(x[0], {}).get("columns", {}).get(x[1]) for x in (a, b))
    if pa is None or pb is None:
        return None
    uniq = [p["rows"] > p["nulls"] and p["distinct"] == p["rows"] - p["nulls"] for p in (pa, pb)]
    rows = [prof["tables"][x[0]]["rows"] for x in (a, b)]
    if uniq[0] and (not uniq[1] or rows[0] > rows[1]):
        return b, a
    return a, b


def shown_names(prof, mapping, db):
    """{(table lower, real column lower): (table, column as in the data)}."""
    if mapping:
        return {(t.lower(), c.lower()): (t, s) for t, cols in mapping[db]["columns"].items() for c, s in cols.items()}
    return {(t.lower(), c.lower()): (t, c) for t, v in prof["tables"].items() for c in v["columns"]}


def copy_db(src_file, schema, tables):
    con = duckdb.connect()
    con.execute(f"ATTACH '{Path(LOCAL_DIR) / src_file}' AS src (READ_ONLY)")
    con.execute("CREATE SCHEMA s")
    for t in tables:
        con.execute(f"CREATE TABLE s.{q(t)} AS SELECT * FROM src.{q(schema)}.{q(t)}")
    con.execute("DETACH src")
    return con


def pick(table, n, seed):
    return f"SELECT rowid FROM s.{q(table)} ORDER BY hash(rowid, {int(seed)}) LIMIT {int(n)}"


def placeholder(con, t, c):
    dtype = con.execute("SELECT data_type FROM information_schema.columns WHERE table_schema = 's' AND table_name = ? "
                        "AND column_name = ?", [t, c]).fetchone()[0]
    return "'N/A'" if dtype == "VARCHAR" else "0"     # int keys: 0 is a placeholder to e only with zero_missing


def perturb(con, mode, rate, cols, tables, seed, pairs=()):
    if mode in MIXES:
        for m, r in MIXES[mode]:
            perturb(con, m, r, cols, tables, seed, pairs)
    elif mode in ("pk_ph", "fk_ph"):
        for t, c in cols:
            rows = con.execute(f"SELECT count(*) FROM s.{q(t)}").fetchone()[0]
            if rows:
                con.execute(f"UPDATE s.{q(t)} SET {q(c)} = {placeholder(con, t, c)} "
                            f"WHERE rowid IN ({pick(t, max(1, round(rate * rows)), seed)})")
    elif mode == "pk_dup":
        for t in sorted({t for t, _ in cols}):
            rows = con.execute(f"SELECT count(*) FROM s.{q(t)}").fetchone()[0]
            if rows:
                con.execute(f"INSERT INTO s.{q(t)} SELECT * FROM s.{q(t)} WHERE rowid IN ({pick(t, max(1, round(rate * rows)), seed)})")
    elif mode == "rand_null":
        for t in tables:
            rows = con.execute(f"SELECT count(*) FROM s.{q(t)}").fetchone()[0]
            names = [r[0] for r in con.execute("SELECT column_name FROM information_schema.columns WHERE "
                                               "table_schema = 's' AND table_name = ?", [t]).fetchall()]
            for i, c in enumerate(names):
                if round(rate * rows):
                    con.execute(f"UPDATE s.{q(t)} SET {q(c)} = NULL WHERE rowid IN ({pick(t, round(rate * rows), seed * 1000 + i)})")
    elif mode == "consistent":
        for t in sorted({t for _, (t, _) in pairs}):
            rows = con.execute(f"SELECT count(*) FROM s.{q(t)}").fetchone()[0]
            con.execute(f"DELETE FROM s.{q(t)} WHERE rowid NOT IN ({pick(t, max(1, math.ceil(rate * rows)), seed)})")
        deleted = True
        while deleted:            # to a fixpoint, so chains a -> b -> c end up consistent too
            deleted = False
            for (st, sc), (tt, tc) in sorted(pairs):
                if st != tt:
                    n = con.execute(f"DELETE FROM s.{q(st)} WHERE {q(sc)} IS NOT NULL AND CAST({q(sc)} AS VARCHAR) NOT IN "
                                    f"(SELECT CAST({q(tc)} AS VARCHAR) FROM s.{q(tt)} WHERE {q(tc)} IS NOT NULL)").fetchone()[0]
                    deleted = deleted or n > 0
    elif mode in ("pk_null", "fk_null"):
        for t, c in cols:
            rows = con.execute(f"SELECT count(*) FROM s.{q(t)}").fetchone()[0]
            if rows:
                con.execute(f"UPDATE s.{q(t)} SET {q(c)} = NULL WHERE rowid IN ({pick(t, max(1, round(rate * rows)), seed)})")
    elif mode == "row_sample":
        for t in tables:
            rows = con.execute(f"SELECT count(*) FROM s.{q(t)}").fetchone()[0]
            con.execute(f"DELETE FROM s.{q(t)} WHERE rowid NOT IN ({pick(t, max(1, math.ceil(rate * rows)), seed)})")


def variant_profile(prof, cap=P_DEFAULTS["missing_cap"], near_unique=None, store_min=0.5, overlap_share=None, dup_e=False,
                    copies=True):
    """The profile as Stage 1 would write it under one rule set. `prof` is a superset (no missing cap, near-unique
    columns flagged, pairs stored down to SUPER_STORE), so its pairs cover every candidate target; flags are
    re-marked with this cap and the pairs filtered to the targets key-like under it and to containment >= store_min
    (the profiler's containment_store_min)."""
    p = copy.deepcopy(prof)
    for t in p["tables"].values():
        for c in t["columns"].values():
            for k in ("near_unique", "e_eligible", "fallback_key") + (() if copies else ("copy_rows",)):
                c.pop(k, None)
            if dup_e and c["rows"]:    # e = (missing + duplicate rows) / rows, in the Stage 1 cap and Stage 2a's (1 - e)
                missing = round(c["missing_share"] * c["rows"])
                dup = max(0, c["rows"] - missing - c.get("distinct_real", c["distinct"]))
                c["missing_share"] = min(1.0, (missing + dup) / c["rows"])
        mark_near_unique(t, near_unique)
        mark_e_eligible(t, cap)
        mark_fallback_key(t)
    ok = {(t, c) for t, v in p["tables"].items() for c, x in v["columns"].items() if key_like(x)}
    col = lambda x: p["tables"][x[0]]["columns"][x[1]]
    p["containment"] = [r for r in p["containment"] if tuple(r["target"]) in ok and r["containment"] >= store_min
                        and col(r["target"])["distinct"] >= store_min * col(r["source"])["distinct"]]  # profiler's prefilter
    return p


SUPER_STORE, SUPER_NEAR_UNIQUE, SUPER_OVERLAP = 0.1, 0.95, 0.05
ADAPT = {"containment_adaptive": 0.5}
E50 = {"cap": 0.5}
VARIANTS = [   # name, profile rule, Stage 2a overrides, Stage 2b overrides (Stage 2a's missing_cap follows the rule)
    ("strict", {"cap": 0.0}, {"empty_or_zero_max": 0.5}, {}),
    ("initial", {"cap": 0.0, "keep0": True, "copies": False}, {"empty_or_zero_max": 0.5}, {}),
    # DBAutoDoc as the paper states it: its PK score alone (no R rules), nulls as x0.7 and u = distinct / rows,
    # 0 a real id, its FK score (no distribution term), G1 on, the 2-distinct prefilter, no cap, repair or rescale
    ("dbautodoc", {"cap": None, "keep0": True, "copies": False},
     {"rules": [], "empty_or_zero_max": 0.5, "paper_nulls": True},
     {"paper_weights": True, "g1": True, "min_source_distinct": 2, "dist_no_accept_below": None}),   # first pipeline: all gates, no sparsity handling
    ("e20", {"cap": 0.2}, {}, {}),
    ("e50", E50, {}, {}),                                                          # the pipeline default
    ("e_none", {"cap": None}, {}, {}),
    ("e50_adapt", E50, {}, ADAPT),
    ("e50_adapt9", E50, {}, {**ADAPT, "adaptive_max_density": 0.9}),               # adapt gappy targets only
    ("e50_gate", E50, {}, {**ADAPT, "adaptive_gate_only": True}),                  # adapt G6 only
    ("e50_low", {**E50, "store_min": 0.1}, {}, {"containment_adaptive": 0.1}),     # exp: lower storage floor
    ("e50_nu", {**E50, "near_unique": 0.98}, {}, {}),                              # exp: near-unique keys
    ("e50_nu95", {**E50, "near_unique": 0.95}, {}, {}),
    ("edup_nu95", {**E50, "near_unique": 0.95, "dup_e": True}, {}, {}),            # e counts duplicate rows too
    ("edup_nu98", {**E50, "near_unique": 0.98, "dup_e": True}, {}, {}),
    ("ov05_adapt", {**E50, "overlap_share": 0.05}, {}, {**ADAPT, "repair_isolated": 2}),   # truncation fix + repair
    ("e50_copies", {**E50, "copies": False}, {}, {}),                              # exact copy rows break keys (before dedup_rows)
    ("ov05_child", {**E50, "overlap_share": 0.05}, {}, {**ADAPT, "adaptive_by": "children", "repair_isolated": 2}),
    ("ov05_child_g1b", {**E50, "overlap_share": 0.05}, {}, {**ADAPT, "adaptive_by": "children", "repair_isolated": 2, "g1": "blacklist"}),
    ("hybrid", {**E50, "overlap_share": 0.05}, {}, {**ADAPT, "adaptive_by": "children", "repair_isolated": 2, "g1": "blacklist", "hybrid": True}),
    ("ov05_both", {**E50, "overlap_share": 0.05}, {}, {**ADAPT, "adaptive_by": "both", "repair_isolated": 2}),
    ("both_nu95", {**E50, "overlap_share": 0.05, "near_unique": 0.95}, {}, {**ADAPT, "adaptive_by": "both", "repair_isolated": 2}),
    ("adapt_nu95", {**E50, "overlap_share": 0.05, "near_unique": 0.95}, {}, {**ADAPT, "repair_isolated": 2}),
    ("e50_keep0", {**E50, "keep0": True}, {}, {}),                                 # 0 is a value (before zero_missing)
    ("keep0_repair", {**E50, "keep0": True, "overlap_share": 0.05}, {}, {"repair_isolated": 2}),
]
# duplicate x partial-overlap grid (Tursio 2026: keys at distinct >= .95 rows): repair on (2 partners per isolated
# table), overlap_min_share x near_unique_min; ov05_nuoff is the current setting with repair on
GRID = [(f"ov{round(o * 100):02d}_nu{'off' if n is None else round(n * 100)}", {**E50, "near_unique": n, "overlap_share": o},
         {}, {"repair_isolated": 2}) for o in (0.05, 0.2, 0.4) for n in (None, 0.95, 0.98)]


def near_miss(joins, gold, mapping, db, accept, delta):
    """LLM workload and reach: gold / other candidates in the band [accept, accept+delta) and just below it
    [accept-delta, accept). A band widened downward would send the second group to the LLM too."""
    out = {"band": [0, 0], "below": [0, 0]}
    for r in joins["candidates"]:
        sc = r.get("score")
        if sc is None:
            continue
        k = "band" if accept <= sc < accept + delta else "below" if accept - delta <= sc < accept else None
        if k:
            out[k][0 if labels.norm_edge(mapping, db, r) in gold else 1] += 1
    return out


def threshold_view(joins, gold, mapping, db, accept):
    best = {}
    for r in joins["candidates"]:
        e = labels.norm_edge(mapping, db, r)
        if e in gold and (e not in best or RANK[r["decision"]] < RANK[best[e]["decision"]]
                          or (r["decision"] == best[e]["decision"] and r.get("score", 0) > best[e].get("score", 0))):
            best[e] = r
    status = Counter(best[e]["decision"] if e in best else "missing" for e in gold)
    margins = [best[e]["score"] - accept for e in gold if e in best and "score" in best[e]]
    return dict(status), margins


def run_point(con_factory, mode, rate, args, ctx):
    variants = [v for v in VARIANTS + GRID if v[0] in args.variants] if args.variants else VARIANTS
    con = con_factory()
    perturb(con, mode, rate, ctx["pk_cols"] if mode in ("pk_null", "pk_ph", "pk_dup") else ctx["fk_cols"], ctx["tables"], args.seed,
            ctx["pairs"])
    sup = {**P_DEFAULTS, "seed": args.seed, "missing_cap": None, "containment_store_min": SUPER_STORE,
           "near_unique_min": SUPER_NEAR_UNIQUE}
    prof = profile_database(con, "s", ctx["tables"], sup, ctx["db"], log=lambda *_: None)
    # keep0: 0 is a real value in int keys (zero_missing off) from Stage 1 on, so a second profile
    prof0 = profile_database(con, "s", ctx["tables"], {**sup, "zero_missing": False},
                             ctx["db"], log=lambda *_: None) if any(v[1].get("keep0") for v in variants) else None
    overlaps = partial_overlaps(con, "s", prof["tables"], {**P_DEFAULTS, "overlap_min_share": SUPER_OVERLAP}) \
        if any("overlap_share" in v[1] for v in variants) else []
    con.close()
    out = []
    for variant, rule, kcfg, jcfg in variants:
        p = variant_profile(prof0 if rule.get("keep0") else prof, **{k: v for k, v in rule.items() if k != "keep0"})
        share = rule.get("overlap_share")
        ov = [o for o in overlaps if share is not None and o["shared"] >= share * min(o["a_distinct"], o["b_distinct"])]
        keys = pk.score_database(p, {**pk.DEFAULTS, "use_names": ctx["use_names"], "missing_cap": rule["cap"], **kcfg})
        joins = fk.score_database(p, keys, {**fk.DEFAULTS, "keys_run": variant, **jcfg}, ov)
        row = {"dataset": ctx["dataset"], "db": ctx["db"], "mode": mode, "rate": rate, "variant": variant,
               "seed": args.seed, "gold_source": ctx["gold_source"], "counts": joins["counts"], "gold": len(ctx["gold"])}
        if getattr(args, "save_stage2", None):   # inputs for src/describe_columns.py --joins-run <this>
            for kind, obj in (("keys", keys), ("joins", joins)):
                d = ROOT / "out" / kind / ctx["dataset"] / (variant if kind == "keys" else args.save_stage2)
                d.mkdir(parents=True, exist_ok=True)
                (d / f"{ctx['db']}.json").write_text(json.dumps(obj, indent=1, sort_keys=True))
        if getattr(args, "llm_client", None):   # Stage 3 on the band, as llm_band_probe (cached calls)
            from llm_band_probe import adjudicate_retrying
            if any(r["decision"] == "band" for r in joins["candidates"]):
                row["verdicts"] = adjudicate_retrying(args.llm_client, p, keys, joins, args.llm_cfg)
            else:
                joins["graphs"]["llm"] = joins["graphs"]["direct"]
        if getattr(args, "export_graph", None) and "llm" in joins["graphs"]:   # JoinGR input, joins only
            from poc import export
            d = ROOT / "out/joingr" / ctx["dataset"] / f"{args.export_graph}_{variant}_{mode}{rate}"
            d.mkdir(parents=True, exist_ok=True)
            g = export.build({ctx["db"]: {"profiles": p, "keys": keys, "joins": joins}}, "llm",
                             {"export": {"table_key": "{db}.{table}"}})
            (d / f"{ctx['db']}.json").write_text(json.dumps(g))
        for g in ("direct", "stats") + (("llm",) if "llm" in joins["graphs"] else ()):
            edges = {labels.norm_edge(ctx["mapping"], ctx["db"], e) for e in joins["graphs"][g]}
            row[g] = {"tp": len(edges & ctx["gold"]), "predicted": len(edges)}
        row["near_miss"] = near_miss(joins, ctx["gold"], ctx["mapping"], ctx["db"], fk.DEFAULTS["accept"],
                                     fk.DEFAULTS["delta"])
        row["gold_status"], row["margins"] = threshold_view(joins, ctx["gold"], ctx["mapping"], ctx["db"],
                                                            fk.DEFAULTS["accept"])
        out.append(row)
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--datasets", nargs="+", required=True)
    ap.add_argument("--databases", nargs="*", help="only these db_ids")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--variants", nargs="*", help="only these variants, from VARIANTS or GRID (default: all of VARIANTS)")
    ap.add_argument("--modes", nargs="*", help="only these points, as mode:rate (e.g. clean:0 row_sample:0.1)")
    ap.add_argument("--out", default=str(OUT))
    ap.add_argument("--gold-sql", action="store_true",
                    help="grade against the join pairs in our gold SQL (gold/<dataset>.json questions) instead of "
                         "declared FKs; recall-only label, so precision is a lower bound")
    ap.add_argument("--llm", action="store_true", help="also run Stage 3 (LLM review of the band) and grade graphs.llm")
    ap.add_argument("--reasoning-effort", default="low")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--save-stage2", help="write keys to out/keys/<dataset>/<variant>/ and joins to out/joins/<dataset>/<this>/")
    ap.add_argument("--export-graph", help="with --llm: write graphs.llm for JoinGR to out/joingr/<dataset>/<this>_<variant>_<mode><rate>/")
    args = ap.parse_args()
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    if args.llm:
        import describe_columns as dc
        args.llm_cfg = {**dc.DEFAULTS, "reasoning_effort": args.reasoning_effort, "workers": args.workers}
        args.llm_client = dc.Voyager(args.llm_cfg, out.with_suffix(".calls.jsonl"))

    for dataset in args.datasets:
        base = labels.documented(dataset)
        schemas, mapping, gold_of = load_gold(dataset)
        sql_questions = gold_questions(base) if args.gold_sql else []
        for d in json.loads((ROOT / f"out/filtered/{dataset}/databases.json").read_text()):
            db = d["db_id"]
            if args.databases and db not in args.databases:
                continue
            clean = json.loads((ROOT / f"out/profiles/{dataset}/{db}.json").read_text())
            gold = set(query_joins(sql_questions, db.lower())) if args.gold_sql else set(gold_of(db))
            if base == "fiben":   # as grade_joins_all: only FKs whose two tables have rows
                rows = {t.lower(): v["rows"] for t, v in clean["tables"].items()}
                gold = {f for f in gold if all(rows.get(t, 0) for t, _ in f)}
            if not gold and not args.save_stage2:   # Stage 3 and JoinGR need every database, gold or not
                continue
            names = shown_names(clean, mapping, db)
            oriented = [orient([names[x] for x in pair], clean) for pair in gold if all(x in names for x in pair)]
            oriented = [o for o in oriented if o]
            ctx = {"gold_source": "gold_sql" if args.gold_sql else "declared", "dataset": dataset, "db": db, "tables": d["tables"], "gold": gold, "mapping": mapping,
                   "use_names": not dataset.endswith("_obfuscated"),
                   "pk_cols": sorted({t for _, t in oriented}), "fk_cols": sorted({s for s, _ in oriented}), "pairs": oriented}
            start = time.time()
            with out.open("a") as f:
                for mode, rate in [x for x in POINTS if not args.modes or f"{x[0]}:{x[1]}" in args.modes]:
                    for row in run_point(lambda: copy_db(d["duckdb_file"], d["duckdb_schema"], d["tables"]),
                                         mode, rate, args, ctx):
                        f.write(json.dumps(row) + "\n")
            print(f"{dataset} {db}: {len(gold)} gold FKs, {time.time() - start:.0f}s", flush=True)


def summary(path=OUT):
    """{(dataset, mode, rate, variant): stats P/R/F1, gold status counts, median margin} summed over databases."""
    agg = {}
    for line in Path(path).read_text().splitlines():
        r = json.loads(line)
        a = agg.setdefault((r["dataset"], r["mode"], r["rate"], r["variant"]),
                           {"tp": 0, "predicted": 0, "gold": 0, "status": Counter(), "margins": []})
        a["tp"] += r["stats"]["tp"]
        a["predicted"] += r["stats"]["predicted"]
        a["gold"] += r["gold"]
        a["status"].update(r["gold_status"])
        a["margins"] += r["margins"]
    return {k: {**prf(a["tp"], a["predicted"], a["gold"]), "status": dict(a["status"]),
                "median_margin": statistics.median(a["margins"]) if a["margins"] else None}
            for k, a in agg.items()}


if __name__ == "__main__":
    main()
