"""PDF helpers: page count, chunking, splitting, and pulling figures out of slides."""
import logging
import time
from pathlib import Path
from typing import List

log = logging.getLogger("agent")


def _mu():
    """Import PyMuPDF (it is called 'pymupdf' in new versions and 'fitz' in old ones)."""
    try:
        import pymupdf
        return pymupdf
    except ImportError:
        import fitz
        return fitz


def wait_until_stable(path: Path, checks: int = 3, interval: float = 2.0) -> bool:
    """True once the file size stops changing (so we never read a half-copied PDF)."""
    last, stable = -1, 0
    for _ in range(90):
        try:
            size = path.stat().st_size
        except OSError:
            return False
        if size == last and size > 0:
            stable += 1
            if stable >= checks:
                return True
        else:
            stable, last = 0, size
        time.sleep(interval)
    return False


def page_count(path: Path) -> int:
    mu = _mu()
    with mu.open(str(path)) as doc:
        return doc.page_count


def make_chunks(total_pages: int, size: int) -> List[dict]:
    chunks = []
    start = 1
    while start <= total_pages:
        end = min(start + size - 1, total_pages)
        chunks.append({"start": start, "end": end, "done": False})
        start = end + 1
    return chunks


def extract_pages_bytes(path: Path, start: int, end: int) -> bytes:
    """Return a small PDF (as bytes) containing pages start..end (1-based, inclusive)."""
    mu = _mu()
    with mu.open(str(path)) as src:
        out = mu.open()
        out.insert_pdf(src, from_page=start - 1, to_page=end - 1)
        data = out.tobytes(garbage=3, deflate=True)
        out.close()
    return data


def extract_figures(pdf_path: Path, page_no: int, out_dir: Path, prefix: str,
                    max_images: int = 2) -> List[Path]:
    """Save the pictures on one slide (1-based page number of the original PDF).

    Picks the largest embedded pictures (ignores tiny logos and full-page backgrounds)
    and saves each as a PNG. If the slide has no usable picture (e.g. it is a vector
    drawing), the whole slide is saved as an image instead.
    """
    mu = _mu()
    out_dir.mkdir(parents=True, exist_ok=True)
    paths: List[Path] = []
    with mu.open(str(pdf_path)) as doc:
        if not 1 <= page_no <= doc.page_count:
            return []
        page = doc[page_no - 1]
        page_area = page.rect.width * page.rect.height

        try:
            infos = page.get_image_info(xrefs=True)
        except Exception:
            infos = []

        candidates = []
        seen = set()
        for info in infos:
            rect = mu.Rect(info["bbox"]) & page.rect
            if rect.is_empty:
                continue
            key = tuple(round(v) for v in (rect.x0, rect.y0, rect.x1, rect.y1))
            if key in seen:
                continue
            seen.add(key)
            area = rect.width * rect.height
            frac = area / page_area if page_area else 0
            if 0.06 <= frac <= 0.85 and rect.width > 80 and rect.height > 60:
                candidates.append((area, rect))
        candidates.sort(key=lambda t: -t[0])

        for n, (_, rect) in enumerate(candidates[:max_images], start=1):
            pix = page.get_pixmap(clip=rect, dpi=200)
            p = out_dir / f"{prefix}_{n}.png"
            pix.save(str(p))
            paths.append(p)

        if not paths:
            pix = page.get_pixmap(dpi=130)
            p = out_dir / f"{prefix}_page.png"
            pix.save(str(p))
            paths.append(p)
    return paths
