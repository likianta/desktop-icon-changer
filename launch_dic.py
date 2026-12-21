"""Desktop launcher entry for Desktop Icon Changer."""

import os
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent
SRC_DIR = PROJECT_ROOT / 'src'


def main() -> None:
    # The launcher starts this environment's pythonw.exe directly, so its
    # Scripts folder (where the `flet` CLI lives) is not on PATH yet.
    scripts_dir = str(Path(sys.executable).resolve().parent)
    path = os.environ.get('PATH', '')
    if scripts_dir.lower() not in path.lower().split(os.pathsep):
        os.environ['PATH'] = scripts_dir + os.pathsep + path
    if str(SRC_DIR) not in sys.path:
        sys.path.insert(0, str(SRC_DIR))
    from desktop_icon_changer.__main__ import main as run

    run()


if __name__ == '__main__':
    main()
