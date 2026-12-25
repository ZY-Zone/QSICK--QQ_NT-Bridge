@echo off
rem Launch QSICK in pure-protocol signature mode (no QQNT hook/client needed).
rem The WebUI is opened by start.bat after the usual startup checks.
setlocal
cd /d "%~dp0"
call "%~dp0start.bat" signature
exit /b %ERRORLEVEL%
