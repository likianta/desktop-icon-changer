"""Image loading, macOS-style squircle masking, color tweaks and ICO export."""

from __future__ import annotations

import io
import json
import math
import os
import re
import tempfile
import warnings
from dataclasses import asdict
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

# Layout spec (SquircleMask is designed at 512x512):
#   Square(radius=0, bg=white, opacity_mask=<dark & faint>, padding=40)[
#       SquircleMask(align=center, bg=transparent_mesh)[LoadedImage]
#   ]
# The Square is only the editing preview; export crops to SquircleMask.
DESIGN_SIZE = 512  # SquircleMask inner size at the 512 reference
SQUIRCLE_PADDING = 40  # Square padding around the 512 SquircleMask
SQUIRCLE_OPACITY_MASK = 0.18  # further reduced opacity for the bleed area
SQUIRCLE_OVERFLOW_DARKEN = 0.45  # tint overflow darker so it reads as a ghost
SQUIRCLE_SQUARE_BG = (255, 255, 255, 255)
SQUIRCLE_SQUARE_BG_DARK = (22, 27, 29, 255)  # dark card surface (#161B1D)
LAST_PARAMS_PATH = EXPORT_DIR / '.last_params.json'

# Same frame set as zapicon's Windows export (max 256; ICO cannot hold 512).
ICO_SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256)
DEFAULT_SIZE = 512
MIN_SIZE = 64
MAX_SIZE = 512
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
    # scale is the LoadedImage scale in percent relative to the original image
    # pixels (100 = 1024 px image drawn at 1024 px). The app sets it on load
    # so the image's short side aligns with the SquircleMask.
    scale: float = 100.0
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
class SquircleLayout:
    canvas: int  # outer Square size (inner + 2 * padding)
    padding: int
    inner: int  # SquircleMask / exported artboard size


def squircle_layout(inner_size: int) -> SquircleLayout:
    """Layout for a SquircleMask `inner_size` (512 at the reference design)."""
    inner = max(1, int(inner_size))
    padding = round(inner * SQUIRCLE_PADDING / DESIGN_SIZE)
    canvas = inner + 2 * padding
    return SquircleLayout(canvas=canvas, padding=padding, inner=inner)


@dataclass
class ExportResult:
    path: Path
    sizes: tuple[int, ...]


@dataclass
class SavedParams:
    params: IconParams
    preset: str | None = None


def save_last_params(params: IconParams, preset: str | None = None) -> None:
    """Remembers the latest adjustments so they can be reloaded later."""
    try:
        EXPORT_DIR.mkdir(parents=True, exist_ok=True)
        payload = {'params': asdict(params), 'preset': preset}
        LAST_PARAMS_PATH.write_text(
            json.dumps(payload, indent=2), encoding='utf-8'
        )
    except OSError:
        pass


def load_last_params() -> SavedParams | None:
    """Loads the saved adjustments; returns None if missing or unreadable."""
    if not LAST_PARAMS_PATH.is_file():
        return None
    try:
        data = json.loads(LAST_PARAMS_PATH.read_text(encoding='utf-8'))
        raw = data.get('params') or {}
        defaults = IconParams()
        params = IconParams(
            x_offset=float(raw.get('x_offset', defaults.x_offset)),
            y_offset=float(raw.get('y_offset', defaults.y_offset)),
            scale=max(0.1, float(raw.get('scale', defaults.scale))),
            size=max(
                MIN_SIZE,
                min(MAX_SIZE, int(round(float(raw.get('size', defaults.size))))),
            ),
            brightness=float(raw.get('brightness', defaults.brightness)),
            contrast=float(raw.get('contrast', defaults.contrast)),
            saturation=float(raw.get('saturation', defaults.saturation)),
            hue=float(raw.get('hue', defaults.hue)),
            background=str(raw.get('background', defaults.background)),
        )
        preset = data.get('preset')
        if not isinstance(preset, str) or preset not in COLOR_PRESETS:
            preset = None
        return SavedParams(params=params, preset=preset)
    except Exception:  # noqa: BLE001 - corrupt file falls back to defaults
        return None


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
        with warnings.catch_warnings():
            # Third-party ICOs may contain non-standard high-res entries;
            # ignore Pillow's advisory warnings about them.
            warnings.simplefilter('ignore', UserWarning)
            with Image.open(source_path) as image:
                # Pillow picks the largest ICO frame itself.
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


def is_opaque_image(image: Image.Image) -> bool:
    """True when the image itself has no transparent pixels."""
    if 'A' not in image.getbands():
        return True
    return image.getchannel('A').getextrema()[0] >= 255


def covers_squircle(image: Image.Image, params: IconParams) -> bool:
    """Whether the transformed image fully covers the SquircleMask area.

    The squircle touches each side of its bounding square at the side midpoint,
    so for an axis-aligned image rectangle covering the squircle is equivalent
    to covering that inner square after applying ``params`` scale and offset.
    """
    inner = float(max(1, params.size))
    factor = max(0.001, float(params.scale) / 100.0)
    width = image.width * factor
    height = image.height * factor
    cx = inner / 2.0 + float(params.x_offset) / 100.0 * inner
    cy = inner / 2.0 + float(params.y_offset) / 100.0 * inner
    eps = 1e-6 * inner
    return (
        cx - width / 2.0 <= eps
        and cx + width / 2.0 >= inner - eps
        and cy - height / 2.0 <= eps
        and cy + height / 2.0 >= inner - eps
    )


# ----------------------------------------------------------------- render


def _scaled_image_layer(
    source: Image.Image, params: IconParams, canvas: int, inner: int
) -> Image.Image:
    """Places LoadedImage centered in a `canvas` square; offsets use `inner`."""
    adjusted = apply_color_adjustments(source, params)
    factor = max(0.001, float(params.scale) / 100.0)
    new_w = max(1, round(adjusted.width * factor))
    new_h = max(1, round(adjusted.height * factor))
    resized = adjusted.resize((new_w, new_h), Image.Resampling.LANCZOS)
    dx = round(
        canvas / 2
        - new_w / 2
        + (float(params.x_offset) / 100.0) * inner
    )
    dy = round(
        canvas / 2
        - new_h / 2
        + (float(params.y_offset) / 100.0) * inner
    )
    layer = Image.new('RGBA', (canvas, canvas), (0, 0, 0, 0))
    layer.paste(resized, (dx, dy))
    return layer


def render_editor(
    source: Image.Image,
    params: IconParams,
    *,
    inner_size: int | None = None,
    dark: bool = False,
) -> Image.Image:
    """Renders the full Square editor preview.

    The Square is opaque (white in light theme, dark surface in dark theme);
    overflow outside the SquircleMask is darkened and faded to a faint ghost.
    The inner SquircleMask keeps transparency.
    """
    inner = int(inner_size if inner_size is not None else params.size)
    inner = max(1, min(inner, 4096))
    layout = squircle_layout(inner)
    canvas_size = layout.canvas

    image_layer = _scaled_image_layer(
        source, params, canvas_size, layout.inner
    )
    inner_mask = squircle_mask(layout.inner, SQUIRCLE_EXPONENT)
    full_mask = Image.new('L', (canvas_size, canvas_size), 0)
    full_mask.paste(inner_mask, (layout.padding, layout.padding))
    outside = ImageChops.invert(full_mask)

    # Square area: opaque background plus a darker, very faint overflow ghost.
    square_bg_color = SQUIRCLE_SQUARE_BG_DARK if dark else SQUIRCLE_SQUARE_BG
    square_bg = Image.new('RGBA', (canvas_size, canvas_size), square_bg_color)
    ghost = ImageEnhance.Brightness(image_layer.convert('RGB')).enhance(
        SQUIRCLE_OVERFLOW_DARKEN
    ).convert('RGBA')
    ghost_alpha = ImageChops.multiply(
        image_layer.getchannel('A'), outside
    ).point(lambda a: round(a * SQUIRCLE_OPACITY_MASK))
    ghost.putalpha(ghost_alpha)
    canvas = Image.alpha_composite(square_bg, ghost)

    # SquircleMask view: transparent mesh, optional background, LoadedImage.
    background = parse_background(params.background)
    if background is None:
        artboard = image_layer
    else:
        artboard = Image.alpha_composite(
            Image.new('RGBA', (canvas_size, canvas_size), background),
            image_layer,
        )
    artboard = artboard.copy()
    artboard.putalpha(ImageChops.multiply(artboard.getchannel('A'), full_mask))
    return Image.composite(artboard, canvas, full_mask)


def render_icon(
    source: Image.Image,
    params: IconParams,
    *,
    inner_size: int | None = None,
) -> Image.Image:
    """Renders the exported SquircleMask view (cropped, transparent corners)."""
    inner = int(inner_size if inner_size is not None else params.size)
    inner = max(1, min(inner, 4096))
    image_layer = _scaled_image_layer(source, params, inner, inner)
    background = parse_background(params.background)
    if background is None:
        artboard = image_layer
    else:
        artboard = Image.alpha_composite(
            Image.new('RGBA', (inner, inner), background), image_layer
        )
    artboard = artboard.copy()
    mask = squircle_mask(inner, SQUIRCLE_EXPONENT)
    artboard.putalpha(ImageChops.multiply(artboard.getchannel('A'), mask))
    return artboard


# ----------------------------------------------------------------- preview

PREVIEW_MAX_SIDE = 1280


def prepare_preview_image(source: Image.Image) -> Image.Image:
    """Returns a preview-sized RGBA copy of `source` (aspect preserved)."""
    width, height = source.size
    longest = max(width, height)
    if longest <= PREVIEW_MAX_SIDE:
        return source.copy()
    scale = PREVIEW_MAX_SIDE / longest
    size = (max(1, round(width * scale)), max(1, round(height * scale)))
    return source.resize(size, Image.Resampling.LANCZOS)


def encode_preview_image(
    preview_image: Image.Image, params: IconParams
) -> bytes:
    """Encodes the color-adjusted preview image as PNG bytes for Flutter."""
    adjusted = apply_color_adjustments(preview_image, params)
    buffer = io.BytesIO()
    adjusted.save(buffer, format='PNG', compress_level=3)
    return buffer.getvalue()


def prepare_preview_assets(
    source: Image.Image, params: IconParams
) -> tuple[Image.Image, bytes]:
    preview_image = prepare_preview_image(source)
    return preview_image, encode_preview_image(preview_image, params)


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


def render_preview_png(
    source: Image.Image, params: IconParams, *, dark: bool = False
) -> bytes:
    inner = max(MIN_SIZE, min(int(params.size), MAX_SIZE))
    icon = render_editor(source, params, inner_size=inner, dark=dark)
    board = _checkerboard(icon.width).copy()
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
    # Export only the SquircleMask view (Square padding is discarded).
    master = render_icon(source, params, inner_size=master_size)
    sizes = tuple(s for s in ICO_SIZES if s <= master_size)
    if not sizes:
        sizes = (master_size,)
    tmp_path: Path | None = None
    try:
        # Write the whole ICO next to the destination and replace atomically so
        # folder watchers / shell thumbnailers (e.g. XyPlorer) never observe a
        # partially-written file and cache a generic icon for it.
        fd, tmp_name = tempfile.mkstemp(
            prefix=f'.{filename}.', suffix='.tmp', dir=directory
        )
        os.close(fd)
        tmp_path = Path(tmp_name)
        master.save(
            tmp_path,
            format='ICO',
            sizes=[(s, s) for s in sizes],
        )
        os.replace(tmp_path, target)
        tmp_path = None
    except Exception as exc:  # noqa: BLE001 - surface as user message
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
        raise ClipError(f'Cannot export ICO: {exc}') from exc
    return ExportResult(path=target, sizes=sizes)
