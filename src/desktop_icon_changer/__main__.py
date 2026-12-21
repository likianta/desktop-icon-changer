"""Desktop launcher entry for Desktop Icon Changer."""

import os
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SRC_DIR = PROJECT_ROOT / 'src'
PACKAGE_DIR = Path(__file__).resolve().parent


def _build_root() -> str:
    candidate = PROJECT_ROOT.parent.joinpath('marioflet', 'bin')
    if any(
        candidate.joinpath(mode, 'marioflet.exe').is_file()
        for mode in ('debug', 'release')
    ):
        return str(candidate)
    return ''


def main() -> None:
    if sys.stdout is None:
        sys.stdout = open(os.devnull, 'w', encoding='utf-8')
    if sys.stderr is None:
        sys.stderr = open(os.devnull, 'w', encoding='utf-8')

    # The package now lives under `src/`; `marioflet pub` resolves the module
    # path relative to the working directory, so run from `src/`.
    os.chdir(SRC_DIR)
    from marioflet.__main__ import pub

    pub(
        script='desktop_icon_changer.app',
        ignore_dirs=str(PACKAGE_DIR / 'extracted_icons'),
        client_binary_path=_build_root(),
        window_size='1170x840',
        min_window_size='900x540',
    )


if __name__ == '__main__':
    main()
