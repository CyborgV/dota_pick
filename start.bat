@echo off
chcp 65001 >nul
cd /d "%~dp0"
python draft_gui.py
if errorlevel 1 pause