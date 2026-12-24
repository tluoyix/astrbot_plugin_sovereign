"""Verify the real host receipt and no second delivery path for approved slang."""
from types import SimpleNamespace as NS

import pytest

from astrbot_plugin_sovereign.core.group_memory import GroupMemoryNotebook
from astrbot_plugin_sovereign.core.platform_bridge import SendResult
from astrbot_plugin_sovereign.core.sovereign import slang_receipt
from .test_p4_receipt import rig as rig, bind


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["used", "absent", "failed", "unknown", "retracted", "switched", "disabled"])
async def test_opt_in_phrase_on_confirmed_delivery(rig, tmp_path, case):
    host, rt, core, ev = rig
    host.group_memory = book = GroupMemoryNotebook(tmp_path)
    book.configure(slang_enabled=True)
    core.cfg["persona_id"] = "A"
    host.notebook_mutate("add_slang", {"umo": rt.umo, "approved": True, "phrase": "妙极了"})
    req = NS(prompt="表达", _sovereign_language=True)
    core._turns.get(ev, rt.umo)
    try:
        if case == "disabled":
            book.configure(slang_enabled=False)
        slang_receipt.offer(core, ev, req)
        slang_receipt.offer(core, ev, req)
        assert req.prompt.count("妙极了") == int(case != "disabled")
        reply = {"failed": False, "unknown": SendResult(True, "u", delivery_uncertain=True)}.get(case, "id")
        result = await bind(host, ev, [reply], ("行" if case == "absent" else "妙极了",))
        if case == "retracted":
            book.retract_cold_slang(rt.umo, "妙极了", persona_id="A")
        if case == "switched":
            core.cfg["persona_id"] = "B"
        await ev.send(result)
        await host.after_message_sent(ev)
        await host.after_message_sent(ev)
        row = book.list_all(rt.umo)["slang_trials"][0]
        assert row["uses"] == int(case == "used")
        assert "attempt" not in row
        assert core.rt_sent == int(case in {"used", "absent", "disabled"})
        if case in {"absent", "failed", "unknown"}:
            assert bool(book.try_use_slang(rt.umo, persona_id="A")) == (case != "unknown")
    finally:
        await host.terminate()
