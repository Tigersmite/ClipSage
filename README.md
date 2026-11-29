# ClipSage

*Remember your clips.*

A tiny clipboard history manager for Windows — **one file, zero dependencies**.

<p align="center">
  <img src="demo.gif" width="860" alt="ClipSage demo: press Ctrl+backtick, the history popup opens, type to filter, Enter pastes the selected clip into the app you were using">
</p>

<p align="center"><i>Copy → <b>Ctrl + &#96;</b> → type to filter → <b>Enter</b> pastes into the app you were using.</i></p>

## Download

**[⬇ Get ClipSage.exe — latest release](../../releases/latest)** · no Python needed · no installer · ~11 MB
Double-click it; ClipSage lives in your tray from then on.

Prefer source? It is one file: `pythonw clipse.py` (Python 3.8+ with tkinter).

> The exe is built from this repository by GitHub Actions — see
> [.github/workflows/build-exe.yml](.github/workflows/build-exe.yml).
> Windows SmartScreen may warn about an unsigned app: click **More info → Run anyway**.
> Or skip the exe entirely and read every line of `clipse.py` yourself.

## Why it exists

You copy something, get distracted, copy something else — and the first one
is gone. Windows' built-in clipboard history (Win+V) quietly throws away
your data: ~25 items, wiped on reboot unless pinned, cloud-synced by
default, no search.

ClipSage instead keeps **300 items** (configurable), **survives reboots**,
stays **100% local** (one JSON file in `%APPDATA%`), and lets you **filter by
content or time** (`11/29`, `13:54`). Screenshots and images are remembered
too — thumbnails, hover timestamps, right-click preview — and paste back
losslessly into any app. Any hotkey you like, recorded in-app.

**Under the hood:** pure stdlib Python — even the tray icon and PNG
thumbnails are generated with zlib/struct (no Pillow); capture is
event-driven (zero polling, zero idle CPU); the hotkey is OS-registered so
nothing can get stuck.

Built for researchers, writers, and anyone whose day is copy → paste → repeat.

---

```text
   Ctrl+`        open the history popup (control + backtick)
   type          filter as you type
   Enter         paste the selected item into the previous app
```

## Features

- 🪶 **Zero dependencies** — pure Python standard library (tkinter + ctypes).
  No `pip install`, no build step, no binary assets. The tray icon is even
  generated at runtime.
- ⚡ **Global hotkey** (**Ctrl + `**, same combo Ditto uses) opens a searchable
  popup; `Enter` pastes the selected item straight back into the app you were
  using.
- 🔍 **Filter-as-you-type search**.
- 🖼️ **Images and screenshots** — captured alongside text, saved locally with a
  fit-to-pane thumbnail in the popup, pasted back as a real image (DIB +
  bitmap). Right-click any image entry → **Preview image…** opens a large
  preview window with Paste / Copy buttons. An image's temporary file path is
  no longer recorded as a text entry.
- ⏱️ **Timestamps & time search** — every entry shows its copy date; hover any
  entry for the Win+V-style "Copied at m/d/yyyy, h:mm:ss AM/PM". The filter
  also matches time: type `11/29`, `13:54` or `2026` to find items copied
  then.
- 💾 **Persistent, local history** (300 items, survives reboot) stored at
  `%APPDATA%\ClipSage\history.json` — nothing ever leaves your machine.
- 🔧 **Customizable hotkey** — tray menu → *Change hotkey…*, press any combo
  (must include Ctrl / Alt / Win), hit Enter. Saved to `config.json`, applies
  instantly and survives restarts. Conflicts are detected and rejected with a
  clear message.
- 🖱️ **Tray icon** with a right-click menu (open / change hotkey / clear / exit).
- ⌨️ **Full keyboard control** — arrows, Enter, Ctrl+C, Del, Esc.
- 🧠 **Sane details** — duplicate copies bubble to the top, auto-repeat is
  handled, and the hotkey is a system-registered combo (`RegisterHotKey`), so
  Windows itself eats the keystrokes cleanly: nothing leaks into your app, no
  Start-menu popup, and no stuck modifiers.

## Requirements

- Windows 10 / 11
- Python 3.8+ with tkinter (included in the official
  [python.org](https://www.python.org/downloads/) installer)

## Quick start

```bash
git clone https://github.com/Tigersmite/ClipSage.git
cd ClipSage
pythonw clipse.py          # runs in the background (tray icon)
```

**Desktop shortcut (optional):** run `python install_shortcut.py` once —
it creates a ClipSage icon on your desktop, ready to double-click.

Copy things as usual. When you need something you copied earlier, press
**Ctrl + `** (control + backtick), type a few characters to filter, arrow to
the item, press `Enter`.

**Autostart (optional):** put a shortcut to `pythonw.exe clipse.py` in
`shell:startup` (Win+R → `shell:startup` → Enter).

## Controls

| Key | Action |
|---|---|
| type | filter the list |
| `↑` / `↓` | move selection |
| `Enter` or double-click | paste into the previous app |
| `Ctrl+C` | copy to clipboard without auto-pasting |
| `Del` | delete the selected item |
| `Esc` | close the popup |

Tray icon: left-click opens the popup, right-click shows the menu.

## Configuration

Edit the constants at the top of `clipse.py`:

| Constant | Meaning | Default |
|---|---|---|
| `HOTKEY_MODS` / `HOTKEY_KEY` | default hotkey (first launch) | `("ctrl",)` + backtick |
| `MAX_ENTRIES` | how many items to remember | `300` |
| `MAX_TEXT` | longest captured payload (chars) | `50 000` |

The **Change hotkey…** dialog writes `%APPDATA%\ClipSage\config.json`, which
takes priority over the constants above — you can also hand-edit it.

> If the hotkey fails to register (another app already owns the combo),
> ClipSage logs it and falls back to low-rate polling. Pick a free combo,
> e.g. `HOTKEY_MODS = ("ctrl", "shift")` + `` "`" `` or `("ctrl", "alt", "shift")` + `"v"`.

## ClipSage vs Windows clipboard history (Win+V)

If the built-in tool already covers your needs, use it — genuinely.
ClipSage exists for the things Win+V deliberately doesn't do:

| | ClipSage | Win+V (Windows clipboard history) |
|---|---|---|
| History size | **300 items** (configurable) | 25 slots (fixed) |
| Survives reboot | **every item** | only pinned items |
| Search / filter | **type-to-filter** | none |
| Privacy | **100% local** — one JSON file in `%APPDATA%` | cloud-synced to Microsoft by default |
| Hotkey | **any combo you like**, changed in-app | fixed `Win+V` |
| Source | **one readable Python file** you can modify | closed |
| Images | ✓ **persistent, local, previewable** | ✓ but ≤4 MB each, cloud, cleared on reboot unless pinned |
| Files (Ctrl+C on files) | ✗ (records the path text) | ✓ |
| Setup | Python + double-click | nothing |

## How it works

- **Hotkey** — registered with `RegisterHotKey` on the message-only tray
  window (`WM_HOTKEY`). The OS owns swallowing the keystrokes and the modifier
  state (no admin rights needed, nothing can leak or get stuck).
- **Clipboard** — `AddClipboardFormatListener` → `WM_CLIPBOARDUPDATE`, so
  capture is fully event-driven: zero polling, zero CPU when idle.
- **Paste** — restores the previous foreground window and sends `Ctrl+V`;
  falls back to a plain "copy to clipboard" toast when the target window is
  gone or elevated (UIPI blocks synthetic input into admin apps).
- **Storage** — plain JSON at `%APPDATA%\ClipSage\history.json`, rewritten
  atomically.

## Why not just use Win+V?

Windows' built-in clipboard history is capped (~25 items), cloud-synced by
default, cleared on reboot, and not searchable across sessions. ClipSage is
local, larger, persistent, and — being one readable file — you can tweak it
however you like.

## Similar tools

- [Ditto](https://github.com/sabrogden/Ditto) — the classic Windows clipboard
  manager (open source, C++).
- [CopyQ](https://github.com/hluk/CopyQ) — powerful, cross-platform (Qt).
- [Maccy](https://github.com/p0deje/Maccy) — the macOS equivalent.

ClipSage is the "I can read and modify the whole thing in an afternoon" option.

## Limitations

- Files copied in Explorer (Ctrl+C on files) are recorded as their path text,
  not as file objects.
- Very large clipboard images (>10 MB) are skipped.
- Pasting into elevated (Run-as-admin) apps falls back to copy-to-clipboard.
- Windows only.

## Roadmap

- [x] Image support (CF_DIB / CF_BITMAP + PNG thumbnails)
- [ ] Pinned / favorite entries
- [ ] Settings UI for history size and other options
- [ ] PyInstaller single-exe build (no Python required)

## License

MIT — see [LICENSE](LICENSE).
