"""No coroutine endpoint uses its database session on the event loop.

FastAPI runs a plain `def` endpoint in its threadpool and a coroutine on the
event loop. A coroutine that queries or writes through a SQLite session blocks
the loop for as long as that takes, and a write waits up to the 30 s lock
timeout whenever another connection holds the write lock: every request and
every websocket on the server stalls with it. Four queue endpoints and the
GitHub issue webhook did exactly that (2026-12-09).

A coroutine endpoint may still take a session, as `mcp_post` does, provided
it only ever hands it to `run_in_threadpool` or `asyncio.to_thread`. This
walks every router under `loregarden.api`, so a new endpoint is covered the
day it is added.
"""

from __future__ import annotations

import ast
import importlib
import inspect
import pkgutil
import textwrap
from collections.abc import Iterator

import loregarden.api as api_package
from fastapi import APIRouter
from fastapi.dependencies.models import Dependant
from loregarden.db.session import get_session

_OFFLOADS = ("run_in_threadpool", "to_thread")


def _calls(dependant: Dependant) -> Iterator[object]:
    for dependency in dependant.dependencies:
        yield dependency.call
        yield from _calls(dependency)


def _session_params(dependant: Dependant) -> set[str]:
    return {
        d.name
        for d in dependant.dependencies
        if d.call is get_session or get_session in set(_calls(d))
    }


def _routes() -> Iterator[tuple[str, object]]:
    for info in pkgutil.iter_modules(api_package.__path__):
        module = importlib.import_module(f"{api_package.__name__}.{info.name}")
        for router in vars(module).values():
            if isinstance(
                router, APIRouter
            ):  # py-org: allow-isinstance - FastAPI's own router objects
                for route in router.routes:
                    yield module.__name__, route


def _uses_on_the_loop(endpoint, names: set[str]) -> list[str]:
    """Each use of a session parameter that is not an argument to an offload call."""
    tree = ast.parse(textwrap.dedent(inspect.getsource(endpoint)))
    offloaded: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):  # py-org: allow-isinstance - walking Python's own AST
            func = node.func
            name = (
                func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            )  # py-org: allow-isinstance - AST
            if name in _OFFLOADS:
                offloaded.update(id(arg) for arg in [*node.args, *(k.value for k in node.keywords)])
    return [
        f"line {node.lineno}"
        for node in ast.walk(tree)
        if isinstance(node, ast.Name)
        and node.id in names
        and id(node) not in offloaded  # py-org: allow-isinstance - AST
    ]


def test_the_walk_sees_the_routers() -> None:
    """Guards the guard: a walk that found nothing would pass everything."""
    assert sum(1 for _ in _routes()) > 300


def test_no_coroutine_endpoint_uses_its_session_on_the_event_loop() -> None:
    offenders = []
    for module, route in _routes():
        dependant = getattr(route, "dependant", None)
        endpoint = getattr(route, "endpoint", None)
        if dependant is None or not inspect.iscoroutinefunction(endpoint):
            continue
        names = _session_params(dependant)
        if names and (uses := _uses_on_the_loop(endpoint, names)):
            offenders.append(f"{module}.{endpoint.__name__}: {', '.join(uses)}")
    assert offenders == [], (
        "These coroutine endpoints use a database session on the event loop. Make the "
        "endpoint a plain `def`, or hand the session to `run_in_threadpool`:\n"
        + "\n".join(offenders)
    )
