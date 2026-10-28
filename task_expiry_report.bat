@echo off
cd /d "%~dp0store"
set PYTHONIOENCODING=utf-8
"%~dp0venv32\Scripts\python.exe" expiry_report.py --notify >> "%~dp0store\output\expiry_report.log" 2>&1
