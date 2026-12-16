"""Tests for strict file validation, magic-byte security checks, Word->PDF conversion, and PDF ingestion."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

from pypdf import PdfWriter

from services.config import AppConfig
from services.demos_generator import (
    generate_1min_demo_docx,
    generate_1min_demo_pdf,
    generate_edge_case_files,
)
from services.documents import (
    FileRegistry,
    convert_word_to_pdf,
    extract_pdf_text,
    inspect_uploaded_file,
)


def _make_cfg(tmp_path: Path) -> AppConfig:
    cfg = AppConfig(project_root=tmp_path)
    cfg.ensure_directories()
    return cfg


def test_rejects_unsupported_extension(tmp_path: Path):
    cfg = _make_cfg(tmp_path)
    reg = FileRegistry(cfg)
    rec = reg.register_bytes("notes.txt", b"Assignment 1 due tomorrow")
    res = inspect_uploaded_file(reg, rec.file_id)
    assert res["ok"] is False
    assert res["is_valid"] is False
    assert res["error_code"] == "UNSUPPORTED_FORMAT"


def test_rejects_spoofed_pdf_magic_bytes(tmp_path: Path):
    cfg = _make_cfg(tmp_path)
    reg = FileRegistry(cfg)
    rec = reg.register_bytes("fake_syllabus.pdf", b"This is plain text disguised as a PDF")
    res = inspect_uploaded_file(reg, rec.file_id)
    assert res["ok"] is False
    assert res["error_code"] == "INVALID_PDF_MAGIC"


def test_rejects_zip_disguised_as_docx(tmp_path: Path):
    cfg = _make_cfg(tmp_path)
    reg = FileRegistry(cfg)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("random.txt", "not a word doc")
    rec = reg.register_bytes("fake_word.docx", buf.getvalue())
    res = inspect_uploaded_file(reg, rec.file_id)
    assert res["ok"] is False
    assert res["error_code"] == "NOT_A_WORD_DOCUMENT"


def test_rejects_empty_file(tmp_path: Path):
    cfg = _make_cfg(tmp_path)
    reg = FileRegistry(cfg)
    rec = reg.register_bytes("empty.pdf", b"")
    res = inspect_uploaded_file(reg, rec.file_id)
    assert res["ok"] is False
    assert res["error_code"] == "EMPTY_FILE"


def test_rejects_encrypted_pdf(tmp_path: Path):
    cfg = _make_cfg(tmp_path)
    reg = FileRegistry(cfg)
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    writer.encrypt("secret123")
    buf = io.BytesIO()
    writer.write(buf)

    rec = reg.register_bytes("locked.pdf", buf.getvalue())
    res = inspect_uploaded_file(reg, rec.file_id)
    assert res["ok"] is False
    assert res["error_code"] == "ENCRYPTED_PDF"


def test_word_must_be_converted_to_pdf_before_extraction(tmp_path: Path):
    cfg = _make_cfg(tmp_path)
    reg = FileRegistry(cfg)
    docx_path = generate_1min_demo_docx(tmp_path / "sample.docx")
    rec = reg.register_existing_file(docx_path)

    insp = inspect_uploaded_file(reg, rec.file_id)
    assert insp["is_valid"] is True
    assert insp["detected_format"] == "docx"
    assert insp["requires_pdf_conversion"] is True

    direct = extract_pdf_text(reg, rec.file_id)
    assert direct["ok"] is False
    assert direct["error_code"] == "WORD_MUST_BE_CONVERTED_FIRST"

    conv = convert_word_to_pdf(reg, rec.file_id)
    assert conv["ok"] is True
    pdf_fid = conv["converted_pdf_file_id"]
    assert pdf_fid != rec.file_id
    assert Path(conv["converted_pdf_path"]).exists()

    ext = extract_pdf_text(reg, pdf_fid)
    assert ext["ok"] is True
    assert ext["is_scanned_pdf"] is False
    assert "SE-305" in ext["extracted_text"]
    assert "Final Exam" in ext["extracted_text"]


def test_1min_demo_pdf_validation_and_extraction(tmp_path: Path):
    cfg = _make_cfg(tmp_path)
    reg = FileRegistry(cfg)
    pdf_path = generate_1min_demo_pdf(tmp_path / "demo_1min.pdf")
    rec = reg.register_existing_file(pdf_path)

    insp = inspect_uploaded_file(reg, rec.file_id)
    assert insp["is_valid"] is True
    assert insp["detected_format"] == "pdf"

    ext = extract_pdf_text(reg, rec.file_id)
    assert ext["ok"] is True
    assert "CS-401" in ext["extracted_text"]
    assert "T+0:00" in ext["extracted_text"]
    assert ext["tables_found"] >= 1
    lowered = ext["extracted_text"].lower()
    for forbidden in ("ai agent", "email reminder", "google calendar", "convert to pdf"):
        assert forbidden not in lowered, f"Demo PDF should not contain AI hint '{forbidden}'"


def test_edge_case_files_generated_correctly(tmp_path: Path):
    cfg = _make_cfg(tmp_path)
    reg = FileRegistry(cfg)
    files = generate_edge_case_files(tmp_path / "edges")

    rec_valid_pdf = reg.register_existing_file(files["invalid_not_a_course_plan.pdf"])
    assert inspect_uploaded_file(reg, rec_valid_pdf.file_id)["is_valid"] is True

    rec_spoof = reg.register_existing_file(files["fake_spoofed_extension.pdf"])
    assert inspect_uploaded_file(reg, rec_spoof.file_id)["error_code"] == "INVALID_PDF_MAGIC"

    rec_txt = reg.register_existing_file(files["unsupported_notes.txt"])
    assert inspect_uploaded_file(reg, rec_txt.file_id)["error_code"] == "UNSUPPORTED_FORMAT"
