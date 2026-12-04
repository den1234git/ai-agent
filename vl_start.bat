@echo off
rem 銀風のVL頭（llama-server, port 8081）を手で立てる。PIDは vl_server.pid に残る。二重起動はしない。
chcp 65001 >nul
cd /d "%~dp0"
if exist vl_server.pid (
  set /p VLPID=<vl_server.pid
  tasklist /FI "PID eq %VLPID%" 2>nul | find "%VLPID%" >nul
  if not errorlevel 1 (
    echo [INFO] すでに動いています PID=%VLPID%
    exit /b 0
  )
  del vl_server.pid
)
python llm_backend.py start
