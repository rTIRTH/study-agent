"""Settings, loaded from the .env file that sits next to this script."""
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv

HERE = Path(__file__).resolve().parent
load_dotenv(HERE / ".env")


@dataclass
class Config:
    api_key: str
    model: str
    study_folder: Path
    chunk_pages: int
    poll_seconds: int
    temperature: Optional[float]
    max_output_tokens: int
    reference_docx: Optional[Path]

    @property
    def raw(self) -> Path:
        return self.study_folder / "raw"

    @property
    def explained(self) -> Path:
        return self.study_folder / "explained"

    @property
    def work(self) -> Path:
        return self.study_folder / "_work"


def _number(name: str, default, cast):
    try:
        return cast(os.getenv(name, str(default)))
    except ValueError:
        return default


def load_config() -> Config:
    problems = []

    api_key = os.getenv("GEMINI_API_KEY", "").strip().strip('"')
    if not api_key or api_key == "your-key-here":
        problems.append("GEMINI_API_KEY is missing in your .env file.")

    folder_text = os.getenv("STUDY_FOLDER", "").strip().strip('"')
    folder = Path(folder_text) if folder_text else Path(".")
    if not folder_text:
        problems.append("STUDY_FOLDER is missing in your .env file.")
    elif not folder.exists():
        problems.append(f"STUDY_FOLDER does not exist: {folder}")

    if problems:
        print("Setup problem(s):")
        for p in problems:
            print("  -", p)
        print("Fix the .env file (copy .env.example to .env if you have not yet) and run again.")
        sys.exit(1)

    temp_text = os.getenv("TEMPERATURE", "").strip()
    try:
        temperature = float(temp_text) if temp_text else None
    except ValueError:
        temperature = None

    reference = os.getenv("REFERENCE_DOCX", "").strip().strip('"')
    reference_path = Path(reference) if reference else HERE / "reference.docx"

    cfg = Config(
        api_key=api_key,
        model=os.getenv("GEMINI_MODEL", "gemini-3.8-flash").strip(),
        study_folder=folder,
        chunk_pages=max(1, _number("CHUNK_PAGES", 12, int)),
        poll_seconds=max(5, _number("POLL_SECONDS", 30, int)),
        temperature=temperature,
        max_output_tokens=_number("MAX_OUTPUT_TOKENS", 32768, int),
        reference_docx=reference_path if reference_path.exists() else None,
    )
    cfg.raw.mkdir(exist_ok=True)
    cfg.explained.mkdir(exist_ok=True)
    cfg.work.mkdir(exist_ok=True)
    return cfg
