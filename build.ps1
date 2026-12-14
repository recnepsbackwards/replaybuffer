# Builds ReplayBuffer.exe (with ffmpeg.exe bundled next to it).
# Needs: Python 3.10+, and FFmpeg installed (winget install Gyan.FFmpeg).
# Builds under %LOCALAPPDATA%\ReplayBuffer\build to stay clear of Windows'
# 260-character path limit, then install.ps1 copies the result into place.
$ErrorActionPreference = "Continue"
$srcDir = $PSScriptRoot
$work = Join-Path $env:LOCALAPPDATA "ReplayBuffer\build"
$venv = Join-Path $work "venv"
New-Item -ItemType Directory -Force $work | Out-Null

if (-not (Test-Path "$venv\Scripts\python.exe")) { python -m venv $venv }
$py = "$venv\Scripts\python.exe"
& $py -m pip install -q --disable-pip-version-check -r "$srcDir\requirements.txt" pyinstaller 2>&1 | Out-Host
if ($LASTEXITCODE) { throw "pip install failed" }

# Copy the sources to the short path too
Remove-Item "$work\src" -Recurse -Force -ErrorAction SilentlyContinue
New-Item -ItemType Directory -Force "$work\src" | Out-Null
Copy-Item "$srcDir\ReplayBuffer.pyw", "$srcDir\rb" "$work\src" -Recurse -Force
Remove-Item "$work\src\rb\__pycache__" -Recurse -Force -ErrorAction SilentlyContinue
Set-Location "$work\src"

& $py -c "import sys; sys.path.insert(0,'.'); from rb.app import make_icon; make_icon('on').save('icon.ico', sizes=[(16,16),(32,32),(48,48),(64,64)])"
if ($LASTEXITCODE) { throw "icon build failed" }

& "$venv\Scripts\pyinstaller.exe" --noconfirm --clean --windowed --onedir --log-level WARN `
    --name ReplayBuffer --icon "$work\src\icon.ico" --hidden-import pystray._win32 `
    --distpath "$work\dist" --workpath "$work\tmp" --specpath "$work\tmp" `
    "$work\src\ReplayBuffer.pyw" 2>&1 | Out-Host
if ($LASTEXITCODE) { throw "PyInstaller failed" }

# Bundle ffmpeg so the app works on its own.
$ff = Get-ChildItem "$env:LOCALAPPDATA\Microsoft\WinGet\Packages\*FFmpeg*\*\bin\ffmpeg.exe" -ErrorAction SilentlyContinue |
      Select-Object -First 1 -ExpandProperty FullName
if (-not $ff) { $ff = (Get-Command ffmpeg -ErrorAction SilentlyContinue).Source }
if ($ff) {
    Copy-Item $ff "$work\dist\ReplayBuffer\ffmpeg.exe" -Force
    Write-Host "Bundled ffmpeg from $ff"
} else {
    Write-Warning "FFmpeg not found. Install it (winget install Gyan.FFmpeg) or put ffmpeg.exe next to ReplayBuffer.exe."
}
Set-Location $srcDir
Write-Host "Built $work\dist\ReplayBuffer\ReplayBuffer.exe"
