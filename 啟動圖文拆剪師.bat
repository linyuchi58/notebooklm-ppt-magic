@echo off
chcp 65001 >nul
setlocal EnableExtensions
title SlideCut x PDFix Studio

pushd "%~dp0" >nul 2>&1
if errorlevel 1 (
    echo [ERROR] Failed to switch into script directory: %~dp0
    pause
    exit /b 1
)

set "PYTHONUTF8=1"
set "VENV_PY=%LOCALAPPDATA%\nb_ppt_magic_venvs\all_in_one\Scripts\python.exe"

if exist "%VENV_PY%" (
    "%VENV_PY%" -c "import sys" >nul 2>&1
    if not errorlevel 1 (
        "%VENV_PY%" "%~dp0start_app.py" %*
        goto :done
    )
)

py -3 -c "import sys" >nul 2>&1
if not errorlevel 1 (
    py -3 "%~dp0start_app.py" %*
    goto :done
)

python -c "import sys" >nul 2>&1
if not errorlevel 1 (
    python "%~dp0start_app.py" %*
    goto :done
)

for %%D in (Python313 Python312 Python311 Python310) do (
    if exist "%LOCALAPPDATA%\Programs\Python\%%D\python.exe" (
        "%LOCALAPPDATA%\Programs\Python\%%D\python.exe" "%~dp0start_app.py" %*
        goto :done
    )
)

echo [ERROR] Python 3.10+ not found. Please install Python 3 from https://www.python.org/
echo         and check "Add Python to PATH" during installation.
pause
popd
exit /b 1

:done
set "EXIT_CODE=%errorlevel%"
if not "%EXIT_CODE%"=="0" (
    echo.
    echo [ERROR] Launcher exited with code %EXIT_CODE%. Please check the message above.
    pause
)
popd
exit /b %EXIT_CODE%