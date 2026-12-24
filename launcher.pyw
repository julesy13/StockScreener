"""Opens the dashboard in its own window, starting the server first if needed (Windows).

The desktop icon runs this file. To create the icon, double-click
"Create desktop icon.bat" or run:  .venv\\Scripts\\python.exe launcher.pyw --install
"""
import ctypes
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
import webbrowser
import winreg

HERE      = os.path.dirname(os.path.abspath(__file__))
SCRIPTS   = os.path.dirname(sys.executable)
LOG_FILE  = os.path.join(HERE, "launcher.log")
PORT      = int(os.environ.get("PORT", 8050))
URL       = f"http://localhost:{PORT}"      # same address as before: the browser ties Learn progress to it
APP_ID    = "stock-screener"                # as in window_watch.py
TITLE     = "Stock Screener"
TIMEOUT_S = 120
# browsers that can show a page in its own window, without tabs or an address bar
APP_MODE_BROWSERS = {"chrome.exe", "msedge.exe", "brave.exe", "vivaldi.exe"}


def show_error(text):
    ctypes.windll.user32.MessageBoxW(None, text, TITLE, 0x10)    # MB_ICONERROR


def probe():
    """'ours' if the dashboard answers on PORT, 'other' if something else does, else None."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/api/ping", timeout=2) as r:
            return "ours" if json.load(r).get("app") == APP_ID else "other"
    except urllib.error.HTTPError:
        return "other"
    except (urllib.error.URLError, ConnectionError, TimeoutError):
        return None
    except Exception:           # answered, but not with our JSON
        return "other"


def default_browser():
    """Path of the default browser's .exe, or None."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\Shell\Associations"
                            r"\UrlAssociations\http\UserChoice") as k:
            prog_id = winreg.QueryValueEx(k, "ProgId")[0]
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, prog_id + r"\shell\open\command") as k:
            command = winreg.QueryValueEx(k, "")[0]
    except OSError:
        return None
    exe = command.split('"')[1] if command.startswith('"') else command.split(" ")[0]
    return exe if os.path.isfile(exe) else None


def open_window():
    exe = default_browser()
    if exe and os.path.basename(exe).lower() in APP_MODE_BROWSERS:
        subprocess.Popen([exe, f"--app={URL}"])
    else:
        webbrowser.open(URL)


def start_server():
    env = dict(os.environ, SCREENER_AUTOSTOP="1", PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8")
    # python.exe with a hidden console, not pythonw.exe: Windows Firewall rules are per
    # program, and python.exe is the one already in use for phone access
    with open(LOG_FILE, "w", encoding="utf-8") as log:
        return subprocess.Popen([os.path.join(SCRIPTS, "python.exe"), "app.py"], cwd=HERE, env=env,
                                stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                creationflags=subprocess.CREATE_NO_WINDOW)


def splash():
    """Small 'Starting...' window. Returns its Tk root, or None if tkinter is unavailable."""
    try:
        import tkinter as tk
        root = tk.Tk()
    except Exception:
        return None
    root.overrideredirect(True)
    root.attributes("-topmost", True)
    root.configure(bg="#3e5079")
    tk.Label(root, text="Starting Stock Screener…", bg="#3e5079", fg="white",
             font=("Segoe UI", 13), padx=36, pady=24).pack()
    root.update_idletasks()
    w, h = root.winfo_reqwidth(), root.winfo_reqheight()
    root.geometry(f"+{(root.winfo_screenwidth() - w) // 2}+{(root.winfo_screenheight() - h) // 2}")
    root.update()
    return root


def wait_until_ready(proc):
    """True once the server answers; False if it exits or takes longer than TIMEOUT_S."""
    deadline = time.monotonic() + TIMEOUT_S
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return False
        if probe() == "ours":
            return True
        time.sleep(0.25)
    proc.kill()
    return False


def launch():
    # Held until this process exits: a second click while starting must not start a second server
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW(None, False, f"Local\\StockScreenerLauncher{PORT}")
    if ctypes.get_last_error() == 183:      # ERROR_ALREADY_EXISTS
        return

    state = probe()
    if state == "other":
        show_error(f"Another program is using port {PORT}.\n\nIf an older Stock Screener is open "
                   "in a terminal, press Ctrl+C there, then click the icon again.")
        return
    if state is None:
        root = splash()
        ready = wait_until_ready(start_server())
        if root:
            root.destroy()
        if not ready:
            with open(LOG_FILE, encoding="utf-8", errors="replace") as f:
                tail = "".join(f.readlines()[-12:])
            show_error(f"Stock Screener did not start.\n\n{tail}\nFull log: {LOG_FILE}")
            return
    open_window()


def install():
    """Create (or refresh) the desktop icon."""
    script = """
$desktop = [Environment]::GetFolderPath('Desktop')
$s = (New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path $desktop 'Stock Screener.lnk'))
$s.TargetPath = $env:SS_TARGET
$s.Arguments = '"' + $env:SS_SCRIPT + '"'
$s.WorkingDirectory = $env:SS_DIR
$s.IconLocation = $env:SS_ICON
$s.Description = 'Open the Stock Screener dashboard'
$s.Save()
Write-Output $s.FullName
"""
    env = dict(os.environ, SS_TARGET=os.path.join(SCRIPTS, "pythonw.exe"),
               SS_SCRIPT=os.path.join(HERE, "launcher.pyw"), SS_DIR=HERE,
               SS_ICON=os.path.join(HERE, "launcher.ico"))
    out = subprocess.run(["powershell", "-NoProfile", "-Command", script], env=env,
                         check=True, capture_output=True, text=True).stdout.strip()
    print(f"Created {out}")


if __name__ == "__main__":
    if "--install" in sys.argv[1:]:
        install()
    else:
        launch()
