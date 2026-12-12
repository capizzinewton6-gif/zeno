"""zeno.integrations - 15 capability modules, auto-discovered via :mod:`zeno.registry`."""

from zeno.registry import make_package_api

registry, get_modules, get_module = make_package_api(__name__, __path__)
