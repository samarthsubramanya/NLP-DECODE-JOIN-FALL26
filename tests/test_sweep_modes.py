import sys
from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "src"), str(ROOT / "evals")]
import sparsity_sweep as sw  # noqa: E402


def db():
    con = duckdb.connect()
    con.execute("CREATE SCHEMA s")
    con.execute("CREATE TABLE s.p AS SELECT range AS id, 'n' || range AS name FROM range(100)")
    con.execute("CREATE TABLE s.c AS SELECT range AS cid, range % 100 AS pid FROM range(1000)")
    return con


def test_consistent_keeps_joins_valid():
    con = db()
    sw.perturb(con, "consistent", 0.1, [], ["p", "c"], 0, [(("c", "pid"), ("p", "id"))])
    assert con.execute("SELECT count(*) FROM s.p").fetchone()[0] == 10
    assert con.execute("SELECT count(*) FROM s.c WHERE pid NOT IN (SELECT id FROM s.p)").fetchone()[0] == 0
    assert con.execute("SELECT count(*) FROM s.c").fetchone()[0] == 100


def test_rand_null_and_placeholders():
    con = db()
    sw.perturb(con, "rand_null", 0.3, [], ["p", "c"], 0)
    assert con.execute("SELECT count(*) - count(name), count(*) - count(id) FROM s.p").fetchone() == (30, 30)
    con = db()
    sw.perturb(con, "pk_ph", 0.1, [("p", "name"), ("p", "id")], ["p"], 0)
    assert con.execute("SELECT count(*) FILTER (name = 'N/A'), count(*) FILTER (id = 0) FROM s.p").fetchone() == (10, 10)


def test_dup_e_counts_duplicate_rows():
    col = {"rows": 10, "nulls": 1, "distinct": 7, "distinct_real": 7, "missing_share": 0.1, "placeholder_rate": 0.0,
           "family": "int", "role": "id"}
    prof = {"tables": {"t": {"rows": 10, "columns": {"a": col}}}, "containment": []}
    assert sw.variant_profile(prof, dup_e=True)["tables"]["t"]["columns"]["a"]["missing_share"] == 0.3
    assert sw.variant_profile(prof)["tables"]["t"]["columns"]["a"]["missing_share"] == 0.1


def test_zero_missing_makes_a_key_with_zeros_eligible():
    from profile_columns import DEFAULTS, profile_database
    con = db()
    con.execute("UPDATE s.p SET id = 0 WHERE id < 10")       # ids 10..99 plus ten rows of 0
    col = lambda cfg: profile_database(con, "s", ["p", "c"], cfg, log=lambda *_: None)["tables"]["p"]["columns"]["id"]
    assert col({**DEFAULTS, "zero_missing": False})["e_eligible"] is False
    z = col(DEFAULTS)
    assert z["e_eligible"] is True and abs(z["missing_share"] - 0.1) < 1e-9


def test_mix_drops_rows_then_nulls_cells():
    con = db()
    sw.perturb(con, "hard", 0, [], ["p", "c"], 0)
    assert con.execute("SELECT count(*), count(*) - count(name) FROM s.p").fetchone() == (50, 15)


def test_pk_dup_appends_copies_of_target_rows():
    con = db()
    sw.perturb(con, "pk_dup", 0.1, [("p", "id")], ["p", "c"], 0)
    assert con.execute("SELECT count(*), count(DISTINCT id) FROM s.p").fetchone() == (110, 100)
    assert con.execute("SELECT count(*) FROM s.c").fetchone()[0] == 1000


def test_copied_rows_keep_a_key():
    from profile_columns import DEFAULTS, profile_database
    con = db()
    sw.perturb(con, "pk_dup", 0.1, [("p", "id")], ["p", "c"], 0)
    col = lambda cfg: profile_database(con, "s", ["p", "c"], cfg, log=lambda *_: None)["tables"]["p"]["columns"]["id"]
    assert col({**DEFAULTS, "dedup_rows": False})["e_eligible"] is False
    z = col(DEFAULTS)
    present = z["rows"] - z["nulls"] - round(z["placeholder_rate"] * z["rows"])
    assert z["copy_rows"] == present - z["distinct_real"] > 0 and z["e_eligible"] is True
    con.execute("UPDATE s.p SET name = 'x' WHERE rowid = (SELECT max(rowid) FROM s.p)")     # a duplicate id that is not a whole-row copy
    assert col(DEFAULTS)["e_eligible"] is False


def test_children_survival_rescales_containment():
    import foreign_keys as fk
    prof = {"tables": {"p": {"columns": {"k": {"family": "text"}}}},
            "containment": [{"source": ["a", "x"], "target": ["p", "k"], "containment": 0.5},
                            {"source": ["b", "y"], "target": ["p", "k"], "containment": 0.6},
                            {"source": ["c", "z"], "target": ["p", "k"], "containment": 0.7}]}
    cfg = {**fk.DEFAULTS, "containment_adaptive": 0.5, "adaptive_by": "children"}
    surv = fk.survival(prof, cfg)
    assert surv == {("p", "k"): 0.6}
    assert abs(fk.adapt_containment(prof["containment"][0], prof, cfg, surv)["containment"] - 0.5 / 0.6) < 1e-9
    assert fk.adapt_containment(prof["containment"][0], prof, {**cfg, "adaptive_by": "density"}, surv)["containment"] == 0.5


def test_pk_conf_repeats_keys_on_differing_rows():
    con = db()
    sw.perturb(con, "pk_conf", 0.05, [("p", "id")], ["p", "c"], 0)
    assert con.execute("SELECT count(*), count(DISTINCT id), count(DISTINCT (id, name)) FROM s.p").fetchone() == (100, 95, 100)


def test_key_u_min_variant_admits_conflicted_keys():
    from profile_columns import DEFAULTS, profile_database
    con = db()
    sw.perturb(con, "pk_conf", 0.03, [("p", "id")], ["p", "c"], 0)
    prof = profile_database(con, "s", ["p", "c"], {**DEFAULTS, "key_u_min": sw.SUPER_KEY_U}, log=lambda *_: None)
    keylike = lambda v: sw.variant_profile(prof, **v)["tables"]["p"]["columns"]["id"]["e_eligible"]
    assert keylike({}) is False and keylike({"key_u_min": 0.95}) is True and keylike({"key_u_min": 0.98}) is False


def test_best90_variant_admits_the_conflicted_key_of_a_keyless_table():
    from profile_columns import DEFAULTS, profile_database
    best = dict(next(v for v in sw.VARIANTS if v[0] == "best90")[1])
    best.pop("cap")
    for name_unique in (True, False):
        con = db()
        sw.perturb(con, "pk_conf", 0.05, [("p", "id")], ["p", "c"], 0)
        if not name_unique:
            con.execute("UPDATE s.p SET name = 'n' || (rowid % 50)")
        prof = profile_database(con, "s", ["p", "c"], {**DEFAULTS, "key_u_min": sw.SUPER_KEY_U}, log=lambda *_: None)
        p = sw.variant_profile(prof, **best)["tables"]["p"]["columns"]
        # an exactly unique column (name) leaves the table as e50 has it; without one, id (u = .95) is the best
        assert p["id"]["e_eligible"] is (not name_unique) and p["name"]["e_eligible"] is name_unique
