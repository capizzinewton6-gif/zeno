#!/usr/bin/env python3
"""
smart_orchestrator.py - the central brain.

Routes a natural-language objective through planning -> capability execution
-> response, with bounded steps, per-step timeouts, error isolation and
persistent (bounded) memory.
"""

from __future__ import annotations

import concurrent.futures as cf
import json
import logging
import re
import threading
from typing import Any, Dict, List, Optional

from zeno import actions, ai_models, automation, autonomy, integrations, security, sensors, smart_agents
from zeno.config import Settings, get_settings
from zeno.llm import ModelRouter, build_router
from zeno.planner import Orchestrator
from zeno.policy import Confirmer, ToolPolicy

log = logging.getLogger(__name__)

CAPABILITY_KEYWORDS: Dict[str, List[str]] = {
    "actions.gmail_sender": ["send email", "email"],
    "actions.calendar_manager": ["schedule", "calendar", "meeting"],
    "actions.reminder": ["remind me", "reminder"],
    "actions.web_search": ["search", "google", "look up", "find online"],
    "actions.url_launcher": ["open url", "open website", "open link", "go to"],
    "actions.file_controller": ["create file", "move file", "copy file", "delete file"],
    "actions.terminal_manager": ["run command", "terminal", "shell", "bash"],
    "actions.system_monitor": ["system status", "cpu", "ram", "monitor"],
    "actions.screenshot": ["screenshot", "capture screen"],
    "actions.music_player": ["play music"],
    "actions.weather_report": ["weather", "forecast"],
    "actions.translation_service": ["translate"],
    "actions.qr_generator": ["qr code"],
}
_KEYWORD_RE = {cap: re.compile(r"\b(" + "|".join(re.escape(k) for k in kws) + r")\b") for cap, kws in CAPABILITY_KEYWORDS.items()}


class SmartOrchestrator:
    """Central brain that routes objectives to the right capabilities."""

    def __init__(
        self,
        settings: Optional[Settings] = None,
        model_router: Optional[ModelRouter] = None,
        memory=None,
        max_workers: int = 4,
        policy: Optional[ToolPolicy] = None,
        confirmer: Optional[Confirmer] = None,
    ):
        self.settings = settings or get_settings()
        self.model_router = model_router or build_router(self.settings)
        if not isinstance(self.model_router, ModelRouter):
            raise TypeError("model_router must implement reason() and summarize()")

        self.ai_models = ai_models.get_modules()
        self.integrations = integrations.get_modules()
        self.actions = actions.get_modules()
        self.automation = automation.get_modules()
        self.smart_agents = smart_agents.get_modules()
        self.sensors = sensors.get_modules()
        self.autonomy = autonomy.get_modules()
        self.security = security.get_modules()

        self.policy = policy or ToolPolicy.from_settings(self.settings, confirmer=confirmer)
        self.planner = Orchestrator(model_router=self.model_router, max_steps=self.settings.max_plan_steps)
        self._memory = memory
        self._pool = cf.ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="zeno-step")
        self._run_lock = threading.Lock()  # one objective at a time; capabilities are not re-entrant
        self._closed = False
        log.info(
            "loaded actions=%d automation=%d agents=%d sensors=%d autonomy=%d security=%d integrations=%d ai_models=%d",
            len(self.actions), len(self.automation), len(self.smart_agents), len(self.sensors),
            len(self.autonomy), len(self.security), len(self.integrations), len(self.ai_models),
        )

    # -- memory (lazy so tests/CLI help never touch disk) -------------------
    @property
    def memory(self):
        if self._memory is None:
            from zeno.memory import MemoryStore

            self._memory = MemoryStore()
        return self._memory

    def capability_names(self) -> List[str]:
        return [f"actions.{n}" for n in self.actions] + [f"automation.{n}" for n in self.automation]

    # -- public API ---------------------------------------------------------
    def run(self, objective: str) -> str:
        if self._closed:
            raise RuntimeError("orchestrator is closed")
        objective = (objective or "").strip()
        if not objective:
            return "Nothing to do."
        with self._run_lock:
            self.memory.add_message("user", objective)
            steps = self.planner.plan(objective, capabilities=self.capability_names())
            results: List[str] = []
            for step in steps:
                capability = self._route(step)
                results.append(self._execute(capability, step.get("step") or objective, step))
            answer = self._summarize(objective, results)
            self.memory.add_message("assistant", answer)
            return answer

    def tick(self, layer: str) -> int:
        """Called by background daemons: run ``tick()`` on every module of *layer* that has one."""
        registry = {"sensors": self.sensors, "autonomy": self.autonomy, "security": self.security}.get(layer, {})
        ran = 0
        for name, mod in registry.items():
            fn = getattr(mod, "tick", None)
            if callable(fn):
                try:
                    fn()
                    ran += 1
                except Exception:
                    log.exception("%s.%s tick failed", layer, name)
        return ran

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._pool.shutdown(wait=False, cancel_futures=True)
        if self._memory is not None:
            self._memory.close()

    # -- routing ------------------------------------------------------------
    def _lookup(self, key: str) -> Optional[Any]:
        pkg, _, name = key.partition(".")
        if not name:
            return self.actions.get(key) or self.automation.get(key)
        return {"actions": self.actions, "automation": self.automation}.get(pkg, {}).get(name)

    def _route(self, step: Dict[str, Any]) -> Optional[Any]:
        hint = step.get("capability")
        if hint:
            found = self._lookup(hint)
            if found:
                return found
        text = (step.get("step") or "").lower()
        for cap_key, rx in _KEYWORD_RE.items():
            if rx.search(text):
                found = self._lookup(cap_key)
                if found:
                    return found
        return None

    def _execute(self, capability: Any, task: str, step: Optional[Dict[str, Any]] = None) -> str:
        if capability is None:
            fn, args = self.model_router.reason, (task,)
        else:
            tool = getattr(capability, "name", type(capability).__name__)
            decision = self.policy.authorize(tool, task)
            if not decision.allowed:
                return f"blocked {tool} ({decision.risk.value}): {decision.reason}"
            fn, args = capability.execute, (task, {"args": (step or {}).get("args")})
        try:
            result = self._pool.submit(fn, *args).result(timeout=self.settings.step_timeout_s)
        except cf.TimeoutError:
            name = getattr(capability, "name", "model")
            log.warning("step timed out after %ss in %s", self.settings.step_timeout_s, name)
            return f"{name} timed out after {self.settings.step_timeout_s:.0f}s"
        except Exception as exc:
            log.exception("step failed")
            return f"capability error: {exc}"
        if isinstance(result, dict):
            return str(result.get("status", json.dumps(result, default=str)))
        return str(result)

    def _summarize(self, objective: str, results: List[str]) -> str:
        if len(results) == 1:
            return results[0]
        joined = " | ".join(results)
        try:
            return self.model_router.summarize(joined)
        except Exception as exc:
            log.warning("summarize failed: %s", exc)
            return joined
