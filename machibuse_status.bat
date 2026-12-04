@echo off
cd /d %~dp0
set PIDFILE=machibuse_daemon.pid
set LOGFILE=machibuse_daemon.log

echo === machibuse_daemon status ===

if not exist %PIDFILE% (
    echo [STOPPED] no PID file
) else (
    set /p PID=<%PIDFILE%
    tasklist /FI "PID eq %PID%" 2>nul | find "%PID%" >nul 2>&1
    if errorlevel 1 (
        echo [DEAD] PID=%PID% not running (stale PID file)
    ) else (
        echo [RUNNING] PID=%PID%
    )
)

echo.
echo --- last 20 lines of log ---
if exist %LOGFILE% (
    powershell -command "Get-Content '%LOGFILE%' -Tail 20"
) else (
    echo (no log file yet)
)
