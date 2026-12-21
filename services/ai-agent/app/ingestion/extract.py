"""Validation and text extraction. Only TXT, Markdown, PDF and DOCX are accepted,
recognized by extension AND content signature; everything else is rejected."""

import io
import zipfile
from dataclasses import dataclass

from app.config import get_settings


class RejectedFile(Exception):
    code = "unsupported_file"


class ExtractionError(Exception):
    code = "extraction_failed"


KINDS = {
    ".txt": "text/plain",
    ".md": "text/markdown",
    ".markdown": "text/markdown",
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}
MAX_DOCX_UNCOMPRESSED = 30 * 1024 * 1024
MAX_DOCX_ENTRIES = 2000


@dataclass
class Validated:
    filename: str
    content_type: str
    ext: str


def validate(filename: str, data: bytes) -> Validated:
    s = get_settings()
    name = (filename or "").replace("\\", "/").rsplit("/", 1)[-1].strip()
    if not name or len(name) > 255:
        raise RejectedFile("A file name is required")
    ext = "." + name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if ext not in KINDS:
        raise RejectedFile("Only .txt, .md, .pdf and .docx files are accepted")
    if not data:
        raise RejectedFile("The file is empty")
    if len(data) > s.max_upload_bytes:
        raise RejectedFile(
            f"The file exceeds {s.max_upload_bytes} bytes",
        )
    if ext == ".pdf" and not data.lstrip().startswith(b"%PDF-"):
        raise RejectedFile("The content is not a PDF")
    if ext == ".docx":
        if not data.startswith(b"PK\x03\x04"):
            raise RejectedFile("The content is not a DOCX document")
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                infos = z.infolist()
                if (
                    len(infos) > MAX_DOCX_ENTRIES
                    or sum(i.file_size for i in infos) > MAX_DOCX_UNCOMPRESSED
                ):
                    raise RejectedFile("The DOCX archive is too large when unpacked")
                names = [i.filename for i in infos]
                if "word/document.xml" not in names:
                    raise RejectedFile("The content is not a DOCX document")
                if any(n.lower().endswith(".bin") and "vbaproject" in n.lower() for n in names):
                    raise RejectedFile("Documents with macros are not accepted")
                # Streaming decompressed byte cap: ZIP header file_size can be forged.
                total_read = 0
                for info in infos:
                    with z.open(info, "r") as member:
                        while chunk := member.read(65536):
                            total_read += len(chunk)
                            if total_read > MAX_DOCX_UNCOMPRESSED:
                                raise RejectedFile("The DOCX archive is too large when unpacked")
        except zipfile.BadZipFile:
            raise RejectedFile("The content is not a DOCX document") from None
    if ext in (".txt", ".md", ".markdown"):
        if b"\x00" in data:
            raise RejectedFile("Binary content in a text file")
        try:
            data.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise RejectedFile("Text files must be UTF-8") from None
    return Validated(filename=name, content_type=KINDS[ext], ext=ext)


def extract(v: Validated, data: bytes) -> str:
    s = get_settings()
    if v.ext in (".txt", ".md", ".markdown"):
        text = data.decode("utf-8-sig")
    elif v.ext == ".pdf":
        text = _pdf(data, s.max_pdf_pages)
    else:
        text = _docx(data)
    text = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        raise ExtractionError(
            "No extractable text (a scanned PDF needs OCR, which is not supported)"
        )
    if len(text) > s.max_extracted_chars:
        raise ExtractionError(f"Extracted text exceeds {s.max_extracted_chars} characters")
    return text


def _pdf(data: bytes, max_pages: int) -> str:
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError

    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            raise ExtractionError("Encrypted PDFs are not supported")
        if len(reader.pages) > max_pages:
            raise ExtractionError(f"The PDF has more than {max_pages} pages")
        return "\n\n".join((p.extract_text() or "") for p in reader.pages)
    except ExtractionError:
        raise
    except (PdfReadError, ValueError, KeyError, TypeError) as exc:
        raise ExtractionError(f"Could not read the PDF: {type(exc).__name__}") from exc


def _docx(data: bytes) -> str:
    import docx
    from docx.oxml.table import CT_Tbl
    from docx.oxml.text.paragraph import CT_P
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    try:
        d = docx.Document(io.BytesIO(data))
    except Exception as exc:  # python-docx raises a variety of parser errors
        raise ExtractionError(f"Could not read the DOCX: {type(exc).__name__}") from exc
    lines: list[str] = []
    # Iterate body children in document order so tables stay under their real section headings.
    for child in d.element.body.iterchildren():
        if isinstance(child, CT_P):
            p = Paragraph(child, d)
            text = p.text.strip()
            if not text:
                continue
            style = (p.style.name if p.style is not None else "") or ""
            if style.lower().startswith("heading"):
                level = "".join(ch for ch in style if ch.isdigit()) or "1"
                lines.append("#" * min(int(level), 6) + " " + text)
            else:
                lines.append(text)
        elif isinstance(child, CT_Tbl):
            table = Table(child, d)
            for row in table.rows:
                row_text = " | ".join(c.text.strip() for c in row.cells)
                if row_text.strip(" |"):
                    lines.append(row_text)
    return "\n\n".join(lines)
