"""Image loading, macOS-style squircle masking, color tweaks and ICO export."""

from __future__ import annotations

import io
import math
import re
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
from pathlib import Path

from PIL import Image
from PIL import ImageChops
from PIL import ImageColor
from PIL import ImageDraw
from PIL import ImageEnhance

PROJECT_ROOT = Path(__file__).resolve().parents[2]
EXPORT_DIR = PROJECT_ROOT / 'data' / 'exported_app_icons'

SUPPORTED_SUFFIXES = {'.png', '.icns', '.ico', '.jpg', '.jpeg', '.webp'}

# A continuous-corner squircle is commonly approximated by a superellipse
# |x/a|^n + |y/a|^n = 1. Measuring the reference macOS-style icons in
# `favorite-icons/` puts n close to 4.5 (n = 5 is the classic iOS value);
# Apple does not publish an exact formula, so this is a tunable approximation.
SQUIRCLE_EXPONENT = 4.5

ICO_SIZES = (16, 24, 32, 48, 64, 128, 256)
DEFAULT_SIZE = 1024
MIN_SIZE = 32
MAX_SIZE = 1024
DEFAULT_EXPORT_TEMPLATE = '$ymd-$hns'

_ILLEGAL_FILENAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED_NAMES = {
    'CON',
    'PRN',
    'AUX',
    'NUL',
    *(f'COM{i}' for i in range(1, 10)),
    *(f'LPT{i}' for i in range(1, 10)),
}

# (label, brightness, contrast, saturation, hue) – all sliders are percent,
# except hue which is degrees.
COLOR_PRESETS: dict[str, tuple[str, int, int, int, int]] = {
    'original': ('Original', 100, 100, 100, 0),
    'vivid': ('Vivid', 103, 112, 126, 0),
    'warm': ('Warm', 104, 102, 112, 8),
    'cool': ('Cool', 100, 104, 108, -8),
    'mono': ('Monochrome', 100, 108, 0, 0),
    'fade': ('Fade', 108, 92, 84, 0),
    'dark': ('Dark', 80, 112, 110, 0),
    'bright': ('Bright', 114, 104, 110, 0),
}


class ClipError(Exception):
    """User-facing error message."""


@dataclass
class IconParams:
    x_offset: float = 0.0  # percent of canvas
    y_offset: float = 0.0  # percent of canvas
    scale: float = 100.0  # percent; 100 fits the longer side to the canvas
    size: int = DEFAULT_SIZE  # master/export canvas edge in px
    brightness: float = 100.0
    contrast: float = 100.0
    saturation: float = 100.0
    hue: float = 0.0  # degrees, -180..180
    background: str = ''  # empty/transparent, or a Pillow color string


@dataclass
class SourceImage:
    image: Image.Image
    path: Path
    format: str
    width: int
    height: int


@dataclass
class ExportResult:
    path: Path
    sizes: tuple[int, ...]


# ------------------------------------------------------------------ loading


def load_source_image(path: str | Path) -> SourceImage:
    """Loads PNG/ICNS/ICO/JPG/WebP and returns a largest-size RGBA image.

    Pillow 13 ships an ICNS reader that works on all platforms (it parses the
    PNG/JPEG-2000-backed chunks modern macOS icons use), so no extra dependency
    is required.
    """
    source_path = Path(path).expanduser()
    if not source_path.is_file():
        raise ClipError(f'File not found: {source_path}')
    suffix = source_path.suffix.lower()
    if suffix not in SUPPORTED_SUFFIXES:
        raise ClipError(
            f'Unsupported image format "{suffix or "(none)"}". '
            'Supported: PNG, ICNS, ICO, JPG, WebP.'
        )
    try:
        image = Image.open(source_path)
        if image.format == 'ICO':
            # Pillow loads the largest size by default; make that explicit in
            # case the frame order differs.
            sizes = getattr(image, 'ico', None)
            if sizes is not None:
                available = sizes.sizes()
                if available:
                    best = max(available, key=lambda s: s[0] * s[1])
                    image.size = best
        image.load()
        fmt = image.format or suffix.lstrip('.').upper()
        width, height = image.size
        rgba = image.convert('RGBA')
    except ClipError:
        raise
    except Exception as exc:  # noqa: BLE001 - Pillow raises many types
        raise ClipError(f'Cannot open image: {exc}') from exc
    return SourceImage(
        image=rgba,
        path=source_path,
        format=fmt,
        width=width,
        height=height,
    )


# --------------------------------------------------------------- adjustments


def _shift_hue(rgb: Image.Image, degrees: float) -> Image.Image:
    hue, saturation, value = rgb.convert('HSV').split()
    shift = round(degrees / 360.0 * 255.0)
    hue = hue.point(lambda p: (p + shift) % 256)
    return Image.merge('HSV', (hue, saturation, value)).convert('RGB')


def apply_color_adjustments(
    image: Image.Image, params: IconParams
) -> Image.Image:
    """Adjusts RGB only; alpha is preserved untouched."""
    rgb = image.convert('RGB')
    alpha = image.getchannel('A')
    if abs(params.brightness - 100) > 0.01:
        rgb = ImageEnhance.Brightness(rgb).enhance(params.brightness / 100)
    if abs(params.contrast - 100) > 0.01:
        rgb = ImageEnhance.Contrast(rgb).enhance(params.contrast / 100)
    if abs(params.saturation - 100) > 0.01:
        rgb = ImageEnhance.Color(rgb).enhance(params.saturation / 100)
    if abs(params.hue) > 0.01:
        rgb = _shift_hue(rgb, params.hue)
    out = rgb.convert('RGBA')
    out.putalpha(alpha)
    return out


def parse_background(value: str) -> tuple[int, int, int, int] | None:
    text = (value or '').strip()
    if not text or text.lower() in ('transparent', 'none'):
        return None
    try:
        rgb = ImageColor.getrgb(text)
    except ValueError as exc:
        raise ClipError(
            f'Invalid background color "{text}". Try transparent or #RRGGBB.'
        ) from exc
    if len(rgb) == 4:
        r, g, b, _ = rgb
    else:
        r, g, b = rgb[:3]
    return (r, g, b, 255)


# -------------------------------------------------------------------- mask


@lru_cache(maxsize=32)
def squircle_mask(size: int, exponent: float = SQUIRCLE_EXPONENT) -> Image.Image:
    """Renders an anti-aliased full-bleed macOS-style squircle mask (mode L)."""
    size = max(1, int(size))
    # Supersample the polygon, then downsample it for smooth corners.
    samples = 4 if size <= 512 else 2
    big = size * samples
    steps = max(360, samples * 180)
    center = big / 2.0
    radius = center
    points: list[tuple[float, float]] = []
    power = 2.0 / exponent
    for i in range(steps):
        angle = 2.0 * math.pi * i / steps
        cos_a = math.cos(angle)
        sin_a = math.sin(angle)
        x = center + radius * math.copysign(abs(cos_a) ** power, cos_a)
        y = center + radius * math.copysign(abs(sin_a) ** power, sin_a)
        points.append((x, y))
    mask = Image.new('L', (big, big), 0)
    ImageDraw.Draw(mask).polygon(points, fill=255)
    if samples != 1:
        mask = mask.resize((size, size), Image.Resampling.LANCZOS)
    return mask


# ----------------------------------------------------------------- render


def render_icon(
    source: Image.Image,
    params: IconParams,
    *,
    canvas_size: int | None = None,
) -> Image.Image:
    """Applies color/transform controls, background and the squircle mask."""
    size = int(canvas_size if canvas_size is not None else params.size)
    size = max(1, min(size, 4096))
    adjusted = apply_color_adjustments(source, params)

    scale = max(1.0, float(params.scale)) / 100.0
    factor = scale * size / max(1, max(adjusted.width, adjusted.height))
    new_w = max(1, round(adjusted.width * factor))
    new_h = max(1, round(adjusted.height * factor))
    resized = adjusted.resize((new_w, new_h), Image.Resampling.LANCZOS)

    dx = round(
        size / 2 - new_w / 2 + (float(params.x_offset) / 100.0) * size
    )
    dy = round(
        size / 2 - new_h / 2 + (float(params.y_offset) / 100.0) * size
    )
    layer = Image.new('RGBA', (size, size), (0, 0, 0, 0))
    layer.paste(resized, (dx, dy))

    background = parse_background(params.background)
    if background is None:
        canvas = layer
    else:
        canvas = Image.new('RGBA', (size, size), background)
        canvas = Image.alpha_composite(canvas, layer)

    mask = squircle_mask(size, SQUIRCLE_EXPONENT)
    alpha = ImageChops.multiply(canvas.getchannel('A'), mask)
    canvas.putalpha(alpha)
    return canvas


# ----------------------------------------------------------------- preview


@lru_cache(maxsize=8)
def _checkerboard(size: int) -> Image.Image:
    cell = max(8, size // 32)
    board = Image.new('RGB', (size, size), (244, 246, 247))
    draw = ImageDraw.Draw(board)
    for row in range(0, size, cell):
        for col in range(0, size, cell):
            if ((row // cell) + (col // cell)) % 2:
                draw.rectangle(
                    (col, row, col + cell - 1, row + cell - 1),
                    fill=(228, 232, 234),
                )
    return board.convert('RGBA')


def render_preview_png(source: Image.Image, params: IconParams) -> bytes:
    preview_size = max(MIN_SIZE, min(int(params.size), 512))
    icon = render_icon(source, params, canvas_size=preview_size)
    board = _checkerboard(preview_size).copy()
    board.alpha_composite(icon)
    buffer = io.BytesIO()
    board.save(buffer, format='PNG')
    return buffer.getvalue()


# ------------------------------------------------------------------ export


def resolve_export_filename(
    template: str, now: datetime | None = None
) -> str:
    """Turns an optional name template into a safe `.ico` filename.

    `$ymd` -> YYYYMMDD and `$hns` -> HHMMSS. Empty input uses
    `$ymd-$hns`. Illegal Windows filename characters are removed; an existing
    file with the same name is overwritten silently by the exporter.
    """
    now = now or datetime.now()
    text = (template or '').strip() or DEFAULT_EXPORT_TEMPLATE
    text = re.sub(r'\$ymd', now.strftime('%Y%m%d'), text, flags=re.I)
    text = re.sub(r'\$hns', now.strftime('%H%M%S'), text, flags=re.I)
    text = _ILLEGAL_FILENAME_CHARS.sub('', text)
    text = text.strip().rstrip('. ')
    if text.lower().endswith('.ico'):
        text = text[:-4].rstrip()
    if not text:
        text = f'{now:%Y%m%d}-{now:%H%M%S}'
    if text.upper() in _RESERVED_NAMES:
        text = f'_{text}'
    text = text[:120]
    return f'{text}.ico'


def export_ico(
    source: Image.Image,
    params: IconParams,
    filename_template: str = '',
    export_dir: Path | None = None,
    *,
    now: datetime | None = None,
) -> ExportResult:
    directory = Path(export_dir) if export_dir is not None else EXPORT_DIR
    directory.mkdir(parents=True, exist_ok=True)
    filename = resolve_export_filename(filename_template, now=now)
    target = directory / filename

    master_size = max(MIN_SIZE, min(int(params.size), MAX_SIZE))
    master = render_icon(source, params, canvas_size=master_size)
    sizes = tuple(s for s in ICO_SIZES if s <= master_size)
    if not sizes:
        sizes = (master_size,)
    try:
        master.save(
            target,
            format='ICO',
            sizes=[(s, s) for s in sizes],
        )
    except Exception as exc:  # noqa: BLE001 - surface as user message
        raise ClipError(f'Cannot export ICO: {exc}') from exc
    return ExportResult(path=target, sizes=sizes)
