"""PDF sayfa sınıflandırıcısı, şifre doğrulama ve yerel PyMuPDF önizleme üreticisi."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import List, Optional, Tuple

import fitz  # PyMuPDF


class PDFPasswordRequiredError(Exception):
    """PDF dosyası şifreli ve parola verilmediğinde fırlatılır."""


class PDFInvalidPasswordError(Exception):
    """PDF için sağlanan parola hatalı olduğunda fırlatılır."""


class PDFCorruptedError(Exception):
    """PDF dosyası bozuk veya okunamaz olduğunda fırlatılır."""


class PageClassification(str, Enum):
    """Her bir PDF sayfasının yapısal sınıflandırma etiketi."""

    DIGITAL_SIMPLE = "DIGITAL_SIMPLE"
    DIGITAL_COMPLEX = "DIGITAL_COMPLEX"
    BROKEN_ENCODING = "BROKEN_ENCODING"
    SCANNED = "SCANNED"


@dataclass
class PageAnalysis:
    """Tek bir PDF sayfasının ön analiz sonuçları."""

    page_index: int
    classification: PageClassification
    width_pt: float
    height_pt: float
    is_landscape: bool
    char_count: int
    broken_char_ratio: float
    image_coverage_ratio: float
    column_count_estimate: int
    drawing_count: int
    font_names: List[str] = field(default_factory=list)
    reason: str = ""


@dataclass
class DocumentAnalysis:
    """Tüm PDF belgesi için toplu analiz özeti."""

    page_count: int
    pages: List[PageAnalysis] = field(default_factory=list)
    scanned_pages: List[int] = field(default_factory=list)
    broken_encoding_pages: List[int] = field(default_factory=list)
    complex_pages: List[int] = field(default_factory=list)
    simple_pages: List[int] = field(default_factory=list)
    needs_ocr: bool = False
    has_broken_encoding: bool = False
    is_encrypted: bool = False
    recommended_mode: str = "no_ocr"


_CID_PATTERN = re.compile(r"\(cid:\d+\)")
_VALID_TURKISH_EXTRA = set("çğıİöşüÇĞIÖŞÜâîûÂÎÛ₺€£§°–—•●▪◦“”‘’«»…")


def _is_broken_glyph(ch: str) -> bool:
    """Karakterin bozuk CMap/encoding veya anlamsız glif olup olmadığını değerlendirir."""
    code = ord(ch)
    if ch == "\ufffd":
        return True
    if code < 32 and ch not in ("\n", "\r", "\t"):
        return True
    if 0x7F <= code <= 0x9F:
        return True
    if 0xE000 <= code <= 0xF8FF or 0xF0000 <= code <= 0xFFFFD:
        return True
    if 0xFFF0 <= code <= 0xFFFF:
        return True
    return False


def _compute_broken_ratio(text: str) -> Tuple[int, float]:
    """Metindeki toplam görünür karakter sayısını ve bozuk kodlama oranını hesaplar."""
    if not text:
        return 0, 0.0

    cid_matches = _CID_PATTERN.findall(text)
    cleaned = _CID_PATTERN.sub("", text)
    non_space = [ch for ch in cleaned if not ch.isspace()]
    total_tokens = len(non_space) + len(cid_matches)
    if total_tokens == 0:
        return 0, 0.0

    broken_count = len(cid_matches) * 2
    suspicious_symbol_count = 0

    for ch in non_space:
        if _is_broken_glyph(ch):
            broken_count += 1
        elif not (ch.isalnum() or ch in _VALID_TURKISH_EXTRA or ch in ".,;:!?()[]{}-_/+*=%&@#\"'<>\\|~^`"):
            code = ord(ch)
            if code > 0x024F and not (0x2000 <= code <= 0x206F):
                suspicious_symbol_count += 1

    effective_broken = broken_count + int(suspicious_symbol_count * 0.65)
    ratio = min(1.0, effective_broken / max(1, total_tokens))
    return len(non_space), ratio


def _compute_image_coverage(page: fitz.Page) -> Tuple[float, float]:
    """Sayfadaki en büyük tekil görsel oranını ve toplam görsel alan oranını hesaplar."""
    page_rect = page.rect
    page_area = max(1.0, float(page_rect.width * page_rect.height))
    max_single_ratio = 0.0
    total_area = 0.0

    try:
        image_infos = page.get_image_info(xrefs=True)
    except Exception:
        image_infos = []

    for info in image_infos:
        bbox = info.get("bbox")
        if not bbox or len(bbox) != 4:
            continue
        img_rect = fitz.Rect(bbox) & page_rect
        if img_rect.is_empty:
            continue
        area = float(img_rect.width * img_rect.height)
        ratio = area / page_area
        if ratio > max_single_ratio:
            max_single_ratio = ratio
        total_area += area

    return min(1.0, max_single_ratio), min(1.0, total_area / page_area)


def _estimate_column_count(text_blocks: List[dict], page_width: float) -> int:
    """Metin bloklarının yatay (X) dağılımından sütun sayısını tahmin eder."""
    if page_width <= 0 or len(text_blocks) < 4:
        return 1

    narrow_spans: List[Tuple[float, float]] = []
    for block in text_blocks:
        x0, y0, x1, y1 = block["bbox"]
        w = x1 - x0
        if w <= 0 or (y1 - y0) < 6:
            continue
        if 0.08 * page_width <= w <= 0.52 * page_width:
            narrow_spans.append((x0, x1))

    if len(narrow_spans) < 4:
        return 1

    bins = 100
    occ = [0] * bins
    for x0, x1 in narrow_spans:
        b0 = max(0, min(bins - 1, int((x0 / page_width) * bins)))
        b1 = max(0, min(bins - 1, int((x1 / page_width) * bins)))
        for idx in range(b0, b1 + 1):
            occ[idx] += 1

    gutters = 0
    in_gap = False
    gap_len = 0
    left_mass = sum(occ[:45])
    right_mass = sum(occ[55:])
    if left_mass < 3 or right_mass < 3:
        return 1

    for idx in range(20, 80):
        if occ[idx] <= 1:
            if not in_gap:
                in_gap = True
                gap_len = 1
            else:
                gap_len += 1
        else:
            if in_gap and gap_len >= 2:
                gutters += 1
            in_gap = False
            gap_len = 0

    if in_gap and gap_len >= 2:
        gutters += 1

    return min(4, max(1, gutters + 1))


def analyze_page(page: fitz.Page, page_index: int) -> PageAnalysis:
    """Tek bir PDF sayfasını analiz edip dört sınıftan biriyle etiketler."""
    rect = page.rect
    width_pt = float(rect.width)
    height_pt = float(rect.height)
    is_landscape = width_pt > height_pt

    text_dict = page.get_text("dict")
    raw_blocks = text_dict.get("blocks", [])
    text_blocks = [b for b in raw_blocks if b.get("type") == 0]

    extracted_chunks: List[str] = []
    fonts: set[str] = set()
    for block in text_blocks:
        for line in block.get("lines", []):
            line_parts: List[str] = []
            for span in line.get("spans", []):
                span_text = span.get("text", "")
                if span_text:
                    line_parts.append(span_text)
                font_name = span.get("font")
                if font_name:
                    fonts.add(str(font_name))
            if line_parts:
                extracted_chunks.append("".join(line_parts))

    full_text = "\n".join(extracted_chunks)
    char_count, broken_ratio = _compute_broken_ratio(full_text)
    max_single_img_ratio, total_img_ratio = _compute_image_coverage(page)

    try:
        drawings = page.get_drawings()
        drawing_count = len(drawings)
    except Exception:
        drawing_count = 0

    col_estimate = _estimate_column_count(text_blocks, width_pt)

    if char_count < 20 and (max_single_img_ratio >= 0.35 or total_img_ratio >= 0.50 or drawing_count < 10):
        return PageAnalysis(
            page_index=page_index,
            classification=PageClassification.SCANNED,
            width_pt=width_pt,
            height_pt=height_pt,
            is_landscape=is_landscape,
            char_count=char_count,
            broken_char_ratio=broken_ratio,
            image_coverage_ratio=max(max_single_img_ratio, total_img_ratio),
            column_count_estimate=1,
            drawing_count=drawing_count,
            font_names=sorted(fonts),
            reason="Seçilebilir metin katmanı bulunamadı veya yetersiz.",
        )

    if max_single_img_ratio >= 0.85 and char_count < 120:
        return PageAnalysis(
            page_index=page_index,
            classification=PageClassification.SCANNED,
            width_pt=width_pt,
            height_pt=height_pt,
            is_landscape=is_landscape,
            char_count=char_count,
            broken_char_ratio=broken_ratio,
            image_coverage_ratio=max_single_img_ratio,
            column_count_estimate=1,
            drawing_count=drawing_count,
            font_names=sorted(fonts),
            reason="Sayfa alanının %85'inden fazlası tek bir raster görselden oluşuyor.",
        )

    if char_count >= 15 and broken_ratio >= 0.12:
        return PageAnalysis(
            page_index=page_index,
            classification=PageClassification.BROKEN_ENCODING,
            width_pt=width_pt,
            height_pt=height_pt,
            is_landscape=is_landscape,
            char_count=char_count,
            broken_char_ratio=round(broken_ratio, 4),
            image_coverage_ratio=round(total_img_ratio, 4),
            column_count_estimate=col_estimate,
            drawing_count=drawing_count,
            font_names=sorted(fonts),
            reason=f"Bozuk font/CMap kodlaması tespit edildi (bozuk oran: %{broken_ratio * 100:.1f}).",
        )

    is_complex = (
        col_estimate >= 2
        or drawing_count >= 45
        or (total_img_ratio >= 0.25 and char_count >= 40)
        or len(text_blocks) >= 28
    )
    if is_complex:
        return PageAnalysis(
            page_index=page_index,
            classification=PageClassification.DIGITAL_COMPLEX,
            width_pt=width_pt,
            height_pt=height_pt,
            is_landscape=is_landscape,
            char_count=char_count,
            broken_char_ratio=round(broken_ratio, 4),
            image_coverage_ratio=round(total_img_ratio, 4),
            column_count_estimate=col_estimate,
            drawing_count=drawing_count,
            font_names=sorted(fonts),
            reason="Çoklu sütun, yoğun tablo çizgisi veya karma görsel-metin düzeni.",
        )

    return PageAnalysis(
        page_index=page_index,
        classification=PageClassification.DIGITAL_SIMPLE,
        width_pt=width_pt,
        height_pt=height_pt,
        is_landscape=is_landscape,
        char_count=char_count,
        broken_char_ratio=round(broken_ratio, 4),
        image_coverage_ratio=round(total_img_ratio, 4),
        column_count_estimate=1,
        drawing_count=drawing_count,
        font_names=sorted(fonts),
        reason="Temiz vektörel dijital metin akışı.",
    )


def _open_pdf_safely(
    pdf_path: Path,
    password: Optional[str] = None,
) -> Tuple[fitz.Document, bool]:
    """PDF belgesini açar; şifreleme durumunu doğrulamadan önce yakalar."""
    try:
        doc = fitz.open(str(pdf_path))
    except Exception as exc:
        raise PDFCorruptedError(f"PDF dosyası açılamadı veya bozuk: {exc}") from exc

    is_encrypted = bool(doc.is_encrypted)
    if doc.needs_pass:
        if not password:
            doc.close()
            raise PDFPasswordRequiredError("Bu PDF dosyası parola ile korunmaktadır.")
        auth_ok = doc.authenticate(password)
        if not auth_ok:
            doc.close()
            raise PDFInvalidPasswordError("Girilen PDF parolası hatalı.")

    if doc.page_count == 0:
        doc.close()
        raise PDFCorruptedError("PDF dosyası hiç sayfa içermiyor.")

    return doc, is_encrypted


def open_pdf_safely(pdf_path: Path, password: Optional[str] = None) -> fitz.Document:
    """PDF belgesini açar ve şifreleme durumunu güvenli biçimde doğrular."""
    doc, _ = _open_pdf_safely(pdf_path, password=password)
    return doc


def analyze_pdf(pdf_path: Path, password: Optional[str] = None) -> DocumentAnalysis:
    """Bir PDF belgesinin tüm sayfalarını analiz eder ve önerilen dönüştürme modunu döner."""
    doc, is_encrypted = _open_pdf_safely(pdf_path, password=password)
    try:
        pages: List[PageAnalysis] = []
        scanned_pages: List[int] = []
        broken_pages: List[int] = []
        complex_pages: List[int] = []
        simple_pages: List[int] = []

        for idx in range(doc.page_count):
            page = doc.load_page(idx)
            analysis = analyze_page(page, idx)
            pages.append(analysis)

            if analysis.classification == PageClassification.SCANNED:
                scanned_pages.append(idx + 1)
            elif analysis.classification == PageClassification.BROKEN_ENCODING:
                broken_pages.append(idx + 1)
            elif analysis.classification == PageClassification.DIGITAL_COMPLEX:
                complex_pages.append(idx + 1)
            else:
                simple_pages.append(idx + 1)

        needs_ocr = bool(scanned_pages or broken_pages)
        recommended_mode = "local_ocr_accurate" if needs_ocr else "no_ocr"

        return DocumentAnalysis(
            page_count=doc.page_count,
            pages=pages,
            scanned_pages=scanned_pages,
            broken_encoding_pages=broken_pages,
            complex_pages=complex_pages,
            simple_pages=simple_pages,
            needs_ocr=needs_ocr,
            has_broken_encoding=bool(broken_pages),
            is_encrypted=is_encrypted,
            recommended_mode=recommended_mode,
        )
    finally:
        doc.close()


def render_first_page_thumbnail(
    pdf_path: Path,
    output_path: Path,
    password: Optional[str] = None,
    max_width: int = 360,
) -> Path:
    """Harici istemci kütüphanesi kullanmadan 1. sayfanın yerel PNG önizlemesini üretir."""
    doc = open_pdf_safely(pdf_path, password=password)
    pix = None
    try:
        page = doc.load_page(0)
        rect = page.rect
        scale = max(0.25, min(2.0, float(max_width) / max(1.0, float(rect.width))))
        matrix = fitz.Matrix(scale, scale)
        pix = page.get_pixmap(matrix=matrix, alpha=False)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        pix.save(str(output_path))
        return output_path
    finally:
        pix = None
        doc.close()
