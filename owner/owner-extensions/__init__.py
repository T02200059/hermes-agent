"""[owner] Plugin entry: registers owner slash commands and runtime hooks."""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)


def register(ctx) -> None:
    """Register owner plugin commands and hooks. Idempotent per discovery load."""
    try:
        from owner.commands.providers import handle_providers_command

        ctx.register_command(
            "providers",
            handle_providers_command,
            description="List configured providers",
        )
        logger.debug("owner: /providers registered via plugin command")
    except Exception:
        logger.warning("owner: /providers registration failed", exc_info=True)

    # [owner] C12-feishu-guide: interactive guide card for queue/steer/goal/subgoal/background
    try:
        from owner.commands.feishu_guide import handle_feishu_guide_command

        ctx.register_command(
            "feishu-guide",
            handle_feishu_guide_command,
            description="Feishu interactive guide card (queue/steer/goal/subgoal/background)",
            busy_policy="dispatch",
        )
        logger.debug("owner: /feishu-guide registered via plugin command")
    except Exception:
        logger.warning("owner: /feishu-guide registration failed", exc_info=True)

    try:
        from owner.explainers.recap import handle_recap_command

        ctx.register_command(
            "recap",
            handle_recap_command,
            description="Summarize this chat (notice card; not written to agent history)",
        )
        logger.debug("owner: /recap registered via plugin command")
    except Exception:
        logger.warning("owner: /recap registration failed", exc_info=True)

    # [owner] plain: active review of the latest turn + plain-language rewrite.
    try:
        from owner.explainers.plain import handle_plain_command

        ctx.register_command(
            "plain",
            handle_plain_command,
            description="Review this turn and rewrite the reply in plain language (notice card)",
        )
        logger.debug("owner: /plain registered via plugin command")
    except Exception:
        logger.warning("owner: /plain registration failed", exc_info=True)

    # [owner] C14: output_guard + stream_guard
    try:
        from owner.output_guard import register_hooks as _register_output_guard

        _register_output_guard(ctx)
    except Exception:
        logger.warning("owner: output_guard registration failed", exc_info=True)
    try:
        from owner.stream_guard import register_hooks as _register_stream_guard

        _register_stream_guard(ctx)
    except Exception:
        logger.warning("owner: stream_guard registration failed", exc_info=True)

    # [owner] C13: progress + english + recap explainers
    try:
        from owner.explainers.progress import register_hooks as _register_progress_explainer

        _register_progress_explainer(ctx)
    except Exception:
        logger.warning("owner: progress_explainer registration failed", exc_info=True)
    try:
        from owner.explainers.english import register_hooks as _register_english_explainer

        _register_english_explainer(ctx)
    except Exception:
        logger.warning("owner: english_explainer registration failed", exc_info=True)

    # [owner] C13: recap idle-auto (Grok Build return-from-idle; Feishu notice)
    try:
        from owner.explainers.recap import register_hooks as _register_recap_auto

        _register_recap_auto(ctx)
    except Exception:
        logger.warning("owner: recap_auto registration failed", exc_info=True)

    # [owner] C09: skill_manage Feishu write-approval gate
    try:
        from .skill_manage_bridge import register_hooks as _register_skill_manage_hooks

        _register_skill_manage_hooks(ctx)
        logger.debug("owner: skill_manage-bridge hooks registered via owner-extensions")
    except Exception:
        logger.warning("owner: skill_manage-bridge hooks registration failed", exc_info=True)

    # [owner] C15: Memory synthetic guard — skip recall/sync for system re-injects
    # and most slash control commands. See owner/patches/memory_synthetic_guard_patch.py
    try:
        from owner.patches.memory_synthetic_guard_patch import apply_patch as _apply_memory_guard

        _apply_memory_guard()
        logger.debug("owner: memory_synthetic_guard_patch applied via plugin register")
    except Exception:
        logger.warning("owner: memory_synthetic_guard_patch failed", exc_info=True)

    # [owner] C15: OpenViking advisory + peer-mirror dedup (no recall card)
    # See owner/patches/openviking_owner_recall_patch.py
    try:
        from owner.patches.openviking_owner_recall_patch import apply_patch as _apply_ov_recall

        _apply_ov_recall()
        logger.debug("owner: openviking_owner_recall_patch applied via plugin register")
    except Exception:
        logger.warning("owner: openviking_owner_recall_patch failed", exc_info=True)

    # [owner] C12-queue-card: Feishu /queue lifecycle card (cancel / process_now / freeze)
    # + guide-card morph to status card. Feishu-only; other platforms keep text ack.
    # apply_patch must stay non-blocking (no import gateway.run) or plugin load
    # times out and drops /providers. See queue_cancel_patch deferred apply.
    # See owner/patches/queue_cancel_patch.py + owner/feishu/queue_card.py.
    try:
        from owner.patches.queue_cancel_patch import apply_patch as _apply_queue_cancel

        _apply_queue_cancel()
        logger.debug("owner: queue_cancel_patch applied via plugin register")
    except Exception:
        logger.warning("owner: queue_cancel_patch failed", exc_info=True)

    # [owner] C12-doc-ocr: feishu_doc_read schema/handler extensions + feishu_drive
    # env-fallback client. Official tool files stay upstream-literal (thin delegate
    # + marker only): the schema rides ToolEntry.dynamic_schema_overrides
    # (owner/feishu/doc_tool.py), the drive client fallback rebinds the module-local
    # get_client (owner/feishu/drive_tool_patch.py). Both force-import their light
    # tool modules because the gateway discovers plugins BEFORE model_tools imports
    # the tool stack — a plain get_entry here would silently miss.
    try:
        from owner.feishu.doc_tool import apply_patch as _apply_doc_schema

        _apply_doc_schema()
        logger.debug("owner: feishu doc_tool schema patch applied via plugin register")
    except Exception:
        logger.warning("owner: feishu doc_tool schema patch failed", exc_info=True)
    try:
        from owner.feishu.drive_tool_patch import apply_patch as _apply_drive_fallback

        _apply_drive_fallback()
        logger.debug("owner: feishu drive env-fallback patch applied via plugin register")
    except Exception:
        logger.warning("owner: feishu drive env-fallback patch failed", exc_info=True)

    # [owner] A1-3: feishu plugin structural runtime patches (merge_forward renderer,
    # WS reconnect guard glue: apply_ws_client_overrides / supervise / note_link_up /
    # note_retrying / drop_state). Idempotent, fail-open; no-op if the plugin is not
    # loaded yet (re-applied when the adapter is installed).
    try:
        from owner.feishu.adapter_patches import (
            apply_all as _apply_feishu_adapter_patches,
            install_deferred_register_hook as _install_feishu_register_hook,
        )

        _install_feishu_register_hook()
        if _apply_feishu_adapter_patches():
            logger.debug("owner: feishu plugin adapter structural patches applied")
        else:
            logger.debug("owner: feishu plugin adapter patches armed via PlatformRegistry.register hook")
    except Exception:
        logger.warning("owner: feishu adapter structural patches failed", exc_info=True)

    # [owner] A1-5: gateway turn hooks (progress bubble tag / turn-end auto-card /
    # C13 recap delivery gate). Runtime patches on GatewayRunner + BasePlatformAdapter;
    # deferred until gateway.run loads. Idempotent, fail-open.
    try:
        from owner.patches.gateway_turn_hooks import apply_all as _apply_gateway_turn_hooks

        _apply_gateway_turn_hooks()
        logger.debug("owner: gateway turn hooks applied (or deferred)")
    except Exception:
        logger.warning("owner: gateway turn hooks failed", exc_info=True)

    # [owner] A1-7: qqbot plugin B15 runtime patch (rebuild _http_client on reconnect).
    # Idempotent, fail-open; no-op if qqbot plugin is not loaded.
    try:
        from owner.patches.qqbot_adapter_patches import (
            apply_all as _apply_qqbot_patches,
            install_deferred_register_hook as _install_qqbot_register_hook,
        )

        _install_qqbot_register_hook()
        if _apply_qqbot_patches():
            logger.debug("owner: qqbot plugin B15 patch applied")
        else:
            logger.debug("owner: qqbot plugin B15 patch armed via PlatformRegistry.register hook")
    except Exception:
        logger.warning("owner: qqbot B15 patch failed", exc_info=True)



