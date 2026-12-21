"""Desktop launcher entry for Icon Clipper."""

import os
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SRC_DIR = PROJECT_ROOT / 'src'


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

    os.chdir(SRC_DIR)
    from marioflet.__main__ import pub

    pub(
        script='icon_clipper.app',
        ignore_dirs=str(PROJECT_ROOT / 'data'),
        client_binary_path=_build_root(),
        window_size='1180x860',
        min_window_size='960x640',
    )


if __name__ == '__main__':
    main()
