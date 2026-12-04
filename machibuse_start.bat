@echo off
cd /d %~dp0
set PIDFILE=machibuse_daemon.pid

if exist %PIDFILE% (
    set /p PID=<%PIDFILE%
    tasklist /FI "PID eq %PID%" 2>nul | find "%PID%" >nul 2>&1
    if not errorlevel 1 (
        echo [INFO] daemon is already running (PID=%PID%)
        exit /b 0
    )
    del %PIDFILE%
)

echo [INFO] starting machibuse_daemon...
start /B pythonw machibuse_daemon.py
timeout /t 2 /nobreak >nul

if exist %PIDFILE% (
    set /p PID=<%PIDFILE%
    echo [OK] daemon started (PID=%PID%)
) else (
    echo [WARN] PID file not created yet (check machibuse_daemon.log)
)
