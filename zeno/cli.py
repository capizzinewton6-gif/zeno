#!/usr/bin/env python3
"""
Z.E.N.O command line entry point.

Usage:
    zeno                              # interactive text mode
    zeno --task "..."                 # single task
    zeno --no-daemons                 # skip background daemons
    zeno config show                  # print resolved settings (secrets masked)
    zeno config set-secret NAME       # store a secret in the OS keyring
    zeno doctor                       # report capability load errors and config warnings
"""

from __future__ import annotations

import argparse
import getpass
import logging
import sys
import threading
import time


def parse_args(argv=None):
    p = argparse.ArgumentParser(prog="zeno", description="Z.E.N.O autonomous computer AI assistant")
    p.add_argument("--task", "-t", type=str, default=None, help="Single task to execute")
    p.add_argument("--no-daemons", action="store_true", help="Skip background daemons")
    p.add_argument("--verbose", "-v", action="store_true", help="Verbose logging")
    sub = p.add_subparsers(dest="command")
    cfg = sub.add_parser("config", help="Inspect or edit configuration")
    cfg_sub = cfg.add_subparsers(dest="config_command", required=True)
    cfg_sub.add_parser("show", help="Show resolved settings (secrets masked)")
    ss = cfg_sub.add_parser("set-secret", help="Store a secret in the OS keyring")
    ss.add_argument("name")
    sub.add_parser("doctor", help="Check configuration and capability loading")
    return p.parse_args(argv)


def _cmd_config(args) -> int:
    from zeno.config import SECRET_ALIASES, get_settings, keyring_set

    if args.config_command == "show":
        for k, v in get_settings().describe().items():
            print(f"{k:22} {v}")
        return 0
    if args.config_command == "set-secret":
        if args.name not in SECRET_ALIASES:
            print(f"unknown secret {args.name!r}; known: {', '.join(SECRET_ALIASES)}", file=sys.stderr)
            return 2
        try:
            keyring_set(args.name, getpass.getpass(f"{args.name}: "))
        except ImportError:
            print("install the 'secrets' extra: pip install 'zeno-assistant[secrets]'", file=sys.stderr)
            return 1
        print(f"stored {args.name} in the OS keyring (service 'zeno')")
        return 0
    return 2


def _cmd_doctor() -> int:
    from zeno import actions, ai_models, automation, autonomy, integrations, security, sensors, smart_agents
    from zeno.config import get_settings

    s = get_settings()
    problems = 0
    for w in s.warnings:
        print(f"[config] WARNING {w}")
        problems += 1
    for pkg in (actions, automation, smart_agents, sensors, autonomy, security, integrations, ai_models):
        mods = pkg.get_modules()
        errs = pkg.registry.errors()
        print(f"[{pkg.__name__}] loaded={len(mods)} errors={len(errs)}")
        for name, err in errs.items():
            print(f"    {name}: {err}")
        problems += len(errs)
    if not s.secret("GEMINI_API_KEY"):
        print("[config] GEMINI_API_KEY not set: the assistant runs with the offline fallback router")
    return 1 if problems else 0


def start_daemons(orchestrator, stop_event: threading.Event, intervals=None):
    """Run sensor / autonomy / security ticks in background threads until *stop_event* is set."""
    intervals = intervals or {"sensors": 30.0, "autonomy": 15.0, "security": 60.0}
    log = logging.getLogger("zeno.daemons")
    threads = []

    def loop(name, interval):
        while not stop_event.is_set():
            try:
                orchestrator.tick(name)
            except Exception:
                log.exception("daemon %s tick failed", name)
            stop_event.wait(interval)

    for name, interval in intervals.items():
        t = threading.Thread(target=loop, args=(name, interval), daemon=True, name=f"daemon-{name}")
        t.start()
        threads.append(t)
    log.info("background daemons started: %s", [t.name for t in threads])
    return threads


def main(argv=None) -> int:
    args = parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.WARNING, format="%(levelname)s %(name)s: %(message)s")

    if args.command == "config":
        return _cmd_config(args)
    if args.command == "doctor":
        return _cmd_doctor()

    from zeno.smart_orchestrator import SmartOrchestrator
    from zeno.text_ui import TextUI

    from zeno.policy import console_confirmer

    interactive = sys.stdin.isatty()
    orchestrator = SmartOrchestrator(confirmer=console_confirmer if interactive else None)
    stop = threading.Event()
    if not args.no_daemons:
        start_daemons(orchestrator, stop)
    try:
        if args.task:
            print(f"\nAssistant: {orchestrator.run(args.task)}\n")
            return 0
        TextUI(orchestrator).run()
        return 0
    finally:
        stop.set()
        orchestrator.close()


if __name__ == "__main__":
    sys.exit(main())
