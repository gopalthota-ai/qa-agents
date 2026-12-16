"""Text of a requirements document: Markdown/plain text as is, PDF and Word (.docx) extracted to plain text.

Extraction keeps what requirement splitting relies on: one paragraph per line, headings and list items on their own lines, and
table rows as `cell | cell` lines (so labelled rows such as `PL-2 | Free plan: 1 project` stay whole). Scanned PDFs have no text
layer; they are refused with a clear message rather than analysed as empty.
"""

from __future__ import annotations

import io
import re
from pathlib import Path

MAX_BYTES = 15 * 1024 * 1024
MAX_PAGES = 300
TEXT_SUFFIXES = {".md", ".markdown", ".txt", ".text", ""}


class DocumentError(ValueError):
    """The document cannot be read (unsupported type, too large, encrypted, or no text in it)."""


def extract_text(name: str, data: bytes) -> str:
    suffix = Path(name).suffix.lower()
    if len(data) > MAX_BYTES:
        raise DocumentError(f"{name}: larger than {MAX_BYTES // (1024 * 1024)} MB")
    if suffix in TEXT_SUFFIXES:
        text = data.decode("utf-8", errors="replace")
    elif suffix == ".pdf" or data[:5] == b"%PDF-":
        text = _pdf(name, data)
    elif suffix == ".docx":
        text = _docx(name, data)
    elif suffix == ".doc":
        raise DocumentError(f"{name}: old Word .doc files are not supported; save it as .docx or PDF")
    else:
        raise DocumentError(f"{name}: unsupported file type; use .md, .txt, .pdf or .docx")
    text = _tidy(text)
    if len(re.sub(r"\s", "", text)) < 20:
        raise DocumentError(f"{name}: no readable text found" + (" (a scanned PDF? it needs OCR first)" if suffix == ".pdf" else ""))
    return text


def read_document(path: Path) -> str:
    return extract_text(path.name, path.read_bytes())


def _pdf(name: str, data: bytes) -> str:
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError

    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            try:
                opened = reader.decrypt("")       # many PDFs are "encrypted" with an empty password just to restrict printing
            except Exception as e:
                raise DocumentError(f"{name}: the PDF is password-protected") from e
            if not opened:
                raise DocumentError(f"{name}: the PDF is password-protected")
        if len(reader.pages) > MAX_PAGES:
            raise DocumentError(f"{name}: more than {MAX_PAGES} pages")
        pages = [(p.extract_text() or "") for p in reader.pages]
    except PdfReadError as e:
        raise DocumentError(f"{name}: not a readable PDF ({e})") from e
    out = []
    for page in pages:
        # PDF text breaks lines at the page width: join wrapped lines back into paragraphs, keep list items and labels on their own lines
        lines = [ln.rstrip() for ln in page.splitlines()]
        para = ""
        for ln in lines:
            s = ln.strip()
            starts_item = bool(re.match(r"([-•*▪◦]|\d+[.)]|[A-Z]{1,5}-?\d+[a-z]?[.:)]?\s|#+\s|[A-Z][A-Za-z ]{0,40}:$)", s))
            if not s:
                if para:
                    out.append(para)
                    para = ""
                continue
            if starts_item or not para or para.endswith((".", ":", ";", "?", "!")) and s[:1].isupper():
                if para:
                    out.append(para)
                para = s
            else:
                para = f"{para[:-1]}{s}" if para.endswith("-") and not para.endswith(" -") else f"{para} {s}"
        if para:
            out.append(para)
        out.append("")
    return "\n".join(re.sub(r"^[•▪◦]\s*", "- ", x) for x in out)


def _docx(name: str, data: bytes) -> str:
    from docx import Document

    try:
        doc = Document(io.BytesIO(data))
    except Exception as e:
        raise DocumentError(f"{name}: not a readable .docx ({e})") from e
    out: list[str] = []
    body = doc.element.body
    for child in body.iterchildren():
        tag = child.tag.rsplit("}", 1)[-1]
        if tag == "p":
            from docx.text.paragraph import Paragraph

            p = Paragraph(child, doc)
            text = p.text.strip()
            if not text:
                out.append("")
                continue
            style = (p.style.name or "").lower() if p.style is not None else ""
            if style.startswith("heading"):
                level = re.sub(r"\D", "", style) or "2"
                out.append(f"{'#' * min(int(level), 6)} {text}")
            elif "list" in style:
                out.append(f"- {text}")
            else:
                out.append(text)
        elif tag == "tbl":
            from docx.table import Table

            for row in Table(child, doc).rows:
                cells = [c.text.strip().replace("\n", " ") for c in row.cells]
                cells = [c for i, c in enumerate(cells) if c and (i == 0 or c != cells[i - 1])]   # merged cells repeat their text
                if len(cells) >= 2 and re.fullmatch(r"[A-Z]{1,6}-?\d+[a-z]?[.:]?", cells[0]):
                    out.append(f"{cells[0].rstrip('.:')}: " + " | ".join(cells[1:]))   # a requirements table: the label column leads the row
                elif cells:
                    out.append(" | ".join(cells))
            out.append("")
    return "\n".join(out)


def _tidy(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace(" ", " ").replace("ﬁ", "fi").replace("ﬂ", "fl")
    text = re.sub(r"[ \t]+\n", "\n", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip() + "\n"
