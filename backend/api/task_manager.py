"""Görev yaşam döngüsü, SSE olay yayını, arka plan dönüştürme işçisi ve 30 dk TTL disk temizleyicisi."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import shutil
import threading
import time
import uuid
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, AsyncGenerator, Dict, List, Optional, Tuple

from backend.api.schemas import (
    FileResultSummary,
    TaskCompletionSummary,
    TaskPreAnalysisSummary,
    UploadedFileInfo,
)
from backend.core.analyzer import (
    DocumentAnalysis,
    PDFCorruptedError,
    PDFPasswordRequiredError,
    analyze_pdf,
    render_first_page_thumbnail,
)
from backend.core.converter import (
    ConversionCancelledError,
    ConversionMode,
    ConversionOptions,
    FlowMode,
    PDFToWordConverter,
)
from backend.core.paths import get_temp_workspace_dir

logger = logging.getLogger(__name__)

MAX_FILE_SIZE_BYTES = 200 * 1024 * 1024
TASK_TTL_SECONDS = 30 * 60
PDF_MAGIC_PREFIX = b"%PDF-"
_SAFE_FILENAME_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')
_HEX_ID_RE = re.compile(r"^[a-f0-9]{12,64}$")


class TaskNotFoundError(Exception):
    """Belirtilen task_id bulunamadığında fırlatılır."""


class FileNotFoundInTaskError(Exception):
    """Belirtilen file_id görev içinde bulunamadığında fırlatılır."""


class InvalidPDFUploadError(Exception):
    """Yüklenen dosya geçerli bir PDF olmadığında veya boyut sınırını aştığında fırlatılır."""


@dataclass
class TaskFileItem:
    file_id: str
    original_filename: str
    safe_stem: str
    pdf_path: Path
    thumb_path: Path
    size_bytes: int
    password: Optional[str] = None
    is_encrypted: bool = False
    needs_password: bool = False
    analysis: Optional[DocumentAnalysis] = None
    output_docx_path: Optional[Path] = None
    output_filename: Optional[str] = None


@dataclass
class ConversionTask:
    task_id: str
    task_dir: Path
    created_at: float = field(default_factory=time.time)
    last_activity_at: float = field(default_factory=time.time)
    status: str = "idle"
    files: List[TaskFileItem] = field(default_factory=list)
    cancel_event: threading.Event = field(default_factory=threading.Event)
    worker_task: Optional[asyncio.Task] = None
    download_path: Optional[Path] = None
    download_filename: Optional[str] = None
    is_zip: bool = False
    completion_summary: Optional[TaskCompletionSummary] = None
    error_message: Optional[str] = None
    last_progress_payload: Optional[Dict[str, Any]] = None
    subscribers: List[asyncio.Queue] = field(default_factory=list)

    def touch(self) -> None:
        self.last_activity_at = time.time()


def sanitize_filename(raw_name: str, fallback: str = "belge.pdf") -> str:
    base = Path(raw_name or fallback).name.strip()
    cleaned = _SAFE_FILENAME_RE.sub("_", base).strip(". ")
    if not cleaned:
        cleaned = fallback
    if not cleaned.lower().endswith(".pdf"):
        cleaned = f"{cleaned}.pdf"
    return cleaned[:160]


def validate_hex_id(value: str) -> str:
    if not _HEX_ID_RE.match(value):
        raise TaskNotFoundError("Geçersiz görev veya dosya kimliği.")
    return value


class TaskManager:
    def __init__(self, ttl_seconds: int = TASK_TTL_SECONDS) -> None:
        self._ttl_seconds = ttl_seconds
        self._tasks: Dict[str, ConversionTask] = {}
        self._lock = threading.RLock()
        self._converter = PDFToWordConverter()
        self._cleanup_task: Optional[asyncio.Task] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None

    def bind_event_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    async def start_ttl_janitor(self) -> None:
        if self._cleanup_task is not None and not self._cleanup_task.done():
            return
        self._loop = asyncio.get_running_loop()
        self._cleanup_task = asyncio.create_task(self._janitor_loop(), name="ttl_task_janitor")

    async def stop_ttl_janitor_and_cleanup_all(self) -> None:
        if self._cleanup_task is not None:
            self._cleanup_task.cancel()
            try:
                await self._cleanup_task
            except asyncio.CancelledError:
                pass
            self._cleanup_task = None
        self.cleanup_all_sync()

    async def _janitor_loop(self) -> None:
        while True:
            try:
                await asyncio.sleep(60)
                self.purge_expired_tasks()
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.warning("TTL temizleyici döngü uyarısı: %s", exc)

    def purge_expired_tasks(self) -> int:
        now = time.time()
        expired_ids: List[str] = []
        with self._lock:
            for tid, task in self._tasks.items():
                if task.status == "processing":
                    continue
                if (now - task.last_activity_at) >= self._ttl_seconds:
                    expired_ids.append(tid)

        for tid in expired_ids:
            self.delete_task(tid)

        workspace = get_temp_workspace_dir()
        if workspace.is_dir():
            active_dirs = set(self._tasks.keys())
            for child in workspace.iterdir():
                if not child.is_dir() or child.name in active_dirs:
                    continue
                try:
                    if (now - child.stat().st_mtime) >= self._ttl_seconds:
                        shutil.rmtree(child, ignore_errors=True)
                except OSError:
                    pass

        return len(expired_ids)

    def cleanup_all_sync(self) -> None:
        with self._lock:
            task_ids = list(self._tasks.keys())
        for tid in task_ids:
            try:
                self.delete_task(tid)
            except Exception:
                pass

        workspace = get_temp_workspace_dir()
        if workspace.is_dir():
            for child in workspace.iterdir():
                try:
                    if child.is_dir():
                        shutil.rmtree(child, ignore_errors=True)
                    else:
                        child.unlink(missing_ok=True)
                except OSError:
                    pass

    def create_task(self) -> ConversionTask:
        task_id = uuid.uuid4().hex
        task_dir = get_temp_workspace_dir() / task_id
        (task_dir / "inputs").mkdir(parents=True, exist_ok=True)
        (task_dir / "thumbs").mkdir(parents=True, exist_ok=True)
        (task_dir / "outputs").mkdir(parents=True, exist_ok=True)
        (task_dir / "work").mkdir(parents=True, exist_ok=True)

        task = ConversionTask(task_id=task_id, task_dir=task_dir)
        with self._lock:
            self._tasks[task_id] = task
        return task

    def get_task(self, task_id: str) -> ConversionTask:
        validate_hex_id(task_id)
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None:
                raise TaskNotFoundError("Görev bulunamadı veya süresi doldu.")
            task.touch()
            return task

    def _build_file_info(self, task_id: str, item: TaskFileItem) -> UploadedFileInfo:
        thumb_url = (
            f"/api/tasks/{task_id}/thumb/{item.file_id}"
            if item.thumb_path.is_file() and not item.needs_password
            else None
        )
        if item.analysis is None:
            return UploadedFileInfo(
                file_id=item.file_id,
                filename=item.original_filename,
                size_bytes=item.size_bytes,
                is_encrypted=item.is_encrypted,
                needs_password=item.needs_password,
                thumbnail_url=thumb_url,
            )

        an = item.analysis
        return UploadedFileInfo(
            file_id=item.file_id,
            filename=item.original_filename,
            size_bytes=item.size_bytes,
            page_count=an.page_count,
            is_encrypted=an.is_encrypted or item.is_encrypted,
            needs_password=item.needs_password,
            scanned_pages=an.scanned_pages,
            broken_encoding_pages=an.broken_encoding_pages,
            complex_pages=an.complex_pages,
            simple_pages=an.simple_pages,
            needs_ocr=an.needs_ocr,
            has_broken_encoding=an.has_broken_encoding,
            thumbnail_url=thumb_url,
        )

    def build_summary(self, task: ConversionTask) -> TaskPreAnalysisSummary:
        total_files = len(task.files)
        total_pages = 0
        total_scanned = 0
        total_broken = 0
        any_locked = False

        for item in task.files:
            if item.needs_password:
                any_locked = True
            if item.analysis is not None:
                total_pages += item.analysis.page_count
                total_scanned += len(item.analysis.scanned_pages)
                total_broken += len(item.analysis.broken_encoding_pages)

        any_needs_ocr = (total_scanned > 0) or (total_broken > 0)
        return TaskPreAnalysisSummary(
            total_files=total_files,
            total_pages=total_pages,
            total_scanned_pages=total_scanned,
            total_broken_encoding_pages=total_broken,
            any_needs_ocr=any_needs_ocr,
            any_broken_encoding=(total_broken > 0),
            any_locked=any_locked,
            recommended_mode="local_ocr_accurate" if any_needs_ocr else "no_ocr",
        )

    async def save_and_analyze_upload(
        self,
        task: ConversionTask,
        original_filename: str,
        file_stream: Any,
    ) -> UploadedFileInfo:
        safe_name = sanitize_filename(original_filename)
        file_id = uuid.uuid4().hex[:16]
        pdf_path = task.task_dir / "inputs" / f"{file_id}.pdf"
        thumb_path = task.task_dir / "thumbs" / f"{file_id}.png"

        size_bytes = 0
        header_checked = False

        try:
            with pdf_path.open("wb") as out_f:
                while True:
                    chunk = await file_stream.read(1024 * 1024)
                    if not chunk:
                        break
                    if not header_checked:
                        header_checked = True
                        if not chunk.lstrip().startswith(PDF_MAGIC_PREFIX):
                            raise InvalidPDFUploadError(
                                f"'{safe_name}' geçerli bir PDF dosyası değil (PDF başlık imzası bulunamadı)."
                            )
                    size_bytes += len(chunk)
                    if size_bytes > MAX_FILE_SIZE_BYTES:
                        raise InvalidPDFUploadError(
                            f"'{safe_name}' maksimum {MAX_FILE_SIZE_BYTES // (1024 * 1024)} MB sınırını aşıyor."
                        )
                    out_f.write(chunk)

            if size_bytes == 0:
                raise InvalidPDFUploadError(f"'{safe_name}' boş bir dosya.")
        except Exception:
            pdf_path.unlink(missing_ok=True)
            raise

        safe_stem = Path(safe_name).stem or f"belge_{file_id[:6]}"
        item = TaskFileItem(
            file_id=file_id,
            original_filename=safe_name,
            safe_stem=safe_stem,
            pdf_path=pdf_path,
            thumb_path=thumb_path,
            size_bytes=size_bytes,
        )

        try:
            analysis = await asyncio.to_thread(analyze_pdf, pdf_path, None)
            await asyncio.to_thread(render_first_page_thumbnail, pdf_path, thumb_path, None, 360)
            item.analysis = analysis
            item.is_encrypted = analysis.is_encrypted
            item.needs_password = False
        except PDFPasswordRequiredError:
            item.is_encrypted = True
            item.needs_password = True
        except PDFCorruptedError as exc:
            pdf_path.unlink(missing_ok=True)
            raise InvalidPDFUploadError(str(exc)) from exc

        with self._lock:
            task.files.append(item)
            task.touch()

        return self._build_file_info(task.task_id, item)

    async def unlock_file(
        self,
        task: ConversionTask,
        file_id: str,
        password: str,
    ) -> UploadedFileInfo:
        validate_hex_id(file_id)
        target: Optional[TaskFileItem] = None
        with self._lock:
            for item in task.files:
                if item.file_id == file_id:
                    target = item
                    break
        if target is None:
            raise FileNotFoundInTaskError("Dosya görev kuyruğunda bulunamadı.")

        analysis = await asyncio.to_thread(analyze_pdf, target.pdf_path, password)
        await asyncio.to_thread(render_first_page_thumbnail, target.pdf_path, target.thumb_path, password, 360)

        with self._lock:
            target.password = password
            target.analysis = analysis
            target.is_encrypted = True
            target.needs_password = False
            task.touch()

        return self._build_file_info(task.task_id, target)

    def remove_file(self, task: ConversionTask, file_id: str) -> TaskPreAnalysisSummary:
        validate_hex_id(file_id)
        with self._lock:
            if task.status == "processing":
                raise RuntimeError("Dönüştürme devam ederken dosya kaldırılamaz.")
            found_idx = -1
            for idx, item in enumerate(task.files):
                if item.file_id == file_id:
                    found_idx = idx
                    break
            if found_idx < 0:
                raise FileNotFoundInTaskError("Kaldırılacak dosya bulunamadı.")
            removed = task.files.pop(found_idx)
            task.touch()

        removed.pdf_path.unlink(missing_ok=True)
        removed.thumb_path.unlink(missing_ok=True)
        return self.build_summary(task)

    def get_thumbnail_path(self, task: ConversionTask, file_id: str) -> Path:
        validate_hex_id(file_id)
        with self._lock:
            for item in task.files:
                if item.file_id == file_id:
                    if item.thumb_path.is_file():
                        return item.thumb_path
                    raise FileNotFoundInTaskError("Önizleme görseli henüz oluşturulmadı.")
        raise FileNotFoundInTaskError("Dosya bulunamadı.")

    def _publish_event(self, task: ConversionTask, event_type: str, data: Dict[str, Any]) -> None:
        payload = {"event": event_type, "data": data}
        if event_type == "progress":
            task.last_progress_payload = data

        def _dispatch() -> None:
            for q in list(task.subscribers):
                try:
                    q.put_nowait(payload)
                except asyncio.QueueFull:
                    pass

        loop = self._loop
        if loop is not None and loop.is_running():
            loop.call_soon_threadsafe(_dispatch)
        else:
            _dispatch()

    async def subscribe_events(self, task: ConversionTask) -> AsyncGenerator[str, None]:
        queue: asyncio.Queue = asyncio.Queue(maxsize=256)
        with self._lock:
            task.subscribers.append(queue)
            current_status = task.status
            last_prog = task.last_progress_payload
            summary = task.completion_summary
            err_msg = task.error_message

        try:
            if current_status == "completed" and summary is not None:
                yield self._format_sse("completed", summary.model_dump())
                return
            if current_status == "cancelled":
                yield self._format_sse("cancelled", {"message": "Dönüştürme kullanıcı tarafından iptal edildi."})
                return
            if current_status == "error":
                yield self._format_sse("error", {"message": err_msg or "Dönüştürme sırasında hata oluştu."})
                return
            if last_prog is not None:
                yield self._format_sse("progress", last_prog)

            while True:
                try:
                    item = await asyncio.wait_for(queue.get(), timeout=15.0)
                    ev = item["event"]
                    yield self._format_sse(ev, item["data"])
                    if ev in ("completed", "cancelled", "error"):
                        break
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
                    if task.status == "completed" and task.completion_summary is not None:
                        yield self._format_sse("completed", task.completion_summary.model_dump())
                        break
                    if task.status == "cancelled":
                        yield self._format_sse("cancelled", {"message": "Dönüştürme kullanıcı tarafından iptal edildi."})
                        break
                    if task.status == "error":
                        yield self._format_sse("error", {"message": task.error_message or "Dönüştürme sırasında hata oluştu."})
                        break
                    if task.worker_task is not None and task.worker_task.done() and task.status == "processing":
                        yield self._format_sse("error", {"message": "Arka plan dönüştürme işçisi beklenmedik şekilde sonlandı."})
                        break
        finally:
            with self._lock:
                if queue in task.subscribers:
                    task.subscribers.remove(queue)

    @staticmethod
    def _format_sse(event_name: str, payload: Dict[str, Any]) -> str:
        encoded = json.dumps(payload, ensure_ascii=False)
        return f"event: {event_name}\ndata: {encoded}\n\n"

    async def start_processing(
        self,
        task: ConversionTask,
        mode: str,
        flow_mode: str,
        ocr_lang: str,
        global_password: Optional[str] = None,
        per_file_passwords: Optional[Dict[str, str]] = None,
    ) -> None:
        per_file_passwords = per_file_passwords or {}
        with self._lock:
            if not task.files:
                raise InvalidPDFUploadError("Dönüştürülecek en az bir PDF dosyası eklemelisiniz.")
            if task.status == "processing":
                raise RuntimeError("Bu görev zaten işleniyor.")
            files_snapshot = list(task.files)

        for item in files_snapshot:
            if item.needs_password:
                candidate_pw = per_file_passwords.get(item.file_id) or global_password
                if not candidate_pw:
                    raise PDFPasswordRequiredError(f"{item.file_id}::{item.original_filename}")
                await self.unlock_file(task, item.file_id, candidate_pw)

        with self._lock:
            task.status = "processing"
            task.cancel_event.clear()
            task.error_message = None
            task.completion_summary = None
            task.download_path = None
            task.touch()

        self._loop = asyncio.get_running_loop()
        task.worker_task = asyncio.create_task(
            self._run_task_pipeline(task, mode, flow_mode, ocr_lang),
            name=f"convert_{task.task_id[:8]}",
        )

    def _unique_output_name(self, stem: str, used_names: set[str]) -> str:
        base = f"{stem}.docx"
        if base.lower() not in used_names:
            used_names.add(base.lower())
            return base
        counter = 2
        while True:
            cand = f"{stem}_{counter}.docx"
            if cand.lower() not in used_names:
                used_names.add(cand.lower())
                return cand
            counter += 1

    async def _run_task_pipeline(
        self,
        task: ConversionTask,
        mode: str,
        flow_mode: str,
        ocr_lang: str,
    ) -> None:
        overall_start = time.perf_counter()
        files_list = list(task.files)
        total_files = len(files_list)
        file_summaries: List[FileResultSummary] = []
        used_output_names: set[str] = set()
        all_warnings: List[str] = []
        engines_used: List[str] = []

        try:
            for f_idx, item in enumerate(files_list):
                if task.cancel_event.is_set():
                    raise ConversionCancelledError("Dönüştürme kullanıcı tarafından iptal edildi.")

                out_filename = self._unique_output_name(item.safe_stem, used_output_names)
                out_path = task.task_dir / "outputs" / f"{item.file_id}.docx"
                item_work_dir = task.task_dir / "work" / item.file_id
                item_work_dir.mkdir(parents=True, exist_ok=True)

                def _progress_cb(
                    cur_page: int,
                    tot_pages: int,
                    msg: str,
                    file_pct: float,
                    _f_idx: int = f_idx,
                    _fname: str = item.original_filename,
                ) -> None:
                    overall_pct = ((_f_idx + (file_pct / 100.0)) / float(max(1, total_files))) * 96.0
                    self._publish_event(
                        task,
                        "progress",
                        {
                            "percent": round(min(99.0, overall_pct), 1),
                            "file_index": _f_idx + 1,
                            "total_files": total_files,
                            "filename": _fname,
                            "current_page": cur_page,
                            "total_pages": tot_pages,
                            "message": msg,
                        },
                    )

                options = ConversionOptions(
                    mode=ConversionMode(mode),
                    flow_mode=FlowMode(flow_mode),
                    ocr_lang=ocr_lang,
                    password=item.password,
                    dpi=300,
                )

                result = await asyncio.to_thread(
                    self._converter.convert,
                    item.pdf_path,
                    out_path,
                    item_work_dir,
                    options,
                    item.analysis,
                    _progress_cb,
                    task.cancel_event.is_set,
                )

                item.output_docx_path = result.output_docx
                item.output_filename = out_filename
                st = result.stats
                if st.ocr_engine_used and st.ocr_engine_used != "none" and st.ocr_engine_used not in engines_used:
                    engines_used.append(st.ocr_engine_used)
                for w_msg in st.warnings:
                    if w_msg not in all_warnings:
                        all_warnings.append(w_msg)

                file_summaries.append(
                    FileResultSummary(
                        file_id=item.file_id,
                        original_filename=item.original_filename,
                        output_filename=out_filename,
                        total_pages=st.total_pages,
                        digital_pages=st.digital_pages,
                        ocr_pages=st.ocr_pages,
                        broken_encoding_pages=st.broken_encoding_pages,
                        tables_detected=st.tables_detected,
                        figures_detected=st.figures_detected,
                        headers_footers_extracted=st.headers_footers_extracted,
                        elapsed_seconds=st.elapsed_seconds,
                        ocr_engine_used=st.ocr_engine_used,
                        warnings=st.warnings,
                    )
                )

            if task.cancel_event.is_set():
                raise ConversionCancelledError("Dönüştürme kullanıcı tarafından iptal edildi.")

            if total_files == 1:
                only_item = files_list[0]
                download_path = only_item.output_docx_path
                download_name = only_item.output_filename or "cikti.docx"
                is_zip = False
            else:
                self._publish_event(
                    task,
                    "progress",
                    {
                        "percent": 98.0,
                        "file_index": total_files,
                        "total_files": total_files,
                        "filename": "Arşiv hazırlanıyor...",
                        "current_page": 0,
                        "total_pages": 0,
                        "message": f"{total_files} adet .docx dosyası ZIP arşivinde paketleniyor...",
                    },
                )
                zip_path = task.task_dir / "outputs" / f"Word_Belge_Paketi_{task.task_id[:6]}.zip"
                await asyncio.to_thread(self._create_zip_archive, files_list, zip_path)
                download_path = zip_path
                download_name = "PDF_Word_Donusturulenler.zip"
                is_zip = True

            elapsed_total = round(time.perf_counter() - overall_start, 2)
            completion = TaskCompletionSummary(
                task_id=task.task_id,
                total_files=total_files,
                total_pages=sum(s.total_pages for s in file_summaries),
                digital_pages=sum(s.digital_pages for s in file_summaries),
                ocr_pages=sum(s.ocr_pages for s in file_summaries),
                broken_encoding_pages=sum(s.broken_encoding_pages for s in file_summaries),
                tables_detected=sum(s.tables_detected for s in file_summaries),
                figures_detected=sum(s.figures_detected for s in file_summaries),
                headers_footers_extracted=any(s.headers_footers_extracted for s in file_summaries),
                elapsed_seconds=elapsed_total,
                ocr_engines_used=engines_used,
                warnings=all_warnings,
                download_filename=download_name,
                is_zip=is_zip,
                download_url=f"/api/tasks/{task.task_id}/download",
                files=file_summaries,
            )

            with self._lock:
                task.download_path = download_path
                task.download_filename = download_name
                task.is_zip = is_zip
                task.completion_summary = completion
                task.status = "completed"
                task.touch()

            self._publish_event(task, "completed", completion.model_dump())

        except (ConversionCancelledError, asyncio.CancelledError) as exc:
            with self._lock:
                task.status = "cancelled"
                task.touch()
            msg = str(exc) if isinstance(exc, ConversionCancelledError) else "Dönüştürme görevi iptal edildi."
            self._publish_event(task, "cancelled", {"message": msg})
            if isinstance(exc, asyncio.CancelledError):
                raise
        except Exception as exc:
            logger.exception("Görev %s dönüştürme hatası: %s", task.task_id, exc)
            with self._lock:
                task.status = "error"
                task.error_message = f"Dönüştürme sırasında beklenmeyen bir hata oluştu: {exc}"
                task.touch()
            self._publish_event(task, "error", {"message": task.error_message})

    @staticmethod
    def _create_zip_archive(files_list: List[TaskFileItem], zip_path: Path) -> None:
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for item in files_list:
                if item.output_docx_path and item.output_docx_path.is_file():
                    zf.write(item.output_docx_path, arcname=item.output_filename or f"{item.safe_stem}.docx")

    def cancel_task(self, task: ConversionTask) -> str:
        with self._lock:
            task.cancel_event.set()
            task.touch()
            if task.status == "processing":
                return "cancelling"
            task.status = "cancelled"
            return "cancelled"

    def get_download_info(self, task: ConversionTask) -> Tuple[Path, str, bool]:
        with self._lock:
            if task.status != "completed" or not task.download_path or not task.download_path.is_file():
                raise FileNotFoundInTaskError("İndirilebilir çıktı dosyası henüz hazır değil.")
            task.touch()
            return task.download_path, task.download_filename or "cikti.docx", task.is_zip

    def delete_task(self, task_id: str) -> bool:
        validate_hex_id(task_id)
        with self._lock:
            task = self._tasks.pop(task_id, None)

        if task is not None:
            task.cancel_event.set()
            if task.worker_task and not task.worker_task.done():
                task.worker_task.cancel()
            shutil.rmtree(task.task_dir, ignore_errors=True)
            return True

        orphan_dir = get_temp_workspace_dir() / task_id
        if orphan_dir.is_dir():
            shutil.rmtree(orphan_dir, ignore_errors=True)
            return True
        return False


_task_manager_instance = TaskManager()


def get_task_manager() -> TaskManager:
    return _task_manager_instance
