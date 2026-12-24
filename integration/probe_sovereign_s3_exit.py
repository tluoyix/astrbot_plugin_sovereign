"""S3 出口形态验收探针：真统御裁决 + 真宿主管道 + 真 visual_media 取消/重置。

只替三样：模型 runner、网卡（event.send）、visual_media「要不要配表情」的决策。
取消/重置调的是 MemeSenderEngine 的真方法，管道阶段、洋葱调度、钩子派发全是宿主真代码。
不动生产 handler；STATE_PATH / ADJ_LOG 指到临时目录，不写实例真账本。

场景：
  G1 接管态出口 priority=-1（现状）→ 表情任务必须活下来（S0-4 遗留必测）
  G2 对照 priority=98（旧顺序）    → 表情任务必须被吃掉，证明顺序就是解药
  G3 门控否决轮                    → 别家生命周期照常、零发送、旧链零执行
  G4 沙盘态 dry_run=True           → 不封下游，旧链照常跑

运行：
  PYTHONUTF8=1 <实例>/venv/Scripts/python.exe \
    <插件>/integration/probe_sovereign_s3_exit.py
"""

import asyncio
import json
import sys
import tempfile
import types
from pathlib import Path

import os

# A probe must use an explicitly selected, isolated test installation.
if not os.environ.get("ASTRBOT_CORE"):
    raise SystemExit("Set ASTRBOT_CORE to the test instance's core directory")
INSTANCE = Path(os.environ["ASTRBOT_CORE"]).expanduser().resolve()
sys.path.insert(0, str(INSTANCE))
sys.path.insert(0, str(INSTANCE / "data" / "plugins"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from astrbot.core.message.components import At, Plain  # noqa: E402
from astrbot.core.platform.message_type import MessageType  # noqa: E402
from astrbot.core.star.star import star_map  # noqa: E402
from astrbot.core.star.star_handler import (  # noqa: E402
    EventType,
    star_handlers_registry,
)

from probe_sovereign_yield_exit import (  # noqa: E402
    TRACE,
    CapturedEvent,
    FakeCtx,
    mark,
    register_handler,
)

from astrbot_plugin_sovereign.core.sovereign import runtime as rt  # noqa: E402
from astrbot_plugin_visual_media.core.events.meme_sender_engine import (  # noqa: E402
    MemeSenderEngine,
)


class _SovereignCtx:
    """统御只碰这两个接缝。没有 provider → planner 走降级，不真调模型。"""

    def get_using_provider(self, *_a, **_kw):
        return None


def make_s3_event(text="那这件事到底该怎么办才好", *, at_me=False):
    from astrbot.core.platform.astrbot_message import AstrBotMessage
    from astrbot.core.platform.platform_metadata import PlatformMetadata

    msg = AstrBotMessage()
    msg.type = MessageType.GROUP_MESSAGE
    msg.message = [At(qq="bot_1"), Plain(text)] if at_me else [Plain(text)]
    msg.message_str = text
    msg.self_id = "bot_1"
    msg.session_id = "group_42"
    msg.group_id = "group_42"
    msg.sender = types.SimpleNamespace(user_id="user_7", nickname="小夏")
    msg.raw_message = {}
    msg.message_id = "m1"
    meta = PlatformMetadata(
        name="probe", id="probe", description="probe", default_config_tmpl={}
    )
    ev = CapturedEvent(text, msg, meta, "group_42")
    ev.plugins_name = ["*"]
    return ev


class S3AgentSubStage:
    """比 S0 的替身多派发一次 OnLLMResponseEvent——宿主在 hooks.py:59 就是这么做的，
    visual_media 的被动表情正是在这个钩子里挂上待发任务的。"""

    async def process(self, event, wake_prefix=""):
        from astrbot.core.pipeline.context_utils import call_event_hook

        req = event.get_extra("provider_request")
        mark(f"agent_got_request:{type(req).__name__}")
        if req is None:
            mark("agent_NO_REQUEST")
            return
        # builder.py:134-181 的形状：先装工具面，再派发 on_llm_request 钩子。
        # 真 builder 是宿主 @ 回复的日常路径（S0 已认定），这里只复刻它的顺序。
        req.func_tool = types.SimpleNamespace(tools=[
            types.SimpleNamespace(name="send_message_to_user"),
            types.SimpleNamespace(name="search_meme"),
        ])
        mark("builder_installed_tools")
        stopped = await call_event_hook(event, EventType.OnLLMRequestEvent, req)
        mark(f"agent_hooks_stopped:{stopped}")
        if stopped:
            mark("agent_ABORTED_BY_HOOK")
            return
        mark("final_prompt_lists_tools:" + str("本轮可用工具：" in (req.system_prompt or "")))
        mark("final_prompt_placeholder_left:" + str("由宿主装填" in (req.system_prompt or "")))
        response = types.SimpleNamespace(
            completion_text="好啊。走。", reasoning_content="", result_chain=None
        )
        await call_event_hook(event, EventType.OnLLMResponseEvent, response)
        mark("agent_llm_response_hook_done")
        event.set_result(event.plain_result("好啊。走。"))
        yield


def _prime(core, umo, *, speak=True):
    """造一条能让规则闸放行的群聊；speak=False 时把能量压到底，确定性墙必否。"""
    import time

    now = time.time()
    names = ("阿岚", "小夏", "长舌") if speak else ("阿岚", "小夏", "阿岚", "小夏")
    for index, name in enumerate(names):
        core._ledger.add(
            umo, text=f"第{index}句", sender_id=str(index), sender_name=name,
            ts=now - 30 + index * 5,
        )
    state = core.rt.state(umo, now)
    state.energy.value = 100.0 if speak else 0.0
    state.energy.last_ts = now
    state.last_spoke_ts = 0.0
    core.rt._rng = lambda: 0.0


async def run_s3(*, exit_priority=98, mode="takeover", dry_run=False, speak=True,
                 at_me=False):
    from astrbot.core.pipeline import stage as stage_mod
    from astrbot.core.pipeline.context import PipelineContext
    from astrbot.core.pipeline.process_stage.stage import ProcessStage
    from astrbot.core.pipeline.scheduler import PipelineScheduler

    TRACE.clear()
    star_handlers_registry._handlers.clear()
    star_handlers_registry.star_handlers_map.clear()
    star_map.clear()

    tmp = Path(tempfile.mkdtemp(prefix="sov_s3_"))
    rt.STATE_PATH = tmp / "sovereign_state.json"
    rt.ADJ_LOG = tmp / "adj.log"

    cfg = json.loads(
        (INSTANCE / "data" / "cmd_config.json").read_text(encoding="utf-8-sig")
    )
    cfg.setdefault("agent", {})["runtime"] = "astrbot"

    pm = types.SimpleNamespace(context=FakeCtx(cfg), registered_plugins=[])
    ctx = PipelineContext(
        astrbot_config=cfg,
        plugin_manager=pm,
        astrbot_config_id="probe",
        agent_runtimes={"astrbot": object()},
    )
    sched = PipelineScheduler(ctx)
    keep = {"ProcessStage", "ResultDecorateStage", "RespondStage"}
    stage_mod.registered_stages[:] = [
        s for s in stage_mod.registered_stages if s.__name__ in keep
    ]
    await sched.initialize()
    for st in sched.stages:
        if isinstance(st, ProcessStage):
            st.agent_sub_stage = S3AgentSubStage()

    core = rt.SovereignCore(_SovereignCtx(), {
        "sovereign_mode": mode,
        "sovereign_dry_run": dry_run,
        "sovereign_jev_backend": "rules",
        "sovereign_self_name": "助手",
        "sovereign_persona_text": "你是助手，说话简短。",
    })

    ev = make_s3_event(at_me=at_me)
    umo = ev.unified_msg_origin
    _prime(core, umo, speak=speak)

    engine = MemeSenderEngine(types.SimpleNamespace())
    pending: dict = {}

    async def anchor_100(event):
        """统御核心 main.py:2162-2178 的锚点形状：裁决 → owns 就 return，旧链不跑。"""
        mark("anchor_100_start")
        async for item in core.adjudicate(event):
            if item is not None:
                event.set_result(item)
        if event.get_extra("sovereign_owns_turn"):
            mark("old_chain_skipped")
            return
        mark("old_chain_ran")

    async def exit_hook(event):
        mark(f"exit_{exit_priority}_start")
        request = core.take_exit_request(event)
        if request is None:
            mark("exit_no_request")
            return
        yield request
        mark("exit_resumed")
        core.after_host_send(event)

    async def emoji_after_llm(event, response):
        """替 visual_media 的决策，但用真 engine 挂真任务。

        任务必须活得比整条管道久：真表情要过 VLM 分析，宿主分段又自带
        3.5–5.5 秒间隔，睡 0.05 秒的假任务会在 0 号钩子跑到之前就自己完成，
        测出来的是「没被取消」的假绿。
        """
        mark("emoji_scheduled")

        async def _send():
            await asyncio.sleep(30)
            mark("EMOJI_SENT")

        task = asyncio.create_task(_send())
        pending["task"] = task
        engine.schedule_auto_emoji_task(event, task)

    async def said_snapshot(event):
        """main.py 第五个统御钩子的真身。"""
        mark("said_snapshot")
        core.snapshot_said(event)

    async def tool_face(event, req):
        """main.py sovereign_inject_finish 里工具归一那一步的真身。"""
        mark("tool_face_sync")
        core.sync_tool_face(event, req)

    async def stealer_0(event):
        """visual_media main.py:1321 → memes_engine.py:752-757 的真两行。"""
        mark("vm_0_ran")
        cancelled = engine.cancel_pending_auto_emoji(event)
        mark(f"vm_cancel_returned:{cancelled}")
        engine.reset_turn_state(event)
        mark("vm_reset_done")

    async def after_sent_hook(event):
        mark("after_message_sent")

    register_handler("probe_cd", EventType.AdapterMessageEvent, anchor_100, 100)
    register_handler("probe_sovereign_exit", EventType.AdapterMessageEvent,
                     exit_hook, exit_priority)
    register_handler("probe_vm", EventType.AdapterMessageEvent, stealer_0, 0)
    register_handler("probe_emoji", EventType.OnLLMResponseEvent, emoji_after_llm, 0)
    register_handler("probe_tool_face", EventType.OnLLMRequestEvent, tool_face, -200000)
    register_handler("probe_sovereign_said", EventType.OnDecoratingResultEvent,
                     said_snapshot, -200000)
    register_handler("probe_after", EventType.OnAfterMessageSentEvent, after_sent_hook, 0)

    ev.set_extra("activated_handlers", [
        h for h in star_handlers_registry._handlers
        if h.event_type == EventType.AdapterMessageEvent
    ])
    ev.set_extra("handlers_parsed_params", {})

    try:
        await sched.execute(ev)
    except Exception as exc:
        mark(f"PIPELINE_RAISED:{type(exc).__name__}:{exc}")
    await asyncio.sleep(0.12)

    import time

    task = pending.get("task")
    ledger = (tmp / "adj.log").read_text(encoding="utf-8") \
        if (tmp / "adj.log").exists() else ""
    chars = 0
    for line in ledger.splitlines():
        if "exit=host" in line:
            for part in line.split(" | "):
                if part.startswith("chars="):
                    chars = int(part[len("chars="):])
    now = time.time()
    state = {
        "sent": len(ev.sent),
        "owns": bool(ev.get_extra("sovereign_owns_turn")),
        "call_llm": bool(getattr(ev, "call_llm", False)),
        "stopped": bool(ev.is_stopped()),
        "emoji_cancelled": bool(task and task.cancelled()),
        "emoji_pending": bool(task and not task.done()),
        "chars": chars,
        "energy_after": core.rt.state(umo, now).energy.peek(now),
        "ledger": ledger,
    }
    if task and not task.done():
        task.cancel()
    return list(TRACE), state


def report(name, trace, state, expect):
    print(f"\n===== {name} =====")
    for i, t in enumerate(trace):
        print(f"  {i:2d} {t}")
    print(f"  sent={state['sent']} owns={state['owns']} "
          f"call_llm={state['call_llm']} stopped={state['stopped']} "
          f"emoji_cancelled={state['emoji_cancelled']} "
          f"chars={state['chars']} energy_after={state['energy_after']:.1f}")
    ok = True
    for label, cond in expect.items():
        good = bool(cond)
        ok = ok and good
        print(f"  {'OK ' if good else 'FAIL'} {label}")
    print(f"  {'PASS' if ok else 'MISMATCH'}")
    return ok


async def main():
    results = []

    t, s = await run_s3(exit_priority=-1, speak=True, at_me=True)
    results.append(report("G1 · 接管态出口 priority=-1（现状，main.py 同值）", t, s, {
        "统御组装了真 ProviderRequest": "agent_got_request:ProviderRequest" in t,
        "宿主真发送（分段两条）": s["sent"] == 2,
        "after_sent 派发": "after_message_sent" in t,
        "生成器在发送后恢复": "exit_resumed" in t,
        "旧判决链零执行": "old_chain_skipped" in t and "old_chain_ran" not in t,
        "别家 0 号钩子仍跑（放行生命）": "vm_0_ran" in t,
        "0 号钩子在出口之前跑": t.index("vm_0_ran") < t.index("exit_-1_start"),
        "没有 stop_event": not s["stopped"],
        "记账读到正文（chars>0）": s["chars"] > 0,
        "能量真扣了": s["energy_after"] < 100.0,
        "工具面归一：prompt 列出宿主真装的工具": "final_prompt_lists_tools:True" in t,
        "占位已被替换，没留给模型": "final_prompt_placeholder_left:False" in t,
        "表情任务活下来了": s["emoji_pending"] and not s["emoji_cancelled"],
    }))
    print("  --- 统御账本 ---")
    for line in s["ledger"].splitlines():
        print("  " + line[:200])

    t, s = await run_s3(exit_priority=98, speak=True, at_me=True)
    results.append(report("G2 · 对照 priority=98（排在 visual_media 之前的旧顺序）", t, s, {
        "宿主真发送": s["sent"] == 2,
        "after_sent 派发": "after_message_sent" in t,
        "旧判决链零执行": "old_chain_skipped" in t,
        "记账读到正文（chars>0）": s["chars"] > 0,
        "表情任务被吃掉（证明顺序就是解药）": s["emoji_cancelled"],
    }))

    t, s = await run_s3(exit_priority=98, speak=False)
    results.append(report("G3 · 门控否决轮（能量见底）", t, s, {
        "零发送": s["sent"] == 0,
        "本轮仍归统御": s["owns"],
        "封默认链靠 call_llm": s["call_llm"],
        "没有 stop_event": not s["stopped"],
        "别家 0 号钩子照常跑": "vm_0_ran" in t,
        "旧判决链零执行": "old_chain_skipped" in t,
        "没组装出口请求": "exit_no_request" in t,
    }))

    t, s = await run_s3(exit_priority=98, mode="takeover", dry_run=True,
                        speak=True, at_me=True)
    results.append(report("G4 · 沙盘态 dry_run=True（彩排不封下游）", t, s, {
        "不宣布本轮归统御": not s["owns"],
        "不封默认链": not s["call_llm"],
        "旧判决链照常跑": "old_chain_ran" in t,
        "别家 0 号钩子照常跑": "vm_0_ran" in t,
        "统御没挂出口请求（说话的是旧链）": "exit_no_request" in t,
    }))

    print("\n===== 总结 =====")
    print("ALL_SCENARIOS_AS_EXPECTED" if all(results) else "SOME_SCENARIOS_MISMATCH")


if __name__ == "__main__":
    asyncio.run(main())