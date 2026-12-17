@echo off
REM Double-click this file in Windows File Explorer to launch the graphical BraveCast installer.
REM Automatically requests Administrator privileges via Windows UAC.

set "SCRIPT_DIR=%~dp0"
if not exist "%SCRIPT_DIR%windows\install.ps1" (
    powershell -NoProfile -Command "Add-Type -AssemblyName System.Windows.Forms; [System.Windows.Forms.MessageBox]::Show('Please extract BraveCast-Installer.zip first (Right-click -> Extract All...) before running this installer.', 'BraveCast Installer', 'OK', 'Warning') | Out-Null"
    exit /b 1
)
powershell -NoProfile -ExecutionPolicy Bypass -Command "Start-Process powershell.exe -Verb RunAs -ArgumentList '-NoProfile -ExecutionPolicy Bypass -File \"%SCRIPT_DIR%windows\install.ps1\" -Gui'"

