@echo off
setlocal
chcp 65001 >nul
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
if exist "%~dp0.venv\Scripts\python.exe" (
    set "PY_EXE=%~dp0.venv\Scripts\python.exe"
) else (
    set "PY_EXE=python"
)
"%PY_EXE%" "%~dp0scripts\wxexport.py" %*
set "RC=%ERRORLEVEL%"
endlocal & exit /b %RC%
