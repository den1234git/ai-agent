@echo off
cd /d %~dp0
set PIDFILE=machibuse_daemon.pid

if not exist %PIDFILE% (
    echo [INFO] daemon is not running (no PID file)
    exit /b 0
)

set /p PID=<%PIDFILE%
tasklist /FI "PID eq %PID%" 2>nul | find "%PID%" >nul 2>&1
if errorlevel 1 (
    echo [INFO] process %PID% not found, cleaning up PID file
    del %PIDFILE%
    exit /b 0
)

taskkill /PID %PID% /F >nul 2>&1
del %PIDFILE%
echo [OK] daemon stopped (PID=%PID%)
