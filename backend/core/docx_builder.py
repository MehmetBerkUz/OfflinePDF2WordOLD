"""OOXML (.docx) derleyici, akışkan/birebir mod, üstbilgi/altbilgi çıkarıcı, font eşleyici ve hibrit birleştirici."""

from __future__ import annotations

import copy
import logging
import re
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from docx import Document
from docx.enum.section import WD_ORIENT, WD_SECTION
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, qn
from docx.shared import Inches, Pt, RGBColor

from backend.core.layout_ocr import (
    BlockType,
    FigureBlockAST,
    PageLayoutAST,
    TableAST,
    TextBlockAST,
)

logger = logging.getLogger(__name__)

FONT_METRIC_MAP: Dict[str, str] = {
    "helvetica": "Arial",
    "helvetica-bold": "Arial",
    "helvetica-oblique": "Arial",
    "arialmt": "Arial",
    "nimbussans": "Arial",
    "liberationsans": "Arial",
    "dejavusans": "Calibri",
    "roboto": "Calibri",
    "opensans": "Calibri",
    "noto sans": "Calibri",
    "carlito": "Calibri",
    "times": "Times New Roman",
    "times-roman": "Times New Roman",
    "timesnewromanpsmt": "Times New Roman",
    "nimbusroman": "Times New Roman",
    "liberationserif": "Times New Roman",
    "dejavuserif": "Times New Roman",
    "cmr10": "Times New Roman",
    "cmu serif": "Times New Roman",
    "caladea": "Cambria",
    "courier": "Courier New",
    "couriernewpsmt": "Courier New",
    "liberationmono": "Courier New",
    "dejavusansmono": "Courier New",
    "consolas": "Consolas",
    "georgia": "Georgia",
    "verdana": "Verdana",
    "tahoma": "Tahoma",
    "segoe ui": "Segoe UI",
    "calibri": "Calibri",
    "cambria": "Cambria",
    "arial": "Arial",
    "times new roman": "Times New Roman",
}

_WINDOWS_SAFE_FONTS = {
    "Calibri",
    "Arial",
    "Times New Roman",
    "Cambria",
    "Georgia",
    "Verdana",
    "Tahoma",
    "Segoe UI",
    "Courier New",
    "Consolas",
    "Trebuchet MS",
}

_PAGE_NUM_RE = re.compile(
    r"^\s*(?:[-–—]?\s*\d{1,4}\s*[-–—]?|(?:sayfa|page|s\.)\s*\d{1,4}(?:\s*[/\\]\s*\d{1,4})?|\d{1,4}\s*/\s*\d{1,4})\s*$",
    re.IGNORECASE,
)


@dataclass
class DetectedHeaderFooter:
    header_text: Optional[str] = None
    footer_text: Optional[str] = None
    has_page_numbers: bool = False
    page_number_in_header: bool = False


def map_to_windows_font(pdf_font_name: Optional[str], default: str = "Calibri") -> str:
    if not pdf_font_name:
        return default
    cleaned = pdf_font_name.strip()
    if "+" in cleaned:
        cleaned = cleaned.split("+", 1)[1]
    if cleaned in _WINDOWS_SAFE_FONTS:
        return cleaned

    lower = cleaned.lower().replace("_", " ").strip()
    if lower in FONT_METRIC_MAP:
        return FONT_METRIC_MAP[lower]

    base = re.sub(r"[-,\s]*(bold|italic|oblique|regular|medium|light|semibold|mt|psmt)+$", "", lower).strip()
    if base in FONT_METRIC_MAP:
        return FONT_METRIC_MAP[base]

    if "serif" in lower or "times" in lower or "roman" in lower or "garamond" in lower:
        return "Times New Roman"
    if "mono" in lower or "courier" in lower or "code" in lower:
        return "Courier New"
    if "sans" in lower or "arial" in lower or "helv" in lower or "gothic" in lower:
        return "Arial"
    return default


def apply_run_font(run, font_name: str, size_pt: Optional[float] = None, bold: Optional[bool] = None) -> None:
    mapped = map_to_windows_font(font_name)
    run.font.name = mapped
    if size_pt is not None:
        run.font.size = Pt(size_pt)
    if bold is not None:
        run.bold = bold

    rpr = run._r.get_or_add_rPr()
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        rfonts = OxmlElement("w:rFonts")
        rpr.insert(0, rfonts)
    rfonts.set(qn("w:ascii"), mapped)
    rfonts.set(qn("w:hAnsi"), mapped)
    rfonts.set(qn("w:cs"), mapped)
    rfonts.set(qn("w:eastAsia"), mapped)


def normalize_docx_fonts(docx_path: Path, default_font: str = "Calibri") -> None:
    doc = Document(str(docx_path))
    for para in doc.paragraphs:
        for run in para.runs:
            if run.font.name:
                apply_run_font(run, run.font.name)
    for table in doc.tables:
        for row in table.rows:
            for cell in row.cells:
                for para in cell.paragraphs:
                    for run in para.runs:
                        if run.font.name:
                            apply_run_font(run, run.font.name)
    normal_style = doc.styles["Normal"]
    if normal_style.font.name:
        normal_style.font.name = map_to_windows_font(normal_style.font.name, default=default_font)
    doc.save(str(docx_path))


def _normalize_band_signature(text: str) -> str:
    s = re.sub(r"\d+", "#", text.strip().lower())
    return re.sub(r"\s+", " ", s)


def detect_and_strip_headers_footers(pages: List[PageLayoutAST]) -> DetectedHeaderFooter:
    result = DetectedHeaderFooter()
    if not pages:
        return result

    top_candidates: Dict[str, List[Tuple[int, TextBlockAST]]] = {}
    bottom_candidates: Dict[str, List[Tuple[int, TextBlockAST]]] = {}
    page_num_blocks_top: List[Tuple[int, TextBlockAST]] = []
    page_num_blocks_bottom: List[Tuple[int, TextBlockAST]] = []

    for p_idx, page in enumerate(pages):
        top_limit = page.height_px * 0.095
        bottom_limit = page.height_px * 0.905
        for el in page.elements:
            if not isinstance(el, TextBlockAST):
                continue
            if len(el.text) > 120:
                continue
            y1, y2 = el.bbox[1], el.bbox[3]
            if y2 <= top_limit:
                if _PAGE_NUM_RE.match(el.text):
                    page_num_blocks_top.append((p_idx, el))
                else:
                    sig = _normalize_band_signature(el.text)
                    top_candidates.setdefault(sig, []).append((p_idx, el))
            elif y1 >= bottom_limit:
                if _PAGE_NUM_RE.match(el.text):
                    page_num_blocks_bottom.append((p_idx, el))
                else:
                    sig = _normalize_band_signature(el.text)
                    bottom_candidates.setdefault(sig, []).append((p_idx, el))

    min_repeat = 2 if len(pages) >= 2 else 999
    to_remove: Dict[int, set[int]] = {}

    best_top_sig = max(
        (sig for sig, items in top_candidates.items() if len({p for p, _ in items}) >= min_repeat),
        key=lambda sig: len(top_candidates[sig]),
        default=None,
    )
    if best_top_sig:
        sample_text = top_candidates[best_top_sig][0][1].text
        result.header_text = re.sub(r"\b\d+\b", "", sample_text).strip(" -|/") or sample_text
        for p_idx, blk in top_candidates[best_top_sig]:
            to_remove.setdefault(p_idx, set()).add(id(blk))

    best_bottom_sig = max(
        (sig for sig, items in bottom_candidates.items() if len({p for p, _ in items}) >= min_repeat),
        key=lambda sig: len(bottom_candidates[sig]),
        default=None,
    )
    if best_bottom_sig:
        sample_text = bottom_candidates[best_bottom_sig][0][1].text
        result.footer_text = re.sub(r"\b\d+\b", "", sample_text).strip(" -|/") or sample_text
        for p_idx, blk in bottom_candidates[best_bottom_sig]:
            to_remove.setdefault(p_idx, set()).add(id(blk))

    if len(page_num_blocks_bottom) >= (1 if len(pages) == 1 else 2):
        result.has_page_numbers = True
        result.page_number_in_header = False
        for p_idx, blk in page_num_blocks_bottom:
            to_remove.setdefault(p_idx, set()).add(id(blk))
    elif len(page_num_blocks_top) >= (1 if len(pages) == 1 else 2):
        result.has_page_numbers = True
        result.page_number_in_header = True
        for p_idx, blk in page_num_blocks_top:
            to_remove.setdefault(p_idx, set()).add(id(blk))

    for p_idx, remove_ids in to_remove.items():
        pages[p_idx].elements = [el for el in pages[p_idx].elements if id(el) not in remove_ids]

    return result


def _add_page_number_field(paragraph) -> None:
    run = paragraph.add_run()
    apply_run_font(run, "Calibri", size_pt=9.0)
    fld_begin = OxmlElement("w:fldChar")
    fld_begin.set(qn("w:fldCharType"), "begin")
    instr = OxmlElement("w:instrText")
    instr.set(qn("xml:space"), "preserve")
    instr.text = " PAGE "
    fld_sep = OxmlElement("w:fldChar")
    fld_sep.set(qn("w:fldCharType"), "separate")
    fld_end = OxmlElement("w:fldChar")
    fld_end.set(qn("w:fldCharType"), "end")

    run._r.append(fld_begin)
    run._r.append(instr)
    run._r.append(fld_sep)
    run._r.append(fld_end)


def apply_header_footer_to_document(doc: Document, hf: DetectedHeaderFooter) -> None:
    if not (hf.header_text or hf.footer_text or hf.has_page_numbers):
        return

    for section in doc.sections:
        if hf.header_text or (hf.has_page_numbers and hf.page_number_in_header):
            header = section.header
            header.is_linked_to_previous = False
            p = header.paragraphs[0] if header.paragraphs else header.add_paragraph()
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            if hf.header_text:
                r = p.add_run(hf.header_text)
                apply_run_font(r, "Calibri", size_pt=9.0)
                r.font.color.rgb = RGBColor(0x55, 0x55, 0x55)
            if hf.has_page_numbers and hf.page_number_in_header:
                if hf.header_text:
                    p.add_run("   |   ")
                _add_page_number_field(p)

        if hf.footer_text or (hf.has_page_numbers and not hf.page_number_in_header):
            footer = section.footer
            footer.is_linked_to_previous = False
            p = footer.paragraphs[0] if footer.paragraphs else footer.add_paragraph()
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            if hf.footer_text:
                r = p.add_run(hf.footer_text)
                apply_run_font(r, "Calibri", size_pt=9.0)
                r.font.color.rgb = RGBColor(0x55, 0x55, 0x55)
            if hf.has_page_numbers and not hf.page_number_in_header:
                if hf.footer_text:
                    sep_run = p.add_run("   —   Sayfa ")
                    apply_run_font(sep_run, "Calibri", size_pt=9.0)
                    sep_run.font.color.rgb = RGBColor(0x55, 0x55, 0x55)
                _add_page_number_field(p)


def _configure_base_styles(doc: Document, base_font: str = "Calibri") -> None:
    normal = doc.styles["Normal"]
    normal.font.name = base_font
    normal.font.size = Pt(11.0)
    rpr = normal.element.get_or_add_rPr()
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        rfonts = OxmlElement("w:rFonts")
        rpr.insert(0, rfonts)
    for attr in ("w:ascii", "w:hAnsi", "w:cs", "w:eastAsia"):
        rfonts.set(qn(attr), base_font)

    for level, size in ((1, 16.0), (2, 13.5), (3, 12.0)):
        style_name = f"Heading {level}"
        if style_name in doc.styles:
            st = doc.styles[style_name]
            st.font.name = base_font
            st.font.size = Pt(size)
            st.font.bold = True
            st.font.color.rgb = RGBColor(0x1E, 0x29, 0x3B)


def _configure_section_geometry(
    section,
    width_pt: float,
    height_pt: float,
    margin_in: float = 0.75,
) -> None:
    section.orientation = WD_ORIENT.LANDSCAPE if width_pt > height_pt else WD_ORIENT.PORTRAIT
    section.page_width = Pt(max(200.0, width_pt))
    section.page_height = Pt(max(200.0, height_pt))
    section.top_margin = Inches(margin_in)
    section.bottom_margin = Inches(margin_in)
    section.left_margin = Inches(margin_in)
    section.right_margin = Inches(margin_in)


def _set_table_borders(table, borderless: bool = False) -> None:
    tbl_pr = table._tbl.tblPr
    existing = tbl_pr.find(qn("w:tblBorders"))
    if existing is not None:
        tbl_pr.remove(existing)

    val = "none" if borderless else "single"
    color = "auto" if borderless else "CBD5E1"
    borders = parse_xml(
        f'<w:tblBorders {nsdecls("w")}>'
        f'  <w:top w:val="{val}" w:sz="4" w:space="0" w:color="{color}"/>'
        f'  <w:left w:val="{val}" w:sz="4" w:space="0" w:color="{color}"/>'
        f'  <w:bottom w:val="{val}" w:sz="4" w:space="0" w:color="{color}"/>'
        f'  <w:right w:val="{val}" w:sz="4" w:space="0" w:color="{color}"/>'
        f'  <w:insideH w:val="{val}" w:sz="4" w:space="0" w:color="{color}"/>'
        f'  <w:insideV w:val="{val}" w:sz="4" w:space="0" w:color="{color}"/>'
        f"</w:tblBorders>"
    )
    tbl_pr.append(borders)


def _set_cell_shading(cell, fill_hex: str) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    shd = parse_xml(f'<w:shd {nsdecls("w")} w:fill="{fill_hex}"/>')
    tc_pr.append(shd)


def _set_cell_margins(cell, top_dxa: int = 80, bottom_dxa: int = 80, left_dxa: int = 110, right_dxa: int = 110) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    tc_mar = parse_xml(
        f'<w:tcMar {nsdecls("w")}>'
        f'  <w:top w:w="{top_dxa}" w:type="dxa"/>'
        f'  <w:left w:w="{left_dxa}" w:type="dxa"/>'
        f'  <w:bottom w:w="{bottom_dxa}" w:type="dxa"/>'
        f'  <w:right w:w="{right_dxa}" w:type="dxa"/>'
        f"</w:tcMar>"
    )
    tc_pr.append(tc_mar)


def _map_alignment(align: str) -> WD_ALIGN_PARAGRAPH:
    mapping = {
        "center": WD_ALIGN_PARAGRAPH.CENTER,
        "right": WD_ALIGN_PARAGRAPH.RIGHT,
        "justify": WD_ALIGN_PARAGRAPH.JUSTIFY,
    }
    return mapping.get(align, WD_ALIGN_PARAGRAPH.LEFT)


def _render_table_ast(doc: Document, table_ast: TableAST, content_width_in: float) -> None:
    if table_ast.rows <= 0 or table_ast.cols <= 0:
        return

    table = doc.add_table(rows=table_ast.rows, cols=table_ast.cols)
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table.autofit = False
    _set_table_borders(table, borderless=table_ast.borderless)

    col_widths = [Inches(max(0.35, content_width_in * frac)) for frac in table_ast.col_widths_norm]
    while len(col_widths) < table_ast.cols:
        col_widths.append(Inches(content_width_in / float(table_ast.cols)))

    for row in table.rows:
        for c_idx in range(table_ast.cols):
            row.cells[c_idx].width = col_widths[c_idx]
            _set_cell_margins(row.cells[c_idx])

    merged_targets: set[Tuple[int, int]] = set()
    for cell_ast in table_ast.cells:
        r = min(table_ast.rows - 1, max(0, cell_ast.row))
        c = min(table_ast.cols - 1, max(0, cell_ast.col))
        if (r, c) in merged_targets:
            continue

        end_r = min(table_ast.rows - 1, r + max(1, cell_ast.rowspan) - 1)
        end_c = min(table_ast.cols - 1, c + max(1, cell_ast.colspan) - 1)

        target_cell = table.cell(r, c)
        if end_r > r or end_c > c:
            try:
                target_cell = target_cell.merge(table.cell(end_r, end_c))
                for mr in range(r, end_r + 1):
                    for mc in range(c, end_c + 1):
                        if (mr, mc) != (r, c):
                            merged_targets.add((mr, mc))
            except Exception as exc:
                logger.debug("Hücre birleştirme atlandı (%d,%d -> %d,%d): %s", r, c, end_r, end_c, exc)

        para = target_cell.paragraphs[0]
        para.paragraph_format.space_before = Pt(1.5)
        para.paragraph_format.space_after = Pt(1.5)
        run = para.add_run(cell_ast.text)
        apply_run_font(run, "Calibri", size_pt=9.5, bold=cell_ast.is_header)
        if cell_ast.is_header and not table_ast.borderless:
            _set_cell_shading(target_cell, "F1F5F9")

    spacer = doc.add_paragraph()
    spacer.paragraph_format.space_before = Pt(0)
    spacer.paragraph_format.space_after = Pt(4)


def _render_figure_ast(doc: Document, fig_ast: FigureBlockAST, content_width_in: float) -> None:
    img_path = fig_ast.figure.image_path
    if not img_path.is_file():
        return

    norm_w = max(0.08, min(1.0, fig_ast.figure.bbox_norm[2] - fig_ast.figure.bbox_norm[0]))
    target_w_in = max(0.75, min(content_width_in, content_width_in * norm_w * 1.05))

    p = doc.add_paragraph()
    norm_center = (fig_ast.figure.bbox_norm[0] + fig_ast.figure.bbox_norm[2]) / 2.0
    if 0.38 <= norm_center <= 0.62:
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    elif norm_center > 0.68:
        p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    else:
        p.alignment = WD_ALIGN_PARAGRAPH.LEFT

    p.paragraph_format.space_before = Pt(4)
    p.paragraph_format.space_after = Pt(6)
    run = p.add_run()
    try:
        run.add_picture(str(img_path), width=Inches(target_w_in))
    except Exception as exc:
        logger.warning("Görsel DOCX içine gömülemedi (%s): %s", img_path, exc)


def _render_text_block_ast(
    doc: Document,
    blk: TextBlockAST,
    content_width_in: float,
    flow_mode: str = "flowing",
) -> None:
    if not blk.text.strip():
        return

    if blk.block_type == BlockType.HEADING:
        level = max(1, min(3, blk.heading_level or 2))
        p = doc.add_paragraph(style=f"Heading {level}")
        p.alignment = _map_alignment(blk.alignment)
        p.paragraph_format.space_before = Pt(10 if level == 1 else 7)
        p.paragraph_format.space_after = Pt(4)
        run = p.add_run(blk.text)
        apply_run_font(run, "Calibri", size_pt=max(11.5, blk.font_size_pt), bold=True)
        return

    if blk.block_type == BlockType.LIST_ITEM:
        style_name = "List Number" if blk.is_ordered_list else "List Bullet"
        try:
            p = doc.add_paragraph(style=style_name)
            text_out = blk.text
        except KeyError:
            p = doc.add_paragraph()
            prefix = f"{blk.list_marker} " if blk.list_marker else "• "
            text_out = f"{prefix}{blk.text}"
        p.paragraph_format.space_before = Pt(1.5)
        p.paragraph_format.space_after = Pt(2.5)
        run = p.add_run(text_out)
        apply_run_font(run, "Calibri", size_pt=blk.font_size_pt, bold=blk.is_bold)
        return

    p = doc.add_paragraph()
    p.alignment = _map_alignment(blk.alignment)
    p.paragraph_format.space_before = Pt(0)
    p.paragraph_format.space_after = Pt(6 if flow_mode == "flowing" else 4)
    p.paragraph_format.line_spacing = 1.15

    if flow_mode == "exact" and blk.indent_left_norm > 0.02:
        p.paragraph_format.left_indent = Inches(min(content_width_in * 0.55, content_width_in * blk.indent_left_norm))

    run = p.add_run(blk.text)
    apply_run_font(run, "Calibri", size_pt=blk.font_size_pt, bold=blk.is_bold)


def _render_exact_frame_paragraph(
    doc: Document,
    blk: TextBlockAST,
    page: PageLayoutAST,
) -> None:
    x1, y1, x2, y2 = blk.bbox
    scale_pt = 72.0 / float(max(72, page.dpi))
    x_twips = max(0, int(round(x1 * scale_pt * 20.0)))
    y_twips = max(0, int(round(y1 * scale_pt * 20.0)))
    w_twips = max(720, int(round((x2 - x1) * scale_pt * 20.0)))

    p = doc.add_paragraph()
    p.alignment = _map_alignment(blk.alignment)
    ppr = p._p.get_or_add_pPr()
    frame_pr = parse_xml(
        f'<w:framePr {nsdecls("w")} '
        f'w:w="{w_twips}" w:wrap="auto" '
        f'w:vAnchor="page" w:hAnchor="page" '
        f'w:x="{x_twips}" w:y="{y_twips}"/>'
    )
    ppr.append(frame_pr)

    run = p.add_run(blk.text)
    apply_run_font(run, "Calibri", size_pt=blk.font_size_pt, bold=blk.is_bold)


def _apply_section_columns(section, col_count: int) -> None:
    if col_count <= 1:
        return
    sect_pr = section._sectPr
    cols = sect_pr.find(qn("w:cols"))
    if cols is None:
        cols = OxmlElement("w:cols")
        sect_pr.append(cols)
    cols.set(qn("w:num"), str(min(3, col_count)))
    cols.set(qn("w:space"), "420")


def build_docx_from_page_ast(
    page_ast: PageLayoutAST,
    output_path: Path,
    flow_mode: str = "flowing",
) -> Path:
    doc = Document()
    _configure_base_styles(doc)

    margin_in = 0.65 if flow_mode == "flowing" else 0.45
    section = doc.sections[0]
    _configure_section_geometry(
        section,
        width_pt=page_ast.width_pt,
        height_pt=page_ast.height_pt,
        margin_in=margin_in,
    )

    content_width_in = max(2.0, (page_ast.width_pt / 72.0) - (2.0 * margin_in))

    if flow_mode == "flowing" and page_ast.column_count >= 2 and page_ast.table_count == 0:
        _apply_section_columns(section, page_ast.column_count)

    for element in page_ast.elements:
        if isinstance(element, TableAST):
            _render_table_ast(doc, element, content_width_in)
        elif isinstance(element, FigureBlockAST):
            _render_figure_ast(doc, element, content_width_in)
        elif isinstance(element, TextBlockAST):
            if flow_mode == "exact" and page_ast.column_count >= 2:
                _render_exact_frame_paragraph(doc, element, page_ast)
            else:
                _render_text_block_ast(doc, element, content_width_in, flow_mode=flow_mode)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(output_path))
    return output_path


def _remap_relationships_and_copy(src_doc: Document, dst_doc: Document, element) -> object:
    copied = copy.deepcopy(element)
    src_part = src_doc.part
    dst_part = dst_doc.part

    rel_attrs = [qn("r:embed"), qn("r:id")]
    for node in copied.iter():
        for attr in rel_attrs:
            old_rid = node.get(attr)
            if not old_rid or old_rid not in src_part.rels:
                continue
            rel = src_part.rels[old_rid]
            if rel.is_external:
                new_rid = dst_part.relate_to(rel.target_ref, rel.reltype, is_external=True)
                node.set(attr, new_rid)
            elif rel.reltype == RT.IMAGE:
                try:
                    image_bytes = rel.target_part.blob
                    _, new_rid = dst_part.get_or_add_image(BytesIO(image_bytes))
                    node.set(attr, new_rid)
                except Exception as exc:
                    logger.debug("Görsel ilişkisi taşınırken hata (%s): %s", old_rid, exc)

    return copied


def merge_docx_segments(
    segment_paths: Sequence[Path],
    output_path: Path,
    header_footer: Optional[DetectedHeaderFooter] = None,
) -> Path:
    valid_paths = [p for p in segment_paths if p.is_file()]
    if not valid_paths:
        empty_doc = Document()
        _configure_base_styles(empty_doc)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        empty_doc.save(str(output_path))
        return output_path

    if len(valid_paths) == 1:
        master = Document(str(valid_paths[0]))
        if header_footer:
            apply_header_footer_to_document(master, header_footer)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        master.save(str(output_path))
        return output_path

    master = Document(str(valid_paths[0]))
    master_body = master.element.body

    for seg_path in valid_paths[1:]:
        sub = Document(str(seg_path))
        sub_body = sub.element.body

        new_sec = master.add_section(WD_SECTION.NEW_PAGE)
        if sub.sections:
            src_sec = sub.sections[0]
            new_sec.orientation = src_sec.orientation
            new_sec.page_width = src_sec.page_width
            new_sec.page_height = src_sec.page_height
            new_sec.top_margin = src_sec.top_margin
            new_sec.bottom_margin = src_sec.bottom_margin
            new_sec.left_margin = src_sec.left_margin
            new_sec.right_margin = src_sec.right_margin

        insert_pos = len(master_body) - 1
        while insert_pos >= 0 and master_body[insert_pos].tag == qn("w:sectPr"):
            insert_pos -= 1
        insert_index = insert_pos + 1

        for child in list(sub_body):
            if child.tag == qn("w:sectPr"):
                continue
            remapped = _remap_relationships_and_copy(sub, master, child)
            master_body.insert(insert_index, remapped)
            insert_index += 1

    if header_footer:
        apply_header_footer_to_document(master, header_footer)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    master.save(str(output_path))
    return output_path
