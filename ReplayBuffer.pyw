"""ReplayBuffer: always-on instant replay for Windows.

  ReplayBuffer.pyw              start the tray app (normal use)
  ReplayBuffer.pyw --background same, started by Windows at login
  ReplayBuffer.pyw --settings   open the settings window
"""
import logging
import logging.handlers
import os
import sys


def setup_logging():
    from rb import config
    os.makedirs(config.LOCAL_DIR, exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(config.LOG_PATH, maxBytes=2_000_000, backupCount=2,
                                                   encoding="utf-8")
    logging.basicConfig(level=logging.INFO, handlers=[handler],
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")


def main():
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    setup_logging()
    from rb import winapi
    winapi.set_dpi_aware()
    if "--settings" in sys.argv:
        from rb import settings_ui
        settings_ui.run()
        return
    if not winapi.acquire_single_instance():
        # Already running: show settings instead of starting a second recorder.
        from rb import settings_ui
        settings_ui.run()
        return
    from rb.app import App
    logging.getLogger("main").info("starting (args=%s)", sys.argv[1:])
    try:
        App().run()
    except Exception:
        logging.getLogger("main").exception("crashed")
        raise


if __name__ == "__main__":
    main()
