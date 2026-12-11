"""Strateji Deseni ile Çift Seçenekli Yerel OCR Motoru (Birincil: Tesseract, Yedek: RapidOCR ONNX)."""

from __future__ import annotations

import logging
import threading
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

import cv2
import numpy as np

from backend.core.paths import TesseractStatus, detect_and_configure_tesseract

logger = logging.getLogger(__name__)


@dataclass
class OCRWord:
    """Tek bir tanınmış kelime ve piksel düzeyinde sınır kutusu."""

    text: str
    bbox: Tuple[int, int, int, int]
    confidence: float
    block_num: int = 0
    par_num: int = 0
    line_num: int = 0


class OCREngineBase(ABC):
    """Tüm yerel OCR motorları için ortak soyut arayüz (Strateji Deseni)."""

    name: str = "base"
    display_name: str = "Temel OCR"

    @abstractmethod
    def is_available(self) -> bool:
        """Motorun mevcut ortamda çevrimdışı çalışmaya hazır olup olmadığını döner."""

    @abstractmethod
    def recognize_words(self, image: np.ndarray, lang: str = "tur+eng") -> List[OCRWord]:
        """Sayfa görüntüsünden koordinatlı kelime listesi çıkarır."""

    def recognize_region_text(self, image: np.ndarray, lang: str = "tur+eng") -> str:
        """Tablo hücresi gibi küçük bir bölgedeki metni okur."""
        words = self.recognize_words(image, lang=lang)
        if not words:
            return ""
        sorted_words = sorted(words, key=lambda w: (w.bbox[1] // 14, w.bbox[0]))
        return " ".join(w.text for w in sorted_words if w.text.strip()).strip()


class TesseractOCREngine(OCREngineBase):
    """Türkçe karakter (ç, ğ, ı, İ, ö, ş, ü) doğruluğu yüksek birincil yerel OCR motoru."""

    name = "tesseract"
    display_name = "Yerel OCR — Yüksek Doğruluk (Tesseract)"

    def __init__(self) -> None:
        self._status: TesseractStatus = detect_and_configure_tesseract()

    @property
    def status(self) -> TesseractStatus:
        return self._status

    def refresh_status(self) -> TesseractStatus:
        self._status = detect_and_configure_tesseract()
        return self._status

    def is_available(self) -> bool:
        return self._status.available

    def _resolve_language(self, requested_lang: str) -> str:
        installed = set(self._status.languages)
        if not installed:
            return "eng"

        parts = [p.strip() for p in requested_lang.split("+") if p.strip()]
        valid = [p for p in parts if p in installed]
        if valid:
            return "+".join(valid)
        if "tur" in installed and "eng" in installed:
            return "tur+eng"
        if "tur" in installed:
            return "tur"
        if "eng" in installed:
            return "eng"
        return sorted(installed)[0]

    def recognize_words(self, image: np.ndarray, lang: str = "tur+eng") -> List[OCRWord]:
        if not self.is_available() or image is None or image.size == 0:
            return []

        import pytesseract
        from pytesseract import Output

        eff_lang = self._resolve_language(lang)
        config = "--oem 3 --psm 3 -c preserve_interword_spaces=1"

        try:
            data = pytesseract.image_to_data(
                image,
                lang=eff_lang,
                config=config,
                output_type=Output.DICT,
            )
        except Exception as exc:
            logger.warning("Tesseract image_to_data hatası: %s", exc)
            return []

        words: List[OCRWord] = []
        n_items = len(data.get("text", []))
        for i in range(n_items):
            raw_text = str(data["text"][i] or "").strip()
            if not raw_text:
                continue
            try:
                conf = float(data["conf"][i])
            except (ValueError, TypeError):
                conf = -1.0
            if conf < 15.0:
                continue

            x = int(data["left"][i])
            y = int(data["top"][i])
            w = int(data["width"][i])
            h = int(data["height"][i])
            if w <= 1 or h <= 2:
                continue

            words.append(
                OCRWord(
                    text=raw_text,
                    bbox=(x, y, x + w, y + h),
                    confidence=conf / 100.0,
                    block_num=int(data["block_num"][i]),
                    par_num=int(data["par_num"][i]),
                    line_num=int(data["line_num"][i]),
                )
            )
        return words

    def recognize_region_text(self, image: np.ndarray, lang: str = "tur+eng") -> str:
        if not self.is_available() or image is None or image.size == 0:
            return ""

        import pytesseract

        eff_lang = self._resolve_language(lang)
        padded = cv2.copyMakeBorder(
            image, 6, 6, 6, 6, cv2.BORDER_CONSTANT, value=255 if image.ndim == 2 else (255, 255, 255)
        )
        try:
            txt = pytesseract.image_to_string(padded, lang=eff_lang, config="--oem 3 --psm 6")
            lines = [ln.strip() for ln in txt.splitlines() if ln.strip()]
            return " ".join(lines).strip()
        except Exception:
            return super().recognize_region_text(image, lang=lang)


class RapidOCREngine(OCREngineBase):
    """Harici kurulum gerektirmeyen, gömülü ONNX tabanlı hızlı yerel OCR yedeği."""

    name = "rapidocr"
    display_name = "Yerel OCR — Hızlı (ONNX / RapidOCR)"

    def __init__(self) -> None:
        self._engine: Any = None
        self._init_error: Optional[str] = None
        self._lock = threading.Lock()
        self._available_checked = False
        self._available = False

    def _ensure_loaded(self) -> bool:
        if self._engine is not None:
            return True
        with self._lock:
            if self._engine is not None:
                return True
            if self._available_checked and not self._available:
                return False
            try:
                from rapidocr_onnxruntime import RapidOCR

                self._engine = RapidOCR()
                self._available = True
                self._available_checked = True
                return True
            except Exception as exc:
                self._init_error = str(exc)
                self._available = False
                self._available_checked = True
                logger.error("RapidOCR başlatılamadı: %s", exc)
                return False

    def is_available(self) -> bool:
        if self._available_checked:
            return self._available
        try:
            import importlib.util

            return importlib.util.find_spec("rapidocr_onnxruntime") is not None
        except Exception:
            return False

    def recognize_words(self, image: np.ndarray, lang: str = "tur+eng") -> List[OCRWord]:
        if image is None or image.size == 0 or not self._ensure_loaded():
            return []

        bgr = cv2.cvtColor(image, cv2.COLOR_GRAY2BGR) if image.ndim == 2 else image

        try:
            result, _ = self._engine(bgr)
        except Exception as exc:
            logger.warning("RapidOCR çıkarım hatası: %s", exc)
            return []

        if not result:
            return []

        words: List[OCRWord] = []
        for line_idx, item in enumerate(result):
            if not item or len(item) < 3:
                continue
            box_pts, text, score = item[0], str(item[1] or "").strip(), float(item[2] or 0.0)
            if not text or score < 0.25:
                continue

            xs = [float(p[0]) for p in box_pts]
            ys = [float(p[1]) for p in box_pts]
            x1, y1 = max(0, int(round(min(xs)))), max(0, int(round(min(ys))))
            x2, y2 = int(round(max(xs))), int(round(max(ys)))
            if x2 <= x1 or y2 <= y1:
                continue

            tokens = [tok for tok in text.split() if tok]
            if len(tokens) == 1:
                words.append(
                    OCRWord(
                        text=tokens[0],
                        bbox=(x1, y1, x2, y2),
                        confidence=score,
                        line_num=line_idx,
                    )
                )
                continue

            total_chars = max(1, sum(len(t) for t in tokens) + (len(tokens) - 1))
            cursor_x = float(x1)
            line_w = float(x2 - x1)
            for tok in tokens:
                tok_w = line_w * (len(tok) / float(total_chars))
                tx1 = int(round(cursor_x))
                tx2 = max(tx1 + 2, min(x2, int(round(cursor_x + tok_w))))
                words.append(
                    OCRWord(
                        text=tok,
                        bbox=(tx1, y1, tx2, y2),
                        confidence=score,
                        line_num=line_idx,
                    )
                )
                cursor_x += tok_w + (line_w / float(total_chars))

        return words


class OCREngineManager:
    """Tesseract ve RapidOCR stratejilerini yöneten, otomatik yedekleme sağlayan merkezi yönetici."""

    def __init__(self) -> None:
        self.tesseract = TesseractOCREngine()
        self.rapidocr = RapidOCREngine()

    def get_engine(self, mode: str) -> Tuple[OCREngineBase, Optional[str]]:
        if mode == "local_ocr_fast":
            if self.rapidocr.is_available():
                return self.rapidocr, None
            if self.tesseract.is_available():
                return (
                    self.tesseract,
                    "RapidOCR (ONNX) motoru bulunamadı; yerel Tesseract motoruna geçildi.",
                )
            raise RuntimeError("Hiçbir yerel OCR motoru (Tesseract veya RapidOCR) kullanılamıyor.")

        if self.tesseract.is_available():
            return self.tesseract, None

        if self.rapidocr.is_available():
            return (
                self.rapidocr,
                "Tesseract OCR bulunamadı; gömülü RapidOCR (ONNX) motoru otomatik olarak devreye alındı.",
            )

        raise RuntimeError("Hiçbir yerel OCR motoru (Tesseract veya RapidOCR) kullanılamıyor.")

    def get_health_info(self) -> Dict[str, Any]:
        t_status = self.tesseract.status
        rapid_ready = self.rapidocr.is_available()

        default_ocr_mode = (
            "local_ocr_accurate" if t_status.available else ("local_ocr_fast" if rapid_ready else "no_ocr")
        )
        return {
            "tesseract": {
                "available": t_status.available,
                "source": t_status.source,
                "languages": t_status.languages,
                "has_turkish": t_status.has_turkish,
                "has_english": t_status.has_english,
            },
            "rapidocr": {
                "available": rapid_ready,
            },
            "default_ocr_mode": default_ocr_mode,
            "any_ocr_available": t_status.available or rapid_ready,
        }


_ocr_manager_singleton: Optional[OCREngineManager] = None
_manager_lock = threading.Lock()


def get_ocr_manager() -> OCREngineManager:
    global _ocr_manager_singleton
    if _ocr_manager_singleton is None:
        with _manager_lock:
            if _ocr_manager_singleton is None:
                _ocr_manager_singleton = OCREngineManager()
    return _ocr_manager_singleton
