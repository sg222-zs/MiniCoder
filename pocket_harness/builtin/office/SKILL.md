---
name: office
description: Creates or changes Word, Excel, PowerPoint and PDF files, with Python.
---
Write a Python script that makes the file, run it, and check the result. Reading such files needs no script:
read_document reads them.

1. Check which library is there: `python3 -c "import docx, openpyxl, pptx, pypdf"` (one at a time if it fails).
   - Word: python-docx (`import docx`); Excel: openpyxl; PowerPoint: python-pptx (`import pptx`);
     PDF: pypdf to merge, split, rotate or fill forms, reportlab to draw a new one.
   - One that is missing: say which, and install it with `python3 -m pip install --user <package>` (that needs the
     network and asks first). In a virtual environment of the project, use its pip.
2. Put the script in a file (`make_report.py`), not in a long `python -c`. Write the output next to the user's files,
   or where they said, with a name that says what it is. Never overwrite the user's file: write a new one, unless
   they asked for it to be changed, and then keep a copy first.
3. To change an existing file, open it with the library and change only what was asked; keep its styles, headers
   and formulas. Templates of the user are filled in, not rebuilt.
4. Make it look intended:
   - Word: real headings (`add_heading`), lists and tables, not lines of spaces; one font
   - Excel: a header row, sensible column widths, numbers as numbers and dates as dates, formulas where the user
     will change values (`=SUM(B2:B20)`), a frozen first row for long tables
   - PowerPoint: one idea per slide, few words, the layouts of the file instead of free text boxes
5. Check the result: open it again with the library and look at what is in it (paragraph count, sheet names, a few
   cells, slide titles). For a PDF, read it back with read_document. Say what was made and where.
