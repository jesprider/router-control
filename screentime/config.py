"""Settings read from environment variables (see .env.example)."""

from __future__ import annotations

import os
import secrets
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping
from zoneinfo import ZoneInfo


def _bool(value: str | None, default: bool) -> bool:
    if value is None or value == "":
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    db_path: Path
    tz: ZoneInfo
    router_mode: str
    router_host: str
    router_username: str
    router_password: str
    router_use_https: bool
    router_verify_ssl: bool
    secret_key: str
    app_port: int = 8700
    reconcile_interval: int = 60
    backup_keep: int = 14
    tv_mode: str = "webos"

    @property
    def backup_dir(self) -> Path:
        return self.data_dir / "backups"

    def __repr__(self) -> str:  # never print secrets
        return f"Settings(data_dir={self.data_dir}, router_mode={self.router_mode}, router_host={self.router_host})"

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "Settings":
        env = os.environ if env is None else env
        data_dir = Path(env.get("DATA_DIR", "/data" if Path("/data").is_dir() else "./data")).resolve()
        data_dir.mkdir(parents=True, exist_ok=True)
        mode = env.get("ROUTER_MODE", "fake").strip().lower()
        if mode not in ("fake", "tplink"):
            raise ValueError("ROUTER_MODE must be 'fake' or 'tplink'")
        tv_mode = (env.get("TV_MODE") or "webos").strip().lower()
        if tv_mode not in ("webos", "fake"):
            raise ValueError("TV_MODE must be 'webos' or 'fake'")
        if mode == "tplink" and not env.get("ROUTER_PASSWORD"):
            raise ValueError("ROUTER_PASSWORD is required when ROUTER_MODE=tplink")
        return cls(
            data_dir=data_dir,
            db_path=data_dir / "screentime.db",
            tz=ZoneInfo(env.get("TZ", "Europe/Berlin") or "Europe/Berlin"),
            router_mode=mode,
            router_host=env.get("ROUTER_HOST", "192.168.0.1"),
            router_username=env.get("ROUTER_USERNAME", "admin"),
            router_password=env.get("ROUTER_PASSWORD", ""),
            router_use_https=_bool(env.get("ROUTER_USE_HTTPS"), False),
            router_verify_ssl=_bool(env.get("ROUTER_VERIFY_SSL"), False),
            secret_key=env.get("SECRET_KEY") or _stored_secret(data_dir),
            app_port=int(env.get("APP_PORT", "8700")),
            reconcile_interval=int(env.get("RECONCILE_INTERVAL", "60")),
            backup_keep=int(env.get("BACKUP_KEEP", "14") or "14"),
            tv_mode=tv_mode,
        )


def _stored_secret(data_dir: Path) -> str:
    """Generate a cookie-signing key once and keep it in the data folder."""
    path = data_dir / "secret_key"
    if path.exists():
        return path.read_text().strip()
    key = secrets.token_urlsafe(48)
    path.write_text(key)
    path.chmod(0o600)
    return key
