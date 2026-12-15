# ReplayBuffer

Always-on instant replay for Windows. It quietly keeps the last few seconds to
hours of your screen, game sound and microphone, and a hotkey saves it as an MP4.
It starts with Windows, so it's on even if you forget about it.

## Using it

| Hotkey | What it does |
|---|---|
| **Alt+F10** | Save the replay (the last 5 minutes by default) |
| **Alt+F9** | Start/stop a normal recording (no time limit) |
| **Alt+Shift+F10** | Turn instant replay off/on. In game-only mode with no game running, it starts/stops desktop capture instead |

Clips go to `Videos\Replays\<Game name>\<Game name> 2026-12-14 12-30-00.mp4`.

### On-screen messages

ReplayBuffer stays quiet and assumes everything is working. A short popup appears in the corner of the screen you're playing on only when:

* a clip is saved ("Replay saved" / "Recording saved"),
* a clip couldn't be saved, or
* something is broken: capture failed and couldn't restart, a hotkey couldn't be registered, or FFmpeg is missing.

If the app itself crashes, a Windows error box says it has stopped.
Starting and stopping, game detection and setting changes show nothing on screen. They're still written to the log, and the tray icon and the top of the Settings window always show the current status.
The popup never takes focus or blocks clicks, and it's kept out of your recordings.
Windows notifications are hidden during fullscreen games, which is why it draws its own.
Change the corner or turn the popups off in **Settings → Storage & games**, or with **On-screen messages** in the tray menu.
Games in exclusive fullscreen mode may hide the popup. Borderless/windowed fullscreen shows it.

If instant replay gets switched off by accident, **Alt+F10 still saves** what was recorded before it stopped
(that footage is only cleared when replay is turned back on).

The tray icon (near the clock) shows the state: green ring means instant replay is on,
red dot means recording, grey means off, and yellow means something is wrong (check the log).
Left-click it to open Settings, which shows the same live status at the top. Right-click it for:

* **Replay length**: 15 s, 30 s, 1, 2, 5, 10, 20 or 30 min, 1 h, 2 h. In Settings you can type any length (`45s`, `3m`, `1h30m`).
* **Capture**:
  * *Game's screen (auto)*: records whichever screen the game is on, and the main screen when no game is running.
  * *Selected screen only*.
  * *All screens*: every monitor stitched into one wide video.
  * *Only while a game is running*: screen, sound and mic are captured only while you're gaming, and capture stops (freeing the mic) as soon as the game closes. Alt+F10 still saves the end of the game afterwards. Nothing is recorded on the desktop until you override it (see below).

### Game-only mode

Turn on **Capture → Only while a game is running** in the tray menu, or the same option in Settings → Instant replay.
Instant replay then sits idle ("Waiting for a game…") until a game starts, and captures that game's screen, sound and mic.

To capture the desktop anyway:

* **Alt+Shift+F10** (or **Capture desktop now** in the tray menu) starts desktop instant replay. Alt+F10 saves it as usual. Press it again to stop.
  Launching a game takes over from the desktop capture, and the app goes back to waiting once the game closes.
* **Alt+F9** records the desktop straight away. When you stop it, the app goes back to waiting for a game.
* **Record microphone**, **Open clips folder**, **Settings…**, **Start with Windows**, **Quit**.

### Settings window

* **Instant replay**: length (with a live disk-space estimate), capture mode, screen, game-only mode, start with Windows.
* **Video**: 30/60/120/144 fps, native/4K/1440p/1080p/720p, quality (low to ultra), encoder (auto, NVIDIA NVENC, AMD AMF, Intel Quick Sync, CPU), format (H.264, HEVC, AV1), show cursor.
* **Audio**: game/system sound, microphone with device choice and volume boost (0–300%), separate tracks, and an audio-delay fix for sync problems.
* **Hotkeys**: click a box and press a new combination.
* **Storage & games**: clip folder, buffer folder, "always a game" / "never a game" lists, save message, popup position.

### Audio tracks

Every clip has the mix first, so it plays correctly anywhere. With separate tracks on, two more tracks follow:

1. Game + Mic (mixed)
2. Game / system audio
3. Microphone

Editors such as DaVinci Resolve and Premiere show each track, so you can mute your mic or rebalance it later.

### Disk space

The buffer lives on disk, not in memory, so long replays are fine:
at High quality it's roughly **11 GB per hour at 1080p60** and **17 GB per hour at 1440p60**
(a 5-minute buffer is about 1.4 GB). Medium quality uses about 40% less.
Settings shows the exact estimate for your setup. Put the buffer folder on an SSD.

## How game detection works

Every 2 seconds it looks at the focused window. A program counts as a game if:

* it lives in a known game library (Steam, Epic, GOG, Xbox, Battle.net, EA, Ubisoft, Riot, Rockstar, itch, Amazon…), or
* it covers a whole screen (fullscreen or borderless) and isn't a browser, video player, Discord or similar, or
* you added it to **Always a game** in Settings.

The game counts as running until its process exits, even if you alt-tab out.
While it runs, other things that briefly cover the screen don't take over or pause the capture. That covers the Snipping Tool, PowerToys and other screenshot overlays, and full-screen videos. Only another real game (in a game library or on your list) does.
Clips are filed under the game's name.

## How it works

* **Video**: Windows Desktop Duplication (the same API ShadowPlay and OBS use), captured through FFmpeg's `ddagrab`.
  With NVENC, frames go straight from the GPU to the encoder without passing through the CPU, so the hit to game FPS is minimal.
* **Game sound**: WASAPI loopback, padded with silence when nothing is playing so it stays in sync.
* **Mic**: recorded directly by FFmpeg (DirectShow).
* **Buffer**: FFmpeg writes 2-second chunks to `%LOCALAPPDATA%\ReplayBuffer\buffer`, and chunks older than the replay length are deleted.
  Saving joins the newest chunks into an MP4 without re-encoding, so even a 1-hour save takes seconds and doesn't affect the game.
* **Hotkeys** use `RegisterHotKey`, so they work while a fullscreen game has focus.

## Install / update / remove

Needs Windows 10/11. Works with NVIDIA, AMD and Intel graphics, and falls back to the CPU otherwise.

**1. Install Python and FFmpeg** (skip whichever you already have). Open PowerShell and run:

```powershell
winget install -e --id Python.Python.3.13
```

```powershell
winget install -e --id Gyan.FFmpeg
```

Close PowerShell afterwards so the next window picks them up.

**2. Get the code.** On this repo's GitHub page click **Code → Download ZIP**, then unzip it somewhere, such as `Downloads\replaybuffer`.

**3. Build and install.** Open a new PowerShell window in the unzipped folder (in File Explorer, Shift+right-click inside it → *Open in Terminal*) and run:

```powershell
Get-ChildItem -Recurse | Unblock-File
```

```powershell
powershell -ExecutionPolicy Bypass -File .\build.ps1
```

```powershell
powershell -ExecutionPolicy Bypass -File .\install.ps1
```

The build takes a few minutes the first time. When it's done the tray icon appears near the clock, and instant replay is already running.
The first line clears Windows' "downloaded from the internet" flag on the scripts. `-ExecutionPolicy Bypass` lets this one script run without changing your PC's settings.

**Remove it** any time with:

```powershell
powershell -ExecutionPolicy Bypass -File "$env:LOCALAPPDATA\Programs\ReplayBuffer\uninstall.ps1"
```

`build.ps1` produces `ReplayBuffer.exe` with FFmpeg bundled. `install.ps1` copies it to
`%LOCALAPPDATA%\Programs\ReplayBuffer`, adds a Start-menu shortcut and the
start-with-Windows entry, and launches it. `uninstall.ps1` removes it all, but keeps your clips and settings.

Files:

* Settings: `%APPDATA%\ReplayBuffer\config.json`
* Log: `%LOCALAPPDATA%\ReplayBuffer\replaybuffer.log`

To run from source instead: `pip install -r requirements.txt`, then `pythonw ReplayBuffer.pyw`.

## Troubleshooting

* **Hotkey does nothing**: another app took it. NVIDIA App's overlay also uses **Alt+F10** and Alt+F9.
  You'll get a notification if registration fails. Pick another combination in Settings, or turn off NVIDIA's instant replay.
* **Black video**: a few games with exclusive fullscreen block Desktop Duplication. Switch the game to borderless windowed.
* **Clips play back choppy**: the game is using all of the GPU and the screen grab misses frames. ReplayBuffer puts its capture ahead of games in the GPU queue (as OBS does); the log says `ffmpeg GPU priority: realtime` when that worked. If clips still stutter, cap the game's frame rate a little below what it reaches, so the GPU isn't at 99%.
* **Sound out of sync**: set *Audio delay* in Settings (positive values delay the audio).
* **Capture keeps stopping**: set the encoder to CPU, or lower the resolution/fps, then check the log.

## What it borrows from other recorders

| Product | Idea | What ReplayBuffer does |
|---|---|---|
| **NVIDIA ShadowPlay / NVIDIA App Instant Replay** | Always-on buffer, Alt+F10 to save, Alt+F9 to record, NVENC encoding, separate mic track, desktop capture | Same hotkeys and NVENC path, separate tracks, desktop or game capture. Lengths go well past ShadowPlay's 20-minute cap because the buffer is on disk. |
| **Steam Game Recording** | "Record in background" with a set duration and disk budget, clips filed per game, record only while gaming | Per-game folders, game-only mode, disk-usage estimate |
| **Xbox Game Bar** (Win+Alt+G) | "Record what happened", works without a dedicated GPU | Encoder fallback to AMD, Intel or CPU |
| **AMD Adrenalin ReLive** | Instant replay plus desktop recording, ability to record the desktop when no game is running | Auto mode falls back to the desktop |
| **OBS Replay Buffer** | Multi-track audio, any source, configurable length | Multi-track audio, all-screens mode |
| **Medal / Outplayed** | Automatic game detection, clips named after the game | Fullscreen + library-path detection, game-named clips |

Not included yet (ideas for later): an in-game overlay, a clip trimmer, highlight bookmarks on a timeline (Steam), and auto-upload/share.
