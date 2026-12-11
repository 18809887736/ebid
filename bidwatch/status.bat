@echo off
rem Show bidwatch status (double-click). Goes through bw.bat so it does not depend on "python" in PATH.
call "%~dp0bw.bat" status
echo.
pause
