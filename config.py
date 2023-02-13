"""Environment-backed configuration for the household pantry bot.

Every environment read happens in this module. Application code receives a
Settings instance and never touches os.environ directly.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DEFAULT_OPENAI_BASE_URL = "https://api.openai.com/v1"
DEFAULT_OPENAI_MODEL = "gpt-4o-mini"
DEFAULT_DATABASE_PATH = "data/pantry.db"
DEFAULT_HOUSEHOLD_TITLE = "Our Home"

LOG_LEVELS = frozenset({"CRITICAL", "ERROR", "WARNING", "INFO", "DEBUG"})
_TOKEN_PATTERN = re.compile(r"^(?P<bot_id>\d{5,}):(?P<secret>[A-Za-z0-9_-]{20,})$")


class ConfigError(ValueError):
    """Raised when an environment variable is missing or malformed."""


def _read(environ: Mapping[str, str], name: str, default: str | None = None) -> str | None:
    raw = environ.get(name)
    if raw is None:
        return default
    value = raw.strip()
    return value if value else default


def _parse_int(
    environ: Mapping[str, str],
    name: str,
    default: int,
    minimum: int,
    maximum: int,
) -> int:
    raw = _read(environ, name)
    if raw is None:
        return default
    try:
        value = int(raw)
    except ValueError:
        raise ConfigError(f"{name} must be an integer, received {raw!r}") from None
    if not minimum <= value <= maximum:
        raise ConfigError(f"{name} must be between {minimum} and {maximum}, received {value}")
    return value


def _parse_float(
    environ: Mapping[str, str],
    name: str,
    default: float,
    minimum: float,
    maximum: float,
) -> float:
    raw = _read(environ, name)
    if raw is None:
        return default
    try:
        value = float(raw)
    except ValueError:
        raise ConfigError(f"{name} must be a number, received {raw!r}") from None
    if not minimum <= value <= maximum:
        raise ConfigError(f"{name} must be between {minimum:g} and {maximum:g}, received {value}")
    return value


def _parse_bool(environ: Mapping[str, str], name: str, default: bool) -> bool:
    raw = _read(environ, name)
    if raw is None:
        return default
    lowered = raw.lower()
    if lowered in {"1", "true", "yes", "on"}:
        return True
    if lowered in {"0", "false", "no", "off"}:
        return False
    raise ConfigError(f"{name} must be true or false, received {raw!r}")


def _parse_allowed_ids(environ: Mapping[str, str]) -> frozenset[int]:
    raw = _read(environ, "ALLOWED_USER_IDS")
    if raw is None:
        return frozenset()
    identifiers: set[int] = set()
    for chunk in raw.split(","):
        candidate = chunk.strip()
        if not candidate:
            continue
        try:
            identifier = int(candidate)
        except ValueError:
            raise ConfigError(
                "ALLOWED_USER_IDS must be a comma-separated list of numeric Telegram user ids"
            ) from None
        if identifier <= 0:
            raise ConfigError(f"ALLOWED_USER_IDS contains a non-positive id: {identifier}")
        identifiers.add(identifier)
    return frozenset(identifiers)


@dataclass(frozen=True, slots=True)
class Settings:
    """Validated runtime configuration."""

    bot_token: str
    allowed_user_ids: frozenset[int]
    database_path: Path
    openai_base_url: str = DEFAULT_OPENAI_BASE_URL
    openai_api_key: str = ""
    openai_model: str = DEFAULT_OPENAI_MODEL
    default_household_title: str = DEFAULT_HOUSEHOLD_TITLE
    expiry_alert_hour: int = 8
    expiry_alert_minute: int = 0
    expiry_window_days: int = 3
    timezone: str = "UTC"
    log_level: str = "INFO"
    log_json: bool = True
    llm_timeout_seconds: float = 30.0
    llm_max_retries: int = 3
    environment: str = "production"

    def __post_init__(self) -> None:
        if not 0 <= self.expiry_alert_hour <= 23:
            raise ConfigError("EXPIRY_ALERT_HOUR must be between 0 and 23")
        if not 0 <= self.expiry_alert_minute <= 59:
            raise ConfigError("EXPIRY_ALERT_MINUTE must be between 0 and 59")
        if not 0 <= self.expiry_window_days <= 30:
            raise ConfigError("EXPIRY_WINDOW_DAYS must be between 0 and 30")
        if not 0.5 <= self.llm_timeout_seconds <= 300:
            raise ConfigError("LLM_TIMEOUT_SECONDS must be between 0.5 and 300")
        if not 1 <= self.llm_max_retries <= 5:
            raise ConfigError("LLM_MAX_RETRIES must be between 1 and 5")
        if self.log_level.upper() not in LOG_LEVELS:
            raise ConfigError(f"LOG_LEVEL must be one of {sorted(LOG_LEVELS)}")
        try:
            ZoneInfo(self.timezone)
        except (ZoneInfoNotFoundError, ValueError):
            raise ConfigError(f"TZ is not a known IANA time zone: {self.timezone!r}") from None
        if not str(self.database_path).strip():
            raise ConfigError("DATABASE_PATH must not be empty")

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> Settings:
        """Build settings from a mapping, defaulting to the process environment."""

        source: Mapping[str, str] = os.environ if environ is None else environ
        base_url = (
            _read(source, "OPENAI_BASE_URL", DEFAULT_OPENAI_BASE_URL)
            or DEFAULT_OPENAI_BASE_URL
        )
        return cls(
            bot_token=_read(source, "BOT_TOKEN", "") or "",
            allowed_user_ids=_parse_allowed_ids(source),
            database_path=Path(_read(source, "DATABASE_PATH", DEFAULT_DATABASE_PATH)),
            openai_base_url=base_url.rstrip("/"),
            openai_api_key=_read(source, "OPENAI_API_KEY", "") or "",
            openai_model=(
                _read(source, "OPENAI_MODEL", DEFAULT_OPENAI_MODEL)
                or DEFAULT_OPENAI_MODEL
            ),
            default_household_title=_read(
                source, "DEFAULT_HOUSEHOLD_TITLE", DEFAULT_HOUSEHOLD_TITLE
            )
            or DEFAULT_HOUSEHOLD_TITLE,
            expiry_alert_hour=_parse_int(source, "EXPIRY_ALERT_HOUR", 8, 0, 23),
            expiry_alert_minute=_parse_int(source, "EXPIRY_ALERT_MINUTE", 0, 0, 59),
            expiry_window_days=_parse_int(source, "EXPIRY_WINDOW_DAYS", 3, 0, 30),
            timezone=_read(source, "TZ", "UTC") or "UTC",
            log_level=(_read(source, "LOG_LEVEL", "INFO") or "INFO").upper(),
            log_json=_parse_bool(source, "LOG_JSON", True),
            llm_timeout_seconds=_parse_float(source, "LLM_TIMEOUT_SECONDS", 30.0, 0.5, 300.0),
            llm_max_retries=_parse_int(source, "LLM_MAX_RETRIES", 3, 1, 5),
            environment=_read(source, "ENVIRONMENT", "production") or "production",
        )

    @property
    def tzinfo(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)

    @property
    def llm_configured(self) -> bool:
        return bool(self.openai_api_key and self.openai_base_url and self.openai_model)

    def require_bot_token(self) -> str:
        token = self.bot_token.strip()
        if not token:
            raise ConfigError(
                "BOT_TOKEN is required. Create a bot with @BotFather and put the token in .env"
            )
        match = _TOKEN_PATTERN.match(token)
        if match is None:
            raise ConfigError("BOT_TOKEN does not look like a Telegram bot token")
        return token

    def is_user_allowed(self, user_id: int) -> bool:
        return user_id in self.allowed_user_ids
