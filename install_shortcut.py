#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Create a desktop shortcut for ClipSage (Windows).

Run once after downloading the repository:

    python install_shortcut.py

This creates a "ClipSage" icon on your desktop. Double-click it to start
the app. No dependencies; uses only the Python standard library.
"""
import os
import subprocess
import sys

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
CLIPSE = os.path.join(SCRIPT_DIR, "clipse.py")
PYTHONW = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
if not os.path.isfile(PYTHONW):
    PYTHONW = sys.executable  # fallback (may show a console window)
APPDATA = os.path.join(os.environ.get("APPDATA", ""), "ClipSage")
ICON = os.path.join(APPDATA, "icon.ico")
DESKTOP = os.path.join(os.path.join(os.environ.get("USERPROFILE", ""), "Desktop"),
                       "ClipSage.lnk")

# Make sure the tray icon exists (clipse generates it at first run; do it now
# so the shortcut gets the real icon immediately).
try:
    sys.path.insert(0, SCRIPT_DIR)
    import clipse
    os.makedirs(APPDATA, exist_ok=True)
    clipse.write_icon(ICON)
except Exception:
    pass

if not os.path.isfile(CLIPSE):
    print("ERROR: clipse.py not found next to this script.")
    sys.exit(1)

ps = (
    "$ws = New-Object -ComObject WScript.Shell; "
    f"$s = $ws.CreateShortcut('{DESKTOP}'); "
    f"$s.TargetPath = '{PYTHONW}'; "
    f"$s.Arguments = '{CLIPSE}'; "
    f"$s.WorkingDirectory = '{SCRIPT_DIR}'; "
    f"$s.IconLocation = '{ICON}'; "
    "$s.Description = 'ClipSage - clipboard history'; "
    "$s.Save()"
)
r = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                   capture_output=True, text=True)
if r.returncode == 0:
    print(f"Done! Desktop shortcut created:\n  {DESKTOP}\n\n"
          "Double-click it to start ClipSage (tray icon, hotkey Ctrl + `).")
else:
    print("Failed to create the shortcut.")
    if r.stderr:
        print(r.stderr)
    print("Alternative: right-click on the desktop -> New -> Shortcut ->\n"
          f"  {PYTHONW} {CLIPSE}")
