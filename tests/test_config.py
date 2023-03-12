"""Settings parsing and validation."""

from __future__ import annotations

from pathlib import Path

import pytest

from config import ConfigError, Settings

TOKEN = "123456789:" + "A" * 35


def environment(**overrides: str) -> dict[str, str]:
    base = {
        "BOT_TOKEN": TOKEN,
        "ALLOWED_USER_IDS": "111, 222",
        "DATABASE_PATH": "custom.db",
        "DEFAULT_HOUSEHOLD_TITLE": "Flat 4B",
        "EXPIRY_ALERT_HOUR": "7",
        "EXPIRY_ALERT_MINUTE": "15",
        "EXPIRY_WINDOW_DAYS": "5",
        "TZ": "Europe/Berlin",
        "OPENAI_BASE_URL": "https://llm.example.test/v1/",
        "OPENAI_API_KEY": "secret-key",
        "OPENAI_MODEL": "household-model",
        "LLM_TIMEOUT_SECONDS": "12.5",
        "LLM_MAX_RETRIES": "2",
        "LOG_LEVEL": "debug",
        "LOG_JSON": "false",
    }
    base.update(overrides)
    return base


def valid_settings(**overrides) -> Settings:
    defaults = {
        "bot_token": TOKEN,
        "allowed_user_ids": frozenset({111}),
        "database_path": Path("test.db"),
    }
    defaults.update(overrides)
    return Settings(**defaults)


def test_settings_from_env_parses_allowlist_timezone_and_llm_flags() -> None:
    settings = Settings.from_env(environ=environment())

    assert settings.allowed_user_ids == frozenset({111, 222})
    assert settings.database_path == Path("custom.db")
    assert settings.expiry_alert_hour == 7
    assert settings.expiry_alert_minute == 15
    assert settings.expiry_window_days == 5
    assert settings.timezone == "Europe/Berlin"
    assert settings.tzinfo.key == "Europe/Berlin"
    assert settings.openai_base_url == "https://llm.example.test/v1"
    assert settings.llm_configured is True
    assert settings.llm_timeout_seconds == 12.5
    assert settings.llm_max_retries == 2
    assert settings.log_level == "DEBUG"
    assert settings.log_json is False
    assert settings.is_user_allowed(222) is True
    assert settings.is_user_allowed(999) is False
    assert settings.require_bot_token() == TOKEN

    fallback = Settings.from_env(environ={"BOT_TOKEN": TOKEN})
    assert fallback.allowed_user_ids == frozenset()
    assert fallback.llm_configured is False
    assert fallback.is_user_allowed(111) is False


def test_settings_reject_invalid_configuration_and_tokens(tmp_path) -> None:
    with pytest.raises(ConfigError, match="EXPIRY_ALERT_HOUR"):
        Settings.from_env(environ=environment(EXPIRY_ALERT_HOUR="24"))
    with pytest.raises(ConfigError, match="EXPIRY_ALERT_MINUTE"):
        Settings.from_env(environ=environment(EXPIRY_ALERT_MINUTE="61"))
    with pytest.raises(ConfigError, match="ALLOWED_USER_IDS"):
        Settings.from_env(environ=environment(ALLOWED_USER_IDS="111,not-a-number"))
    with pytest.raises(ConfigError, match="TZ"):
        Settings.from_env(environ=environment(TZ="Mars/Olympus"))
    with pytest.raises(ConfigError, match="LOG_LEVEL"):
        Settings.from_env(environ=environment(LOG_LEVEL="LOUD"))
    with pytest.raises(ConfigError, match="LOG_JSON"):
        Settings.from_env(environ=environment(LOG_JSON="sometimes"))
    with pytest.raises(ConfigError, match="LLM_MAX_RETRIES"):
        Settings.from_env(environ=environment(LLM_MAX_RETRIES="9"))
    with pytest.raises(ConfigError, match="EXPIRY_WINDOW_DAYS"):
        valid_settings(expiry_window_days=31)
    with pytest.raises(ConfigError, match="BOT_TOKEN is required"):
        valid_settings(bot_token="").require_bot_token()
    with pytest.raises(ConfigError, match="does not look like"):
        valid_settings(bot_token="not-a-token").require_bot_token()
    with pytest.raises(ConfigError, match="DATABASE_PATH"):
        valid_settings(database_path="")
    assert valid_settings(database_path=tmp_path / "x.db").database_path.name == "x.db"
