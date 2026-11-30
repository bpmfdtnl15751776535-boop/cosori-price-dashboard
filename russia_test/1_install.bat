@echo off
chcp 65001 >nul
echo ============================================
echo   Install Python deps for Ozon probe
echo ============================================
echo.

where python >nul 2>nul
if errorlevel 1 (
    echo [ERROR] Python not found!
    echo Please install Python 3.10+ from https://www.python.org/downloads/
    echo IMPORTANT: check "Add Python to PATH" during install.
    pause
    exit /b 1
)

python --version
echo.
echo [1/3] Installing packages...
python -m pip install --upgrade pip
python -m pip install requests beautifulsoup4 lxml playwright

echo.
echo [2/3] Installing Chromium browser (this may take a few minutes)...
python -m playwright install chromium

echo.
echo [3/3] Done. Now run 2_test.bat
echo.
pause
