"""Where Desktop Icon Changer keeps its runtime files."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass
class AppPaths:
    """Runtime layout.

    Backups and extracted icons live in `extracted_icons/` next to the app;
    exclude that folder from the Flet watcher (`--ignore-dirs extracted_icons`).
    """

    home: Path

    @classmethod
    def resolve(cls) -> AppPaths:
        return cls(Path(__file__).resolve().parent)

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
        return self.home / 'icon_template.ico'

    def ensure_data_dir(self) -> None:
        self.backups_dir.mkdir(parents=True, exist_ok=True)
