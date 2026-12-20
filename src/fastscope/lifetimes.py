"""Service lifetimes, mirroring ASP.NET Core / NestJS terminology."""
from __future__ import annotations

from enum import Enum


class Lifetime(str, Enum):
    """How long a resolved service lives."""

    SINGLETON = "singleton"  # one instance for the whole app/process
    SCOPED = "scoped"        # one instance per scope (= per request)
    TRANSIENT = "transient"  # a new instance on every resolution
