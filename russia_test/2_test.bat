@echo off
chcp 65001 >nul
echo ============================================
echo   Ozon probe - testing if this PC can scrape Ozon
echo   Takes about 40 seconds, please wait...
echo ============================================
echo.
python ozon_probe.py
echo.
echo --------------------------------------------
echo   Check probe_result.txt and send it back.
echo --------------------------------------------
pause
