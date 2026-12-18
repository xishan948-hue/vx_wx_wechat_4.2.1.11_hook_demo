@echo off
setlocal EnableExtensions
cd /d "%~dp0"

rem Build wx_hook_demo as a Windows exe with PyInstaller.
rem Usage:
rem   build_exe.bat          -> single-file exe (dist\wx_hook_demo.exe)
rem   build_exe.bat onedir   -> one-folder build (dist\wx_hook_demo\wx_hook_demo.exe)

set "VENV_PYTHON=%~dp0.venv\Scripts\python.exe"
if exist "%VENV_PYTHON%" (
    set "PYTHON=%VENV_PYTHON%"
) else (
    set "PYTHON=python"
)

"%PYTHON%" --version >nul 2>&1
if errorlevel 1 (
    echo [ERROR] Python was not found. Create .venv or add Python to PATH.
    exit /b 1
)

for %%F in (main.py dev\siatic\index.html dev\siatic\index.css dev\siatic\wxhook.dll) do (
    if not exist "%%F" (
        echo [ERROR] Required file not found: %%F
        exit /b 1
    )
)

set "BUILD_MODE=--onefile"
if /i "%~1"=="onedir" set "BUILD_MODE=--onedir"

echo [1/3] Checking PyInstaller...
"%PYTHON%" -m PyInstaller --version >nul 2>&1
if errorlevel 1 (
    echo PyInstaller is not installed; installing it into the selected Python environment...
    "%PYTHON%" -m pip install pyinstaller
    if errorlevel 1 (
        echo [ERROR] Could not install PyInstaller.
        exit /b 1
    )
)

echo [2/3] Building wx_hook_demo (%BUILD_MODE%)...
rem Bundle dev\siatic into the same relative path inside the exe.
rem This lets web_service.py find index.html/index.css via __file__,
rem and main_inject.py find wxhook.dll via sys._MEIPASS / the exe directory.
"%PYTHON%" -m PyInstaller --noconfirm --clean --console %BUILD_MODE% --name "wx_hook_demo" --distpath "dist" --workpath "build" --specpath "build" --add-data "%~dp0dev\siatic;dev\siatic" "main.py"
if errorlevel 1 (
    echo [ERROR] PyInstaller build failed.
    exit /b 1
)

if /i "%BUILD_MODE%"=="--onedir" (
    set "OUTPUT=dist\wx_hook_demo\wx_hook_demo.exe"
) else (
    set "OUTPUT=dist\wx_hook_demo.exe"
)

if not exist "%OUTPUT%" (
    echo [ERROR] Build output not found: %OUTPUT%
    exit /b 1
)

echo [3/3] Build succeeded.
echo Output: %CD%\%OUTPUT%
echo Runtime data (messages.sqlite3) will be stored in the "data" folder next to the exe.
endlocal
exit /b 0
