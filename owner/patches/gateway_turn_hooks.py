"""[owner] A1-5: 网关回合挂点（运行期补丁，不改官方核心文件）.

把 v2 落在 ``gateway/run_turn.py`` / ``gateway/run_turn_progress`` / ``gateway/platforms/base.py``
的三处薄挂接改为运行期 patch，复用上游已有的类方法扩展点：

1. **progress bubble 标记**：包装 ``GatewayRunner._run_agent_progress_threading``，在返回的
   progress metadata 里补 ``__hermes_progress_bubble=True``（owner auto-card 据此跳过进度气泡）。
2. **try_auto_card_on_end**：包装 ``GatewayRunner._deliver_turn_response_then_limit_offer``，
   投递最终回复前先跑 ``owner.feishu.agent_end.try_auto_card_on_end``（发卡成功则清空
   response 并置 ``agent_result["already_sent"]``，下游不再重复发文本）。
3. **C13 recap 投递门控**：包装 ``BasePlatformAdapter.on_processing_complete``（基类方法
   由上游在每轮投递结束后调用，对全部平台生效），先 ``mark_turn_delivered`` 再走原实现。

延迟应用：插件发现阶段导入 ``gateway.run`` 可能死锁（见 queue_cancel_patch 注释），因此
``apply_all()`` 在 ``gateway.run`` 尚未进入 ``sys.modules`` 时起一个守护线程等待其加载完成
后再打补丁；BasePlatformAdapter 的补丁可直接应用（gateway.platforms.base 已被插件适配器
加载）。所有补丁幂等、fail-open。
"""

from __future__ import annotations

import logging
import sys
import threading
import time

logger = logging.getLogger(__name__)

_LOCK = threading.Lock()
_APPLIED = {
    "delivery_gate": False,
    "progress_bubble": False,
    "turn_end_auto_card": False,
    "progress_explainer": False,
}
_DEFER_LOCK = threading.Lock()
_DEFER_THREAD: threading.Thread | None = None


def _runner_cls():
    gateway_run = sys.modules.get("gateway.run")
    return getattr(gateway_run, "GatewayRunner", None) if gateway_run is not None else None


def apply_delivery_gate() -> bool:
    """包装 BasePlatformAdapter.on_processing_complete → mark_turn_delivered（幂等）。"""
    try:
        from gateway.platforms.base import BasePlatformAdapter

        marker = "_owner_delivery_gate_wrapped"
        if getattr(BasePlatformAdapter, marker, False):
            _APPLIED["delivery_gate"] = True
            return True
        original = getattr(BasePlatformAdapter, "on_processing_complete", None)
        if not callable(original):
            return False

        async def _owner_on_processing_complete(self, event, outcome, _orig=original):
            try:
                source = getattr(event, "source", None)
                platform = getattr(source, "platform", None) if source is not None else None
                chat_id = getattr(source, "chat_id", "") if source is not None else ""
                if platform is not None and chat_id:
                    from owner.explainers.recap.delivery_gate import mark_turn_delivered

                    mark_turn_delivered(platform, chat_id)
            except Exception:
                logger.debug("[owner] delivery gate mark failed", exc_info=True)
            return await _orig(self, event, outcome)

        BasePlatformAdapter.on_processing_complete = _owner_on_processing_complete
        setattr(BasePlatformAdapter, marker, True)
        _APPLIED["delivery_gate"] = True
        logger.debug("owner: gateway delivery gate wrapped on BasePlatformAdapter")
        return True
    except Exception:
        logger.debug("owner: delivery gate patch skipped (fail-open)", exc_info=True)
        return False


def apply_progress_bubble_tag() -> bool:
    """包装 GatewayRunner._run_agent_progress_threading，给 progress metadata 打 owner 标记。"""
    try:
        with _LOCK:
            if _APPLIED["progress_bubble"]:
                return True
            runner_cls = _runner_cls()
            if runner_cls is None:
                return False
            original = getattr(runner_cls, "_run_agent_progress_threading", None)
            if not callable(original):
                return False

            def _owner_run_agent_progress_threading(self, source, event_message_id, native_slack, _orig=original):
                result = _orig(self, source, event_message_id, native_slack)
                try:
                    metadata, reply_to, status_metadata = result
                    tagged = dict(metadata or {})
                    tagged["__hermes_progress_bubble"] = True
                    return tagged, reply_to, status_metadata
                except Exception:
                    return result

            runner_cls._run_agent_progress_threading = _owner_run_agent_progress_threading
            _APPLIED["progress_bubble"] = True
            logger.debug("owner: progress bubble metadata tagged via runtime patch")
            return True
    except Exception:
        logger.debug("owner: progress bubble patch skipped (fail-open)", exc_info=True)
        return False


def apply_turn_end_auto_card() -> bool:
    """包装 GatewayRunner._deliver_turn_response_then_limit_offer，投递前先跑 auto-card-on-end。"""
    try:
        with _LOCK:
            if _APPLIED["turn_end_auto_card"]:
                return True
            runner_cls = _runner_cls()
            if runner_cls is None:
                return False
            original = getattr(runner_cls, "_deliver_turn_response_then_limit_offer", None)
            if not callable(original):
                return False

            async def _owner_deliver_turn_response_then_limit_offer(
                self, event, source, session_entry, session_key, run_generation,
                agent_result, agent_messages, response, footer_line, intentional_silence,
                _orig=original,
            ):
                try:
                    from owner.feishu.agent_end import try_auto_card_on_end

                    response, footer_line = await try_auto_card_on_end(
                        runner=self,
                        source=source,
                        event=event,
                        agent_result=agent_result,
                        response=response,
                        footer_line=footer_line,
                    )
                except ImportError:
                    pass
                except Exception:
                    logger.debug("[owner] auto_card_on_end failed", exc_info=True)
                return await _orig(
                    self, event, source, session_entry, session_key, run_generation,
                    agent_result, agent_messages, response, footer_line, intentional_silence,
                )

            runner_cls._deliver_turn_response_then_limit_offer = (
                _owner_deliver_turn_response_then_limit_offer
            )
            _APPLIED["turn_end_auto_card"] = True
            logger.debug("owner: turn-end auto-card hook installed on GatewayRunner")
            return True
    except Exception:
        logger.debug("owner: turn-end auto-card patch skipped (fail-open)", exc_info=True)
        return False


def apply_progress_explainer_glue() -> bool:
    """wrap ``_run_agent_start_turn_worker`` / ``_run_agent_cleanup_turn_tasks`` for progress_explainer.

    v2 在 ``gateway/run_turn.py`` 里 executor 启动前 ``install_progress_explainer(...)``、turn 清理里
    ``stop(_pe_explainer)``；v3 重放丢了这两处挂点 → 「🧭 当前进度」沉默期旁白的 tick 任务从未启动。
    这里沿用 v2 的两个调用时序（安装早于 executor、清理时 stop），改成运行期 patch 零改 core。
    """
    try:
        with _LOCK:
            if _APPLIED["progress_explainer"]:
                return True
            runner_cls = _runner_cls()
            if runner_cls is None:
                return False
            start_original = getattr(runner_cls, "_run_agent_start_turn_worker", None)
            cleanup_original = getattr(runner_cls, "_run_agent_cleanup_turn_tasks", None)
            if not callable(start_original) or not callable(cleanup_original):
                return False

            def _should_skip_progress_explainer(turn_ctx) -> bool:
                if getattr(turn_ctx, "scheduled_heartbeat", False):
                    return True
                if getattr(turn_ctx, "mute_notification_reply", False):
                    return True
                source = getattr(turn_ctx, "source", None)
                if source is not None:
                    try:
                        from gateway.bot_peer_notices import automatic_notices_allowed

                        if not automatic_notices_allowed(source):
                            return True
                    except Exception:
                        pass
                return False

            def _owner_run_agent_start_turn_worker(self, turn_ctx, run_sync, _orig=start_original):
                explainer = None
                try:
                    if (
                        getattr(turn_ctx, "_owner_progress_explainer", None) is None
                        and not _should_skip_progress_explainer(turn_ctx)
                    ):
                        from owner.explainers.progress.dispatcher import install_progress_explainer

                        explainer = install_progress_explainer(
                            runner=self,
                            agent=None,
                            source=getattr(turn_ctx, "source", None),
                            session_key=getattr(turn_ctx, "session_key", None),
                            turn_ctx=turn_ctx,
                            # v2 传 _executor_task_holder；v3 该 holder 是 _run_agent_inner 的局部量，
                            # 拿不到，改为 worker 返回后把 executor_task 直接挂上去。
                            executor_ref=None,
                            agent_holder=getattr(turn_ctx, "agent_holder", None),
                        )
                        turn_ctx._owner_progress_explainer = explainer
                except Exception:
                    logger.debug("[owner] progress_explainer install skipped", exc_info=True)
                worker = _orig(self, turn_ctx, run_sync)
                try:
                    if explainer is not None:
                        explainer._executor_ref = getattr(worker, "executor_task", None)
                except Exception:
                    logger.debug("[owner] progress_explainer executor_ref bind skipped", exc_info=True)
                return worker

            async def _owner_run_agent_cleanup_turn_tasks(self, turn_ctx, *args, **kwargs):
                try:
                    from owner.explainers.progress.dispatcher import stop as stop_progress_explainer

                    stop_progress_explainer(getattr(turn_ctx, "_owner_progress_explainer", None))
                    turn_ctx._owner_progress_explainer = None
                except Exception:
                    logger.debug("[owner] progress_explainer stop failed", exc_info=True)
                return await cleanup_original(self, turn_ctx, *args, **kwargs)

            runner_cls._run_agent_start_turn_worker = _owner_run_agent_start_turn_worker
            runner_cls._run_agent_cleanup_turn_tasks = _owner_run_agent_cleanup_turn_tasks
            _APPLIED["progress_explainer"] = True
            logger.info("owner: progress_explainer gateway glue applied")
            return True
    except Exception:
        logger.debug("owner: progress explainer patch skipped (fail-open)", exc_info=True)
        return False


def _all_applied() -> bool:
    return all(_APPLIED.values())


def _try_apply_runner_patches() -> bool:
    ok_progress = apply_progress_bubble_tag()
    ok_turn = apply_turn_end_auto_card()
    ok_pe = apply_progress_explainer_glue()
    return ok_progress and ok_turn and ok_pe


def _schedule_deferred_apply() -> None:
    """gateway.run 尚未加载时起守护线程等待它进入 sys.modules 后再补 GatewayRunner 补丁。"""
    global _DEFER_THREAD
    with _DEFER_LOCK:
        if _DEFER_THREAD is not None and _DEFER_THREAD.is_alive():
            return

        def _wait() -> None:
            deadline = time.monotonic() + 180.0
            while time.monotonic() < deadline:
                if _runner_cls() is not None:
                    if _try_apply_runner_patches():
                        logger.info("owner: deferred gateway turn hooks applied")
                        return
                time.sleep(0.5)
            logger.debug("owner: gateway turn hooks deferred apply gave up (gateway.run not loaded)")

        _DEFER_THREAD = threading.Thread(target=_wait, name="owner-gateway-turn-hooks-defer", daemon=True)
        _DEFER_THREAD.start()


def apply_all() -> bool:
    """应用全部网关回合挂点；GatewayRunner 未加载时安排延迟应用。幂等、fail-open。"""
    ok_gate = apply_delivery_gate()
    if _runner_cls() is None:
        _schedule_deferred_apply()
        return ok_gate
    ok_runner = _try_apply_runner_patches()
    return ok_gate and ok_runner
