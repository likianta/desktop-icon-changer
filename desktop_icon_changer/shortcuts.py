"""Read and rewrite Windows shortcut (.lnk) icon locations.

Everything goes through the shell's own `WScript.Shell` COM object, which is
what Explorer uses to persist a link: reading it gives the exact
`IconLocation` string, and saving it rewrites the link in place without
touching the target, arguments or working directory.

Writes to `C:\\Users\\Public\\Desktop` need administrator rights, so those are
delegated to a single elevated PowerShell process (one UAC prompt).
"""

from __future__ import annotations

import base64
import ctypes
import gc
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .paths import AppPaths

CREATE_NO_WINDOW = 0x08000000
POWERSHELL = Path(os.environ.get('SystemRoot', r'C:\Windows')) / (
    'System32/WindowsPowerShell/v1.0/powershell.exe'
)

USER_DESKTOP = Path(os.environ.get('USERPROFILE', '')) / 'Desktop'
PUBLIC_DESKTOP = Path(r'C:\Users\Public\Desktop')

SCOPE_USER = 'user'
SCOPE_PUBLIC = 'public'

SHELL_ICONS_SUBKEY = (
    r'SOFTWARE\Microsoft\Windows\CurrentVersion\Explorer\Shell Icons'
)
SHORTCUT_OVERLAY_VALUE = '29'

_ICON_RE = re.compile(
    r'^\s*(?:"(?P<quoted>[^"]*)"|(?P<plain>[^,]*?))\s*(?:,\s*(?P<index>-?\d+))?\s*$'
)

# Shared by the elevated branch: it can either rewrite an icon location
# (`-Lnk` + `-Icon`) or put a backed up link file back (`-CopyFrom` + `-CopyTo`).
_ELEVATED_PS = r"""
param(
    [string]$Lnk = '',
    [string]$Icon = '',
    [string]$CopyFrom = '',
    [string]$CopyTo = '',
    [string]$FixList = '',
    [string]$SetShellIcon = '',
    [string]$ShellIcon = '',
    [string]$ShellIconKind = '',
    [string]$DeleteShellIcon = '',
    [string]$Out = ''
)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$result = [ordered]@{ ok = $false; icon = ''; error = '' }
try {
    if ($CopyFrom -and $CopyTo) {
        Copy-Item -LiteralPath $CopyFrom -Destination $CopyTo -Force
        $result.ok = $true
        # Files moved out of Public Desktop keep an administrator-owned ACL
        # that denies writes to the current user; restore inherited rights.
        try { & icacls.exe $CopyTo /reset 2>$null | Out-Null } catch {}
    }
    if ($Lnk -and $Icon) {
        $shell = New-Object -ComObject WScript.Shell
        $link = $shell.CreateShortcut($Lnk)
        $link.IconLocation = $Icon
        $link.Save()
        $result.ok = $true
        try {
            $check = $shell.CreateShortcut($Lnk)
            $result.icon = $check.IconLocation
        } catch {}
        try { & icacls.exe $Lnk /reset 2>$null | Out-Null } catch {}
    }
    if ($FixList -and (Test-Path -LiteralPath $FixList)) {
        foreach ($path in (Get-Content -LiteralPath $FixList)) {
            if ($path) { try { & icacls.exe $path /reset 2>$null | Out-Null } catch {} }
        }
        $result.ok = $true
    }
    $shellIconsKey = 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Explorer\Shell Icons'
    if ($SetShellIcon -eq '1') {
        if (!(Test-Path $shellIconsKey)) {
            New-Item -Path $shellIconsKey -Force | Out-Null
        }
        $propType = 'String'
        if ($ShellIconKind -eq 'expand') { $propType = 'ExpandString' }
        New-ItemProperty -Path $shellIconsKey -Name '29' -Value $ShellIcon -PropertyType $propType -Force | Out-Null
        $result.ok = $true
        try { $result.icon = [string](Get-ItemProperty -Path $shellIconsKey -Name '29').'29' } catch {}
    }
    if ($DeleteShellIcon -eq '1') {
        if (Test-Path $shellIconsKey) {
            Remove-ItemProperty -Path $shellIconsKey -Name '29' -ErrorAction SilentlyContinue
        }
        $result.ok = $true
    }
} catch {
    $result.error = $_.Exception.Message
}
try {
    [System.IO.File]::WriteAllText(
        $Out,
        (ConvertTo-Json -InputObject $result -Compress),
        (New-Object System.Text.UTF8Encoding($false)))
} catch {}
if ($result.ok) { exit 0 } else { exit 1 }
"""


# --------------------------------------------------------------------- model


@dataclass
class Shortcut:
    lnk_path: Path
    scope: str
    target: str = ''
    arguments: str = ''
    workdir: str = ''
    description: str = ''
    icon_location: str = ''
    error: str = ''

    @property
    def name(self) -> str:
        return self.lnk_path.name

    @property
    def display_name(self) -> str:
        return self.lnk_path.stem

    @property
    def icon_file(self) -> str:
        return parse_icon_location(self.icon_location)[0]

    @property
    def icon_index(self) -> int:
        return parse_icon_location(self.icon_location)[1]

    @property
    def target_exists(self) -> bool:
        return _file_exists(self.target)

    @property
    def icon_exists(self) -> bool:
        return _file_exists(self.icon_file)

    @property
    def icon_kind(self) -> str:
        """`default`, `missing`, `target`, `ico` or `resource`."""
        icon_file = self.icon_file
        if not icon_file:
            return 'default'
        if not self.icon_exists:
            return 'missing'
        if self.target and _same_file(icon_file, self.target):
            return 'target'
        if icon_file.lower().endswith('.ico'):
            return 'ico'
        return 'resource'

    @property
    def state(self) -> str:
        """`ok`, `dead` (target gone), `broken-icon` or `special` (no target)."""
        if self.error:
            return 'error'
        if not self.target:
            return 'special'
        if not self.target_exists:
            return 'dead'
        if self.icon_kind == 'missing':
            return 'broken-icon'
        return 'ok'


@dataclass
class Backup:
    directory: Path
    lnk_copy: Path
    lnk_path: Path
    original_icon: str
    applied_icon: str
    created_at: str


@dataclass
class ActionResult:
    ok: bool
    message: str
    backup: Backup | None = None
    icon_location: str = ''
    refreshed: bool = False


# ---------------------------------------------------------------- primitives


def parse_icon_location(raw: str) -> tuple[str, int]:
    """Splits `"C:\\dir\\app.exe",0` into `('C:\\dir\\app.exe', 0)`."""
    text = (raw or '').strip()
    if not text:
        return '', 0
    match = _ICON_RE.match(text)
    if not match:
        return text, 0
    path = match.group('quoted')
    if path is None:
        path = match.group('plain') or ''
    index = match.group('index')
    return path.strip(), int(index) if index else 0


def make_icon_location(ico_path: str | Path, index: int = 0) -> str:
    path = str(Path(ico_path).resolve())
    # Windows Explorer fails to resolve a quoted icon path that needs no
    # quoting (it shows a blank file icon), so quote only when required.
    if ' ' in path or ',' in path:
        path = f'"{path}"'
    return f'{path},{index}'


def _file_exists(path: str) -> bool:
    if not path:
        return False
    try:
        return Path(os.path.expandvars(path)).is_file()
    except OSError:
        return False


def _same_file(left: str, right: str) -> bool:
    try:
        left_path = os.path.normcase(os.path.abspath(os.path.expandvars(left)))
        right_path = os.path.normcase(
            os.path.abspath(os.path.expandvars(right))
        )
    except OSError:
        return False
    return left_path == right_path


def is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())  # type: ignore[attr-defined]
    except AttributeError, OSError:
        return False


def _is_writable(path: Path) -> bool:
    try:
        with open(path, 'r+b'):
            return True
    except OSError:
        return False


def needs_elevation(lnk_path: str | Path) -> bool:
    """True when the link can only be written with administrator rights."""
    return not is_admin() and not _is_writable(Path(lnk_path))


def _powershell_args(script: str) -> list[str]:
    encoded = base64.b64encode(script.encode('utf-16-le')).decode('ascii')
    return [
        str(POWERSHELL),
        '-NoProfile',
        '-NonInteractive',
        '-ExecutionPolicy',
        'Bypass',
        '-EncodedCommand',
        encoded,
    ]


def _create_shell():
    import pythoncom
    import win32com.client

    pythoncom.CoInitialize()
    return pythoncom, win32com.client.Dispatch('WScript.Shell')


def _write_icon_link(
    lnk_path: str | Path, icon_location: str
) -> tuple[bool, str, str]:
    link = check = None
    try:
        pythoncom, shell = _create_shell()
    except Exception as exc:  # noqa: BLE001 - reported to the user
        return False, str(exc), ''
    try:
        link = shell.CreateShortcut(str(lnk_path))
        link.IconLocation = icon_location
        link.Save()
        check = shell.CreateShortcut(str(lnk_path))
        return True, '', str(check.IconLocation or '')
    except Exception as exc:  # noqa: BLE001 - reported to the user
        return False, str(exc), ''
    finally:
        link = check = shell = None
        gc.collect()
        pythoncom.CoUninitialize()


def _read_json_result(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding='utf-8-sig'))
    except OSError, ValueError:
        return {}


def _clean_stderr(raw: bytes | None) -> str:
    """PowerShell writes progress records as CLIXML when stderr is a pipe."""
    text = (raw or b'').decode('utf-8', errors='replace')
    text = re.sub(r'#< CLIXML.*?</Objs>', ' ', text, flags=re.DOTALL)
    text = re.sub(r'<[^>]+>', ' ', text)
    return ' '.join(text.split())


def _ps_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _run_elevated(params: dict[str, str]) -> tuple[bool, str, str]:
    """Runs the elevated helper once. Returns `(ok, message, icon)`.

    `params` maps script parameter names (without the dash) to values; `Out`
    is injected here because the result is read back through a temp file.
    """
    with tempfile.TemporaryDirectory(prefix='dic-elevated-') as temp:
        temp_dir = Path(temp)
        script = temp_dir / 'apply.ps1'
        script.write_text(_ELEVATED_PS, encoding='utf-8-sig')
        out_file = temp_dir / 'result.json'
        args = {**params, 'Out': str(out_file)}

        pairs: list[str] = []
        for key, value in args.items():
            pairs.extend([f'-{key}', value])
        elements = [
            '-NoProfile',
            '-ExecutionPolicy',
            'Bypass',
            '-File',
            str(script),
        ]
        elements.extend(pairs)
        # Start-Process joins array items with spaces without quoting them, so
        # paths containing spaces (e.g. "AirPods Desktop.lnk") used to break
        # parameter binding. Pass one pre-quoted command line string instead.
        command_line = subprocess.list2cmdline(elements)
        launcher = (
            f'$p = Start-Process -FilePath {_ps_quote(str(POWERSHELL))} -Verb RunAs '
            f'-Wait -PassThru -WindowStyle Hidden -ArgumentList '
            f'{_ps_quote(command_line)}\n'
            'if ($p) { exit $p.ExitCode } else { exit 1 }\n'
        )
        proc = subprocess.run(
            _powershell_args(launcher),
            capture_output=True,
            creationflags=CREATE_NO_WINDOW,
            check=False,
        )
        result = _read_json_result(out_file)
        if result:
            if not result.get('ok'):
                return False, str(result.get('error') or 'unknown error'), ''
            return True, '', str(result.get('icon') or '')
        # The elevated process may not be able to write into our temp folder
        # (e.g. when UAC authenticates as another administrator). A zero exit
        # code still proves the operation itself succeeded.
        if proc.returncode == 0:
            return True, '', ''
        stderr = _clean_stderr(proc.stderr)
        if 'cancel' in stderr.lower():
            return (
                False,
                'Elevation was cancelled, nothing was changed.',
                '',
            )
        if not stderr:
            return (
                False,
                f'Elevation blocked before start (exit {proc.returncode}).',
                '',
            )
        return False, f'Elevation failed: {stderr[:300]}', ''


# --------------------------------------------------------------------- scan


def scan_desktops() -> list[Shortcut]:
    """Lists every `.lnk` on the user and the public desktop."""
    shortcuts: list[Shortcut] = []
    lnk = None
    pythoncom, shell = _create_shell()
    try:
        for folder, scope in (
            (USER_DESKTOP, SCOPE_USER),
            (PUBLIC_DESKTOP, SCOPE_PUBLIC),
        ):
            if not folder.is_dir():
                continue
            files = sorted(
                (p for p in folder.iterdir() if p.suffix.lower() == '.lnk'),
                key=lambda p: p.name.casefold(),
            )
            for file in files:
                try:
                    lnk = shell.CreateShortcut(str(file))
                    shortcuts.append(
                        Shortcut(
                            lnk_path=file,
                            scope=scope,
                            target=str(lnk.TargetPath or ''),
                            arguments=str(lnk.Arguments or ''),
                            workdir=str(lnk.WorkingDirectory or ''),
                            description=str(lnk.Description or ''),
                            icon_location=str(lnk.IconLocation or ''),
                            error='',
                        )
                    )
                except Exception as exc:  # noqa: BLE001 - per-file error
                    shortcuts.append(
                        Shortcut(
                            lnk_path=file,
                            scope=scope,
                            error=str(exc),
                        )
                    )
    finally:
        lnk = shell = None
        gc.collect()
        pythoncom.CoUninitialize()
    shortcuts.sort(
        key=lambda item: (item.display_name.casefold(), item.scope)
    )
    return shortcuts


# ------------------------------------------------------------------- backups


def create_backup(paths: AppPaths, shortcut: Shortcut, new_icon: str) -> Backup:
    """Copies the link into `data/backups/<timestamp>/` before it is changed."""
    paths.ensure_data_dir()
    stamp = datetime.now().strftime('%Y%m%d-%H%M%S')
    directory = paths.backups_dir / stamp
    counter = 2
    while directory.exists():
        directory = paths.backups_dir / f'{stamp}-{counter}'
        counter += 1
    directory.mkdir(parents=True)

    copy_path = directory / shortcut.name
    shutil.copy2(shortcut.lnk_path, copy_path)

    backup = Backup(
        directory=directory,
        lnk_copy=copy_path,
        lnk_path=shortcut.lnk_path,
        original_icon=shortcut.icon_location,
        applied_icon=new_icon,
        created_at=datetime.now().isoformat(timespec='seconds'),
    )
    manifest = {
        'lnkPath': str(shortcut.lnk_path),
        'backupFile': copy_path.name,
        'scope': shortcut.scope,
        'originalIcon': backup.original_icon,
        'appliedIcon': new_icon,
        'createdAt': backup.created_at,
    }
    (directory / 'manifest.json').write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False), encoding='utf-8'
    )
    return backup


def list_backups(paths: AppPaths, lnk_path: str | Path) -> list[Backup]:
    """All backups of one shortcut, newest first."""
    return [
        item for item in all_backups(paths) if item.lnk_path == Path(lnk_path)
    ]


def all_backups(paths: AppPaths) -> list[Backup]:
    """Every backup on disk, newest first."""
    if not paths.backups_dir.is_dir():
        return []
    found: list[Backup] = []
    for directory in sorted(paths.backups_dir.iterdir(), reverse=True):
        manifest = _read_json_result(directory / 'manifest.json')
        if not manifest:
            continue
        copy_path = directory / str(manifest.get('backupFile') or '')
        if not copy_path.is_file():
            continue
        found.append(
            Backup(
                directory=directory,
                lnk_copy=copy_path,
                lnk_path=Path(str(manifest.get('lnkPath') or '')),
                original_icon=str(manifest.get('originalIcon') or ''),
                applied_icon=str(manifest.get('appliedIcon') or ''),
                created_at=str(manifest.get('createdAt') or ''),
            )
        )
    return found


def latest_backup(paths: AppPaths, lnk_path: str | Path) -> Backup | None:
    backups = list_backups(paths, lnk_path)
    return backups[0] if backups else None


# ------------------------------------------------------------------- actions


def apply_icon(
    paths: AppPaths, shortcut: Shortcut, ico_path: str | Path, index: int = 0
) -> ActionResult:
    ico = Path(ico_path)
    if not ico.is_file():
        return ActionResult(False, f'Icon file not found: {ico}')
    if ico.suffix.lower() != '.ico':
        return ActionResult(
            False, f'Expected an .ico file, got "{ico.suffix}".'
        )

    spec = make_icon_location(ico, index)
    backup = create_backup(paths, shortcut, spec)

    elevated = needs_elevation(shortcut.lnk_path)
    if elevated:
        ok, detail, written = _run_elevated(
            {'Lnk': str(shortcut.lnk_path), 'Icon': spec}
        )
    else:
        ok, detail, written = _write_icon_link(shortcut.lnk_path, spec)

    if not ok:
        return ActionResult(
            False,
            f'Could not update {shortcut.name}: {detail} '
            f'(backup kept in {backup.directory})',
            backup=backup,
        )

    refreshed = refresh_icon_cache()
    return ActionResult(
        True,
        f'Icon updated. IconLocation is now {written or spec}'
        + (' (elevated)' if elevated else '')
        + f'. Backup: {backup.directory}',
        backup=backup,
        icon_location=written or spec,
        refreshed=refreshed,
    )


def restore_latest(paths: AppPaths, shortcut: Shortcut) -> ActionResult:
    backup = latest_backup(paths, shortcut.lnk_path)
    if backup is None:
        return ActionResult(False, f'No backup found for {shortcut.name}.')

    if needs_elevation(shortcut.lnk_path):
        ok, detail, _ = _run_elevated(
            {'CopyFrom': str(backup.lnk_copy), 'CopyTo': str(shortcut.lnk_path)}
        )
    else:
        try:
            shutil.copy2(backup.lnk_copy, shortcut.lnk_path)
            ok, detail = True, ''
        except OSError as exc:
            ok, detail = False, str(exc)

    if not ok:
        return ActionResult(
            False, f'Could not restore {shortcut.name}: {detail}', backup=backup
        )

    refreshed = refresh_icon_cache()
    return ActionResult(
        True,
        f'{shortcut.name} restored from {backup.directory} '
        f'(icon was {backup.original_icon or "default"}).',
        backup=backup,
        icon_location=backup.original_icon,
        refreshed=refreshed,
    )


def repair_elevation(lnk_paths: list[Path]) -> ActionResult:
    """Resets inherited ACLs in one elevated pass so links are user-writable."""
    targets = [Path(path) for path in lnk_paths if needs_elevation(path)]
    if not targets:
        return ActionResult(True, 'No shortcuts currently require elevation.')
    with tempfile.TemporaryDirectory(prefix='dic-fixacl-') as temp:
        list_file = Path(temp) / 'paths.txt'
        list_file.write_text(
            '\n'.join(str(path) for path in targets), encoding='utf-8'
        )
        ok, detail, _ = _run_elevated({'FixList': str(list_file)})
    if not ok:
        return ActionResult(
            False, f'Could not repair shortcut permissions: {detail}'
        )
    remaining = [path for path in targets if needs_elevation(path)]
    fixed = len(targets) - len(remaining)
    if fixed == 0 and remaining:
        return ActionResult(
            False,
            f'Could not reset permissions for {len(remaining)} shortcut(s); '
            'they still require elevation.',
        )
    message = f'Repaired permissions for {fixed} shortcut(s).'
    if remaining:
        message += f' {len(remaining)} still require elevation.'
    return ActionResult(True, message)


def refresh_icon_cache() -> bool:
    """Asks Explorer to drop its icon cache and repaint the desktop."""
    ok = False
    try:
        subprocess.run(
            ['ie4uinit.exe', '-show'],
            capture_output=True,
            creationflags=CREATE_NO_WINDOW,
            check=False,
        )
        ok = True
    except OSError:
        ok = False
    try:
        # 0x08000000 = SHCNE_ASSOCCHANGED, 0 = SHCNF_IDLIST
        ctypes.windll.shell32.SHChangeNotify(0x08000000, 0, None, None)
    except AttributeError, OSError:
        pass
    return ok


def _write_blank_ico(path: Path) -> None:
    """Writes a fully transparent 16x16 .ico used to hide shortcut arrows."""
    size = 16
    xor_bitmap = bytes(size * size * 4)
    and_mask = bytes(4 * size)
    dib = (
        struct.pack(
            '<IiiHHIIiiII',
            40,
            size,
            size * 2,
            1,
            32,
            0,
            len(xor_bitmap) + len(and_mask),
            0,
            0,
            0,
            0,
        )
        + xor_bitmap
        + and_mask
    )
    header = struct.pack('<HHH', 0, 1, 1)
    entry = struct.pack(
        '<BBBBHHII', size, size, 0, 0, 1, 32, len(dib), len(header) + 16
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(header + entry + dib)


def _read_shortcut_overlay_registry() -> tuple[dict, str]:
    try:
        import winreg

        try:
            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE, SHELL_ICONS_SUBKEY, 0, winreg.KEY_READ
            ) as key:
                value, kind = winreg.QueryValueEx(key, SHORTCUT_OVERLAY_VALUE)
        except FileNotFoundError:
            return {'exists': False, 'value': '', 'kind': 0}, ''
        except OSError as exc:
            return {}, str(exc)
        return {'exists': True, 'value': str(value), 'kind': int(kind)}, ''
    except OSError as exc:
        return {}, str(exc)


def _read_badge_state(paths: AppPaths) -> dict:
    return _read_json_result(paths.badge_state_file)


def shortcut_badge_hidden(paths: AppPaths) -> bool:
    """True when our blank overlay icon is currently installed."""
    state = _read_badge_state(paths)
    return bool(state.get('applied'))


def restart_explorer() -> bool:
    """Restarts explorer.exe so the shell toolbar picks up the overlay change."""
    try:
        subprocess.run(
            ['taskkill', '/F', '/IM', 'explorer.exe'],
            capture_output=True,
            creationflags=CREATE_NO_WINDOW,
            check=False,
        )
    except OSError:
        return False
    time.sleep(0.8)
    try:
        subprocess.Popen(['explorer.exe'], creationflags=CREATE_NO_WINDOW)
        return True
    except OSError:
        return False


def set_shortcut_badge_hidden(paths: AppPaths, hide: bool) -> ActionResult:
    """Hides or restores the shortcut arrow overlay (requires Administrator).

    Hiding sets `HKLM\\...\\Explorer\\Shell Icons\\29` to a transparent icon and
    restores the previous value (or removes the value) when toggled back.
    Windows only refreshes this overlay after Explorer restarts, so this is a
    dangerous operation.
    """
    paths.ensure_data_dir()
    state = _read_badge_state(paths)
    if hide:
        if state.get('applied'):
            return ActionResult(True, 'Shortcut arrow badges are already hidden.')
        original, error = _read_shortcut_overlay_registry()
        if error:
            return ActionResult(
                False, f'Could not read the Explorer Shell Icons key: {error}'
            )
        blank_icon = paths.blank_badge_icon
        _write_blank_ico(blank_icon)
        ok, detail, _ = _run_elevated(
            {
                'SetShellIcon': '1',
                'ShellIcon': str(blank_icon),
                'ShellIconKind': 'string',
            }
        )
        if not ok:
            return ActionResult(
                False, f'Could not hide shortcut arrow badges: {detail}'
            )
        state_file = paths.badge_state_file
        state_file.write_text(
            json.dumps(
                {
                    'applied': True,
                    'original': original,
                    'blankIcon': str(blank_icon),
                    'appliedAt': datetime.now().isoformat(timespec='seconds'),
                },
                indent=2,
                ensure_ascii=False,
            ),
            encoding='utf-8',
        )
        restart_explorer()
        return ActionResult(
            True,
            'Shortcut arrow badges hidden. Windows Explorer was restarted; '
            'the desktop and taskbar may flicker briefly. Toggle again to restore.',
            refreshed=True,
        )

    if not state.get('applied'):
        return ActionResult(True, 'Shortcut arrow badges are already shown.')
    original = state.get('original') or {}
    if original.get('exists'):
        kind = 'expand' if int(original.get('kind') or 1) == 2 else 'string'
        params = {
            'SetShellIcon': '1',
            'ShellIcon': str(original.get('value') or ''),
            'ShellIconKind': kind,
        }
    else:
        params = {'DeleteShellIcon': '1'}
    ok, detail, _ = _run_elevated(params)
    if not ok:
        return ActionResult(
            False, f'Could not restore shortcut arrow badges: {detail}'
        )
    paths.badge_state_file.unlink(missing_ok=True)
    restart_explorer()
    return ActionResult(
        True,
        'Shortcut arrow badges restored. Windows Explorer was restarted; '
        'the desktop and taskbar may flicker briefly.',
        refreshed=True,
    )


def pick_ico_file(initial_dir: str = '') -> str:
    """Native open dialog via Tkinter (no PowerShell process)."""
    import tkinter as tk
    from tkinter import filedialog

    root = tk.Tk()
    root.withdraw()
    root.attributes('-topmost', True)
    try:
        folder = Path(initial_dir) if initial_dir else None
        picked = filedialog.askopenfilename(
            parent=root,
            title='Select an icon',
            filetypes=[('Icon files', '*.ico'), ('All files', '*.*')],
            initialdir=str(folder) if folder and folder.is_dir() else None,
        )
    finally:
        root.destroy()
    return str(picked or '')


if __name__ == '__main__':
    # Quick CLI self-test: `python dic_shortcuts.py`
    for item in scan_desktops()[: int(sys.argv[1]) if len(sys.argv) > 1 else 8]:
        print(f'{item.scope:6} {item.state:11} {item.name}')
        print(f'       target: {item.target}')
        print(f'       icon:   {item.icon_location} ({item.icon_kind})')
