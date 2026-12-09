# 5-minute demo: transcript and screen guide

Record on an **ASU Zoom account**. Samarth shares the screen the whole time and runs the commands, because the saved LLM replies are on that laptop. Everyone else only talks.

| Time      | Speaker  | Part                             | Screen                          |
| --------- | -------- | -------------------------------- | ------------------------------- |
| 0:00–0:55 | Abbhijit | Problem and data                 | README, top                     |
| 0:55–1:55 | Ushnesha | Code map, input, Stages 1 and 2a | GitHub `src/`, then terminal    |
| 1:55–2:50 | Suhas    | Stage 2b, joins                  | Terminal, then the joins file   |
| 2:50–3:55 | Samarth  | Stages 3 and 4, output           | Terminal, then two output files |
| 3:55–5:00 | Hetvi    | Results, limits, in progress     | README, results and status      |

## Before recording

1. Open the README and the `src/` folder on GitHub in two browser tabs.
2. Open a terminal in the repository with the environment active, in a large font (18 pt or more). Paste this once:

   ```bash
   EX=(--dataset kaggledbqa_obfuscated --databases StudentMathScore)
   ```

3. Run commands 1 to 5 below once as a rehearsal. Each should take a few seconds. If command 4 takes minutes, the LLM replies are not cached on that computer.
4. In your editor, open these three files from `out/`:
   - **File A:** `joins/kaggledbqa_obfuscated/example/StudentMathScore.json`
   - **File B:** `descriptions/kaggledbqa_obfuscated/example/joins/StudentMathScore.json`, scrolled to line 106
   - **File C:** `joingr/kaggledbqa_obfuscated/example/StudentMathScore.refined.json`
5. Clear the terminal. Close `.env` and anything that shows a key. Turn off notifications.

## Commands

**1. Show the input**

```bash
python -c "
from src.duckdb_driver import preview
for t in ('FINREV_FED_17', 'FINREV_FED_KEY_17', 'NDECoreExcel_Math_Grade8'):
    preview('kaggledbqa/obfuscated/decode_join_kaggledbqa_obfuscated.duckdb', 'kaggledbqa_b3bd767bb63f0ba3f44d', t, limit=3)"
```

**2. Stages 1 and 2a**

```bash
python src/profile_columns.py "${EX[@]}" --force && python src/profile_columns.py "${EX[@]}" --overlaps && python src/primary_keys.py "${EX[@]}" --no-names --run example
```

**3. Stage 2b**

```bash
python src/foreign_keys.py "${EX[@]}" --keys-run example --run example
```

**4. Stage 3**

```bash
python src/describe_columns.py "${EX[@]}" --joins-run example --run example --reasoning-effort low
```

**5. Stage 4**

```bash
python src/export_joingr.py "${EX[@]}" --stage3-run example --run example --reasoning-effort low
```

After the rehearsal, the Up arrow brings these back, so nobody types on camera.

---

## 1. Abbhijit: the problem (0:00–0:55)

**Show:** the top of the README. Scroll to the stage table at "We built".

> Hi, we're the DECODE-JOIN team. Suppose you ask a database a question, like "which states get the most federal school funding?" The system first has to find the right tables and know how they join.
>
> JoinGR does that by walking a graph of joins. But it needs declared keys, readable names and descriptions, and real databases often have none of those.
>
> We built a step that goes in front of JoinGR. It reads the raw tables and recovers the keys, the joins and the column meanings. We train nothing, and we don't change JoinGR.
>
> We test on five benchmarks: Spider, BIRD, KaggleDBQA, BEAVER and FIBEN. In the stripped setting, we remove keys and descriptions. In the obfuscated setting, we also replace the column names.

## 2. Ushnesha: code map, input, keys (0:55–1:55)

**Show:** the `src/` folder on GitHub for about 15 seconds, pointing at the files in stage order. Then the terminal.

> Each stage is one file in the source folder. Profile columns, primary keys, foreign keys, describe columns, and export. Each one writes JSON that the next one reads.
>
> Let's run it on a real example. **[RUN 1]**
>
> This is our input: three tables about school funding and math scores. The columns are just called col 1, col 2, col 3. There are no keys and no descriptions.
>
> **[RUN 2]** Stage 1 profiles all fifteen columns. It counts missing and distinct values, and checks which columns' values appear inside other columns.
>
> Stage 2a then scores each column as a possible primary key. It finds one for two of the three tables. For the third, nothing scores high enough, so it doesn't guess.

## 3. Suhas: finding the joins (1:55–2:50)

**Show:** the terminal summary line. Then File A at the top, scrolling past the four `"decision"` lines (8, 57, 106 and 155).

> **[RUN 3]** Stage 2b finds the joins, still without an LLM. If almost all the values of one column appear in another table's key, that's a candidate. We score it on that overlap and on how similar the two value distributions are, among other signals.
>
> Here we get four candidates. Two are accepted, with scores of 100 and 92. One is blocked by a rule, because it's the same join in reverse.
>
> The last one, with a score of 88, is marked "band". That means statistics alone can't be trusted, so it goes to the LLM.
>
> This is our hybrid rule. We accept only the clear cases, and the uncertain ones get a second look.

## 4. Samarth: LLM review, descriptions, output (2:50–3:55)

**Show:** the terminal for both commands. Then File B at line 106 (`llm_reject`) and the reason at line 126. Then File C from the top, and `col_003` at line 87.

> **[RUN 4]** Stage 3 uses GLM 5.3. For this recording we replay its saved replies, so it looks instant. A live run takes a few minutes.
>
> The LLM can accept, reject or abstain, but it can't invent a join. Here it rejects one. That column is 17 in every row, because it's the year 2017. It only matched a state whose ID happens to be 17.
>
> **[RUN 5]** Stage 4 refines weak descriptions and exports the graph in JoinGR's format.
>
> And this is the output. The columns now have names and descriptions. One is left blank, because the model wasn't sure.
>
> It isn't perfect. This first column is called a FIPS state code, but it's really a Census code. Still, the two joins we kept are exactly the ones the benchmark's SQL uses.

## 5. Hetvi: results and what's left (3:55–5:00)

**Show:** the README's retrieval table. Point at the FIBEN row, then BIRD, then BEAVER. Scroll to the join table, then to "Status".

> So does this help JoinGR? We measure how often every table a question needs is in the top fifteen results.
>
> The biggest gain is on FIBEN. Without documentation, JoinGR alone gets about 5 percent. With our graph, it gets 76 percent. On BIRD with hidden column names, we go from 89 to almost 99 percent.
>
> BEAVER is the hard one. We improve from 31 to 39 percent on the stripped version, but most joins we predict there aren't used by the benchmark's SQL. Spider and KaggleDBQA were already near perfect, so there was little to gain.
>
> All four stages are complete on all five benchmarks. Still in progress are comparing our descriptions with another tool, DBAutoDoc, and carrying our missing-data tests through to retrieval.
>
> The README has the data, the setup and the commands to reproduce this. Thank you for watching.

---

## If you run long

Cut these first, in this order:
1. Hetvi: the sentence about Spider and KaggleDBQA.
2. Ushnesha: "It counts missing and distinct values, and..."
3. Suhas: the last paragraph.

## After recording

- Play it back. Check that everyone is audible and the terminal text is readable.
- Open the GitHub link and the Zoom link with its passcode in a private browser window.
- Upload one `.txt` file to **M3: Project Demo Submission** with the GitHub link, the Zoom link and the Zoom passcode. Both Canvas assignments are due **December 9, 2026, 11:59 PM Arizona time**.
