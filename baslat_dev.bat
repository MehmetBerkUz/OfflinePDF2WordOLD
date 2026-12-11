@echo off
chcp 65001 >nul
setlocal EnableDelayedExpansion

echo ============================================================
echo   Offline PDF -^> Word (.docx) Donusturucu [Gelistirme Modu]
echo ============================================================
echo.

cd /d "%~dp0"

where python >nul 2>&1
if errorlevel 1 (
    echo [HATA] Sistemde Python 3.11+ bulunamadi.
    echo Lutfen Python 3.11 veya uzerini kurup PATH'e ekleyin.
    pause
    exit /b 1
)

for /f "tokens=2 delims= " %%V in ('python --version 2^>^&1') do set PYVER=%%V
echo [BILGI] Bulunan Python surumu: %PYVER%

if not exist ".venv\Scripts\python.exe" (
    echo [BILGI] Sanal ortam (.venv) olusturuluyor...
    python -m venv .venv
    if errorlevel 1 (
        echo [HATA] Sanal ortam olusturulamadi.
        pause
        exit /b 1
    )
    echo [BILGI] Pip guncelleniyor ve bagimliliklar yukleniyor...
    ".venv\Scripts\python.exe" -m pip install --upgrade pip
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt
    if errorlevel 1 (
        echo [HATA] Bagimliliklar yuklenirken hata olustu.
        pause
        exit /b 1
    )
) else (
    echo [BILGI] Mevcut sanal ortam (.venv) kullaniliyor.
)

set PYTHONUTF8=1
set PYTHONDONTWRITEBYTECODE=1

echo.
echo [BILGI] Yerel sunucu ve masaustu baslatici aciliyor (127.0.0.1)...
echo [BILGI] Durdurmak icin sistem tepsisinden "Cikis" secin veya Ctrl+C basin.
echo.

".venv\Scripts\python.exe" launcher.py --dev
if errorlevel 1 (
    echo.
    echo [HATA] Uygulama beklenmedik sekilde sonlandi.
    pause
    exit /b 1
)

endlocal
