"""Yerel FastAPI sunucusu: tüm PDF -> Word REST/SSE uç noktaları ve sıfır-CDN statik ön yüz sunumu."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from typing import List
from urllib.parse import quote

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from backend.api.schemas import (
    CancelResponse,
    DeleteTaskResponse,
    HealthResponse,
    LockedFileRef,
    OCRHealthSchema,
    ProcessRequest,
    ProcessStartResponse,
    RapidOCRHealthSchema,
    RemoveFileResponse,
    TaskStartResponse,
    TesseractHealthSchema,
    UnlockRequest,
    UnlockResponse,
    UploadResponse,
)
from backend.api.task_manager import (
    MAX_FILE_SIZE_BYTES,
    TASK_TTL_SECONDS,
    FileNotFoundInTaskError,
    InvalidPDFUploadError,
    TaskNotFoundError,
    get_task_manager,
)
from backend.core.analyzer import PDFInvalidPasswordError, PDFPasswordRequiredError
from backend.core.ocr_engine import get_ocr_manager
from backend.core.paths import APP_NAME, get_resource_path

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    ocr_manager = get_ocr_manager()
    logger.info("Yerel OCR durumu hazır: %s", ocr_manager.get_health_info())

    tm = get_task_manager()
    await tm.start_ttl_janitor()
    try:
        yield
    finally:
        logger.info("Sunucu kapatılıyor; tüm geçici dosyalar diskten temizleniyor...")
        await tm.stop_ttl_janitor_and_cleanup_all()


app = FastAPI(
    title="Offline PDF -> Word (.docx) Dönüştürücü",
    description="%100 çevrimdışı yerel PDF'ten düzenlenebilir OOXML (.docx) dönüştürme motoru.",
    version="1.0.0",
    docs_url=None,
    redoc_url=None,
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://127.0.0.1",
        "http://localhost",
    ],
    allow_origin_regex=r"^http://(127\.0\.0\.1|localhost)(:\d+)?$",
    allow_credentials=False,
    allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
    allow_headers=["*"],
)


def _content_disposition_attachment(filename: str) -> str:
    ascii_fallback = filename.encode("ascii", errors="ignore").decode("ascii").strip() or "belge.docx"
    ascii_fallback = ascii_fallback.replace('"', "")
    utf8_encoded = quote(filename, safe="")
    return f"attachment; filename=\"{ascii_fallback}\"; filename*=UTF-8''{utf8_encoded}"


@app.get("/api/health", response_model=HealthResponse)
async def health_check() -> HealthResponse:
    info = get_ocr_manager().get_health_info()
    return HealthResponse(
        status="ok",
        app_name=APP_NAME,
        offline_only=True,
        max_file_size_mb=MAX_FILE_SIZE_BYTES // (1024 * 1024),
        ttl_minutes=TASK_TTL_SECONDS // 60,
        ocr=OCRHealthSchema(
            tesseract=TesseractHealthSchema(**info["tesseract"]),
            rapidocr=RapidOCRHealthSchema(**info["rapidocr"]),
            default_ocr_mode=info["default_ocr_mode"],
            any_ocr_available=info["any_ocr_available"],
        ),
    )


@app.post("/api/tasks/start", response_model=TaskStartResponse)
async def start_task() -> TaskStartResponse:
    tm = get_task_manager()
    task = tm.create_task()
    return TaskStartResponse(task_id=task.task_id, ttl_minutes=TASK_TTL_SECONDS // 60)


@app.post("/api/tasks/{task_id}/upload", response_model=UploadResponse)
async def upload_pdfs(task_id: str, files: List[UploadFile] = File(...)):
    tm = get_task_manager()
    try:
        task = tm.get_task(task_id)
    except TaskNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    if not files:
        raise HTTPException(status_code=400, detail="En az bir PDF dosyası seçilmelidir.")

    uploaded_infos = []
    locked_refs: List[LockedFileRef] = []

    for up_file in files:
        try:
            info = await tm.save_and_analyze_upload(
                task=task,
                original_filename=up_file.filename or "belge.pdf",
                file_stream=up_file,
            )
            uploaded_infos.append(info)
            if info.needs_password:
                locked_refs.append(LockedFileRef(file_id=info.file_id, filename=info.filename))
        except InvalidPDFUploadError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        finally:
            await up_file.close()

    summary = tm.build_summary(task)
    payload = UploadResponse(
        task_id=task.task_id,
        uploaded=uploaded_infos,
        locked_files=locked_refs,
        summary=summary,
    )

    if len(uploaded_infos) == 1 and locked_refs:
        return JSONResponse(
            status_code=423,
            content={
                "detail": f"'{locked_refs[0].filename}' parola ile korunuyor. Devam etmek için PDF parolasını girin.",
                "code": "PASSWORD_REQUIRED",
                **payload.model_dump(),
            },
        )

    return payload


@app.post("/api/tasks/{task_id}/unlock", response_model=UnlockResponse)
async def unlock_encrypted_pdf(task_id: str, body: UnlockRequest):
    tm = get_task_manager()
    try:
        task = tm.get_task(task_id)
        file_info = await tm.unlock_file(task, body.file_id, body.password)
        summary = tm.build_summary(task)
        return UnlockResponse(task_id=task.task_id, file=file_info, summary=summary)
    except TaskNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except FileNotFoundInTaskError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PDFInvalidPasswordError:
        return JSONResponse(
            status_code=423,
            content={
                "detail": "Girilen PDF parolası hatalı. Lütfen kontrol edip tekrar deneyin.",
                "code": "INVALID_PASSWORD",
                "file_id": body.file_id,
            },
        )
    except PDFPasswordRequiredError:
        return JSONResponse(
            status_code=423,
            content={
                "detail": "Bu PDF dosyasını açmak için parola gereklidir.",
                "code": "PASSWORD_REQUIRED",
                "file_id": body.file_id,
            },
        )


@app.delete("/api/tasks/{task_id}/files/{file_id}", response_model=RemoveFileResponse)
async def remove_uploaded_file(task_id: str, file_id: str) -> RemoveFileResponse:
    tm = get_task_manager()
    try:
        task = tm.get_task(task_id)
        summary = tm.remove_file(task, file_id)
        return RemoveFileResponse(task_id=task.task_id, removed_file_id=file_id, summary=summary)
    except (TaskNotFoundError, FileNotFoundInTaskError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.get("/api/tasks/{task_id}/thumb/{file_id}")
async def get_thumbnail(task_id: str, file_id: str):
    tm = get_task_manager()
    try:
        task = tm.get_task(task_id)
        thumb_path = tm.get_thumbnail_path(task, file_id)
        return FileResponse(
            path=str(thumb_path),
            media_type="image/png",
            headers={"Cache-Control": "no-store"},
        )
    except (TaskNotFoundError, FileNotFoundInTaskError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/tasks/{task_id}/process", response_model=ProcessStartResponse)
async def process_task(task_id: str, body: ProcessRequest):
    tm = get_task_manager()
    try:
        task = tm.get_task(task_id)
        await tm.start_processing(
            task=task,
            mode=body.mode,
            flow_mode=body.flow_mode,
            ocr_lang=body.ocr_lang,
            global_password=body.password,
            per_file_passwords=body.passwords,
        )
        return ProcessStartResponse(task_id=task.task_id, status="processing")
    except TaskNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except InvalidPDFUploadError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except PDFPasswordRequiredError as exc:
        parts = str(exc).split("::", 1)
        f_id = parts[0] if len(parts) == 2 else ""
        fname = parts[1] if len(parts) == 2 else "Şifreli PDF"
        return JSONResponse(
            status_code=423,
            content={
                "detail": f"'{fname}' dosyası parola korumalı. Dönüştürmeyi başlatmadan önce kilidi açın.",
                "code": "PASSWORD_REQUIRED",
                "file_id": f_id,
                "filename": fname,
            },
        )
    except PDFInvalidPasswordError:
        return JSONResponse(
            status_code=423,
            content={
                "detail": "Girilen PDF parolası hatalı.",
                "code": "INVALID_PASSWORD",
            },
        )


@app.post("/api/tasks/{task_id}/cancel", response_model=CancelResponse)
async def cancel_task(task_id: str) -> CancelResponse:
    tm = get_task_manager()
    try:
        task = tm.get_task(task_id)
        new_status = tm.cancel_task(task)
        return CancelResponse(task_id=task.task_id, status=new_status)
    except TaskNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.get("/api/tasks/{task_id}/events")
async def stream_task_events(task_id: str):
    tm = get_task_manager()
    try:
        task = tm.get_task(task_id)
    except TaskNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    return StreamingResponse(
        tm.subscribe_events(task),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.get("/api/tasks/{task_id}/download")
async def download_result(task_id: str):
    tm = get_task_manager()
    try:
        task = tm.get_task(task_id)
        file_path, filename, is_zip = tm.get_download_info(task)
    except (TaskNotFoundError, FileNotFoundInTaskError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    media_type = (
        "application/zip"
        if is_zip
        else "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    )
    return FileResponse(
        path=str(file_path),
        media_type=media_type,
        headers={
            "Content-Disposition": _content_disposition_attachment(filename),
            "Cache-Control": "no-store",
        },
    )


@app.delete("/api/tasks/{task_id}", response_model=DeleteTaskResponse)
async def delete_task(task_id: str) -> DeleteTaskResponse:
    tm = get_task_manager()
    try:
        cleaned = tm.delete_task(task_id)
    except TaskNotFoundError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return DeleteTaskResponse(
        task_id=task_id,
        cleaned=cleaned,
        message="Tüm geçici PDF, önizleme ve çıktı dosyaları diskten kalıcı olarak silindi.",
    )


_frontend_dir = get_resource_path("frontend")
if _frontend_dir.is_dir():
    app.mount("/", StaticFiles(directory=str(_frontend_dir), html=True), name="frontend")
