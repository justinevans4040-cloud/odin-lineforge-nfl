from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    root: Path

    @classmethod
    def from_root(cls, root: str | Path) -> 'Settings':
        return cls(Path(root).expanduser().resolve())

    @property
    def data_dir(self) -> Path:
        return self.root / 'data'

    @property
    def database_path(self) -> Path:
        return self.data_dir / 'odin_nfl.sqlite3'

    def ensure(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        (self.data_dir / 'raw').mkdir(exist_ok=True)
        (self.data_dir / 'reports').mkdir(exist_ok=True)
