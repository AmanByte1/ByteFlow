$ErrorActionPreference = "Stop"
if (-not $env:BYTEFLOW_OLLAMA_MODEL) { Write-Warning "Set BYTEFLOW_OLLAMA_MODEL to an installed Ollama model for inference." }
python (Join-Path $PSScriptRoot "web_companion_accelerated.py")
exit $LASTEXITCODE
