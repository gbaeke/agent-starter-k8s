"""Environment variables, read once at startup, with clear messages when one is wrong."""

import os
import sys
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urlparse

CONFIG_EXIT_CODE = 2
"""Exit code for a configuration error; Jobs fail at once on it instead of retrying."""


class ConfigError(RuntimeError):
    """A missing or invalid environment variable; the process should not start."""


def env_str(name: str, default: str | None = None) -> str:
    value = os.environ.get(name, default)
    if value is None or not value.strip():
        raise ConfigError(f"Environment variable {name} is required but not set.")
    return value.strip()


def env_int(name: str, default: int, *, lo: int, hi: int) -> int:
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        value = int(raw)
    except ValueError:
        raise ConfigError(f"Environment variable {name} must be a whole number, got {raw!r}.") from None
    if not lo <= value <= hi:
        raise ConfigError(f"Environment variable {name} must be between {lo} and {hi}, got {value}.")
    return value


def env_bool(name: str, default: bool) -> bool:
    """Only `true` or `false` (any case): a typo must stop the process, not quietly mean false."""
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    value = raw.strip().lower()
    if value not in ("true", "false"):
        raise ConfigError(f"Environment variable {name} must be true or false, got {raw!r}.")
    return value == "true"


def env_url(name: str, default: str | None = None, *, schemes: tuple[str, ...] = ("http", "https")) -> str:
    value = env_str(name, default)
    parsed = urlparse(value)
    if parsed.scheme not in schemes or not parsed.netloc:
        raise ConfigError(f"Environment variable {name} must be a {'/'.join(schemes)} URL.")
    return value


def load_settings[T](factory: Callable[[], T]) -> T:
    """Run a settings factory; on a ConfigError print one clear line and exit, instead of a traceback."""
    try:
        return factory()
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        raise SystemExit(CONFIG_EXIT_CODE) from None


@dataclass(frozen=True)
class Retention:
    """How long cleanup keeps inactive conversations. One waiting for approval has its own, longer period:
    someone may still answer it, but an approval nobody answers must not stay forever. 0 = delete now."""

    days: int
    pending_days: int

    @classmethod
    def from_env(cls) -> "Retention":
        return cls(
            days=env_int("RETENTION_DAYS", 30, lo=0, hi=3650),
            pending_days=env_int("PENDING_RETENTION_DAYS", 90, lo=0, hi=3650),
        )
