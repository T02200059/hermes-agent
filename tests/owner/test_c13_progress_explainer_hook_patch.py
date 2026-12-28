"""C13 progress_explainer gateway glue (v2→v3 replay gap) — runtime-patch contracts.

v2 挂在 gateway/run_turn.py 的 install/stop 两处，v3 重放丢失；由
owner/patches/gateway_turn_hooks.py::apply_progress_explainer_glue 运行期补回：
``_run_agent_start_turn_worker`` 前安装、worker 返回后绑 executor_task、
``_run_agent_cleanup_turn_tasks`` 清理时 stop。
"""

from __future__ import annotations

import asyncio
import types

import pytest


def _fake_runner_cls(events, executor):
    class FakeRunner:
        def _run_agent_start_turn_worker(self, turn_ctx, run_sync):
            events.append(("worker_started",))
            return types.SimpleNamespace(executor_task=executor)

        async def _run_agent_cleanup_turn_tasks(self, turn_ctx, *, progress_task=None):
            events.append(("cleanup_original", progress_task))

    return FakeRunner


def test_glue_installs_before_worker_and_stops_on_cleanup(monkeypatch):
    from owner.patches import gateway_turn_hooks as gth
    from owner.explainers.progress import dispatcher as pe

    events: list = []
    executor = object()

    class FakeExplainer:
        def __init__(self):
            self._executor_ref = None
            self.stopped = False

    cls = _fake_runner_cls(events, executor)
    monkeypatch.setitem(gth._APPLIED, "progress_explainer", False)
    monkeypatch.setattr(gth, "_runner_cls", lambda: cls)
    monkeypatch.setattr(
        pe,
        "install_progress_explainer",
        lambda **kw: (events.append(("install", kw["session_key"], kw["executor_ref"])) or FakeExplainer()),
    )
    monkeypatch.setattr(
        pe,
        "stop",
        lambda exp: (events.append(("stop", type(exp).__name__ if exp else None)),
                     setattr(exp, "stopped", True) if exp else None),
    )

    assert gth.apply_progress_explainer_glue() is True
    wrapped_start = cls._run_agent_start_turn_worker
    # 幂等：二次 apply 不重复包装
    assert gth.apply_progress_explainer_glue() is True
    assert cls._run_agent_start_turn_worker is wrapped_start

    ctx = types.SimpleNamespace(
        source=types.SimpleNamespace(platform="feishu", chat_id="oc_x"),
        session_key="sk-1",
        agent_holder=[None],
        message="hi",
    )
    runner = cls()
    worker = runner._run_agent_start_turn_worker(ctx, lambda: None)
    assert worker.executor_task is executor
    exp = ctx._owner_progress_explainer
    assert isinstance(exp, FakeExplainer)
    assert exp._executor_ref is executor

    asyncio.run(runner._run_agent_cleanup_turn_tasks(ctx, progress_task="P"))
    assert exp.stopped is True
    assert ctx._owner_progress_explainer is None

    assert events == [
        ("install", "sk-1", None),
        ("worker_started",),
        ("stop", "FakeExplainer"),
        ("cleanup_original", "P"),
    ]


def test_glue_fail_open_when_dispatcher_raises(monkeypatch):
    from owner.patches import gateway_turn_hooks as gth
    from owner.explainers.progress import dispatcher as pe

    events: list = []
    executor = object()

    cls = _fake_runner_cls(events, executor)
    monkeypatch.setitem(gth._APPLIED, "progress_explainer", False)
    monkeypatch.setattr(gth, "_runner_cls", lambda: cls)

    def boom(**kw):
        raise RuntimeError("dispatcher exploded")

    monkeypatch.setattr(pe, "install_progress_explainer", boom)

    assert gth.apply_progress_explainer_glue() is True
    ctx = types.SimpleNamespace(session_key="sk-1", agent_holder=[None], source=None, message="hi")
    worker = cls()._run_agent_start_turn_worker(ctx, lambda: None)
    # 安装异常被吞，worker 照常启动
    assert worker.executor_task is executor
    assert events == [("worker_started",)]


def test_glue_skipped_when_seams_absent(monkeypatch):
    from owner.patches import gateway_turn_hooks as gth

    monkeypatch.setitem(gth._APPLIED, "progress_explainer", False)

    class NoSeams:
        pass

    monkeypatch.setattr(gth, "_runner_cls", lambda: NoSeams)
    assert gth.apply_progress_explainer_glue() is False
    assert gth._APPLIED["progress_explainer"] is False


def test_glue_skips_heartbeat_and_muted_turns(monkeypatch):
    from owner.patches import gateway_turn_hooks as gth
    from owner.explainers.progress import dispatcher as pe

    events: list = []
    executor = object()
    cls = _fake_runner_cls(events, executor)
    monkeypatch.setitem(gth._APPLIED, "progress_explainer", False)
    monkeypatch.setattr(gth, "_runner_cls", lambda: cls)

    installed = []
    monkeypatch.setattr(pe, "install_progress_explainer", lambda **kw: installed.append(kw) or object())

    assert gth.apply_progress_explainer_glue() is True
    runner = cls()
    for extra in ({"scheduled_heartbeat": True}, {"mute_notification_reply": True}):
        ctx = types.SimpleNamespace(
            source=types.SimpleNamespace(platform="feishu", chat_id="oc_x"),
            session_key="sk-quiet",
            agent_holder=[None],
            message="hi",
            **extra,
        )
        runner._run_agent_start_turn_worker(ctx, lambda: None)
        assert getattr(ctx, "_owner_progress_explainer", None) is None
    assert installed == []
