@echo off
rem 銀風のVL頭（llama-server）を止める。
chcp 65001 >nul
cd /d "%~dp0"
python llm_backend.py stop
