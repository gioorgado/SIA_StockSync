"""Settings read from the environment (.env). No secrets live in code."""
import os
from datetime import datetime, timezone

from dotenv import load_dotenv

load_dotenv()


def env(name: str, default: str = "") -> str:
    return os.getenv(name, default)


def env_int(name: str, default: int) -> int:
    return int(os.getenv(name) or default)


def now() -> datetime:
    """Current time, timezone-aware, in UTC. All stored times are UTC."""
    return datetime.now(timezone.utc)


def as_utc(dt: datetime) -> datetime:
    """Treat a time without a timezone as UTC."""
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def iso(dt: datetime | None) -> str | None:
    """e.g. 2026-10-19T06:32:10Z"""
    return as_utc(dt).strftime("%Y-%m-%dT%H:%M:%SZ") if dt else None
