"""Hibrit PDF -> DOCX dönüştürme orkestratörü (Dijital pdf2docx + Taranmış/Bozuk Yerel OCR birleşimi)."""

from __future__ import annotations

import logging
import shutil
import time
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Callable, List, Optional, Tuple

from backend.core.analyzer import (
    DocumentAnalysis,
    PageClassification,
    analyze_pdf,
    open_pdf_safely,
)
from backend.core.docx_builder import (
    build_docx_from_page_ast,
    detect_and_strip_headers_footers,
    merge_docx_segments,
    normalize_docx_fonts,
)
from backend.core.layout_ocr import PageLayoutAST, reconstruct_page_layout
from backend.core.ocr_engine import OCREngineBase, get_ocr_manager
from backend.core.preprocessor import preprocess_page

logger = logging.getLogger(__name__)


class ConversionCancelledError(Exception):
    """Kullanıcı dönüştürme görevini iptal ettiğinde fırlatılır."""


class ConversionMode(str, Enum):
    NO_OCR = "no_ocr"
    LOCAL_OCR_ACCURATE = "local_ocr_accurate"
    LOCAL_OCR_FAST = "local_ocr_fast"


class FlowMode(str, Enum):
    FLOWING = "flowing"
    EXACT = "exact"


@dataclass
class ConversionOptions:
    mode: ConversionMode = ConversionMode.LOCAL_OCR_ACCURATE
    flow_mode: FlowMode = FlowMode.FLOWING
    ocr_lang: str = "tur+eng"
    password: Optional[str] = None
    dpi: int = 300


@dataclass
class ConversionStats:
    total_pages: int = 0
    digital_pages: int = 0
    ocr_pages: int = 0
    broken_encoding_pages: int = 0
    tables_detected: int = 0
    figures_detected: int = 0
    headers_footers_extracted: bool = False
    elapsed_seconds: float = 0.0
    ocr_engine_used: str = "none"
    warnings: List[str] = field(default_factory=list)


@dataclass
class ConversionResult:
    output_docx: Path
    stats: ConversionStats


ProgressCallback = Callable[[int, int, str, float], None]
CancelCheck = Callable[[], bool]


class PDFToWordConverter:
    """Dijital ve taranmış sayfaları tek tutarlı `.docx` dosyasında birleştiren ana motor."""

    def __init__(self) -> None:
        self._ocr_manager = get_ocr_manager()

    def _check_cancelled(self, cancel_check: Optional[CancelCheck]) -> None:
        if cancel_check and cancel_check():
            raise ConversionCancelledError("Dönüştürme kullanıcı tarafından iptal edildi.")

    def _emit_progress(
        self,
        callback: Optional[ProgressCallback],
        current_page: int,
        total_pages: int,
        message: str,
        percent: float,
    ) -> None:
        if callback:
            callback(current_page, total_pages, message, round(max(0.0, min(100.0, percent)), 1))

    def _convert_digital_chunk(
        self,
        pdf_path: Path,
        page_indices: List[int],
        output_chunk: Path,
        password: Optional[str],
        flow_mode: FlowMode,
    ) -> Tuple[int, int]:
        import fitz

        if not hasattr(fitz.Rect, "get_area"):
            def _rect_get_area(self, unit: str = "px") -> float:
                area = max(0.0, float(self.x1) - float(self.x0)) * max(0.0, float(self.y1) - float(self.y0))
                if unit == "in":
                    return area / (72.0 * 72.0)
                if unit == "cm":
                    return area / (28.3464567 * 28.3464567)
                if unit == "mm":
                    return area / (2.83464567 * 2.83464567)
                return area

            fitz.Rect.get_area = _rect_get_area  # type: ignore[attr-defined]

        from pdf2docx import Converter as Pdf2DocxConverter

        effective_pdf = pdf_path
        decrypted_copy: Optional[Path] = None
        if password:
            src_doc = open_pdf_safely(pdf_path, password=password)
            try:
                decrypted_copy = output_chunk.parent / f"dec_{output_chunk.stem}.pdf"
                src_doc.save(str(decrypted_copy))
                effective_pdf = decrypted_copy
            finally:
                src_doc.close()

        cv = None
        try:
            cv = Pdf2DocxConverter(str(effective_pdf))
            cv.convert(
                str(output_chunk),
                pages=page_indices,
                multi_processing=False,
                connected_border_tolerance=0.5,
                line_overlap_threshold=0.9 if flow_mode == FlowMode.FLOWING else 0.75,
            )
        finally:
            if cv is not None:
                try:
                    cv.close()
                except Exception:
                    pass
            if decrypted_copy is not None:
                decrypted_copy.unlink(missing_ok=True)

        normalize_docx_fonts(output_chunk)
        table_count, fig_count = self._count_docx_elements(output_chunk)
        return table_count, fig_count

    @staticmethod
    def _count_docx_elements(docx_path: Path) -> Tuple[int, int]:
        from docx import Document

        try:
            doc = Document(str(docx_path))
            return len(doc.tables), len(doc.inline_shapes)
        except Exception:
            return 0, 0

    def convert(
        self,
        pdf_path: Path,
        output_docx: Path,
        work_dir: Path,
        options: ConversionOptions,
        precomputed_analysis: Optional[DocumentAnalysis] = None,
        progress_callback: Optional[ProgressCallback] = None,
        cancel_check: Optional[CancelCheck] = None,
    ) -> ConversionResult:
        start_time = time.perf_counter()
        stats = ConversionStats()
        chunk_dir = work_dir / f"chunks_{pdf_path.stem}"
        chunk_dir.mkdir(parents=True, exist_ok=True)

        try:
            self._check_cancelled(cancel_check)
            self._emit_progress(progress_callback, 0, 1, "Belge yapısı ve sayfalar analiz ediliyor...", 3.0)

            analysis = precomputed_analysis or analyze_pdf(pdf_path, password=options.password)
            total_pages = analysis.page_count
            stats.total_pages = total_pages
            stats.broken_encoding_pages = len(analysis.broken_encoding_pages)

            ocr_page_indices: set[int] = set()
            if options.mode == ConversionMode.NO_OCR:
                if analysis.scanned_pages:
                    stats.warnings.append(
                        f"OCR kapalı olduğu için {len(analysis.scanned_pages)} taranmış sayfa metin katmanı olmadan işlendi."
                    )
                if analysis.broken_encoding_pages:
                    stats.warnings.append(
                        f"OCR kapalı olduğu için {len(analysis.broken_encoding_pages)} bozuk kodlamalı sayfada karakter kaybı oluşabilir."
                    )
            else:
                for p in analysis.pages:
                    if p.classification in (PageClassification.SCANNED, PageClassification.BROKEN_ENCODING):
                        ocr_page_indices.add(p.page_index)

            ocr_engine: Optional[OCREngineBase] = None
            if ocr_page_indices:
                ocr_engine, engine_warning = self._ocr_manager.get_engine(options.mode.value)
                stats.ocr_engine_used = ocr_engine.name
                if engine_warning:
                    stats.warnings.append(engine_warning)

            plan: List[Tuple[str, List[int]]] = []
            for p_idx in range(total_pages):
                kind = "ocr" if p_idx in ocr_page_indices else "digital"
                if plan and plan[-1][0] == "digital" and kind == "digital":
                    plan[-1][1].append(p_idx)
                else:
                    plan.append((kind, [p_idx]))

            ocr_asts: dict[int, PageLayoutAST] = {}
            segment_outputs: List[Tuple[str, List[int], Path]] = []

            doc = open_pdf_safely(pdf_path, password=options.password)
            processed_count = 0
            try:
                for seg_idx, (kind, page_list) in enumerate(plan):
                    self._check_cancelled(cancel_check)
                    seg_path = chunk_dir / f"seg_{seg_idx:04d}_{kind}.docx"

                    if kind == "digital":
                        first_p = page_list[0] + 1
                        last_p = page_list[-1] + 1
                        span_label = f"Sayfa {first_p}" if first_p == last_p else f"Sayfa {first_p}-{last_p}"
                        pct = 8.0 + (processed_count / float(max(1, total_pages))) * 78.0
                        self._emit_progress(
                            progress_callback,
                            first_p,
                            total_pages,
                            f"{span_label}/{total_pages}: Dijital düzen ve tablolar dönüştürülüyor...",
                            pct,
                        )
                        t_cnt, f_cnt = self._convert_digital_chunk(
                            pdf_path=pdf_path,
                            page_indices=page_list,
                            output_chunk=seg_path,
                            password=options.password,
                            flow_mode=options.flow_mode,
                        )
                        stats.digital_pages += len(page_list)
                        stats.tables_detected += t_cnt
                        stats.figures_detected += f_cnt
                        segment_outputs.append((kind, page_list, seg_path))
                        processed_count += len(page_list)
                    else:
                        assert ocr_engine is not None
                        p_idx = page_list[0]
                        p_num = p_idx + 1
                        pct_base = 8.0 + (processed_count / float(max(1, total_pages))) * 78.0
                        self._emit_progress(
                            progress_callback,
                            p_num,
                            total_pages,
                            f"Sayfa {p_num}/{total_pages}: Eğiklik düzeltiliyor ve görüntü temizleniyor...",
                            pct_base,
                        )

                        page_obj = doc.load_page(p_idx)
                        page_meta = analysis.pages[p_idx]
                        preprocessed = preprocess_page(
                            page=page_obj,
                            page_index=p_idx,
                            work_dir=chunk_dir,
                            dpi=options.dpi,
                            use_tesseract_osd=(ocr_engine.name == "tesseract"),
                        )

                        self._check_cancelled(cancel_check)
                        self._emit_progress(
                            progress_callback,
                            p_num,
                            total_pages,
                            f"Sayfa {p_num}/{total_pages}: Yerel OCR ({ocr_engine.name.upper()}) ve tablo algılama çalışıyor...",
                            pct_base + (39.0 / float(max(1, total_pages))),
                        )

                        page_ast = reconstruct_page_layout(
                            preprocessed=preprocessed,
                            engine=ocr_engine,
                            work_dir=chunk_dir,
                            lang=options.ocr_lang,
                            width_pt=page_meta.width_pt,
                            height_pt=page_meta.height_pt,
                        )
                        ocr_asts[p_idx] = page_ast
                        stats.ocr_pages += 1
                        stats.tables_detected += page_ast.table_count
                        stats.figures_detected += page_ast.figure_count
                        segment_outputs.append((kind, page_list, seg_path))
                        processed_count += 1
            finally:
                doc.close()

            self._check_cancelled(cancel_check)

            ordered_ocr_asts = [ocr_asts[idx] for idx in sorted(ocr_asts.keys())]
            detected_hf = detect_and_strip_headers_footers(ordered_ocr_asts)
            if detected_hf.header_text or detected_hf.footer_text or detected_hf.has_page_numbers:
                stats.headers_footers_extracted = True

            self._emit_progress(
                progress_callback,
                total_pages,
                total_pages,
                "DOCX paragrafları, tabloları ve görselleri derleniyor...",
                89.0,
            )
            final_segment_paths: List[Path] = []
            for kind, page_list, seg_path in segment_outputs:
                self._check_cancelled(cancel_check)
                if kind == "ocr":
                    ast_item = ocr_asts[page_list[0]]
                    build_docx_from_page_ast(
                        page_ast=ast_item,
                        output_path=seg_path,
                        flow_mode=options.flow_mode.value,
                    )
                final_segment_paths.append(seg_path)

            self._emit_progress(
                progress_callback,
                total_pages,
                total_pages,
                "Tüm sayfalar tek tutarlı .docx belgesinde birleştiriliyor...",
                95.0,
            )
            merge_docx_segments(
                segment_paths=final_segment_paths,
                output_path=output_docx,
                header_footer=detected_hf if stats.headers_footers_extracted else None,
            )

            stats.elapsed_seconds = round(time.perf_counter() - start_time, 2)
            self._emit_progress(
                progress_callback,
                total_pages,
                total_pages,
                "Dönüştürme tamamlandı.",
                100.0,
            )
            return ConversionResult(output_docx=output_docx, stats=stats)
        finally:
            shutil.rmtree(chunk_dir, ignore_errors=True)
