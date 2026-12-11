@echo off
rem bidwatch command entry on Windows:  bw <command> [args]
rem Runs bidwatch with the interpreter it is installed under. Do NOT rely on bare "python" in PATH:
rem on this machine PATH resolves it to the Microsoft Store placeholder (WindowsApps\python.exe), which runs nothing.
rem Search order: BW_PYTHON (env override) -> %USERPROFILE%\miniconda3\python.exe -> python (last resort).
chcp 65001 >nul
set "PY="
if defined BW_PYTHON set "PY=%BW_PYTHON%"
if not defined PY if exist "%USERPROFILE%\miniconda3\python.exe" set "PY=%USERPROFILE%\miniconda3\python.exe"
if not defined PY set "PY=python"
cd /d "%~dp0"
"%PY%" -X utf8 -m bidwatch %*
