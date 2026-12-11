"""%100 çevrimdışı çekirdek motor, düzen yeniden inşası ve FastAPI görev hattı testleri."""

from __future__ import annotations

from pathlib import Path
from typing import List

import cv2
from docx import Document
from fastapi.testclient import TestClient
import fitz
import numpy as np
import pytest

from backend.api.main import app
from backend.core.analyzer import (
    PDFInvalidPasswordError,
    PDFPasswordRequiredError,
    PageClassification,
    analyze_pdf,
    render_first_page_thumbnail,
)
from backend.core.docx_builder import (
    build_docx_from_page_ast,
    detect_and_strip_headers_footers,
    map_to_windows_font,
    merge_docx_segments,
)
from backend.core.layout_ocr import (
    BlockType,
    PageLayoutAST,
    TableAST,
    TableCellAST,
    TextBlockAST,
    TextLine,
    _join_turkish_lines,
    _xy_cut_segments,
)
from backend.core.ocr_engine import OCRWord
from backend.core.paths import get_resource_path, get_writable_dir
from backend.core.preprocessor import deskew_image, remove_shadows_and_enhance


def _create_digital_pdf(path: Path, text: str = "Merhaba Türkiye! Örnek dijital belge metni.") -> Path:
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((72, 100), text, fontsize=14)
    page.insert_text((72, 140), "İkinci satır: düzenli vektörel metin akışı doğrulaması.", fontsize=11)
    doc.save(str(path))
    doc.close()
    return path


def _create_scanned_like_pdf(path: Path) -> Path:
    img = np.full((1200, 900, 3), 255, dtype=np.uint8)
    cv2.putText(img, "TARANMIS BELGE TESTI", (120, 220), cv2.FONT_HERSHEY_SIMPLEX, 1.4, (20, 20, 20), 3)
    cv2.putText(img, "Satir 1: Yerel goruntu isleme kontrolu.", (120, 320), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (30, 30, 30), 2)
    ok, buf = cv2.imencode(".png", img)
    assert ok

    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    page.insert_image(fitz.Rect(10, 10, 585, 832), stream=buf.tobytes())
    doc.save(str(path))
    doc.close()
    return path


def _create_encrypted_pdf(path: Path, password: str = "gizli123") -> Path:
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((72, 100), "Gizli belge içeriği.", fontsize=12)
    doc.save(
        str(path),
        encryption=fitz.PDF_ENCRYPT_AES_256,
        user_pw=password,
        owner_pw="owner_secret",
    )
    doc.close()
    return path


def test_paths_resolution_and_writable_dir():
    root = get_resource_path()
    assert root.is_dir()
    writable = get_writable_dir("temp_workspace")
    assert writable.is_dir()
    probe = writable / ".pytest_write_check"
    probe.write_text("ok", encoding="utf-8")
    assert probe.read_text(encoding="utf-8") == "ok"
    probe.unlink(missing_ok=True)


def test_analyzer_classifies_digital_and_scanned_pages(tmp_path: Path):
    digital_pdf = _create_digital_pdf(tmp_path / "digital.pdf")
    d_analysis = analyze_pdf(digital_pdf)
    assert d_analysis.page_count == 1
    assert d_analysis.pages[0].classification == PageClassification.DIGITAL_SIMPLE
    assert d_analysis.needs_ocr is False

    scanned_pdf = _create_scanned_like_pdf(tmp_path / "scanned.pdf")
    s_analysis = analyze_pdf(scanned_pdf)
    assert s_analysis.page_count == 1
    assert s_analysis.pages[0].classification == PageClassification.SCANNED
    assert s_analysis.needs_ocr is True
    assert s_analysis.scanned_pages == [1]

    thumb = render_first_page_thumbnail(digital_pdf, tmp_path / "thumb.png")
    assert thumb.is_file()
    assert thumb.stat().st_size > 100


def test_analyzer_handles_encrypted_pdf_safely(tmp_path: Path):
    enc_pdf = _create_encrypted_pdf(tmp_path / "locked.pdf", password="sifre2026")
    with pytest.raises(PDFPasswordRequiredError):
        analyze_pdf(enc_pdf)

    with pytest.raises(PDFInvalidPasswordError):
        analyze_pdf(enc_pdf, password="yanlis_parola")

    ok_analysis = analyze_pdf(enc_pdf, password="sifre2026")
    assert ok_analysis.page_count == 1
    assert ok_analysis.is_encrypted is True


def test_preprocessor_deskew_and_shadow_cleanup():
    canvas = np.full((800, 1000, 3), 255, dtype=np.uint8)
    for y in range(140, 680, 55):
        cv2.line(canvas, (120, y), (860, y), (25, 25, 25), 6)

    mat = cv2.getRotationMatrix2D((500, 400), 6.0, 1.0)
    skewed = cv2.warpAffine(canvas, mat, (1000, 800), borderValue=(255, 255, 255))

    corrected, detected_angle = deskew_image(skewed)
    assert corrected.shape == skewed.shape
    assert abs(abs(detected_angle) - 6.0) < 2.2

    cleaned = remove_shadows_and_enhance(corrected)
    assert cleaned.ndim == 2
    assert cleaned.dtype == np.uint8


def test_layout_turkish_hyphenation_and_xy_cut_columns():
    ln1 = TextLine(
        words=[OCRWord("sözleş-", (50, 100, 180, 125), 0.98)],
        bbox=(50, 100, 180, 125),
        text="Bu sözleş-",
        height_px=25,
        avg_confidence=0.98,
    )
    ln2 = TextLine(
        words=[OCRWord("menin", (50, 132, 160, 157), 0.98)],
        bbox=(50, 132, 160, 157),
        text="menin şartları aşağıdadır.",
        height_px=25,
        avg_confidence=0.98,
    )
    joined = _join_turkish_lines([ln1, ln2])
    assert joined == "Bu sözleşmenin şartları aşağıdadır."

    two_col_lines: List[TextLine] = []
    for i in range(4):
        y = 100 + i * 45
        two_col_lines.append(
            TextLine(words=[], bbox=(60, y, 420, y + 26), text=f"Sol sütun satır {i+1}", height_px=26, avg_confidence=0.95)
        )
        two_col_lines.append(
            TextLine(words=[], bbox=(580, y, 940, y + 26), text=f"Sağ sütun satır {i+1}", height_px=26, avg_confidence=0.95)
        )

    segments = _xy_cut_segments(two_col_lines, region_bbox=(0, 0, 1000, 1200), median_line_h=26.0)
    col_indices = {col for col, _ in segments}
    assert len(col_indices) >= 2
    assert all("Sol sütun" in ln.text for ln in segments[0][1])
    assert all("Sağ sütun" in ln.text for ln in segments[1][1])


def test_docx_builder_font_mapping_headers_and_hybrid_merge(tmp_path: Path):
    assert map_to_windows_font("ABCDEF+Helvetica-Bold") == "Arial"
    assert map_to_windows_font("LiberationSerif") == "Times New Roman"
    assert map_to_windows_font("DejaVuSansMono") == "Courier New"

    pages: List[PageLayoutAST] = []
    for p_idx in range(2):
        pages.append(
            PageLayoutAST(
                page_index=p_idx,
                width_px=1200,
                height_px=1600,
                dpi=150,
                width_pt=595.0,
                height_pt=842.0,
                column_count=1,
                elements=[
                    TextBlockAST(BlockType.PARAGRAPH, "RESMİ RAPOR BAŞLIĞI", (100, 40, 1100, 80)),
                    TextBlockAST(BlockType.HEADING, f"Bölüm {p_idx + 1}", (100, 220, 600, 270), heading_level=1),
                    TextBlockAST(BlockType.PARAGRAPH, "Türkçe karakter testi: ç ğ ı İ ö ş ü.", (100, 320, 1050, 380)),
                    TableAST(
                        rows=2,
                        cols=2,
                        bbox=(100, 440, 1050, 620),
                        col_widths_norm=[0.5, 0.5],
                        cells=[
                            TableCellAST(0, 0, 1, 2, "Birleştirilmiş Başlık", (100, 440, 1050, 520), is_header=True),
                            TableCellAST(1, 0, 1, 1, "Değer A", (100, 520, 575, 620)),
                            TableCellAST(1, 1, 1, 1, "Değer B", (575, 520, 1050, 620)),
                        ],
                    ),
                    TextBlockAST(BlockType.PARAGRAPH, f"Sayfa {p_idx + 1} / 2", (500, 1510, 700, 1550)),
                ],
                table_count=1,
            )
        )

    hf = detect_and_strip_headers_footers(pages)
    assert hf.header_text == "RESMİ RAPOR BAŞLIĞI"
    assert hf.has_page_numbers is True

    seg1 = build_docx_from_page_ast(pages[0], tmp_path / "p1.docx", flow_mode="flowing")
    seg2 = build_docx_from_page_ast(pages[1], tmp_path / "p2.docx", flow_mode="flowing")
    merged = merge_docx_segments([seg1, seg2], tmp_path / "merged.docx", header_footer=hf)

    doc = Document(str(merged))
    all_text = "\n".join(p.text for p in doc.paragraphs)
    assert "ç ğ ı İ ö ş ü" in all_text
    assert len(doc.tables) == 2
    assert len(doc.sections) == 2
    assert "RESMİ RAPOR BAŞLIĞI" in doc.sections[0].header.paragraphs[0].text


def test_fastapi_offline_task_lifecycle_and_423_locked(tmp_path: Path):
    with TestClient(app) as client:
        h_resp = client.get("/api/health")
        assert h_resp.status_code == 200
        h_data = h_resp.json()
        assert h_data["status"] == "ok"
        assert h_data["offline_only"] is True

        start_resp = client.post("/api/tasks/start")
        assert start_resp.status_code == 200
        task_id = start_resp.json()["task_id"]

        bad_resp = client.post(
            f"/api/tasks/{task_id}/upload",
            files=[("files", ("sahte.pdf", b"NOT_A_PDF_CONTENT", "application/pdf"))],
        )
        assert bad_resp.status_code == 400

        enc_path = _create_encrypted_pdf(tmp_path / "kilitli.pdf", password="test_pw")
        with enc_path.open("rb") as f:
            lock_resp = client.post(
                f"/api/tasks/{task_id}/upload",
                files=[("files", ("kilitli.pdf", f.read(), "application/pdf"))],
            )
        assert lock_resp.status_code == 423
        file_id = lock_resp.json()["locked_files"][0]["file_id"]

        wrong_pw = client.post(
            f"/api/tasks/{task_id}/unlock",
            json={"file_id": file_id, "password": "yanlis"},
        )
        assert wrong_pw.status_code == 423

        ok_pw = client.post(
            f"/api/tasks/{task_id}/unlock",
            json={"file_id": file_id, "password": "test_pw"},
        )
        assert ok_pw.status_code == 200
        assert ok_pw.json()["file"]["needs_password"] is False

        thumb_resp = client.get(f"/api/tasks/{task_id}/thumb/{file_id}")
        assert thumb_resp.status_code == 200
        assert thumb_resp.headers["content-type"] == "image/png"

        proc_resp = client.post(
            f"/api/tasks/{task_id}/process",
            json={"mode": "no_ocr", "flow_mode": "flowing", "ocr_lang": "tur+eng"},
        )
        assert proc_resp.status_code == 200

        with client.stream("GET", f"/api/tasks/{task_id}/events") as sse:
            events_text = "".join(sse.iter_text())
        assert "event: completed" in events_text

        dl_resp = client.get(f"/api/tasks/{task_id}/download")
        assert dl_resp.status_code == 200
        assert dl_resp.content[:2] == b"PK"

        del_resp = client.delete(f"/api/tasks/{task_id}")
        assert del_resp.status_code == 200
        assert del_resp.json()["cleaned"] is True
