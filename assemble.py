"""Turns Gemini's Markdown chunks into one finished Word (.docx) file.

Jobs: number the questions and figures, draw diagrams, pull original figures from
the PDF, collect references, add the cover block, then let Pandoc build the .docx
(LaTeX formulas become real Word equations with stacked fractions).
"""
import json
import logging
import re
import shutil
import subprocess
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import render

log = logging.getLogger("agent")

PART_RE = re.compile(r"^#\s+Part:\s*(.+?)\s*$")
Q_HEAD_RE = re.compile(r"^#{2,4}\s*Q\d*\s*[:.)]\s*(.+?)\s*$")
Q_BOLD_RE = re.compile(r"^\*\*\s*Q\d*\s*:\s*(.+?)\s*\*\*\s*$")
FIG_RE = re.compile(r"^\[\[FIGURE\s+page\s*=\s*(\d+)\s*\|?\s*(.*?)\s*\]\]\s*$", re.I)
CAP_RE = re.compile(r"^\*+\s*Figure\s*:\s*(.+?)\s*\*+\s*$", re.I)
LIST_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+")
# a line that is entirely bold (a caption), or starts with a label such as **Ans:**
BOLD_LEAD_RE = re.compile(r"^(?:\*\*[^*]+\*\*|\*\*(?:Ans|What it does|Result)\b.*)$")

# A section title that already carries the slides' own label, e.g. "Module 2: Regression",
# "3. Clustering" or "A. Introduction". The label is kept as it is.
LABEL_RE = re.compile(
    r"^(?:(?:module|unit|chapter|section|part|topic|lecture)\s+(?P<a>\d+(?:\.\d+)*|[A-Za-z])\b\s*[:.\-\u2013\u2014]?\s*"
    r"|(?P<b>\d{1,2}(?:\.\d+)*)[.)]?\s+"
    r"|(?P<c>[A-Za-z])[.)]\s+)",
    re.I,
)


# ------------------------------------------------------------ small helpers

def strip_outer_fence(text: str) -> str:
    """Gemini sometimes wraps its whole answer in a ```markdown fence. Remove it."""
    lines = text.strip().splitlines()
    if len(lines) >= 2 and lines[0].strip().lower() in ("```markdown", "```md") \
            and lines[-1].strip() == "```":
        return "\n".join(lines[1:-1])
    return text.strip()


def _clean_alt(text: str) -> str:
    return re.sub(r"[\[\]\n]", " ", text).strip()


def _convert_inline(line: str) -> str:
    """Fix small Markdown habits that Pandoc does not understand."""
    line = re.sub(r"<br\s*/?>", "; ", line, flags=re.I)
    if line.strip() in (r"\[", r"\]"):
        return "$$"
    line = re.sub(r"\\\[(.+?)\\\]", r"$$\1$$", line)
    line = re.sub(r"\\\((.+?)\\\)", r"$\1$", line)
    return line


def normalize_markdown(md: str) -> str:
    """Add the blank lines Pandoc needs (before tables, lists, headings, code, math)."""
    out: List[str] = []
    in_fence = False
    in_math = False
    after_block = False

    def blank():
        if out and out[-1].strip() != "":
            out.append("")

    for raw in md.splitlines():
        line = raw.rstrip()
        st = line.strip()

        if st.startswith("```"):
            if not in_fence:
                blank()
                in_fence = True
            else:
                in_fence = False
                after_block = True
            out.append(line)
            continue
        if in_fence:
            out.append(line)
            continue

        line = _convert_inline(line)
        st = line.strip()

        if in_math:
            out.append(line)
            if st == "$$":
                in_math, after_block = False, True
            continue

        if after_block and st:
            blank()
        after_block = False

        prev = out[-1] if out else ""
        prev_st = prev.strip()
        prev_table = prev_st.startswith("|")
        prev_head = bool(re.match(r"^#{1,6}\s", prev_st))

        if st:
            is_table = st.startswith("|")
            is_head = bool(re.match(r"^#{1,6}\s", st))
            is_list = bool(LIST_RE.match(line))
            if is_table and prev_st and not prev_table:
                blank()
            elif not is_table and prev_table:
                blank()
            elif is_head and prev_st:
                blank()
            elif st.startswith("$$") and prev_st:
                blank()
            elif BOLD_LEAD_RE.match(st) and prev_st and not prev_head:
                blank()
            elif is_list and prev_st and not LIST_RE.match(prev) and not prev_head \
                    and not prev.startswith((" ", "\t")):
                blank()

        out.append(line)

        if st == "$$":
            in_math = True
        elif st.startswith("$$") and st.endswith("$$") and len(st) > 4:
            after_block = True

    return "\n".join(out)


# ------------------------------------------------------------- the assembler

class Assembler:
    def __init__(self, pdf_path: Path, images_dir: Path):
        self.pdf_path = pdf_path
        self.images_dir = images_dir
        if images_dir.exists():
            shutil.rmtree(images_dir)
        images_dir.mkdir(parents=True)

        self.q = 0
        self.part_prefix: Optional[str] = None
        self.letter_index = 0
        self.last_part_title = ""
        self.parts: List[str] = []
        self.fig_counts: Dict[str, int] = {}
        self.global_figs = 0
        self.img_count = 0
        self.meta: Dict[str, str] = {}
        self.references: List[str] = []
        self.generated = False

    # ---- pieces taken out of each chunk -----------------------------------

    def _take_meta(self, text: str) -> str:
        m = re.search(r"\[\[META\]\](.*?)\[\[/META\]\]", text, re.S | re.I)
        if not m:
            return text
        for line in m.group(1).splitlines():
            if ":" in line:
                key, value = line.split(":", 1)
                key, value = key.strip().lower(), value.strip()
                if value and key not in self.meta:
                    self.meta[key] = value
        return (text[:m.start()] + text[m.end():]).strip()

    def _take_references(self, text: str) -> str:
        lines = text.splitlines()
        for idx, line in enumerate(lines):
            if line.strip().upper() == "[[REFERENCES]]":
                for ref in lines[idx + 1:]:
                    ref = re.sub(r"^\s*(?:[-*\u2022]|\d+[.)])\s+", "", ref).strip()
                    if ref and ref.lower() not in (r.lower() for r in self.references):
                        self.references.append(ref)
                return "\n".join(lines[:idx]).strip()
        return text

    # ---- numbering ---------------------------------------------------------

    def _figure_label(self) -> str:
        if self.part_prefix is None:
            self.global_figs += 1
            return str(self.global_figs)
        n = self.fig_counts.get(self.part_prefix, 0) + 1
        self.fig_counts[self.part_prefix] = n
        return f"{self.part_prefix}.{n}"

    def _part_heading(self, title: str) -> List[str]:
        title = title.strip()
        if title.lower() == self.last_part_title.lower():
            return []  # Gemini repeated the same part title in the next chunk
        self.last_part_title = title

        m = LABEL_RE.match(title)
        if m:
            prefix = (m.group("a") or m.group("b") or m.group("c")).upper()
            heading = title
        else:
            idx = self.letter_index
            self.letter_index += 1
            prefix = chr(65 + idx) if idx < 26 else str(idx + 1)
            heading = f"Part {prefix} \u2013 {title}"
        self.part_prefix = prefix
        self.parts.append(heading)
        return [f"# {heading}", ""]

    # ---- figures -----------------------------------------------------------

    def _next_image_name(self, stem: str) -> str:
        self.img_count += 1
        return f"{stem}_{self.img_count:03d}.png"

    @staticmethod
    def _peek_caption(lines: List[str], i: int) -> Tuple[str, int]:
        j = i
        while j < len(lines) and not lines[j].strip():
            j += 1
        if j < len(lines):
            m = CAP_RE.match(lines[j].strip())
            if m:
                return m.group(1).strip(), j + 1
        return "", i

    @staticmethod
    def _figure_block(rel_paths: List[str], label: str, caption: str) -> List[str]:
        cap = f"Figure {label} \u2013 {caption}" if caption else f"Figure {label}"
        block: List[str] = []
        for p in rel_paths[:-1]:
            block += ["", f"![]({p}){{width=80%}}", ""]
        block += ["", f"![{_clean_alt(cap)}]({rel_paths[-1]}){{width=80%}}", ""]
        return block

    def _extract_slide_images(self, original_page: int) -> List[str]:
        try:
            import pdf_tools
            paths = pdf_tools.extract_figures(
                self.pdf_path, original_page, self.images_dir,
                f"slide{original_page:03d}_{self.img_count + 1}")
            self.img_count += 1
            return [f"images/{p.name}" for p in paths]
        except Exception as e:
            log.warning("    Could not extract the figure on slide %s: %s", original_page, e)
            return []

    def _diagram(self, kind: str, body: str, block: List[str], lines: List[str],
                 i: int, out: List[str]) -> int:
        caption, after = self._peek_caption(lines, i)
        name = self._next_image_name("diagram" if kind == "mermaid" else "chart")
        png = self.images_dir / name
        ok = render.render_mermaid(body, png) if kind == "mermaid" else render.render_chart(body, png)
        if ok:
            self.generated = True
            out.extend(self._figure_block([f"images/{name}"], self._figure_label(), caption))
            return after
        out.extend(block)
        out.append("")
        out.append("*(This diagram could not be drawn automatically; its source is shown above.)*")
        out.append("")
        return i

    # ---- one chunk ---------------------------------------------------------

    def process_chunk(self, text: str, chunk_start: int) -> str:
        text = strip_outer_fence(text)
        text = self._take_meta(text)
        text = self._take_references(text)
        lines = text.splitlines()
        out: List[str] = []
        i = 0
        while i < len(lines):
            line = lines[i]
            s = line.strip()

            if s.startswith("```"):
                j = i + 1
                while j < len(lines) and not lines[j].strip().startswith("```"):
                    j += 1
                block = lines[i:j + 1]
                lang = (s[3:].strip().split() or [""])[0].lower()
                body = "\n".join(lines[i + 1:j])
                i = j + 1
                if lang in ("mermaid", "chart"):
                    i = self._diagram(lang, body, block, lines, i, out)
                else:
                    out.extend(block)
                continue

            fg = FIG_RE.match(s)
            if fg:
                rel_page = int(fg.group(1))
                marker_caption = fg.group(2).strip()
                cap, after = self._peek_caption(lines, i + 1)
                caption = cap or marker_caption
                original = chunk_start + rel_page - 1
                images = self._extract_slide_images(original)
                if images:
                    out.extend(self._figure_block(images, self._figure_label(), caption))
                    i = after
                else:
                    out.append(f"*[Figure on slide {original}: {caption or 'see the original slide'}]*")
                    i += 1
                continue

            mp = PART_RE.match(s)
            if mp:
                out.extend(self._part_heading(mp.group(1)))
                i += 1
                continue

            mq = Q_HEAD_RE.match(s) or Q_BOLD_RE.match(s)
            if mq:
                self.q += 1
                out.append(f"## Q{self.q}: {mq.group(1)}")
                i += 1
                continue

            out.append(line)
            i += 1
        return "\n".join(out)

    # ---- the whole document --------------------------------------------------

    def finalize(self, chunks: List[str], summary_text: str, subject: str,
                 unit: str, pdf_name: str) -> str:
        title = self.meta.get("title") or (unit if subject == unit else f"{subject} \u2013 {unit}")
        head = ["---", f"title: {json.dumps(title, ensure_ascii=False)}",
                'subtitle: "Complete Question & Answer Study Guide"']
        author = ", ".join(self.meta[k] for k in ("lecturer", "institution") if self.meta.get(k))
        if author:
            head.append(f"author: {json.dumps(author, ensure_ascii=False)}")
        head += ["---", ""]

        intro = [f"*Prepared from the lecture slides.* Source file: `{pdf_name}`", ""]
        code = self.meta.get("subject code")
        if code:
            intro += [f"**Subject code:** {code}", ""]
        if self.parts:
            intro += ["**Contents**", ""] + [f"- {p}" for p in self.parts] + [""]

        body = "\n\n".join(c for c in chunks if c.strip())

        summary = strip_outer_fence(summary_text) if summary_text.strip() else ""
        summary = re.sub(r"\[\[/?[A-Z]+[^\]]*\]\]", "", summary)

        refs = ["# References", ""]
        refs += [f"- {r}" for r in self.references] or ["- The slides do not list references."]
        notes = []
        if self.generated:
            notes = ["", "*Diagrams and charts drawn for this guide are illustrative; charts built "
                         "from made-up numbers are labelled as such.*"]

        md = "\n".join(head + intro) + "\n" + body + "\n\n" + summary + "\n\n" + "\n".join(refs + notes) + "\n"
        md = re.sub(r"\[\[/?(?:META|REFERENCES|FIGURE)[^\]]*\]\]", "", md)
        return normalize_markdown(md)


# ------------------------------------------------------------------- Pandoc

def build_docx(md_path: Path, out_docx: Path, reference_docx: Optional[Path] = None) -> None:
    pandoc = shutil.which("pandoc")
    if not pandoc:
        raise RuntimeError("Pandoc was not found. Install it from pandoc.org and reopen VS Code.")
    cmd = [pandoc, md_path.name, "-f", "markdown+lists_without_preceding_blankline",
           "-t", "docx", "-o", str(out_docx), "--resource-path=.", "--wrap=none"]
    if reference_docx:
        cmd += ["--reference-doc", str(reference_docx)]
    r = subprocess.run(cmd, cwd=str(md_path.parent), capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    if r.returncode != 0:
        raise RuntimeError(f"Pandoc failed: {r.stderr.strip()[-500:]}")
    if r.stderr.strip():
        log.warning("    Pandoc notes: %s", r.stderr.strip()[-300:])
