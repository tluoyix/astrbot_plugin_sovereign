"""Check that a recall cannot land on an unrelated session with the same numeric ID."""

from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest

from astrbot_plugin_sovereign.core.session_runtime import SessionRuntime
from astrbot_plugin_sovereign.main import SovereignPlugin


@pytest.mark.asyncio
@pytest.mark.parametrize("private", [False, True], ids=["group", "friend"])
@pytest.mark.parametrize(
    "origin, platform, account, target, expected",
    [
        ("beta", "", "", "100", "beta"),
        ("unknown", "", "", "100", None),
        ("", "", "", "100", None),
        ("", "beta", "", "100", "beta"),
        ("", "", "bot-beta", "100", "beta"),
        ("", "alpha", "bot-beta", "100", None),
        ("beta", "", "", "999", None),
        ("beta", "alpha", "", "100", None),
        ("beta", "", "bot-alpha", "100", None),
    ],
)
async def test_recall_isolation(private, origin, platform, account, target, expected):
    kind = "FriendMessage" if private else "GroupMessage"
    host = object.__new__(SovereignPlugin)
    host.enabled = True
    host._shutting_down = False
    host._sessions = {}
    host.debounce = NS(remove_message=AsyncMock())
    learner = NS(observe_source_recall=AsyncMock(), engine=NS(expressions=NS(panel_turns={})))
    history = learner.engine.expressions.panel_turns
    host.sovereign = NS(internal_learning=learner)
    for name in ("alpha", "beta"):
        key = f"{name}:{kind}:100"
        rt = SessionRuntime(
            session_key=key, group_id="" if private else "100", umo=key,
            bot_id=f"bot-{name}", scope_kind="private" if private else "group",
        )
        rt.pending_reply_followups["author"] = [{"message_id": "mid"}]
        host._sessions[key] = rt
        history[key] = {"trace": 1}
    raw = {
        "notice_type": "friend_recall" if private else "group_recall",
        "message_id": "mid",
        "user_id" if private else "group_id": target,
    }
    if account:
        raw["self_id"] = account
    event = NS(
        unified_msg_origin=f"{origin}:{kind}:100" if origin else "",
        message_obj=NS(raw_message=raw),
        get_platform_id=lambda: platform,
    )
    await host.on_platform_recall_notice(event)
    for key, rt in host._sessions.items():
        match = key == f"{expected}:{kind}:100"
        assert rt.is_recalled("mid") is match
        assert ("author" in rt.pending_reply_followups) is not match
        assert (key in history) is not match
    if expected:
        host.debounce.remove_message.assert_awaited_once_with(f"{expected}:{kind}:100", "mid")
    else:
        host.debounce.remove_message.assert_not_awaited()
