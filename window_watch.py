"""Counts open dashboard windows, so a server started from the desktop icon can stop itself.

The desktop icon starts app.py with no terminal, so there is no Ctrl+C. Instead,
assets/window.js reports each page as it opens and closes, and the server exits once
the last one has been closed for GRACE_S seconds. If a "closed" report is lost (browser
crash, discarded tab), the server just keeps running: never the other way around.

A server started from a terminal has the same routes but never stops itself.
"""
import os
import threading
import time

from flask import jsonify

APP_ID  = "stock-screener"      # lets launcher.pyw tell this server from another program
GRACE_S = 20                    # long enough for a page refresh or a second icon click


class WindowWatch:
    def __init__(self, grace_s=GRACE_S, now=time.monotonic):
        self._grace_s, self._now = grace_s, now
        self._lock = threading.Lock()
        self._open = set()
        self._idle_since = None         # None until a first window has opened and closed

    def opened(self, wid):
        with self._lock:
            self._open.add(wid)
            self._idle_since = None

    def closed(self, wid):
        with self._lock:
            if wid in self._open:
                self._open.remove(wid)
                if not self._open:
                    self._idle_since = self._now()

    def touch(self):
        """The launcher is about to open a window: restart the countdown if there is one."""
        with self._lock:
            if self._idle_since is not None:
                self._idle_since = self._now()

    def should_stop(self):
        with self._lock:
            return self._idle_since is not None and self._now() - self._idle_since > self._grace_s


def install(server):
    """Add the routes to the Flask server; stop it when idle if the launcher started it."""
    watch = WindowWatch()

    @server.route("/api/ping")
    def api_ping():
        watch.touch()
        return jsonify(app=APP_ID)

    @server.route("/api/window/<wid>/<event>", methods=["POST"])
    def api_window(wid, event):
        if event == "open":
            watch.opened(wid)
        elif event == "close":
            watch.closed(wid)
        else:
            return "", 404
        return "", 204

    if os.environ.get("SCREENER_AUTOSTOP") == "1":
        def run():
            while not watch.should_stop():
                time.sleep(1)
            print("Last window closed: stopping.", flush=True)
            os._exit(0)
        threading.Thread(target=run, daemon=True).start()
