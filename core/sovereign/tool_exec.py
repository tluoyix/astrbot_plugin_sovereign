"""统御核心 · 工具层。

planner 会在 hint 里写「未查证的内容，不得声称查过」——这句话之前是空头支票，
因为它**没有任何东西可查**。本模块补上那口井。

三条约束，都是被前几轮的坑教出来的：

1. **任何工具都可能超时或抛**。`ToolResult` 永远是返回值，不是异常。
   一个查天气失败不该让整轮说话崩掉。
2. **失败必须留下可读的错误码**。`weather_timeout` 会被拼进 hint 的禁说项，
   模型看到「未查证（weather_timeout）」就不会编，而不是编完再道歉。
3. **工具描述要短**。给 planner 看的清单只有一行一个名字，不写参数说明——
   它只需要知道「有这个东西」，参数由本模块按名分派。

内建两个：
    clock   现在几点，说人话（凌晨五点半，不是 05:30）
    recall  在台账里按关键词翻旧账，找「上次说的那个」

不接外部网络。凌晨的链路能抖到什么程度今晚已经见识过两次，
工具层先做成不依赖网络的样子，网络类的以后单独加、单独超时。
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Callable

DEFAULT_TIMEOUT = 5.0
PHRASES = (
    (5, "凌晨"),
    (8, "早上"),
    (11, "上午"),
    (14, "中午"),
    (18, "下午"),
    (23, "晚上"),
    (24, "深夜"),
)


@dataclass
class ToolResult:
    ok: bool = False
    name: str = ""
    text: str = ""
    error: str = ""
    elapsed: float = 0.0

    def as_hint_line(self) -> str:
        if self.ok and self.text:
            return f"{self.name}：{self.text}"
        return f"{self.name} 未查到（{self.error or 'unknown'}）"

    def as_dict(self) -> dict:
        return {
            "ok": self.ok,
            "name": self.name,
            "text": self.text,
            "error": self.error,
            "elapsed": round(self.elapsed, 3),
        }


def clock_text(now: float | None = None) -> str:
    """几点。人不会说「当前时刻 05:30」，会说「凌晨五点半」。"""
    now = time.time() if now is None else float(now)
    t = time.localtime(now)
    hour, minute = t.tm_hour, t.tm_min
    part = "深夜"
    for limit, word in PHRASES:
        if hour < limit:
            part = word
            break
    # 中文口语的钟点：一点到十二点，不是二十四小时制
    spoken = hour % 12 or 12
    if minute == 0:
        tail = ""
    elif minute == 30:
        tail = "半"
    elif minute < 10:
        tail = f"零{minute}分"
    else:
        tail = f"{minute}分"
    return f"{part}{spoken}点{tail}"


def _windows(key: str, size: int = 3) -> list[str]:
    """把关键词切成滑动窗口。中文没空格，整句当 substring 几乎必然落空，
    「调度器怎么又崩了」在历史里只会以「调度器」三个字的形式出现。"""
    if len(key) <= size:
        return [key]
    return [key[i : i + size] for i in range(len(key) - size + 1)]


def recall_text(lines: list, keyword: str, limit: int = 3) -> str:
    """在台账里按关键词翻旧账。空关键词回空串，不当成「全都要」。"""
    key = " ".join(str(keyword or "").split())
    if not key:
        return ""
    windows = _windows(key)
    hits = []
    for line in reversed(list(lines or ())):
        if getattr(line, "unsent", False) or not getattr(line, "message_id", ""):
            continue
        body = str(getattr(line, "text", "") or "")
        if getattr(line, "receipt_groups", ()):
            from .. import delivery_parts
            body = delivery_parts.render(tuple(tuple((ids, text) for ids, text in group if ids)
                                               for group in line.receipt_groups))
        if any(window in body for window in windows):
            who = "我" if getattr(line, "is_self", False) else (
                str(getattr(line, "sender_name", "") or "某人")
            )
            hits.append(f"{who}: {body[:60]}")
            if len(hits) >= max(1, int(limit)):
                break
    return " / ".join(hits)


@dataclass
class ToolBox:
    """工具注册表。同步函数即可，超时由 call 统一兜。"""

    timeout: float = DEFAULT_TIMEOUT
    _tools: dict = field(default_factory=dict)

    def register(self, name: str, fn: Callable) -> None:
        key = str(name or "").strip()
        if key and callable(fn):
            self._tools[key] = fn

    def names(self) -> list[str]:
        return sorted(self._tools.keys())

    def describe(self) -> str:
        """给 planner 的一行清单。没有工具时回空串——别让它看到「可用工具：」后面空着。"""
        names = self.names()
        return "、".join(names) if names else ""

    async def call(self, name: str, **kwargs) -> ToolResult:
        key = str(name or "").strip()
        fn = self._tools.get(key)
        if fn is None:
            return ToolResult(ok=False, name=key, error="tool_not_found")

        started = time.time()
        try:
            result = fn(**kwargs)
            if asyncio.iscoroutine(result):
                result = await asyncio.wait_for(result, timeout=self.timeout)
            text = "" if result is None else str(result).strip()
        except asyncio.TimeoutError:
            return ToolResult(
                ok=False, name=key, error=f"{key}_timeout", elapsed=time.time() - started
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            return ToolResult(
                ok=False,
                name=key,
                error=f"{key}_error:{type(exc).__name__}",
                elapsed=time.time() - started,
            )

        return ToolResult(
            ok=bool(text),
            name=key,
            text=text,
            error="" if text else f"{key}_empty",
            elapsed=time.time() - started,
        )


def build_default(lines_provider: Callable[[], list] | None = None) -> ToolBox:
    """装好内建工具。``lines_provider`` 是取台账的函数，recall 要用。"""
    box = ToolBox()
    box.register("clock", lambda: clock_text())
    if lines_provider is not None:
        box.register(
            "recall",
            lambda keyword="": recall_text(lines_provider(), keyword),
        )
    return box


# ---------------------------------------------------------------- 自测
if __name__ == "__main__":
    from collections import namedtuple

    Line = namedtuple("Line", "text sender_name is_self")

    def run(coro):
        return asyncio.run(coro)

    # 1) clock 说人话
    import datetime as _dt

    t_0430 = _dt.datetime(2026, 11, 29, 4, 30).timestamp()
    assert clock_text(t_0430) == "凌晨4点半", clock_text(t_0430)
    t_0530 = _dt.datetime(2026, 11, 29, 5, 30).timestamp()
    assert clock_text(t_0530) == "早上5点半", clock_text(t_0530)
    t_1200 = _dt.datetime(2026, 11, 29, 12, 0).timestamp()
    assert clock_text(t_1200) == "中午12点", clock_text(t_1200)
    t_2305 = _dt.datetime(2026, 11, 29, 23, 5).timestamp()
    assert "深夜" in clock_text(t_2305) and "11点" in clock_text(t_2305), clock_text(t_2305)

    # 2) recall 搜得到、倒序、限量
    lines = [
        Line("昨天说的调度器", "阿岚", False),
        Line("超时改成二十秒", "小夏", False),
        Line("我说调度器没问题", "我", True),
        Line("调度器又崩了", "阿岚", False),
    ]
    # 整句问句也要能命中（滑窗，不是 substring）
    assert "调度器" in recall_text(lines, "调度器怎么又崩了", limit=2)
    got = recall_text(lines, "调度器", limit=2)
    assert "调度器又崩了" in got and got.count("/") == 1, got
    assert recall_text(lines, "") == ""
    assert recall_text(lines, "不存在的词") == ""

    # 3) 未知工具
    box = ToolBox()
    r = run(box.call("nope"))
    assert not r.ok and r.error == "tool_not_found"

    # 4) 正常调用
    box.register("clock", lambda: clock_text(t_0530))
    r = run(box.call("clock"))
    assert r.ok and r.text == "早上5点半" and r.elapsed >= 0

    # 5) 空结果算失败，但错误码可读
    box.register("blank", lambda: "")
    r = run(box.call("blank"))
    assert not r.ok and r.error == "blank_empty"

    # 6) 抛异常不炸，错误码带类名
    def boom():
        raise RuntimeError("down")

    box.register("weather", boom)
    r = run(box.call("weather"))
    assert not r.ok and r.error == "weather_error:RuntimeError", r.error
    assert "未查到" in r.as_hint_line()

    # 7) 超时
    async def slow():
        await asyncio.sleep(1.0)
        return "太慢"

    box2 = ToolBox(timeout=0.05)
    box2.register("slow", slow)
    r = run(box2.call("slow"))
    assert not r.ok and r.error == "slow_timeout"

    # 8) 异步工具正常返回
    async def quick():
        return "好了"

    box2.register("quick", quick)
    r = run(box2.call("quick"))
    assert r.ok and r.text == "好了"

    # 9) describe
    assert box.describe() == "blank、clock、weather", box.describe()
    assert ToolBox().describe() == ""

    # 10) build_default 带/不带 provider
    b1 = build_default(None)
    assert b1.names() == ["clock"]
    b2 = build_default(lambda: lines)
    assert b2.names() == ["clock", "recall"]
    assert run(b2.call("clock")).ok
    assert "调度器" in run(b2.call("recall", keyword="调度器")).text

    # 11) 失败结果转 hint 行
    ok_line = ToolResult(ok=True, name="clock", text="凌晨5点半").as_hint_line()
    assert ok_line == "clock：凌晨5点半"
    bad_line = ToolResult(ok=False, name="clock", error="clock_timeout").as_hint_line()
    assert "clock_timeout" in bad_line

    print("tool_exec: all assertions passed")
