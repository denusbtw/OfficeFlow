"""Validation and text extraction. Only TXT, Markdown, PDF and DOCX are accepted,
recognized by extension AND content signature; everything else is rejected."""

import io
import re
import threading
import time
import zipfile
import zlib
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from app.config import get_settings

if TYPE_CHECKING:
    from docx.table import Table
    from docx.text.paragraph import Paragraph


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
MAX_DOCX_XML = 10 * 1024 * 1024  # parsed XML needs about 20 times its size in memory
MAX_DOCX_ENTRIES = 2000
MAX_SECONDS = 30
# Per stream, far above any page of text (the pypdf defaults are 75 MB and 2 million).
PDF_LIMITS: dict[str, Any] = {
    "zlib_maximum_output_length": 10_000_000,
    "lzw_maximum_output_length": 10_000_000,
    "run_length_maximum_output_length": 10_000_000,
    "array_based_stream_maximum_output_length": 10_000_000,
    "stream_parsing_work_maximum_count": 500_000,
}
_one_at_a_time = threading.Lock()


@dataclass
class Validated:
    filename: str
    content_type: str
    ext: str


@dataclass
class _Budget:
    """Stops a small file that unpacks into very much text or work."""

    max_chars: int
    chars: int = 0
    deadline: float = field(default_factory=lambda: time.monotonic() + MAX_SECONDS)

    def check(self, *_: object) -> None:
        if time.monotonic() >= self.deadline:
            raise ExtractionError("The document takes too long to read")

    def add(self, text: str) -> str:
        self.check()
        self.chars += len(text)
        if self.chars > self.max_chars:
            raise ExtractionError(f"Extracted text exceeds {self.max_chars} characters")
        return text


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
    _check_content(ext, data)
    return Validated(filename=name, content_type=KINDS[ext], ext=ext)


def _check_content(ext: str, data: bytes) -> None:
    if ext == ".pdf":
        if not data.lstrip().startswith(b"%PDF-"):
            raise RejectedFile("The content is not a PDF")
    elif ext == ".docx":
        if not data.startswith(b"PK\x03\x04"):
            raise RejectedFile("The content is not a DOCX document")
        _check_docx(data)
    else:
        if b"\x00" in data:
            raise RejectedFile("Binary content in a text file")
        try:
            data.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise RejectedFile("Text files must be UTF-8") from None


def _check_docx(data: bytes) -> None:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            infos = z.infolist()
            names = [i.filename for i in infos]
            if len(infos) > MAX_DOCX_ENTRIES:
                raise RejectedFile("The DOCX archive is too large when unpacked")
            if "word/document.xml" not in names:
                raise RejectedFile("The content is not a DOCX document")
            if any(n.lower().endswith(".bin") and "vbaproject" in n.lower() for n in names):
                raise RejectedFile("Documents with macros are not accepted")
            _check_unpacked_size(z, infos)
    # an encrypted member, an unknown compression method, broken data
    except (zipfile.BadZipFile, RuntimeError, NotImplementedError, zlib.error, EOFError, OSError):
        raise RejectedFile("The content is not a DOCX document") from None


def _check_unpacked_size(z: zipfile.ZipFile, infos: list[zipfile.ZipInfo]) -> None:
    """Counts the real bytes: the size in the ZIP header can be forged."""
    total = xml = 0
    for info in infos:
        is_xml = info.filename.lower().endswith((".xml", ".rels"))
        with z.open(info) as member:
            while chunk := member.read(65536):
                total += len(chunk)
                xml += len(chunk) if is_xml else 0
                if total > MAX_DOCX_UNCOMPRESSED or xml > MAX_DOCX_XML:
                    raise RejectedFile("The DOCX archive is too large when unpacked")


def extract(v: Validated, data: bytes) -> str:
    s = get_settings()
    if v.ext in (".txt", ".md", ".markdown"):
        text = data.decode("utf-8-sig")
    elif v.ext == ".pdf":
        text = _parse(_pdf, data)
    else:
        text = _parse(_docx, data)
    text = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        raise ExtractionError(
            "No extractable text (a scanned PDF needs OCR, which is not supported)"
        )
    if len(text) > s.max_extracted_chars:
        raise ExtractionError(f"Extracted text exceeds {s.max_extracted_chars} characters")
    return text


def _parse(reader: Callable[[bytes, _Budget], str], data: bytes) -> str:
    """One document at a time, so parallel uploads cannot add up their memory."""
    if not _one_at_a_time.acquire(timeout=MAX_SECONDS):
        raise ExtractionError("Too many documents are being read; try again")
    try:
        return reader(data, _Budget(get_settings().max_extracted_chars))
    except ExtractionError:
        raise
    except Exception as exc:  # both libraries raise a variety of errors on malformed files
        raise ExtractionError(f"Could not read the document: {type(exc).__name__}") from exc
    finally:
        _one_at_a_time.release()


def _pdf(data: bytes, budget: _Budget) -> str:
    from pypdf import PdfReader, apply_configuration

    max_pages = get_settings().max_pdf_pages
    with apply_configuration(**PDF_LIMITS):
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            raise ExtractionError("Encrypted PDFs are not supported")
        if len(reader.pages) > max_pages:
            raise ExtractionError(f"The PDF has more than {max_pages} pages")
        return "\n\n".join(
            budget.add(p.extract_text(visitor_operand_before=budget.check) or "")
            for p in reader.pages
        )


def _docx(data: bytes, budget: _Budget) -> str:
    import docx
    from docx.oxml.table import CT_Tbl
    from docx.oxml.text.paragraph import CT_P
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    d = docx.Document(io.BytesIO(data))
    lines: list[str] = []
    # Iterate body children in document order so tables stay under their real section headings.
    for child in d.element.body.iterchildren():
        budget.check()
        if isinstance(child, CT_P):
            lines.append(budget.add(_paragraph(Paragraph(child, d))))
        elif isinstance(child, CT_Tbl):
            lines += _table(Table(child, d), budget)
    return "\n\n".join(line for line in lines if line)


def _paragraph(p: "Paragraph") -> str:
    text = p.text.strip()
    style = (p.style.name if text and p.style is not None else "") or ""
    if not style.lower().startswith("heading"):
        return text
    level = re.search("[1-6]", style)
    return "#" * int(level[0] if level else 1) + " " + text


def _table(table: "Table", budget: _Budget) -> list[str]:
    """One line per row. A cell counts once however many columns it spans; a vertically
    merged cell repeats its text. (`row.cells` repeats a cell as often as the file says.)"""
    from docx.table import _Cell

    lines, above = [], dict[int, str]()
    for row in table._tbl.tr_lst:
        cells, column = dict[int, str](), row.grid_before
        for tc in row.tc_lst:
            merged = tc.vMerge == "continue"
            cells[column] = above.get(column, "") if merged else _Cell(tc, table).text.strip()
            column += tc.grid_span
        lines.append(budget.add(" | ".join(cells.values())).strip())
        above = cells
    return [line for line in lines if line.strip(" |")]
