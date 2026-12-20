"""Compatibility re-export: the original spike module.

The implementation now lives in focused modules — ``classification``,
``container``, ``scope``, ``bridge``, ``errors``, ``lifetimes`` — and
this module re-exports their public names so spike-era imports
(``from fastscope.di import Container, Inject, ...``) keep working.
"""
from __future__ import annotations

from fastscope.bridge import Inject, container_lifespan, scope_dependency
from fastscope.classification import (Kind, classify, dependency,
                                      validate_abstraction)
from fastscope.container import Container
from fastscope.errors import (CaptiveDependencyError,
                              CircularDependencyError, FastScopeError,
                              RegistrationError, ResolutionError,
                              ScopeNotOpenError)
from fastscope.lifetimes import Lifetime
from fastscope.scope import Scope

__all__ = [
    "CaptiveDependencyError",
    "CircularDependencyError",
    "Container",
    "FastScopeError",
    "Inject",
    "Kind",
    "Lifetime",
    "RegistrationError",
    "ResolutionError",
    "Scope",
    "ScopeNotOpenError",
    "classify",
    "container_lifespan",
    "dependency",
    "scope_dependency",
    "validate_abstraction",
]
