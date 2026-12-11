"""Konsolsuz Windows masaüstü başlatıcısı: dinamik port, tek örnek koruması, sistem tepsisi ve temiz çıkış."""

from __future__ import annotations

import argparse
import ctypes
import json
import logging
from logging.handlers import RotatingFileHandler
import multiprocessing
import os
import signal
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path
from typing import Optional

from PIL import Image, ImageDraw
import uvicorn

from backend.api.main import app as fastapi_app
from backend.api.task_manager import get_task_manager
from backend.core.paths import (
    APP_NAME,
    get_logs_dir,
    get_resource_path,
    get_runtime_lock_path,
    is_frozen,
)

HOST = "127.0.0.1"
WINDOWS_MUTEX_NAME = "Local\\OfflinePDF2Word_SingleInstance_Mutex_v1"
ERROR_ALREADY_EXISTS = 183


def _ensure_safe_stdio() -> None:
    """PyInstaller `console=False` modunda `None` olan stdout/stderr akışlarını güvene alır."""
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")


def setup_logging(dev_mode: bool = False) -> logging.Logger:
    logs_dir = get_logs_dir()
    log_file = logs_dir / "offline_pdf2word.log"

    root_logger = logging.getLogger()
    root_logger.setLevel(logging.INFO)
    root_logger.handlers.clear()

    formatter = logging.Formatter(
        fmt="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    file_handler = RotatingFileHandler(
        filename=str(log_file),
        maxBytes=5 * 1024 * 1024,
        backupCount=3,
        encoding="utf-8",
    )
    file_handler.setFormatter(formatter)
    root_logger.addHandler(file_handler)

    if dev_mode and not is_frozen():
        stream_handler = logging.StreamHandler(sys.stdout)
        stream_handler.setFormatter(formatter)
        root_logger.addHandler(stream_handler)

    return logging.getLogger("launcher")


def find_free_port(host: str = HOST) -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((host, 0))
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        return int(sock.getsockname()[1])


def _http_health_ok(url: str, timeout: float = 1.2) -> bool:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(f"{url}/api/health", timeout=timeout) as resp:
            return resp.status == 200
    except (urllib.error.URLError, TimeoutError, OSError):
        return False


class SingleInstanceGuard:
    def __init__(self) -> None:
        self._mutex_handle: Optional[int] = None
        self._lock_file: Path = get_runtime_lock_path()

    def try_acquire_or_get_existing_url(self) -> Optional[str]:
        already_exists = False

        if os.name == "nt":
            kernel32 = ctypes.windll.kernel32
            handle = kernel32.CreateMutexW(None, False, WINDOWS_MUTEX_NAME)
            last_err = kernel32.GetLastError()
            if handle:
                self._mutex_handle = int(handle)
                if last_err == ERROR_ALREADY_EXISTS:
                    already_exists = True

        if self._lock_file.is_file():
            try:
                data = json.loads(self._lock_file.read_text(encoding="utf-8"))
                existing_url = str(data.get("url") or "")
                if existing_url and _http_health_ok(existing_url, timeout=1.0):
                    return existing_url
            except Exception:
                pass

        if already_exists:
            for _ in range(15):
                time.sleep(0.2)
                if self._lock_file.is_file():
                    try:
                        data = json.loads(self._lock_file.read_text(encoding="utf-8"))
                        existing_url = str(data.get("url") or "")
                        if existing_url and _http_health_ok(existing_url, timeout=1.0):
                            return existing_url
                    except Exception:
                        pass

        return None

    def write_active_instance(self, port: int, url: str) -> None:
        self._lock_file.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "pid": os.getpid(),
            "host": HOST,
            "port": port,
            "url": url,
            "started_at": time.time(),
        }
        self._lock_file.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    def release(self) -> None:
        try:
            self._lock_file.unlink(missing_ok=True)
        except OSError:
            pass
        if os.name == "nt" and self._mutex_handle:
            try:
                ctypes.windll.kernel32.CloseHandle(self._mutex_handle)
            except Exception:
                pass
            self._mutex_handle = None


def create_tray_icon_image() -> Image.Image:
    ico_candidate = get_resource_path("assets/app.ico")
    if ico_candidate.is_file():
        try:
            return Image.open(ico_candidate)
        except Exception:
            pass

    size = 64
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle([(4, 4), (60, 60)], radius=12, fill=(229, 50, 45, 255))
    draw.rounded_rectangle([(15, 13), (39, 51)], radius=4, fill=(255, 255, 255, 255))
    draw.rectangle([(20, 21), (34, 24)], fill=(229, 50, 45, 255))
    draw.rectangle([(20, 29), (34, 32)], fill=(229, 50, 45, 255))
    draw.rectangle([(20, 37), (30, 40)], fill=(229, 50, 45, 255))
    draw.polygon([(41, 28), (54, 38), (41, 48)], fill=(255, 255, 255, 255))
    return img


class BackgroundUvicornServer:
    def __init__(self, port: int, logger: logging.Logger) -> None:
        self.port = port
        self.url = f"http://{HOST}:{port}"
        self._logger = logger
        self._config = uvicorn.Config(
            app=fastapi_app,
            host=HOST,
            port=port,
            log_config=None,
            access_log=False,
            lifespan="on",
            loop="auto",
            http="auto",
        )
        self._server = uvicorn.Server(self._config)
        self._server.install_signal_handlers = lambda: None  # type: ignore[method-assign]
        self._thread = threading.Thread(target=self._run, name="uvicorn_local_server", daemon=True)

    def _run(self) -> None:
        try:
            self._server.run()
        except Exception as exc:
            self._logger.exception("Uvicorn sunucusu beklenmedik şekilde durdu: %s", exc)

    def start(self) -> None:
        self._thread.start()

    def wait_until_ready(self, timeout_sec: float = 20.0) -> bool:
        deadline = time.monotonic() + timeout_sec
        while time.monotonic() < deadline:
            if _http_health_ok(self.url, timeout=0.8):
                return True
            if not self._thread.is_alive():
                return False
            time.sleep(0.2)
        return False

    def stop(self) -> None:
        self._server.should_exit = True
        self._thread.join(timeout=8.0)


def run_desktop_app(dev_mode: bool = False, no_browser: bool = False) -> int:
    _ensure_safe_stdio()
    logger = setup_logging(dev_mode=dev_mode)
    logger.info("%s başlatılıyor (frozen=%s, dev=%s)...", APP_NAME, is_frozen(), dev_mode)

    guard = SingleInstanceGuard()
    existing_url = guard.try_acquire_or_get_existing_url()
    if existing_url:
        logger.info("Mevcut örnek zaten çalışıyor (%s); tarayıcıda açılıyor.", existing_url)
        if not no_browser:
            webbrowser.open(existing_url)
        return 0

    port = find_free_port(HOST)
    server = BackgroundUvicornServer(port=port, logger=logger)
    server.start()

    if not server.wait_until_ready(timeout_sec=25.0):
        logger.error("Yerel sunucu zaman aşımında hazır olamadı.")
        server.stop()
        guard.release()
        return 1

    guard.write_active_instance(port=port, url=server.url)
    logger.info("Yerel sunucu hazır: %s", server.url)

    if not no_browser:
        webbrowser.open(server.url)

    shutdown_once = threading.Event()

    def perform_clean_shutdown(tray_icon=None) -> None:
        if shutdown_once.is_set():
            return
        shutdown_once.set()
        logger.info("Temiz kapatma başlatıldı: sunucu durduruluyor ve geçici dosyalar temizleniyor...")
        try:
            server.stop()
        finally:
            try:
                get_task_manager().cleanup_all_sync()
            except Exception as exc:
                logger.warning("Geçici çalışma dizini temizlenirken uyarı: %s", exc)
            guard.release()
            if tray_icon is not None:
                try:
                    tray_icon.stop()
                except Exception:
                    pass
        logger.info("%s güvenli biçimde kapatıldı.", APP_NAME)

    try:
        import pystray
        from pystray import Menu, MenuItem

        def on_open_ui(icon, item) -> None:
            webbrowser.open(server.url)

        def on_exit(icon, item) -> None:
            threading.Thread(
                target=perform_clean_shutdown,
                args=(icon,),
                name="clean_shutdown_worker",
                daemon=False,
            ).start()

        tray_menu = Menu(
            MenuItem("Arayüzü Aç", on_open_ui, default=True),
            Menu.SEPARATOR,
            MenuItem("Çıkış (Tüm Geçici Dosyaları Temizle)", on_exit),
        )
        icon = pystray.Icon(
            name=APP_NAME,
            icon=create_tray_icon_image(),
            title=f"Offline PDF'ten Word'e ({server.url})",
            menu=tray_menu,
        )

        if dev_mode:
            def _handle_sigint(signum, frame) -> None:
                perform_clean_shutdown(icon)

            try:
                signal.signal(signal.SIGINT, _handle_sigint)
            except Exception:
                pass

        icon.run()
    except Exception as exc:
        logger.warning("Sistem tepsisi başlatılamadı (%s); sunucu konsol modunda devam ediyor.", exc)
        try:
            while not shutdown_once.is_set():
                time.sleep(0.5)
        except KeyboardInterrupt:
            pass
    finally:
        perform_clean_shutdown(None)

    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Offline PDF -> Word (.docx) Masaüstü Başlatıcısı")
    parser.add_argument("--dev", action="store_true", help="Geliştirme günlüğü ile çalıştır")
    parser.add_argument("--no-browser", action="store_true", help="Açılışta tarayıcıyı otomatik açma")
    args = parser.parse_args()
    return run_desktop_app(dev_mode=args.dev, no_browser=args.no_browser)


if __name__ == "__main__":
    multiprocessing.freeze_support()
    sys.exit(main())
