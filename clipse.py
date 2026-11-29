#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ClipSage — a tiny, dependency-free clipboard history manager for Windows.
Copyright (c) 2026 Haiwei Zhai. Released under the MIT License.

Everything you copy (text) is remembered locally. Press the global hotkey any
time to search the history and paste any older item back into the app you
were using.

    hotkey   Ctrl + `              (configurable, see HOTKEY below)
    run      pythonw clipse.py    (or: python clipse.py)

Requirements: Windows 10/11 + Python 3.8+ with tkinter (included in the
official python.org installer). No pip installs, no registry hacks — one file.
"""
import json
import hashlib
import os
import queue
import re
import struct
import sys
import threading
import time
import traceback
import zlib

import ctypes
import ctypes.wintypes as W

try:
    import tkinter as tk
    from tkinter import messagebox
except ImportError:  # python installed without Tcl/Tk
    tk = None
    messagebox = None

APP_NAME = "ClipSage"
VERSION = "1.5.2"

# ------------------------------------------------------------------- config --
HOTKEY_MODS = ("ctrl",)         # default hotkey modifiers ("win"/"ctrl"/"alt"/"shift")
HOTKEY_KEY = "`"                # default hotkey key (letter, digit, ` or F1-F12)
MAX_ENTRIES = 300                # how many clipboard items to remember
MAX_TEXT = 50_000                # ignore payloads longer than this (chars)
MAX_IMAGE_BYTES = 10 * 1024 * 1024   # ignore clipboard images larger than this
PASTE_RETRY = 3                  # retries when the clipboard is briefly locked
FIRE_COOLDOWN = 0.4              # seconds between two hotkey activations

APPDATA = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), APP_NAME)
HISTORY_FILE = os.path.join(APPDATA, "history.json")
ICON_FILE = os.path.join(APPDATA, "icon.ico")
LOG_FILE = os.path.join(APPDATA, "log.txt")
CONFIG_FILE = os.path.join(APPDATA, "config.json")
IMAGES_DIR = os.path.join(APPDATA, "images")

# Runtime hotkey state: defaults above, overridden by config.json at startup
# and by the in-app "Change hotkey" dialog.
hotkey_mods = list(HOTKEY_MODS)
hotkey_key = HOTKEY_KEY

LOG_ENABLED = "--log" in sys.argv

# --------------------------------------------------------------- win32 basics --
user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32")

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, W.HWND, W.UINT, W.WPARAM, W.LPARAM)

CF_UNICODETEXT = 13
CF_BITMAP = 2
CF_DIB = 8
GMEM_MOVEABLE = 0x0002
IMAGE_ICON = 1
LR_LOADFROMFILE = 0x0010
SPI_GETWORKAREA = 0x0030

WM_TRAY = 0x0400 + 1
WM_TRAYQUIT = 0x0400 + 2
WM_TRAYCMD = 0x0400 + 3
WM_CLIPBOARDUPDATE = 0x031D
WM_HOTKEY = 0x0312
WM_LBUTTONUP = 0x0202
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONUP = 0x0205
WM_KEYDOWN, WM_KEYUP = 0x0100, 0x0101
WM_SYSKEYDOWN, WM_SYSKEYUP = 0x0104, 0x0105

NIM_ADD, NIM_MODIFY, NIM_DELETE = 0, 1, 2
NIF_MESSAGE, NIF_ICON, NIF_TIP = 0x1, 0x2, 0x4
HWND_MESSAGE = W.HWND(-3)
SW_SHOW = 5

MF_STRING, MF_SEPARATOR = 0x0000, 0x0800
TPM_RETURNCMD, TPM_RIGHTBUTTON = 0x0100, 0x0002
WM_CONTEXTMENU = 0x007B
MENU_OPEN, MENU_HOTKEY, MENU_CLEAR, MENU_EXIT = 1, 2, 3, 4

VK_LWIN, VK_RWIN, VK_SHIFT, VK_CONTROL, VK_MENU = 0x5B, 0x5C, 0x10, 0x11, 0x12
KEYEVENTF_KEYUP = 0x0002
ERROR_ALREADY_EXISTS = 183

# RegisterHotKey modifiers. The hotkey is registered with the OS, which owns
# swallowing the keystrokes AND the modifier state — unlike a manual keyboard
# hook, it can never eat a key-up and leave a modifier stuck "down".
MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_WIN, MOD_NOREPEAT = 0x0001, 0x0002, 0x0004, 0x0008, 0x4000
HOTKEY_ID = 1
MOD_MAP = {"win": MOD_WIN, "ctrl": MOD_CONTROL, "shift": MOD_SHIFT, "alt": MOD_ALT}

HOTKEY_LABELS = {"win": "Win", "ctrl": "Ctrl", "shift": "Shift", "alt": "Alt"}

# keysym -> the single char we store in config (Tk keysyms for OEM/punct keys)
KEYSYM_TO_KEY = {
    "grave": "`", "asciitilde": "~", "minus": "-", "underscore": "-",
    "equal": "=", "plus": "=", "bracketleft": "[", "braceleft": "[",
    "bracketright": "]", "braceright": "]", "backslash": "\\", "bar": "\\",
    "semicolon": ";", "colon": ";", "apostrophe": "'", "quotedbl": "'",
    "comma": ",", "less": ",", "period": ".", "greater": ".", "slash": "/",
    "question": "/", "space": " ", "exclam": "1", "at": "2", "numbersign": "3",
    "dollar": "4", "percent": "5", "asciicircum": "6", "ampersand": "7",
    "asterisk": "8", "parenleft": "9", "parenright": "0",
}

MODIFIER_KEYSYMS = {"Control_L", "Control_R", "Alt_L", "Alt_R", "Shift_L",
                    "Shift_R", "Super_L", "Super_R", "Win_L", "Win_R",
                    "Meta_L", "Meta_R", "Caps_Lock", "Num_Lock", "Scroll_Lock"}

_OEM_VKS = {"-": 0xBD, "=": 0xBB, "[": 0xDB, "]": 0xDD, "\\": 0xDC,
            ";": 0xBA, "'": 0xDE, ",": 0xBC, ".": 0xBE, "/": 0xBF}


def hotkey_vk(key=None):
    """Virtual-key code for a hotkey key (backtick lives on VK_OEM_3 = 0xC0)."""
    k = key if key is not None else hotkey_key
    if k in ("`", "~"):
        return 0xC0
    if k in _OEM_VKS:
        return _OEM_VKS[k]
    if len(k) > 1 and k.upper().startswith("F") and k[1:].isdigit():
        n = int(k[1:])
        if 1 <= n <= 12:
            return 0x70 + n - 1
    return ord(k.upper())


def hotkey_label_of(mods, key):
    return "+".join([HOTKEY_LABELS[m] for m in mods] + [key.upper()])


def hotkey_label():
    return hotkey_label_of(hotkey_mods, hotkey_key)


def valid_hotkey(mods, key):
    """A combo must contain at least one real modifier (ctrl/alt/win) so that
    plain typing is never swallowed, and a single non-modifier key."""
    if not isinstance(mods, list) or not mods:
        return False
    if not all(m in MOD_MAP for m in mods):
        return False
    if not any(m in ("ctrl", "alt", "win") for m in mods):
        return False
    if not isinstance(key, str):
        return False
    if len(key) == 1 and (key.isalnum() or key in _OEM_VKS or key in ("`", "~", " ")):
        return True
    return key.upper().startswith("F") and key[1:].isdigit() and 1 <= int(key[1:]) <= 12


def load_config():
    cfg = {}
    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            mods = data.get("hotkey_mods")
            key = data.get("hotkey_key")
            if valid_hotkey(mods, key):
                cfg["hotkey_mods"] = list(mods)
                cfg["hotkey_key"] = key
    except (OSError, ValueError):
        pass
    return cfg


def save_config():
    try:
        tmp = CONFIG_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"hotkey_mods": list(hotkey_mods), "hotkey_key": hotkey_key}, f)
        os.replace(tmp, CONFIG_FILE)
    except OSError:
        pass

VK_MAP = {
    "win": (VK_LWIN, VK_RWIN),
    "ctrl": (VK_CONTROL,),
    "shift": (VK_SHIFT,),
    "alt": (VK_MENU,),
}


class GUID(ctypes.Structure):
    _fields_ = [("Data1", W.DWORD), ("Data2", W.WORD), ("Data3", W.WORD),
                ("Data4", W.BYTE * 8)]


class NOTIFYICONDATA(ctypes.Structure):
    _fields_ = [
        ("cbSize", W.DWORD), ("hWnd", W.HWND), ("uID", W.UINT), ("uFlags", W.UINT),
        ("uCallbackMessage", W.UINT), ("hIcon", W.HICON), ("szTip", W.WCHAR * 128),
        ("dwState", W.DWORD), ("dwStateMask", W.DWORD), ("szInfo", W.WCHAR * 256),
        ("uTimeoutOrVersion", W.UINT), ("szInfoTitle", W.WCHAR * 64),
        ("dwInfoFlags", W.DWORD), ("guidItem", GUID), ("hBalloonIcon", W.HICON),
    ]


class WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", W.UINT), ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
        ("hInstance", W.HINSTANCE), ("hIcon", W.HICON), ("hCursor", W.HANDLE),
        ("hbrBackground", W.HANDLE), ("lpszMenuName", W.LPCWSTR),
        ("lpszClassName", W.LPCWSTR),
    ]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", W.DWORD), ("biWidth", W.LONG), ("biHeight", W.LONG),
        ("biPlanes", W.WORD), ("biBitCount", W.WORD), ("biCompression", W.DWORD),
        ("biSizeImage", W.DWORD), ("biXPelsPerMeter", W.LONG),
        ("biYPelsPerMeter", W.LONG), ("biClrUsed", W.DWORD), ("biClrImportant", W.DWORD),
    ]


def _set_sigs():
    user32.OpenClipboard.argtypes = [W.HWND]
    user32.OpenClipboard.restype = W.BOOL
    user32.CloseClipboard.restype = W.BOOL
    user32.EmptyClipboard.restype = W.BOOL
    user32.GetClipboardData.argtypes = [W.UINT]
    user32.GetClipboardData.restype = W.HANDLE
    user32.SetClipboardData.argtypes = [W.UINT, W.HANDLE]
    user32.SetClipboardData.restype = W.HANDLE
    user32.IsClipboardFormatAvailable.argtypes = [W.UINT]
    user32.IsClipboardFormatAvailable.restype = W.BOOL

    kernel32.GlobalAlloc.argtypes = [W.UINT, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = W.HGLOBAL
    kernel32.GlobalLock.argtypes = [W.HGLOBAL]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [W.HGLOBAL]
    kernel32.GlobalUnlock.restype = W.BOOL
    kernel32.GlobalFree.argtypes = [W.HGLOBAL]
    kernel32.GlobalSize.argtypes = [W.HGLOBAL]
    kernel32.GlobalSize.restype = ctypes.c_size_t
    kernel32.RtlMoveMemory.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t]
    kernel32.GetModuleHandleW.argtypes = [W.LPCWSTR]
    kernel32.GetModuleHandleW.restype = W.HMODULE
    kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, W.BOOL, W.LPCWSTR]
    kernel32.CreateMutexW.restype = W.HANDLE
    kernel32.GetLastError.restype = W.DWORD
    kernel32.GetCurrentThreadId.restype = W.DWORD

    user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
    user32.GetAsyncKeyState.restype = ctypes.c_short
    user32.keybd_event.argtypes = [W.BYTE, W.BYTE, W.DWORD, ctypes.c_void_p]
    user32.GetForegroundWindow.restype = W.HWND
    user32.IsWindow.argtypes = [W.HWND]
    user32.IsWindow.restype = W.BOOL
    user32.GetWindowThreadProcessId.argtypes = [W.HWND, ctypes.POINTER(W.DWORD)]
    user32.GetWindowThreadProcessId.restype = W.DWORD
    user32.SetForegroundWindow.argtypes = [W.HWND]
    user32.SetForegroundWindow.restype = W.BOOL
    user32.ShowWindow.argtypes = [W.HWND, ctypes.c_int]
    user32.AttachThreadInput.argtypes = [W.DWORD, W.DWORD, W.BOOL]
    user32.AttachThreadInput.restype = W.BOOL
    user32.SystemParametersInfoW.argtypes = [W.UINT, W.UINT, ctypes.c_void_p, W.UINT]
    user32.GetCursorPos.argtypes = [ctypes.POINTER(W.POINT)]
    user32.SetProcessDPIAware.restype = W.BOOL

    user32.LoadImageW.argtypes = [W.HINSTANCE, W.LPCWSTR, W.UINT, ctypes.c_int,
                                  ctypes.c_int, W.UINT]
    user32.LoadImageW.restype = W.HICON

    user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
    user32.RegisterClassW.restype = ctypes.c_ushort
    user32.CreateWindowExW.argtypes = [W.DWORD, W.LPCWSTR, W.LPCWSTR, W.DWORD,
                                       ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                       W.HWND, W.HMENU, W.HINSTANCE, ctypes.c_void_p]
    user32.CreateWindowExW.restype = W.HWND
    user32.GetMessageW.argtypes = [ctypes.POINTER(W.MSG), W.HWND, W.UINT, W.UINT]
    user32.GetMessageW.restype = ctypes.c_int
    user32.TranslateMessage.argtypes = [ctypes.POINTER(W.MSG)]
    user32.DispatchMessageW.argtypes = [ctypes.POINTER(W.MSG)]
    user32.DefWindowProcW.argtypes = [W.HWND, W.UINT, W.WPARAM, W.LPARAM]
    user32.DefWindowProcW.restype = LRESULT
    user32.PostThreadMessageW.argtypes = [W.DWORD, W.UINT, W.WPARAM, W.LPARAM]
    user32.PostThreadMessageW.restype = W.BOOL
    user32.PostMessageW.argtypes = [W.HWND, W.UINT, W.WPARAM, W.LPARAM]
    user32.PostMessageW.restype = W.BOOL
    user32.FindWindowW.argtypes = [W.LPCWSTR, W.LPCWSTR]
    user32.FindWindowW.restype = W.HWND
    user32.GetParent.argtypes = [W.HWND]
    user32.GetParent.restype = W.HWND

    shell32.Shell_NotifyIconW.argtypes = [W.DWORD, ctypes.c_void_p]
    shell32.Shell_NotifyIconW.restype = W.BOOL
    user32.AddClipboardFormatListener.argtypes = [W.HWND]
    user32.AddClipboardFormatListener.restype = W.BOOL

    user32.RegisterHotKey.argtypes = [W.HWND, ctypes.c_int, W.UINT, W.UINT]
    user32.RegisterHotKey.restype = W.BOOL
    user32.UnregisterHotKey.argtypes = [W.HWND, ctypes.c_int]
    user32.UnregisterHotKey.restype = W.BOOL

    user32.MessageBoxW.argtypes = [W.HWND, W.LPCWSTR, W.LPCWSTR, W.UINT]
    user32.MessageBoxW.restype = ctypes.c_int

    user32.GetDC.argtypes = [W.HWND]
    user32.GetDC.restype = W.HDC
    user32.ReleaseDC.argtypes = [W.HWND, W.HDC]
    gdi32.CreateDIBitmap.argtypes = [W.HDC, ctypes.POINTER(BITMAPINFOHEADER), W.DWORD,
                                     ctypes.c_void_p, ctypes.POINTER(BITMAPINFOHEADER), W.UINT]
    gdi32.CreateDIBitmap.restype = W.HANDLE
    gdi32.DeleteObject.argtypes = [W.HGDIOBJ]

    user32.CreatePopupMenu.restype = W.HMENU
    user32.AppendMenuW.argtypes = [W.HMENU, W.UINT, ctypes.c_void_p, W.LPCWSTR]
    user32.TrackPopupMenu.argtypes = [W.HMENU, W.UINT, ctypes.c_int, ctypes.c_int,
                                      ctypes.c_int, W.HWND, ctypes.c_void_p]
    user32.TrackPopupMenu.restype = ctypes.c_int
    user32.DestroyMenu.argtypes = [W.HMENU]
    user32.DestroyMenu.restype = W.BOOL


_set_sigs()

# ------------------------------------------------------------------- helpers --


def log(msg):
    if not LOG_ENABLED:
        return
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(time.strftime("%H:%M:%S ") + msg + "\n")
    except OSError:
        pass


def get_clipboard_text():
    if not user32.IsClipboardFormatAvailable(CF_UNICODETEXT):
        return None
    if not user32.OpenClipboard(None):
        return None
    text = None
    try:
        h = user32.GetClipboardData(CF_UNICODETEXT)
        if h:
            p = kernel32.GlobalLock(h)
            if p:
                try:
                    text = ctypes.wstring_at(ctypes.cast(p, W.LPCWSTR))
                finally:
                    kernel32.GlobalUnlock(h)
    finally:
        user32.CloseClipboard()
    return text


def set_clipboard_text(text):
    if not user32.OpenClipboard(None):
        return False
    try:
        user32.EmptyClipboard()
        data = text.encode("utf-16-le") + b"\x00\x00"
        h = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
        if not h:
            return False
        p = kernel32.GlobalLock(h)
        if not p:
            kernel32.GlobalFree(h)
            return False
        buf = ctypes.create_string_buffer(data, len(data))
        kernel32.RtlMoveMemory(p, buf, len(data))
        kernel32.GlobalUnlock(h)
        if not user32.SetClipboardData(CF_UNICODETEXT, h):
            kernel32.GlobalFree(h)
            return False
        return True
    finally:
        user32.CloseClipboard()


def set_clipboard_retry(text):
    for _ in range(PASTE_RETRY):
        if set_clipboard_text(text):
            return True
        time.sleep(0.05)
    return False


def force_foreground(hwnd):
    fg = user32.GetForegroundWindow()
    if fg == hwnd:
        return True
    cur = kernel32.GetCurrentThreadId()
    fgt = user32.GetWindowThreadProcessId(fg, None) if fg else 0
    tgt = user32.GetWindowThreadProcessId(hwnd, None)
    if fgt:
        user32.AttachThreadInput(cur, fgt, True)
    if tgt and tgt != fgt:
        user32.AttachThreadInput(cur, tgt, True)
    user32.ShowWindow(hwnd, SW_SHOW)
    ok = user32.SetForegroundWindow(hwnd)
    if fgt:
        user32.AttachThreadInput(cur, fgt, False)
    if tgt and tgt != fgt:
        user32.AttachThreadInput(cur, tgt, False)
    return bool(ok)


def preview(text):
    """One-line, truncated version of a stored item for the listbox."""
    t = re.sub(r"\s*\r?\n\s*", " ⏎ ", text)
    t = re.sub(r"\s+", " ", t).strip()
    return t if len(t) <= 120 else t[:119] + "…"


def entry_label(e):
    """Listbox line for a history entry (text or image), with a short date."""
    if e.get("t"):
        body = preview(e["t"])
        if len(body) > 110:
            body = body[:109] + "…"
        return body + "  ·  " + ts_compact(e.get("ts", 0))
    return f"🖼 image  {e['w']}×{e['h']}  {ts_compact(e.get('ts', 0))}"


def ts_full(ts):
    """'Copied at 11/29/2026, 1:54:21 PM' (the Win+V-style hover tooltip)."""
    if not ts:
        return ""
    t = time.localtime(ts)
    h12 = t.tm_hour % 12 or 12
    ampm = "AM" if t.tm_hour < 12 else "PM"
    return (f"Copied at {t.tm_mon}/{t.tm_mday}/{t.tm_year}, "
            f"{h12}:{t.tm_min:02d}:{t.tm_sec:02d} {ampm}")


def ts_compact(ts):
    """'11/29 13:54'"""
    if not ts:
        return ""
    t = time.localtime(ts)
    return f"{t.tm_mon}/{t.tm_mday} {t.tm_hour:02d}:{t.tm_min:02d}"


def entry_search_text(e):
    """Text used for filtering: label + numeric timestamp, so queries like
    '11/29', '13:54' or '2026' filter by copy time (12h and 24h forms)."""
    t = time.localtime(e.get("ts", 0))
    stamp24 = (f"{t.tm_mon}/{t.tm_mday}/{t.tm_year} "
               f"{t.tm_hour:02d}:{t.tm_min:02d}:{t.tm_sec:02d}")
    h12 = t.tm_hour % 12 or 12
    ampm = "AM" if t.tm_hour < 12 else "PM"
    stamp12 = f"{t.tm_mon}/{t.tm_mday}/{t.tm_year} {h12}:{t.tm_min:02d}:{t.tm_sec:02d} {ampm}"
    return (entry_label(e) + " " + stamp24 + " " + stamp12).lower()


# ------------------------------------------------------------- history (json) --


def load_history():
    try:
        with open(HISTORY_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, list):
            out = []
            for e in data:
                if not isinstance(e, dict):
                    continue
                if isinstance(e.get("t"), str):
                    out.append({"t": e["t"], "ts": float(e.get("ts", 0))})
                elif isinstance(e.get("img"), str) and isinstance(e.get("dib"), str):
                    png = os.path.join(IMAGES_DIR, e["img"])
                    dib = os.path.join(IMAGES_DIR, e["dib"])
                    if not os.path.isfile(dib):
                        log(f"load_history: dropping image entry, .dib missing: {e['dib']}")
                        continue
                    if not os.path.isfile(png):
                        # Self-heal: regenerate a missing thumbnail from the DIB.
                        try:
                            with open(dib, "rb") as f:
                                dib_to_png(f.read(), png)
                            log(f"load_history: regenerated missing thumbnail {e['img']}")
                        except Exception as ex:
                            log(f"load_history: could not regenerate {e['img']}: {ex}")
                            continue
                    out.append({"img": e["img"], "dib": e["dib"],
                                "w": int(e.get("w", 0)), "h": int(e.get("h", 0)),
                                "sha": e.get("sha", ""), "ts": float(e.get("ts", 0))})
            return out[:MAX_ENTRIES]
    except (OSError, ValueError):
        pass
    return []


def save_history(history):
    try:
        tmp = HISTORY_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(history[:MAX_ENTRIES], f, ensure_ascii=False)
        os.replace(tmp, HISTORY_FILE)
    except Exception as e:
        # UnicodeEncodeError etc. (lone surrogates in copied text) must never
        # take the app down: the caller's event loop depends on this returning.
        log(f"save_history failed: {e}")


# ------------------------------------------------------------- icon (runtime) --

TEAL = (18, 166, 148)
TEAL_D = (10, 128, 115)
WHITE = (255, 255, 255)
GREY = (199, 231, 227)


def _icon_pixels():
    S = 32

    def in_rr(x, y, r):
        if x < r and y < r:
            return (x - r) ** 2 + (y - r) ** 2 <= r * r
        if x > S - 1 - r and y < r:
            return (x - (S - 1 - r)) ** 2 + (y - r) ** 2 <= r * r
        if x < r and y > S - 1 - r:
            return (x - r) ** 2 + (y - (S - 1 - r)) ** 2 <= r * r
        if x > S - 1 - r and y > S - 1 - r:
            return (x - (S - 1 - r)) ** 2 + (y - (S - 1 - r)) ** 2 <= r * r
        return True

    p = [[(0, 0, 0, 0)] * S for _ in range(S)]
    R = 7
    for y in range(S):
        for x in range(S):
            if not in_rr(x, y, R):
                continue
            c = TEAL
            for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                nx, ny = x + dx, y + dy
                if not (0 <= nx < S and 0 <= ny < S) or not in_rr(nx, ny, R):
                    c = TEAL_D
                    break
            p[y][x] = (*c, 255)

    def fill(x0, y0, x1, y1, c):
        for y in range(y0, y1 + 1):
            for x in range(x0, x1 + 1):
                p[y][x] = (*c, 255)

    fill(8, 6, 23, 26, WHITE)     # clipboard board
    fill(13, 3, 18, 5, WHITE)     # clip tab
    fill(11, 11, 20, 13, GREY)    # text line 1
    fill(11, 15, 20, 17, GREY)    # text line 2
    fill(11, 19, 20, 21, GREY)    # text line 3
    return p


def write_icon(path):
    """Generate a 32x32 .ico (BMP-compressed entry) with pure stdlib."""
    Wpx = Hpx = 32
    p = _icon_pixels()
    xor = bytearray()
    for y in range(Hpx - 1, -1, -1):           # BMP rows are bottom-up
        for x in range(Wpx):
            r, g, b, a = p[y][x]
            xor += bytes((b, g, r, a))         # BGRA
    stride = ((Wpx + 31) // 32) * 4
    mask = bytearray()
    for y in range(Hpx - 1, -1, -1):
        row = bytearray(stride)
        for x in range(Wpx):
            if p[y][x][3] < 128:               # transparent pixel
                row[x // 8] |= 0x80 >> (x % 8)
        mask += row
    bih = struct.pack("<IiiHHIIiiII", 40, Wpx, Hpx * 2, 1, 32, 0,
                      len(xor) + len(mask), 0, 0, 0, 0)
    icondir = struct.pack("<HHH", 0, 1, 1)
    entry = struct.pack("<BBBBHHII", Wpx, Hpx, 0, 0, 1, 32,
                        len(bih) + len(xor) + len(mask), 22)
    with open(path, "wb") as f:
        f.write(icondir)
        f.write(entry)
        f.write(bih)
        f.write(xor)
        f.write(mask)


def load_icon():
    return user32.LoadImageW(None, ICON_FILE, IMAGE_ICON, 0, 0, LR_LOADFROMFILE)


# --------------------------------------------------------- clipboard images --

def get_clipboard_dib():
    """Raw CF_DIB bytes from the clipboard (None if no image is offered)."""
    if not user32.IsClipboardFormatAvailable(CF_DIB):
        return None
    if not user32.OpenClipboard(None):
        return None
    data = None
    try:
        h = user32.GetClipboardData(CF_DIB)
        if h:
            size = kernel32.GlobalSize(h)
            p = kernel32.GlobalLock(h)
            if p and size:
                try:
                    data = ctypes.string_at(p, size)
                finally:
                    kernel32.GlobalUnlock(h)
    finally:
        user32.CloseClipboard()
    return data


def parse_dib_header(dib):
    """(width, height, bpp) for a 24/32bpp BI_RGB or 32bpp BI_BITFIELDS DIB."""
    if len(dib) < 40:
        return None
    hdr = BITMAPINFOHEADER.from_buffer_copy(dib[:40])
    if hdr.biSize < 40 or hdr.biBitCount not in (32, 24):
        return None
    if hdr.biCompression == 3 and hdr.biBitCount != 32:
        return None  # only 32bpp BI_BITFIELDS is handled
    if hdr.biCompression not in (0, 3):
        return None
    return (hdr.biWidth, abs(hdr.biHeight), hdr.biBitCount)


def _png_chunk(tag, data):
    c = struct.pack(">I", len(data)) + tag + data
    c += struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    return c


def write_png(w, h, color_type, rows, path):
    """Minimal stdlib PNG writer (rows: bytes per scanline, RGB/RGBA)."""
    ihdr = struct.pack(">IIBBBBB", w, h, 8, color_type, 0, 0, 0)
    raw = b"".join(b"\x00" + r for r in rows)
    with open(path, "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n")
        f.write(_png_chunk(b"IHDR", ihdr))
        f.write(_png_chunk(b"IDAT", zlib.compress(raw, 6)))
        f.write(_png_chunk(b"IEND", b""))


def _mask_shift(mask):
    return (mask & -mask).bit_length() - 1


def dib_to_png(dib, path, max_width=640):
    """Render a 24/32bpp DIB (BI_RGB or 32bpp BI_BITFIELDS) to a PNG thumbnail.

    Work is capped by the LONGER side, so pathological inputs (e.g. very tall
    full-page screenshots) can never lock the UI in a huge pixel loop."""
    hdr = BITMAPINFOHEADER.from_buffer_copy(dib[:40])
    w, h_raw, bpp = hdr.biWidth, hdr.biHeight, hdr.biBitCount
    comp = hdr.biCompression
    if bpp not in (32, 24) or (comp == 3 and bpp != 32) or comp not in (0, 3):
        raise ValueError("unsupported DIB format")
    top_down = h_raw < 0
    h = abs(h_raw)
    offbits = hdr.biSize
    rmask = gmask = bmask = None
    if comp == 3:  # BI_BITFIELDS: three channel masks follow the header
        if len(dib) < offbits + 12:
            raise ValueError("truncated DIB")
        rmask, gmask, bmask = struct.unpack_from("<III", dib, offbits)
        offbits += 12
    stride = ((w * bpp + 31) // 32) * 4
    if len(dib) < offbits + stride * h:
        raise ValueError("truncated DIB")
    longer = max(w, h)
    scale = longer / max_width if longer > max_width else 1.0
    sw, sh = max(1, int(w / scale)), max(1, int(h / scale))
    bpp_bytes = bpp // 8
    rshift = _mask_shift(rmask) if rmask else 0
    gshift = _mask_shift(gmask) if gmask else 0
    bshift = _mask_shift(bmask) if bmask else 0
    rows = []
    for sy in range(sh):
        src_y = min(h - 1, int((sy + 0.5) * scale))
        if not top_down:
            src_y = h - 1 - src_y
        row_off = offbits + src_y * stride
        out = bytearray()
        for sx in range(sw):
            src_x = min(w - 1, int((sx + 0.5) * scale))
            o = row_off + src_x * bpp_bytes
            if rmask:
                v = int.from_bytes(dib[o:o + 4], "little")
                out += bytes(((v & rmask) >> rshift, (v & gmask) >> gshift,
                              (v & bmask) >> bshift, 255))
            elif bpp == 32:
                b0, g0, r0 = dib[o], dib[o + 1], dib[o + 2]
                out += bytes((r0, g0, b0, dib[o + 3]))
            else:
                b0, g0, r0 = dib[o], dib[o + 1], dib[o + 2]
                out += bytes((r0, g0, b0))
        rows.append(bytes(out))
    write_png(sw, sh, 6 if bpp == 32 else 2, rows, path)


def set_clipboard_image(dib):
    """Put an image back on the clipboard as CF_DIB (+ CF_BITMAP for apps
    that only read bitmaps, e.g. some chat clients)."""
    if not user32.OpenClipboard(None):
        return False
    try:
        user32.EmptyClipboard()
        ok = False
        h1 = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(dib))
        if h1:
            p1 = kernel32.GlobalLock(h1)
            if p1:
                kernel32.RtlMoveMemory(p1, ctypes.create_string_buffer(dib, len(dib)), len(dib))
                kernel32.GlobalUnlock(h1)
                if user32.SetClipboardData(CF_DIB, h1):
                    ok = True
                else:
                    kernel32.GlobalFree(h1)
        try:
            hdr = BITMAPINFOHEADER.from_buffer_copy(dib[:40])
            buf = ctypes.create_string_buffer(dib, len(dib))
            hdc = user32.GetDC(None)
            if hdc:
                hbmp = gdi32.CreateDIBitmap(hdc, ctypes.cast(buf, ctypes.POINTER(BITMAPINFOHEADER)),
                                            0x00000004,  # CBM_INIT
                                            ctypes.cast(ctypes.byref(buf, hdr.biSize), ctypes.c_void_p),
                                            ctypes.cast(buf, ctypes.POINTER(BITMAPINFOHEADER)), 0)
                if hbmp:
                    if user32.SetClipboardData(CF_BITMAP, hbmp):
                        ok = True
                    else:
                        gdi32.DeleteObject(hbmp)
                user32.ReleaseDC(None, hdc)
        except Exception:
            pass
        return ok
    finally:
        user32.CloseClipboard()


def set_clipboard_image_retry(dib):
    for _ in range(PASTE_RETRY):
        if set_clipboard_image(dib):
            return True
        time.sleep(0.05)
    return False


# ------------------------------------------------------------------ tray thread --

class TrayThread(threading.Thread):
    """Owns a message-only window: tray icon, clipboard listener, keyboard hook."""

    def __init__(self, events):
        super().__init__(daemon=True, name="ClipSageTray")
        self.events = events
        self.tid = 0
        self.hwnd = None
        self.nid = None
        self.hotkey_ok = False
        self.cmds = queue.Queue()
        self._proc = WNDPROC(self._wndproc)

    def _wndproc(self, hwnd, msg, wparam, lparam):
        try:
            if msg == WM_TRAY:
                if lparam in (WM_LBUTTONUP, WM_LBUTTONDBLCLK):
                    self.events.put(("tray_click",))
                elif lparam in (WM_RBUTTONUP, WM_CONTEXTMENU):
                    self._show_native_menu()
            elif msg == WM_CLIPBOARDUPDATE:
                self.events.put(("clip_update",))
            elif msg == WM_HOTKEY:
                self.events.put(("hotkey",))
        except Exception:
            pass
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _show_native_menu(self):
        """Native Windows popup menu. Tk popup menus cannot grab the mouse
        when triggered from the tray of an app whose root window is hidden."""
        try:
            hmenu = user32.CreatePopupMenu()
            user32.AppendMenuW(hmenu, MF_STRING, MENU_OPEN, f"Open history  ({hotkey_label()})")
            user32.AppendMenuW(hmenu, MF_STRING, MENU_HOTKEY, "Change hotkey…")
            user32.AppendMenuW(hmenu, MF_STRING, MENU_CLEAR, "Clear all history…")
            user32.AppendMenuW(hmenu, MF_SEPARATOR, 0, None)
            user32.AppendMenuW(hmenu, MF_STRING, MENU_EXIT, f"Exit {APP_NAME}")
            user32.SetForegroundWindow(self.hwnd)
            pt = W.POINT()
            user32.GetCursorPos(ctypes.byref(pt))
            log("tray menu shown")
            cmd = user32.TrackPopupMenu(hmenu, TPM_RETURNCMD | TPM_RIGHTBUTTON,
                                        pt.x, pt.y, 0, self.hwnd, None)
            user32.PostMessageW(self.hwnd, 0x0000, 0, 0)  # WM_NULL, required afterwards
            user32.DestroyMenu(hmenu)
            log(f"tray menu result: {cmd}")
            if cmd:
                self.events.put(("menu_cmd", int(cmd)))
        except Exception:
            log("tray menu failed")

    def run(self):
        self.tid = kernel32.GetCurrentThreadId()
        hinst = kernel32.GetModuleHandleW(None)
        wc = WNDCLASSW()
        wc.lpfnWndProc = self._proc
        wc.hInstance = hinst
        wc.lpszClassName = APP_NAME + "Tray"
        if not user32.RegisterClassW(ctypes.byref(wc)):
            log("tray: RegisterClassW failed")
            return
        self.hwnd = user32.CreateWindowExW(0, APP_NAME + "Tray", APP_NAME, 0,
                                           0, 0, 0, 0, HWND_MESSAGE, None, hinst, None)
        if not self.hwnd:
            log("tray: CreateWindowExW failed")
            return
        if user32.AddClipboardFormatListener(self.hwnd):
            log("clipboard listener registered")
        else:
            log("clipboard listener FAILED")
        # Register the hotkey with the OS: Windows itself swallows the combo
        # and manages the modifier state, so nothing can leak or get stuck.
        self.hotkey_ok = self._register(hotkey_mods, hotkey_key)
        log("hotkey registered" if self.hotkey_ok else "hotkey registration FAILED -> polling fallback")
        nid = NOTIFYICONDATA()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATA)
        nid.hWnd = self.hwnd
        nid.uID = 1
        nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        nid.uCallbackMessage = WM_TRAY
        nid.hIcon = load_icon()
        nid.szTip = f"{APP_NAME} — {hotkey_label()}"
        if not shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid)):
            log("tray: icon add failed")
        self.nid = nid
        self.events.put(("tray_ready",))
        log("tray ready")
        msg = W.MSG()
        while True:
            r = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
            if r <= 0:
                break
            if not msg.hWnd:
                if msg.message == WM_TRAYQUIT:
                    break
                if msg.message == WM_TRAYCMD:
                    self._drain_cmds()
                continue
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
        if self.hotkey_ok:
            user32.UnregisterHotKey(self.hwnd, HOTKEY_ID)
        if self.nid is not None:
            shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(self.nid))
        if self.hwnd:
            user32.DestroyWindow(self.hwnd)
        log("tray thread exit")

    # -- commands from the main thread (must register/unregister on THIS
    #    thread so WM_HOTKEY is posted to this thread's queue) --
    def request_register(self, mods, key):
        self.cmds.put(("register", mods, key))
        if self.tid:
            user32.PostThreadMessageW(self.tid, WM_TRAYCMD, 0, 0)

    def _register(self, mods, key):
        mods_int = MOD_NOREPEAT
        for m in mods:
            mods_int |= MOD_MAP[m]
        return bool(user32.RegisterHotKey(self.hwnd, HOTKEY_ID, mods_int, hotkey_vk(key)))

    def _drain_cmds(self):
        while True:
            try:
                cmd = self.cmds.get_nowait()
            except queue.Empty:
                return
            if cmd[0] == "register":
                _, mods, key = cmd
                ok = False
                try:
                    if self.hotkey_ok:
                        user32.UnregisterHotKey(self.hwnd, HOTKEY_ID)
                        self.hotkey_ok = False
                    ok = self._register(mods, key)
                    self.hotkey_ok = ok
                except Exception:
                    ok = False
                log(f"tray register {hotkey_label_of(mods, key)}: {'OK' if ok else 'FAILED'}")
                self.events.put(("hotkey_result", ok, mods, key))


# -------------------------------------------------------------------- picker --

class Picker:
    WIDTH, MAX_HEIGHT = 500, 420
    FONT = ("Segoe UI", 10)

    def __init__(self, app):
        self.app = app
        self.items = []
        self.target_hwnd = None
        self.win = tk.Toplevel(app.root)
        self.win.withdraw()
        self.win.title(APP_NAME + " — clipboard history")
        self.win.configure(bg="#f6f8fa")
        self.win.attributes("-topmost", True)
        self.win.protocol("WM_DELETE_WINDOW", self.close)

        top = tk.Frame(self.win, bg="#f6f8fa")
        top.pack(fill="x", padx=10, pady=(10, 4))
        tk.Label(top, text="Search:", bg="#f6f8fa", font=self.FONT).pack(side="left")
        self.entry = tk.Entry(top, font=self.FONT)
        self.entry.pack(side="left", fill="x", expand=True, padx=(6, 0))

        mid = tk.Frame(self.win, bg="#f6f8fa")
        mid.pack(fill="both", expand=True, padx=10)
        self.list = tk.Listbox(mid, font=self.FONT, selectmode="browse",
                               activestyle="dotbox", relief="flat", borderwidth=0,
                               highlightthickness=1, highlightbackground="#d0d7de",
                               highlightcolor="#0969da")
        sb = tk.Scrollbar(mid, orient="vertical", command=self.list.yview)
        self.list.configure(yscrollcommand=sb.set)
        self.list.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")

        self.preview = tk.Label(self.win, bg="#ffffff", height=9, relief="solid",
                                borderwidth=1, anchor="center", text="click an image entry to preview")
        self.preview.pack(fill="x", padx=10, pady=(4, 0))
        self._preview_img = None
        self.list.bind("<<ListboxSelect>>", self._update_preview)

        self._tip = None
        self._tip_index = -1
        self.list.bind("<Motion>", self._on_motion)
        self.list.bind("<Leave>", self._hide_tip)
        # <<ListboxSelect>> proved unreliable in some environments; also hook
        # the deterministic mouse-click path.
        self.list.bind("<ButtonRelease-1>", self._update_preview)
        self.preview_win = None

        self.status = tk.Label(self.win, text="", bg="#f6f8fa", fg="#57606a",
                               font=("Segoe UI", 9), anchor="w")
        self.status.pack(fill="x", padx=10, pady=(4, 8))

        self.entry.bind("<KeyRelease>", self._on_entry_key)
        self.entry.bind("<Return>", lambda e: self.paste_selected())
        self.entry.bind("<Escape>", lambda e: self.close())
        self.list.bind("<Double-Button-1>", lambda e: self.paste_selected())
        self.list.bind("<Return>", lambda e: self.paste_selected())
        self.list.bind("<Escape>", lambda e: self.close())
        self.list.bind("<Delete>", lambda e: self.delete_selected())
        self.list.bind("<Control-c>", lambda e: self.copy_selected())
        self.list.bind("<Button-3>", self._context_menu)
        self.win.bind("<Escape>", lambda e: self.close())

        self.menu = tk.Menu(self.win, tearoff=0)
        self.menu.add_command(label="Paste into previous app", command=self.paste_selected)
        self.menu.add_command(label="Copy (no auto-paste)", command=self.copy_selected)
        self.menu.add_separator()
        self.menu.add_command(label="Delete entry", command=self.delete_selected)
        self.menu.add_command(label="Clear all history…", command=self.app.clear_all)

    # -- visibility --
    def is_open(self):
        return self.win.state() == "normal"

    def open(self):
        if self.is_open():
            return
        self.target_hwnd = user32.GetForegroundWindow()
        pid = W.DWORD()
        if self.target_hwnd and \
                user32.GetWindowThreadProcessId(self.target_hwnd, ctypes.byref(pid)) and \
                pid.value == os.getpid():
            self.target_hwnd = None
        self.entry.delete(0, "end")
        self.refilter()
        self._position()
        self.win.deiconify()
        self.win.lift()
        # Windows' foreground lock normally denies focus steals from a
        # deferred handler, so use the AttachThreadInput trick, then hand the
        # focus to the filter entry.
        hwnd = user32.GetParent(self.win.winfo_id())
        force_foreground(hwnd)
        self.entry.focus_force()
        log("picker open")

    def close(self):
        if not self.is_open():
            return
        self._hide_tip()
        self.win.withdraw()
        self.entry.delete(0, "end")
        log("picker close")

    def toggle(self):
        if self.is_open():
            self.close()
        else:
            self.open()

    def _position(self):
        w = self.WIDTH
        h = min(self.MAX_HEIGHT, 150 + 24 * max(len(self.items), 1))
        wa = W.RECT()
        user32.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(wa), 0)
        pt = W.POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        x = max(wa.left, min(pt.x - w // 2, wa.right - w))
        y = max(wa.top, min(pt.y - 30, wa.bottom - h))
        self.win.geometry(f"{w}x{h}+{x}+{y}")

    # -- content --
    def refilter(self):
        self._hide_tip()
        query = self.entry.get().strip().lower()
        total = self.app.history
        if query:
            self.items = [e for e in total if query in entry_search_text(e)]
        else:
            self.items = list(total)
        self.list.delete(0, "end")
        for e in self.items:
            self.list.insert("end", entry_label(e))
        if self.items:
            self.list.selection_set(0)
        self._update_preview()
        self.status.config(text=f"{len(self.items)} of {len(total)} saved · type to filter · "
                                f"Enter paste · Ctrl+C copy · Del delete · Esc close")

    def _on_entry_key(self, e):
        if e.keysym == "Up":
            self._move(-1)
        elif e.keysym == "Down":
            self._move(1)
        else:
            self.refilter()

    def _move(self, delta):
        if not self.items:
            return
        idx = self.list.curselection()
        cur = idx[0] if idx else 0
        nxt = max(0, min(len(self.items) - 1, cur + delta))
        self.list.selection_clear(0, "end")
        self.list.selection_set(nxt)
        self.list.see(nxt)
        self._update_preview()

    def _test_select_image(self):
        for i, e in enumerate(self.items):
            if e.get("img"):
                self.list.selection_clear(0, "end")
                self.list.selection_set(i)
                self._update_preview()
                log(f"test: selected image entry at index {i}")
                return
        log("test: no image entry found")

    def _update_preview(self, _e=None):
        sel = self.list.curselection()
        entry = self.items[sel[0]] if sel and self.items else None
        self._preview_img = None
        if entry and entry.get("img"):
            try:
                img = tk.PhotoImage(file=os.path.join(IMAGES_DIR, entry["img"]))
                # fit the whole image inside the preview pane
                fw = max(1, (img.width() + 459) // 460)
                fh = max(1, (img.height() + 149) // 150)
                img = img.subsample(max(fw, fh))
                self._preview_img = img
                self.preview.config(image=img, text="")
                log(f"preview loaded {img.width()}x{img.height()}")
                return
            except Exception as e:
                log(f"preview load failed: {e}")
        self.preview.config(image="", text="click an image entry to preview")

    # -- hover tooltip (Win+V style "Copied at ..." timestamp) --
    def _on_motion(self, e):
        i = self.list.nearest(e.y)
        box = self.list.bbox(i) if 0 <= i < len(self.items) else None
        if not box or not (box[1] <= e.y <= box[3]):
            self._hide_tip()
            return
        if i == self._tip_index:
            return
        self._hide_tip()
        ts = self.items[i].get("ts", 0)
        if not ts:
            return
        tip = tk.Toplevel(self.win)
        tip.overrideredirect(True)
        tip.attributes("-topmost", True)
        tk.Label(tip, text=ts_full(ts), bg="#1f2937", fg="#ffffff",
                 font=("Segoe UI", 9), padx=10, pady=5).pack()
        tip.update_idletasks()
        x = min(e.x_root + 16, self.win.winfo_screenwidth() - tip.winfo_width() - 8)
        tip.geometry(f"+{x}+{e.y_root + 12}")
        self._tip = tip
        self._tip_index = i

    def _hide_tip(self, _e=None):
        if self._tip is not None:
            self._tip.destroy()
            self._tip = None
        self._tip_index = -1

    # -- actions --
    def paste_selected(self):
        idx = self.list.curselection()
        if not idx or not self.items:
            return
        entry = self.items[idx[0]]
        target = self.target_hwnd
        self.close()
        if entry.get("dib"):
            self.app.paste_image(os.path.join(IMAGES_DIR, entry["dib"]), target)
        else:
            self.app.paste_text(entry["t"], target)

    def copy_selected(self):
        idx = self.list.curselection()
        if not idx or not self.items:
            return
        entry = self.items[idx[0]]
        if entry.get("dib"):
            self.app.copy_image_only(os.path.join(IMAGES_DIR, entry["dib"]))
        else:
            self.app.copy_only(entry["t"])

    def delete_selected(self):
        idx = self.list.curselection()
        if not idx or not self.items:
            return
        self.app.delete_entry(self.items[idx[0]])
        self.refilter()

    def _context_menu(self, e):
        try:
            i = self.list.nearest(e.y)
            self.list.selection_clear(0, "end")
            self.list.selection_set(i)
            self._update_preview()
            self.menu.delete(0, "end")
            self.menu.add_command(label="Paste into previous app", command=self.paste_selected)
            self.menu.add_command(label="Copy (no auto-paste)", command=self.copy_selected)
            if self.items and self.items[i].get("img"):
                self.menu.add_command(label="Preview image…", command=self.open_preview)
            self.menu.add_separator()
            self.menu.add_command(label="Delete entry", command=self.delete_selected)
            self.menu.add_command(label="Clear all history…", command=self.app.clear_all)
            self.menu.tk_popup(e.x_root, e.y_root)
        finally:
            self.menu.grab_release()

    def open_preview(self):
        idx = self.list.curselection()
        if not idx or not self.items:
            return
        entry = self.items[idx[0]]
        if not entry.get("img"):
            return
        if self.preview_win is not None and self.preview_win.win.winfo_exists():
            self.preview_win.win.lift()
            return
        self.preview_win = PreviewWin(self.app, entry)
        log("preview window opened")


# ------------------------------------------------------------ preview window --

class PreviewWin:
    """A dedicated, full-size image preview window (right-click -> Preview)."""

    def __init__(self, app, entry):
        self.app = app
        self.entry = entry
        self.img = None
        self.win = tk.Toplevel(app.root)
        self.win.title(f"{APP_NAME} — image preview")
        self.win.configure(bg="#f6f8fa")
        self.win.protocol("WM_DELETE_WINDOW", self.close)
        try:
            self.img = tk.PhotoImage(file=os.path.join(IMAGES_DIR, entry["img"]))
        except Exception as e:
            log(f"preview window: image load failed: {e}")
        wa = W.RECT()
        user32.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(wa), 0)
        if self.img is not None:
            maxw = max(200, int((wa.right - wa.left) * 0.8))
            maxh = max(150, int((wa.bottom - wa.top) * 0.7))
            f = max(1, max((self.img.width() + maxw - 1) // maxw,
                           (self.img.height() + maxh - 1) // maxh))
            self.img = self.img.subsample(f)
            body = tk.Label(self.win, image=self.img, bg="#ffffff")
        else:
            body = tk.Label(self.win, text="preview unavailable", bg="#ffffff",
                            font=("Segoe UI", 11), padx=40, pady=30)
        body.pack(padx=12, pady=(12, 4))
        tk.Label(self.win, text=f"{entry['w']}×{entry['h']}  ·  "
                                f"{ts_full(entry.get('ts', 0))}",
                 bg="#f6f8fa", fg="#57606a", font=("Segoe UI", 9)).pack(pady=(0, 4))
        btns = tk.Frame(self.win, bg="#f6f8fa")
        btns.pack(pady=(0, 10))
        tk.Button(btns, text="Paste", width=10, command=self.paste).pack(side="left", padx=4)
        tk.Button(btns, text="Copy", width=10, command=self.copy).pack(side="left", padx=4)
        tk.Button(btns, text="Close (Esc)", width=12, command=self.close).pack(side="left", padx=4)
        self.win.bind("<Escape>", lambda e: self.close())
        self.win.attributes("-topmost", True)
        self.win.lift()
        hwnd = user32.GetParent(self.win.winfo_id())
        force_foreground(hwnd)
        self.win.focus_set()

    def paste(self):
        target = self.app.picker.target_hwnd
        self.close()
        self.app.paste_image(os.path.join(IMAGES_DIR, self.entry["dib"]), target)

    def copy(self):
        self.app.copy_image_only(os.path.join(IMAGES_DIR, self.entry["dib"]))

    def close(self):
        self.win.destroy()


# ------------------------------------------------------------ hotkey dialog --

class HotkeyDialog:
    """Tiny dialog that captures the next key combo the user presses."""

    def __init__(self, app):
        self.app = app
        self.pending = None   # (mods_list, key) once a valid combo is captured
        self.win = tk.Toplevel(app.root)
        self.win.title("Change hotkey")
        self.win.geometry("390x180")
        self.win.resizable(False, False)
        self.win.configure(bg="#f6f8fa")
        self.win.attributes("-topmost", True)
        self.win.protocol("WM_DELETE_WINDOW", self.close)

        tk.Label(self.win, text="Press the new key combination…", bg="#f6f8fa",
                 font=("Segoe UI", 11)).pack(pady=(18, 8))
        self.display = tk.Label(self.win, text=f"current: {hotkey_label()}",
                                bg="#ffffff", fg="#0969da", font=("Segoe UI", 15, "bold"),
                                relief="solid", borderwidth=1, padx=24, pady=10)
        self.display.pack(padx=20)
        tk.Label(self.win, text="Must include Ctrl, Alt or Win (Shift alone is not enough).",
                 bg="#f6f8fa", fg="#57606a", font=("Segoe UI", 9)).pack(pady=(6, 0))
        btns = tk.Frame(self.win, bg="#f6f8fa")
        btns.pack(pady=(10, 6))
        tk.Button(btns, text="OK (Enter)", command=self.apply, width=12).pack(side="left", padx=6)
        tk.Button(btns, text="Cancel (Esc)", command=self.close, width=12).pack(side="left", padx=6)

        self.win.bind("<KeyPress>", self._on_key)
        self.win.bind("<Return>", lambda e: self.apply())
        self.win.bind("<Escape>", lambda e: self.close())

        self.win.lift()
        hwnd = user32.GetParent(self.win.winfo_id())
        force_foreground(hwnd)
        self.win.focus_force()

    def _on_key(self, e):
        sym = e.keysym
        if sym in MODIFIER_KEYSYMS:
            return
        down = lambda vks: any(user32.GetAsyncKeyState(v) & 0x8000 for v in vks)
        state = e.state
        # Tk's event state comes from the key message itself and stays correct
        # even for Alt+key, whose KeyPress Tk may emit on the key-up (so live
        # state queries lie). GetAsyncKeyState is only a fallback and covers
        # the Win key, which Tk doesn't report in `state`.
        ctrl = bool(state & 0x0004) or down(VK_MAP["ctrl"])
        alt = bool(state & (0x0008 | 0x20000)) or down(VK_MAP["alt"])
        shift = bool(state & 0x0001) or down(VK_MAP["shift"])
        win = down(VK_MAP["win"])
        if not (ctrl or alt or win):
            log(f"dialog key ignored: no real modifier (keysym={sym!r})")
            return  # plain keys would swallow normal typing, so require a modifier
        k = KEYSYM_TO_KEY.get(sym)
        if k is None:
            if len(sym) == 1 and sym.isalnum():
                k = sym.lower()
            elif sym.upper().startswith("F") and sym[1:].isdigit() and 1 <= int(sym[1:]) <= 12:
                k = sym.upper()
            else:
                log(f"dialog key ignored: unmappable keysym={sym!r} ctrl={ctrl} alt={alt}")
                return
        mods = []
        if win:
            mods.append("win")
        if ctrl:
            mods.append("ctrl")
        if alt:
            mods.append("alt")
        if shift:
            mods.append("shift")
        self.pending = (mods, k)
        self.display.config(text=hotkey_label_of(mods, k))
        log(f"dialog captured: {hotkey_label_of(mods, k)}")

    def apply(self):
        if self.pending is None:
            log("dialog apply ignored (no combo captured)")
            return
        log(f"dialog apply: {hotkey_label_of(*self.pending)}")
        self.app.request_hotkey_change(*self.pending)

    def close(self):
        self.win.destroy()
        self.app.hotkey_dialog = None


# ---------------------------------------------------------------------- app --

class App:
    def __init__(self):
        self.root = tk.Tk()
        self.root.withdraw()
        self.root.title(APP_NAME)
        self.root.report_callback_exception = self._tk_error
        self.events = queue.Queue()
        self.history = load_history()
        self.last_seen = None
        self.suppress = None
        self.last_seen_image = None
        self.suppress_image = None
        self.tray = TrayThread(self.events)
        self.picker = Picker(self)
        self.hotkey_dialog = None
        self._fb_active = False
        self._fb_prev = False
        self._fb_last = 0.0
        self._dead = False

    def _tk_error(self, etype, value, tb):
        log("TK CALLBACK ERROR: " + "".join(traceback.format_exception(etype, value, tb)))

    def start(self):
        self.tray.start()
        self.root.after(50, self._drain)
        self.root.after(60, self._fb_loop)

    # -- event plumbing (main thread only) --
    def _drain(self):
        # finally: the loop must ALWAYS re-arm itself — a stray exception in
        # one handler used to kill the whole event pipeline (app looked
        # frozen: hotkey/captures dead while the process stayed alive).
        try:
            try:
                while True:
                    self._handle(self.events.get_nowait())
            except queue.Empty:
                pass
        finally:
            self.root.after(50, self._drain)

    def _handle(self, ev):
        try:
            self._handle_inner(ev)
        except Exception:
            log("event handler failed: " + traceback.format_exc())

    def _handle_inner(self, ev):
        name = ev[0]
        if name == "tray_ready":
            self._fb_active = not self.tray.hotkey_ok
        elif name == "hotkey":
            self.picker.toggle()
        elif name == "tray_click":
            self.picker.open()
        elif name == "menu_cmd":
            self._on_menu_cmd(ev[1])
        elif name == "clip_update":
            self._poll_clipboard()
        elif name == "hotkey_result":
            self._on_hotkey_result(ev[1], ev[2], ev[3])
        elif name == "image_captured":
            self._add_image_entry(ev[1])

    def _on_menu_cmd(self, cid):
        if cid == MENU_OPEN:
            self.picker.open()
        elif cid == MENU_HOTKEY:
            self.open_hotkey_dialog()
        elif cid == MENU_CLEAR:
            self.clear_all()
        elif cid == MENU_EXIT:
            self.shutdown()

    # -- hotkey fallback (only if RegisterHotKey failed) --
    def _fb_loop(self):
        if self._fb_active:
            down = self._fb_hotkey_down()
            if down and not self._fb_prev and time.time() - self._fb_last > FIRE_COOLDOWN:
                self._fb_last = time.time()
                self._handle(("hotkey",))
            self._fb_prev = down
        self.root.after(60, self._fb_loop)

    def _fb_hotkey_down(self):
        if not all(any(user32.GetAsyncKeyState(vk) & 0x8000 for vk in VK_MAP[m])
                   for m in hotkey_mods):
            return False
        return bool(user32.GetAsyncKeyState(hotkey_vk()) & 0x8000)

    # -- clipboard capture --
    def _poll_clipboard(self):
        if self._poll_image():
            return  # an image is on the clipboard; don't also record its text path
        self._poll_text()

    def _poll_image(self):
        dib = get_clipboard_dib()
        if not dib or len(dib) > MAX_IMAGE_BYTES:
            return False
        digest = hashlib.sha256(dib).hexdigest()
        if digest == self.last_seen_image:
            return True
        if digest == self.suppress_image:
            self.suppress_image = None
            self.last_seen_image = digest
            return True
        info = parse_dib_header(dib)
        if info is None:
            log("image capture skipped: unsupported DIB format")
            return True
        self.last_seen_image = digest
        # Encode the thumbnail + write files on a worker thread: pixel loops
        # and zlib must never block the UI thread (that was the freeze).
        threading.Thread(target=self._save_image, args=(digest, dib, info),
                         daemon=True, name="ClipSageImageSave").start()
        return True

    def _save_image(self, digest, dib, info):
        w, h = info[:2]
        png_name = digest[:16] + ".png"
        dib_name = digest[:16] + ".dib"
        try:
            os.makedirs(IMAGES_DIR, exist_ok=True)
            # Write atomically (tmp + replace) so a crash mid-write can never
            # leave a half-written file that makes the entry unloadable.
            # The DIB is the source of truth and is written FIRST; the PNG is
            # derivable from it (load_history self-heals missing thumbnails).
            dib_path = os.path.join(IMAGES_DIR, dib_name)
            with open(dib_path + ".tmp", "wb") as f:
                f.write(dib)
            os.replace(dib_path + ".tmp", dib_path)
            png_path = os.path.join(IMAGES_DIR, png_name)
            dib_to_png(dib, png_path + ".tmp")
            os.replace(png_path + ".tmp", png_path)
        except Exception as e:
            log(f"image save failed: {e}")
            return
        entry = {"img": png_name, "dib": dib_name, "w": w, "h": h,
                 "sha": digest[:16], "ts": time.time()}
        self.events.put(("image_captured", entry))

    def _add_image_entry(self, entry):
        self.history[:] = [entry] + [e for e in self.history if e.get("sha") != entry["sha"]]
        removed = self.history[MAX_ENTRIES:]
        del self.history[MAX_ENTRIES:]
        self._cleanup_entries(removed)
        save_history(self.history)
        if self.picker.is_open():
            self.picker.refilter()
        log(f"image captured {entry['w']}x{entry['h']}")

    def _poll_text(self):
        text = get_clipboard_text()
        if not text or len(text) > MAX_TEXT:
            return
        if text == self.last_seen:
            return
        if text == self.suppress:
            self.suppress = None
            self.last_seen = text
            return
        self.last_seen = text
        self.history[:] = [{"t": text, "ts": time.time()}] + \
            [e for e in self.history if e.get("t") != text]
        removed = self.history[MAX_ENTRIES:]
        del self.history[MAX_ENTRIES:]
        self._cleanup_entries(removed)
        save_history(self.history)
        if self.picker.is_open():
            self.picker.refilter()

    @staticmethod
    def _cleanup_entries(entries):
        for e in entries:
            if e.get("dib"):
                for name in (e.get("img"), e.get("dib")):
                    if name:
                        try:
                            os.remove(os.path.join(IMAGES_DIR, name))
                        except OSError:
                            pass

    # -- actions --
    def mark_suppress(self, text):
        self.suppress = text

    def paste_text(self, text, target_hwnd):
        self.mark_suppress(text)
        if not set_clipboard_retry(text):
            self.toast("Clipboard busy — try again")
            return
        self._paste_into_target(target_hwnd)

    def paste_image(self, dib_path, target_hwnd):
        try:
            with open(dib_path, "rb") as f:
                dib = f.read()
        except OSError:
            self.toast("Image file missing")
            return
        self.suppress_image = hashlib.sha256(dib).hexdigest()
        if not set_clipboard_image_retry(dib):
            self.toast("Clipboard busy — try again")
            return
        self._paste_into_target(target_hwnd)

    def _paste_into_target(self, target_hwnd):
        if not target_hwnd or not user32.IsWindow(target_hwnd):
            self.toast("Copied — press Ctrl+V to paste")
            return
        time.sleep(0.12)
        if force_foreground(target_hwnd):
            time.sleep(0.08)
            user32.keybd_event(VK_CONTROL, 0, 0, 0)
            user32.keybd_event(ord("V"), 0, 0, 0)
            user32.keybd_event(ord("V"), 0, KEYEVENTF_KEYUP, 0)
            user32.keybd_event(VK_CONTROL, 0, KEYEVENTF_KEYUP, 0)
        else:
            self.toast("Copied — press Ctrl+V to paste")

    def copy_only(self, text):
        self.mark_suppress(text)
        if set_clipboard_retry(text):
            self.toast("Copied to clipboard")
        else:
            self.toast("Clipboard busy — try again")

    def copy_image_only(self, dib_path):
        try:
            with open(dib_path, "rb") as f:
                dib = f.read()
        except OSError:
            self.toast("Image file missing")
            return
        self.suppress_image = hashlib.sha256(dib).hexdigest()
        if set_clipboard_image_retry(dib):
            self.toast("Image copied to clipboard")
        else:
            self.toast("Clipboard busy — try again")

    def delete_entry(self, entry):
        self.history[:] = [e for e in self.history if e is not entry]
        self._cleanup_entries([entry])
        save_history(self.history)

    def clear_all(self):
        parent = self.picker.win if self.picker.is_open() else self.root
        if not messagebox.askyesno(APP_NAME, f"Delete all {len(self.history)} saved items?",
                                   parent=parent):
            return
        self._cleanup_entries(self.history)
        self.history.clear()
        self.suppress = None
        self.suppress_image = None
        self.last_seen = get_clipboard_text()
        self.last_seen_image = None
        save_history(self.history)
        if self.picker.is_open():
            self.picker.refilter()

    # -- hotkey customization --
    def open_hotkey_dialog(self):
        if self.hotkey_dialog is not None:
            return
        self.hotkey_dialog = HotkeyDialog(self)
        log("hotkey dialog open")

    def request_hotkey_change(self, mods, key):
        log(f"request register: {hotkey_label_of(mods, key)}")
        self.tray.request_register(mods, key)

    def _on_hotkey_result(self, ok, mods, key):
        global hotkey_mods, hotkey_key
        if ok:
            hotkey_mods, hotkey_key = list(mods), key
            save_config()
            self._update_tray_tip()
            log(f"hotkey changed to {hotkey_label()}")
            if self.hotkey_dialog is not None:
                self.hotkey_dialog.close()
            self.toast(f"Hotkey changed to {hotkey_label()}")
        else:
            parent = self.hotkey_dialog.win if self.hotkey_dialog is not None else self.root
            messagebox.showerror(APP_NAME,
                                 "That combination is already in use by another application.\n"
                                 "Try a different one.", parent=parent)

    def _update_tray_tip(self):
        nid = self.tray.nid
        if nid is None:
            return
        nid.szTip = f"{APP_NAME} — {hotkey_label()}"
        nid.uFlags = NIF_TIP
        shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid))

    def toast(self, text):
        t = tk.Toplevel(self.root)
        t.overrideredirect(True)
        t.attributes("-topmost", True)
        tk.Label(t, text=text, bg="#1f2937", fg="#ffffff", font=("Segoe UI", 10),
                 padx=16, pady=10).pack()
        wa = W.RECT()
        user32.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(wa), 0)
        t.update_idletasks()
        t.geometry(f"+{wa.right - t.winfo_width() - 24}+{wa.bottom - t.winfo_height() - 24}")
        t.after(2200, t.destroy)

    def shutdown(self):
        if self._dead:
            return
        self._dead = True
        log("shutdown")
        save_history(self.history)
        if self.tray.tid:
            user32.PostThreadMessageW(self.tray.tid, WM_TRAYQUIT, 0, 0)
            self.tray.join(timeout=2.0)
        try:
            self.root.destroy()
        except Exception:
            pass


# --------------------------------------------------------------------- main --

def main():
    def _crash_hook(etype, value, tb):
        log("UNCAUGHT EXCEPTION: " + "".join(traceback.format_exception(etype, value, tb)))
    sys.excepthook = _crash_hook
    user32.SetProcessDPIAware()
    kernel32.CreateMutexW(None, False, APP_NAME + "_singleton_v1")
    if kernel32.GetLastError() == ERROR_ALREADY_EXISTS:
        user32.MessageBoxW(None, APP_NAME + " is already running.\n\nLook for its icon "
                           "in the taskbar tray (bottom right, click ^ to expand).",
                           APP_NAME, 0x40)
        return
    os.makedirs(APPDATA, exist_ok=True)
    write_icon(ICON_FILE)

    cfg = load_config()
    if cfg:
        global hotkey_mods, hotkey_key
        hotkey_mods = cfg["hotkey_mods"]
        hotkey_key = cfg["hotkey_key"]

    if "--capture-once" in sys.argv:
        t = get_clipboard_text()
        print("clipboard length:", len(t) if t else 0)
        print("preview:", (t[:60].replace("\n", "\\n") + ("..." if t and len(t) > 60 else ""))
              if t else "<empty or non-text>")
        return

    if tk is None:
        user32.MessageBoxW(None, "Python's tkinter module is missing.\n\nInstall Python "
                           "from python.org — the official installer includes tkinter.",
                           APP_NAME, 0x10)
        return

    log(f"{APP_NAME} v{VERSION} started (pid {os.getpid()})")
    app = App()
    app.start()
    if "--test-dialog" in sys.argv:
        app.root.after(2000, app.open_hotkey_dialog)
    if "--test-picker" in sys.argv:
        app.root.after(2000, app.picker.open)
        app.root.after(2800, app.picker._test_select_image)
        app.root.after(3800, app.picker.open_preview)
    if "--test-menu" in sys.argv:
        def _fire_menu():
            hwnd = app.tray.hwnd
            if hwnd:
                user32.PostMessageW(hwnd, WM_TRAY, 0, WM_RBUTTONUP)
                log("test: posted WM_RBUTTONUP to tray window")
        app.root.after(3000, _fire_menu)
    if "--test-hotkey" in sys.argv:
        def _fire_hk():
            hwnd = app.tray.hwnd
            if hwnd:
                user32.PostMessageW(hwnd, WM_HOTKEY, HOTKEY_ID, 0)
                log("test: posted WM_HOTKEY to tray window")
        app.root.after(3000, _fire_hk)
    if "--quit-after" in sys.argv:
        try:
            ms = int(sys.argv[sys.argv.index("--quit-after") + 1]) * 1000
            app.root.after(ms, app.shutdown)
        except (ValueError, IndexError):
            pass
    try:
        app.root.mainloop()
    except KeyboardInterrupt:
        pass
    finally:
        app.shutdown()


if __name__ == "__main__":
    main()
