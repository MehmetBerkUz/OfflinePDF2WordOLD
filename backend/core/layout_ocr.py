"""Taranmış sayfalar için yerel düzen yeniden inşası (XY-Cut çoklu sütun, tablo algılama, paragraf/liste/başlık AST)."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import List, Optional, Sequence, Tuple, Union

import cv2
import numpy as np

from backend.core.ocr_engine import OCREngineBase, OCRWord
from backend.core.preprocessor import CroppedFigure, PreprocessedPage

logger = logging.getLogger(__name__)


class BlockType(str, Enum):
    """Sayfa yapısal ağacındaki (Layout AST) blok türleri."""

    HEADING = "heading"
    PARAGRAPH = "paragraph"
    LIST_ITEM = "list_item"
    TABLE = "table"
    FIGURE = "figure"


@dataclass
class TextLine:
    """Görsel olarak aynı satırda bulunan kelimeler grubu."""

    words: List[OCRWord]
    bbox: Tuple[int, int, int, int]
    text: str
    height_px: int
    avg_confidence: float
    is_bold: bool = False


@dataclass
class TableCellAST:
    """Algılanmış bir tablo hücresinin konum, birleştirme (span) ve metin bilgisi."""

    row: int
    col: int
    rowspan: int
    colspan: int
    text: str
    bbox: Tuple[int, int, int, int]
    is_header: bool = False


@dataclass
class TableAST:
    """Satır/sütun birleştirmeleri çıkarılmış gerçek tablo yapısı."""

    rows: int
    cols: int
    cells: List[TableCellAST]
    bbox: Tuple[int, int, int, int]
    col_widths_norm: List[float]
    borderless: bool = False
    block_type: BlockType = BlockType.TABLE


@dataclass
class TextBlockAST:
    """Başlık, akışkan paragraf veya liste öğesi bloğu."""

    block_type: BlockType
    text: str
    bbox: Tuple[int, int, int, int]
    heading_level: int = 0
    list_marker: Optional[str] = None
    is_ordered_list: bool = False
    font_size_pt: float = 11.0
    is_bold: bool = False
    alignment: str = "left"
    indent_left_norm: float = 0.0
    column_index: int = 0


@dataclass
class FigureBlockAST:
    """Sayfadaki konumuna göre yerleştirilecek kırpılmış görsel öğesi."""

    figure: CroppedFigure
    bbox: Tuple[int, int, int, int]
    column_index: int = 0
    block_type: BlockType = BlockType.FIGURE


LayoutElement = Union[TextBlockAST, TableAST, FigureBlockAST]


@dataclass
class PageLayoutAST:
    """Bir sayfanın okuma sırasına dizilmiş tam yapısal ağacı."""

    page_index: int
    width_px: int
    height_px: int
    dpi: int
    width_pt: float
    height_pt: float
    column_count: int
    elements: List[LayoutElement] = field(default_factory=list)
    table_count: int = 0
    figure_count: int = 0
    engine_used: str = ""


_ORDERED_LIST_RE = re.compile(
    r"^\s*(?:(\d{1,3}[\.\)])|([a-zçğıöşüA-ZÇĞIİÖŞÜ][\.\)])|([ivxlcdmIVXLCDM]{1,5}[\.\)]))\s+(.+)$"
)
_UNORDERED_LIST_RE = re.compile(r"^\s*([•●▪◦■□\-\–\—\*])\s+(.+)$")
_TURKISH_LOWER_START_RE = re.compile(r"^[a-zçğıöşü]")


def _bbox_center(bbox: Tuple[int, int, int, int]) -> Tuple[float, float]:
    return ((bbox[0] + bbox[2]) / 2.0, (bbox[1] + bbox[3]) / 2.0)


def _point_in_bbox(px: float, py: float, bbox: Tuple[int, int, int, int], margin: int = 4) -> bool:
    return (bbox[0] - margin) <= px <= (bbox[2] + margin) and (bbox[1] - margin) <= py <= (bbox[3] + margin)


def _bbox_overlap_fraction(inner: Tuple[int, int, int, int], outer: Tuple[int, int, int, int]) -> float:
    ix1 = max(inner[0], outer[0])
    iy1 = max(inner[1], outer[1])
    ix2 = min(inner[2], outer[2])
    iy2 = min(inner[3], outer[3])
    if ix2 <= ix1 or iy2 <= iy1:
        return 0.0
    inter = (ix2 - ix1) * (iy2 - iy1)
    inner_area = max(1, (inner[2] - inner[0]) * (inner[3] - inner[1]))
    return inter / float(inner_area)


def _detect_tables_img2table(
    ocr_image: np.ndarray,
    work_dir: Path,
    page_index: int,
    words: List[OCRWord],
    engine: OCREngineBase,
    lang: str,
) -> List[TableAST]:
    """`img2table` kullanarak çizgili ve çizgisiz tabloları (rowspan/colspan dahil) algılar."""
    tables: List[TableAST] = []
    h, w = ocr_image.shape[:2]
    tmp_path = work_dir / f"table_probe_p{page_index + 1}.png"
    try:
        from img2table.document import Image as Img2TableImage

        cv2.imwrite(str(tmp_path), ocr_image)
        doc = Img2TableImage(src=str(tmp_path), detect_rotation=False)
        extracted = doc.extract_tables(
            ocr=None,
            implicit_rows=True,
            borderless_tables=True,
            min_confidence=45,
        )
    except Exception as exc:
        logger.debug("img2table sayfa %d üzerinde atlandı: %s", page_index + 1, exc)
        extracted = []
    finally:
        tmp_path.unlink(missing_ok=True)

    for tbl in extracted or []:
        content = getattr(tbl, "content", None)
        if not content:
            continue

        row_indices = sorted(content.keys())
        n_rows = len(row_indices)
        n_cols = max((len(content[r]) for r in row_indices), default=0)
        if n_rows < 2 or n_cols < 2:
            continue

        tb = tbl.bbox
        tbl_bbox = (
            max(0, int(tb.x1)),
            max(0, int(tb.y1)),
            min(w, int(tb.x2)),
            min(h, int(tb.y2)),
        )
        tbl_w = max(1, tbl_bbox[2] - tbl_bbox[0])
        tbl_h = max(1, tbl_bbox[3] - tbl_bbox[1])
        if tbl_w < 80 or tbl_h < 40:
            continue

        cell_grid_coords: dict[Tuple[int, int, int, int], List[Tuple[int, int]]] = {}
        col_x_bounds: List[Tuple[int, int]] = [(tbl_bbox[2], tbl_bbox[0])] * n_cols

        for r_pos, r_key in enumerate(row_indices):
            row_cells = content[r_key]
            for c_pos, cell in enumerate(row_cells):
                cb = cell.bbox
                c_bbox = (
                    max(0, int(cb.x1)),
                    max(0, int(cb.y1)),
                    min(w, int(cb.x2)),
                    min(h, int(cb.y2)),
                )
                cell_grid_coords.setdefault(c_bbox, []).append((r_pos, c_pos))
                if c_pos < n_cols:
                    prev_min, prev_max = col_x_bounds[c_pos]
                    col_x_bounds[c_pos] = (min(prev_min, c_bbox[0]), max(prev_max, c_bbox[2]))

        ast_cells: List[TableCellAST] = []
        for c_bbox, coords in cell_grid_coords.items():
            min_r = min(r for r, _ in coords)
            max_r = max(r for r, _ in coords)
            min_c = min(c for _, c in coords)
            max_c = max(c for _, c in coords)
            rowspan = max_r - min_r + 1
            colspan = max_c - min_c + 1

            cell_text = _extract_text_for_cell(c_bbox, words, ocr_image, engine, lang)
            ast_cells.append(
                TableCellAST(
                    row=min_r,
                    col=min_c,
                    rowspan=rowspan,
                    colspan=colspan,
                    text=cell_text,
                    bbox=c_bbox,
                    is_header=(min_r == 0),
                )
            )

        raw_widths = [max(10, mx - mn) if mx > mn else (tbl_w // n_cols) for mn, mx in col_x_bounds]
        sum_w = float(max(1, sum(raw_widths)))
        col_widths_norm = [round(rw / sum_w, 4) for rw in raw_widths]

        non_empty_cells = sum(1 for c in ast_cells if c.text.strip())
        if non_empty_cells < 2:
            continue

        tables.append(
            TableAST(
                rows=n_rows,
                cols=n_cols,
                cells=sorted(ast_cells, key=lambda c: (c.row, c.col)),
                bbox=tbl_bbox,
                col_widths_norm=col_widths_norm,
                borderless=bool(getattr(tbl, "borderless", False)),
            )
        )

    return tables


def _detect_tables_opencv_fallback(
    ocr_image: np.ndarray,
    words: List[OCRWord],
    engine: OCREngineBase,
    lang: str,
    existing_bboxes: List[Tuple[int, int, int, int]],
) -> List[TableAST]:
    """`img2table` yakalayamadığında OpenCV yatay/dikey çizgi kesişimleriyle çizgili tabloları çıkarır."""
    h, w = ocr_image.shape[:2]
    _, inv = cv2.threshold(ocr_image, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)

    h_len = max(30, w // 22)
    v_len = max(30, h // 28)
    h_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (h_len, 1))
    v_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (1, v_len))

    h_lines = cv2.morphologyEx(inv, cv2.MORPH_OPEN, h_kernel, iterations=1)
    v_lines = cv2.morphologyEx(inv, cv2.MORPH_OPEN, v_kernel, iterations=1)

    grid = cv2.add(h_lines, v_lines)
    grid = cv2.dilate(grid, cv2.getStructuringElement(cv2.MORPH_RECT, (3, 3)), iterations=1)
    contours, _ = cv2.findContours(grid, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)

    tables: List[TableAST] = []
    for cnt in contours:
        x, y, cw, ch = cv2.boundingRect(cnt)
        if cw < 120 or ch < 60:
            continue
        tb = (x, y, x + cw, y + ch)
        if any(_bbox_overlap_fraction(tb, ex) > 0.45 for ex in existing_bboxes):
            continue

        roi_h = h_lines[y : y + ch, x : x + cw]
        roi_v = v_lines[y : y + ch, x : x + cw]

        ys = _extract_line_positions(roi_h, axis=1, min_span=int(cw * 0.35), offset=y)
        xs = _extract_line_positions(roi_v, axis=0, min_span=int(ch * 0.35), offset=x)

        if len(ys) < 3 or len(xs) < 3:
            continue

        n_rows = len(ys) - 1
        n_cols = len(xs) - 1
        ast_cells: List[TableCellAST] = []
        for r in range(n_rows):
            for c in range(n_cols):
                c_bbox = (xs[c], ys[r], xs[c + 1], ys[r + 1])
                txt = _extract_text_for_cell(c_bbox, words, ocr_image, engine, lang)
                ast_cells.append(
                    TableCellAST(
                        row=r,
                        col=c,
                        rowspan=1,
                        colspan=1,
                        text=txt,
                        bbox=c_bbox,
                        is_header=(r == 0),
                    )
                )

        if sum(1 for cell in ast_cells if cell.text.strip()) < 2:
            continue

        col_w = [max(1, xs[i + 1] - xs[i]) for i in range(n_cols)]
        tot_w = float(max(1, sum(col_w)))
        tables.append(
            TableAST(
                rows=n_rows,
                cols=n_cols,
                cells=ast_cells,
                bbox=tb,
                col_widths_norm=[round(cw_i / tot_w, 4) for cw_i in col_w],
                borderless=False,
            )
        )

    return tables


def _extract_line_positions(line_mask: np.ndarray, axis: int, min_span: int, offset: int) -> List[int]:
    proj = np.count_nonzero(line_mask, axis=axis)
    indices = np.where(proj >= min_span)[0]
    if indices.size == 0:
        return []
    groups: List[List[int]] = [[int(indices[0])]]
    for idx in indices[1:]:
        if int(idx) - groups[-1][-1] <= 8:
            groups[-1].append(int(idx))
        else:
            groups.append([int(idx)])
    return [offset + int(round(sum(g) / len(g))) for g in groups]


def _extract_text_for_cell(
    cell_bbox: Tuple[int, int, int, int],
    words: List[OCRWord],
    ocr_image: np.ndarray,
    engine: OCREngineBase,
    lang: str,
) -> str:
    inside: List[OCRWord] = []
    for word in words:
        cx, cy = _bbox_center(word.bbox)
        if _point_in_bbox(cx, cy, cell_bbox, margin=2):
            inside.append(word)

    if inside:
        lines = group_words_into_lines(inside, ocr_image=None)
        return "\n".join(ln.text for ln in lines).strip()

    x1, y1, x2, y2 = cell_bbox
    pad = 3
    ix1, iy1 = min(ocr_image.shape[1] - 1, x1 + pad), min(ocr_image.shape[0] - 1, y1 + pad)
    ix2, iy2 = max(ix1 + 1, x2 - pad), max(iy1 + 1, y2 - pad)
    if (ix2 - ix1) < 12 or (iy2 - iy1) < 10:
        return ""
    roi = ocr_image[iy1:iy2, ix1:ix2]
    if float(np.mean(roi < 200)) < 0.008:
        return ""
    return engine.recognize_region_text(roi, lang=lang)


def _estimate_line_bold(bbox: Tuple[int, int, int, int], ocr_image: Optional[np.ndarray]) -> bool:
    if ocr_image is None:
        return False
    h, w = ocr_image.shape[:2]
    x1, y1 = max(0, bbox[0]), max(0, bbox[1])
    x2, y2 = min(w, bbox[2]), min(h, bbox[3])
    if x2 - x1 < 10 or y2 - y1 < 8:
        return False
    roi = ocr_image[y1:y2, x1:x2]
    ink_ratio = float(np.mean(roi < 175))
    return ink_ratio >= 0.34


def group_words_into_lines(
    words: Sequence[OCRWord],
    ocr_image: Optional[np.ndarray] = None,
) -> List[TextLine]:
    if not words:
        return []

    sorted_words = sorted(words, key=lambda w: ((w.bbox[1] + w.bbox[3]) / 2.0, w.bbox[0]))
    raw_lines: List[List[OCRWord]] = []

    for word in sorted_words:
        wy1, wy2 = word.bbox[1], word.bbox[3]
        wh = max(1, wy2 - wy1)
        wcy = (wy1 + wy2) / 2.0

        best_idx = -1
        best_dist = 1e9
        for idx, line_words in enumerate(raw_lines):
            ly1 = min(w.bbox[1] for w in line_words)
            ly2 = max(w.bbox[3] for w in line_words)
            lh = max(1, ly2 - ly1)
            lcy = (ly1 + ly2) / 2.0

            v_overlap = min(wy2, ly2) - max(wy1, ly1)
            overlap_ratio = v_overlap / float(min(wh, lh))
            center_dist = abs(wcy - lcy)

            if overlap_ratio >= 0.42 or center_dist <= max(wh, lh) * 0.45:
                if center_dist < best_dist:
                    best_dist = center_dist
                    best_idx = idx

        if best_idx >= 0:
            raw_lines[best_idx].append(word)
        else:
            raw_lines.append([word])

    lines: List[TextLine] = []
    for l_words in raw_lines:
        l_words.sort(key=lambda w: w.bbox[0])
        x1 = min(w.bbox[0] for w in l_words)
        y1 = min(w.bbox[1] for w in l_words)
        x2 = max(w.bbox[2] for w in l_words)
        y2 = max(w.bbox[3] for w in l_words)
        bbox = (x1, y1, x2, y2)
        text = " ".join(w.text for w in l_words if w.text).strip()
        avg_conf = sum(w.confidence for w in l_words) / float(max(1, len(l_words)))
        lines.append(
            TextLine(
                words=l_words,
                bbox=bbox,
                text=text,
                height_px=max(1, y2 - y1),
                avg_confidence=avg_conf,
                is_bold=_estimate_line_bold(bbox, ocr_image),
            )
        )

    lines.sort(key=lambda ln: (ln.bbox[1], ln.bbox[0]))
    return lines


def _xy_cut_segments(
    lines: List[TextLine],
    region_bbox: Tuple[int, int, int, int],
    median_line_h: float,
    depth: int = 0,
) -> List[Tuple[int, List[TextLine]]]:
    """Özyinelemeli XY-Cut algoritmasıyla çoklu sütunları ve tam genişlikli bantları doğru okuma sırasına ayırır."""
    if not lines or depth >= 4:
        return [(0, sorted(lines, key=lambda ln: (ln.bbox[1], ln.bbox[0])))]

    rx1, ry1, rx2, ry2 = region_bbox
    rw = max(1, rx2 - rx1)
    min_gutter_w = max(int(rw * 0.025), int(median_line_h * 1.45), 18)

    if len(lines) >= 4:
        sorted_y = sorted(lines, key=lambda ln: ln.bbox[1])
        wide_flags = [(ln.bbox[2] - ln.bbox[0]) > rw * 0.62 for ln in sorted_y]
        for idx in range(1, len(sorted_y)):
            if wide_flags[idx - 1] != wide_flags[idx]:
                gap_y = sorted_y[idx].bbox[1] - max(l.bbox[3] for l in sorted_y[:idx])
                if gap_y >= median_line_h * 0.55:
                    top_lines = sorted_y[:idx]
                    bot_lines = sorted_y[idx:]
                    split_y = sorted_y[idx].bbox[1]
                    top_res = _xy_cut_segments(top_lines, (rx1, ry1, rx2, split_y), median_line_h, depth + 1)
                    bot_res = _xy_cut_segments(bot_lines, (rx1, split_y, rx2, ry2), median_line_h, depth + 1)
                    return top_res + bot_res

    if len(lines) >= 4 and rw >= 300:
        occ = np.zeros(rw, dtype=np.int32)
        for ln in lines:
            lx1 = max(0, ln.bbox[0] - rx1)
            lx2 = min(rw, ln.bbox[2] - rx1)
            if lx2 > lx1:
                occ[lx1:lx2] += 1

        start_x = int(rw * 0.15)
        end_x = int(rw * 0.85)
        best_gap: Optional[Tuple[int, int]] = None
        cur_start: Optional[int] = None

        for x in range(start_x, end_x):
            if occ[x] == 0:
                if cur_start is None:
                    cur_start = x
            else:
                if cur_start is not None:
                    if (x - cur_start) >= min_gutter_w:
                        if best_gap is None or (x - cur_start) > (best_gap[1] - best_gap[0]):
                            best_gap = (cur_start, x)
                    cur_start = None
        if cur_start is not None and (end_x - cur_start) >= min_gutter_w:
            if best_gap is None or (end_x - cur_start) > (best_gap[1] - best_gap[0]):
                best_gap = (cur_start, end_x)

        if best_gap is not None:
            split_x = rx1 + (best_gap[0] + best_gap[1]) // 2
            left_lines = [ln for ln in lines if (ln.bbox[0] + ln.bbox[2]) / 2.0 < split_x]
            right_lines = [ln for ln in lines if (ln.bbox[0] + ln.bbox[2]) / 2.0 >= split_x]

            if len(left_lines) >= 2 and len(right_lines) >= 2:
                left_segs = _xy_cut_segments(left_lines, (rx1, ry1, split_x, ry2), median_line_h, depth + 1)
                right_segs = _xy_cut_segments(right_lines, (split_x, ry1, rx2, ry2), median_line_h, depth + 1)
                max_left_col = max((c for c, _ in left_segs), default=0)
                reindexed_right = [(c + max_left_col + 1, seg) for c, seg in right_segs]
                return left_segs + reindexed_right

    return [(0, sorted(lines, key=lambda ln: (ln.bbox[1], ln.bbox[0])))]


def _join_turkish_lines(lines: List[TextLine]) -> str:
    """Satırları akışkan paragrafa birleştirir; satır sonundaki Türkçe tirelemeleri akıllıca çözer."""
    if not lines:
        return ""
    result = lines[0].text.strip()
    for ln in lines[1:]:
        nxt = ln.text.strip()
        if not nxt:
            continue
        if (
            result.endswith("-")
            and not result.endswith("--")
            and not result.endswith(" -")
            and _TURKISH_LOWER_START_RE.match(nxt)
        ):
            result = result[:-1] + nxt
        else:
            result = f"{result} {nxt}"
    return re.sub(r"\s{2,}", " ", result).strip()


def _detect_alignment(lines: List[TextLine], col_x1: int, col_x2: int) -> str:
    col_w = max(1, col_x2 - col_x1)
    col_center = (col_x1 + col_x2) / 2.0

    if len(lines) == 1:
        ln = lines[0]
        ln_w = ln.bbox[2] - ln.bbox[0]
        ln_center = (ln.bbox[0] + ln.bbox[2]) / 2.0
        left_margin = ln.bbox[0] - col_x1
        right_margin = col_x2 - ln.bbox[2]
        if ln_w < col_w * 0.80 and abs(ln_center - col_center) <= col_w * 0.08:
            return "center"
        if left_margin > col_w * 0.35 and right_margin <= col_w * 0.08:
            return "right"
        return "left"

    interior = lines[:-1]
    left_aligned = sum(1 for ln in interior if abs(ln.bbox[0] - col_x1) <= col_w * 0.09)
    right_aligned = sum(1 for ln in interior if abs(col_x2 - ln.bbox[2]) <= col_w * 0.09)
    if len(interior) >= 2 and left_aligned / len(interior) >= 0.7 and right_aligned / len(interior) >= 0.7:
        return "justify"

    return "left"


def _classify_and_build_text_block(
    para_lines: List[TextLine],
    body_height_px: float,
    dpi: int,
    col_x1: int,
    col_x2: int,
    page_w: int,
    column_index: int,
) -> TextBlockAST:
    x1 = min(ln.bbox[0] for ln in para_lines)
    y1 = min(ln.bbox[1] for ln in para_lines)
    x2 = max(ln.bbox[2] for ln in para_lines)
    y2 = max(ln.bbox[3] for ln in para_lines)
    bbox = (x1, y1, x2, y2)

    avg_h = sum(ln.height_px for ln in para_lines) / float(max(1, len(para_lines)))
    height_ratio = avg_h / max(1.0, body_height_px)
    est_pt = round(max(8.0, min(32.0, (avg_h * 72.0 / float(max(72, dpi))) * 1.12)), 1)
    is_bold = (sum(1 for ln in para_lines if ln.is_bold) / float(len(para_lines))) >= 0.5
    text = _join_turkish_lines(para_lines)
    alignment = _detect_alignment(para_lines, col_x1, col_x2)
    indent_norm = max(0.0, (x1 - col_x1) / float(max(1, page_w)))

    ord_match = _ORDERED_LIST_RE.match(text)
    if ord_match and len(para_lines) <= 8:
        marker = next((g for g in ord_match.groups()[:3] if g), "1.")
        clean_body = ord_match.group(4).strip()
        if len(para_lines) == 1 and (height_ratio >= 1.22 or (is_bold and text.isupper() and len(text) < 85)):
            level = 1 if height_ratio >= 1.48 else (2 if height_ratio >= 1.25 else 3)
            return TextBlockAST(
                block_type=BlockType.HEADING,
                text=text,
                bbox=bbox,
                heading_level=level,
                font_size_pt=est_pt,
                is_bold=True,
                alignment=alignment,
                indent_left_norm=indent_norm,
                column_index=column_index,
            )
        return TextBlockAST(
            block_type=BlockType.LIST_ITEM,
            text=clean_body,
            bbox=bbox,
            list_marker=marker,
            is_ordered_list=True,
            font_size_pt=est_pt,
            is_bold=is_bold,
            alignment=alignment,
            indent_left_norm=indent_norm,
            column_index=column_index,
        )

    unord_match = _UNORDERED_LIST_RE.match(text)
    if unord_match:
        marker = unord_match.group(1)
        clean_body = unord_match.group(2).strip()
        return TextBlockAST(
            block_type=BlockType.LIST_ITEM,
            text=clean_body,
            bbox=bbox,
            list_marker=marker,
            is_ordered_list=False,
            font_size_pt=est_pt,
            is_bold=is_bold,
            alignment=alignment,
            indent_left_norm=indent_norm,
            column_index=column_index,
        )

    ends_like_sentence = text.endswith((".", "?", "!")) and len(text) > 75
    if len(para_lines) <= 2 and len(text) <= 130 and not ends_like_sentence:
        if height_ratio >= 1.52:
            return TextBlockAST(
                block_type=BlockType.HEADING,
                text=text,
                bbox=bbox,
                heading_level=1,
                font_size_pt=est_pt,
                is_bold=True,
                alignment=alignment,
                indent_left_norm=indent_norm,
                column_index=column_index,
            )
        if height_ratio >= 1.26 or (height_ratio >= 1.15 and is_bold):
            return TextBlockAST(
                block_type=BlockType.HEADING,
                text=text,
                bbox=bbox,
                heading_level=2,
                font_size_pt=est_pt,
                is_bold=True,
                alignment=alignment,
                indent_left_norm=indent_norm,
                column_index=column_index,
            )
        if (is_bold and len(text) <= 85) or (text.isupper() and len(text) >= 4 and len(text) <= 75):
            return TextBlockAST(
                block_type=BlockType.HEADING,
                text=text,
                bbox=bbox,
                heading_level=3,
                font_size_pt=est_pt,
                is_bold=True,
                alignment=alignment,
                indent_left_norm=indent_norm,
                column_index=column_index,
            )

    return TextBlockAST(
        block_type=BlockType.PARAGRAPH,
        text=text,
        bbox=bbox,
        font_size_pt=est_pt,
        is_bold=is_bold,
        alignment=alignment,
        indent_left_norm=indent_norm,
        column_index=column_index,
    )


def _merge_column_lines_into_blocks(
    lines: List[TextLine],
    body_height_px: float,
    dpi: int,
    page_w: int,
    column_index: int,
) -> List[TextBlockAST]:
    if not lines:
        return []

    col_x1 = min(ln.bbox[0] for ln in lines)
    col_x2 = max(ln.bbox[2] for ln in lines)
    col_w = max(1, col_x2 - col_x1)

    groups: List[List[TextLine]] = [[lines[0]]]
    for curr in lines[1:]:
        prev = groups[-1][-1]
        v_gap = curr.bbox[1] - prev.bbox[3]
        ref_h = max(body_height_px, float(min(prev.height_px, curr.height_px)))

        prev_right_fill = (prev.bbox[2] - col_x1) / float(col_w)
        curr_indent = curr.bbox[0] - col_x1
        prev_indent = prev.bbox[0] - col_x1
        height_jump = abs(curr.height_px - prev.height_px) / max(1.0, ref_h)

        starts_list = bool(_ORDERED_LIST_RE.match(curr.text) or _UNORDERED_LIST_RE.match(curr.text))
        prev_is_heading_like = (prev.height_px / max(1.0, body_height_px)) >= 1.24

        should_break = False
        if v_gap > ref_h * 1.45:
            should_break = True
        elif starts_list:
            should_break = True
        elif height_jump >= 0.30:
            should_break = True
        elif prev_is_heading_like and v_gap > ref_h * 0.55:
            should_break = True
        elif curr_indent - prev_indent > ref_h * 1.15 and v_gap > ref_h * 0.25:
            should_break = True
        elif prev_right_fill < 0.72 and prev.text.rstrip().endswith((".", ":", "?", "!")):
            should_break = True

        if should_break:
            groups.append([curr])
        else:
            groups[-1].append(curr)

    return [
        _classify_and_build_text_block(
            para_lines=grp,
            body_height_px=body_height_px,
            dpi=dpi,
            col_x1=col_x1,
            col_x2=col_x2,
            page_w=page_w,
            column_index=column_index,
        )
        for grp in groups
    ]


def reconstruct_page_layout(
    preprocessed: PreprocessedPage,
    engine: OCREngineBase,
    work_dir: Path,
    lang: str = "tur+eng",
    width_pt: float = 595.0,
    height_pt: float = 842.0,
) -> PageLayoutAST:
    h, w = preprocessed.height_px, preprocessed.width_px

    all_words = engine.recognize_words(preprocessed.ocr_image, lang=lang)

    tables = _detect_tables_img2table(
        ocr_image=preprocessed.ocr_image,
        work_dir=work_dir,
        page_index=preprocessed.page_index,
        words=all_words,
        engine=engine,
        lang=lang,
    )
    fallback_tables = _detect_tables_opencv_fallback(
        ocr_image=preprocessed.ocr_image,
        words=all_words,
        engine=engine,
        lang=lang,
        existing_bboxes=[t.bbox for t in tables],
    )
    tables.extend(fallback_tables)
    tables.sort(key=lambda t: (t.bbox[1], t.bbox[0]))

    table_bboxes = [t.bbox for t in tables]
    valid_figures: List[CroppedFigure] = []
    for fig in preprocessed.figures:
        if any(_bbox_overlap_fraction(fig.bbox_px, tb) >= 0.40 for tb in table_bboxes):
            continue
        valid_figures.append(fig)

    body_words: List[OCRWord] = []
    for word in all_words:
        cx, cy = _bbox_center(word.bbox)
        if any(_point_in_bbox(cx, cy, tb, margin=3) for tb in table_bboxes):
            continue
        if any(_bbox_overlap_fraction(word.bbox, fig.bbox_px) >= 0.75 for fig in valid_figures):
            continue
        body_words.append(word)

    lines = group_words_into_lines(body_words, ocr_image=preprocessed.ocr_image)
    heights = [ln.height_px for ln in lines if 8 <= ln.height_px <= int(h * 0.08)]
    body_height_px = float(np.median(heights)) if heights else max(18.0, preprocessed.dpi * 0.095)

    segments = _xy_cut_segments(
        lines=lines,
        region_bbox=(0, 0, w, h),
        median_line_h=body_height_px,
    )
    column_count = max((col_idx for col_idx, _ in segments), default=0) + 1 if segments else 1

    text_blocks: List[TextBlockAST] = []
    for col_idx, seg_lines in segments:
        blocks = _merge_column_lines_into_blocks(
            lines=seg_lines,
            body_height_px=body_height_px,
            dpi=preprocessed.dpi,
            page_w=w,
            column_index=col_idx,
        )
        text_blocks.extend(blocks)

    figure_blocks: List[FigureBlockAST] = [
        FigureBlockAST(figure=fig, bbox=fig.bbox_px, column_index=0) for fig in valid_figures
    ]

    combined: List[LayoutElement] = []
    if column_count <= 1:
        combined.extend(text_blocks)
        combined.extend(tables)
        combined.extend(figure_blocks)
        combined.sort(key=lambda el: (el.bbox[1], el.bbox[0]))
    else:
        non_text: List[LayoutElement] = sorted(
            [*tables, *figure_blocks], key=lambda el: (el.bbox[1], el.bbox[0])
        )
        nt_idx = 0
        for blk in text_blocks:
            while nt_idx < len(non_text) and non_text[nt_idx].bbox[1] <= blk.bbox[1]:
                combined.append(non_text[nt_idx])
                nt_idx += 1
            combined.append(blk)
        while nt_idx < len(non_text):
            combined.append(non_text[nt_idx])
            nt_idx += 1

    return PageLayoutAST(
        page_index=preprocessed.page_index,
        width_px=w,
        height_px=h,
        dpi=preprocessed.dpi,
        width_pt=width_pt,
        height_pt=height_pt,
        column_count=column_count,
        elements=combined,
        table_count=len(tables),
        figure_count=len(figure_blocks),
        engine_used=engine.name,
    )
