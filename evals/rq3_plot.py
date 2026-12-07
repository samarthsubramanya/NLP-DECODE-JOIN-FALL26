"""RQ3 degradation curves as a self-contained HTML page (inline SVG, no plotting library).

usage: rq3_plot.py out.html files.jsonl...   (run from nulle/, sweep rows from --gold-sql runs)
Pooled stats-graph F1 per panel (other4 / BEAVER x stripped / obfuscated) against the share of data damaged,
one line per damage type; solid = repair on (ov05_nuoff), dashed = repair off (e50).
"""
import html
import json
import sys
from collections import defaultdict

sys.path[:0] = ["evals"]
from grade_beaver import prf

out, files = sys.argv[1], sys.argv[2:]
TITLE = "Joins are lost when parent keys go missing, whether rows are cut or key cells nulled"
agg = defaultdict(lambda: [0, 0, 0])
for f in files:
    for line in open(f):
        r = json.loads(line)
        g = ("BEAVER" if r["dataset"].startswith("beaver") else "Spider+BIRD+FIBEN+KaggleDBQA") + ", " + r["dataset"].split("_")[-1]
        a = agg[(r["mode"], r["rate"], g, r["variant"])]
        a[0] += r["stats"]["tp"]; a[1] += r["stats"]["predicted"]; a[2] += r["gold"]
f1 = {k: prf(*v) for k, v in agg.items()}

# x = share of data damaged; row modes keep `rate` of the rows
SERIES = [("Cells nulled", "rand_null", lambda r: r, "#2a78d6"),
          ("Rows, parents kept", "consistent", lambda r: round(1 - r, 2), "#eb6834"),
          ("Rows per table", "row_sample", lambda r: round(1 - r, 2), "#1baf7a")]
VARIANTS = [("ov05_nuoff", "repair on", ""), ("e50", "repair off", "5 4")]
PANELS = sorted({k[2] for k in agg}, key=lambda g: (g.startswith("BEAVER"), g.endswith("obfuscated")))
W, H, L, R, T, B = 360, 230, 44, 118, 26, 34
X = lambda x: L + x / 0.7 * (W - L - R)
Y = lambda y: T + (1 - y / 0.8) * (H - T - B)


def panel(g):
    s = [f'<svg viewBox="0 0 {W} {H}" width="{W}" height="{H}" role="img" aria-label="{html.escape(g)}">',
         f'<text x="{L}" y="14" class="t">{html.escape(g)}</text>']
    for y in (0, 0.2, 0.4, 0.6, 0.8):
        s.append(f'<line x1="{L}" x2="{W - R}" y1="{Y(y):.1f}" y2="{Y(y):.1f}" class="grid"/>'
                 f'<text x="{L - 6}" y="{Y(y) + 4:.1f}" class="ax" text-anchor="end">{y:.1f}</text>')
    for x in (0, 0.1, 0.3, 0.5, 0.7):
        s.append(f'<text x="{X(x):.1f}" y="{H - B + 16}" class="ax" text-anchor="middle">{x:.0%}</text>')
    labels = []
    for name, mode, tox, col in SERIES:
        for v, vname, dash in VARIANTS:
            pts = sorted((tox(rate), f1[(m, rate, g, v)]["f1"]) for (m, rate, gg, vv) in f1
                         if m == mode and gg == g and vv == v)
            clean = f1.get(("clean", 0, g, v))
            if clean:
                pts = [(0.0, clean["f1"])] + pts
            if not pts:
                continue
            path = " ".join(f"{'M' if i == 0 else 'L'}{X(x):.1f},{Y(y):.1f}" for i, (x, y) in enumerate(pts))
            s.append(f'<path d="{path}" fill="none" stroke="{col}" stroke-width="2" stroke-dasharray="{dash}"/>')
            for x, y in pts:
                tip = f"{name}, {vname}: {x:.0%} damaged, F1 {y:.3f}"
                fill = col if not dash else "var(--surface)"
                s.append(f'<circle cx="{X(x):.1f}" cy="{Y(y):.1f}" r="4" fill="{fill}" stroke="{col}" stroke-width="2">'
                         f'<title>{html.escape(tip)}</title></circle>')
            if not dash:
                labels.append([Y(pts[-1][1]), name, X(pts[-1][0])])
    labels.sort()
    for i in range(1, len(labels)):           # keep direct labels from colliding
        labels[i][0] = max(labels[i][0], labels[i - 1][0] + 12)
    for y, name, x in labels:
        s.append(f'<text x="{x + 8:.1f}" y="{y + 4:.1f}" class="lab">{html.escape(name)}</text>')
    s.append("</svg>")
    return "".join(s)


rows = []
MODES = [("clean", 0, "clean"), ("rand_null", 0.1, "10% cells nulled"), ("rand_null", 0.3, "30% cells nulled"),
         ("rand_null", 0.5, "50% cells nulled"), ("pk_null", 0.1, "10% key values nulled"),
         ("fk_null", 0.5, "50% FK values nulled"), ("fk_null", 0.9, "90% FK values nulled"),
         ("consistent", 0.7, "30% rows removed, parents kept"), ("consistent", 0.5, "50% rows removed, parents kept"),
         ("consistent", 0.3, "70% rows removed, parents kept"), ("row_sample", 0.7, "30% rows removed per table"),
         ("row_sample", 0.5, "50% rows removed per table"), ("row_sample", 0.3, "70% rows removed per table"),
         ("medium", 0, "medium: 30% rows + 10% cells"), ("hard", 0, "hard: 50% rows + 30% cells"),
         ("medium_c", 0, "medium, parents kept"), ("hard_c", 0, "hard, parents kept")]
head = "".join(f"<th>{html.escape(g)}<br>off / on</th>" for g in PANELS)
for m, rate, name in MODES:
    cells = []
    for g in PANELS:
        a, b = f1.get((m, rate, g, "e50")), f1.get((m, rate, g, "ov05_nuoff"))
        cells.append(f"<td>{a['f1']:.3f} / {b['f1']:.3f}</td>" if a and b else "<td>–</td>")
    rows.append(f"<tr><th scope=row>{html.escape(name)}</th>{''.join(cells)}</tr>")

page = f"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>RQ3: join recovery under sparsity</title><style>
:root{{--surface:#fcfcfb;--ink:#0b0b0b;--ink2:#52514e;--grid:#e6e5e0}}
body{{background:var(--surface);color:var(--ink);font:14px/1.4 system-ui,sans-serif;max-width:760px;margin:24px auto;padding:0 16px}}
h1{{font-size:20px;margin:0 0 4px}} p{{color:var(--ink2);margin:4px 0 14px}}
.grid{{stroke:var(--grid);stroke-width:1}} .ax{{fill:var(--ink2);font-size:11px}} .t{{fill:var(--ink);font-size:12px;font-weight:600}}
.lab{{fill:var(--ink);font-size:11px}} .panels{{display:grid;grid-template-columns:repeat(2,{W}px);gap:8px 24px}}
.key{{display:flex;gap:18px;color:var(--ink2);font-size:12px;margin:8px 0}} .key svg{{vertical-align:middle}}
table{{border-collapse:collapse;margin-top:18px;font-size:12.5px}} th,td{{padding:4px 10px;border-bottom:1px solid var(--grid);text-align:right}}
th[scope=row]{{text-align:left;font-weight:400}} thead th{{font-weight:600;color:var(--ink2)}}
</style></head><body>
<h1>{html.escape(TITLE)}</h1>
<p>Stats-graph F1 against the equi-joins in the gold SQL, pooled over databases. x = share of cells nulled or rows removed; 0% = clean. Statistics only (Stages 1–2b, e rule, zero_missing); hover a point for its value.</p>
<div class="key">
{"".join(f'<span><svg width="14" height="14"><circle cx="7" cy="7" r="5" fill="{c}"/></svg> {html.escape(n)}</span>' for n, _, _, c in SERIES)}
<span><svg width="30" height="10"><line x1="0" x2="30" y1="5" y2="5" stroke="#52514e" stroke-width="2"/></svg> repair on</span>
<span><svg width="30" height="10"><line x1="0" x2="30" y1="5" y2="5" stroke="#52514e" stroke-width="2" stroke-dasharray="5 4"/></svg> repair off</span>
</div>
<div class="panels">{''.join(panel(g) for g in PANELS)}</div>
<table><thead><tr><th></th>{head}</tr></thead><tbody>{''.join(rows)}</tbody></table>
<p>Cells: F1 with repair off / on (repair = up to 2 partial-overlap partner tables for each table left without a join).</p>
</body></html>"""
open(out, "w").write(page)
print(out)
