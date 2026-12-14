# Removes ReplayBuffer: the app, its startup entry, Start menu shortcut, buffer,
# log and build files. Your saved clips and settings are kept unless you remove them.
$appDir = Join-Path $env:LOCALAPPDATA "Programs\ReplayBuffer"
$procs = @(Get-Process ReplayBuffer, ffmpeg -ErrorAction SilentlyContinue |
           Where-Object { $_.ProcessName -eq "ReplayBuffer" -or $_.Path -like "$appDir\*" })
$procs | Stop-Process -Force -ErrorAction SilentlyContinue
$procs | Wait-Process -Timeout 10 -ErrorAction SilentlyContinue
Remove-ItemProperty "HKCU:\Software\Microsoft\Windows\CurrentVersion\Run" -Name ReplayBuffer -ErrorAction SilentlyContinue
Remove-Item (Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs\ReplayBuffer.lnk") -ErrorAction SilentlyContinue
Remove-Item $appDir -Recurse -Force -ErrorAction SilentlyContinue
Remove-Item (Join-Path $env:LOCALAPPDATA "ReplayBuffer") -Recurse -Force -ErrorAction SilentlyContinue
if ((Test-Path $appDir) -or (Test-Path (Join-Path $env:LOCALAPPDATA "ReplayBuffer"))) {
    Write-Warning "Some files were still in use. Run this again in a few seconds."
} else {
    Write-Host "Removed. Settings remain in $env:APPDATA\ReplayBuffer and clips in your Videos\Replays folder."
}
