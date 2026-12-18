"""Dialogs for Desktop Icon Changer."""

from __future__ import annotations

import marioflet as mf

MUTED = mf.Colors.ON_SURFACE_VARIANT


def _themed(control: mf.Control) -> mf.ShadcnTheme:
    """Dialogs render outside the main ShadcnTheme subtree, so re-apply it."""
    return mf.ShadcnTheme(content=control)


class ElevationDialog(mf.Dialog):
    """Shown before touching a shortcut on the public desktop.

    Writing there needs administrator rights, so the app relaunches one
    PowerShell process through UAC instead of failing halfway.
    """

    def __init__(self, page: mf.Page, shortcut_name: str, on_continue) -> None:
        self.host_page = page
        self._on_continue = on_continue

        def proceed() -> None:
            self.host_page.pop_dialog()
            self._on_continue()

        super().__init__(
            modal=True,
            title=mf.Row(
                [
                    mf.Icon(
                        mf.LucideIcons.SHIELD_ALERT,
                        color=mf.Colors.PRIMARY,
                    ),
                    mf.Text(
                        'Administrator rights required',
                        size=mf.FONT_SIZE_LG,
                        weight=mf.FontWeight.BOLD,
                    ),
                ],
                spacing=mf.SPACE_2,
            ),
            content=_themed(
                mf.Container(
                    width=460,
                    content=mf.Column(
                        [
                            mf.Text(
                                f'{shortcut_name} is not writable by the current '
                                'user (it may live on the public desktop, or it '
                                'kept administrator-only permissions after being '
                                'moved).',
                                size=mf.FONT_SIZE_XS,
                            ),
                            mf.Text(
                                'A Windows UAC prompt will appear. Approve it to apply '
                                'the change; cancelling it leaves the shortcut untouched.',
                                size=mf.FONT_SIZE_XS,
                                color=MUTED,
                            ),
                        ],
                        spacing=mf.SPACE_2,
                        tight=True,
                    ),
                )
            ),
            actions=[
                _themed(
                    mf.Button(
                        key='dialog:cancel',
                        content='Cancel',
                        variant=mf.ButtonVariant.OUTLINE,
                        on_click=lambda e: self.host_page.pop_dialog(),
                    )
                ),
                _themed(
                    mf.Button(
                        key='dialog:continue',
                        content='Continue',
                        leading=mf.LucideIcons.SHIELD,
                        on_click=lambda e: proceed(),
                    )
                ),
            ],
        )


class PreviewGalleryDialog(mf.Dialog):
    """macOS-launcher-like grid of every shortcut icon."""

    def __init__(
        self,
        page: mf.Page,
        entries: list[tuple[str, bytes | None, str]],
        on_pick,
    ) -> None:
        self.host_page = page
        self._on_pick = on_pick

        def pick(key: str) -> None:
            self.host_page.pop_dialog()
            self._on_pick(key)

        tiles: list[mf.Control] = []
        for name, png, key in entries:
            if png:
                icon_control: mf.Control = mf.Image(
                    src=png,
                    width=92,
                    height=92,
                    fit=mf.BoxFit.CONTAIN,
                )
            else:
                icon_control = mf.Icon(
                    mf.LucideIcons.IMAGE,
                    size=54,
                    color=mf.Colors.OUTLINE,
                )
            tiles.append(
                mf.Container(
                    key=f'gallery:{key}',
                    width=132,
                    height=164,
                    border_radius=mf.RADIUS,
                    padding=mf.SPACE_2,
                    bgcolor=mf.Colors.with_opacity(
                        0.04, mf.Colors.ON_SURFACE
                    ),
                    alignment=mf.Alignment.CENTER,
                    on_click=lambda e, key=key: pick(key),
                    content=mf.Column(
                        [
                            mf.Container(
                                width=92,
                                height=92,
                                alignment=mf.Alignment.CENTER,
                                content=icon_control,
                            ),
                            mf.Text(
                                name,
                                size=mf.FONT_SIZE_XS2,
                                text_align=mf.TextAlign.CENTER,
                                max_lines=2,
                                overflow=mf.TextOverflow.ELLIPSIS,
                            ),
                        ],
                        spacing=mf.SPACE_1,
                        tight=True,
                        horizontal_alignment=mf.CrossAxisAlignment.CENTER,
                        alignment=mf.MainAxisAlignment.CENTER,
                    ),
                )
            )

        rows: list[mf.Control] = []
        for index in range(0, len(tiles), 6):
            rows.append(mf.Row(tiles[index : index + 6], spacing=mf.SPACE_2))

        super().__init__(
            modal=True,
            title=mf.Row(
                [
                    mf.Icon(
                        mf.LucideIcons.LAYOUT_GRID,
                        color=mf.Colors.PRIMARY,
                    ),
                    mf.Text(
                        'Shortcuts Gallery',
                        size=mf.FONT_SIZE_LG,
                        weight=mf.FontWeight.BOLD,
                    ),
                    mf.Text(
                        f'{len(entries)} items',
                        size=mf.FONT_SIZE_XS,
                        color=MUTED,
                    ),
                ],
                spacing=mf.SPACE_2,
            ),
            content=_themed(
                mf.Container(
                    width=872,
                    height=540,
                    content=mf.ListView(
                        key='gallery:grid',
                        expand=True,
                        spacing=mf.SPACE_2,
                        padding=mf.Padding.all(mf.SPACE_1),
                        controls=rows,
                    ),
                )
            ),
            actions=[
                _themed(
                    mf.Button(
                        key='gallery:close',
                        content='Close',
                        variant=mf.ButtonVariant.OUTLINE,
                        on_click=lambda e: self.host_page.pop_dialog(),
                    )
                )
            ],
        )
