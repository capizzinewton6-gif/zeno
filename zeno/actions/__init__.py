"""zeno.actions - 245 capability modules, auto-discovered via :mod:`zeno.registry`."""

from zeno.registry import make_package_api

registry, get_modules, get_module = make_package_api(__name__, __path__)

# Backwards-compatible aliases used by older callers.
get_actions = get_modules
get_action = get_module
