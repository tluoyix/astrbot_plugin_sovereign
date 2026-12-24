"""End-to-end receipt effects in the merged host, including restart deduplication."""
import asyncio
from unittest.mock import AsyncMock, Mock

import pytest
from astrbot.core.message.components import Image, Plain
from astrbot.core.message.message_event_result import MessageEventResult, ResultContentType

from ..core import runtime_persistence
from ..core.integrations import dynamics_learning
from ..core.platform_bridge import SendResult
from ..core.sovereign import budget, horizons_receipt
from .test_plugin_lifecycle import _plugin
from .test_sovereign_budget import core, sdk  # noqa: F401
from .test_tool_media5 import PNG, prepare


@pytest.mark.asyncio
@pytest.mark.parametrize("case,status,body,media", [
    ("image", "confirmed_media", "", True),
    ("mixed", "confirmed_mixed", "台词", True),
    ("text_only", "partial", "台词", False),
    ("image_only", "partial", "", True),
    ("rejected", "failed", "", False),
    ("unknown", "unconfirmed", "", False),
    ("adapter", "unconfirmed", "", False),
    ("revoked", "confirmed_text", "台词", False),
])
async def test_one_delivery_for_all_consumers(core, sdk, monkeypatch, case, status, body, media):  # noqa: F811
    options = dict(takeover_all=True, sovereign_mode="takeover", sovereign_dry_run=False,
                   daily_rhythm_enabled=False)
    host = _plugin(dict(options))
    saved = host.sovereign
    host.sovereign = core
    core.rt.on_spoke = Mock()
    host.arbiter.record_bot_spoke = Mock()
    monkeypatch.setattr(dynamics_learning, "delivered", Mock())
    monkeypatch.setattr(horizons_receipt, "delivered", Mock())

    async def image(ev):
        return ev.chain_result([Image.fromBytes(PNG)])

    try:
        ev = await prepare(core, sdk, "\n交付：" + ("仅发" if case == "image" else "附加") + " M1", image)
        key = ev.unified_msg_origin
        ev.get_group_id = lambda: "100"
        ev.message_obj.group_id = "100"
        ev.message_obj.message = [Plain("synthetic request")]
        ev.set_extra("sovereign_learning_turn", object())
        ev.set_extra("sovereign_learning_session", key)
        rt = host._get_or_create_runtime(key, group_id="100", umo=key, bot_id="bot")
        reply = {
            "image": "img", "mixed": SendResult(True, "img", parts=((0, ("text",)), (1, ("img",)))),
            "text_only": SendResult(True, "text", error="partial", parts=((0, ("text",)),)),
            "image_only": SendResult(True, "img", error="partial", parts=((1, ("img",)),)),
            "unknown": None, "rejected": False, "adapter": True, "revoked": "text",
        }[case]
        transport = ev.send = AsyncMock(return_value=reply)
        result = MessageEventResult(chain=[Plain("台词")], result_content_type=ResultContentType.LLM_RESULT)
        ev.set_result(result)
        await host.on_decorating_result(ev)
        if case == "revoked":
            core.context.provider_manager.llm_tools._check_tool_permission.return_value = "denied"
        await ev.send(result)
        await asyncio.gather(host.after_message_sent(ev), host.after_message_sent(ev))
        await host.after_message_sent(ev)
        sent = int(bool(body or media))
        assert transport.await_count == 1 and sdk.tool.await_count == 1
        assert budget.attached(ev).panel.stages["delivery"] == status
        assert host.arbiter.record_bot_spoke.call_count == core.rt_sent == core.rt.on_spoke.call_count == sent
        assert host._metrics["send_succeeded"] == sent
        assert dynamics_learning.delivered.call_count == horizons_receipt.delivered.call_count == int(bool(body))
        if body:
            assert dynamics_learning.delivered.call_args.args[-2:] == ("text", body)
            assert horizons_receipt.delivered.call_args.kwargs["message_id"] == "text"
        rows = [row for row in core._ledger.lines(key) if row.is_self]
        assert len(rows) == sent
        if not sent:
            assert not rt.last_bot_node
            return
        assert rows[0].text == rt.last_bot_node.text == body
        assert bool(rows[0].media_receipts) == media
        assert bool(rt.last_bot_node.metadata.get("media_receipts")) == media
        assert core.rt.on_spoke.call_args.args[-1] == len(body)
        payload = runtime_persistence.export_runtime_state(host)
        restored = _plugin(dict(options))
        try:
            restored.get_kv_data = AsyncMock(return_value=payload)
            await restored._load_panel_runtime()
            session = restored._sessions[key]
            assert ("img" in session.sent_id_set) == media
            assert ("text" in session.sent_id_set) == bool(body)
            assert bool(session.last_bot_node.metadata.get("media_receipts")) == media
            assert session.last_bot_node.text == body
        finally:
            await restored.terminate()
    finally:
        host.sovereign = saved
        await host.terminate()
