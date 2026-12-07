# Run from the repo root: traces 3 BEAVER joins through Stage 1, 2a and 2b (env as in snapshot.md)
"""Why each BEAVER dw gold join (gold SQL) is never proposed under e50: classify the oriented target and the
source-in-target containment, computed from the data."""
import json, sys
from collections import Counter
from pathlib import Path

ROOT = Path.cwd()
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "evals")]
import sparsity_sweep as sw
import labels
from profile_columns import DEFAULTS as P, key_family, missing_share_of, column_u, q

dataset, db = "beaver", "dw"
base = labels.documented(dataset)
schemas, mapping, _ = sw.load_gold(dataset)
d = next(x for x in json.loads((ROOT / f"out/filtered/{dataset}/databases.json").read_text()) if x["db_id"] == db)
clean = json.loads((ROOT / f"out/profiles/{dataset}/{db}.json").read_text())
gold = set(sw.query_joins(sw.gold_questions(base), db.lower()))
names = sw.shown_names(clean, mapping, db)
con = sw.copy_db(d["duckdb_file"], d["duckdb_schema"], d["tables"])
sup = {**P, "missing_cap": None, "containment_store_min": sw.SUPER_STORE, "near_unique_min": sw.SUPER_NEAR_UNIQUE,
       "key_u_min": sw.SUPER_KEY_U}
prof = sw.profile_database(con, "s", d["tables"], sup, db, log=lambda *_: None)
p = sw.variant_profile(prof, cap=0.5)
keys = sw.pk.score_database(p, {**sw.pk.DEFAULTS, "use_names": True, "missing_cap": 0.5})
joins = sw.fk.score_database(p, keys, {**sw.fk.DEFAULTS, "keys_run": "e50"}, [])
proposed = {labels.norm_edge(mapping, db, r) for r in joins["candidates"]}


CASES = [(("SPACE_DETAIL", "BUILDING_KEY"), ("BUILDINGS", "BUILDING_KEY")),
         (("SUBJECT_OFFERED", "MEET_PLACE"), ("FAC_BUILDING", "FAC_BUILDING_KEY")),
         (("SUBJECT_OFFERED", "RESPONSIBLE_FACULTY_MIT_ID"), ("EMPLOYEE_DIRECTORY", "MIT_ID"))]
F = ("rows", "nulls", "distinct", "distinct_real", "family", "declared_type", "role", "pattern", "missing_share",
     "copy_rows", "e_eligible", "zero_missing", "placeholder_rate", "top_values")
for s_, t_ in CASES:
    print("=" * 100, "\n", s_, "->", t_)
    for x in (s_, t_):
        c = p["tables"][x[0]]["columns"][x[1]]
        print("  ", x, {k: (c.get(k)[:3] if k == "top_values" else c.get(k)) for k in F})
    for name, pr in (("superset", prof), ("e50", p)):
        hits = [r for r in pr["containment"] if {tuple(r["source"]), tuple(r["target"])} == {s_, t_}]
        print(f"   containment pairs ({name}):", [(r["source"], r["target"], round(r["containment"], 3)) for r in hits] or "none")
    print("   Stage 2a keys of target table:", keys["tables"][t_[0]].get("primary_key"), keys["tables"][t_[0]].get("candidate_keys"))
    cands = [r for r in joins["candidates"] if {tuple(r["source"]), tuple(r["target"])} == {s_, t_}]
    print("   Stage 2b candidates:", [{k: r.get(k) for k in ("source", "target", "decision", "score", "reason", "parts")} for r in cands] or "none")
    (st, sc), (tt, tc) = s_, t_
    print("   data:", con.execute(f"SELECT count(*), count({q(sc)}), count(DISTINCT {q(sc)}), "
          f"count(DISTINCT {q(sc)}) FILTER (WHERE CAST({q(sc)} AS VARCHAR) IN (SELECT CAST({q(tc)} AS VARCHAR) FROM s.{q(tt)})) "
          f"FROM s.{q(st)}").fetchone(), "(rows, non-null, distinct, distinct found in target)")
