@echo off
chcp 65001 >nul
setlocal EnableDelayedExpansion

echo ====================================================================
echo   OfflinePDF2Word — Windows Tasinabilir Paket ve .EXE Derleyici
echo ====================================================================
echo.

cd /d "%~dp0"

where python >nul 2>&1
if errorlevel 1 (
    echo [HATA] Python 3.11+ bulunamadi. Derleme icin Python kurulmalidir.
    pause
    exit /b 1
)

if not exist ".venv-build\Scripts\python.exe" (
    echo [1/6] Derleme sanal ortami (.venv-build) olusturuluyor...
    python -m venv .venv-build
    if errorlevel 1 exit /b 1
)

set PY=".venv-build\Scripts\python.exe"

echo [2/6] Bagimliliklar ve PyInstaller kuruluyor...
%PY% -m pip install --upgrade pip
%PY% -m pip install -r requirements-build.txt
if errorlevel 1 (
    echo [HATA] Bagimlilik kurulumu basarisiz.
    pause
    exit /b 1
)

echo [3/6] Uygulama ikonu (assets\app.ico) uretiliyor...
%PY% -c "from pathlib import Path; from launcher import create_tray_icon_image; p=Path('assets'); p.mkdir(exist_ok=True); img=create_tray_icon_image(); img.save(p/'app.ico', format='ICO', sizes=[(16,16),(32,32),(48,48),(64,64),(128,128),(256,256)])"
if errorlevel 1 (
    echo [HATA] Uygulama ikonu uretilemedi.
    pause
    exit /b 1
)

echo [4/6] Cekirdek birim testleri calistiriliyor...
%PY% -m pytest tests -v
if errorlevel 1 (
    echo [HATA] Testler basarisiz oldu; derleme durduruldu.
    pause
    exit /b 1
)

echo [5/6] PyInstaller (--onedir) ile OfflinePDF2Word.exe derleniyor...
if exist "build" rmdir /s /q "build"
if exist "dist\OfflinePDF2Word" rmdir /s /q "dist\OfflinePDF2Word"

%PY% -m PyInstaller --noconfirm --clean build.spec
if errorlevel 1 (
    echo [HATA] PyInstaller derlemesi basarisiz oldu.
    pause
    exit /b 1
)

if exist "tesseract\tesseract.exe" (
    if not exist "dist\OfflinePDF2Word\tesseract\tesseract.exe" (
        echo [BILGI] Tasinabilir Tesseract klasoru pakete kopyalaniyor...
        xcopy /E /I /Y "tesseract" "dist\OfflinePDF2Word\tesseract\" >nul
    )
)

echo [6/6] Tasinabilir ZIP arsivi ve varsa Inno Setup kurulum .exe dosyasi olusturuluyor...
if not exist "dist_installer" mkdir "dist_installer"
powershell -NoProfile -Command "Compress-Archive -Path 'dist\OfflinePDF2Word\*' -DestinationPath 'dist_installer\OfflinePDF2Word_Tasinabilir_Win64.zip' -Force"

set "ISCC_PATH="
if exist "%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe" set "ISCC_PATH=%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe"
if exist "%ProgramFiles%\Inno Setup 6\ISCC.exe" set "ISCC_PATH=%ProgramFiles%\Inno Setup 6\ISCC.exe"

if defined ISCC_PATH (
    echo [BILGI] Inno Setup bulundu, tek dosya kurulum paketi derleniyor...
    "%ISCC_PATH%" installer.iss
    if errorlevel 1 (
        echo [UYARI] Inno Setup derlemesinde hata olustu, ancak tasinabilir paket hazir.
    ) else (
        echo [BASARILI] Kurulum dosyasi: dist_installer\OfflinePDF2Word_Kurulum.exe
    )
) else (
    echo [BILGI] Inno Setup 6 kurulu degil; yalnizca tasinabilir klasor ve ZIP olusturuldu.
)

echo.
echo ====================================================================
echo   DERLEME TAMAMLANDI!
echo   Tasinabilir Klasor : dist\OfflinePDF2Word\OfflinePDF2Word.exe
echo   Tasinabilir ZIP    : dist_installer\OfflinePDF2Word_Tasinabilir_Win64.zip
echo ====================================================================
pause
endlocal
