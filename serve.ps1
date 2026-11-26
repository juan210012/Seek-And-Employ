# Starts the Seek and Employ web dashboard at http://localhost:8000
#   .\serve.ps1
#   .\serve.ps1 -Port 8080
param(
    [int]$Port = 8000
)
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
& .\.venv\Scripts\python.exe -m uvicorn seek_and_employ.web.app:app --host 127.0.0.1 --port $Port
