"""Extract and cache shortcut icons as PNG files for the UI."""

from __future__ import annotations

import ctypes
import hashlib
import io
import warnings
from ctypes import wintypes
from pathlib import Path

from PIL import Image

from .paths import AppPaths
from .shortcuts import Shortcut

ICON_SIZE = 256
_CACHE_VERSION = 3

_user32 = ctypes.WinDLL('user32', use_last_error=True)
_gdi32 = ctypes.WinDLL('gdi32', use_last_error=True)


class _IconInfo(ctypes.Structure):
    _fields_ = [
        ('fIcon', wintypes.BOOL),
        ('xHotspot', wintypes.DWORD),
        ('yHotspot', wintypes.DWORD),
        ('hbmMask', wintypes.HBITMAP),
        ('hbmColor', wintypes.HBITMAP),
    ]


class _Bitmap(ctypes.Structure):
    _fields_ = [
        ('bmType', wintypes.LONG),
        ('bmWidth', wintypes.LONG),
        ('bmHeight', wintypes.LONG),
        ('bmWidthBytes', wintypes.LONG),
        ('bmPlanes', wintypes.WORD),
        ('bmBitsPixel', wintypes.WORD),
        ('bmBits', ctypes.c_void_p),
    ]


class _BitmapInfoHeader(ctypes.Structure):
    _fields_ = [
        ('biSize', wintypes.DWORD),
        ('biWidth', wintypes.LONG),
        ('biHeight', wintypes.LONG),
        ('biPlanes', wintypes.WORD),
        ('biBitCount', wintypes.WORD),
        ('biCompression', wintypes.DWORD),
        ('biSizeImage', wintypes.DWORD),
        ('biXPelsPerMeter', wintypes.LONG),
        ('biYPelsPerMeter', wintypes.LONG),
        ('biClrUsed', wintypes.DWORD),
        ('biClrImportant', wintypes.DWORD),
    ]


class _BitmapInfo(ctypes.Structure):
    _fields_ = [
        ('bmiHeader', _BitmapInfoHeader),
        ('bmiColors', wintypes.DWORD * 3),
    ]


_user32.PrivateExtractIconsW.argtypes = [
    wintypes.LPCWSTR,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.POINTER(wintypes.HICON),
    ctypes.POINTER(wintypes.UINT),
    wintypes.UINT,
    wintypes.UINT,
]
_user32.PrivateExtractIconsW.restype = wintypes.UINT
_user32.GetIconInfo.argtypes = [
    wintypes.HICON,
    ctypes.POINTER(_IconInfo),
]
_user32.GetIconInfo.restype = wintypes.BOOL
_user32.DestroyIcon.argtypes = [wintypes.HICON]
_user32.GetDC.argtypes = [wintypes.HWND]
_user32.GetDC.restype = wintypes.HDC
_user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
_gdi32.GetObjectW.argtypes = [
    wintypes.HGDIOBJ,
    ctypes.c_int,
    ctypes.c_void_p,
]
_gdi32.GetObjectW.restype = ctypes.c_int
_gdi32.GetDIBits.argtypes = [
    wintypes.HDC,
    wintypes.HBITMAP,
    wintypes.UINT,
    wintypes.UINT,
    ctypes.c_void_p,
    ctypes.POINTER(_BitmapInfo),
    wintypes.UINT,
]
_gdi32.GetDIBits.restype = ctypes.c_int
_gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]


def _icon_to_png(hicon: int, size: int) -> bytes | None:
    info = _IconInfo()
    if not _user32.GetIconInfo(hicon, ctypes.byref(info)):
        return None
    try:
        hbmp = info.hbmColor or info.hbmMask
        if not hbmp:
            return None
        bitmap = _Bitmap()
        _gdi32.GetObjectW(hbmp, ctypes.sizeof(_Bitmap), ctypes.byref(bitmap))
        width, height = bitmap.bmWidth, bitmap.bmHeight
        if width <= 0 or height <= 0:
            return None
        header = _BitmapInfo()
        header.bmiHeader.biSize = ctypes.sizeof(_BitmapInfoHeader)
        header.bmiHeader.biWidth = width
        header.bmiHeader.biHeight = -height
        header.bmiHeader.biPlanes = 1
        header.bmiHeader.biBitCount = 32
        header.bmiHeader.biCompression = 0  # BI_RGB
        buffer = ctypes.create_string_buffer(width * height * 4)
        hdc = _user32.GetDC(None)
        try:
            lines = _gdi32.GetDIBits(
                hdc,
                hbmp,
                0,
                height,
                buffer,
                ctypes.byref(header),
                0,
            )
        finally:
            _user32.ReleaseDC(None, hdc)
        if lines != height:
            return None
        frame = Image.frombuffer(
            'RGBA', (width, height), buffer, 'raw', 'BGRA', 0, 1
        ).copy()
        frame.thumbnail((size, size))
        canvas = Image.new('RGBA', (size, size), (0, 0, 0, 0))
        offset = ((size - frame.width) // 2, (size - frame.height) // 2)
        canvas.paste(frame, offset, frame)
        out = io.BytesIO()
        canvas.save(out, format='PNG')
        return out.getvalue()
    finally:
        if info.hbmColor:
            _gdi32.DeleteObject(info.hbmColor)
        if info.hbmMask:
            _gdi32.DeleteObject(info.hbmMask)


def extract_icon_png(
    path: str, index: int = 0, size: int = ICON_SIZE
) -> bytes | None:
    """Extracts an icon resource from an exe/dll as PNG bytes via Win32."""
    icons = (wintypes.HICON * 1)()
    ids = (wintypes.UINT * 1)()
    try:
        count = _user32.PrivateExtractIconsW(
            path, index, size, size, icons, ids, 1, 0
        )
    except OSError:
        return None
    if not count or not icons[0]:
        return None
    try:
        return _icon_to_png(icons[0], size)
    finally:
        _user32.DestroyIcon(icons[0])


def icon_source(shortcut: Shortcut) -> tuple[str, int, bool] | None:
    """Returns `(file, index, is_ico)` for the shortcut's current icon."""
    if shortcut.icon_kind in ('ico', 'target', 'resource') and shortcut.icon_exists:
        path = shortcut.icon_file
        return path, shortcut.icon_index, path.lower().endswith('.ico')
    if shortcut.target and Path(shortcut.target).is_file():
        path = shortcut.target
        return path, 0, path.lower().endswith('.ico')
    return None


def _cache_file(paths: AppPaths, source: str, index: int) -> Path:
    try:
        mtime = Path(source).stat().st_mtime_ns
    except OSError:
        mtime = 0
    digest = hashlib.sha1(
        f'v{_CACHE_VERSION}|{source.lower()}|{index}|{mtime}'.encode()
    ).hexdigest()[:16]
    return paths.icons_dir.joinpath(f'{digest}.png')


def ensure_icons(paths: AppPaths, shortcuts: list[Shortcut]) -> dict[str, Path]:
    """Extracts missing icons in pure Python; keys are lnk paths."""
    result: dict[str, Path] = {}
    for shortcut in shortcuts:
        source = icon_source(shortcut)
        if source is None:
            continue
        path, index, is_ico = source
        target = _cache_file(paths, path, index)
        result[str(shortcut.lnk_path)] = target
        if target.is_file():
            continue
        if is_ico:
            png = ico_preview_png(path)
        else:
            png = extract_icon_png(path, index)
        if not png:
            continue
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(png)
        except OSError:
            pass

    return {
        key: path
        for key, path in result.items()
        if path.is_file()
    }


def ico_preview_png(path: str, size: int = ICON_SIZE) -> bytes | None:
    """Converts an `.ico` file to PNG bytes for previews."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter('ignore', UserWarning)
            with Image.open(path) as image:
                if image.format == 'ICO' and hasattr(image, 'ico'):
                    sizes = image.ico.sizes()
                    if sizes:
                        best = max(sizes, key=lambda item: item[0] * item[1])
                        frame = image.ico.getimage(best).convert('RGBA')
                    else:
                        frame = image.convert('RGBA')
                else:
                    frame = image.convert('RGBA')
            frame.thumbnail((size, size))
            canvas = Image.new('RGBA', (size, size), (0, 0, 0, 0))
            offset = ((size - frame.width) // 2, (size - frame.height) // 2)
            canvas.paste(frame, offset, frame)
            buffer = io.BytesIO()
            canvas.save(buffer, format='PNG')
            return buffer.getvalue()
    except (OSError, ValueError):
        return None
