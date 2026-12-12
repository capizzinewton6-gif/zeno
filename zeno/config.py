"""Single configuration and credential layer for Z.E.N.O.

Resolution order for every setting (first hit wins):

1. Process environment (``GEMINI_API_KEY``, ``ZENO_*``)
2. A ``.env`` file (``$ZENO_HOME/.env`` then ``./.env``); parsed here, no extra dependency
3. OS keyring (service ``zeno``), when the optional ``keyring`` package is installed
4. Built-in defaults

Secrets are never read from JSON files in the repository. A legacy
``config/api_keys.json`` is detected and ignored with a warning.
Secret values are wrapped in :class:`Secret` so they never leak through
``repr``/``str``/logging.
"""

from __future__ import annotations

import logging
import os
import sys
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Iterable, List, Mapping, Optional

log = logging.getLogger(__name__)

KEYRING_SERVICE = "zeno"

# Canonical secret name -> accepted aliases (legacy names from the Brahma/Z.E.N.O .env).
SECRET_ALIASES: Dict[str, List[str]] = {
    "GEMINI_API_KEY": ["GeminiAPIKey", "GOOGLE_API_KEY", "GoogleAPIKey"],
    "OPENROUTER_API_KEY": ["omnirouterAPIKey", "OPENROUTER_KEY"],
    "ANTHROPIC_API_KEY": [],
    "OPENAI_API_KEY": [],
    "DISCORD_BOT_TOKEN": ["Discord_bot_token"],
    "YOUTUBE_API_KEY": ["YoutubeAPIKey"],
    "GITHUB_TOKEN": [],
    "HUGGINGFACE_API_KEY": [],
}

PLACEHOLDERS = {"", "enter your key", "your-api-key-here", "changeme", "modelname"}


class Secret:
    """A string that refuses to print itself."""

    __slots__ = ("_value",)

    def __init__(self, value: str):
        self._value = value

    def get(self) -> str:
        return self._value

    def __bool__(self) -> bool:
        return bool(self._value)

    def __repr__(self) -> str:
        return "Secret('***')" if self._value else "Secret('')"

    __str__ = __repr__

    def masked(self) -> str:
        v = self._value
        if not v:
            return "<unset>"
        return f"{v[:4]}…({len(v)} chars)" if len(v) > 8 else "***"


def default_home() -> Path:
    env = os.environ.get("ZENO_HOME")
    if env:
        return Path(env).expanduser()
    if sys.platform == "win32":
        base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        return Path(base) / "zeno"
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / "zeno"


def parse_dotenv(text: str) -> Dict[str, str]:
    """Minimal .env parser: KEY=VALUE, optional quotes, '#' comments, 'export ' prefix."""
    out: Dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[7:]
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip()
        if not key.replace("_", "").isalnum():
            continue
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        else:
            value = value.split(" #", 1)[0].strip()
        out[key] = value
    return out


def _keyring_get(name: str) -> Optional[str]:
    if os.environ.get("ZENO_DISABLE_KEYRING") == "1":
        return None
    try:
        import keyring  # type: ignore
    except ImportError:
        return None
    try:
        return keyring.get_password(KEYRING_SERVICE, name)
    except Exception as exc:  # no backend available (headless CI etc.)
        log.debug("keyring unavailable: %s", exc)
        return None


def keyring_set(name: str, value: str) -> None:
    import keyring  # type: ignore  # raises ImportError with a clear message if missing

    keyring.set_password(KEYRING_SERVICE, name, value)


def _truthy(v: Optional[str], default: bool) -> bool:
    if v is None or v == "":
        return default
    return v.strip().lower() in {"1", "true", "yes", "on"}


def _csv(v: Optional[str]) -> List[str]:
    return [x.strip() for x in (v or "").split(",") if x.strip()]


@dataclass
class Settings:
    home: Path
    reasoning_model: str = "gemini-2.5-flash"
    fast_model: str = "gemini-2.5-flash-lite"
    # Phase 4 tool policy
    allowed_tools: List[str] = field(default_factory=list)  # extra allowlist entries
    denied_tools: List[str] = field(default_factory=list)
    allow_dangerous: bool = False  # still requires interactive confirmation
    # Phase 3 orchestration limits
    max_plan_steps: int = 12
    step_timeout_s: float = 60.0
    history_limit: int = 500
    secrets: Dict[str, Secret] = field(default_factory=dict)
    warnings: List[str] = field(default_factory=list)

    def secret(self, name: str) -> Secret:
        return self.secrets.get(name, Secret(""))

    @property
    def data_dir(self) -> Path:
        return self.home

    def ensure_dirs(self) -> None:
        for sub in ("", "memory", "logs"):
            (self.home / sub).mkdir(parents=True, exist_ok=True)

    def describe(self) -> Dict[str, str]:
        d = {
            "home": str(self.home),
            "reasoning_model": self.reasoning_model,
            "fast_model": self.fast_model,
            "allow_dangerous": str(self.allow_dangerous),
            "allowed_tools": ",".join(self.allowed_tools) or "-",
            "denied_tools": ",".join(self.denied_tools) or "-",
        }
        for name in SECRET_ALIASES:
            d[name] = self.secret(name).masked()
        return d


def _lookup(name: str, layers: Iterable[Mapping[str, str]], aliases: Iterable[str] = ()) -> Optional[str]:
    for layer in layers:
        for key in (name, *aliases):
            v = layer.get(key)
            if v is not None and v.strip().lower() not in PLACEHOLDERS:
                return v.strip()
    return None


def load_settings(env: Optional[Mapping[str, str]] = None, cwd: Optional[Path] = None) -> Settings:
    env = dict(os.environ if env is None else env)
    home = Path(env["ZENO_HOME"]).expanduser() if env.get("ZENO_HOME") else default_home()
    cwd = cwd or Path.cwd()
    warnings: List[str] = []

    dotenv: Dict[str, str] = {}
    for candidate in (home / ".env", cwd / ".env"):
        if candidate.is_file():
            try:
                for k, v in parse_dotenv(candidate.read_text(encoding="utf-8")).items():
                    dotenv.setdefault(k, v)
            except OSError as exc:
                warnings.append(f"could not read {candidate}: {exc}")

    legacy = cwd / "config" / "api_keys.json"
    if legacy.is_file():
        warnings.append(
            f"{legacy} is ignored: secrets must come from the environment, .env or keyring. "
            "Move the keys and delete the file (and rotate them if it was ever committed)."
        )

    layers = (env, dotenv)
    secrets: Dict[str, Secret] = {}
    for name, aliases in SECRET_ALIASES.items():
        value = _lookup(name, layers, aliases)
        if value is None:
            value = _keyring_get(name)
        secrets[name] = Secret(value or "")

    def setting(key: str) -> Optional[str]:
        return _lookup(key, layers)

    def int_setting(key: str, default: int) -> int:
        raw = setting(key)
        try:
            return int(raw) if raw else default
        except ValueError:
            warnings.append(f"{key}={raw!r} is not an integer; using {default}")
            return default

    s = Settings(
        home=home,
        reasoning_model=setting("ZENO_REASONING_MODEL") or "gemini-2.5-flash",
        fast_model=setting("ZENO_FAST_MODEL") or "gemini-2.5-flash-lite",
        allowed_tools=_csv(setting("ZENO_ALLOWED_TOOLS")),
        denied_tools=_csv(setting("ZENO_DENIED_TOOLS")),
        allow_dangerous=_truthy(setting("ZENO_ALLOW_DANGEROUS"), False),
        max_plan_steps=int_setting("ZENO_MAX_PLAN_STEPS", 12),
        step_timeout_s=float(int_setting("ZENO_STEP_TIMEOUT_S", 60)),
        history_limit=int_setting("ZENO_HISTORY_LIMIT", 500),
        secrets=secrets,
        warnings=warnings,
    )
    for w in warnings:
        log.warning(w)
    return s


_settings: Optional[Settings] = None
_lock = threading.Lock()


def get_settings(reload: bool = False) -> Settings:
    global _settings
    with _lock:
        if _settings is None or reload:
            _settings = load_settings()
        return _settings
