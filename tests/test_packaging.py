import importlib
import subprocess
import sys

import pytest

PACKAGES = ["actions", "automation", "smart_agents", "sensors", "autonomy", "security", "integrations", "ai_models"]


@pytest.mark.parametrize("pkg", PACKAGES)
def test_every_capability_module_loads(pkg):
    mod = importlib.import_module(f"zeno.{pkg}")
    loaded = mod.get_modules()
    assert loaded, f"{pkg} discovered nothing"
    assert mod.registry.errors() == {}, mod.registry.errors()


def test_expected_capability_counts():
    from zeno import actions, ai_models
    assert len(actions.get_modules()) == 245
    assert len(ai_models.get_modules()) == 10


def test_ai_model_stub_no_name_error():
    from zeno.ai_models.llm_gemini import LlmGemini
    out = LlmGemini(api_key="dummy").execute("hi")
    assert "LlmGemini" in out


def test_no_circular_imports_fresh_interpreter():
    code = "import zeno.smart_orchestrator, zeno.cli, zeno.text_ui, zeno.planner; print('ok')"
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "ok"


def test_cli_help_runs():
    out = subprocess.run([sys.executable, "-m", "zeno", "--help"], capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    assert "--task" in out.stdout
