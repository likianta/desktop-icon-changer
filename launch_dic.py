"""Desktop launcher entry for Desktop Icon Changer."""

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DEFAULT_PORT = 2013


def _build_root() -> str:
    candidate = ROOT.parent.joinpath('marioflet', 'bin', 'current')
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

    os.chdir(ROOT)
    from marioflet.__main__ import pub

    port_text = os.environ.get('MARIOFLET_DEV_PORT', '').strip()
    port = int(port_text) if port_text else DEFAULT_PORT
    pub(
        script='desktop_icon_changer.app',
        port=port,
        ignore_dirs='extracted_icons',
        client_binary_path=_build_root(),
        window_size='1170x840',
        min_window_size='900x540',
    )


if __name__ == '__main__':
    main()
