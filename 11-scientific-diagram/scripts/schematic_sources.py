"""Read evidence from the exact declared input attachment."""

from pathlib import Path
import shutil
import subprocess

from svg_schematic_common import confined_file


def _pdf_pages(path: Path) -> list[str]:
    errors = []
    try:
        from pypdf import PdfReader

        pages = [page.extract_text() or "" for page in PdfReader(str(path)).pages]
        if pages and all(page.strip() for page in pages):
            return pages
    except Exception as exc:
        pages = []
        errors.append(f"pypdf: {exc}")

    tool = shutil.which("pdftotext")
    if tool:
        try:
            result = subprocess.run([tool, "-enc", "UTF-8", str(path), "-"], capture_output=True, timeout=30, check=True)
            extracted = result.stdout.decode("utf-8").rstrip("\f").split("\f")
            if any(page.strip() for page in extracted):
                if len(extracted) == len(pages):
                    return [first if first.strip() else second for first, second in zip(pages, extracted)]
                return extracted
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            errors.append(f"pdftotext: {exc}")
    if any(page.strip() for page in pages):
        return pages
    reason = "; ".join(errors) or "PDF has no extractable text or no extractor is available"
    raise ValueError(reason)


def read_source(input_dir: Path, source_file: str) -> list[str]:
    path = confined_file(input_dir, source_file)
    if path is None:
        raise FileNotFoundError(f"Source attachment is missing or outside the input directory: {source_file}")
    if path.suffix.lower() == ".pdf":
        return _pdf_pages(path)
    return [path.read_text(encoding="utf-8")]
