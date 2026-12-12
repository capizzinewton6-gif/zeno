"""Safe primitives that real tool implementations must use (Phase 4).

* :func:`resolve_within` - reject path traversal / symlink escapes outside allowed roots.
* :func:`run_command`   - argv-only subprocess (never a shell), executable allowlist,
  metacharacter rejection, timeout, output cap and a scrubbed environment
  (no API keys / tokens inherited by child processes).

The legacy Brahma code (Z.E.N.O.zip) ran LLM-generated Python with
``subprocess.run([python, tmp.py])`` and shell=True batch files; neither pattern
is allowed in this package. Generated-code execution is deliberately not provided.
"""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, List, Mapping, Optional, Sequence, Union

SHELL_META = set(";&|`$<>\n\r")
SECRET_ENV_MARKERS = ("KEY", "TOKEN", "SECRET", "PASSWORD", "PASSWD", "CREDENTIAL")

DEFAULT_ALLOWED_EXECUTABLES = frozenset({"git", "python", "python3", "py", "pip", "where", "which", "whoami", "hostname", "ipconfig", "ping", "tasklist", "ls", "dir"})


class SecurityError(PermissionError):
    pass


def resolve_within(path: Union[str, Path], roots: Iterable[Union[str, Path]]) -> Path:
    """Resolve *path* (relative paths are taken against the first root) and require it to stay inside a root."""
    roots = [Path(r).resolve() for r in roots]
    if not roots:
        raise SecurityError("no allowed roots configured")
    p = Path(path).expanduser()
    if not p.is_absolute():
        p = roots[0] / p
    resolved = p.resolve()
    for root in roots:
        try:
            resolved.relative_to(root)
            return resolved
        except ValueError:
            continue
    raise SecurityError(f"path escapes allowed roots: {path}")


def scrubbed_env(base: Optional[Mapping[str, str]] = None) -> dict:
    env = dict(os.environ if base is None else base)
    return {k: v for k, v in env.items() if not any(m in k.upper() for m in SECRET_ENV_MARKERS)}


@dataclass
class CommandResult:
    returncode: int
    stdout: str
    stderr: str
    timed_out: bool = False


def run_command(
    argv: Union[str, Sequence[str]],
    allowed_executables: Iterable[str] = DEFAULT_ALLOWED_EXECUTABLES,
    cwd: Optional[Union[str, Path]] = None,
    timeout: float = 30.0,
    max_output: int = 64_000,
) -> CommandResult:
    if isinstance(argv, str):
        if any(c in SHELL_META for c in argv):
            raise SecurityError("shell metacharacters are not allowed")
        argv = shlex.split(argv, posix=(sys.platform != "win32"))
    argv = [str(a) for a in argv]
    if not argv:
        raise SecurityError("empty command")
    exe = Path(argv[0]).name.lower()
    for suffix in (".exe", ".cmd", ".bat"):
        if exe.endswith(suffix):
            exe = exe[: -len(suffix)]
    if exe not in {e.lower() for e in allowed_executables}:
        raise SecurityError(f"executable not allowlisted: {argv[0]}")
    resolved = shutil.which(argv[0])
    if resolved is None:
        raise FileNotFoundError(argv[0])
    # argv lists never pass through a shell, except Windows batch files which cmd.exe re-parses.
    if resolved.lower().endswith((".bat", ".cmd")) and any(c in SHELL_META | set('%^"') for a in argv for c in a):
        raise SecurityError("metacharacters are not allowed in arguments to batch files")
    try:
        proc = subprocess.run(
            [resolved, *argv[1:]], shell=False, cwd=cwd, env=scrubbed_env(), capture_output=True,
            text=True, timeout=timeout, stdin=subprocess.DEVNULL,
        )
    except subprocess.TimeoutExpired as exc:
        return CommandResult(-1, (exc.stdout or "")[:max_output] if isinstance(exc.stdout, str) else "", "timed out", True)
    return CommandResult(proc.returncode, proc.stdout[:max_output], proc.stderr[:max_output])
