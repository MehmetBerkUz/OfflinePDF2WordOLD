"""FastAPI uç noktaları için Pydantic v2 istek ve yanıt şemaları."""

from __future__ import annotations

from typing import Dict, List, Literal, Optional

from pydantic import BaseModel, Field


class TesseractHealthSchema(BaseModel):
    available: bool
    source: str
    languages: List[str] = Field(default_factory=list)
    has_turkish: bool = False
    has_english: bool = False


class RapidOCRHealthSchema(BaseModel):
    available: bool


class OCRHealthSchema(BaseModel):
    tesseract: TesseractHealthSchema
    rapidocr: RapidOCRHealthSchema
    default_ocr_mode: str
    any_ocr_available: bool


class HealthResponse(BaseModel):
    status: str = "ok"
    app_name: str = "OfflinePDF2Word"
    offline_only: bool = True
    max_file_size_mb: int = 200
    ttl_minutes: int = 30
    ocr: OCRHealthSchema


class TaskStartResponse(BaseModel):
    task_id: str
    ttl_minutes: int = 30


class UploadedFileInfo(BaseModel):
    file_id: str
    filename: str
    size_bytes: int
    page_count: int = 0
    is_encrypted: bool = False
    needs_password: bool = False
    scanned_pages: List[int] = Field(default_factory=list)
    broken_encoding_pages: List[int] = Field(default_factory=list)
    complex_pages: List[int] = Field(default_factory=list)
    simple_pages: List[int] = Field(default_factory=list)
    needs_ocr: bool = False
    has_broken_encoding: bool = False
    thumbnail_url: Optional[str] = None


class TaskPreAnalysisSummary(BaseModel):
    total_files: int = 0
    total_pages: int = 0
    total_scanned_pages: int = 0
    total_broken_encoding_pages: int = 0
    any_needs_ocr: bool = False
    any_broken_encoding: bool = False
    any_locked: bool = False
    recommended_mode: str = "no_ocr"


class LockedFileRef(BaseModel):
    file_id: str
    filename: str


class UploadResponse(BaseModel):
    task_id: str
    uploaded: List[UploadedFileInfo] = Field(default_factory=list)
    locked_files: List[LockedFileRef] = Field(default_factory=list)
    summary: TaskPreAnalysisSummary


class UnlockRequest(BaseModel):
    file_id: str = Field(..., min_length=8, max_length=64)
    password: str = Field(..., min_length=1, max_length=256)


class UnlockResponse(BaseModel):
    task_id: str
    file: UploadedFileInfo
    summary: TaskPreAnalysisSummary


class RemoveFileResponse(BaseModel):
    task_id: str
    removed_file_id: str
    summary: TaskPreAnalysisSummary


class ProcessRequest(BaseModel):
    mode: Literal["no_ocr", "local_ocr_accurate", "local_ocr_fast"] = "local_ocr_accurate"
    flow_mode: Literal["flowing", "exact"] = "flowing"
    ocr_lang: Literal["tur", "eng", "tur+eng"] = "tur+eng"
    password: Optional[str] = None
    passwords: Dict[str, str] = Field(default_factory=dict)


class ProcessStartResponse(BaseModel):
    task_id: str
    status: str = "processing"


class CancelResponse(BaseModel):
    task_id: str
    status: str


class FileResultSummary(BaseModel):
    file_id: str
    original_filename: str
    output_filename: str
    total_pages: int
    digital_pages: int
    ocr_pages: int
    broken_encoding_pages: int
    tables_detected: int
    figures_detected: int
    headers_footers_extracted: bool
    elapsed_seconds: float
    ocr_engine_used: str
    warnings: List[str] = Field(default_factory=list)


class TaskCompletionSummary(BaseModel):
    task_id: str
    total_files: int
    total_pages: int
    digital_pages: int
    ocr_pages: int
    broken_encoding_pages: int
    tables_detected: int
    figures_detected: int
    headers_footers_extracted: bool
    elapsed_seconds: float
    ocr_engines_used: List[str] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)
    download_filename: str
    is_zip: bool
    download_url: str
    files: List[FileResultSummary] = Field(default_factory=list)


class DeleteTaskResponse(BaseModel):
    task_id: str
    cleaned: bool = True
    message: str = "Geçici dosyalar diskten kalıcı olarak temizlendi."
