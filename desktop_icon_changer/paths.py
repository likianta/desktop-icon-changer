"""Where Desktop Icon Changer keeps its runtime files."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass
class AppPaths:
    """Runtime layout.

    Backups and extracted icons live in `extracted_icons/` at the project
    root (next to the `desktop_icon_changer` package); exclude that folder
    from the Flet watcher (`--ignore-dirs extracted_icons`).
    """

    home: Path
    package_dir: Path

    @classmethod
    def resolve(cls) -> AppPaths:
        package_dir = Path(__file__).resolve().parent
        return cls(home=package_dir.parent, package_dir=package_dir)

    @property
    def data_dir(self) -> Path:
        return self.home / 'extracted_icons'

    @property
    def backups_dir(self) -> Path:
        return self.data_dir / 'backups'

    @property
    def icons_dir(self) -> Path:
        return self.data_dir / 'icons'

    @property
    def template_icon(self) -> Path:
        return self.package_dir / 'icon_template.ico'

    @property
    def badge_state_file(self) -> Path:
        return self.data_dir / 'shortcut_badge.json'

    @property
    def blank_badge_icon(self) -> Path:
        return self.data_dir / 'blank_shortcut_badge.ico'

    def ensure_data_dir(self) -> None:
        self.backups_dir.mkdir(parents=True, exist_ok=True)
