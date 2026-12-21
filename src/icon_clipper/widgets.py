"""Small reusable controls for Icon Clipper."""

from __future__ import annotations

from pathlib import Path
from typing import Callable

import marioflet as mf


def ExportNameInput(
    *,
    value: str = '',
    placeholder: str = '$ymd-$hns',
    tooltip: str = 'Use `$ymd` and/or `$hns` to generate timestamps.',
    on_change: Callable | None = None,
    on_submit: Callable | None = None,
) -> mf.Input:
    """Filename template input. Empty means `$ymd-$hns` (date + time)."""
    return mf.Input(
        key='export:name',
        value=value,
        label='Export name',
        placeholder=placeholder,
        tooltip=tooltip,
        description=(
            'Blank uses $ymd-$hns. Illegal filename characters are removed; '
            'an existing .ico is overwritten silently.'
        ),
        on_change=on_change,
        on_submit=on_submit,
    )


def pick_image_file(initial_dir: str = '') -> str:
    """Native open dialog for the supported image formats."""
    import tkinter as tk
    from tkinter import filedialog

    root = tk.Tk()
    root.withdraw()
    root.attributes('-topmost', True)
    try:
        folder = Path(initial_dir) if initial_dir else None
        picked = filedialog.askopenfilename(
            parent=root,
            title='Select an image',
            filetypes=[
                ('Images', '*.png *.icns *.ico *.jpg *.jpeg *.webp'),
                ('PNG', '*.png'),
                ('ICNS', '*.icns'),
                ('ICO', '*.ico'),
                ('JPEG', '*.jpg *.jpeg'),
                ('WebP', '*.webp'),
                ('All files', '*.*'),
            ],
            initialdir=str(folder) if folder and folder.is_dir() else None,
        )
    finally:
        root.destroy()
    return str(picked or '')
