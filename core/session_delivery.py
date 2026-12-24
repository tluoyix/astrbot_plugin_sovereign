"""Single-attempt session sends with invocation-local adapter receipts."""
from __future__ import annotations

import asyncio
import inspect
from types import SimpleNamespace

from .platform_bridge import SendResult, as_send_result, send_onebot_chain
from .action_receipt import confirmed


class _Incomplete(Exception):
    """Do not let Context publish a full-chain trace for an incomplete send."""


async def _adapter_send(platform, session, chain):
    send = platform.send_by_session
    fn = getattr(send, "__func__", None)
    if getattr(fn, "__module__", "").endswith(".aiocqhttp_platform_adapter"):
        from astrbot.core.platform.sources.aiocqhttp.aiocqhttp_platform_adapter import AiocqhttpAdapter
        from astrbot.core.platform.message_type import MessageType
        if fn is AiocqhttpAdapter.send_by_session:
            group = session.message_type == MessageType.GROUP_MESSAGE
            target = session.session_id.split("_")[-1] if group else session.session_id
            raw = await send_onebot_chain(platform.bot, chain, is_group=group, session_id=target)
            receipt = as_send_result(raw, onebot=True)
            if receipt.success:
                try:
                    await super(AiocqhttpAdapter, platform).send_by_session(session, chain)
                except Exception:
                    pass  # a failed SDK metric cannot undo a transport receipt
            return receipt
    return as_send_result(await send(session, chain))


async def send_session(context, target, chain):
    """Keep SDK routing and successful history hooks without patching shared objects.

    Both SDK versions return True for an adapter match even if send_by_session
    returned False. Only the actual send can confirm delivery. Never send twice.
    """
    method = context.send_message
    owner = getattr(method, "__self__", None)
    fn = getattr(method, "__func__", None)
    receipt = None

    class PlatformView:
        def __init__(self, platform):
            self.platform = platform
            self.meta = platform.meta

        async def send_by_session(self, session, message_chain):
            nonlocal receipt
            receipt = confirmed(await _adapter_send(self.platform, session, message_chain), message_chain)
            if not receipt.success or receipt.error or receipt.delivery_uncertain:
                raise _Incomplete()

    class ContextView:
        def __getattr__(self, name):
            return getattr(owner, name)

    try:
        if getattr(fn, "__module__", "") == "astrbot.core.star.context":
            from astrbot.core.star.context import Context
            if fn is Context.send_message:
                view = ContextView()
                view.platform_manager = SimpleNamespace(
                    platform_insts=[PlatformView(p) for p in owner.platform_manager.platform_insts])
                matched = await fn(view, target, chain)
                return receipt or as_send_result(matched)
        value = method(target, chain)
        if inspect.isawaitable(value):
            value = await value
        return confirmed(as_send_result(value), chain)
    except asyncio.CancelledError as exc:
        partial = getattr(exc, "onebot_dispatch_receipt", None)
        if partial:
            receipt = confirmed(as_send_result(partial, onebot=True), chain)
        if receipt:
            exc.sovereign_send_result = receipt
        raise
    except _Incomplete:
        return receipt
    except Exception as exc:
        partial = getattr(exc, "onebot_dispatch_receipt", None)
        if partial:
            return confirmed(as_send_result(partial, onebot=True), chain)
        return receipt or SendResult(False, error=type(exc).__name__, delivery_uncertain=True)
