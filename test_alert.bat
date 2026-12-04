@echo off
rem jishin_alert.py test: send one test notice to la-reports (reports/alerts/). Not a real quake alert.
chcp 65001 >nul
cd /d "%~dp0"
set PY=C:\Users\USER\AppData\Local\Programs\Python\Python313\python.exe
if not exist "%PY%" set PY=python
"%PY%" jishin_alert.py test
echo.
echo --- jishin_alert.log (last lines) ---
powershell -NoProfile -Command "Get-Content -Tail 3 -Encoding UTF8 jishin_alert.log"
pause
