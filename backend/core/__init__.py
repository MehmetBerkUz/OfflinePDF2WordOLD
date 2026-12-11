"""Çekirdek belge analizi, görüntü ön işleme, yerel OCR ve DOCX derleme modülleri."""

from backend.core.analyzer import (
    DocumentAnalysis,
    PageAnalysis,
    PageClassification,
    PDFCorruptedError,
    PDFInvalidPasswordError,
    PDFPasswordRequiredError,
    analyze_pdf,
    render_first_page_thumbnail,
)
from backend.core.converter import (
    ConversionCancelledError,
    ConversionMode,
    ConversionOptions,
    ConversionResult,
    ConversionStats,
    FlowMode,
    PDFToWordConverter,
)
from backend.core.ocr_engine import OCREngineManager, get_ocr_manager
from backend.core.paths import (
    TesseractStatus,
    detect_and_configure_tesseract,
    get_exe_dir,
    get_logs_dir,
    get_resource_path,
    get_temp_workspace_dir,
    get_writable_dir,
    is_frozen,
)

__all__ = [
    "ConversionCancelledError",
    "ConversionMode",
    "ConversionOptions",
    "ConversionResult",
    "ConversionStats",
    "DocumentAnalysis",
    "FlowMode",
    "OCREngineManager",
    "PDFCorruptedError",
    "PDFInvalidPasswordError",
    "PDFPasswordRequiredError",
    "PDFToWordConverter",
    "PageAnalysis",
    "PageClassification",
    "TesseractStatus",
    "analyze_pdf",
    "detect_and_configure_tesseract",
    "get_exe_dir",
    "get_logs_dir",
    "get_ocr_manager",
    "get_resource_path",
    "get_temp_workspace_dir",
    "get_writable_dir",
    "is_frozen",
    "render_first_page_thumbnail",
]
