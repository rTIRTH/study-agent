#!/usr/bin/env python3
"""Study-guide agent: watches raw/ for PDFs and writes one detailed .docx per PDF into explained/.

Run:   python agent.py          (keeps watching; Ctrl+C to stop)
       python agent.py --once   (process everything waiting, then exit)
       python agent.py --check  (test your setup)
       python agent.py --models (list the Gemini models your key can use)
       python agent.py --ping   (send one tiny test message to Gemini)
"""
import argparse
import json
import logging
import os
import re
import shutil
import sys
import time
from pathlib import Path

from config import HERE, load_config
import pdf_tools
from assemble import Assembler, build_docx
from gemini_client import FatalAPIError, GeminiClient

log = logging.getLogger("agent")

MAX_REQUEST_BYTES = 15 * 1024 * 1024   # bigger chunks are split in half
MAX_FAILURES = 3                        # per PDF, per run


# ------------------------------------------------------------------ helpers

def parse_names(stem: str):
    """Guess subject and unit from the file name.

    'Statistics_Unit3'            -> ('Statistics', 'Unit3')
    'Data Analytics - Unit 4 - X' -> ('Data Analytics', 'Unit 4 - X')
    """
    clean = re.sub(r"_+", " ", stem).strip()
    if " - " in clean:
        first, rest = clean.split(" - ", 1)
        return first.strip(), rest.strip()
    m = re.search(r"\b(unit|module|chapter|lecture|topic|part)(?=[\s\d])", clean, re.I)
    if m and m.start() > 0:
        return clean[:m.start()].strip(" -"), clean[m.start():].strip()
    return "the course", clean


def fill(template: str, **values) -> str:
    """Replace {placeholders}. (Plain replace, because the prompt contains JSON braces.)"""
    for key, value in values.items():
        template = template.replace("{" + key + "}", str(value))
    return template


def save_state(work: Path, state: dict) -> None:
    (work / "state.json").write_text(json.dumps(state, indent=1), encoding="utf-8")


def load_state(cfg, work: Path, pdf: Path) -> dict:
    stat = pdf.stat()
    sig = {"size": stat.st_size, "mtime": int(stat.st_mtime)}
    state_file = work / "state.json"
    if state_file.exists():
        state = json.loads(state_file.read_text(encoding="utf-8"))
        if state.get("sig") == sig:
            return state
        log.info("  The PDF changed since last time, starting this one over.")
        shutil.rmtree(work)
    work.mkdir(parents=True, exist_ok=True)
    pages = pdf_tools.page_count(pdf)
    state = {"sig": sig, "pages": pages, "chunks": pdf_tools.make_chunks(pages, cfg.chunk_pages)}
    save_state(work, state)
    return state


def chunk_file(work: Path, c: dict) -> Path:
    return work / f"chunk_{c['start']:04d}_{c['end']:04d}.md"


def split_chunk(state: dict, index: int, work: Path, reason: str) -> None:
    c = state["chunks"][index]
    mid = (c["start"] + c["end"]) // 2
    log.info("  Pages %d-%d: %s. Splitting into %d-%d and %d-%d.",
             c["start"], c["end"], reason, c["start"], mid, mid + 1, c["end"])
    state["chunks"][index:index + 1] = [
        {"start": c["start"], "end": mid, "done": False},
        {"start": mid + 1, "end": c["end"], "done": False},
    ]
    save_state(work, state)


# --------------------------------------------------------------- one PDF

def process_pdf(cfg, gem: GeminiClient, pdf: Path) -> None:
    stem = pdf.stem
    final = cfg.explained / f"{stem}.docx"
    work = cfg.work / re.sub(r'[<>:"/\\|?*]', "_", stem)
    subject, unit = parse_names(stem)

    prompt = (HERE / "prompt.txt").read_text(encoding="utf-8")
    prompt_summary = (HERE / "prompt_summary.txt").read_text(encoding="utf-8")

    state = load_state(cfg, work, pdf)
    log.info("Working on %s (%d pages)", pdf.name, state["pages"])

    # 1) explain the chunks, saving after each one
    while True:
        pending = [c for c in state["chunks"] if not c["done"]]
        if not pending:
            break
        c = pending[0]
        index = state["chunks"].index(c)
        pages = c["end"] - c["start"] + 1
        done_count = sum(1 for x in state["chunks"] if x["done"])

        data = pdf_tools.extract_pages_bytes(pdf, c["start"], c["end"])
        if len(data) > MAX_REQUEST_BYTES and pages > 1:
            split_chunk(state, index, work, "too large to send in one go")
            continue

        log.info("  Chunk %d of %d: pages %d-%d ...", done_count + 1, len(state["chunks"]),
                 c["start"], c["end"])
        system = fill(prompt, subject=subject, unit=unit, start_page=c["start"],
                      end_page=c["end"], page_count=pages)
        result = gem.generate(system, data,
                              "Write the study guide for the attached pages, following the instructions exactly.")

        if (result.truncated or not result.text.strip()) and pages > 1:
            split_chunk(state, index, work, "answer was cut off or empty")
            continue
        if not result.text.strip():
            raise RuntimeError(f"Gemini returned nothing for page {c['start']}.")
        if result.truncated:
            log.warning("  Page %d: the answer hit the output limit and may be cut short.", c["start"])

        chunk_file(work, c).write_text(result.text, encoding="utf-8")
        c["done"] = True
        save_state(work, state)

    chunk_texts = [chunk_file(work, c).read_text(encoding="utf-8") for c in state["chunks"]]

    # 2) one short extra step: key takeaways, formula sheet, revision tables
    summary_file = work / "summary.md"
    if not summary_file.exists():
        log.info("  Writing the summary sections ...")
        guide = "\n\n".join(chunk_texts)
        res = gem.generate(fill(prompt_summary, subject=subject, unit=unit), None,
                           f"<guide>\n{guide}\n</guide>")
        summary_file.write_text(res.text, encoding="utf-8")
    summary = summary_file.read_text(encoding="utf-8")

    # 3) assemble and build the Word file
    log.info("  Building the Word file ...")
    asm = Assembler(pdf, work / "images")
    processed = [asm.process_chunk(t, c["start"]) for t, c in zip(chunk_texts, state["chunks"])]
    markdown = asm.finalize(processed, summary, subject, unit, pdf.name)
    md_path = work / "guide.md"
    md_path.write_text(markdown, encoding="utf-8")

    built = work / "output.docx"
    build_docx(md_path, built, cfg.reference_docx)

    part = cfg.explained / f".{stem}.docx.part"
    shutil.copyfile(built, part)
    os.replace(part, final)  # the .docx only appears when it is complete
    log.info("DONE: %s", final.name)


# ----------------------------------------------------------------- checks

def run_check() -> None:
    print("Setup check\n-----------")
    ok = True

    def line(name, good, detail=""):
        nonlocal ok
        ok = ok and good
        print(f"[{'OK' if good else 'MISSING'}] {name} {detail}")

    key = os.getenv("GEMINI_API_KEY", "").strip()
    line("GEMINI_API_KEY in .env", bool(key) and key != "your-key-here")
    folder = os.getenv("STUDY_FOLDER", "").strip().strip('"')
    line("STUDY_FOLDER exists", bool(folder) and Path(folder).exists(), folder)
    line("Model name", True, os.getenv("GEMINI_MODEL", "gemini-3.8-flash"))
    for name, hint in (("pandoc", "install from pandoc.org"),
                       ("mmdc", "npm install -g @mermaid-js/mermaid-cli")):
        found = shutil.which(name)
        line(name, bool(found), found or f"({hint})")
    for module, pip_name in (("google.genai", "google-genai"), ("matplotlib", "matplotlib"),
                             ("dotenv", "python-dotenv")):
        try:
            __import__(module)
            line(f"python package {pip_name}", True)
        except ImportError:
            line(f"python package {pip_name}", False, "(pip install -r requirements.txt)")
    try:
        pdf_tools._mu()
        line("python package pymupdf", True)
    except ImportError:
        line("python package pymupdf", False, "(pip install -r requirements.txt)")
    print("\nAll good." if ok else "\nFix the MISSING items above, then run --check again.")


# ------------------------------------------------------------------- main

def main() -> None:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    ap = argparse.ArgumentParser(description="Study-guide agent")
    ap.add_argument("--once", action="store_true", help="process waiting PDFs, then exit")
    ap.add_argument("--check", action="store_true", help="check the setup and exit")
    ap.add_argument("--models", action="store_true", help="list models your key can use")
    ap.add_argument("--ping", action="store_true", help="send one tiny test message to Gemini")
    args = ap.parse_args()

    if args.check:
        run_check()
        return

    if args.models or args.ping:
        cfg = load_config()
        gem = GeminiClient(cfg)
        try:
            if args.models:
                print("Gemini models your key can call (use one as GEMINI_MODEL in .env):")
                for name in gem.list_models():
                    print("  ", name)
            else:
                print(f"Testing model {cfg.model} ...")
                res = gem.generate("Reply with the single word OK.", None, "ping")
                print("Gemini answered:", res.text.strip()[:60] or "(empty)")
                print("The key and the model work.")
        except FatalAPIError as e:
            print("\n" + str(e))
        except Exception as e:
            print(f"\nThat did not work: {e}")
        return

    cfg = load_config()
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s  %(message)s", datefmt="%H:%M:%S",
        handlers=[logging.StreamHandler(),
                  logging.FileHandler(cfg.study_folder / "agent.log", encoding="utf-8")])
    gem = GeminiClient(cfg)

    log.info("Watching: %s", cfg.raw)
    log.info("Model: %s | chunk size: %d pages | Ctrl+C to stop", cfg.model, cfg.chunk_pages)
    failures = {}

    try:
        while True:
            waiting = [p for p in sorted(cfg.raw.glob("*.pdf"))
                       if not p.name.startswith("~")
                       and not (cfg.explained / f"{p.stem}.docx").exists()
                       and failures.get(p.name, 0) < MAX_FAILURES]
            for pdf in waiting:
                if not pdf_tools.wait_until_stable(pdf):
                    log.info("Skipping %s for now (file not ready).", pdf.name)
                    continue
                started = time.time()
                try:
                    process_pdf(cfg, gem, pdf)
                    log.info("  Took %.1f minutes.", (time.time() - started) / 60)
                except FatalAPIError as e:
                    log.error("%s", e)
                    sys.exit(1)
                except Exception:
                    failures[pdf.name] = failures.get(pdf.name, 0) + 1
                    log.exception("Problem with %s (attempt %d of %d). Progress is saved.",
                                  pdf.name, failures[pdf.name], MAX_FAILURES)
                    if failures[pdf.name] >= MAX_FAILURES:
                        log.error("Giving up on %s until you restart the agent.", pdf.name)
            if args.once:
                log.info("Finished. Nothing left to do right now.")
                return
            time.sleep(cfg.poll_seconds)
    except KeyboardInterrupt:
        print("\nStopped. Progress is saved; run the same command to continue.")


if __name__ == "__main__":
    main()
