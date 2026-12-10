"""Application configuration loading and Pydantic validation."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

import yaml
from pydantic import BaseModel, Field


class AppConfig(BaseModel):
    """Global runtime configuration loaded from config.yaml."""

    agy_bin: str = "agy"
    agy_mode: str = "accept-edits"
    dangerously_skip_permissions: bool = False
    agy_timeout_sec: int = Field(default=300, ge=10)
    page_interval_sec: float = Field(default=10.0, ge=0.0)
    request_delay_sec: float = Field(default=1.5, ge=0.0)
    download_concurrency: int = Field(default=4, ge=1, le=32)
    max_aspect_ratio_before_slice: float = Field(default=2.2, gt=1.0)
    target_slice_aspect_ratio: float = Field(default=1.5, gt=0.5)
    min_tail_slice_ratio: float = Field(default=0.35, gt=0.0, lt=1.0)
    min_valid_image_dim: int = Field(default=200, ge=16)
    library_dir: str = "library"
    sessions_dir: str = "sessions"
    logs_dir: str = "logs"

    # Base directory and source file path (excluded from serialization).
    base_dir: Path = Field(default_factory=Path.cwd, exclude=True)
    config_file: Optional[Path] = Field(default=None, exclude=True)

    def resolve_path(self, raw: str | Path) -> Path:
        """Resolve a configured path relative to base_dir if not absolute."""
        p = Path(raw)
        if p.is_absolute():
            return p
        return (self.base_dir / p).resolve()

    @property
    def library_path(self) -> Path:
        return self.resolve_path(self.library_dir)

    @property
    def sessions_path(self) -> Path:
        return self.resolve_path(self.sessions_dir)

    @property
    def logs_path(self) -> Path:
        return self.resolve_path(self.logs_dir)


def load_config(config_path: Optional[str | Path] = None) -> AppConfig:
    """Load and validate configuration from YAML file (or defaults if omitted)."""
    if config_path is None:
        default_file = Path("config.yaml")
        if default_file.is_file():
            config_path = default_file
        else:
            return AppConfig(base_dir=Path.cwd().resolve())

    cfg_file = Path(config_path).resolve()
    if not cfg_file.is_file():
        raise FileNotFoundError(f"Config file not found: {cfg_file}")

    with cfg_file.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}

    if not isinstance(data, dict):
        raise ValueError(f"Invalid config YAML (expected mapping): {cfg_file}")

    return AppConfig(**data, base_dir=cfg_file.parent, config_file=cfg_file)
