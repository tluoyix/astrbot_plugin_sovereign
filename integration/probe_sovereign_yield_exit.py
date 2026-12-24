"""S0-1 / S0-2 / F20 探针：用真宿主管道验证 yield ProviderRequest 的完整出口。

只替换两样东西：模型（agent 子阶段的 runner）和网卡（event.send）。
管道阶段、洋葱调度、call_handler、call_event_hook、装饰、分段、发送全是宿主真代码。
钩子派发用真 call_event_hook，调用形状与 builder.py:236 一致。
放在工作区而不是插件目录，宿主不会加载它。

场景：
  A  yield ProviderRequest                → 期望全绿（S0-1）
  B  event.set_result(req) 而不 yield      → 期望模型拿不到请求（F20 反向对照）
  C  yield + should_call_llm(True)         → 期望别家低优先级钩子仍跑（S0-2 / A 项）
  D  yield + stop_event()                  → 期望别家低优先级钩子不跑（F5 现状代价）
  E  yield + blocks_native 无 owned 标记    → 期望被统御核心 1002 闸掐掉（S0-2）
  F  yield + blocks_native 有 owned 标记    → 期望放行（S0-2 保险做法）
"""

import asyncio
import json
import sys
import types
from pathlib import Path

import os

# A probe must use an explicitly selected, isolated test installation.
if not os.environ.get("ASTRBOT_CORE"):
    raise SystemExit("Set ASTRBOT_CORE to the test instance's core directory")
INSTANCE = Path(os.environ["ASTRBOT_CORE"]).expanduser().resolve()
sys.path.insert(0, str(INSTANCE))

from astrbot.core.message.components import Plain  # noqa: E402
from astrbot.core.platform.astr_message_event import AstrMessageEvent  # noqa: E402
from astrbot.core.platform.message_type import MessageType  # noqa: E402
from astrbot.core.provider.entities import ProviderRequest  # noqa: E402
from astrbot.core.star.star import star_map  # noqa: E402
from astrbot.core.star.star_handler import (  # noqa: E402
    EventType,
    StarHandlerMetadata,
    star_handlers_registry,
)

TRACE = []


def mark(what):
    TRACE.append(what)


def register_handler(name, event_type, fn, priority=0):
    star_map[name] = types.SimpleNamespace(
        name=name, display_name=name, activated=True, reserved=False
    )
    md = StarHandlerMetadata(
        event_type=event_type,
        handler_full_name=f"{name}_{fn.__name__}",
        handler_name=fn.__name__,
        handler_module_path=name,
        handler=fn,
        event_filters=[],
        extras_configs={"priority": priority},
    )
    star_handlers_registry.append(md)
    return md


class CapturedEvent(AstrMessageEvent):
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.sent = []

    async def send(self, message):
        self.sent.append(message)
        mark("SEND")

    def get_platform_id(self):
        return "probe"

    def get_platform_name(self):
        return "probe"


def make_event(text="阿伟，吃火锅去吗？"):
    from astrbot.core.platform.astrbot_message import AstrBotMessage
    from astrbot.core.platform.platform_metadata import PlatformMetadata

    msg = AstrBotMessage()
    msg.type = MessageType.GROUP_MESSAGE
    msg.message = [Plain(text)]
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


def new_request():
    return ProviderRequest(prompt="语言区：随便聊一句", system_prompt="逻辑区：你是助手")


# ── 被验的两种交出方式 ──
async def handler_yield(event):
    mark("handler_100_start")
    yield new_request()
    mark("handler_100_resumed")


async def handler_set_result(event):
    """F20 反向对照：现状锚点的写法。"""
    mark("handler_100_start")
    event.set_result(new_request())
    mark("handler_100_set_result")


async def handler_yield_no_stop_llm(event):
    mark("handler_100_start")
    event.should_call_llm(True)
    mark("handler_100_should_call_llm_true")
    yield new_request()
    mark("handler_100_resumed")


async def handler_yield_then_stop(event):
    mark("handler_100_start")
    event.stop_event()
    mark("handler_100_stop_event")
    yield new_request()
    mark("handler_100_resumed")


async def low_priority_handler(event):
    mark("handler_0_ran")


async def llm_head(event, req):
    mark("llm_hook_head")
    req.system_prompt = (req.system_prompt or "") + "\n[别家注入]"


async def llm_tail(event, req):
    mark("llm_hook_tail")


async def after_sent_hook(event):
    mark("after_message_sent")


def make_gate_1002():
    """统御核心 on_llm_request(1002) 的那道闸，照 main.py:3841-3846 抄形状。"""

    async def gate(event, req):
        mark("gate_1002_ran")
        if (getattr(event, "_sovereign_blocks_native", False)
                and not getattr(event, "_sovereign_owned_request", False)):
            event.should_call_llm(True)
            event.stop_event()
            mark("gate_1002_KILLED")
            return
        mark("gate_1002_passed")

    return gate


class FakeAgentSubStage:
    async def process(self, event, wake_prefix=""):
        from astrbot.core.pipeline.context_utils import call_event_hook

        req = event.get_extra("provider_request")
        mark(f"agent_got_request:{type(req).__name__}")
        if req is None:
            mark("agent_NO_REQUEST")
            return
        stopped = await call_event_hook(event, EventType.OnLLMRequestEvent, req)
        mark(f"agent_hooks_stopped:{stopped}")
        if stopped:
            mark("agent_ABORTED_BY_HOOK")
            return
        mark("agent_saw_injection:" + str("[别家注入]" in (req.system_prompt or "")))
        event.set_result(event.plain_result("好啊。走。"))
        mark("agent_set_result")
        yield


class FakeCtx:
    """宿主服务替身。未显式提供的属性记录名字并返回 None，避免无关服务造成假红。"""

    def __init__(self, cfg):
        self.astrbot_config_mgr = types.SimpleNamespace(
            _create_message_config=lambda umo: (cfg, [])
        )
        self._cfg = cfg
        self.registered_plugins = []
        self.missing = []

    def get_config(self, umo=None):
        return self._cfg

    def get_provider_by_id(self, pid):
        return object()

    def __getattr__(self, name):
        self.missing.append(name)

        async def _none(*a, **kw):
            return None

        return _none


async def run_scenario(name, handler, *, gate=False, owned=False, blocks=False):
    from astrbot.core.pipeline import stage as stage_mod
    from astrbot.core.pipeline.context import PipelineContext
    from astrbot.core.pipeline.process_stage.stage import ProcessStage
    from astrbot.core.pipeline.scheduler import PipelineScheduler

    TRACE.clear()
    star_handlers_registry._handlers.clear()
    star_handlers_registry.star_handlers_map.clear()
    star_map.clear()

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
            st.agent_sub_stage = FakeAgentSubStage()

    register_handler("probe_sovereign", EventType.AdapterMessageEvent, handler, 100)
    register_handler("probe_low", EventType.AdapterMessageEvent, low_priority_handler, 0)
    register_handler("probe_head", EventType.OnLLMRequestEvent, llm_head, 200000)
    if gate:
        register_handler("probe_gate", EventType.OnLLMRequestEvent, make_gate_1002(), 1002)
    register_handler("probe_tail", EventType.OnLLMRequestEvent, llm_tail, -200000)
    register_handler("probe_after", EventType.OnAfterMessageSentEvent, after_sent_hook, 0)

    ev = make_event()
    if blocks:
        ev._sovereign_blocks_native = True
    if owned:
        ev._sovereign_owned_request = True
    ev.set_extra("activated_handlers", [
        h for h in star_handlers_registry._handlers
        if h.event_type == EventType.AdapterMessageEvent
    ])
    ev.set_extra("handlers_parsed_params", {})

    try:
        await sched.execute(ev)
    except Exception as exc:
        mark(f"PIPELINE_RAISED:{type(exc).__name__}:{exc}")
    return list(TRACE), len(ev.sent)


def report(name, trace, sent, expect):
    print(f"\n===== {name} =====")
    for i, t in enumerate(trace):
        print(f"  {i:2d} {t}")
    print(f"  sent={sent}")
    ok = True
    for label, cond in expect.items():
        good = bool(cond)
        ok = ok and good
        print(f"  {'OK ' if good else 'FAIL'} {label}")
    print(f"  {'PASS' if ok else 'MISMATCH'}")
    return ok


async def main():
    results = []

    t, s = await run_scenario("A", handler_yield)
    results.append(report("A · yield ProviderRequest（S0-1 生死判定）", t, s, {
        "模型收到 ProviderRequest": "agent_got_request:ProviderRequest" in t,
        "钩子各派发一次": t.count("llm_hook_head") == 1 and t.count("llm_hook_tail") == 1,
        "尾钩子重写到达模型": "agent_saw_injection:True" in t,
        "宿主真发送（分段两条）": s == 2,
        "OnAfterMessageSent 派发": "after_message_sent" in t,
        "发送在 after_sent 之前": t.index("SEND") < t.index("after_message_sent"),
        "生成器在发送后恢复": "handler_100_resumed" in t,
        "低优先级别家钩子仍跑": "handler_0_ran" in t,
    }))

    t, s = await run_scenario("B", handler_set_result)
    results.append(report("B · set_result 不 yield（F20 反向对照）", t, s, {
        "宿主管道直接抛 AttributeError": any(
            x.startswith("PIPELINE_RAISED:AttributeError") for x in t),
        "根本没走到模型": not any(x.startswith("agent_got_request") for x in t),
        "钩子一次都没派发": t.count("llm_hook_head") == 0,
        "一条都没发": s == 0,
        "after_sent 没派发": "after_message_sent" not in t,
    }))

    t, s = await run_scenario("C", handler_yield_no_stop_llm)
    results.append(report("C · yield + should_call_llm(True)（A 项做法）", t, s, {
        "标记已置": "handler_100_should_call_llm_true" in t,
        "仍然正常发送": s == 2,
        "别家低优先级钩子仍跑": "handler_0_ran" in t,
        "after_sent 仍派发": "after_message_sent" in t,
    }))

    t, s = await run_scenario("D", handler_yield_then_stop)
    results.append(report("D · yield + stop_event（F5 现状代价）", t, s, {
        "别家低优先级钩子被掐": "handler_0_ran" not in t,
    }))

    t, s = await run_scenario("E", handler_yield, gate=True, blocks=True, owned=False)
    results.append(report("E · blocks_native 无 owned 标记（S0-2 用户点的闸）", t, s, {
        "闸执行了": "gate_1002_ran" in t,
        "闸掐掉了请求": "gate_1002_KILLED" in t,
        "模型中止": "agent_ABORTED_BY_HOOK" in t,
        "一条都没发": s == 0,
    }))

    t, s = await run_scenario("F", handler_yield, gate=True, blocks=True, owned=True)
    results.append(report("F · blocks_native 有 owned 标记（S0-2 保险做法）", t, s, {
        "闸放行": "gate_1002_passed" in t,
        "正常发送": s == 2,
        "after_sent 派发": "after_message_sent" in t,
    }))

    print("\n===== 总结 =====")
    print("ALL_SCENARIOS_AS_EXPECTED" if all(results) else "SOME_SCENARIOS_MISMATCH")


if __name__ == "__main__":
    asyncio.run(main())