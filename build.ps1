# Build PPTable.exe:  powershell -ExecutionPolicy Bypass -File build.ps1
# Output: dist\PPTable.exe - single file, no Python needed on the target PC.
# (ASCII only: Windows PowerShell 5.1 misreads UTF-8 scripts without BOM.)
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
if (-not (Test-Path .venv)) { python -m venv .venv }
.\.venv\Scripts\python.exe -m pip install -q -r requirements.txt pyinstaller
.\.venv\Scripts\python.exe -m pytest -q
if ($LASTEXITCODE -ne 0) { throw "Tests failed - build stopped" }
# --noconsole: the scheduled task runs without flashing a window; the setup wizard opens its own console.
# --collect-data googleapiclient: bundled Google API discovery documents (Sheets client works offline).
.\.venv\Scripts\python.exe -m PyInstaller --noconfirm --clean --onefile --noconsole `
    --name PPTable `
    --collect-data googleapiclient `
    --hidden-import pptable.setup_wizard `
    launcher.py
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed" }
Write-Host "Done: $(Resolve-Path dist\PPTable.exe)"
