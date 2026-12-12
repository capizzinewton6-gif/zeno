"""Tool execution policy (Phase 4).

Every capability call made by the orchestrator, the agent loop, the MCP
server and the GUI goes through :class:`ToolPolicy.authorize`:

* ``denied`` tools (ZENO_DENIED_TOOLS) are always refused.
* ``dangerous`` tools (code/shell execution, system modification, money,
  credentials, physical devices, deletion) are refused unless
  ``ZENO_ALLOW_DANGEROUS=true`` **and** a human confirms the specific call.
* ``sensitive`` tools (outbound messages, surveillance-type sensors, personal
  data) need a human confirmation unless allow-listed (ZENO_ALLOWED_TOOLS).
* Everything else is ``safe``.

Without an interactive confirmer (e.g. unattended daemons, MCP clients that
cannot prompt) confirmation-required calls are refused: deny by default.
All decisions are appended to an audit log with the task text redacted.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Callable, Iterable, Optional

log = logging.getLogger(__name__)


class Risk(str, Enum):
    SAFE = "safe"
    SENSITIVE = "sensitive"
    DANGEROUS = "dangerous"


DANGEROUS = {
    # code / shell / system modification
    "terminal_manager", "terminal_automation", "self_healing", "registry_cleaner", "bios_manager",
    "driver_manager", "driver_controller", "update_manager", "update_automation", "process_manager",
    "app_manager", "computer_control", "computer_settings", "power_manager", "disk_manager",
    "server_manager", "firewall_manager", "vpn_manager", "network_manager", "os_bridge", "app_bridge",
    "usb_manager", "fan_controller", "mod_manager", "save_manager", "gui_control", "keyboard_controller",
    "mouse_controller", "desktop_automation", "app_automation", "accounts_automation", "browser_automation",
    # files: destructive or exfiltration
    "file_controller", "file_automation", "file_decryptor", "file_encryptor", "file_recovery",
    "cache_cleaner", "duplicate_finder", "backup_manager", "cloud_sync", "torrent_manager", "database_manager",
    # credentials / money / identity
    "accounts_manager", "password_manager", "payment_gateway", "crypto_trader", "investment_advisor",
    "payroll_manager", "document_signer", "voice_cloner", "patent_filer", "finance_automation",
    # physical world
    "door_lock_manager", "garage_door", "security_camera", "device_controller", "smart_home",
    "thermostat_controller", "irrigation_system", "pet_feeder", "robot_vacuum",
    # covert monitoring
    "keystroke_analyzer", "network_sniffer",
}

SENSITIVE = {
    # outbound communication / publishing
    "gmail_sender", "email_manager", "email_automation", "send_message", "whatsapp_sender", "telegram_bot",
    "slack_discord", "slack_api", "discord_api", "crm_sender", "auto_responder", "twitter_manager",
    "linkedin_manager", "social_media", "social_automation", "newsletter_manager", "voice_call_manager",
    "github_api", "notion_api", "trello_api", "cloud_api", "device_sync", "appointment_booker",
    "calendar_manager", "meeting_automation", "form_filler",
    # perception of the user / personal data
    "screenshot", "screenshot_ocr", "screen_processor", "screen_recorder", "screen_watcher", "webcam_control",
    "clip_recorder", "game_stream_recorder", "audio_listener", "gps_tracker", "location_tracker",
    "phone_location", "biometric_sensor", "emotion_detector", "activity_monitor", "notification_watcher",
    "file_system_watcher", "contacts", "contact_enricher", "health_monitor",
    # network fetch / scraping / downloads
    "file_downloader", "youtube_downloader", "instagram_downloader", "data_scraper", "url_launcher",
}

Confirmer = Callable[[str, str, Risk], bool]


@dataclass(frozen=True)
class Decision:
    allowed: bool
    risk: Risk
    reason: str


def classify(tool: str) -> Risk:
    name = tool.rsplit(".", 1)[-1]
    if name in DANGEROUS:
        return Risk.DANGEROUS
    if name in SENSITIVE:
        return Risk.SENSITIVE
    return Risk.SAFE


_REDACT = [
    re.compile(r"AIza[0-9A-Za-z_\-]{20,}"),
    re.compile(r"sk-[A-Za-z0-9_\-]{16,}"),
    re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"(?i)(password|passwd|token|secret|api[_-]?key)\s*[:=]\s*\S+"),
]


def redact(text: str) -> str:
    for rx in _REDACT:
        text = rx.sub("[REDACTED]", text)
    return text


class ToolPolicy:
    def __init__(
        self,
        allowed: Iterable[str] = (),
        denied: Iterable[str] = (),
        allow_dangerous: bool = False,
        confirmer: Optional[Confirmer] = None,
        audit_path: Optional[Path] = None,
    ):
        self.allowed = {a.rsplit(".", 1)[-1] for a in allowed}
        self.denied = {d.rsplit(".", 1)[-1] for d in denied}
        self.allow_dangerous = allow_dangerous
        self.confirmer = confirmer
        self.audit_path = audit_path
        self._lock = threading.Lock()

    @classmethod
    def from_settings(cls, settings, confirmer: Optional[Confirmer] = None) -> "ToolPolicy":
        return cls(
            allowed=settings.allowed_tools,
            denied=settings.denied_tools,
            allow_dangerous=settings.allow_dangerous,
            confirmer=confirmer,
            audit_path=settings.home / "logs" / "audit.jsonl",
        )

    def authorize(self, tool: str, task: str = "") -> Decision:
        name = tool.rsplit(".", 1)[-1]
        risk = classify(name)
        if name in self.denied:
            d = Decision(False, risk, "tool is on the deny list")
        elif risk is Risk.DANGEROUS and not self.allow_dangerous:
            d = Decision(False, risk, "dangerous tool; set ZENO_ALLOW_DANGEROUS=true and confirm to enable")
        elif risk is Risk.DANGEROUS or (risk is Risk.SENSITIVE and name not in self.allowed):
            d = self._confirm(name, task, risk)
        else:
            d = Decision(True, risk, "allowed")
        self._audit(name, task, d)
        return d

    def _confirm(self, name: str, task: str, risk: Risk) -> Decision:
        if self.confirmer is None:
            return Decision(False, risk, "confirmation required but no interactive confirmer is available")
        try:
            ok = bool(self.confirmer(name, task, risk))
        except Exception as exc:
            log.warning("confirmer failed: %s", exc)
            ok = False
        return Decision(ok, risk, "confirmed by user" if ok else "declined by user")

    def _audit(self, name: str, task: str, d: Decision) -> None:
        if self.audit_path is None:
            return
        rec = {"ts": time.time(), "tool": name, "risk": d.risk.value, "allowed": d.allowed, "reason": d.reason, "task": redact(task)[:500]}
        try:
            with self._lock:
                self.audit_path.parent.mkdir(parents=True, exist_ok=True)
                with open(self.audit_path, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps(rec) + "\n")
        except OSError as exc:
            log.warning("audit log write failed: %s", exc)


def console_confirmer(name: str, task: str, risk: Risk) -> bool:
    """Interactive y/N prompt for the text UI."""
    try:
        ans = input(f"\n[{risk.value.upper()}] allow '{name}' to run: {redact(task)[:200]!r}? [y/N] ")
    except EOFError:
        return False
    return ans.strip().lower() in {"y", "yes"}
