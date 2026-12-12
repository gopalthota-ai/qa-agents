"""First-party plugin registry (in-process, signed by the project; third-party plugins arrive out-of-process in Phase 6)."""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

_FACTORIES: dict[str, Callable[[], Any]] = {}


def register(plugin_id: str, factory: Callable[[], Any]) -> None:
    _FACTORIES[plugin_id] = factory


def get_plugin(plugin_id: str):
    _load_first_party()
    if plugin_id not in _FACTORIES:
        raise KeyError(f"unknown plugin {plugin_id!r}; known: {sorted(_FACTORIES)}")
    return _FACTORIES[plugin_id]()


def all_plugins() -> dict[str, Any]:
    _load_first_party()
    return {k: f() for k, f in sorted(_FACTORIES.items())}


def plugins_for_capability(capability_id: str) -> list[Any]:
    return [p for p in all_plugins().values() if capability_id in p.meta.capabilities]


def _load_first_party() -> None:
    if _FACTORIES:
        return
    from plugins.hello import HelloPlugin
    from plugins.k6_plugin import K6Plugin
    from plugins.playwright_plugin import PlaywrightPlugin
    from plugins.pytest_plugin import PytestPlugin
    from plugins.vitest_plugin import VitestPlugin

    for cls in (HelloPlugin, PytestPlugin, VitestPlugin, PlaywrightPlugin, K6Plugin):
        _FACTORIES[cls.meta.id] = cls
