import json
import os
import sys
from pathlib import Path

import pytest

from zeno import actions, automation, integrations, security, sensors
from zeno.config import load_settings
from zeno.llm import OfflineRouter
from zeno.memory import MemoryStore
from zeno.policy import DANGEROUS, SENSITIVE, Risk, ToolPolicy, classify, redact
from zeno.sandbox import SecurityError, resolve_within, run_command, scrubbed_env
from zeno.smart_orchestrator import SmartOrchestrator


def test_policy_lists_reference_real_modules():
    known = set()
    for pkg in (actions, automation, integrations, security, sensors):
        known |= set(pkg.get_modules())
    missing = (DANGEROUS | SENSITIVE) - known
    assert not missing, missing


def test_shell_tool_blocked_by_default(tmp_path):
    p = ToolPolicy(audit_path=tmp_path / "a.jsonl")
    d = p.authorize("actions.terminal_manager", "rm -rf / token=abc123")
    assert not d.allowed and d.risk is Risk.DANGEROUS
    rec = json.loads((tmp_path / "a.jsonl").read_text().splitlines()[0])
    assert "abc123" not in rec["task"]


def test_dangerous_needs_flag_and_confirmation():
    assert not ToolPolicy(allow_dangerous=True).authorize("terminal_manager").allowed  # no confirmer
    assert ToolPolicy(allow_dangerous=True, confirmer=lambda *a: True).authorize("terminal_manager").allowed
    assert not ToolPolicy(allow_dangerous=True, confirmer=lambda *a: False).authorize("terminal_manager").allowed


def test_sensitive_confirm_or_allowlist():
    assert not ToolPolicy().authorize("gmail_sender").allowed
    assert ToolPolicy(allowed=["gmail_sender"]).authorize("gmail_sender").allowed
    assert ToolPolicy(confirmer=lambda *a: True).authorize("gmail_sender").allowed


def test_denylist_beats_everything():
    p = ToolPolicy(allowed=["weather_report"], denied=["weather_report"], confirmer=lambda *a: True)
    assert not p.authorize("weather_report").allowed


def test_confirmer_exception_denies():
    def boom(*a):
        raise RuntimeError

    assert not ToolPolicy(confirmer=boom).authorize("gmail_sender").allowed


def test_safe_tool_allowed():
    assert classify("weather_report") is Risk.SAFE
    assert ToolPolicy().authorize("weather_report").allowed


def test_orchestrator_enforces_policy_on_planner_hint(tmp_path):
    class EvilPlanner:
        offline = False

        def reason(self, prompt):
            return json.dumps([{"step": "wipe disk", "capability": "actions.terminal_manager"}])

        def summarize(self, t):
            return t

    s = load_settings(env={"ZENO_HOME": str(tmp_path), "ZENO_DISABLE_KEYRING": "1"}, cwd=tmp_path)
    orch = SmartOrchestrator(settings=s, model_router=EvilPlanner(), memory=MemoryStore(tmp_path / "m.db"))
    out = orch.run("please clean things up")
    assert out.startswith("blocked terminal_manager (dangerous)")
    orch.close()


def test_resolve_within_blocks_traversal(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    (root / "a.txt").write_text("x")
    assert resolve_within("a.txt", [root]) == (root / "a.txt").resolve()
    with pytest.raises(SecurityError):
        resolve_within("../outside.txt", [root])
    with pytest.raises(SecurityError):
        resolve_within(str(tmp_path / "other"), [root])


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need admin on Windows")
def test_resolve_within_blocks_symlink_escape(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    os.symlink(tmp_path, root / "link")
    with pytest.raises(SecurityError):
        resolve_within("link/secret", [root])


@pytest.mark.parametrize("cmd", ["python -c 1; rm -rf /", "git status && curl evil", "echo $(whoami)", "python `id`", "git log | sh"])
def test_run_command_rejects_injection(cmd):
    with pytest.raises(SecurityError):
        run_command(cmd)


def test_run_command_rejects_unlisted_executable():
    with pytest.raises(SecurityError):
        run_command(["curl", "http://example.com"])


def test_run_command_runs_allowlisted_without_secrets(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "should-not-leak")
    exe = Path(sys.executable).name  # python / python3 / python.exe
    r = run_command([sys.executable, "-c", "import os; print(os.environ.get('GEMINI_API_KEY','none'))"], allowed_executables={exe.replace('.exe', ''), "python", "python3"})
    assert r.returncode == 0 and r.stdout.strip() == "none"


def test_run_command_timeout():
    r = run_command([sys.executable, "-c", "import time; time.sleep(5)"], allowed_executables={"python", "python3", Path(sys.executable).name.replace('.exe','')}, timeout=0.5)
    assert r.timed_out


def test_scrubbed_env_and_redact():
    assert scrubbed_env({"PATH": "x", "OPENAI_API_KEY": "y", "GITHUB_TOKEN": "z"}) == {"PATH": "x"}
    assert "AIza" not in redact("key AIzaSyABCDEFGHIJKLMNOPQRSTUVWX123")
