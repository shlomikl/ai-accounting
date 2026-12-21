@echo off
if not exist "%~dp0certs\ca.crt" (
    echo CA certificate not found. Generating certificates first...
    python "%~dp0scripts\init_security.py"
)
echo Installing AI Accounting Demo Local CA into Windows Current User Trusted Root store...
certutil -user -addstore Root "%~dp0certs\ca.crt"
if errorlevel 1 (
    echo Failed to install certificate.
    pause
    exit /b 1
)
echo.
echo Certificate installed! Chrome and Edge will now trust https://localhost, https://n8n.localhost, and https://mail.localhost.
pause
