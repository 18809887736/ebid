@echo off
rem Manual round (double-click). Extra arguments are passed through, e.g.:  run-round.bat --site sgcc
call "%~dp0bw.bat" run %*
set RC=%ERRORLEVEL%
echo.
echo ============================================
if %RC%==0 (
  echo  Round finished: OK
) else if %RC%==2 (
  echo  Round finished with site alerts or a config error - see status below and runtime\logs\bidwatch.log
) else if %RC%==3 (
  echo  Round finished but mail failed - notices are kept pending and retried next round
) else if %RC%==4 (
  echo  Another round is still running - this one was skipped. Run it again later.
) else (
  echo  Round ended with exit code %RC% - see runtime\logs\bidwatch.log
)
echo ============================================
call "%~dp0bw.bat" status
echo.
pause
