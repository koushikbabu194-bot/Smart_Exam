"""PDF helpers. Uses PyMuPDF (fitz); falls back to pypdf only if PyMuPDF is missing."""


def is_pdf(file_storage):
    """Check the first bytes of an uploaded file really are a PDF."""
    head = file_storage.stream.read(5)
    file_storage.stream.seek(0)
    return head.startswith(b"%PDF")


def extract_pdf_text(path):
    try:
        import fitz  # PyMuPDF
    except ImportError:
        fitz = None

    if fitz is not None:
        doc = fitz.open(path)
        try:
            return "\n".join(page.get_text() for page in doc)
        finally:
            doc.close()

    try:
        from pypdf import PdfReader
    except ImportError:
        raise RuntimeError("PyMuPDF is not installed. Run: pip install -r requirements.txt")
    reader = PdfReader(path)
    return "\n".join((page.extract_text() or "") for page in reader.pages)
