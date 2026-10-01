@echo off
cd /d "%~dp0"
echo Starting Backend (FastAPI on http://127.0.0.1:8000)...
start "Question Paper Generator - Backend" cmd /k run_backend.bat
timeout /t 2 /nobreak >nul
echo Starting Frontend (Streamlit on http://localhost:8501)...
start "Question Paper Generator - Frontend" cmd /k run_frontend.bat
echo Both services launched in separate windows!
echo Backend:  http://127.0.0.1:8000
echo Frontend: http://localhost:8501
