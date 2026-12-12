import json
import threading
import time

import pytest

from zeno.config import load_settings
from zeno.llm import GeminiRouter, LLMError, OfflineRouter
from zeno.memory import MemoryStore
from zeno.planner import Orchestrator
from zeno.smart_orchestrator import SmartOrchestrator


class FakeRouter:
    offline = False

    def __init__(self, plan=None, fail=False):
        self.plan = plan
        self.fail = fail
        self.calls = 0

    def reason(self, prompt):
        self.calls += 1
        if self.fail:
            raise RuntimeError("boom")
        if "Return only JSON" in prompt and self.plan is not None:
            return json.dumps(self.plan)
        return f"answer:{prompt[:20]}"

    def summarize(self, text):
        return "summary:" + text


@pytest.fixture
def settings(tmp_path):
    return load_settings(env={"ZENO_HOME": str(tmp_path), "ZENO_DISABLE_KEYRING": "1", "ZENO_STEP_TIMEOUT_S": "2"}, cwd=tmp_path)


def make(settings, router, tmp_path):
    return SmartOrchestrator(settings=settings, model_router=router, memory=MemoryStore(tmp_path / "m.db", history_limit=10))


def test_offline_run_no_longer_crashes(settings, tmp_path):
    # Before: the stub AiModelRouter had no .reason() -> AttributeError for any unroutable task.
    orch = make(settings, OfflineRouter(), tmp_path)
    assert orch.run("hello there") == "hello there"
    orch.close()


def test_planner_json_and_cap(settings):
    plan = [{"step": f"s{i}", "capability": "actions.web_search"} for i in range(50)]
    steps = Orchestrator(FakeRouter(plan), max_steps=5).plan("x")
    assert len(steps) == 5 and steps[0]["capability"] == "actions.web_search"


def test_planner_rejects_non_string_capability():
    steps = Orchestrator(FakeRouter([{"step": "a", "capability": {"evil": 1}}])).plan("x")
    assert steps[0]["capability"] is None


def test_planner_llm_failure_falls_back():
    assert Orchestrator(FakeRouter(fail=True)).plan("do it") == [{"step": "do it", "capability": None, "args": None}]


def test_keyword_routing_uses_word_boundaries(settings, tmp_path):
    orch = make(settings, OfflineRouter(), tmp_path)
    assert orch._route({"step": "what's the weather"}).name == "weather_report"
    # 'program' contains 'ram' but must not route to the system monitor
    assert orch._route({"step": "write a program"}) is None
    orch.close()


def test_step_timeout_and_error_isolation(settings, tmp_path):
    class Slow:
        name = "slow"

        def execute(self, task, context=None):
            time.sleep(5)

    class Broken:
        name = "broken"

        def execute(self, task, context=None):
            raise ValueError("bad")

    orch = make(settings, OfflineRouter(), tmp_path)
    t0 = time.time()
    assert "timed out" in orch._execute(Slow(), "x")
    assert time.time() - t0 < 4
    assert orch._execute(Broken(), "x") == "capability error: bad"
    orch.close()


def test_memory_is_bounded_and_threadsafe(tmp_path):
    store = MemoryStore(tmp_path / "m.db", history_limit=50, max_entry_chars=100)

    def writer(i):
        for j in range(40):
            store.add_message("user", f"{i}-{j}" + "x" * 500)

    threads = [threading.Thread(target=writer, args=(i,)) for i in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert store.history_count() == 50
    assert all(len(r["content"]) <= 100 + len("…[truncated]") for r in store.recent(50))
    store.set_fact("name", {"v": 1})
    assert store.get_fact("name") == {"v": 1}
    store.close()
    with pytest.raises(RuntimeError):
        store.recent()


def test_run_records_history(settings, tmp_path):
    orch = make(settings, FakeRouter(plan=[{"step": "a"}, {"step": "b"}]), tmp_path)
    out = orch.run("multi step")
    assert out.startswith("summary:")
    roles = [m["role"] for m in orch.memory.recent()]
    assert roles == ["user", "assistant"]
    orch.close()


def test_closed_orchestrator_refuses(settings, tmp_path):
    orch = make(settings, OfflineRouter(), tmp_path)
    orch.close()
    with pytest.raises(RuntimeError):
        orch.run("x")


def test_daemon_ticks_stop_cleanly(settings, tmp_path):
    from zeno.cli import start_daemons

    orch = make(settings, OfflineRouter(), tmp_path)
    stop = threading.Event()
    threads = start_daemons(orch, stop, intervals={"sensors": 0.01, "autonomy": 0.01})
    time.sleep(0.05)
    stop.set()
    for t in threads:
        t.join(timeout=1)
        assert not t.is_alive()
    orch.close()


def test_gemini_router_retries_and_hides_key():
    calls = []

    def transport(url, headers, body, timeout):
        calls.append(headers["x-goog-api-key"])
        if len(calls) == 1:
            raise LLMError("HTTP 503: busy")
        return {"candidates": [{"content": {"parts": [{"text": "hi"}]}}]}

    r = GeminiRouter("SECRETKEY123", transport=transport, retries=2)
    assert r.reason("x") == "hi" and len(calls) == 2
    assert "SECRETKEY" not in repr(r)


def test_gemini_router_no_retry_on_auth_error():
    n = []

    def transport(*a):
        n.append(1)
        raise LLMError("HTTP 403: denied")

    with pytest.raises(LLMError):
        GeminiRouter("k", transport=transport).reason("x")
    assert len(n) == 1
