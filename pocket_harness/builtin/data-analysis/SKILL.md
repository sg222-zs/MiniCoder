---
name: data-analysis
description: Analyses data in CSV, Excel or JSON files with Python, and answers with numbers and charts.
---
1. Look at the data before anything else: rows and columns, a few lines, types, missing values, units.
   `python3 -c "import pandas"` first; without pandas, the csv module and plain Python do for small files.
   Install it only if needed, with `python3 -m pip install --user pandas matplotlib` (that asks first).
2. Say what the columns seem to mean and what you will compute, in a few lines. Ask if a column or the question
   can be read in two ways that give different answers.
3. Work in a script file (`analysis.py`) that reads the original file and never changes it. Cleaning (dropping
   rows, fixing types) is done in the script, and said in the answer with how many rows it touched.
4. Check the numbers: totals that should add up, counts that match the rows, no column summed that is an ID or a
   code. A result that looks surprising is checked once more before it is reported.
5. Charts: bars, lines or a pie of up to about 30 values go straight into the answer, in a ```mermaid block that the
   window draws: `xychart-beta` with `title "..."`, `x-axis [Jan, Feb]`, `y-axis "unit"` and `bar "name" [1, 2]` or
   `line "name" [1, 2]`, one per series, or `pie`. No file is needed for that. If the user wants a file, or for
   anything else: matplotlib, saved with `savefig` as PNG next to the data (`charts/sales_by_month.png`), never
   `show()`, and shown in the answer with `![title](path)`. One message per chart, a title that says it, labelled
   axes with units, no 3D, no pie with many slices.
6. Answer with the result first: the numbers that answer the question, in a small table. Then how they were
   computed, what was left out, and the files that were written, if any. Do not describe every step of the script.
