import ast
from importlib import import_module
from pathlib import Path

import pytest
from pydantic import BaseModel

from app.journeys import loader
from app.journeys.registry import JOURNEYS

_APP = Path(__file__).resolve().parents[1] / "app"


@pytest.mark.parametrize("key", sorted(JOURNEYS))
def test_every_spec_is_complete(key):
    spec = JOURNEYS[key]
    assert spec.key == key and spec.label
    assert issubclass(spec.intent_model, BaseModel)
    # A journey with no search yet has no run kinds and no pipelines.
    assert set(spec.pipelines) == set(spec.run_kinds)
    assert set(spec.profile_fields) <= set(spec.intent_model.model_fields)
    assert set(spec.pipelines.values()) <= spec.job_names()
    for path in (*spec.jobs, *filter(None, [spec.router, spec.snapshot_builder])):
        assert callable(loader.load(path)) or loader.load(path) is not None


def test_run_kinds_are_unique_across_journeys():
    kinds = [kind for spec in JOURNEYS.values() for kind in spec.run_kinds]
    assert len(kinds) == len(set(kinds))


def _imports(path: Path) -> set[str]:
    found = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.ImportFrom) and node.module:
            found.add(node.module)
            found.update(f"{node.module}.{alias.name}" for alias in node.names)
        elif isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
    return found


@pytest.mark.parametrize("key", sorted(JOURNEYS))
def test_a_journey_never_imports_another_journey(key):
    others = {other for other in JOURNEYS if other != key}
    for path in (_APP / "journeys" / key).rglob("*.py"):
        for name in _imports(path):
            assert not any(
                name == f"app.journeys.{other}" or name.startswith(f"app.journeys.{other}.")
                for other in others
            ), f"{path.name} imports {name}"


def test_the_goals_core_reaches_journeys_only_through_the_registry():
    allowed = {"app.journeys", "app.journeys.registry", "app.journeys.spec", "app.journeys.loader"}
    for path in (_APP / "goals").rglob("*.py"):
        for name in _imports(path):
            if name.startswith("app.journeys"):
                assert name in allowed or name.rsplit(".", 1)[0] in allowed, (
                    f"{path.name} imports {name}"
                )


def test_the_worker_registers_every_journey_job():
    worker = import_module("app.jobs.worker")
    names = {
        getattr(f, "name", getattr(f, "__name__", None)) for f in worker.WorkerSettings.functions
    }
    for spec in JOURNEYS.values():
        assert spec.job_names() <= names
