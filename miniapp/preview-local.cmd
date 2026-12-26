@echo off
setlocal
cd /d "%~dp0.."
set "PYTHONDONTWRITEBYTECODE=1"
set "PYTHONUTF8=1"
set "RUNTIME=python"
if exist "..\AutoParser\.venv\Scripts\python.exe" set "RUNTIME=..\AutoParser\.venv\Scripts\python.exe"
if exist ".venv\Scripts\python.exe" set "RUNTIME=.venv\Scripts\python.exe"
if not defined HSE_MODEL_DIR if not exist "data\multilingual-e5-small\tokenizer.json" if exist "..\AutoParser\data\multilingual-e5-small\tokenizer.json" set "HSE_MODEL_DIR=..\AutoParser\data\multilingual-e5-small"
"%RUNTIME%" -B -m miniapp.local_preview --open
if errorlevel 1 pause
