"""Typed configuration loaded from the environment and validated at startup.

Startup fails closed: a missing secret or an unsafe origin setup raises ConfigError.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Optional
from urllib.parse import urlsplit

from cryptography.fernet import Fernet

LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "[::1]"}


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class Config:
    app_url: str
    content_url: str
    data_dir: Path
    secret_key: bytes
    encryption_key: str
    credential_pepper: bytes
    dev: bool = False
    allow_public: bool = True
    max_upload_mb: int = 100
    trusted_proxies: int = 0
    docx_preview: bool = False
    mail_enabled: bool = False
    mail_host: str = ""
    mail_port: int = 465
    mail_username: str = ""
    mail_password: str = ""
    mail_encryption: str = "ssl"
    mail_from_address: str = ""
    mail_from_name: str = ""

    @property
    def app_origin(self) -> str:
        return _origin(self.app_url)

    @property
    def content_origin(self) -> str:
        return _origin(self.content_url)

    @property
    def app_host(self) -> str:
        return urlsplit(self.app_url).netloc

    @property
    def content_host(self) -> str:
        return urlsplit(self.content_url).netloc

    @property
    def db_path(self) -> Path:
        return self.data_dir / "easyshare.db"


def _origin(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}"


def _bool(value: Optional[str], default: bool) -> bool:
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _int(env: Mapping[str, str], name: str, default: int, lo: int, hi: int) -> int:
    raw = env.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be a whole number") from exc
    if not lo <= value <= hi:
        raise ConfigError(f"{name} must be between {lo} and {hi}")
    return value


def read_env_file(path: Path) -> dict[str, str]:
    """Minimal KEY=VALUE parser. Lines starting with # are ignored."""
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[key.strip()] = value
    return values


def _check_url(name: str, url: str, dev: bool) -> None:
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"} or not parts.netloc:
        raise ConfigError(f"{name} must be a full URL such as https://app.example.org")
    if parts.path not in {"", "/"} or parts.query or parts.fragment:
        raise ConfigError(f"{name} must be an origin without a path")
    if dev and parts.hostname not in {"localhost", "127.0.0.1", "::1"}:
        raise ConfigError("EASYSHARE_DEV=1 is only for loopback addresses. Set EASYSHARE_DEV=0 on a real server.")
    if parts.scheme == "http":
        if not dev:
            raise ConfigError(f"{name} must use https (set EASYSHARE_DEV=1 only for local testing)")
        if parts.hostname not in {"localhost", "127.0.0.1", "::1"}:
            raise ConfigError(f"{name} may use http only on a loopback address")


def merged_env() -> dict[str, str]:
    """Values from the env file, overridden by non-empty process environment variables.

    Docker passes every line of .env into the container, including empty ones, so an
    empty variable must not hide a value kept in the key file inside the data volume."""
    merged = dict(read_env_file(Path(os.environ.get("EASYSHARE_ENV_FILE", ".env"))))
    merged.update({key: value for key, value in os.environ.items() if value.strip()})
    return merged


def load_config(env: Optional[Mapping[str, str]] = None) -> Config:
    if env is None:
        env = merged_env()

    dev = _bool(env.get("EASYSHARE_DEV"), False)

    def required(name: str) -> str:
        value = env.get(name, "").strip()
        if not value:
            raise ConfigError(f"{name} is required. Run `easyshare init` to create a configuration.")
        return value

    app_url = required("EASYSHARE_APP_URL").rstrip("/")
    content_url = required("EASYSHARE_CONTENT_URL").rstrip("/")
    _check_url("EASYSHARE_APP_URL", app_url, dev)
    _check_url("EASYSHARE_CONTENT_URL", content_url, dev)
    if _origin(app_url) == _origin(content_url):
        raise ConfigError(
            "EASYSHARE_CONTENT_URL must be a different origin from EASYSHARE_APP_URL. "
            "Uploaded HTML is never served from the trusted application origin."
        )
    if not dev and urlsplit(app_url).hostname == urlsplit(content_url).hostname:
        raise ConfigError("EASYSHARE_CONTENT_URL must use a different host name in production")

    secret_key = required("EASYSHARE_SECRET_KEY")
    pepper = required("EASYSHARE_CREDENTIAL_PEPPER")
    encryption_key = required("EASYSHARE_ENCRYPTION_KEY")
    for name, value in (("EASYSHARE_SECRET_KEY", secret_key), ("EASYSHARE_CREDENTIAL_PEPPER", pepper)):
        if len(value) < 32:
            raise ConfigError(f"{name} must be at least 32 characters")
    if len({secret_key, pepper, encryption_key}) != 3:
        raise ConfigError("EASYSHARE_SECRET_KEY, EASYSHARE_ENCRYPTION_KEY and EASYSHARE_CREDENTIAL_PEPPER must differ")
    try:
        Fernet(encryption_key.encode())
    except Exception as exc:
        raise ConfigError("EASYSHARE_ENCRYPTION_KEY is not a valid key. Generate one with `easyshare init`.") from exc

    encryption = env.get("MAIL_ENCRYPTION", "ssl").strip().lower() or "ssl"
    if encryption == "tls":
        encryption = "starttls"
    if encryption not in {"ssl", "starttls"}:
        raise ConfigError("MAIL_ENCRYPTION must be ssl or starttls")

    return Config(
        app_url=app_url,
        content_url=content_url,
        data_dir=Path(required("EASYSHARE_DATA_DIR")).expanduser().resolve(),
        secret_key=secret_key.encode(),
        encryption_key=encryption_key,
        credential_pepper=pepper.encode(),
        dev=dev,
        allow_public=_bool(env.get("EASYSHARE_ALLOW_PUBLIC"), True),
        max_upload_mb=_int(env, "EASYSHARE_MAX_UPLOAD_MB", 100, 1, 2048),
        trusted_proxies=_int(env, "EASYSHARE_TRUSTED_PROXIES", 0, 0, 5),
        docx_preview=_bool(env.get("EASYSHARE_DOCX_PREVIEW"), False),
        mail_enabled=_bool(env.get("MAIL_ENABLED"), False),
        mail_host=env.get("MAIL_HOST", "").strip(),
        mail_port=_int(env, "MAIL_PORT", 465, 1, 65535),
        mail_username=env.get("MAIL_USERNAME", ""),
        mail_password=env.get("MAIL_PASSWORD", ""),
        mail_encryption=encryption,
        mail_from_address=env.get("MAIL_FROM_ADDRESS", "").strip(),
        mail_from_name=env.get("MAIL_FROM_NAME", "").strip(),
    )
