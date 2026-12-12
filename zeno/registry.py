"""Thread-safe capability registry shared by every capability package.

Each capability package (``zeno.actions``, ``zeno.sensors`` ...) creates one
``CapabilityRegistry`` bound to its own ``__path__``. Discovery is lazy, runs
exactly once (guarded by a lock), and records import/instantiation failures
instead of silently swallowing them, so ``zeno doctor`` can report them.
"""

from __future__ import annotations

import importlib
import inspect
import logging
import pkgutil
import threading
from typing import Any, Dict, Iterable, Optional

log = logging.getLogger(__name__)


class CapabilityRegistry:
    def __init__(self, package: str, path: Iterable[str]):
        self.package = package
        self._path = list(path)
        self._items: Dict[str, Any] = {}
        self._errors: Dict[str, str] = {}
        self._lock = threading.RLock()
        self._discovered = False

    # -- discovery -----------------------------------------------------------
    def _discover(self) -> None:
        with self._lock:
            if self._discovered:
                return
            for _finder, modname, ispkg in pkgutil.iter_modules(self._path):
                if ispkg or modname.startswith("_"):
                    continue
                qualname = f"{self.package}.{modname}"
                try:
                    module = importlib.import_module(qualname)
                except Exception as exc:  # keep loading siblings, but record why
                    self._errors[modname] = f"import failed: {exc!r}"
                    log.warning("capability %s failed to import: %s", qualname, exc)
                    continue
                cls = _find_capability_class(module)
                if cls is None:
                    self._errors[modname] = "no capability class found"
                    continue
                try:
                    instance = cls()
                except Exception as exc:
                    self._errors[modname] = f"init failed: {exc!r}"
                    log.warning("capability %s failed to initialise: %s", qualname, exc)
                    continue
                name = instance.get_name() if hasattr(instance, "get_name") else modname
                if name in self._items:
                    self._errors[modname] = f"duplicate capability name {name!r}"
                    continue
                self._items[name] = instance
            self._discovered = True

    # -- public API ------------------------------------------------------------
    def all(self) -> Dict[str, Any]:
        self._discover()
        return dict(self._items)

    def get(self, name: str) -> Optional[Any]:
        self._discover()
        return self._items.get(name)

    def register(self, name: str, instance: Any) -> None:
        with self._lock:
            self._items[name] = instance

    def errors(self) -> Dict[str, str]:
        self._discover()
        return dict(self._errors)


def _find_capability_class(module: Any) -> Any:
    """Pick the first public class defined in *module* that has ``execute``."""
    for name, obj in inspect.getmembers(module, inspect.isclass):
        if obj.__module__ == module.__name__ and not name.startswith("_") and hasattr(obj, "execute"):
            return obj
    return None


def make_package_api(package: str, path: Iterable[str]):
    """Return (registry, get_modules, get_module) for a capability package."""
    reg = CapabilityRegistry(package, path)
    return reg, reg.all, reg.get
