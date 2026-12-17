import logging

import pytest

from common.errors import AppError, InvalidInput, UpstreamError, as_app_error
from common.settings import CONFIG_EXIT_CODE, ConfigError, Retention, env_bool, env_int, env_str, env_url, load_settings

log = logging.getLogger("test")


def test_app_error_keeps_user_message_and_code():
    err = InvalidInput("Days must be between 1 and 7.")
    assert err.to_dict() == {"code": "invalid_input", "message": "Days must be between 1 and 7."}
    assert err.status == 400


def test_as_app_error_passes_app_errors_through():
    err = UpstreamError()
    assert as_app_error(err, log) is err


def test_as_app_error_uses_classifier():
    def classify(e):
        return UpstreamError("slow") if isinstance(e, TimeoutError) else None

    mapped = as_app_error(TimeoutError("x"), log, classify)
    assert mapped.user_message == "slow"


def test_as_app_error_hides_unknown_errors_behind_reference():
    err = as_app_error(ValueError("secret dsn=postgres://..."), log)
    assert type(err) is AppError
    assert "reference" in err.user_message
    assert "postgres" not in err.user_message


def test_env_helpers(monkeypatch):
    monkeypatch.setenv("X_INT", "12")
    monkeypatch.setenv("X_URL", "ftp://host")
    monkeypatch.delenv("X_MISSING", raising=False)
    assert env_int("X_INT", 1, lo=1, hi=20) == 12
    with pytest.raises(ConfigError, match="between 1 and 10"):
        env_int("X_INT", 1, lo=1, hi=10)
    with pytest.raises(ConfigError, match="X_MISSING is required"):
        env_str("X_MISSING")
    with pytest.raises(ConfigError, match="http/https URL"):
        env_url("X_URL")


@pytest.mark.parametrize(("raw", "expected"), [("true", True), (" TRUE ", True), ("False", False), ("", False)])
def test_env_bool_accepts_true_and_false(monkeypatch: pytest.MonkeyPatch, raw: str, expected: bool):
    monkeypatch.setenv("X_BOOL", raw)
    assert env_bool("X_BOOL", False) is expected


@pytest.mark.parametrize("raw", ["yes", "1", "ture", "on"])
def test_env_bool_rejects_anything_else(monkeypatch: pytest.MonkeyPatch, raw: str):
    monkeypatch.setenv("X_BOOL", raw)
    with pytest.raises(ConfigError, match="must be true or false"):
        env_bool("X_BOOL", True)


def test_load_settings_exits_with_one_clear_line(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    monkeypatch.setenv("X_DAYS", "0")
    with pytest.raises(SystemExit) as exit_info:
        load_settings(lambda: env_int("X_DAYS", 30, lo=1, hi=10))
    assert exit_info.value.code == CONFIG_EXIT_CODE
    err = capsys.readouterr().err
    assert err == "Configuration error: Environment variable X_DAYS must be between 1 and 10, got 0.\n"


def test_retention_defaults_and_overrides(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("RETENTION_DAYS", raising=False)
    monkeypatch.delenv("PENDING_RETENTION_DAYS", raising=False)
    assert Retention.from_env() == Retention(30, 90)
    monkeypatch.setenv("RETENTION_DAYS", "0")
    assert Retention.from_env() == Retention(0, 90)
