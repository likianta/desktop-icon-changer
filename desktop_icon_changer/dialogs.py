"""Dialogs for Desktop Icon Changer."""

from __future__ import annotations

import flet as ft

from marioflet.shadcn_componets_extension import SquircleContainer

MUTED = ft.Colors.ON_SURFACE_VARIANT


class ElevationDialog(ft.AlertDialog):
    """Shown before touching a shortcut on the public desktop.

    Writing there needs administrator rights, so the app relaunches one
    PowerShell process through UAC instead of failing halfway.
    """

    def __init__(self, page: ft.Page, shortcut_name: str, on_continue) -> None:
        self.host_page = page
        self._on_continue = on_continue

        def proceed() -> None:
            self.host_page.pop_dialog()
            self._on_continue()

        super().__init__(
            modal=True,
            shape=ft.RoundedRectangleBorder(radius=16),
            title=ft.Row(
                [
                    ft.Icon(
                        ft.Icons.ADMIN_PANEL_SETTINGS, color=ft.Colors.PRIMARY
                    ),
                    ft.Text(
                        'Administrator rights required',
                        size=17,
                        weight=ft.FontWeight.BOLD,
                    ),
                ],
                spacing=10,
            ),
            content=ft.Container(
                width=460,
                content=ft.Column(
                    [
                        ft.Text(
                            f'{shortcut_name} is not writable by the current '
                            'user (it may live on the public desktop, or it '
                            'kept administrator-only permissions after being '
                            'moved).',
                            size=12,
                        ),
                        ft.Text(
                            'A Windows UAC prompt will appear. Approve it to apply '
                            'the change; cancelling it leaves the shortcut untouched.',
                            size=12,
                            color=MUTED,
                        ),
                    ],
                    spacing=8,
                    tight=True,
                ),
            ),
            actions=[
                ft.TextButton(
                    key='dialog:cancel',
                    content='Cancel',
                    on_click=lambda e: self.host_page.pop_dialog(),
                ),
                ft.FilledButton(
                    key='dialog:continue',
                    content='Continue',
                    icon=ft.Icons.SHIELD_OUTLINED,
                    on_click=lambda e: proceed(),
                ),
            ],
        )


class PreviewGalleryDialog(ft.AlertDialog):
    """macOS-launcher-like grid of every shortcut icon."""

    def __init__(
        self,
        page: ft.Page,
        entries: list[tuple[str, bytes | None, str]],
        on_pick,
    ) -> None:
        self.host_page = page
        self._on_pick = on_pick

        def pick(key: str) -> None:
            self.host_page.pop_dialog()
            self._on_pick(key)

        tiles: list[ft.Control] = []
        for name, png, key in entries:
            if png:
                icon_control: ft.Control = ft.Image(
                    src=png,
                    width=92,
                    height=92,
                    fit=ft.BoxFit.CONTAIN,
                )
            else:
                icon_control = ft.Icon(
                    ft.Icons.APPS_OUTLINED,
                    size=54,
                    color=ft.Colors.OUTLINE,
                )
            tiles.append(
                ft.Container(
                    key=f'gallery:{key}',
                    width=132,
                    height=164,
                    border_radius=10,
                    padding=8,
                    bgcolor=ft.Colors.with_opacity(
                        0.04, ft.Colors.ON_SURFACE
                    ),
                    alignment=ft.Alignment.CENTER,
                    on_click=lambda e, key=key: pick(key),
                    content=ft.Column(
                        [
                            ft.Container(
                                width=92,
                                height=92,
                                alignment=ft.Alignment.CENTER,
                                content=icon_control,
                            ),
                            ft.Text(
                                name,
                                size=11,
                                text_align=ft.TextAlign.CENTER,
                                max_lines=2,
                                overflow=ft.TextOverflow.ELLIPSIS,
                            ),
                        ],
                        spacing=6,
                        tight=True,
                        horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                        alignment=ft.MainAxisAlignment.CENTER,
                    ),
                )
            )

        rows: list[ft.Control] = []
        for index in range(0, len(tiles), 6):
            rows.append(ft.Row(tiles[index : index + 6], spacing=10))

        super().__init__(
            modal=True,
            bgcolor=ft.Colors.TRANSPARENT,
            elevation=0,
            content_padding=0,
            shape=ft.RoundedRectangleBorder(radius=0),
            content=SquircleContainer(
                width=920,
                padding=24,
                bgcolor=ft.Colors.SURFACE_CONTAINER_HIGHEST,
                border_radius=16,
                content=ft.Column(
                    [
                        ft.Row(
                            [
                                ft.Icon(
                                    ft.Icons.GRID_VIEW,
                                    color=ft.Colors.PRIMARY,
                                ),
                                ft.Text(
                                    'Shortcuts Gallery',
                                    size=17,
                                    weight=ft.FontWeight.BOLD,
                                ),
                                ft.Text(
                                    f'{len(entries)} items',
                                    size=11.5,
                                    color=MUTED,
                                ),
                            ],
                            spacing=10,
                        ),
                        ft.Container(
                            width=872,
                            height=540,
                            content=ft.ListView(
                                key='gallery:grid',
                                expand=True,
                                spacing=10,
                                padding=ft.Padding.all(6),
                                controls=rows,
                            ),
                        ),
                        ft.Row(
                            [
                                ft.TextButton(
                                    key='gallery:close',
                                    content='Close',
                                    on_click=lambda e: self.host_page.pop_dialog(),
                                )
                            ],
                            alignment=ft.MainAxisAlignment.END,
                        ),
                    ],
                    spacing=12,
                    tight=True,
                ),
            ),
        )
