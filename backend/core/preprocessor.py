"""Taranmış ve bozuk kodlamalı sayfalar için 300 DPI görüntü ön işleme ve şekil kırpma modülü."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Tuple

import cv2
import fitz
import numpy as np

logger = logging.getLogger(__name__)


@dataclass
class CroppedFigure:
    """Sayfadan ayrıştırılan metin dışı görsel/mühür/logo/grafik öğesi."""

    figure_id: str
    bbox_px: Tuple[int, int, int, int]
    bbox_norm: Tuple[float, float, float, float]
    image_path: Path
    width_px: int
    height_px: int
    aspect_ratio: float


@dataclass
class PreprocessedPage:
    """Ön işleme tamamlanmış tek bir sayfanın renkli, temizlenmiş ve şekil çıktıları."""

    page_index: int
    dpi: int
    width_px: int
    height_px: int
    rotation_applied_deg: int
    skew_angle_deg: float
    color_image: np.ndarray
    ocr_image: np.ndarray
    figures: List[CroppedFigure] = field(default_factory=list)


def render_page_to_bgr(page: fitz.Page, dpi: int = 300) -> np.ndarray:
    """PyMuPDF sayfasını belirtilen DPI değerinde BGR NumPy dizisine dönüştürür."""
    zoom = float(dpi) / 72.0
    matrix = fitz.Matrix(zoom, zoom)
    pix = page.get_pixmap(matrix=matrix, alpha=False)
    try:
        rgb = np.frombuffer(pix.samples, dtype=np.uint8).reshape(
            pix.height, pix.width, pix.n
        )
        if pix.n == 4:
            bgr = cv2.cvtColor(rgb, cv2.COLOR_RGBA2BGR)
        elif pix.n == 1:
            bgr = cv2.cvtColor(rgb, cv2.COLOR_GRAY2BGR)
        else:
            bgr = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
        return bgr.copy()
    finally:
        pix = None


def _rotate_90_multiples(image: np.ndarray, angle_cw: int) -> np.ndarray:
    """Görüntüyü kayıpsız olarak saat yönünde 90° katlarıyla döndürür."""
    angle = angle_cw % 360
    if angle == 90:
        return cv2.rotate(image, cv2.ROTATE_90_CLOCKWISE)
    if angle == 180:
        return cv2.rotate(image, cv2.ROTATE_180)
    if angle == 270:
        return cv2.rotate(image, cv2.ROTATE_90_COUNTERCLOCKWISE)
    return image


def _estimate_orientation_opencv(gray: np.ndarray) -> int:
    """Tesseract OSD olmadığında projeksiyon profili varyansı ile 0° / 90° yön tahmini yapar."""
    h, w = gray.shape[:2]
    scale = min(1.0, 1000.0 / max(h, w))
    small = cv2.resize(gray, (max(1, int(w * scale)), max(1, int(h * scale))))
    _, binary = cv2.threshold(small, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)

    horiz_proj = np.sum(binary, axis=1).astype(np.float64)
    vert_proj = np.sum(binary, axis=0).astype(np.float64)

    horiz_score = float(np.var(np.diff(horiz_proj))) if horiz_proj.size > 2 else 0.0
    vert_score = float(np.var(np.diff(vert_proj))) if vert_proj.size > 2 else 0.0

    if vert_score > horiz_score * 2.4 and vert_score > 1e5:
        return 90
    return 0


def detect_and_fix_orientation(
    image: np.ndarray,
    use_tesseract_osd: bool = True,
) -> Tuple[np.ndarray, int]:
    """Otomatik sayfa yönü (0°/90°/180°/270°) tespiti yapar ve düzeltir."""
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image
    detected_rotate_cw = 0

    if use_tesseract_osd:
        try:
            import pytesseract

            osd_text = pytesseract.image_to_osd(gray, config="--psm 0")
            rot_match = re.search(r"Rotate:\s*(\d+)", osd_text)
            conf_match = re.search(r"Orientation confidence:\s*([\d.]+)", osd_text)
            if rot_match:
                rot_val = int(rot_match.group(1))
                conf_val = float(conf_match.group(1)) if conf_match else 0.0
                if rot_val in (90, 180, 270) and conf_val >= 2.0:
                    detected_rotate_cw = rot_val
                    return _rotate_90_multiples(image, detected_rotate_cw), detected_rotate_cw
                return image, 0
        except Exception as exc:
            logger.debug("Tesseract OSD atlandı, OpenCV yön tahminine geçildi: %s", exc)

    detected_rotate_cw = _estimate_orientation_opencv(gray)
    if detected_rotate_cw:
        return _rotate_90_multiples(image, detected_rotate_cw), detected_rotate_cw
    return image, 0


def _estimate_skew_angle(gray: np.ndarray, max_angle: float = 15.0) -> float:
    """Morfolojik metin satırı birleştirme ve Hough dönüşümü ile eğiklik açısını (derece) bulur."""
    h, w = gray.shape[:2]
    scale = min(1.0, 1400.0 / max(h, w))
    small = cv2.resize(gray, (max(1, int(w * scale)), max(1, int(h * scale))))

    blur = cv2.GaussianBlur(small, (3, 3), 0)
    binary = cv2.adaptiveThreshold(
        blur,
        255,
        cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
        cv2.THRESH_BINARY_INV,
        25,
        15,
    )

    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (25, 3))
    dilated = cv2.dilate(binary, kernel, iterations=1)

    contours, _ = cv2.findContours(dilated, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    angles: List[float] = []
    for cnt in contours:
        x, y, cw, ch = cv2.boundingRect(cnt)
        if cw < 40 or ch < 5 or cw < ch * 2.0:
            continue
        rect = cv2.minAreaRect(cnt)
        (_, _), (rw, rh), angle = rect
        if rw < rh:
            angle = angle + 90.0
        if angle > 45.0:
            angle -= 90.0
        elif angle < -45.0:
            angle += 90.0
        if abs(angle) <= max_angle:
            angles.append(float(angle))

    if len(angles) >= 5:
        return float(np.median(angles))

    edges = cv2.Canny(blur, 50, 150, apertureSize=3)
    lines = cv2.HoughLinesP(
        edges, 1, np.pi / 180.0, threshold=80, minLineLength=max(40, int(small.shape[1] * 0.12)), maxLineGap=15
    )
    hough_angles: List[float] = []
    if lines is not None:
        for line in lines:
            x1, y1, x2, y2 = line[0]
            if x2 == x1:
                continue
            deg = float(np.degrees(np.arctan2(y2 - y1, x2 - x1)))
            if abs(deg) <= max_angle:
                hough_angles.append(deg)

    if len(hough_angles) >= 3:
        return float(np.median(hough_angles))
    return 0.0


def deskew_image(image: np.ndarray, max_angle: float = 15.0) -> Tuple[np.ndarray, float]:
    """Sayfadaki eğikliği (skew) tespit eder ve beyaz kenar dolgusuyla düzeltir."""
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image
    angle = _estimate_skew_angle(gray, max_angle=max_angle)

    if abs(angle) < 0.25:
        return image, 0.0

    h, w = image.shape[:2]
    center = (w / 2.0, h / 2.0)
    rot_mat = cv2.getRotationMatrix2D(center, angle, 1.0)
    border_val = (255, 255, 255) if image.ndim == 3 else 255
    rotated = cv2.warpAffine(
        image,
        rot_mat,
        (w, h),
        flags=cv2.INTER_CUBIC,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=border_val,
    )
    return rotated, round(angle, 2)


def remove_shadows_and_enhance(image: np.ndarray) -> np.ndarray:
    """Tarama gölgelerini temizler, kontrastı iyileştirir ve Türkçe diakritikleri koruyarak gürültüyü azaltır."""
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image.copy()

    dilated_bg = cv2.dilate(gray, np.ones((7, 7), np.uint8))
    bg_img = cv2.medianBlur(dilated_bg, 21)
    diff_img = 255 - cv2.absdiff(gray, bg_img)
    norm_img = cv2.normalize(diff_img, None, alpha=0, beta=255, norm_type=cv2.NORM_MINMAX)

    clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
    enhanced = clahe.apply(norm_img)

    denoised = cv2.bilateralFilter(enhanced, d=5, sigmaColor=35, sigmaSpace=35)
    white_bg = np.where(denoised > 225, 255, denoised).astype(np.uint8)
    return white_bg


def _boxes_overlap_ratio(a: Tuple[int, int, int, int], b: Tuple[int, int, int, int]) -> float:
    ix1 = max(a[0], b[0])
    iy1 = max(a[1], b[1])
    ix2 = min(a[2], b[2])
    iy2 = min(a[3], b[3])
    if ix2 <= ix1 or iy2 <= iy1:
        return 0.0
    inter = (ix2 - ix1) * (iy2 - iy1)
    area_a = max(1, (a[2] - a[0]) * (a[3] - a[1]))
    area_b = max(1, (b[2] - b[0]) * (b[3] - b[1]))
    return inter / float(min(area_a, area_b))


def _is_likely_table_grid(gray_roi: np.ndarray) -> bool:
    h, w = gray_roi.shape[:2]
    if h < 40 or w < 80:
        return False
    _, inv = cv2.threshold(gray_roi, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    h_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (max(25, w // 4), 1))
    v_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (1, max(25, h // 4)))
    h_lines = cv2.morphologyEx(inv, cv2.MORPH_OPEN, h_kernel)
    v_lines = cv2.morphologyEx(inv, cv2.MORPH_OPEN, v_kernel)

    h_cnts, _ = cv2.findContours(h_lines, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    v_cnts, _ = cv2.findContours(v_lines, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    return len(h_cnts) >= 2 and len(v_cnts) >= 2


def extract_non_text_figures(
    color_image: np.ndarray,
    clean_gray: np.ndarray,
    work_dir: Path,
    page_index: int,
) -> List[CroppedFigure]:
    """Metin dışı fotoğraf, mühür, logo, grafik ve şekil bölgelerini tespit edip kayıpsız PNG olarak kırpar."""
    h, w = color_image.shape[:2]
    page_area = float(h * w)
    if page_area <= 0:
        return []

    candidate_boxes: List[Tuple[int, int, int, int]] = []

    hsv = cv2.cvtColor(color_image, cv2.COLOR_BGR2HSV)
    sat_mask = cv2.inRange(hsv, np.array([0, 48, 30]), np.array([180, 255, 245]))
    sat_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (15, 15))
    sat_closed = cv2.morphologyEx(sat_mask, cv2.MORPH_CLOSE, sat_kernel)
    sat_contours, _ = cv2.findContours(sat_closed, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)

    for cnt in sat_contours:
        x, y, cw, ch = cv2.boundingRect(cnt)
        area = cw * ch
        if area < page_area * 0.008 or area > page_area * 0.80:
            continue
        if cw < 60 or ch < 60:
            continue
        candidate_boxes.append((x, y, x + cw, y + ch))

    _, inv = cv2.threshold(clean_gray, 215, 255, cv2.THRESH_BINARY_INV)
    block_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (17, 17))
    closed = cv2.morphologyEx(inv, cv2.MORPH_CLOSE, block_kernel)
    gray_contours, _ = cv2.findContours(closed, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)

    for cnt in gray_contours:
        x, y, cw, ch = cv2.boundingRect(cnt)
        area = cw * ch
        if area < page_area * 0.025 or area > page_area * 0.78:
            continue
        if cw < 110 or ch < 90:
            continue

        roi_inv = inv[y : y + ch, x : x + cw]
        roi_gray = clean_gray[y : y + ch, x : x + cw]
        fill_ratio = float(np.count_nonzero(roi_inv)) / float(max(1, area))

        if fill_ratio < 0.34:
            continue
        if _is_likely_table_grid(roi_gray):
            continue

        row_ink = np.mean(roi_inv > 0, axis=1)
        blank_transitions = int(np.sum((row_ink[:-1] < 0.02) & (row_ink[1:] >= 0.02)))
        if blank_transitions >= 5 and fill_ratio < 0.55:
            continue

        candidate_boxes.append((x, y, x + cw, y + ch))

    merged: List[Tuple[int, int, int, int]] = []
    for box in sorted(candidate_boxes, key=lambda b: (b[2] - b[0]) * (b[3] - b[1]), reverse=True):
        was_merged = False
        for idx, existing in enumerate(merged):
            if _boxes_overlap_ratio(box, existing) >= 0.35:
                merged[idx] = (
                    min(existing[0], box[0]),
                    min(existing[1], box[1]),
                    max(existing[2], box[2]),
                    max(existing[3], box[3]),
                )
                was_merged = True
                break
        if not was_merged:
            merged.append(box)

    figures_dir = work_dir / f"figures_p{page_index + 1}"
    figures: List[CroppedFigure] = []

    for f_idx, (x1, y1, x2, y2) in enumerate(sorted(merged, key=lambda b: (b[1], b[0]))):
        pad = 6
        px1 = max(0, x1 - pad)
        py1 = max(0, y1 - pad)
        px2 = min(w, x2 + pad)
        py2 = min(h, y2 + pad)
        fw = px2 - px1
        fh = py2 - py1
        if fw < 50 or fh < 50:
            continue

        if _is_likely_table_grid(clean_gray[py1:py2, px1:px2]):
            continue

        figures_dir.mkdir(parents=True, exist_ok=True)
        fig_id = f"p{page_index + 1}_fig_{f_idx + 1}"
        out_path = figures_dir / f"{fig_id}.png"
        crop = color_image[py1:py2, px1:px2]
        cv2.imwrite(str(out_path), crop)

        figures.append(
            CroppedFigure(
                figure_id=fig_id,
                bbox_px=(px1, py1, px2, py2),
                bbox_norm=(
                    px1 / float(w),
                    py1 / float(h),
                    px2 / float(w),
                    py2 / float(h),
                ),
                image_path=out_path,
                width_px=fw,
                height_px=fh,
                aspect_ratio=round(fw / float(max(1, fh)), 4),
            )
        )

    return figures


def preprocess_page(
    page: fitz.Page,
    page_index: int,
    work_dir: Path,
    dpi: int = 300,
    use_tesseract_osd: bool = True,
) -> PreprocessedPage:
    """Taranmış veya bozuk kodlamalı bir PDF sayfası için tam ön işleme hattını çalıştırır."""
    raw_bgr = render_page_to_bgr(page, dpi=dpi)
    oriented_bgr, rot_deg = detect_and_fix_orientation(
        raw_bgr, use_tesseract_osd=use_tesseract_osd
    )
    deskewed_bgr, skew_deg = deskew_image(oriented_bgr)
    ocr_gray = remove_shadows_and_enhance(deskewed_bgr)
    figures = extract_non_text_figures(
        color_image=deskewed_bgr,
        clean_gray=ocr_gray,
        work_dir=work_dir,
        page_index=page_index,
    )

    h, w = deskewed_bgr.shape[:2]
    return PreprocessedPage(
        page_index=page_index,
        dpi=dpi,
        width_px=w,
        height_px=h,
        rotation_applied_deg=rot_deg,
        skew_angle_deg=skew_deg,
        color_image=deskewed_bgr,
        ocr_image=ocr_gray,
        figures=figures,
    )
