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

import marioflet as mf

from .dialogs import ElevationDialog
from .dialogs import PreviewGalleryDialog
from .dialogs import ShortcutBadgeDialog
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
from .shortcuts import set_shortcut_badge_hidden
from .shortcuts import shortcut_badge_hidden

MUTED = mf.Colors.ON_SURFACE_VARIANT
GREEN = mf.Colors.GREEN_700
AMBER = mf.Colors.AMBER_800

KIND_LABEL = {
    'target': 'own icon',
    'ico': 'custom',
    'resource': 'resource',
    'missing': 'icon missing',
    'default': 'default',
}
KIND_COLOR = {
    'target': mf.Colors.PRIMARY,
    'ico': mf.Colors.TERTIARY,
    'resource': mf.Colors.SECONDARY,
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
    'dead': mf.Colors.ERROR,
    'broken-icon': AMBER,
    'special': MUTED,
    'error': mf.Colors.ERROR,
}


def _chip(text: str, color: str) -> mf.Control:
    return mf.Badge(
        text,
        variant=mf.BadgeVariant.OUTLINE,
        bgcolor=mf.Colors.with_opacity(0.12, color),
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
    def __init__(self, page: mf.Page, paths: AppPaths) -> None:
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
        self.badge_hidden = shortcut_badge_hidden(self.paths)

        # Header
        self.count_text = mf.Text('', size=mf.FONT_SIZE_XS, color=MUTED)
        self.scan_button = mf.IconButton(
            key='header:scan',
            icon=mf.LucideIcons.REFRESH_CW,
            variant=mf.ButtonVariant.GHOST,
            color=mf.Colors.PRIMARY,
            hover_color=mf.Colors.PRIMARY,
            tooltip='Rescan desktops',
            on_click=lambda e: self.page.run_task(self.scan),
        )
        self.cache_button = mf.IconButton(
            key='header:refresh-icons',
            icon=mf.LucideIcons.SPARKLES,
            variant=mf.ButtonVariant.GHOST,
            color=mf.Colors.PRIMARY,
            hover_color=mf.Colors.PRIMARY,
            tooltip='Refresh icon cache',
            on_click=lambda e: self.refresh_cache(),
        )
        self.repair_button = mf.IconButton(
            key='header:repair-elevation',
            icon=mf.LucideIcons.SHIELD,
            variant=mf.ButtonVariant.GHOST,
            color=mf.Colors.PRIMARY,
            hover_color=mf.Colors.PRIMARY,
            tooltip='Repair elevation ACLs',
            on_click=lambda e: self.request_repair_elevation(),
        )
        self.badge_button = mf.IconButton(
            key='header:shortcut-badge',
            icon=(
                mf.LucideIcons.BADGE_X
                if self.badge_hidden
                else mf.LucideIcons.BADGE
            ),
            variant=mf.ButtonVariant.GHOST,
            color=mf.Colors.ERROR,
            hover_color=mf.Colors.ERROR,
            tooltip='Dangerous: toggle shortcut arrow badges',
            on_click=lambda e: self.request_toggle_shortcut_badge(),
        )
        self.gallery_button = mf.IconButton(
            key='header:gallery',
            icon=mf.LucideIcons.LAYOUT_GRID,
            variant=mf.ButtonVariant.GHOST,
            color=mf.Colors.PRIMARY,
            hover_color=mf.Colors.PRIMARY,
            tooltip='Open icon gallery',
            on_click=lambda e: self.open_gallery(),
        )
        self.data_button = mf.IconButton(
            key='header:open-data',
            icon=mf.LucideIcons.FOLDER_OPEN,
            variant=mf.ButtonVariant.GHOST,
            color=mf.Colors.PRIMARY,
            hover_color=mf.Colors.PRIMARY,
            tooltip='Open data folder',
            on_click=lambda e: self.open_data_dir(),
        )
        self.theme_button = mf.IconButton(
            key='header:theme',
            icon=mf.LucideIcons.MOON,
            variant=mf.ButtonVariant.GHOST,
            color=mf.Colors.PRIMARY,
            hover_color=mf.Colors.PRIMARY,
            tooltip='Toggle theme',
            on_click=self.toggle_theme_mode,
        )

        # Banner + list
        self.banner_text = mf.Text(
            '',
            size=mf.FONT_SIZE_XS,
            color=mf.Colors.ON_ERROR_CONTAINER,
            expand=True,
            max_lines=2,
            overflow=mf.TextOverflow.ELLIPSIS,
        )
        self.banner = mf.Container(
            visible=False,
            bgcolor=mf.Colors.ERROR_CONTAINER,
            padding=mf.Padding.symmetric(
                horizontal=mf.SPACE_4, vertical=mf.SPACE_2
            ),
            content=mf.Row(
                [
                    mf.Icon(
                        mf.LucideIcons.CIRCLE_ALERT,
                        size=mf.ICON_SIZE_SM,
                        color=mf.Colors.ON_ERROR_CONTAINER,
                    ),
                    self.banner_text,
                ],
                spacing=mf.SPACE_2,
            ),
        )
        self.filter_field = mf.Input(
            key='filter:name',
            placeholder='Filter by name, target or icon path',
            leading=mf.LucideIcons.SEARCH,
            on_change=lambda e: self.apply_filter(),
        )
        self.list_view = mf.ListView(
            expand=True,
            spacing=mf.SPACE_2,
            padding=mf.Padding.symmetric(horizontal=1),
        )
        self.scan_progress = mf.ProgressRing(
            width=18, height=18, stroke_width=2
        )
        self.list_placeholder = mf.Row(
            [
                self.scan_progress,
                mf.Text(
                    'Scanning the desktops…', size=mf.FONT_SIZE_XS, color=MUTED
                ),
            ],
            spacing=mf.SPACE_2,
        )

        # Details (created once, values pushed by render_details)
        self.detail_title = mf.Text(
            '', size=mf.FONT_SIZE_LG, weight=mf.FontWeight.BOLD
        )
        self.detail_scope = mf.Container(visible=False)
        self.detail_chips = mf.Row(spacing=mf.SPACE_2, wrap=True)
        self.detail_lnk = self._meta_value()
        self.detail_target = self._meta_value()
        self.detail_args = self._meta_value()
        self.detail_workdir = self._meta_value()
        self.detail_icon = self._meta_value()
        self.detail_backup = self._meta_value()

        self.origin_preview = mf.SquircleContainer(
            key='icon:current-preview',
            width=256,
            height=256,
            border_radius=mf.RADIUS,
            bgcolor=mf.Colors.SURFACE_CONTAINER_LOW,
            border=mf.Border.all(1, mf.Colors.OUTLINE_VARIANT),
            alignment=mf.Alignment.CENTER,
            content=self._preview_placeholder(),
        )
        self.new_preview = mf.SquircleContainer(
            key='icon:new-preview',
            width=256,
            height=256,
            border_radius=mf.RADIUS,
            bgcolor=mf.Colors.SURFACE_CONTAINER_LOW,
            border=mf.Border.all(2, mf.Colors.PRIMARY),
            alignment=mf.Alignment.CENTER,
            on_click=lambda e: self.page.run_task(self.browse_icon),
            content=self._preview_placeholder(
                mf.LucideIcons.IMAGE_PLUS,
                'Click to choose an .ico file',
            ),
        )
        self.template_button = mf.Button(
            key='icon:template',
            content='Use template',
            leading=mf.LucideIcons.IMAGE,
            variant=mf.ButtonVariant.GHOST,
            size=mf.ButtonSize.SM,
            on_click=lambda e: self.use_template_icon(),
        )
        self.icon_field = mf.Input(
            key='icon:path',
            placeholder=r'New icon (.ico) path, e.g. C:\path\to\icon.ico',
            leading=mf.LucideIcons.FILE_IMAGE,
            on_change=lambda e: self.refresh_new_preview(),
        )
        self.apply_button = mf.Button(
            key='action:apply',
            content='Apply icon',
            leading=mf.LucideIcons.CHECK,
            size=mf.ButtonSize.SM,
            on_click=lambda e: self.request_apply(),
        )
        self.restore_button = mf.Button(
            key='action:restore',
            content='Restore backup',
            leading=mf.LucideIcons.ROTATE_CCW,
            variant=mf.ButtonVariant.OUTLINE,
            size=mf.ButtonSize.SM,
            on_click=lambda e: self.request_restore(),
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
                [
                    mf.Icon(
                        mf.LucideIcons.INFO,
                        size=mf.ICON_SIZE_SM,
                        color=MUTED,
                    ),
                    self.result_text,
                ],
                spacing=mf.SPACE_2,
            ),
        )
        self.empty_details = mf.Container(
            alignment=mf.Alignment.CENTER,
            content=mf.Column(
                [
                    mf.Icon(
                        mf.LucideIcons.MOUSE_POINTER_CLICK,
                        size=36,
                        color=mf.Colors.OUTLINE,
                    ),
                    mf.Text(
                        'Select a shortcut to change its icon.',
                        size=mf.FONT_SIZE_SM,
                        color=MUTED,
                    ),
                ],
                spacing=mf.SPACE_2,
                tight=True,
                horizontal_alignment=mf.CrossAxisAlignment.CENTER,
            ),
        )
        self.details = mf.Column(
            [
                mf.Row([self.detail_title, self.detail_scope], spacing=mf.SPACE_2),
                self.detail_chips,
                mf.Row(
                    [
                        mf.Column(
                            [
                                mf.Container(
                                    height=32,
                                    alignment=mf.Alignment.CENTER_LEFT,
                                    content=mf.Text(
                                        'Current icon',
                                        size=mf.FONT_SIZE_XS,
                                        color=MUTED,
                                    ),
                                ),
                                self.origin_preview,
                            ],
                            spacing=2,
                            tight=True,
                        ),
                        mf.Column(
                            [
                                mf.Container(
                                    height=32,
                                    alignment=mf.Alignment.CENTER_LEFT,
                                    content=mf.Row(
                                        [
                                            mf.Text(
                                                'New icon',
                                                size=mf.FONT_SIZE_XS,
                                                color=MUTED,
                                            ),
                                            self.template_button,
                                        ],
                                        spacing=mf.SPACE_1,
                                        tight=True,
                                        vertical_alignment=(
                                            mf.CrossAxisAlignment.CENTER
                                        ),
                                    ),
                                ),
                                self.new_preview,
                            ],
                            spacing=2,
                            tight=True,
                        ),
                    ],
                    spacing=mf.SPACE_4,
                    alignment=mf.MainAxisAlignment.CENTER,
                ),
                mf.Row(
                    [
                        mf.Container(expand=True, content=self.icon_field),
                        self.apply_button,
                        self.restore_button,
                    ],
                    spacing=mf.SPACE_2,
                    vertical_alignment=mf.CrossAxisAlignment.CENTER,
                    tight=True,
                ),
                mf.Separator(thickness=mf.BORDER_WIDTH, margin=0),
                mf.Text(
                    'Properties',
                    size=mf.FONT_SIZE_XS,
                    weight=mf.FontWeight.BOLD,
                    color=MUTED,
                ),
                self._meta_row('Shortcut', self.detail_lnk),
                self._meta_row('Target', self.detail_target),
                self._meta_row('Arguments', self.detail_args),
                self._meta_row('Work dir', self.detail_workdir),
                self._meta_row('IconLocation', self.detail_icon),
                self._meta_row('Backups', self.detail_backup),
            ],
            spacing=mf.SPACE_3,
            scroll=mf.ScrollMode.HIDDEN,
        )
        self.right_body = mf.Container(
            expand=True,
            alignment=mf.Alignment.CENTER,
            content=self.empty_details,
        )

        # Footer
        self.footer_text = mf.Text(
            '', size=mf.FONT_SIZE_XS, color=MUTED, max_lines=1
        )

    # ------------------------------------------------------------------- boot

    def boot(self) -> None:
        self.page.title = 'Desktop Icon Changer'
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
        self.page.window.width = 1180
        self.page.window.height = 800
        self.page.window.min_width = 900
        self.page.window.min_height = 540

        self.page.add(
            mf.ShadcnTheme(
                expand=True,
                content=mf.Column(
                    [
                        self._header(),
                        self.banner,
                        mf.Row(
                            [
                                mf.Container(
                                    width=540,
                                    padding=mf.Padding.only(
                                        left=mf.SPACE_4,
                                        top=mf.SPACE_3,
                                        right=mf.SPACE_4,
                                        bottom=mf.SPACE_2,
                                    ),
                                    content=mf.Column(
                                        [
                                            mf.Container(
                                                padding=mf.Padding.symmetric(
                                                    horizontal=1
                                                ),
                                                content=self.filter_field,
                                            ),
                                            mf.Row(
                                                [
                                                    mf.Text(
                                                        'Shortcuts',
                                                        size=mf.FONT_SIZE_SM,
                                                        weight=(
                                                            mf.FontWeight.BOLD
                                                        ),
                                                    ),
                                                    mf.Container(expand=True),
                                                    self.list_placeholder,
                                                ]
                                            ),
                                            self.list_view,
                                        ],
                                        spacing=mf.SPACE_2,
                                        expand=True,
                                    ),
                                ),
                                mf.Container(
                                    width=1,
                                    bgcolor=mf.Colors.OUTLINE_VARIANT,
                                ),
                                mf.Container(
                                    expand=True,
                                    padding=mf.Padding.only(
                                        left=mf.SPACE_5,
                                        top=mf.SPACE_4,
                                        right=mf.SPACE_5,
                                        bottom=mf.SPACE_3,
                                    ),
                                    content=self.right_body,
                                ),
                            ],
                            spacing=0,
                            expand=True,
                            vertical_alignment=mf.CrossAxisAlignment.STRETCH,
                        ),
                        self.result_bar,
                        self._footer(),
                    ],
                    spacing=0,
                ),
            )
        )
        self.page.run_task(self.scan)

    def toggle_theme_mode(self, e: mf.Event | None = None) -> None:
        dark = self.page.theme_mode == mf.ThemeMode.DARK
        self.page.theme_mode = (
            mf.ThemeMode.LIGHT if dark else mf.ThemeMode.DARK
        )
        self.theme_button.icon = (
            mf.LucideIcons.MOON if dark else mf.LucideIcons.SUN
        )
        self.page.update()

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
                        mf.LucideIcons.APP_WINDOW,
                        size=mf.ICON_SIZE_MD,
                        color=mf.Colors.PRIMARY,
                    ),
                    mf.Text(
                        'Desktop Icon Changer',
                        size=mf.FONT_SIZE_MD,
                        weight=mf.FontWeight.BOLD,
                    ),
                    self.count_text,
                    mf.Container(expand=True),
                    self.scan_button,
                    self.cache_button,
                    self.repair_button,
                    self.badge_button,
                    self.gallery_button,
                    self.data_button,
                    self.theme_button,
                ],
                spacing=mf.SPACE_2,
            ),
        )

    def _footer(self) -> mf.Control:
        self.footer_text.max_lines = 1
        self.footer_text.overflow = mf.TextOverflow.ELLIPSIS
        return mf.Container(
            padding=mf.Padding.symmetric(
                horizontal=mf.SPACE_4, vertical=mf.SPACE_2
            ),
            border=mf.Border.only(
                top=mf.BorderSide(1, mf.Colors.OUTLINE_VARIANT)
            ),
            content=mf.Row([self.footer_text], spacing=mf.SPACE_1),
        )

    def _preview_placeholder(
        self,
        icon: str = mf.LucideIcons.IMAGE,
        text: str = 'No icon',
    ) -> mf.Control:
        return mf.Column(
            [
                mf.Icon(icon, size=34, color=mf.Colors.OUTLINE),
                mf.Text(text, size=mf.FONT_SIZE_XS, color=MUTED),
            ],
            spacing=mf.SPACE_2,
            tight=True,
            horizontal_alignment=mf.CrossAxisAlignment.CENTER,
        )

    @staticmethod
    def _preview_image(png: bytes, size: int = 224) -> mf.Control:
        return mf.Image(
            src=png,
            width=size,
            height=size,
            fit=mf.BoxFit.CONTAIN,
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
                mf.LucideIcons.IMAGE_PLUS,
                'Click to choose a .ico file',
            )
        if update:
            try:
                self.new_preview.update()
            except RuntimeError:
                pass

    def _meta_value(self) -> mf.MonoText:
        return mf.MonoText(
            '',
            size=mf.FONT_SIZE_XS,
            selectable=True,
            max_lines=2,
            overflow=mf.TextOverflow.ELLIPSIS,
        )

    def _meta_row(self, label: str, value: mf.Text) -> mf.Row:
        return mf.Row(
            [
                mf.Container(
                    width=104,
                    content=mf.Text(
                        label, size=mf.FONT_SIZE_XS, color=MUTED
                    ),
                ),
                mf.Container(expand=True, content=value),
            ],
            spacing=mf.SPACE_3,
            vertical_alignment=mf.CrossAxisAlignment.START,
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
        self.badge_hidden = shortcut_badge_hidden(self.paths)
        self.badge_button.icon = (
            mf.LucideIcons.BADGE_X
            if self.badge_hidden
            else mf.LucideIcons.BADGE
        )
        self.badge_button.disabled = self.busy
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

        controls: list[mf.Control] = [
            self._row(item) for item in matches
        ]

        if not controls and not self.scanning:
            controls.append(
                mf.Container(
                    padding=mf.SPACE_5,
                    alignment=mf.Alignment.CENTER,
                    content=mf.Text(
                        'No shortcuts match the filter.',
                        size=mf.FONT_SIZE_XS,
                        color=MUTED,
                    ),
                )
            )
        self.list_view.controls = controls

    def apply_filter(self) -> None:
        self.render_list()
        self.page.update()

    def _row(self, item: Shortcut) -> mf.Control:
        selected = str(item.lnk_path) == self.selected
        color = STATE_COLOR.get(item.state, MUTED)
        public = item.scope == SCOPE_PUBLIC
        chips: list[mf.Control] = [
            _chip(
                item.scope,
                mf.Colors.SECONDARY if public else mf.Colors.PRIMARY,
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
            icon_content: mf.Control = mf.Image(
                key=f'lnk-icon:{item.scope}:{item.name}',
                src=png,
                width=32,
                height=32,
                fit=mf.BoxFit.CONTAIN,
            )
        else:
            icon_content = mf.Icon(
                mf.LucideIcons.APP_WINDOW,
                size=26,
                color=mf.Colors.OUTLINE,
            )

        return mf.SquircleContainer(
            key=f'lnk:{item.scope}:{item.name}',
            on_click=lambda e, item=item: self.select(item),
            padding=mf.Padding.symmetric(
                horizontal=mf.SPACE_3, vertical=mf.SPACE_2
            ),
            border_radius=mf.RADIUS,
            bgcolor=mf.Colors.with_opacity(0.10, mf.Colors.PRIMARY)
            if selected
            else mf.Colors.SURFACE_CONTAINER_LOW,
            border=mf.Border.all(
                2 if selected else 1,
                mf.Colors.PRIMARY if selected else mf.Colors.OUTLINE_VARIANT,
            ),
            content=mf.Row(
                [
                    mf.Container(
                        width=40,
                        height=40,
                        border_radius=mf.RADIUS,
                        bgcolor=mf.Colors.SURFACE_CONTAINER_HIGHEST,
                        alignment=mf.Alignment.CENTER,
                        content=icon_content,
                    ),
                    mf.Column(
                        [
                            mf.Row(
                                [
                                    mf.Container(
                                        width=7,
                                        height=7,
                                        border_radius=4,
                                        bgcolor=color,
                                    ),
                                    mf.Text(
                                        item.display_name,
                                        size=mf.FONT_SIZE_SM,
                                        weight=mf.FontWeight.BOLD,
                                        max_lines=1,
                                        overflow=mf.TextOverflow.ELLIPSIS,
                                        expand=True,
                                    ),
                                    *chips,
                                ],
                                spacing=mf.SPACE_2,
                                tight=True,
                            ),
                            mf.MonoText(
                                item.target or '(no file target)',
                                size=mf.FONT_SIZE_XS2,
                                color=MUTED,
                                max_lines=1,
                                overflow=mf.TextOverflow.ELLIPSIS,
                            ),
                            mf.MonoText(
                                item.icon_location or '(default)',
                                size=mf.FONT_SIZE_XS2,
                                color=MUTED,
                                max_lines=1,
                                overflow=mf.TextOverflow.ELLIPSIS,
                            ),
                        ],
                        spacing=2,
                        tight=True,
                        expand=True,
                    ),
                ],
                spacing=mf.SPACE_2,
                vertical_alignment=mf.CrossAxisAlignment.CENTER,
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
            self.right_body.alignment = mf.Alignment.CENTER
            if self.right_body.content is not self.empty_details:
                self.right_body.content = self.empty_details
        if item is None:
            return

        self.detail_title.value = item.display_name
        self.detail_scope.content = _chip(
            item.scope,
            mf.Colors.PRIMARY
            if item.scope == SCOPE_USER
            else mf.Colors.SECONDARY,
        )
        self.detail_scope.visible = True

        chips: list[mf.Control] = [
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
        self.detail_target.value = item.target or '(no file target)'
        self.detail_args.value = item.arguments or '—'
        self.detail_workdir.value = item.workdir or '—'
        self.detail_icon.value = item.icon_location or '(default)'

        backups = self._backups_for(item)
        self.detail_backup.value = (
            f'{len(backups)} · newest {backups[0].directory.name}'
            if backups
            else 'none yet'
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

    def request_toggle_shortcut_badge(self) -> None:
        if self.busy:
            return
        hide = not self.badge_hidden
        self.page.show_dialog(
            ShortcutBadgeDialog(
                self.page,
                hide=hide,
                on_confirm=lambda: self.page.run_task(
                    self.toggle_badge_task, hide
                ),
            )
        )

    async def toggle_badge_task(self, hide: bool) -> None:
        self.busy = True
        self.render()
        self.set_result(
            'Hiding shortcut arrow badges …'
            if hide
            else 'Restoring shortcut arrow badges …',
            'info',
        )
        try:
            result = await asyncio.to_thread(
                set_shortcut_badge_hidden, self.paths, hide
            )
        except Exception as exc:  # noqa: BLE001 - shown in result bar
            result = ActionResult(False, f'Unexpected failure: {exc}')
        self.busy = False
        if result.ok:
            self.badge_hidden = hide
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
        self.result_text.color = {'ok': GREEN, 'error': mf.Colors.ERROR}.get(
            kind, MUTED
        )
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


def main(page: mf.Page) -> None:
    DesktopIconChanger(page, AppPaths.resolve()).boot()


if __name__ == '__main__':
    mf.run(main)
