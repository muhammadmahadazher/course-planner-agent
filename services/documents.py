"""Document registry, strict magic-byte validation, Word-to-PDF conversion, and PDF ingestion."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import uuid
import zipfile
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape as xml_escape

from services.config import AppConfig, config as default_config
from services.models import FileRecord

SUPPORTED_EXTENSIONS = {".pdf", ".docx", ".doc"}
OLE2_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
ZIP_MAGICS = (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")


def sanitize_filename(name: str) -> str:
    """Strip path components and unsafe characters from user-supplied filenames."""
    base = Path(name or "upload").name
    cleaned = re.sub(r"[^A-Za-z0-9._ -]+", "_", base).strip(" .")
    return cleaned or "uploaded_file"


def _find_libreoffice_binary() -> str | None:
    """Locate LibreOffice CLI if installed on Windows, macOS, or Linux."""
    for candidate in ("soffice", "libreoffice"):
        found = shutil.which(candidate)
        if found:
            return found

    common_paths = [
        Path(r"C:\Program Files\LibreOffice\program\soffice.exe"),
        Path(r"C:\Program Files (x86)\LibreOffice\program\soffice.exe"),
        Path("/Applications/LibreOffice.app/Contents/MacOS/soffice"),
    ]
    for path in common_paths:
        if path.exists():
            return str(path)
    return None


class FileRegistry:
    """Manages uploaded, demo, and converted files with persistent metadata."""

    def __init__(self, app_config: AppConfig | None = None) -> None:
        self.cfg = app_config or default_config
        self.cfg.ensure_directories()
        self._index_path = self.cfg.uploads_dir / "index.json"
        self._records: dict[str, FileRecord] = {}
        self._load_index()

    def _load_index(self) -> None:
        if not self._index_path.exists():
            return
        try:
            raw = json.loads(self._index_path.read_text(encoding="utf-8"))
            for fid, item in raw.items():
                record = FileRecord(**item)
                if Path(record.stored_path).exists():
                    self._records[fid] = record
        except Exception:
            self._records = {}

    def _save_index(self) -> None:
        payload = {fid: rec.model_dump() for fid, rec in self._records.items()}
        self._index_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    def register_bytes(
        self,
        original_filename: str,
        content: bytes,
        target_dir: Path | None = None,
        converted_from_file_id: str | None = None,
    ) -> FileRecord:
        """Persist uploaded bytes and register them for agent inspection."""
        self.cfg.ensure_directories()
        safe_name = sanitize_filename(original_filename)
        ext = Path(safe_name).suffix.lower()
        file_id = f"file_{uuid.uuid4().hex[:10]}"
        dest_dir = target_dir or self.cfg.uploads_dir
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest_path = dest_dir / f"{file_id}_{safe_name}"
        dest_path.write_bytes(content)

        record = FileRecord(
            file_id=file_id,
            original_filename=safe_name,
            stored_path=str(dest_path.resolve()),
            size_bytes=len(content),
            claimed_extension=ext,
            converted_from_file_id=converted_from_file_id,
        )
        self._records[file_id] = record
        self._save_index()
        return record

    def register_existing_file(
        self,
        source_path: Path,
        display_name: str | None = None,
        copy_to_uploads: bool = True,
    ) -> FileRecord:
        """Register an existing file on disk (e.g., CLI path or built-in demo)."""
        src = Path(source_path).resolve()
        if not src.exists() or not src.is_file():
            raise FileNotFoundError(f"File not found: {src}")
        name = display_name or src.name
        if copy_to_uploads:
            return self.register_bytes(name, src.read_bytes())

        safe_name = sanitize_filename(name)
        file_id = f"file_{uuid.uuid4().hex[:10]}"
        record = FileRecord(
            file_id=file_id,
            original_filename=safe_name,
            stored_path=str(src),
            size_bytes=src.stat().st_size,
            claimed_extension=src.suffix.lower(),
        )
        self._records[file_id] = record
        self._save_index()
        return record

    def get(self, file_id: str) -> FileRecord | None:
        self._load_index()
        return self._records.get(file_id)

    def update(self, record: FileRecord) -> None:
        self._records[record.file_id] = record
        self._save_index()

    def list_recent(self, limit: int = 20) -> list[FileRecord]:
        self._load_index()
        items = list(self._records.values())
        return items[-limit:][::-1]


def _validate_pdf_file(path: Path, header: bytes) -> dict[str, Any]:
    """Deep-validate a PDF file: magic header, readability, encryption, page count."""
    if b"%PDF-" not in header[:1024]:
        return {
            "is_valid": False,
            "detected_format": "spoofed_or_corrupt_pdf",
            "error_code": "INVALID_PDF_MAGIC",
            "error": (
                "File has a .pdf extension, but its binary header is not a valid PDF (%PDF-). "
                "It may be a renamed text/image file or corrupted upload. Refusing to process."
            ),
        }
    try:
        from pypdf import PdfReader

        reader = PdfReader(str(path))
        if reader.is_encrypted:
            return {
                "is_valid": False,
                "detected_format": "encrypted_pdf",
                "error_code": "ENCRYPTED_PDF",
                "error": (
                    "This PDF is password-protected/encrypted. Please remove the password and upload "
                    "an unlocked PDF course plan."
                ),
            }
        page_count = len(reader.pages)
        if page_count == 0:
            return {
                "is_valid": False,
                "detected_format": "empty_pdf",
                "error_code": "EMPTY_PDF",
                "error": "This PDF contains 0 pages and cannot be planned.",
            }
        return {
            "is_valid": True,
            "detected_format": "pdf",
            "page_count": page_count,
            "requires_pdf_conversion": False,
        }
    except Exception as exc:
        return {
            "is_valid": False,
            "detected_format": "corrupt_pdf",
            "error_code": "CORRUPT_PDF",
            "error": f"PDF structure is corrupted or unreadable: {exc}",
        }


def _validate_docx_file(path: Path, header: bytes) -> dict[str, Any]:
    """Deep-validate an Office Open XML Word (.docx) file."""
    if not header.startswith(ZIP_MAGICS):
        return {
            "is_valid": False,
            "detected_format": "spoofed_or_corrupt_docx",
            "error_code": "INVALID_DOCX_MAGIC",
            "error": (
                "File has a .docx extension, but it is not a valid Word OpenXML archive. "
                "Please upload a genuine .docx or .pdf course plan."
            ),
        }
    try:
        with zipfile.ZipFile(path, "r") as zf:
            names = set(zf.namelist())
            if "word/document.xml" not in names or "[Content_Types].xml" not in names:
                return {
                    "is_valid": False,
                    "detected_format": "zip_not_docx",
                    "error_code": "NOT_A_WORD_DOCUMENT",
                    "error": (
                        "File is a ZIP archive (or non-Word Office file like .xlsx/.pptx), "
                        "not a Word .docx document. Refusing to process."
                    ),
                }
        from docx import Document as DocxDocument

        doc = DocxDocument(str(path))
        para_count = sum(1 for p in doc.paragraphs if p.text.strip())
        table_count = len(doc.tables)
        if para_count == 0 and table_count == 0:
            return {
                "is_valid": False,
                "detected_format": "empty_docx",
                "error_code": "EMPTY_WORD_DOCUMENT",
                "error": "The uploaded Word (.docx) file contains no text or tables.",
            }
        return {
            "is_valid": True,
            "detected_format": "docx",
            "paragraph_count": para_count,
            "table_count": table_count,
            "requires_pdf_conversion": True,
        }
    except zipfile.BadZipFile:
        return {
            "is_valid": False,
            "detected_format": "corrupt_docx",
            "error_code": "CORRUPT_DOCX",
            "error": "The uploaded .docx file is corrupted and cannot be opened.",
        }
    except Exception as exc:
        return {
            "is_valid": False,
            "detected_format": "corrupt_docx",
            "error_code": "DOCX_PARSE_ERROR",
            "error": f"Failed to parse .docx document: {exc}",
        }


def _validate_legacy_doc_file(path: Path, header: bytes) -> dict[str, Any]:
    """Validate legacy binary .doc (Word 97-2003 OLE2) file."""
    if not header.startswith(OLE2_MAGIC):
        return {
            "is_valid": False,
            "detected_format": "spoofed_or_corrupt_doc",
            "error_code": "INVALID_DOC_MAGIC",
            "error": (
                "File has a .doc extension, but its binary header is not a valid legacy Word (.doc) document."
            ),
        }
    lo_bin = _find_libreoffice_binary()
    if not lo_bin:
        return {
            "is_valid": False,
            "detected_format": "legacy_doc_unsupported_without_libreoffice",
            "error_code": "LEGACY_DOC_CONVERTER_MISSING",
            "error": (
                "Detected legacy binary Word (.doc) format, but LibreOffice is not installed on this machine "
                "to convert legacy .doc to PDF. Please re-save the file as .docx or .pdf and upload again."
            ),
        }
    return {
        "is_valid": True,
        "detected_format": "doc",
        "requires_pdf_conversion": True,
        "converter_available": "libreoffice",
    }


def inspect_uploaded_file(registry: FileRegistry, file_id: str) -> dict[str, Any]:
    """Inspect and strictly validate an uploaded file using extension + magic bytes + structure."""
    record = registry.get(file_id)
    if not record:
        return {
            "ok": False,
            "is_valid": False,
            "error_code": "FILE_NOT_FOUND",
            "error": f"No file registered with file_id '{file_id}'.",
        }

    path = Path(record.stored_path)
    if not path.exists():
        return {
            "ok": False,
            "is_valid": False,
            "error_code": "FILE_MISSING_ON_DISK",
            "error": f"Registered file '{record.original_filename}' no longer exists on disk.",
        }

    size_bytes = path.stat().st_size
    if size_bytes == 0:
        record.is_valid = False
        record.detected_format = "empty"
        record.validation_error = "Uploaded file is empty (0 bytes)."
        registry.update(record)
        return {
            "ok": False,
            "is_valid": False,
            "file_id": file_id,
            "filename": record.original_filename,
            "size_bytes": 0,
            "error_code": "EMPTY_FILE",
            "error": "Uploaded file is completely empty (0 bytes). Refusing to process.",
        }

    if size_bytes > registry.cfg.max_upload_bytes:
        max_mb = registry.cfg.max_upload_bytes // (1024 * 1024)
        record.is_valid = False
        record.validation_error = f"File exceeds {max_mb} MB limit."
        registry.update(record)
        return {
            "ok": False,
            "is_valid": False,
            "file_id": file_id,
            "filename": record.original_filename,
            "size_bytes": size_bytes,
            "error_code": "FILE_TOO_LARGE",
            "error": f"File size ({size_bytes:,} bytes) exceeds the {max_mb} MB safety limit.",
        }

    ext = record.claimed_extension.lower()
    if ext not in SUPPORTED_EXTENSIONS:
        record.is_valid = False
        record.detected_format = f"unsupported({ext or 'no_extension'})"
        record.validation_error = (
            f"Unsupported file format '{ext or 'none'}'. Only PDF (.pdf) and Word (.docx, .doc) are accepted."
        )
        registry.update(record)
        return {
            "ok": False,
            "is_valid": False,
            "file_id": file_id,
            "filename": record.original_filename,
            "claimed_extension": ext,
            "supported_extensions": sorted(SUPPORTED_EXTENSIONS),
            "error_code": "UNSUPPORTED_FORMAT",
            "error": record.validation_error,
        }

    with path.open("rb") as fh:
        header = fh.read(2048)

    if ext == ".pdf":
        result = _validate_pdf_file(path, header)
    elif ext == ".docx":
        result = _validate_docx_file(path, header)
    else:
        result = _validate_legacy_doc_file(path, header)

    record.is_valid = bool(result.get("is_valid"))
    record.detected_format = str(result.get("detected_format", "unknown"))
    record.validation_error = result.get("error")
    registry.update(record)

    return {
        "ok": record.is_valid,
        "file_id": file_id,
        "filename": record.original_filename,
        "size_bytes": size_bytes,
        "claimed_extension": ext,
        **result,
        "next_recommended_tool": (
            "convert_word_to_pdf"
            if result.get("requires_pdf_conversion")
            else ("extract_pdf_text" if record.is_valid else None)
        ),
    }


def _iter_docx_blocks(doc):
    """Yield Paragraph and Table objects in exact document body order."""
    from docx.oxml.table import CT_Tbl
    from docx.oxml.text.paragraph import CT_P
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    body = doc.element.body
    for child in body.iterchildren():
        if isinstance(child, CT_P):
            yield Paragraph(child, doc)
        elif isinstance(child, CT_Tbl):
            yield Table(child, doc)


def _convert_docx_to_pdf_pure_python(docx_path: Path, pdf_out_path: Path) -> None:
    """Convert .docx to a clean, structured PDF purely in Python (100% cross-platform)."""
    from docx import Document as DocxDocument
    from docx.table import Table
    from docx.text.paragraph import Paragraph
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import letter
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import inch
    from reportlab.platypus import Paragraph as RLParagraph
    from reportlab.platypus import SimpleDocTemplate, Spacer, Table as RLTable, TableStyle

    doc = DocxDocument(str(docx_path))
    styles = getSampleStyleSheet()

    title_style = ParagraphStyle(
        "DocxTitle",
        parent=styles["Heading1"],
        fontSize=16,
        leading=20,
        spaceAfter=10,
        textColor=colors.HexColor("#0f172a"),
    )
    h1_style = ParagraphStyle(
        "DocxH1",
        parent=styles["Heading1"],
        fontSize=13,
        leading=17,
        spaceBefore=10,
        spaceAfter=6,
        textColor=colors.HexColor("#1e293b"),
    )
    h2_style = ParagraphStyle(
        "DocxH2",
        parent=styles["Heading2"],
        fontSize=11,
        leading=15,
        spaceBefore=8,
        spaceAfter=4,
        textColor=colors.HexColor("#334155"),
    )
    body_style = ParagraphStyle(
        "DocxBody",
        parent=styles["BodyText"],
        fontSize=9.5,
        leading=13.5,
        spaceAfter=5,
        textColor=colors.HexColor("#111827"),
    )
    cell_style = ParagraphStyle(
        "DocxCell",
        parent=styles["BodyText"],
        fontSize=8.5,
        leading=11.5,
        textColor=colors.HexColor("#111827"),
    )
    header_cell_style = ParagraphStyle(
        "DocxHeaderCell",
        parent=cell_style,
        fontName="Helvetica-Bold",
        textColor=colors.white,
    )

    story: list[Any] = []
    usable_width = letter[0] - 1.2 * inch

    for block in _iter_docx_blocks(doc):
        if isinstance(block, Paragraph):
            text = block.text.strip()
            if not text:
                continue
            style_name = (block.style.name if block.style else "").lower()
            safe_text = xml_escape(text).replace("\n", "<br/>")
            if "title" in style_name:
                story.append(RLParagraph(safe_text, title_style))
            elif "heading 1" in style_name or style_name == "heading":
                story.append(RLParagraph(safe_text, h1_style))
            elif "heading 2" in style_name or "heading 3" in style_name:
                story.append(RLParagraph(safe_text, h2_style))
            elif "list" in style_name:
                story.append(RLParagraph(f"&bull; {safe_text}", body_style))
            else:
                story.append(RLParagraph(safe_text, body_style))
        elif isinstance(block, Table):
            rows_data: list[list[Any]] = []
            max_cols = max((len(r.cells) for r in block.rows), default=0)
            if max_cols == 0:
                continue
            for r_idx, row in enumerate(block.rows):
                row_cells = []
                for c_idx in range(max_cols):
                    cell_text = row.cells[c_idx].text.strip() if c_idx < len(row.cells) else ""
                    safe_cell = xml_escape(cell_text).replace("\n", "<br/>")
                    c_style = header_cell_style if r_idx == 0 else cell_style
                    row_cells.append(RLParagraph(safe_cell, c_style))
                rows_data.append(row_cells)

            col_width = usable_width / max_cols
            rl_table = RLTable(rows_data, colWidths=[col_width] * max_cols, repeatRows=1)
            rl_table.setStyle(
                TableStyle(
                    [
                        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1e3a8a")),
                        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f8fafc")]),
                        ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
                        ("VALIGN", (0, 0), (-1, -1), "TOP"),
                        ("LEFTPADDING", (0, 0), (-1, -1), 6),
                        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                        ("TOPPADDING", (0, 0), (-1, -1), 5),
                        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                    ]
                )
            )
            story.append(Spacer(1, 4))
            story.append(rl_table)
            story.append(Spacer(1, 8))

    if not story:
        story.append(RLParagraph("(Empty document)", body_style))

    pdf_doc = SimpleDocTemplate(
        str(pdf_out_path),
        pagesize=letter,
        leftMargin=0.6 * inch,
        rightMargin=0.6 * inch,
        topMargin=0.6 * inch,
        bottomMargin=0.6 * inch,
        title=docx_path.stem,
    )
    pdf_doc.build(story)


def _convert_via_libreoffice(word_path: Path, out_dir: Path, lo_bin: str) -> Path | None:
    """Attempt lossless LibreOffice headless conversion to PDF."""
    out_dir.mkdir(parents=True, exist_ok=True)
    cmd = [
        lo_bin,
        "--headless",
        "--nologo",
        "--nofirststartwizard",
        "--convert-to",
        "pdf",
        "--outdir",
        str(out_dir),
        str(word_path),
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60, check=False)
        expected = out_dir / f"{word_path.stem}.pdf"
        if proc.returncode == 0 and expected.exists() and expected.stat().st_size > 0:
            return expected
    except Exception:
        return None
    return None


def convert_word_to_pdf(registry: FileRegistry, file_id: str) -> dict[str, Any]:
    """Convert a validated Word (.docx/.doc) file into a PDF and register the resulting PDF."""
    inspection = inspect_uploaded_file(registry, file_id)
    if not inspection.get("is_valid"):
        return {
            "ok": False,
            "error_code": inspection.get("error_code", "INVALID_FILE"),
            "error": inspection.get("error", "File validation failed before conversion."),
        }

    detected = inspection.get("detected_format")
    if detected == "pdf":
        return {
            "ok": True,
            "already_pdf": True,
            "converted_pdf_file_id": file_id,
            "message": "File is already a valid PDF. Proceed directly to extract_pdf_text.",
        }

    if detected not in {"docx", "doc"}:
        return {
            "ok": False,
            "error_code": "NOT_A_WORD_FILE",
            "error": f"Cannot convert format '{detected}' to PDF.",
        }

    record = registry.get(file_id)
    assert record is not None
    src_path = Path(record.stored_path)
    out_dir = registry.cfg.converted_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = Path(record.original_filename).stem
    pdf_filename = f"{stem}_converted.pdf"
    temp_pdf_path = out_dir / f"tmp_{uuid.uuid4().hex[:8]}_{pdf_filename}"

    converter_used = None
    lo_bin = _find_libreoffice_binary()

    # Tier 1: LibreOffice headless if installed
    if lo_bin:
        lo_out_dir = out_dir / f"lo_{uuid.uuid4().hex[:8]}"
        lo_pdf = _convert_via_libreoffice(src_path, lo_out_dir, lo_bin)
        if lo_pdf is not None:
            shutil.move(str(lo_pdf), str(temp_pdf_path))
            shutil.rmtree(lo_out_dir, ignore_errors=True)
            converter_used = "libreoffice_headless"
        else:
            shutil.rmtree(lo_out_dir, ignore_errors=True)

    # Tier 2: Pure-Python python-docx + reportlab for .docx (always available everywhere!)
    if converter_used is None:
        if detected == "docx":
            try:
                _convert_docx_to_pdf_pure_python(src_path, temp_pdf_path)
                converter_used = "pure_python_docx_reportlab"
            except Exception as exc:
                return {
                    "ok": False,
                    "error_code": "WORD_TO_PDF_FAILED",
                    "error": f"Failed to convert .docx to PDF: {exc}",
                }
        else:
            return {
                "ok": False,
                "error_code": "LEGACY_DOC_CONVERSION_FAILED",
                "error": "LibreOffice failed to convert legacy .doc file. Please save as .docx or .pdf.",
            }

    pdf_bytes = temp_pdf_path.read_bytes()
    temp_pdf_path.unlink(missing_ok=True)

    pdf_record = registry.register_bytes(
        original_filename=pdf_filename,
        content=pdf_bytes,
        target_dir=out_dir,
        converted_from_file_id=file_id,
    )
    pdf_check = inspect_uploaded_file(registry, pdf_record.file_id)
    if not pdf_check.get("is_valid"):
        return {
            "ok": False,
            "error_code": "CONVERTED_PDF_INVALID",
            "error": f"Converted PDF failed verification: {pdf_check.get('error')}",
        }

    return {
        "ok": True,
        "source_file_id": file_id,
        "source_filename": record.original_filename,
        "converted_pdf_file_id": pdf_record.file_id,
        "converted_pdf_filename": pdf_record.original_filename,
        "converted_pdf_path": pdf_record.stored_path,
        "converter_used": converter_used,
        "page_count": pdf_check.get("page_count", 1),
        "next_recommended_tool": "extract_pdf_text",
        "message": (
            f"Successfully converted '{record.original_filename}' to PDF ('{pdf_record.original_filename}') "
            f"using {converter_used}. Now call extract_pdf_text(file_id='{pdf_record.file_id}')."
        ),
    }


def _format_table_markdown(table: list[list[str | None]]) -> str:
    """Format a pdfplumber extracted table into readable Markdown rows."""
    cleaned_rows = []
    for row in table:
        if not row:
            continue
        cells = [(cell or "").replace("\n", " ").strip() for cell in row]
        if any(cells):
            cleaned_rows.append(cells)
    if not cleaned_rows:
        return ""
    max_cols = max(len(r) for r in cleaned_rows)
    lines = []
    for idx, row in enumerate(cleaned_rows):
        padded = row + [""] * (max_cols - len(row))
        lines.append("| " + " | ".join(padded) + " |")
        if idx == 0:
            lines.append("| " + " | ".join(["---"] * max_cols) + " |")
    return "\n".join(lines)


def extract_pdf_text(registry: FileRegistry, file_id: str, max_chars: int = 45000) -> dict[str, Any]:
    """Extract structured text and tables from a validated PDF file (refuses unconverted Word files)."""
    inspection = inspect_uploaded_file(registry, file_id)
    if not inspection.get("is_valid"):
        return {
            "ok": False,
            "error_code": inspection.get("error_code", "INVALID_FILE"),
            "error": inspection.get("error", "Cannot extract text from invalid file."),
        }

    detected = inspection.get("detected_format")
    if detected in {"docx", "doc"}:
        return {
            "ok": False,
            "error_code": "WORD_MUST_BE_CONVERTED_FIRST",
            "error": (
                f"File '{file_id}' is a Word ({detected}) document. Per pipeline policy, Word files MUST be "
                f"converted to PDF first. Call convert_word_to_pdf(file_id='{file_id}') and then call "
                "extract_pdf_text on the resulting converted_pdf_file_id."
            ),
        }

    record = registry.get(file_id)
    assert record is not None
    pdf_path = Path(record.stored_path)

    pages_output: list[str] = []
    tables_found = 0
    page_count = 0

    try:
        import pdfplumber

        with pdfplumber.open(str(pdf_path)) as pdf:
            page_count = len(pdf.pages)
            for idx, page in enumerate(pdf.pages, start=1):
                page_parts = [f"--- PAGE {idx} ---"]
                text = (page.extract_text() or "").strip()
                if text:
                    page_parts.append(text)
                tables = page.extract_tables() or []
                for t_idx, tbl in enumerate(tables, start=1):
                    md_tbl = _format_table_markdown(tbl)
                    if md_tbl:
                        tables_found += 1
                        page_parts.append(f"\n[Table {t_idx} on Page {idx}]\n{md_tbl}")
                pages_output.append("\n".join(page_parts))
    except Exception:
        # Fallback to pypdf text extraction
        from pypdf import PdfReader

        reader = PdfReader(str(pdf_path))
        page_count = len(reader.pages)
        for idx, page in enumerate(reader.pages, start=1):
            text = (page.extract_text() or "").strip()
            pages_output.append(f"--- PAGE {idx} ---\n{text}")

    combined = "\n\n".join(pages_output).strip()
    meaningful_chars = len(re.sub(r"---\s*PAGE\s*\d+\s*---", "", combined).strip())

    if meaningful_chars < 30:
        return {
            "ok": True,
            "file_id": file_id,
            "filename": record.original_filename,
            "page_count": page_count,
            "tables_found": tables_found,
            "character_count": meaningful_chars,
            "is_scanned_pdf": True,
            "extracted_text": combined,
            "next_recommended_tool": "extract_scanned_pdf_with_gemini",
            "message": (
                "Very little selectable text was found in this PDF (it may be a scanned/image-only PDF). "
                f"Call extract_scanned_pdf_with_gemini(file_id='{file_id}') to read it with Gemini vision."
            ),
        }

    truncated = False
    if len(combined) > max_chars:
        combined = combined[:max_chars] + "\n\n[... TRUNCATED DUE TO LENGTH LIMIT ...]"
        truncated = True

    return {
        "ok": True,
        "file_id": file_id,
        "filename": record.original_filename,
        "page_count": page_count,
        "tables_found": tables_found,
        "character_count": meaningful_chars,
        "is_scanned_pdf": False,
        "truncated": truncated,
        "extracted_text": combined,
    }


def extract_scanned_pdf_with_gemini(
    registry: FileRegistry,
    file_id: str,
    api_key: str,
    model_name: str,
) -> dict[str, Any]:
    """Multimodal fallback for scanned/image-only PDFs using Gemini's native PDF reader."""
    from google import genai
    from google.genai import types

    inspection = inspect_uploaded_file(registry, file_id)
    if not inspection.get("is_valid") or inspection.get("detected_format") != "pdf":
        return {
            "ok": False,
            "error_code": "INVALID_PDF_FOR_VISION",
            "error": inspection.get("error", "Only valid PDF files can be read with Gemini vision."),
        }
    if not api_key:
        return {
            "ok": False,
            "error_code": "MISSING_API_KEY",
            "error": "Gemini API key is required for scanned PDF vision OCR.",
        }

    record = registry.get(file_id)
    assert record is not None
    pdf_bytes = Path(record.stored_path).read_bytes()

    try:
        client = genai.Client(api_key=api_key)
        response = client.models.generate_content(
            model=model_name,
            contents=[
                types.Part.from_bytes(data=pdf_bytes, mime_type="application/pdf"),
                (
                    "Transcribe ALL text, course codes, schedules, dates, times, topics, assignments, "
                    "quizzes, projects, exams, and tables from this PDF accurately in Markdown. "
                    "If the PDF is blank or not a course plan, clearly describe what it actually contains."
                ),
            ],
        )
        text = (response.text or "").strip()
        return {
            "ok": True,
            "file_id": file_id,
            "filename": record.original_filename,
            "extraction_method": "gemini_multimodal_pdf_ocr",
            "character_count": len(text),
            "extracted_text": text,
        }
    except Exception as exc:
        return {
            "ok": False,
            "error_code": "VISION_OCR_FAILED",
            "error": f"Gemini multimodal PDF OCR failed: {exc}",
        }
