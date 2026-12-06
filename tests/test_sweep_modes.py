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


def test_paper_weights_sum_to_100_with_and_without_names():
    import foreign_keys as fk
    for names in (True, False):
        w = fk.weights({**fk.DEFAULTS, "paper_weights": True}, names, False)
        assert sum(w.values()) == 100 and w["distribution"] == 0 and (w["name"] == 20) == names
