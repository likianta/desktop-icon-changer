# Desktop Icon Changer

A small Windows desktop app for customizing shortcut icons. It lists the
shortcuts on your desktop (personal and public), previews the icon each
shortcut currently points to, and lets you replace that icon with an `.ico`
file of your choice. Every change is backed up first, so it can be restored
from the same window.

![](./.images/screenshot.png)

Built with [Flet](https://flet.dev) and
[marioflet](https://github.com/likianta/marioflet), which bundles
[flet-shadcn-ui](https://pypi.org/project/flet-shadcn-ui/) components behind a
single `marioflet` import, along with marioflet's shadcn theme, design tokens
and squircle (continuous-corner) styling.

## Features

- Lists shortcuts from `%USERPROFILE%\Desktop` and
  `C:\Users\Public\Desktop`, sorted alphabetically and badged with their
  scope (`user` / `public`).
- Shows each shortcut's target, current `IconLocation`, and status badges
  (`user`, `public`, `custom`, `edited`, `dead link`, etc.).
- Live previews of the current icon and the new icon, with a file picker
  (click the **New icon** card) or the bundled template icon.
- Applies an `.ico` file by rewriting the shortcut's `IconLocation` through
  the Windows Shell (`WScript.Shell`), leaving the target, arguments and
  working directory untouched.
- Automatic timestamped backups of every modified `.lnk`, with one-click
  restore of the latest backup per shortcut.
- Handles protected shortcuts: writes to the public desktop (or shortcuts
  with administrator-only ACLs) are performed through a single elevated
  PowerShell process, with a UAC prompt.
- **Repair elevation** action to reset inherited ACLs on shortcuts that
  require administrator rights.
- Refresh Windows' icon cache (`ie4uinit.exe -show`) without restarting
  Explorer.
- Shortcut gallery dialog with all desktop icons in a macOS-launcher-style
  grid.
- Instant search by name, target or icon path.
- Light and dark theme toggle; custom Lucide icon set and shadcn-style
  controls.
- Opens the app's data folder directly from the toolbar.

## Requirements

- Windows 10 or Windows 11
- Python 3.12+
- [uv](https://docs.astral.sh/uv/)
- [marioflet](https://github.com/likianta/marioflet) `>=0.1.0b4` and its
  prebuilt debug Flet client (see [Setup](#setup))
- Visual Studio Build Tools with the Desktop C++ workload is only needed if
  you build the marioflet debug client yourself

## Setup

### 1. Install Python dependencies

```powershell
git clone <this-repo> desktop-icon-changer
cd desktop-icon-changer
uv sync
```

`marioflet` is fetched from the configured `likianta` package index
(`http://localhost:2131/` in `pyproject.toml`). Adjust the index or point the
dependency at a local checkout if you use a different environment.

### 2. Prepare the marioflet debug client

`marioflet` runs a debug build of Flet's Flutter client with Marionette
compiled in. Build it once from the marioflet repository (see the marioflet
README for prerequisites):

```powershell
# from the marioflet repository
uv run python -m marioflet build -o bin
```

The build writes `marioflet_debug.exe` plus its runtime files into the target
directory. Without `-o`, it goes to `~/.marioflet/<version>/`. The app finds
that default location automatically; otherwise pass `-b` when launching.

## Run

Launch the entry module by its import path:

```powershell
cd src

# uses ~/.marioflet/<version>/debug/marioflet.exe by default
uv run python -m marioflet dev desktop_icon_changer.app `
  --ignore-dirs desktop_icon_changer/extracted_icons

# or point at a specific build directory / executable
uv run python -m marioflet dev desktop_icon_changer.app `
  --ignore-dirs desktop_icon_changer/extracted_icons `
  -b C:\path\to\marioflet
```

The desktop/release entry lives in `desktop_icon_changer/__main__.py`; from
the project root run `uv run python -m desktop_icon_changer`.

`desktop_icon_changer.app` is passed to `flet run` as a module
(`flet run -m`), so the package's relative imports (`from .paths import ...`)
work correctly. The Python app and Flet client communicate over a local
socket; no port needs to be specified. Changes to Python files are
hot-reloaded by Flet. Use `uv run python -m marioflet stop` to stop the dev
session, or simply close the app window.

> The runtime `extracted_icons/` folder lives inside
> `src/desktop_icon_changer/`, so it is excluded from the watcher with
> `--ignore-dirs desktop_icon_changer/extracted_icons` when running from
> `src/`.

## Usage

1. Wait for the initial scan of the user and public desktops.
2. Select a shortcut in the left list. Its current icon, target path and
   `IconLocation` appear in the right pane.
3. Set the new icon:
   - click the **New icon** preview card to browse for an `.ico` file, or
   - click **Use template** to use the bundled `icon_template.ico`.
4. Click **Apply icon**. If the shortcut is on the public desktop (or is
   otherwise write-protected), approve the UAC prompt.
5. Use **Restore backup** to roll the selected shortcut back to its most
   recent backup.

### Toolbar actions

| Action | Description |
| --- | --- |
| Rescan | Re-read both desktop folders and refresh the list. |
| Refresh icon cache | Runs `ie4uinit.exe -show` so Explorer picks up icon changes. |
| Repair elevation | Resets inherited ACLs on shortcuts that need administrator rights. |
| Gallery | Opens the shortcut gallery dialog. |
| Open data folder | Opens `extracted_icons/` inside the package directory. |
| Theme toggle | Switches between light and dark themes. |

The search box filters shortcuts by name, target path or icon path.

## Data and backups

Runtime files live in `src/desktop_icon_changer/extracted_icons/`:

- `extracted_icons/icons/` — cached PNG previews of shortcut icons.
- `extracted_icons/backups/` — timestamped `.lnk` backups created before
  every modification.

This folder is excluded from git (`.gitignore`). Deleting it only clears the
preview cache and restore history; it does not affect your desktop shortcuts.

## Icon Clipper

Icon Clipper turns PNG / ICNS / ICO / JPG / WebP images into macOS-style
continuous-corner `.ico` files.

```powershell
# desktop / release entry
uv run python -m icon_clipper

# development with the marioflet debug client (run from src/)
cd src
uv run python -m marioflet dev icon_clipper.app `
  --ignore-dirs ../data `
  -b C:\Likianta\workspace\dev.master.likianta\marioflet\bin `
  -z 1180x860 --min-window-size 960x640
```

- **Icon Workbench** (left side): drop an image file anywhere onto it (or use
  Browse / the path field) to load it and refresh `OriginPathInput`. The
  preview is rendered natively in Flutter by marioflet's `MaskedImageStage`
  extension: scroll to zoom, drag to adjust X/Y offset, and the right-side
  sliders update in real time. The `ClippingArea` between the `Square` and
  `SquircleMask` stays completely hidden at rest; it only reveals the
  darkened overflow ghost (`0.45` brightness / `0.18` opacity) while dragging,
  wheel-zooming, or changing Properties controls.
- Mask (`Square > SquircleMask > LoadedImage`): a 512×512 `SquircleMask`
  reference with a centered superellipse squircle (`|x/a|^n + |y/a|^n = 1`,
  `n = 4.5`, transparent-mesh background). The surrounding `Square` adds
  `padding = 40` (at the 512 px reference), with a white canvas in light theme
  and dark surface in dark theme. `LoadedImage` is auto-scaled so its short
  side aligns with the `SquircleMask`. The Scale control shows the current
  `LoadedImage` scale percentage relative to the source pixels.
- Controls: X/Y offset (percent of canvas), scale, output size (max 512 px),
  brightness, contrast, saturation, hue, color presets, and optional
  background color for transparent source pixels. **Load last** restores the
  most recent adjustments (saved automatically when changed or exported).
  Transparency inside the squircle is shown on a checkerboard.
- Export crops to the `SquircleMask` view (`size × size`, rounded corners
  transparent), discarding the extra `Square` padding, and writes multi-size
  ICO files directly to `data/exported_app_icons/` without a file dialog. The
  frame set matches zapicon's Windows export: `16, 20, 24, 32, 40, 48, 64,
  128, 256` px (no 512 px frame, since ICO caps at 256). Filenames default to
  `$ymd-$hns.ico` (`$ymd` = YYYYMMDD, `$hns` = HHMMSS); illegal filename
  characters are stripped and existing files are overwritten silently.
- Pillow 13 reads ICNS natively on all platforms (including the PNG-backed
  chunks in modern macOS icons), so `icnsutil` is not required.

## Tech notes

- **Flet 1.x** provides the Python UI layer and the Flutter-rendered desktop
  client.
- **marioflet** exposes shadcn/ui-style widgets (`Button`, `Input`, `Badge`,
  Lucide icons, etc.) through its `marioflet` namespace (`import marioflet as
  mf`), together with the shared design tokens (`mf.RADIUS`, spacing and font
  sizes), platform-aware UI/monospace fonts, the custom `ShadcnTheme` and
  `SquircleContainer` controls, and the instrumented debug client used for
  development and Marionette MCP-based inspection.
- Shortcut `IconLocation` values are read and written through Windows'
  `WScript.Shell` COM object, which is the same mechanism Explorer uses.
- Icon previews are extracted through Win32 (`user32`/`gdi32`) and decoded
  with Pillow; `.ico` files are rendered directly from the image data.
- Public-desktop writes and permission repairs are dispatched to a single
  elevated PowerShell process so the user sees one UAC prompt.

## Project structure

```text
desktop-icon-changer/
├─ src/
│  ├─ desktop_icon_changer/
│  │  ├─ __init__.py
│  │  ├─ __main__.py       desktop launcher entry
│  │  ├─ app.py            main Flet UI and application logic
│  │  ├─ dialogs.py        elevation confirmation and gallery dialogs
│  │  ├─ icons.py          icon extraction, caching and PNG previews
│  │  ├─ paths.py          runtime folder layout
│  │  ├─ shortcuts.py      scan/apply/restore/repair .lnk operations
│  │  ├─ icon_template.ico bundled template icon
│  │  └─ extracted_icons/  runtime cache and backups (git-ignored)
│  └─ icon_clipper/
│     ├─ __main__.py       release launcher entry
│     ├─ app.py            Icon Clipper UI
│     ├─ clipper.py        loading, squircle mask, adjustments, ICO export
│     └─ widgets.py        ExportNameInput / native image picker
├─ data/exported_app_icons/ exported ICO files (git-ignored except .gitkeep)
├─ pyproject.toml
├─ uv.lock
└─ README.md
```

## Limitations

- Windows only: the app relies on `.lnk` shortcuts, the Windows Shell COM
  object, and Win32 icon APIs.
- Replacing icons on the public desktop requires administrator approval.
- Some applications cache or lock their shortcut icons; use **Refresh icon
  cache** or restart Explorer if a changed icon is not shown immediately.
- This repository does not include packaging, installers, code signing, or
  auto-update support.
