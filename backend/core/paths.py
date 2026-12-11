"""Donmuş (.exe) ortam yol yönetimi, yazılabilir çalışma dizini ve taşınabilir Tesseract tespiti."""

from __future__ import annotations

import logging
import os
import shutil
import sys
import uuid
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import List, Optional

logger = logging.getLogger(__name__)

APP_NAME = "OfflinePDF2Word"


@dataclass(frozen=True)
class TesseractStatus:
    """Yerel veya taşınabilir Tesseract OCR ikilisinin durum özeti."""

    available: bool
    cmd: Optional[str] = None
    tessdata_dir: Optional[str] = None
    languages: List[str] = field(default_factory=list)
    source: str = "none"  # bundled_meipass | portable_beside_exe | system_path | none

    @property
    def has_turkish(self) -> bool:
        return "tur" in self.languages

    @property
    def has_english(self) -> bool:
        return "eng" in self.languages


def is_frozen() -> bool:
    """Uygulamanın PyInstaller ile derlenmiş donmuş ortamda çalışıp çalışmadığını döner."""
    return bool(getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"))


def get_project_root() -> Path:
    """Geliştirme ortamında proje kök dizinini döner."""
    return Path(__file__).resolve().parents[2]


def get_exe_dir() -> Path:
    """Donmuş ortamda çalıştırılabilir dosyanın dizinini, aksi hâlde proje kökünü döner."""
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return get_project_root()


def get_resource_path(relative_path: str = "") -> Path:
    """Salt okunur paket içi kaynak yolunu döner (frontend, ONNX modelleri, gömülü tesseract)."""
    base = Path(getattr(sys, "_MEIPASS")) if is_frozen() else get_project_root()
    if not relative_path:
        return base
    return base / relative_path


def _is_dir_writable(directory: Path) -> bool:
    """Hedef dizinde dosya oluşturma ve silme izni olup olmadığını güvenli biçimde test eder."""
    try:
        directory.mkdir(parents=True, exist_ok=True)
        probe_file = directory / f".write_probe_{uuid.uuid4().hex}"
        probe_file.write_text("ok", encoding="utf-8")
        probe_file.unlink(missing_ok=True)
        return True
    except OSError:
        return False


def _get_fallback_appdata_root() -> Path:
    """Program Files gibi salt okunur kurulumlarda kullanıcı bazlı yerel uygulama dizinini döner."""
    if os.name == "nt":
        local_appdata = os.environ.get("LOCALAPPDATA")
        if local_appdata:
            return Path(local_appdata) / APP_NAME
        return Path.home() / "AppData" / "Local" / APP_NAME
    return Path.home() / ".local" / "share" / APP_NAME


@lru_cache(maxsize=8)
def get_writable_dir(subfolder: str = "temp_workspace") -> Path:
    """Yazma izni olan çalışma dizinini döner.

    Önce `.exe` (veya proje) dizini içindeki hedef alt klasörü test eder.
    İzin yoksa (örn. C:\\Program Files\\OfflinePDF2Word) otomatik olarak
    `%LOCALAPPDATA%\\OfflinePDF2Word\\<alt_klasor>` konumuna geçer.
    """
    exe_candidate = get_exe_dir() / subfolder
    if _is_dir_writable(exe_candidate):
        return exe_candidate

    mapped_subfolder = "temp" if subfolder == "temp_workspace" else subfolder
    appdata_candidate = _get_fallback_appdata_root() / mapped_subfolder
    appdata_candidate.mkdir(parents=True, exist_ok=True)
    logger.info(
        "Uygulama dizini salt okunur; yazılabilir dizin %s olarak ayarlandı.",
        appdata_candidate,
    )
    return appdata_candidate


def get_temp_workspace_dir() -> Path:
    """Geçici PDF, önizleme ve ara DOCX dosyalarının saklanacağı yazılabilir dizini döner."""
    return get_writable_dir("temp_workspace")


def get_logs_dir() -> Path:
    """Dönen günlük (RotatingFileHandler) dosyalarının yazılacağı dizini döner."""
    return get_writable_dir("logs")


def get_runtime_lock_path() -> Path:
    """Tek örnek (Single Instance) kilidi ve aktif port kaydı için dosya yolunu döner."""
    return get_writable_dir("runtime") / "instance.json"


def _discover_tessdata_dir(tesseract_exe: Path) -> Optional[Path]:
    """Verilen Tesseract ikilisi için en uygun `tessdata` klasörünü tespit eder."""
    candidates: List[Path] = [
        tesseract_exe.parent / "tessdata",
        get_resource_path("tesseract/tessdata"),
        get_exe_dir() / "tesseract" / "tessdata",
    ]
    env_prefix = os.environ.get("TESSDATA_PREFIX")
    if env_prefix:
        env_path = Path(env_prefix)
        candidates.append(env_path)
        candidates.append(env_path / "tessdata")

    if os.name != "nt":
        candidates.extend(
            [
                Path("/usr/share/tesseract-ocr/5/tessdata"),
                Path("/usr/share/tesseract-ocr/4.00/tessdata"),
                Path("/usr/share/tessdata"),
            ]
        )

    for cand in candidates:
        if cand.is_dir() and any(cand.glob("*.traineddata")):
            return cand
    return None


def _list_trained_languages(tessdata_dir: Optional[Path]) -> List[str]:
    """`tessdata` klasöründeki dil kodlarını (osd hariç) alfabetik listeler."""
    if not tessdata_dir or not tessdata_dir.is_dir():
        return []
    langs = [
        p.stem
        for p in tessdata_dir.glob("*.traineddata")
        if p.stem.lower() != "osd"
    ]
    return sorted(set(langs))


def detect_and_configure_tesseract() -> TesseractStatus:
    """Taşınabilir veya sistem Tesseract kurulumunu sırasıyla arar ve `pytesseract`'a bağlar."""
    exe_name = "tesseract.exe" if os.name == "nt" else "tesseract"
    search_candidates: List[tuple[Path, str]] = [
        (get_resource_path(f"tesseract/{exe_name}"), "bundled_meipass"),
        (get_exe_dir() / "tesseract" / exe_name, "portable_beside_exe"),
    ]

    which_cmd = shutil.which("tesseract")
    if which_cmd:
        search_candidates.append((Path(which_cmd), "system_path"))

    if os.name == "nt":
        for standard_win_path in (
            Path(r"C:\Program Files\Tesseract-OCR\tesseract.exe"),
            Path(r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe"),
        ):
            search_candidates.append((standard_win_path, "system_path"))

    found_exe: Optional[Path] = None
    found_source = "none"
    seen: set[str] = set()
    for candidate, source in search_candidates:
        resolved_key = str(candidate).lower()
        if resolved_key in seen:
            continue
        seen.add(resolved_key)
        if candidate.is_file():
            found_exe = candidate.resolve()
            found_source = source
            break

    if not found_exe:
        logger.info("Yerel Tesseract bulunamadı; RapidOCR (ONNX) motoru kullanılacak.")
        return TesseractStatus(available=False, source="none")

    tessdata_dir = _discover_tessdata_dir(found_exe)
    languages = _list_trained_languages(tessdata_dir)

    try:
        import pytesseract

        pytesseract.pytesseract.tesseract_cmd = str(found_exe)
    except Exception as exc:
        logger.warning("pytesseract yapılandırılamadı (%s); RapidOCR kullanılacak.", exc)
        return TesseractStatus(available=False, source="none")

    if tessdata_dir:
        os.environ["TESSDATA_PREFIX"] = str(tessdata_dir)

    if not languages:
        logger.warning(
            "Tesseract ikilisi bulundu (%s) ancak geçerli .traineddata dosyası yok; RapidOCR kullanılacak.",
            found_exe,
        )
        return TesseractStatus(
            available=False,
            cmd=str(found_exe),
            tessdata_dir=str(tessdata_dir) if tessdata_dir else None,
            languages=[],
            source=found_source,
        )

    logger.info(
        "Tesseract etkinleştirildi (%s): %s | Diller: %s",
        found_source,
        found_exe,
        ", ".join(languages),
    )
    return TesseractStatus(
        available=True,
        cmd=str(found_exe),
        tessdata_dir=str(tessdata_dir) if tessdata_dir else None,
        languages=languages,
        source=found_source,
    )
