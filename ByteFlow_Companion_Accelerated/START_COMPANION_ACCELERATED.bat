@echo off
setlocal
cd /d "%~dp0"
python --version || exit /b 1
if not defined BYTEFLOW_OLLAMA_MODEL echo Set BYTEFLOW_OLLAMA_MODEL to an installed Ollama model for inference.
python "%~dp0web_companion_accelerated.py"
exit /b %errorlevel%
