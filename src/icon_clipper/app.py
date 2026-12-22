"""Icon Clipper: turn any picture into a macOS-style rounded `.ico`."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

import marioflet as mf

from .clipper import COLOR_PRESETS
from .clipper import EXPORT_DIR
from .clipper import MAX_SIZE
from .clipper import MIN_SIZE
from .clipper import ClipError
from .clipper import IconParams
from .clipper import SourceImage
from .clipper import SQUIRCLE_EXPONENT
from .clipper import SQUIRCLE_OPACITY_MASK
from .clipper import SQUIRCLE_OVERFLOW_DARKEN
from .clipper import covers_squircle
from .clipper import encode_preview_image
from .clipper import export_ico
from .clipper import is_opaque_image
from .clipper import load_last_params
from .clipper import load_source_image
from .clipper import parse_background
from .clipper import prepare_preview_assets
from .clipper import resolve_export_filename
from .clipper import save_last_params
from .clipper import squircle_layout
from .widgets import ExportNameInput
from .widgets import pick_image_file

MUTED = mf.Colors.ON_SURFACE_VARIANT
GREEN = mf.Colors.GREEN_700

# key: (label, min, max, unit)
SLIDER_SPECS: dict[str, tuple[str, float, float, str]] = {
    'x_offset': ('X offset', -100, 100, '%'),
    'y_offset': ('Y offset', -100, 100, '%'),
    'scale': ('Scale', 1, 300, '%'),
    'size': ('Size', MIN_SIZE, MAX_SIZE, ' px'),
    'brightness': ('Brightness', 0, 200, '%'),
    'contrast': ('Contrast', 0, 200, '%'),
    'saturation': ('Saturation', 0, 200, '%'),
    'hue': ('Hue', -180, 180, '°'),
}

COLOR_KEYS = ('brightness', 'contrast', 'saturation', 'hue')


class IconClipper:
    def __init__(self, page: mf.Page) -> None:
        self.page = page
        self.source: SourceImage | None = None
        self.params = IconParams()
        self.busy = False
        self.result_kind = ''
        self._updating_controls = False
        self._path_rev = 0
        self._save_rev = 0
        self._stage_image_task_rev = 0
        self._stage_image_rev = 0
        self._stage_pulse_rev = 0
        self._stage_png_bytes = b''
        self._stage_base_image = None
        self.stage: mf.MaskedImageStage | None = None
        self.sliders: dict[str, mf.Slider] = {}
        self.value_labels: dict[str, mf.MonoText] = {}

        # Header
        self.info_text = mf.Text(
            'No image', size=mf.FONT_SIZE_XS, color=MUTED, max_lines=1
        )
        self.theme_button = mf.IconButton(
            key='header:theme',
            icon=mf.LucideIcons.MOON,
            variant=mf.ButtonVariant.GHOST,
            color=mf.Colors.PRIMARY,
            hover_color=mf.Colors.PRIMARY,
            tooltip='Toggle theme',
            on_click=lambda e: self.toggle_theme_mode(),
        )
        self.open_export_button = mf.IconButton(
            key='header:open-export',
            icon=mf.LucideIcons.FOLDER_OPEN,
            variant=mf.ButtonVariant.GHOST,
            color=mf.Colors.PRIMARY,
            hover_color=mf.Colors.PRIMARY,
            tooltip='Open export folder',
            on_click=lambda e: self.open_export_dir(),
        )
        self.reset_button = mf.IconButton(
            key='header:reset',
            icon=mf.LucideIcons.ROTATE_CCW,
            variant=mf.ButtonVariant.GHOST,
            color=mf.Colors.PRIMARY,
            hover_color=mf.Colors.PRIMARY,
            tooltip='Reset adjustments',
            on_click=lambda e: self.reset_adjustments(),
        )

        # Source picker
        self.path_field = mf.Input(
            key='source:path',
            value='',
            placeholder='Image path (.png, .icns, .ico, .jpg, .webp)',
            leading=mf.LucideIcons.IMAGE,
            expand=True,
            on_change=lambda e: self._on_path_changed(e.control.value),
            on_submit=lambda e: self.page.run_task(self._load_from_field),
        )
        self.browse_button = mf.Button(
            key='source:browse',
            content='Browse',
            leading=mf.LucideIcons.FOLDER_OPEN,
            variant=mf.ButtonVariant.OUTLINE,
            size=mf.ButtonSize.SM,
            on_click=lambda e: self.page.run_task(self.browse_image),
        )

        # Preview
        self.preview_placeholder = mf.Column(
            [
                mf.Icon(mf.LucideIcons.IMAGE, size=42, color=mf.Colors.OUTLINE),
                mf.Text(
                    'Drop an image here or choose one',
                    size=mf.FONT_SIZE_SM,
                    color=MUTED,
                ),
                mf.Text(
                    'PNG · ICNS · ICO · JPG · WebP',
                    size=mf.FONT_SIZE_XS,
                    color=MUTED,
                ),
            ],
            spacing=mf.SPACE_2,
            tight=True,
            horizontal_alignment=mf.CrossAxisAlignment.CENTER,
        )
        self.preview_box = mf.Container(
            key='preview:box',
            width=448,
            height=448,
            alignment=mf.Alignment.CENTER,
            bgcolor=mf.Colors.SURFACE_CONTAINER_HIGHEST,
            border_radius=0,
            border=mf.Border.all(1, mf.Colors.OUTLINE_VARIANT),
            content=self.preview_placeholder,
        )

        # Transform / color controls
        self.preset_select = mf.Select(
            key='param:preset',
            label='Preset',
            placeholder='Custom',
            value='original',
            options=[
                mf.SelectOption(value=key, text=item[0])
                for key, item in COLOR_PRESETS.items()
            ],
            on_change=lambda e: self._apply_preset(e.control.value),
        )
        self.background_field = mf.Input(
            key='param:background',
            value=self.params.background,
            label='Background',
            placeholder='transparent or #RRGGBB',
            description=(
                'Fill behind transparent pixels of the source image. '
                'Leave blank for transparency.'
            ),
            on_change=lambda e: self._on_background(e.control.value),
        )
        self.calibrate_button = mf.Button(
            key='param:calibrate',
            content='Calibrate',
            leading=mf.LucideIcons.FOCUS,
            variant=mf.ButtonVariant.GHOST,
            size=mf.ButtonSize.SM,
            tooltip=(
                'Center the working image and scale it up until it fills '
                'the SquircleMask'
            ),
            on_click=lambda e: self.calibrate_working_image(),
        )
        self.load_last_button = mf.Button(
            key='param:load-last',
            content='Load last',
            leading=mf.LucideIcons.HISTORY,
            variant=mf.ButtonVariant.GHOST,
            size=mf.ButtonSize.SM,
            tooltip='Load the parameters from the last adjustment',
            on_click=lambda e: self.load_last_parameters(),
        )
        self.controls_column = mf.Column(
            [
                mf.Row(
                    [
                        self._section_title('Transform'),
                        mf.Container(expand=True),
                        self.calibrate_button,
                        self.load_last_button,
                    ],
                    vertical_alignment=mf.CrossAxisAlignment.CENTER,
                ),
                self._make_slider('x_offset'),
                self._make_slider('y_offset'),
                self._make_slider('scale'),
                self._make_slider('size'),
                mf.Separator(thickness=mf.BORDER_WIDTH, margin=0),
                self._section_title('Color adjustments'),
                self.preset_select,
                self._make_slider('brightness'),
                self._make_slider('contrast'),
                self._make_slider('saturation'),
                self._make_slider('hue'),
                mf.Separator(thickness=mf.BORDER_WIDTH, margin=0),
                self._section_title('Background'),
                self.background_field,
            ],
            spacing=mf.SPACE_3,
            scroll=mf.ScrollMode.AUTO,
        )

        # Export section
        initial_output = EXPORT_DIR / resolve_export_filename('')
        self.export_name_input = ExportNameInput(
            on_change=lambda e: self._update_output_preview(),
            on_submit=lambda e: self.page.run_task(self.export_current),
        )
        self.output_text = mf.MonoText(
            str(initial_output),
            size=mf.FONT_SIZE_XS,
            color=MUTED,
            selectable=True,
            max_lines=2,
            overflow=mf.TextOverflow.ELLIPSIS,
        )
        self.export_button = mf.Button(
            key='export:run',
            content='Export ICO',
            leading=mf.LucideIcons.DOWNLOAD,
            expand=True,
            on_click=lambda e: self.page.run_task(self.export_current),
        )

        # Result bar
        self.result_icon = mf.Icon(
            mf.LucideIcons.INFO, size=14, color=MUTED
        )
        self.result_icon_box = mf.Container(
            width=18,
            height=18,
            alignment=mf.Alignment.CENTER,
            content=self.result_icon,
        )
        self.result_text = mf.Text(
            '',
            size=mf.FONT_SIZE_XS,
            selectable=True,
            color=MUTED,
            expand=True,
            max_lines=1,
            overflow=mf.TextOverflow.ELLIPSIS,
        )
        self.result_bar = mf.Container(
            visible=False,
            padding=mf.Padding.symmetric(
                horizontal=mf.SPACE_4, vertical=mf.SPACE_2
            ),
            bgcolor=mf.Colors.SURFACE_CONTAINER_HIGHEST,
            content=mf.Row(
                [self.result_icon_box, self.result_text],
                spacing=mf.SPACE_2,
                vertical_alignment=mf.CrossAxisAlignment.CENTER,
            ),
        )

    # ------------------------------------------------------------------- boot

    def boot(self) -> None:
        self.page.title = 'Icon Clipper'
        self.page.theme = mf.PageTheme(
            color_scheme_seed=mf.LIGHT_COLORS.primary,
            font_family=mf.ui_font() or None,
            use_material3=True,
        )
        self.page.dark_theme = mf.PageTheme(
            color_scheme_seed=mf.DARK_COLORS.primary,
            font_family=mf.ui_font() or None,
            use_material3=True,
        )
        self.page.theme_mode = mf.ThemeMode.LIGHT
        self.page.padding = 0
        self.page.spacing = 0
        self.page.add(
            mf.ShadcnTheme(
                expand=True,
                content=mf.Column(
                    [
                        self._header(),
                        self._source_bar(),
                        self._body(),
                        self.result_bar,
                    ],
                    spacing=0,
                    horizontal_alignment=mf.CrossAxisAlignment.STRETCH,
                ),
            )
        )
        self.page.update()

    # ----------------------------------------------------------------- chrome

    @staticmethod
    def _section_title(text: str) -> mf.Text:
        return mf.Text(
            text.upper(),
            size=mf.FONT_SIZE_XS2,
            weight=mf.FontWeight.BOLD,
            color=MUTED,
        )

    def _theme_primary(self) -> str:
        """Shadcn theme primary, matching buttons instead of M3 tonal primary."""
        if self.page.theme_mode == mf.ThemeMode.DARK:
            return mf.DARK_COLORS.primary
        return mf.LIGHT_COLORS.primary

    def _apply_slider_theme_colors(self) -> None:
        primary = self._theme_primary()
        for slider in self.sliders.values():
            slider.thumb_color = primary
            slider.active_track_color = primary
            slider.update()

    def toggle_theme_mode(self) -> None:
        dark = self.page.theme_mode == mf.ThemeMode.DARK
        self.page.theme_mode = (
            mf.ThemeMode.LIGHT if dark else mf.ThemeMode.DARK
        )
        self.theme_button.icon = (
            mf.LucideIcons.MOON if dark else mf.LucideIcons.SUN
        )
        self.page.update()
        self._apply_slider_theme_colors()
        self._sync_stage_props()

    def _save_last_params(self) -> None:
        save_last_params(self.params, self.preset_select.value)

    def _schedule_save_params(self) -> None:
        self._save_rev += 1
        rev = self._save_rev
        self.page.run_task(self._debounced_save_params, rev)

    async def _debounced_save_params(self, rev: int) -> None:
        await asyncio.sleep(0.25)
        if rev == self._save_rev:
            self._save_last_params()

    def load_last_parameters(self) -> None:
        saved = load_last_params()
        if saved is None:
            self.set_result('No saved parameters yet.', 'info')
            return
        self.params = saved.params
        self._apply_params_to_controls(preset=saved.preset)
        self._sync_stage_props(pulse=True)
        self._request_stage_image()
        self.set_result('Loaded last parameters.', 'info')

    def calibrate_working_image(self) -> None:
        if self.source is None or self._stage_base_image is None:
            self.set_result('Choose an image first.', 'error')
            return
        if not is_opaque_image(self.source.image):
            self.set_result(
                'Calibration skipped: the image has transparent pixels.',
                'info',
            )
            return
        if covers_squircle(self.source.image, self.params):
            self.set_result(
                'The working image already covers the SquircleMask.', 'info'
            )
            return
        # Step 1: center the working image on the SquircleMask.
        self.params.x_offset = 0.0
        self.params.y_offset = 0.0
        scaled = False
        # Step 2: still not covering after centering -> scale up until it fits.
        if not covers_squircle(self.source.image, self.params):
            self.params.scale = self._auto_fit_scale()
            scaled = True
        self._apply_params_to_controls(preset=self.preset_select.value)
        self._sync_stage_props(pulse=True)
        self._save_last_params()
        self.set_result(
            'Calibrated: scaled and centered the working image.'
            if scaled
            else 'Calibrated: centered the working image.',
            'ok',
        )

    def _make_slider(self, key: str) -> mf.Control:
        label, min_v, max_v, _ = SLIDER_SPECS[key]
        initial = getattr(self.params, key)
        value_label = mf.MonoText(
            self._format_value(key, initial),
            size=mf.FONT_SIZE_XS,
            color=MUTED,
        )
        self.value_labels[key] = value_label
        primary = self._theme_primary()
        slider = mf.Slider(
            key=f'param:{key}',
            value=initial,
            min=min_v,
            max=max_v,
            thumb_color=primary,
            active_track_color=primary,
            inactive_track_color=mf.Colors.OUTLINE_VARIANT,
            on_change=lambda e, key=key: self._on_slider(
                key, e.control.value
            ),
        )
        self.sliders[key] = slider
        return mf.Column(
            [
                mf.Row(
                    [
                        mf.Text(label, size=mf.FONT_SIZE_XS),
                        mf.Container(expand=True),
                        value_label,
                    ],
                    spacing=mf.SPACE_2,
                ),
                mf.Container(
                    padding=mf.Padding.symmetric(horizontal=mf.SPACE_1),
                    content=slider,
                ),
            ],
            spacing=2,
            tight=True,
        )

    def _header(self) -> mf.Control:
        return mf.Container(
            padding=mf.Padding.only(
                left=mf.SPACE_4,
                top=mf.SPACE_3,
                right=mf.SPACE_3,
                bottom=mf.SPACE_3,
            ),
            border=mf.Border.only(
                bottom=mf.BorderSide(1, mf.Colors.OUTLINE_VARIANT)
            ),
            content=mf.Row(
                [
                    mf.Icon(
                        mf.LucideIcons.SCISSORS,
                        size=mf.ICON_SIZE_MD,
                        color=mf.Colors.PRIMARY,
                    ),
                    mf.Text(
                        'Icon Clipper',
                        size=mf.FONT_SIZE_MD,
                        weight=mf.FontWeight.BOLD,
                    ),
                    self.info_text,
                    mf.Container(expand=True),
                    self.theme_button,
                    self.open_export_button,
                    self.reset_button,
                ],
                spacing=mf.SPACE_2,
            ),
        )

    def _source_bar(self) -> mf.Control:
        return mf.Container(
            padding=mf.Padding.symmetric(
                horizontal=mf.SPACE_4, vertical=mf.SPACE_2
            ),
            border=mf.Border.only(
                bottom=mf.BorderSide(1, mf.Colors.OUTLINE_VARIANT)
            ),
            content=mf.Row(
                [self.path_field, self.browse_button],
                spacing=mf.SPACE_2,
                vertical_alignment=mf.CrossAxisAlignment.CENTER,
            ),
        )

    def _body(self) -> mf.Control:
        left = mf.FileDropZone(
            key='workbench',
            expand=True,
            accept='.png,.icns,.ico,.jpg,.jpeg,.webp',
            multiple=False,
            on_drop=self._on_workbench_drop,
            content=mf.Container(
                padding=mf.Padding.only(
                    left=mf.SPACE_5,
                    top=mf.SPACE_4,
                    right=mf.SPACE_5,
                    bottom=mf.SPACE_4,
                ),
                content=mf.Column(
                    [
                        mf.Row(
                            [
                                mf.Text(
                                    'Icon Workbench',
                                    size=mf.FONT_SIZE_SM,
                                    weight=mf.FontWeight.BOLD,
                                ),
                                mf.Container(expand=True),
                                mf.Text(
                                    'SquircleMask 512 base · padding 40 · '
                                    'drag / wheel to transform',
                                    size=mf.FONT_SIZE_XS,
                                    color=MUTED,
                                ),
                            ]
                        ),
                        mf.Container(
                            expand=True,
                            alignment=mf.Alignment.CENTER,
                            content=self.preview_box,
                        ),
                        mf.Text(
                            'Drop an image anywhere here to load it. Drag the '
                            'image to move, scroll to zoom; the clipped area '
                            'shows only while adjusting. Export crops to the '
                            'SquircleMask view.',
                            size=mf.FONT_SIZE_XS,
                            color=MUTED,
                        ),
                    ],
                    spacing=mf.SPACE_3,
                    expand=True,
                    horizontal_alignment=mf.CrossAxisAlignment.STRETCH,
                ),
            ),
        )

        export_section = mf.Container(
            padding=mf.Padding.only(
                left=mf.SPACE_4,
                top=mf.SPACE_3,
                right=mf.SPACE_4,
                bottom=mf.SPACE_3,
            ),
            content=mf.Column(
                [
                    self.export_name_input,
                    self.output_text,
                    mf.Row([self.export_button], spacing=0),
                ],
                spacing=mf.SPACE_2,
                tight=True,
            ),
        )

        right = mf.Container(
            width=480,
            content=mf.Column(
                [
                    mf.Container(
                        expand=True,
                        padding=mf.Padding.only(
                            left=mf.SPACE_4,
                            top=mf.SPACE_4,
                            right=mf.SPACE_4,
                            bottom=mf.SPACE_3,
                        ),
                        content=self.controls_column,
                    ),
                    mf.Separator(thickness=mf.BORDER_WIDTH, margin=0),
                    export_section,
                ],
                spacing=0,
                expand=True,
            ),
        )

        return mf.Container(
            expand=True,
            content=mf.Row(
                [
                    left,
                    mf.Container(
                        width=1, bgcolor=mf.Colors.OUTLINE_VARIANT
                    ),
                    right,
                ],
                spacing=0,
                expand=True,
                vertical_alignment=mf.CrossAxisAlignment.STRETCH,
            ),
        )

    # --------------------------------------------------------------- controls

    @staticmethod
    def _format_value(key: str, value) -> str:
        unit = SLIDER_SPECS[key][3]
        if key == 'scale':
            return f'{float(value):.0f}{unit}'
        return f'{int(round(value))}{unit}'

    def _auto_fit_scale(self, canvas_size: int | None = None) -> float:
        """Scale (%) that aligns LoadedImage's short side to SquircleMask."""
        if self.source is None:
            return 100.0
        size = self.params.size if canvas_size is None else canvas_size
        inner = squircle_layout(size).inner
        short_side = max(1, min(self.source.width, self.source.height))
        return inner / short_side * 100.0

    def _sync_scale_control(self) -> None:
        slider = self.sliders.get('scale')
        label = self.value_labels.get('scale')
        if slider is None:
            return
        auto = self._auto_fit_scale()
        lo = max(1.0, round(auto * 0.1, 2))
        hi = max(300.0, round(auto * 3.0, 2))
        value = max(lo, min(hi, float(self.params.scale)))
        self.params.scale = value
        self._updating_controls = True
        try:
            slider.min = lo
            slider.max = hi
            slider.value = value
            if label is not None:
                label.value = self._format_value('scale', value)
                label.update()
            slider.update()
        finally:
            self._updating_controls = False

    def _on_slider(self, key: str, value) -> None:
        if self._updating_controls:
            return
        if key in ('x_offset', 'y_offset'):
            number = round(float(value), 2)
            setattr(self.params, key, number)
            label = self.value_labels.get(key)
            if label is not None:
                label.value = self._format_value(key, number)
                label.update()
            self._sync_stage_props(pulse=True)
            self._save_last_params()
            return
        if key == 'scale':
            self.params.scale = round(float(value), 2)
            label = self.value_labels.get('scale')
            if label is not None:
                label.value = self._format_value('scale', self.params.scale)
                label.update()
            self._sync_stage_props(pulse=True)
            self._save_last_params()
            return
        if key == 'size':
            new_size = max(
                MIN_SIZE,
                min(MAX_SIZE, int(round(float(value) / 16.0) * 16)),
            )
            old_size = self.params.size
            if new_size == old_size:
                return
            if self.source is not None:
                old_inner = squircle_layout(old_size).inner
                new_inner = squircle_layout(new_size).inner
                self.params.scale *= new_inner / old_inner
            self.params.size = new_size
            label = self.value_labels.get('size')
            if label is not None:
                label.value = self._format_value('size', new_size)
                label.update()
            self._sync_scale_control()
            self._sync_stage_props(pulse=True)
            self._save_last_params()
            return
        number = int(round(value))
        setattr(self.params, key, number)
        label = self.value_labels.get(key)
        if label is not None:
            label.value = self._format_value(key, number)
            label.update()
        if key in COLOR_KEYS and self.preset_select.value is not None:
            self.preset_select.value = None
            self.preset_select.update()
        self._sync_stage_props(pulse=True)
        if key in COLOR_KEYS:
            self._request_stage_image()
        self._save_last_params()

    def _apply_preset(self, key: str | None) -> None:
        if not key:
            return
        entry = COLOR_PRESETS.get(key)
        if entry is None:
            return
        _, brightness, contrast, saturation, hue = entry
        values = {
            'brightness': brightness,
            'contrast': contrast,
            'saturation': saturation,
            'hue': hue,
        }
        self._updating_controls = True
        try:
            for attr, value in values.items():
                setattr(self.params, attr, value)
                slider = self.sliders[attr]
                slider.value = value
                slider.update()
                label = self.value_labels[attr]
                label.value = self._format_value(attr, value)
                label.update()
            self.preset_select.value = key
            self.preset_select.update()
        finally:
            self._updating_controls = False
        self._sync_stage_props(pulse=True)
        self._request_stage_image()
        self._save_last_params()

    def _on_background(self, value: str) -> None:
        self.params.background = value
        self._sync_stage_props(pulse=True)
        self._save_last_params()

    def _apply_params_to_controls(self, preset: str | None) -> None:
        self._updating_controls = True
        try:
            for key, slider in self.sliders.items():
                if key == 'scale':
                    continue
                value = getattr(self.params, key)
                slider.value = value
                slider.update()
                label = self.value_labels[key]
                label.value = self._format_value(key, value)
                label.update()
            self.background_field.value = self.params.background
            self.background_field.update()
            self.preset_select.value = preset
            self.preset_select.update()
        finally:
            self._updating_controls = False
        self._sync_scale_control()

    def reset_adjustments(self) -> None:
        self.params = IconParams()
        self.params.scale = self._auto_fit_scale()
        self._apply_params_to_controls(preset='original')
        self._sync_stage_props(pulse=True)
        self._request_stage_image()

    # ------------------------------------------------------------------ source

    def _normalised_path(self) -> str:
        raw = (self.path_field.value or '').strip()
        if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in '"\'':
            raw = raw[1:-1].strip()
        return raw

    def _on_path_changed(self, value: str) -> None:
        self._path_rev += 1
        rev = self._path_rev
        self.page.run_task(self._debounced_path_load, rev)

    async def _debounced_path_load(self, rev: int) -> None:
        await asyncio.sleep(0.35)
        if rev != self._path_rev:
            return
        raw = self._normalised_path()
        if not raw:
            return
        candidate = Path(raw).expanduser()
        if self.source is not None and candidate == self.source.path:
            return
        if candidate.is_file():
            await self._load_source_async(raw)

    async def _load_from_field(self) -> None:
        raw = self._normalised_path()
        if not raw:
            self.set_result('Enter an image path or click Browse.', 'error')
            return
        await self._load_source_async(raw)

    async def browse_image(self) -> None:
        initial = ''
        current = self._normalised_path()
        if current:
            parent = Path(current).expanduser().parent
            if parent.is_dir():
                initial = str(parent)
        picked = await asyncio.to_thread(pick_image_file, initial)
        if not picked:
            return
        self.path_field.value = picked
        self.path_field.update()
        await self._load_source_async(picked)

    def _on_workbench_drop(self, e) -> None:
        files = getattr(e, 'files', None) or []
        if not files:
            return
        path = files[0]
        self.path_field.value = path
        self.path_field.update()
        self.page.run_task(self._load_source_async, path)

    async def _load_source_async(self, raw_path: str) -> None:
        self._path_rev += 1
        self.set_result(f'Loading {Path(raw_path).name} …', 'info')
        try:
            source = await asyncio.to_thread(load_source_image, raw_path)
        except ClipError as exc:
            self.set_result(str(exc), 'error')
            return
        except Exception as exc:  # noqa: BLE001 - shown to the user
            self.set_result(f'Cannot load image: {exc}', 'error')
            return
        self.source = source
        self.params = IconParams()
        self.params.scale = self._auto_fit_scale()
        try:
            base_image, png = await asyncio.to_thread(
                prepare_preview_assets, source.image, self.params
            )
        except Exception as exc:  # noqa: BLE001 - shown to the user
            self.set_result(f'Cannot prepare preview: {exc}', 'error')
            return
        self._stage_base_image = base_image
        self._stage_png_bytes = png
        self._stage_image_rev += 1
        self._apply_params_to_controls(preset='original')
        self._build_stage()
        self.info_text.value = (
            f'{source.path.name} · {source.format} '
            f'{source.width}×{source.height}'
        )
        self.info_text.update()
        if self.path_field.value != str(source.path):
            self.path_field.value = str(source.path)
            self.path_field.update()
        self.clear_result()

    # ----------------------------------------------------------------- preview

    def _stage_square_bgcolor(self) -> str:
        if self.page.theme_mode == mf.ThemeMode.DARK:
            return '#161B1D'
        return '#FFFFFF'

    def _stage_padding_ratio(self) -> float:
        layout = squircle_layout(self.params.size)
        return layout.padding / layout.canvas

    def _stage_mask_settings(self) -> tuple[str | None, bool, str | None]:
        try:
            bg = parse_background(self.params.background)
        except ClipError as exc:
            return None, True, str(exc)
        if bg is None:
            return None, True, None
        return '#%02X%02X%02X' % bg[:3], False, None

    def _stage_scale(self) -> float:
        auto = self._auto_fit_scale()
        if auto <= 0:
            return 1.0
        return float(self.params.scale) / auto

    def _stage_scale_bounds(self) -> tuple[float, float]:
        auto = self._auto_fit_scale()
        lo = max(1.0, round(auto * 0.1, 2))
        hi = max(300.0, round(auto * 3.0, 2))
        if auto <= 0:
            return 0.1, 10.0
        return lo / auto, hi / auto

    def _create_stage(self) -> mf.MaskedImageStage:
        mask_bg, checkerboard, _ = self._stage_mask_settings()
        min_scale, max_scale = self._stage_scale_bounds()
        return mf.MaskedImageStage(
            key='workbench:stage',
            src=self._stage_png_bytes,
            revision=self._stage_image_rev,
            width=448,
            height=448,
            padding_ratio=self._stage_padding_ratio(),
            square_bgcolor=self._stage_square_bgcolor(),
            mask_bgcolor=mask_bg,
            checkerboard=checkerboard,
            shape='squircle',
            exponent=SQUIRCLE_EXPONENT,
            fit='cover',
            zoom=self._stage_scale(),
            offset_x=float(self.params.x_offset) / 100.0,
            offset_y=float(self.params.y_offset) / 100.0,
            min_zoom=min_scale,
            max_zoom=max_scale,
            interactive=True,
            wheel_zoom=True,
            pan_enabled=True,
            zoom_anchor='cursor',
            consume_scroll=True,
            reveal_mode='interaction',
            reveal_hold_ms=250,
            overflow_opacity=SQUIRCLE_OPACITY_MASK,
            overflow_darken=SQUIRCLE_OVERFLOW_DARKEN,
            on_transform_change=self._on_stage_transform,
            on_interaction_end=self._on_stage_interaction_end,
        )

    def _build_stage(self) -> None:
        self.stage = self._create_stage()
        self.preview_box.content = self.stage
        self.preview_box.update()

    def _sync_stage_props(self, *, pulse: bool = False) -> None:
        stage = self.stage
        if stage is None or self.source is None:
            return
        mask_bg, checkerboard, error = self._stage_mask_settings()
        if error is not None:
            self.set_result(error, 'error')
        elif self.result_kind == 'error' and not self.busy:
            self.clear_result()
        min_scale, max_scale = self._stage_scale_bounds()
        scale = max(min_scale, min(max_scale, self._stage_scale()))
        stage.padding_ratio = self._stage_padding_ratio()
        stage.square_bgcolor = self._stage_square_bgcolor()
        stage.mask_bgcolor = mask_bg
        stage.checkerboard = checkerboard
        stage.exponent = SQUIRCLE_EXPONENT
        stage.zoom = scale
        stage.offset_x = float(self.params.x_offset) / 100.0
        stage.offset_y = float(self.params.y_offset) / 100.0
        stage.min_zoom = min_scale
        stage.max_zoom = max_scale
        if pulse:
            self._stage_pulse_rev += 1
            stage.reveal_pulse = self._stage_pulse_rev
        stage.update()

    def _request_stage_image(self) -> None:
        if self.source is None or self._stage_base_image is None:
            return
        self._stage_image_task_rev += 1
        rev = self._stage_image_task_rev
        self.page.run_task(self._stage_image_task, rev)

    async def _stage_image_task(self, rev: int) -> None:
        await asyncio.sleep(0.04)
        if rev != self._stage_image_task_rev or self._stage_base_image is None:
            return
        base = self._stage_base_image
        params = IconParams(**vars(self.params))
        try:
            png = await asyncio.to_thread(encode_preview_image, base, params)
        except Exception as exc:  # noqa: BLE001 - shown to the user
            if rev == self._stage_image_task_rev:
                self.set_result(f'Preview failed: {exc}', 'error')
            return
        if rev != self._stage_image_task_rev:
            return
        self._stage_png_bytes = png
        self._stage_image_rev += 1
        stage = self.stage
        if stage is not None:
            stage.src = png
            stage.revision = self._stage_image_rev
            stage.update()
        if self.result_kind == 'error' and not self.busy:
            self.clear_result()

    def _on_stage_transform(self, e) -> None:
        auto = self._auto_fit_scale()
        if auto <= 0:
            return
        x_pct = max(-100.0, min(100.0, float(e.offset_x) * 100.0))
        y_pct = max(-100.0, min(100.0, float(e.offset_y) * 100.0))
        self.params.x_offset = x_pct
        self.params.y_offset = y_pct
        self.params.scale = float(e.scale) * auto
        self._updating_controls = True
        try:
            for key, value in (
                ('x_offset', self.params.x_offset),
                ('y_offset', self.params.y_offset),
            ):
                slider = self.sliders[key]
                slider.value = value
                slider.update()
                label = self.value_labels[key]
                label.value = self._format_value(key, value)
                label.update()
        finally:
            self._updating_controls = False
        self._sync_scale_control()
        # Keep the stage's own props in step with the gesture so that later
        # external updates (for example Calibrate restoring an older value)
        # are still sent to and applied by the client.
        self._sync_stage_props()
        self._schedule_save_params()

    def _on_stage_interaction_end(self, e) -> None:
        self._sync_stage_props()
        self._save_last_params()

    # ------------------------------------------------------------------ export

    def _update_output_preview(self) -> None:
        name = resolve_export_filename(self.export_name_input.value or '')
        self.output_text.value = str(EXPORT_DIR / name)
        self.output_text.update()

    async def export_current(self) -> None:
        if self.busy:
            return
        if self.source is None:
            self.set_result('Choose an image first.', 'error')
            return
        self.busy = True
        self.export_button.disabled = True
        self.export_button.update()
        self.set_result('Rendering and exporting …', 'info')
        source = self.source
        params = IconParams(**vars(self.params))
        template = self.export_name_input.value or ''
        try:
            result = await asyncio.to_thread(
                export_ico, source.image, params, template
            )
        except ClipError as exc:
            self.set_result(str(exc), 'error')
        except Exception as exc:  # noqa: BLE001 - shown to the user
            self.set_result(f'Export failed: {exc}', 'error')
        else:
            sizes = ', '.join(str(size) for size in result.sizes)
            self._save_last_params()
            self.set_result(
                f'Exported {result.path.name} · {sizes} px', 'ok'
            )
            self._update_output_preview()
        finally:
            self.busy = False
            self.export_button.disabled = False
            self.export_button.update()

    def open_export_dir(self) -> None:
        try:
            EXPORT_DIR.mkdir(parents=True, exist_ok=True)
            os.startfile(str(EXPORT_DIR))
        except OSError as exc:
            self.set_result(f'Cannot open export folder: {exc}', 'error')

    # ------------------------------------------------------------------ result

    def set_result(self, text: str, kind: str = 'info') -> None:
        self.result_kind = kind if text else ''
        color = {
            'ok': GREEN,
            'error': mf.Colors.ERROR,
            'info': MUTED,
        }.get(kind, MUTED)
        icon = {
            'ok': mf.LucideIcons.CHECK,
            'error': mf.LucideIcons.CIRCLE_ALERT,
        }.get(kind, mf.LucideIcons.INFO)
        self.result_text.value = text
        self.result_text.color = color
        self.result_icon.icon = icon
        self.result_icon.color = color
        self.result_bar.visible = bool(text)
        try:
            self.result_text.update()
            self.result_icon.update()
            self.result_bar.update()
        except RuntimeError:
            pass

    def clear_result(self) -> None:
        self.set_result('', 'info')


def main(page: mf.Page) -> None:
    IconClipper(page).boot()


if __name__ == '__main__':
    mf.configure_window(
        width=1180,
        height=860,
        min_width=960,
        min_height=640,
        center=True,
    )
    mf.run(main)
