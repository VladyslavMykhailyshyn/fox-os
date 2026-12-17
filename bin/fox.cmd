@echo off
setlocal
set "FOX_PY=%~dp0..\.venv\Scripts\python.exe"
if not exist "%FOX_PY%" set "FOX_PY=python"
"%FOX_PY%" "%~dp0..\fox.py" %*
exit /b %ERRORLEVEL%
