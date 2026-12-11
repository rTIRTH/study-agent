# Study-guide agent

Watches a folder for university PDFs and writes **one detailed Q&A Word file (.docx) per PDF**.
Uses the Gemini free tier. Your PDFs and Word files stay on your computer and never go in this code folder.

## One-time setup (Windows)

1. **Install** (all free): Python 3.10+ (tick "Add Python to PATH"), Pandoc (pandoc.org), Node.js LTS (nodejs.org).
2. Open this folder in VS Code, then open its terminal (Terminal > New Terminal).
3. Install the Python packages and the diagram tool:
   ```
   python -m venv .venv
   .venv\Scripts\activate
   pip install -r requirements.txt
   npm install -g @mermaid-js/mermaid-cli
   ```
   If PowerShell refuses to run `activate`, run `Set-ExecutionPolicy -Scope Process RemoteSigned` first, or use Command Prompt.
4. Get a free key: aistudio.google.com > "Get API key".
5. Copy `.env.example` to `.env` and fill in `GEMINI_API_KEY` and `STUDY_FOLDER`
   (a folder outside this code folder that holds `raw` and `explained`; they are created for you).
6. Check everything: `python agent.py --check`

## Daily use

```
.venv\Scripts\activate
python agent.py
```
Drop PDFs into `<STUDY_FOLDER>\raw`. Each finished guide appears in `<STUDY_FOLDER>\explained` with the same name.
Keep VS Code open while it runs; Ctrl+C stops it, and running it again continues where it stopped.

First test: put ONE small chapter in `raw` and run `python agent.py --once`.
Name files like `Statistics_Unit3.pdf` or `Data Analytics - Unit 4 - Regression.pdf`; the subject and unit are read from the name.

## How it works

PDF -> split into chunks of CHUNK_PAGES pages -> Gemini writes Markdown for each chunk (saved immediately in
`<STUDY_FOLDER>\_work\<name>\`) -> one extra short call writes Key Takeaways / Formula Sheet / revision tables ->
the script numbers questions and figures, draws diagrams, pulls original slide figures, collects references ->
Pandoc builds the .docx (LaTeX becomes real Word equations).

- **Limits:** when Gemini says "too many requests" the agent waits and retries (a daily limit is re-checked every 30 minutes). Nothing is lost.
- **Cut-off answers:** if an answer is too long for one reply, that chunk is split in half automatically.
- **Redo a PDF:** delete its .docx and its folder inside `_work`.
- **Debug:** open `_work\<name>\guide.md` (the text before conversion) and `agent.log` in your study folder.
- **Your Word styles:** make `reference.docx` next to this code (`pandoc -o reference.docx --print-default-data-file reference.docx`), edit its fonts and heading styles in Word, and it is used automatically.
- **Change the style of the guide:** edit `prompt.txt` / `prompt_summary.txt`. Do not rename the markers like `[[FIGURE ...]]`.

## Common problems

| Problem | Fix |
|---|---|
| "Model not found" | Run `python agent.py --models`, pick a flash model from the list and set `GEMINI_MODEL` in `.env`; then test with `python agent.py --ping` |
| "no free quota" / limit of 0 | That model is not in the free tier for your account; pick another from `--models` |
| Flowcharts show as text | Mermaid CLI missing or failing: run `mmdc --version`. Fallback idea: switch to Graphviz |
| Formulas look odd | Check `guide.md` for the LaTeX; tell Claude what you see |
| Slide pictures are whole slides | The slide has no separate picture (it is a vector drawing), so the whole slide is used |

## GitHub safety

`.gitignore` blocks `*.pdf`, `*.docx`, `raw/`, `explained/`, `_work/` and `.env`. Create it before your first commit and run `git status` before each push.
