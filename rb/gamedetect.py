"""Decides whether the focused window is a game.

A window counts as a game if its program lives in a known game library
(Steam, Epic, GOG, Xbox, Battle.net, EA, Ubisoft, Riot...), is on your
"always a game" list, or covers a whole monitor (fullscreen / borderless)
and isn't a browser, video player or other everyday app."""
import os
import threading
import time

from . import winapi

GAME_PATH_HINTS = [
    "\\steamapps\\common\\", "\\epic games\\", "\\gog galaxy\\games\\", "\\gog games\\",
    "\\xboxgames\\", "\\windowsapps\\", "\\riot games\\", "\\battle.net\\", "\\blizzard\\",
    "\\ea games\\", "\\electronic arts\\", "\\ubisoft game launcher\\games\\", "\\ubisoft\\",
    "\\rockstar games\\", "\\itch\\apps\\", "\\amazon games\\library\\", "\\games\\",
    "\\world of warcraft\\", "\\overwatch\\", "\\diablo", "\\hearthstone\\", "\\starcraft",
    "\\call of duty", "\\heroes of the storm\\", "\\minecraft", "\\league of legends\\",
    "\\valorant\\", "\\fortnite", "\\path of exile", "\\final fantasy",
]
LAUNCHERS = {
    "steam.exe", "steamwebhelper.exe", "epicgameslauncher.exe", "galaxyclient.exe",
    "battle.net.exe", "eadesktop.exe", "origin.exe", "upc.exe", "ubisoftconnect.exe",
    "riotclientservices.exe", "riotclientux.exe", "itch.exe", "xboxpcapp.exe", "gamebar.exe",
}
NOT_GAMES = LAUNCHERS | {
    "explorer.exe", "chrome.exe", "msedge.exe", "firefox.exe", "opera.exe", "brave.exe",
    "vivaldi.exe", "arc.exe", "vlc.exe", "mpc-hc64.exe", "mpv.exe", "potplayermini64.exe",
    "wmplayer.exe", "microsoft.media.player.exe", "applicationframehost.exe", "discord.exe",
    "spotify.exe", "obs64.exe", "powerpnt.exe", "teams.exe", "ms-teams.exe", "zoom.exe",
    "code.exe", "windowsterminal.exe", "searchhost.exe", "startmenuexperiencehost.exe",
    "shellexperiencehost.exe", "lockapp.exe", "textinputhost.exe", "claude.exe",
    "nvidia app.exe", "nvcontainer.exe", "replaybuffer.exe", "python.exe", "pythonw.exe",
    "taskmgr.exe", "mstsc.exe", "photos.exe",
    # screenshot tools and overlays: they cover the screen for a moment but aren't games
    "screenclippinghost.exe", "snippingtool.exe", "screensketch.exe", "sharex.exe",
    "greenshot.exe", "lightshot.exe", "snagit32.exe", "snagiteditor.exe", "flameshot.exe",
    "magnify.exe", "osk.exe", "nvidia overlay.exe", "gameoverlayui.exe", "gameoverlayui64.exe",
    "rtss.exe", "msedgewebview2.exe", "lively.exe", "wallpaper32.exe", "wallpaper64.exe",
}
NOT_GAME_PREFIXES = ("powertoys",)  # PowerToys.ColorPickerUI.exe, PowerToys.PowerOCR.exe, ...
DESKTOP_CLASSES = {"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"}


def classify(win, extra_games=(), ignored=()):
    """Returns a game dict {name, exe, pid, monitor, sure} or None.

    sure=True: on your "always a game" list or in a game library folder.
    sure=False: only guessed because the window covers the whole screen."""
    if not win or not win["path"] or win["class"] in DESKTOP_CLASSES:
        return None
    exe = os.path.basename(win["path"]).lower()
    extra = {e.lower() for e in extra_games}
    if exe in {i.lower() for i in ignored}:
        return None
    path = win["path"].lower()
    is_game = sure = exe in extra
    if not is_game and exe not in NOT_GAMES and not exe.startswith(NOT_GAME_PREFIXES):
        if any(h in path for h in GAME_PATH_HINTS) and "\\windows\\" not in path:
            # WindowsApps holds ordinary Store apps too: only count it when fullscreen
            if "\\windowsapps\\" in path:
                is_game = _covers_monitor(win)
            else:
                is_game = sure = True
        elif _covers_monitor(win) and "\\windows\\" not in path:
            is_game = True
    if not is_game:
        return None
    name = win["title"].strip() or os.path.splitext(os.path.basename(win["path"]))[0]
    return {"name": name, "exe": exe, "pid": win["pid"], "monitor": win["monitor"], "sure": sure}


def _covers_monitor(win):
    m = win.get("monitor")
    if not m:
        return False
    l, t, r, b = win["rect"]
    return l <= m["x"] and t <= m["y"] and r >= m["x"] + m["w"] and b >= m["y"] + m["h"]


class GameWatcher(threading.Thread):
    """Polls the focused window. Calls on_change(game_or_None) when the active
    game starts or ends. A game counts as running until its process exits,
    even if you alt-tab away from it."""

    def __init__(self, get_cfg, on_change, interval=2.0):
        super().__init__(daemon=True, name="gamewatch")
        self.get_cfg = get_cfg
        self.on_change = on_change
        self.interval = interval
        self.current = None
        self._stop = threading.Event()

    def run(self):
        while not self._stop.wait(self.interval):
            try:
                cfg = self.get_cfg()
                win = winapi.foreground_window()
                game = classify(win, cfg.get("extra_games", []), cfg.get("ignored_apps", []))
                if (game and self.current and game["pid"] != self.current["pid"]
                        and not game["sure"] and winapi.is_process_alive(self.current["pid"])):
                    # Something else went fullscreen (a screenshot overlay, a video...) while
                    # a game is still running: keep following the game.
                    game = None
                if game:
                    if not self.current or self.current["pid"] != game["pid"]:
                        self.current = game
                        self.on_change(game)
                    elif game["monitor"] and self.current["monitor"] != game["monitor"]:
                        self.current = game  # the game moved to another screen
                        self.on_change(game)
                elif self.current and not winapi.is_process_alive(self.current["pid"]):
                    self.current = None
                    self.on_change(None)
            except Exception:
                time.sleep(1)

    def stop(self):
        self._stop.set()
