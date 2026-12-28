"""Shared test fixtures.

The settings singleton is ``lru_cache``d, so we clear it before any test triggers a load and
point storage at throwaway paths — otherwise a stale cache from another test run would win.
"""

from __future__ import annotations

import importlib.util
import os
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from gate.config import get_settings


@pytest.fixture(scope="session", autouse=True)
def _test_env(tmp_path_factory: pytest.TempPathFactory) -> Iterator[None]:
    tmp = tmp_path_factory.mktemp("gate")
    os.environ.setdefault("ANTHROPIC_API_KEY", "test-key")
    os.environ["GATE_DB_PATH"] = str(tmp / "checkpoints.db")
    # The default suite makes no network calls. A live OTLP exporter would try to reach Langfuse
    # on every app lifespan and spend its full retry budget on shutdown's force-flush, which cost
    # a minute of wall clock before this line existed. Tests that assert on spans install their
    # own in-memory provider (tests/unit/test_tracing.py).
    os.environ["GATE_OTEL_ENABLED"] = "false"
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture(scope="session")
def mj() -> Any:
    """``tests/system/measure_judgements.py``, loaded by path because it is a script."""
    path = Path(__file__).parent / "system" / "measure_judgements.py"
    spec = importlib.util.spec_from_file_location(path.stem, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module
