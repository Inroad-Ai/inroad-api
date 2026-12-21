from __future__ import annotations

from importlib import import_module
from typing import Any

from fastapi import APIRouter

from app.journeys.registry import JOURNEYS


def load(path: str) -> Any:
    module, _, name = path.partition(":")
    return getattr(import_module(module), name)


def worker_functions() -> list[Any]:
    return [load(path) for spec in JOURNEYS.values() for path in spec.jobs]


def routers() -> list[APIRouter]:
    return [
        load(path)
        for spec in JOURNEYS.values()
        for path in (spec.router, *spec.extra_routers)
        if path
    ]
