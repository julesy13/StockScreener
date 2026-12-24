@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Set up the project first: see Setup in README.md
) else (
  ".venv\Scripts\python.exe" launcher.pyw --install
)
pause
