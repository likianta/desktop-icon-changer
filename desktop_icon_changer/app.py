"""Desktop Icon Changer: give any desktop shortcut a better icon.

Lists the shortcuts on `%USERPROFILE%\\Desktop` and `C:\\Users\\Public\\Desktop`,
shows what each icon currently points at, and rewrites the `IconLocation` of the
selected shortcut to an `.ico` file of your choice. Every change is backed up
first, so the last edit can be undone from the same panel.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

import flet as ft
import flet_shadcn_ui as shad
from marioflet.shadcn_componets_extension import ShadcnTheme
from marioflet.shadcn_componets_extension import SquircleContainer

from .dialogs import ElevationDialog
from .dialogs import PreviewGalleryDialog
from .icons import ensure_icons
from .icons import ico_preview_png
from .paths import AppPaths
from .shortcuts import SCOPE_PUBLIC
from .shortcuts import SCOPE_USER
from .shortcuts import ActionResult
from .shortcuts import Backup
from .shortcuts import Shortcut
from .shortcuts import all_backups
from .shortcuts import apply_icon
from .shortcuts import needs_elevation
from .shortcuts import parse_icon_location
from .shortcuts import pick_ico_file
from .shortcuts import refresh_icon_cache
from .shortcuts import repair_elevation
from .shortcuts import restore_latest
from .shortcuts import scan_desktops

MUTED = ft.Colors.ON_SURFACE_VARIANT
GREEN = ft.Colors.GREEN_700
AMBER = ft.Colors.AMBER_800
MONO = 'Consolas'

PRIMARY_LIGHT = '#0969da'
PRIMARY_DARK = '#4493f8'
ON_PRIMARY_LIGHT = '#FFFFFF'
ON_PRIMARY_DARK = '#0D1117'
RADIUS_MD = 10
RADIUS_LG = 16

KIND_LABEL = {
    'target': 'own icon',
    'ico': 'custom',
    'resource': 'resource',
    'missing': 'icon missing',
    'default': 'default',
}
KIND_COLOR = {
    'target': ft.Colors.PRIMARY,
    'ico': ft.Colors.TERTIARY,
    'resource': ft.Colors.SECONDARY,
    'missing': AMBER,
    'default': MUTED,
}
STATE_LABEL = {
    'dead': 'dead link',
    'broken-icon': 'icon missing',
    'special': 'no file target',
    'error': 'read error',
}
STATE_COLOR = {
    'ok': GREEN,
    'dead': ft.Colors.ERROR,
    'broken-icon': AMBER,
    'special': MUTED,
    'error': ft.Colors.ERROR,
}


def _chip(text: str, color: str) -> ft.Control:
    return shad.Badge(
        text,
        variant=shad.BadgeVariant.OUTLINE,
        bgcolor=ft.Colors.with_opacity(0.12, color),
        color=color,
    )


def _same_icon(left: str, right: str) -> bool:
    left_path, left_index = parse_icon_location(left)
    right_path, right_index = parse_icon_location(right)
    return (
        left_path.lower() == right_path.lower()
        and left_index == right_index
    )


class DesktopIconChanger:
    def __init__(self, page: ft.Page, paths: AppPaths) -> None:
        self.page = page
        self.paths = paths
        self.shortcuts: list[Shortcut] = []
        self.backups: list[Backup] = []
        self.selected: str = ''
        self.scan_error = ''
        self.scanning = False
        self.busy = False
        self.icon_images: dict[str, bytes] = {}
        self._new_preview_cache: dict[tuple[str, int], bytes | None] = {}

        # Header
        self.count_text = ft.Text('', size=11.5, color=MUTED)
        self.scan_button = shad.IconButton(
            key='header:scan',
            icon=shad.LucideIcons.REFRESH_CW,
            variant=shad.ButtonVariant.GHOST,
            color=ft.Colors.PRIMARY,
            hover_color=ft.Colors.PRIMARY,
            tooltip='Re-read both desktop folders',
            on_click=lambda e: self.page.run_task(self.scan),
        )
        self.cache_button = shad.IconButton(
            key='header:refresh-icons',
            icon=shad.LucideIcons.SPARKLES,
            variant=shad.ButtonVariant.GHOST,
            color=ft.Colors.PRIMARY,
            hover_color=ft.Colors.PRIMARY,
            tooltip='ie4uinit.exe -show',
            on_click=lambda e: self.refresh_cache(),
        )
        self.repair_button = shad.IconButton(
            key='header:repair-elevation',
            icon=shad.LucideIcons.SHIELD,
            variant=shad.ButtonVariant.GHOST,
            color=ft.Colors.PRIMARY,
            hover_color=ft.Colors.PRIMARY,
            tooltip='Reset inherited ACLs on shortcuts that require elevation',
            on_click=lambda e: self.request_repair_elevation(),
        )
        self.gallery_button = shad.IconButton(
            key='header:gallery',
            icon=shad.LucideIcons.LAYOUT_GRID,
            variant=shad.ButtonVariant.GHOST,
            color=ft.Colors.PRIMARY,
            hover_color=ft.Colors.PRIMARY,
            tooltip='Preview all shortcut icons',
            on_click=lambda e: self.open_gallery(),
        )
        self.data_button = shad.IconButton(
            key='header:open-data',
            icon=shad.LucideIcons.FOLDER_OPEN,
            variant=shad.ButtonVariant.GHOST,
            color=ft.Colors.PRIMARY,
            hover_color=ft.Colors.PRIMARY,
            tooltip=str(self.paths.data_dir),
            on_click=lambda e: self.open_data_dir(),
        )
        self.theme_button = shad.IconButton(
            key='header:theme',
            icon=shad.LucideIcons.MOON,
            variant=shad.ButtonVariant.GHOST,
            color=ft.Colors.PRIMARY,
            hover_color=ft.Colors.PRIMARY,
            tooltip='Toggle light/dark theme',
            on_click=self.toggle_theme_mode,
        )

        # Banner + list
        self.banner_text = ft.Text(
            '',
            size=11,
            color=ft.Colors.ON_ERROR_CONTAINER,
            expand=True,
            max_lines=2,
            overflow=ft.TextOverflow.ELLIPSIS,
        )
        self.banner = ft.Container(
            visible=False,
            bgcolor=ft.Colors.ERROR_CONTAINER,
            padding=ft.Padding.symmetric(horizontal=16, vertical=8),
            content=ft.Row(
                [
                    ft.Icon(
                        ft.Icons.ERROR_OUTLINE,
                        size=16,
                        color=ft.Colors.ON_ERROR_CONTAINER,
                    ),
                    self.banner_text,
                ],
                spacing=8,
            ),
        )
        self.filter_field = shad.Input(
            key='filter:name',
            placeholder='Filter by name, target or icon path',
            leading=shad.LucideIcons.SEARCH,
            on_change=lambda e: self.apply_filter(),
        )
        self.list_view = ft.ListView(
            expand=True,
            spacing=8,
            padding=ft.Padding.symmetric(horizontal=1),
        )
        self.scan_progress = ft.ProgressRing(
            width=18, height=18, stroke_width=2
        )
        self.list_placeholder = ft.Row(
            [
                self.scan_progress,
                ft.Text('Scanning the desktops…', size=12, color=MUTED),
            ],
            spacing=8,
        )

        # Details (created once, values pushed by render_details)
        self.detail_title = ft.Text('', size=18, weight=ft.FontWeight.BOLD)
        self.detail_scope = ft.Container(visible=False)
        self.detail_chips = ft.Row(spacing=6, wrap=True)
        self.detail_lnk = self._meta_value()
        self.detail_target = self._meta_value()
        self.detail_args = self._meta_value()
        self.detail_workdir = self._meta_value()
        self.detail_icon = self._meta_value()
        self.detail_backup = self._meta_value()

        self.origin_preview = ft.Container(
            key='icon:current-preview',
            width=256,
            height=256,
            border_radius=RADIUS_MD,
            bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            alignment=ft.Alignment.CENTER,
            content=self._preview_placeholder(),
        )
        self.new_preview = ft.Container(
            key='icon:new-preview',
            width=256,
            height=256,
            border_radius=RADIUS_MD,
            bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
            border=ft.Border.all(2, ft.Colors.PRIMARY),
            alignment=ft.Alignment.CENTER,
            on_click=lambda e: self.page.run_task(self.browse_icon),
            content=self._preview_placeholder(
                ft.Icons.ADD_PHOTO_ALTERNATE_OUTLINED,
                'Click to choose an .ico file',
            ),
        )
        self.template_button = shad.Button(
            key='icon:template',
            content='Use template',
            leading=shad.LucideIcons.IMAGE,
            variant=shad.ButtonVariant.GHOST,
            size=shad.ButtonSize.SM,
            on_click=lambda e: self.use_template_icon(),
        )
        self.icon_field = shad.Input(
            key='icon:path',
            placeholder=r'New icon (.ico) path, e.g. C:\path\to\icon.ico',
            leading=shad.LucideIcons.FILE_IMAGE,
            on_change=lambda e: self.refresh_new_preview(),
        )
        self.apply_button = shad.Button(
            key='action:apply',
            content='Apply icon',
            leading=shad.LucideIcons.CHECK,
            size=shad.ButtonSize.SM,
            on_click=lambda e: self.request_apply(),
        )
        self.restore_button = shad.Button(
            key='action:restore',
            content='Restore backup',
            leading=shad.LucideIcons.ROTATE_CCW,
            variant=shad.ButtonVariant.OUTLINE,
            size=shad.ButtonSize.SM,
            on_click=lambda e: self.request_restore(),
        )
        self.result_text = ft.Text(
            '',
            size=11.5,
            selectable=True,
            color=MUTED,
            expand=True,
            max_lines=1,
            overflow=ft.TextOverflow.ELLIPSIS,
        )
        self.result_bar = ft.Container(
            visible=False,
            padding=ft.Padding.symmetric(horizontal=16, vertical=7),
            bgcolor=ft.Colors.SURFACE_CONTAINER_HIGHEST,
            content=ft.Row(
                [
                    ft.Icon(ft.Icons.INFO_OUTLINE, size=15, color=MUTED),
                    self.result_text,
                ],
                spacing=8,
            ),
        )
        self.empty_details = ft.Container(
            alignment=ft.Alignment.CENTER,
            content=ft.Column(
                [
                    ft.Icon(
                        ft.Icons.TOUCH_APP, size=40, color=ft.Colors.OUTLINE
                    ),
                    ft.Text(
                        'Select a shortcut to change its icon.',
                        size=13,
                        color=MUTED,
                    ),
                ],
                spacing=8,
                tight=True,
                horizontal_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )
        self.details = ft.Column(
            [
                ft.Row([self.detail_title, self.detail_scope], spacing=8),
                self.detail_chips,
                ft.Row(
                    [
                        ft.Column(
                            [
                                ft.Container(
                                    height=32,
                                    alignment=ft.Alignment.CENTER_LEFT,
                                    content=ft.Text(
                                        'Current icon', size=11, color=MUTED
                                    ),
                                ),
                                self.origin_preview,
                            ],
                            spacing=2,
                            tight=True,
                        ),
                        ft.Column(
                            [
                                ft.Container(
                                    height=32,
                                    alignment=ft.Alignment.CENTER_LEFT,
                                    content=ft.Row(
                                        [
                                            ft.Text(
                                                'New icon',
                                                size=11,
                                                color=MUTED,
                                            ),
                                            self.template_button,
                                        ],
                                        spacing=4,
                                        tight=True,
                                        vertical_alignment=(
                                            ft.CrossAxisAlignment.CENTER
                                        ),
                                    ),
                                ),
                                self.new_preview,
                            ],
                            spacing=2,
                            tight=True,
                        ),
                    ],
                    spacing=16,
                    tight=True,
                ),
                ft.Row(
                    [
                        ft.Container(expand=True, content=self.icon_field),
                        self.apply_button,
                        self.restore_button,
                    ],
                    spacing=8,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    tight=True,
                ),
                ft.Divider(height=1),
                ft.Text(
                    'Properties',
                    size=11,
                    weight=ft.FontWeight.BOLD,
                    color=MUTED,
                ),
                self._meta_row('Shortcut', self.detail_lnk),
                self._meta_row('Target', self.detail_target),
                self._meta_row('Arguments', self.detail_args),
                self._meta_row('Work dir', self.detail_workdir),
                self._meta_row('IconLocation', self.detail_icon),
                self._meta_row('Backups', self.detail_backup),
            ],
            spacing=10,
            scroll=ft.ScrollMode.AUTO,
        )
        self.right_body = ft.Container(
            expand=True,
            alignment=ft.Alignment.CENTER,
            content=self.empty_details,
        )

        # Footer
        self.footer_text = ft.Text('', size=11, color=MUTED, max_lines=1)

    # ------------------------------------------------------------------- boot

    def boot(self) -> None:
        self.page.title = 'Desktop Icon Changer'
        self.page.theme = ft.Theme(
            color_scheme_seed=PRIMARY_LIGHT,
            color_scheme=ft.ColorScheme(
                primary=PRIMARY_LIGHT,
                on_primary=ON_PRIMARY_LIGHT,
            ),
            font_family='Segoe UI',
            use_material3=True,
        )
        self.page.dark_theme = ft.Theme(
            color_scheme_seed=PRIMARY_DARK,
            color_scheme=ft.ColorScheme(
                primary=PRIMARY_DARK,
                on_primary=ON_PRIMARY_DARK,
            ),
            font_family='Segoe UI',
            use_material3=True,
        )
        self.page.theme_mode = ft.ThemeMode.LIGHT
        self.page.padding = 0
        self.page.spacing = 0
        self.page.window.width = 1180
        self.page.window.height = 800
        self.page.window.min_width = 900
        self.page.window.min_height = 540

        self.page.add(
            ShadcnTheme(
                color_scheme='zinc',
                radius=RADIUS_MD,
                expand=True,
                content=ft.Column(
                    [
                        self._header(),
                        self.banner,
                        ft.Row(
                            [
                                ft.Container(
                                    width=540,
                                    padding=ft.Padding.only(
                                        left=14,
                                        top=10,
                                        right=14,
                                        bottom=8,
                                    ),
                                    content=ft.Column(
                                        [
                                            ft.Container(
                                                padding=ft.Padding.symmetric(
                                                    horizontal=1
                                                ),
                                                content=self.filter_field,
                                            ),
                                            ft.Row(
                                                [
                                                    ft.Text(
                                                        'Shortcuts',
                                                        weight=(
                                                            ft.FontWeight.BOLD
                                                        ),
                                                    ),
                                                    ft.Container(expand=True),
                                                    self.list_placeholder,
                                                ]
                                            ),
                                            self.list_view,
                                        ],
                                        spacing=8,
                                        expand=True,
                                    ),
                                ),
                                ft.Container(
                                    width=1,
                                    bgcolor=ft.Colors.OUTLINE_VARIANT,
                                ),
                                ft.Container(
                                    expand=True,
                                    padding=ft.Padding.only(
                                        left=18, top=14, right=18, bottom=12
                                    ),
                                    content=self.right_body,
                                ),
                            ],
                            spacing=0,
                            expand=True,
                            vertical_alignment=ft.CrossAxisAlignment.STRETCH,
                        ),
                        self.result_bar,
                        self._footer(),
                    ],
                    spacing=0,
                ),
            )
        )
        self.page.run_task(self.scan)

    def toggle_theme_mode(self, e: ft.Event | None = None) -> None:
        dark = self.page.theme_mode == ft.ThemeMode.DARK
        self.page.theme_mode = (
            ft.ThemeMode.LIGHT if dark else ft.ThemeMode.DARK
        )
        self.theme_button.icon = (
            shad.LucideIcons.MOON if dark else shad.LucideIcons.SUN
        )
        self.page.update()

    def _header(self) -> ft.Control:
        return ft.Container(
            padding=ft.Padding.only(left=16, top=10, right=12, bottom=10),
            border=ft.Border.only(
                bottom=ft.BorderSide(1, ft.Colors.OUTLINE_VARIANT)
            ),
            content=ft.Row(
                [
                    ft.Icon(
                        ft.Icons.APP_SHORTCUT, size=20, color=ft.Colors.PRIMARY
                    ),
                    ft.Text(
                        'Desktop Icon Changer',
                        size=15,
                        weight=ft.FontWeight.BOLD,
                    ),
                    self.count_text,
                    ft.Container(expand=True),
                    self.scan_button,
                    self.cache_button,
                    self.repair_button,
                    self.gallery_button,
                    self.data_button,
                    self.theme_button,
                ],
                spacing=8,
            ),
        )

    def _footer(self) -> ft.Control:
        self.footer_text.max_lines = 1
        self.footer_text.overflow = ft.TextOverflow.ELLIPSIS
        return ft.Container(
            padding=ft.Padding.symmetric(horizontal=16, vertical=6),
            border=ft.Border.only(
                top=ft.BorderSide(1, ft.Colors.OUTLINE_VARIANT)
            ),
            content=ft.Row([self.footer_text], spacing=5),
        )

    def _preview_placeholder(
        self,
        icon: str = ft.Icons.IMAGE_OUTLINED,
        text: str = 'No icon',
    ) -> ft.Control:
        return ft.Column(
            [
                ft.Icon(icon, size=34, color=ft.Colors.OUTLINE),
                ft.Text(text, size=11, color=MUTED),
            ],
            spacing=8,
            tight=True,
            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
        )

    @staticmethod
    def _preview_image(png: bytes, size: int = 224) -> ft.Control:
        return ft.Image(
            src=png,
            width=size,
            height=size,
            fit=ft.BoxFit.CONTAIN,
        )

    def refresh_new_preview(self, update: bool = True) -> None:
        path = (self.icon_field.value or '').strip().strip('"')
        png: bytes | None = None
        if path and path.lower().endswith('.ico') and Path(path).is_file():
            try:
                mtime = Path(path).stat().st_mtime_ns
            except OSError:
                mtime = 0
            cache_key = (path.lower(), mtime)
            if cache_key not in self._new_preview_cache:
                self._new_preview_cache[cache_key] = ico_preview_png(path)
            png = self._new_preview_cache[cache_key]
        if png:
            self.new_preview.content = self._preview_image(png)
        else:
            self.new_preview.content = self._preview_placeholder(
                ft.Icons.ADD_PHOTO_ALTERNATE_OUTLINED,
                'Click to choose a .ico file',
            )
        if update:
            try:
                self.new_preview.update()
            except RuntimeError:
                pass

    def _meta_value(self) -> ft.Text:
        return ft.Text(
            '',
            font_family=MONO,
            size=11.5,
            selectable=True,
            max_lines=2,
            overflow=ft.TextOverflow.ELLIPSIS,
        )

    def _meta_row(self, label: str, value: ft.Text) -> ft.Row:
        return ft.Row(
            [
                ft.Container(
                    width=104, content=ft.Text(label, size=11, color=MUTED)
                ),
                ft.Container(expand=True, content=value),
            ],
            spacing=10,
            vertical_alignment=ft.CrossAxisAlignment.START,
        )

    # ---------------------------------------------------------------- scanning

    async def scan(self, clear_result: bool = True) -> None:
        self.scanning = True
        self.scan_error = ''
        if clear_result:
            self.result_text.value = ''
            self.result_bar.visible = False
        self.render()
        try:
            shortcuts = await asyncio.to_thread(scan_desktops)
        except Exception as exc:  # noqa: BLE001 - shown in the banner
            shortcuts = []
            self.scan_error = str(exc)
        icon_paths = await asyncio.to_thread(ensure_icons, self.paths, shortcuts)
        icon_images: dict[str, bytes] = {}
        for key, path in icon_paths.items():
            try:
                icon_images[key] = path.read_bytes()
            except OSError:
                pass
        self.icon_images = icon_images
        self.shortcuts = shortcuts
        self.scanning = False
        if self.selected and not any(
            str(item.lnk_path) == self.selected for item in shortcuts
        ):
            self.selected = ''
        self.render()

    # ------------------------------------------------------------------ render

    def render(self) -> None:
        self.backups = all_backups(self.paths)
        self.render_list()
        self.render_details()

        dead = sum(1 for item in self.shortcuts if item.state == 'dead')
        custom = sum(1 for item in self.shortcuts if item.icon_kind == 'ico')
        self.count_text.value = f'{len(self.shortcuts)} shortcuts · {custom} custom icons · {dead} dead links'
        self.banner.visible = bool(self.scan_error)
        self.banner_text.value = self.scan_error

        self.footer_text.value = (
            f'{len(self.backups)} backup(s) in {self.paths.data_dir}'
        )
        self.page.update()

    def render_list(self) -> None:
        self.scan_progress.visible = self.scanning
        self.list_placeholder.visible = self.scanning

        query = (self.filter_field.value or '').strip().lower()
        matches = [
            item
            for item in self.shortcuts
            if not query
            or query in item.name.lower()
            or query in item.target.lower()
            or query in item.icon_location.lower()
        ]

        controls: list[ft.Control] = [
            self._row(item) for item in matches
        ]

        if not controls and not self.scanning:
            controls.append(
                ft.Container(
                    padding=20,
                    alignment=ft.Alignment.CENTER,
                    content=ft.Text(
                        'No shortcuts match the filter.', size=12, color=MUTED
                    ),
                )
            )
        self.list_view.controls = controls

    def apply_filter(self) -> None:
        self.render_list()
        self.page.update()

    def _row(self, item: Shortcut) -> ft.Control:
        selected = str(item.lnk_path) == self.selected
        color = STATE_COLOR.get(item.state, MUTED)
        public = item.scope == SCOPE_PUBLIC
        chips: list[ft.Control] = [
            _chip(
                item.scope,
                ft.Colors.SECONDARY if public else ft.Colors.PRIMARY,
            ),
            _chip(
                KIND_LABEL.get(item.icon_kind, item.icon_kind),
                KIND_COLOR.get(item.icon_kind, MUTED),
            ),
        ]
        if item.state in STATE_LABEL:
            chips.append(_chip(STATE_LABEL[item.state], color))
        backups = self._backups_for(item)
        if backups:
            # A backup only means "edited" while its icon is still in place.
            if _same_icon(backups[0].applied_icon, item.icon_location):
                chips.append(_chip('edited', GREEN))
            else:
                chips.append(_chip('restored', MUTED))

        png = self.icon_images.get(str(item.lnk_path))
        if png:
            icon_content: ft.Control = ft.Image(
                key=f'lnk-icon:{item.scope}:{item.name}',
                src=png,
                width=32,
                height=32,
                fit=ft.BoxFit.CONTAIN,
            )
        else:
            icon_content = ft.Icon(
                ft.Icons.APPS_OUTLINED, size=26, color=ft.Colors.OUTLINE
            )

        return SquircleContainer(
            key=f'lnk:{item.scope}:{item.name}',
            on_click=lambda e, item=item: self.select(item),
            padding=ft.Padding.symmetric(horizontal=10, vertical=8),
            border_radius=RADIUS_MD,
            bgcolor=ft.Colors.with_opacity(0.10, ft.Colors.PRIMARY)
            if selected
            else ft.Colors.SURFACE_CONTAINER_LOW,
            border=ft.Border.all(
                2 if selected else 1,
                ft.Colors.PRIMARY if selected else ft.Colors.OUTLINE_VARIANT,
            ),
            content=ft.Row(
                [
                    ft.Container(
                        width=40,
                        height=40,
                        border_radius=RADIUS_MD,
                        bgcolor=ft.Colors.SURFACE_CONTAINER_HIGHEST,
                        alignment=ft.Alignment.CENTER,
                        content=icon_content,
                    ),
                    ft.Column(
                        [
                            ft.Row(
                                [
                                    ft.Container(
                                        width=7,
                                        height=7,
                                        border_radius=4,
                                        bgcolor=color,
                                    ),
                                    ft.Text(
                                        item.display_name,
                                        size=12.5,
                                        weight=ft.FontWeight.BOLD,
                                        max_lines=1,
                                        overflow=ft.TextOverflow.ELLIPSIS,
                                        expand=True,
                                    ),
                                    *chips,
                                ],
                                spacing=6,
                                tight=True,
                            ),
                            ft.Text(
                                item.target or '(no file target)',
                                size=10.5,
                                color=MUTED,
                                font_family=MONO,
                                max_lines=1,
                                overflow=ft.TextOverflow.ELLIPSIS,
                            ),
                            ft.Text(
                                item.icon_location or '(default)',
                                size=10,
                                color=MUTED,
                                font_family=MONO,
                                max_lines=1,
                                overflow=ft.TextOverflow.ELLIPSIS,
                            ),
                        ],
                        spacing=2,
                        tight=True,
                        expand=True,
                    ),
                ],
                spacing=10,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )

    def render_details(self) -> None:
        item = self.current()
        has_selection = item is not None
        if has_selection:
            self.right_body.alignment = None
            if self.right_body.content is not self.details:
                self.right_body.content = self.details
        else:
            self.right_body.alignment = ft.Alignment.CENTER
            if self.right_body.content is not self.empty_details:
                self.right_body.content = self.empty_details
        if item is None:
            return

        self.detail_title.value = item.display_name
        self.detail_scope.content = _chip(
            item.scope,
            ft.Colors.PRIMARY
            if item.scope == SCOPE_USER
            else ft.Colors.SECONDARY,
        )
        self.detail_scope.visible = True

        chips: list[ft.Control] = [
            _chip(
                KIND_LABEL.get(item.icon_kind, item.icon_kind),
                KIND_COLOR.get(item.icon_kind, MUTED),
            )
        ]
        if item.state in STATE_LABEL:
            chips.append(
                _chip(STATE_LABEL[item.state], STATE_COLOR[item.state])
            )
        self.detail_chips.controls = chips

        self.detail_lnk.value = str(item.lnk_path)
        self.detail_lnk.tooltip = str(item.lnk_path)
        self.detail_target.value = item.target or '(no file target)'
        self.detail_target.tooltip = item.target
        self.detail_args.value = item.arguments or '—'
        self.detail_args.tooltip = item.arguments
        self.detail_workdir.value = item.workdir or '—'
        self.detail_workdir.tooltip = item.workdir
        self.detail_icon.value = item.icon_location or '(default)'
        self.detail_icon.tooltip = item.icon_location

        backups = self._backups_for(item)
        self.detail_backup.value = (
            f'{len(backups)} · newest {backups[0].directory.name}'
            if backups
            else 'none yet'
        )
        self.detail_backup.tooltip = (
            str(backups[0].directory) if backups else ''
        )

        png = self.icon_images.get(str(item.lnk_path))
        if png:
            self.origin_preview.content = self._preview_image(png)
        else:
            self.origin_preview.content = self._preview_placeholder()
        self.refresh_new_preview(update=False)

        self.restore_button.disabled = self.busy or not backups
        self.apply_button.disabled = self.busy
        self.scan_button.disabled = self.busy
        self.repair_button.disabled = self.busy

    # ---------------------------------------------------------------- selection

    def select(self, item: Shortcut) -> None:
        self.selected = str(item.lnk_path)
        if not (self.icon_field.value or '').strip():
            current = item.icon_file
            if current.lower().endswith('.ico') and Path(current).is_file():
                self.icon_field.value = current
            elif self.paths.template_icon.is_file():
                self.icon_field.value = str(self.paths.template_icon)
        self.result_text.value = ''
        self.result_bar.visible = False
        self.render()

    def current(self) -> Shortcut | None:
        for item in self.shortcuts:
            if str(item.lnk_path) == self.selected:
                return item
        return None

    def _backups_for(self, item: Shortcut) -> list[Backup]:
        return [
            backup
            for backup in self.backups
            if backup.lnk_path == item.lnk_path
        ]

    def use_template_icon(self) -> None:
        if not self.paths.template_icon.is_file():
            self.set_result('The bundled template icon is missing.', 'error')
            return
        self.icon_field.value = str(self.paths.template_icon)
        self.refresh_new_preview(update=False)
        self.page.update()

    async def browse_icon(self) -> None:
        initial = ''
        current = (self.icon_field.value or '').strip()
        if current and Path(current).parent.is_dir():
            initial = str(Path(current).parent)
        picked = await asyncio.to_thread(pick_ico_file, initial)
        if not picked:
            return
        self.icon_field.value = picked
        self.refresh_new_preview(update=False)
        self.page.update()

    # ----------------------------------------------------------------- actions

    def request_apply(self) -> None:
        item = self.current()
        if item is None:
            return
        ico = (self.icon_field.value or '').strip().strip('"')
        if not ico:
            self.set_result('Pick an .ico file first.', 'error')
            return
        if needs_elevation(item.lnk_path):
            self.page.show_dialog(
                ElevationDialog(
                    self.page,
                    item.name,
                    lambda: self.page.run_task(self.apply_task, item, ico),
                )
            )
            return
        self.page.run_task(self.apply_task, item, ico)

    async def _refresh_icon_for_item(
        self, item: Shortcut, icon_location: str
    ) -> None:
        item.icon_location = icon_location
        icons = await asyncio.to_thread(ensure_icons, self.paths, [item])
        key = str(item.lnk_path)
        path = icons.get(key)
        if path:
            try:
                self.icon_images[key] = path.read_bytes()
            except OSError:
                self.icon_images.pop(key, None)
        else:
            self.icon_images.pop(key, None)

    async def apply_task(self, item: Shortcut, ico: str) -> None:
        self.busy = True
        self.render()
        self.set_result(f'Applying {Path(ico).name} …', 'info')
        try:
            result = await asyncio.to_thread(apply_icon, self.paths, item, ico)
        except Exception as exc:  # noqa: BLE001 - shown to the user
            result = ActionResult(False, f'Unexpected failure: {exc}')
        if result.ok and result.icon_location:
            await self._refresh_icon_for_item(item, result.icon_location)
        if result.ok and self.paths.template_icon.is_file():
            self.icon_field.value = str(self.paths.template_icon)
        self.busy = False
        self.render()
        self.set_result(result.message, 'ok' if result.ok else 'error')

    def request_restore(self) -> None:
        item = self.current()
        if item is None:
            return
        if needs_elevation(item.lnk_path):
            self.page.show_dialog(
                ElevationDialog(
                    self.page,
                    item.name,
                    lambda: self.page.run_task(self.restore_task, item),
                )
            )
            return
        self.page.run_task(self.restore_task, item)

    async def restore_task(self, item: Shortcut) -> None:
        self.busy = True
        self.render()
        self.set_result('Restoring the newest backup …', 'info')
        try:
            result = await asyncio.to_thread(restore_latest, self.paths, item)
        except Exception as exc:  # noqa: BLE001 - shown to the user
            result = ActionResult(False, f'Unexpected failure: {exc}')
        if result.ok and result.icon_location is not None:
            await self._refresh_icon_for_item(item, result.icon_location)
        self.busy = False
        self.render()
        self.set_result(result.message, 'ok' if result.ok else 'error')

    def request_repair_elevation(self) -> None:
        if self.busy:
            return
        targets = [
            item.lnk_path
            for item in self.shortcuts
            if item.scope == SCOPE_USER and needs_elevation(item.lnk_path)
        ]
        if not targets:
            self.set_result(
                'No user desktop shortcuts require elevation.', 'ok'
            )
            return
        self.page.run_task(self.repair_elevation_task, targets)

    async def repair_elevation_task(self, paths: list[Path]) -> None:
        self.busy = True
        self.render()
        self.set_result(
            f'Repairing permissions for {len(paths)} shortcut(s) …', 'info'
        )
        try:
            result = await asyncio.to_thread(repair_elevation, paths)
        except Exception as exc:  # noqa: BLE001 - shown to the user
            result = ActionResult(False, f'Unexpected failure: {exc}')
        self.busy = False
        self.render()
        self.set_result(result.message, 'ok' if result.ok else 'error')

    def open_gallery(self) -> None:
        entries = [
            (
                item.display_name,
                self.icon_images.get(str(item.lnk_path)),
                str(item.lnk_path),
            )
            for item in self.shortcuts
        ]

        def pick(key: str) -> None:
            for item in self.shortcuts:
                if str(item.lnk_path) == key:
                    self.select(item)
                    return

        self.page.show_dialog(PreviewGalleryDialog(self.page, entries, pick))

    def refresh_cache(self) -> None:
        ok = refresh_icon_cache()
        self.set_result(
            'Icon cache refreshed (ie4uinit.exe -show).'
            if ok
            else 'Could not run ie4uinit.exe -show.',
            'ok' if ok else 'error',
        )

    def set_result(self, text: str, kind: str) -> None:
        self.result_text.value = text
        self.result_text.color = {'ok': GREEN, 'error': ft.Colors.ERROR}.get(
            kind, MUTED
        )
        self.result_text.tooltip = text or None
        self.result_bar.visible = bool(text)
        try:
            self.result_bar.update()
        except RuntimeError:
            pass

    def open_data_dir(self) -> None:
        self.paths.ensure_data_dir()
        try:
            os.startfile(str(self.paths.data_dir))
        except OSError:
            pass


def main(page: ft.Page) -> None:
    DesktopIconChanger(page, AppPaths.resolve()).boot()


if __name__ == '__main__':
    ft.run(main)
