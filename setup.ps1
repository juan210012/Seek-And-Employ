# One-time Windows setup: creates .venv with Python 3.11+, installs packages, and runs tests.
#   .\setup.ps1
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

function Find-Python311Plus {
    $candidates = @()
    if (Get-Command py -ErrorAction SilentlyContinue) {
        foreach ($v in @("-3.13", "-3.12", "-3.11", "-3")) {
            $exe = & py $v -c "import sys; print(sys.executable) if sys.version_info >= (3,11) else sys.exit(1)" 2>$null
            if ($LASTEXITCODE -eq 0 -and $exe) { return $exe.Trim() }
        }
    }
    foreach ($dir in @(
        "$env:LOCALAPPDATA\Programs\Python\Python313\python.exe",
        "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe",
        "$env:LOCALAPPDATA\Programs\Python\Python311\python.exe",
        "C:\Program Files\Python313\python.exe",
        "C:\Program Files\Python312\python.exe",
        "C:\Program Files\Python311\python.exe",
        "C:\Python313\python.exe",
        "C:\Python312\python.exe",
        "C:\Python311\python.exe"
    )) {
        if (Test-Path $dir) { $candidates += $dir }
    }
    foreach ($cmd in @("python", "python3")) {
        $c = Get-Command $cmd -ErrorAction SilentlyContinue
        if ($c -and $c.Source -notmatch "WindowsApps") { $candidates += $c.Source }
    }
    foreach ($py in $candidates) {
        & $py -c "import sys; sys.exit(sys.version_info < (3, 11))" 2>$null
        if ($LASTEXITCODE -eq 0) { return $py }
    }
    return $null
}

$py = Find-Python311Plus
if (-not $py) {
    Write-Error "Python 3.11 or newer is required. Install it with: winget install Python.Python.3.12"
    exit 1
}
Write-Host "Using $(& $py --version) ($py)"

if (-not (Test-Path ".venv\Scripts\python.exe")) {
    & $py -m venv .venv
}
& .\.venv\Scripts\python.exe -m pip install --quiet --upgrade pip
& .\.venv\Scripts\python.exe -m pip install --quiet -r requirements.txt
New-Item -ItemType Directory -Force -Path logs, resumes, cover_letters | Out-Null
Write-Host "Python packages installed."

if (-not (Test-Path ".env") -and (Test-Path ".env.example")) {
    Copy-Item ".env.example" ".env"
    Write-Host "Created .env from .env.example — add your GEMINI_API_KEY to .env."
}

Write-Host "Running tests..."
& .\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider

Write-Host ""
Write-Host "Setup complete. Start the web app with .\serve.ps1 and open http://localhost:8000"
