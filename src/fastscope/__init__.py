"""FastScope — class-based controllers and ASP.NET Core / NestJS-style
dependency injection for FastAPI. Pure Python.

See COMPAT.md for the FastAPI compatibility matrix and the integration
contract this implementation follows.
"""
from fastscope.bridge import Inject, container_lifespan, scope_dependency
from fastscope.controllers import (controller, delete, get, head, options,
                                   patch, post, put, route, websocket)
from fastscope.classification import Kind, classify, dependency
from fastscope.container import Container
from fastscope.errors import (CaptiveDependencyError,
                              CircularDependencyError, FastScopeError,
                              RegistrationError, ResolutionError,
                              ScopeNotOpenError)
from fastscope.lifetimes import Lifetime
from fastscope.scope import Scope

__version__ = "0.1.0"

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
    "__version__",
    "classify",
    "controller",
    "delete",
    "get",
    "head",
    "options",
    "patch",
    "post",
    "put",
    "route",
    "websocket",
    "container_lifespan",
    "dependency",
    "scope_dependency",
]
