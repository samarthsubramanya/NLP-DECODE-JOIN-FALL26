# Run from the repo root: python docs/branch_snapshots/e_eligible_upd/beaver_missing_joins.py (env as in snapshot.md)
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

def contain(s, t):
    (st, sc), (tt, tc) = s, t
    r = con.execute(f"SELECT count(DISTINCT a.{q(sc)}), count(DISTINCT a.{q(sc)}) FILTER (WHERE b.v IS NOT NULL) "
                    f"FROM s.{q(st)} a LEFT JOIN (SELECT DISTINCT CAST({q(tc)} AS VARCHAR) v FROM s.{q(tt)}) b "
                    f"ON CAST(a.{q(sc)} AS VARCHAR) = b.v WHERE a.{q(sc)} IS NOT NULL").fetchone()
    return r[1] / r[0] if r[0] else None

reasons, rows = Counter(), []
for pair in gold:
    if pair in proposed:
        continue
    o = sw.orient([names[x] for x in pair], prof) if all(x in names for x in pair) else None
    if not o:
        reasons["column not in profile"] += 1; rows.append(("column not in profile", sorted(pair), "")); continue
    s, t = o
    col = lambda x: prof["tables"][x[0]]["columns"][x[1]]
    if column_u(col(s)) > column_u(col(t)):
        s, t = t, s          # the more unique end is the target
    tp = prof["tables"][t[0]]["columns"][t[1]]
    u, e, c = column_u(tp), missing_share_of(tp), contain(s, t)
    if not key_family(tp):
        why = f"target role {tp['role']}/{tp['family']}"
    elif e > 0.5:
        why = "target e > .5"
    elif u < 1:
        why = "target u < 1" + (" (>= .9)" if u >= 0.9 else " (< .9)")
    elif c is not None and c < 0.5:
        why = "containment < .5"
    else:
        why = "target ok, containment ok"
    reasons[why.split(" (")[0] if why.startswith("target role") else why] += 1
    rows.append((why, f"{s[0]}.{s[1]} -> {t[0]}.{t[1]}", f"u={u:.3f} e={e:.2f} contain={c if c is None else round(c, 3)}"))

print(f"gold {len(gold)}, never proposed {sum(reasons.values())}")
for k, v in reasons.most_common():
    print(f"  {v:3}  {k}")
print()
for r in sorted(rows, key=str):
    print("  ", *r)
