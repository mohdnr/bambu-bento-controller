"""Process configuration from environment variables. Device settings live in the database."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def _bool(name: str, default: bool = False) -> bool:
    return os.environ.get(name, str(default)).strip().lower() in ("1", "true", "yes", "on")


@dataclass(frozen=True)
class Config:
    data_dir: Path
    demo_mode: bool
    cookie_secure: bool
    allowed_networks: tuple[str, ...]
    static_dir: Path | None
    secret_key: str | None
    log_level: str


def load_config() -> Config:
    os.umask(0o077)  # database and key files readable by this user only
    data_dir = Path(os.environ.get("FILTRATION_DATA_DIR", "./data")).resolve()
    data_dir.mkdir(parents=True, exist_ok=True)
    static = os.environ.get("FILTRATION_STATIC_DIR")
    nets = tuple(n.strip() for n in os.environ.get("FILTRATION_ALLOWED_NETWORKS", "").split(",") if n.strip())
    return Config(
        data_dir=data_dir,
        demo_mode=_bool("FILTRATION_DEMO_MODE"),
        cookie_secure=_bool("FILTRATION_COOKIE_SECURE"),
        allowed_networks=nets,
        static_dir=Path(static).resolve() if static else None,
        secret_key=os.environ.get("FILTRATION_SECRET_KEY") or None,
        log_level=os.environ.get("FILTRATION_LOG_LEVEL", "INFO").upper(),
    )
