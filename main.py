#!/usr/bin/env python3
"""Compatibility shim: ``python main.py`` still works. Prefer ``zeno`` / ``python -m zeno``."""

from zeno.cli import main

if __name__ == "__main__":
    main()
