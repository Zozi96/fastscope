"""FastScope — class-based controllers and ASP.NET Core / NestJS-style
dependency injection for FastAPI. Pure Python.

Status: design/spike phase. The public API is not stable yet; the working
design lives in `fastscope.di` (ported from the validated class-dependency
spike) and the FastAPI compatibility spikes under `spikes/fastapi-compat/`.
"""
from fastscope.di import Container, Inject, Lifetime, Kind, classify, dependency, scope_dependency

__version__ = "0.0.1"
__all__ = [
    "Container", "Inject", "Lifetime", "Kind", "classify", "dependency",
    "scope_dependency", "__version__",
]
