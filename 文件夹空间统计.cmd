@echo off
setlocal
set "FOLDER_SIZE_INPUT=%~1"
where.exe pyw.exe >nul 2>&1
if errorlevel 1 (
    chcp 65001 >nul
    echo Python Launcher ^(pyw.exe^) required. Install Python 3.10+ with Tcl/Tk.
    pause
    exit /b 1
)
start "" pyw.exe -3 -B "%~dp0tools\folder_size\app.py"
