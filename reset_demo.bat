@echo off
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0reset_demo.ps1" %*
if errorlevel 1 pause
