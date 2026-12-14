# Installs the built app to %LOCALAPPDATA%\Programs\ReplayBuffer, adds a Start menu
# shortcut, turns on start-with-Windows and launches it. Run build.ps1 first.
$ErrorActionPreference = "Stop"
$src = Join-Path $env:LOCALAPPDATA "ReplayBuffer\build\dist\ReplayBuffer"
if (-not (Test-Path "$src\ReplayBuffer.exe")) { throw "Run build.ps1 first." }

$dest = Join-Path $env:LOCALAPPDATA "Programs\ReplayBuffer"
New-Item -ItemType Directory -Force $dest | Out-Null
# Stop the running app (including a Settings window) and its ffmpeg, wait until
# they've really exited, then copy (retrying while Windows releases the files).
for ($try = 1; $try -le 10; $try++) {
    $procs = @(Get-Process ReplayBuffer, ffmpeg -ErrorAction SilentlyContinue |
               Where-Object { $_.ProcessName -eq "ReplayBuffer" -or $_.Path -like "$dest\*" })
    $procs | Stop-Process -Force -ErrorAction SilentlyContinue
    $procs | Wait-Process -Timeout 5 -ErrorAction SilentlyContinue
    try {
        Copy-Item "$src\*" $dest -Recurse -Force -ErrorAction Stop
        break
    } catch {
        if ($try -eq 10) { throw }
        Write-Host "Files still in use, retrying ($try)..."
        Start-Sleep -Seconds 1
    }
}
$exe = Join-Path $dest "ReplayBuffer.exe"
Copy-Item (Join-Path $PSScriptRoot "uninstall.ps1") $dest -Force  # so it can be removed later

# Start menu shortcut
$lnk = Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs\ReplayBuffer.lnk"
$sh = New-Object -ComObject WScript.Shell
$s = $sh.CreateShortcut($lnk); $s.TargetPath = $exe; $s.WorkingDirectory = $dest; $s.Save()

# Start with Windows (the app keeps this in sync with its own setting)
Set-ItemProperty "HKCU:\Software\Microsoft\Windows\CurrentVersion\Run" -Name ReplayBuffer -Value "`"$exe`" --background"

Start-Process $exe
Write-Host "Installed to $dest. Look for the ReplayBuffer icon in the system tray."

