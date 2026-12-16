"""Requirement documents arrive as PDF and Word files too: their text must come out with each labelled requirement on its own line."""
from __future__ import annotations

import io

import pytest

from qa_core import requirements as R
from qa_core.doc_text import DocumentError, extract_text


def _pdf(lines: list[str]) -> bytes:
    """A minimal one-page PDF with a text layer (Helvetica), each item a line, the way word processors export lists."""
    esc = [ln.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)") for ln in lines]
    stream = "BT /F1 10 Tf 50 780 Td 14 TL " + " ".join(f"({x}) '" for x in esc) + " ET"
    objs = ["<< /Type /Catalog /Pages 2 0 R >>", "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 842] /Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>",
            f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream", "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    out, offsets = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n{o}\nendobj\n".encode()
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode() + b"".join(f"{o:010d} 00000 n \n".encode() for o in offsets)
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return out


def test_pdf_requirements_keep_their_labels_and_wrapped_lines_join():
    data = _pdf(["Billing requirements", "BL-1: A user can subscribe to Starter or Pro. The subscription becomes",
                 "active only after the payment signature is verified.", "BL-2: Webhooks must be rejected unless the signature matches."])
    text = extract_text("billing.pdf", data)
    assert "becomes active only after" in text          # a line wrapped at the page edge is one sentence again
    reqs = R.extract(text, "billing.pdf")
    assert [r.id for r in reqs] == ["BL-1", "BL-2"]


def test_word_document_headings_lists_and_table_rows():
    docx = pytest.importorskip("docx")
    d = docx.Document()
    d.add_heading("Plan limits", level=1)
    d.add_paragraph("PL-1: A free user can create at most 1 project.")
    t = d.add_table(rows=2, cols=2)
    t.cell(0, 0).text, t.cell(0, 1).text = "PL-2", "Starter plan: at most 5 projects."
    t.cell(1, 0).text, t.cell(1, 1).text = "PL-3", "Pro plan: at most 20 projects."
    buf = io.BytesIO()
    d.save(buf)
    text = extract_text("limits.docx", buf.getvalue())
    assert "# Plan limits" in text and "PL-2: Starter plan: at most 5 projects." in text
    assert [r.id for r in R.extract(text, "limits.docx")] == ["PL-1", "PL-2", "PL-3"]


def test_unreadable_documents_are_refused_clearly():
    with pytest.raises(DocumentError, match="no readable text"):
        extract_text("scan.pdf", _pdf([" "]))
    with pytest.raises(DocumentError, match="unsupported"):
        extract_text("deck.pptx", b"PK\x03\x04")
    with pytest.raises(DocumentError, match=r"\.doc files"):
        extract_text("old.doc", b"\xd0\xcf\x11\xe0")
