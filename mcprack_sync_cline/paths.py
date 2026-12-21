"""Cline CLI state paths. Cline keeps everything under ~/.cline, or under
$CLINE_DIR when that is set (the same variable Cline itself honours)."""

from __future__ import annotations

import os
from pathlib import Path


def cline_dir() -> Path:
    value = os.environ.get("CLINE_DIR", "").strip()
    return Path(value).expanduser() if value else Path.home() / ".cline"


def settings_dir() -> Path:
    return cline_dir() / "data" / "settings"


def mcp_settings_path() -> Path:
    return settings_dir() / "cline_mcp_settings.json"


def providers_path() -> Path:
    return settings_dir() / "providers.json"


def models_path() -> Path:
    return settings_dir() / "models.json"


def skills_dir() -> Path:
    return cline_dir() / "skills"
