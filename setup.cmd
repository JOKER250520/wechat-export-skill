@echo off
setlocal
chcp 65001 >nul
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"

set "SKILL_DIR=%~dp0"
set "VENV_DIR=%SKILL_DIR%.venv"
set "USE_GPU=0"
set "USE_MIRROR=0"
set "PIP_EXTRA="

:parse_args
if "%~1"=="" goto args_done
if /I "%~1"=="--gpu" set "USE_GPU=1"
if /I "%~1"=="--mirror" set "USE_MIRROR=1"
if /I "%~1"=="--help" goto show_help
shift
goto parse_args

:show_help
echo Usage: setup.cmd [--mirror] [--gpu]
echo   --mirror   Use Tsinghua PyPI mirror
echo   --gpu      Also install optional CUDA 12 runtime DLLs (~800 MB)
endlocal & exit /b 0

:args_done
if "%USE_MIRROR%"=="1" (
    set "PIP_EXTRA=-i https://pypi.tuna.tsinghua.edu.cn/simple"
)

where python >nul 2>nul
if errorlevel 1 (
    echo [!] Python not found in PATH. Please install Python 3.9+ first.
    endlocal & exit /b 1
)

if not exist "%VENV_DIR%\Scripts\python.exe" (
    echo [1/4] Creating isolated virtual environment (.venv)...
    python -m venv "%VENV_DIR%"
    if errorlevel 1 (
        echo [!] Failed to create .venv.
        endlocal & exit /b 1
    )
) else (
    echo [1/4] Reusing existing virtual environment (.venv).
)

set "VPY=%VENV_DIR%\Scripts\python.exe"
echo [2/4] Upgrading pip...
"%VPY%" -m pip install -U pip %PIP_EXTRA%
if errorlevel 1 (
    echo [!] Failed to upgrade pip.
    endlocal & exit /b 1
)

echo [3/4] Installing wechat-cli and offline voice ASR packages...
"%VPY%" -m pip install -r "%SKILL_DIR%requirements.txt" -r "%SKILL_DIR%requirements-voice.txt" %PIP_EXTRA%
if errorlevel 1 (
    echo [!] Failed to install core/voice dependencies.
    endlocal & exit /b 1
)

if "%USE_GPU%"=="1" (
    echo [3b/4] Installing optional CUDA 12 runtime DLLs for NVIDIA GPU...
    "%VPY%" -m pip install -r "%SKILL_DIR%requirements-gpu.txt" %PIP_EXTRA%
    if errorlevel 1 (
        echo [!] Failed to install CUDA runtime packages; CPU fallback will still work.
    )
)

echo [4/4] Running self-check...
call "%SKILL_DIR%wx-export.cmd" -Check
set "RC=%ERRORLEVEL%"
if "%RC%"=="0" (
    echo [OK] Setup complete. Note: first voice run downloads the Whisper model (~460 MB).
    echo      In China, run: set HF_ENDPOINT=https://hf-mirror.com before first voice export.
)
endlocal & exit /b %RC%
