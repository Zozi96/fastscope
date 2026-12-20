"""Dedicated exception types for FastScope.

The multiple-inheritance choices are deliberate: errors that replace a
plain ``ValueError``/``TypeError`` from the original spike keep those
base classes so existing ``except`` clauses and tests keep working.
"""

from __future__ import annotations


class FastScopeError(Exception):
    """Base class for every error FastScope raises on purpose."""


class RegistrationError(FastScopeError, TypeError):
    """A service registration is invalid (bad abstraction mapping,
    abstract implementation, missing factory, ...)."""


class ResolutionError(FastScopeError):
    """A service could not be resolved at runtime."""


class CaptiveDependencyError(ResolutionError, ValueError):
    """A singleton depends (transitively) on a scoped service, which
    would silently extend the scoped instance's lifetime."""


class CircularDependencyError(ResolutionError, ValueError):
    """The dependency graph contains a cycle through this target."""


class ScopeNotOpenError(FastScopeError, RuntimeError):
    """Resolution was attempted without an open DI scope — the app is
    missing ``Depends(scope_dependency(container))`` wiring."""
