"""统御核心 · 滚动台账。

planner 和 composer 之前只能看到触发它的那一条消息，等于耳朵堵着在说话。
本模块补上耳朵：按 umo 各存一份最近若干条群消息，谁说的、什么时候、说了什么。

为什么不接 AstrBot 的会话历史：
    * 群聊历史在默认配置下不留，拿到的经常是空的；
    * 跨插件取 livingmemory 的库会把耦合做实，那家一改版这边就断；
    * 统御本来就能看见每一条群消息（``is_wake`` 恒真那条路），自己攒最省事，
      而且纯内存、可单测、整目录可删。

容量是硬的：单会话上限、总会话上限，超了从头丢。宁可忘掉旧的，不能把进程吃穿。
"""

from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass, field, replace

from .. import delivery_parts

MAX_LINES_PER_CHAT = 120      # 单会话保留条数
MAX_CHATS = 64                # 最多记多少个会话
DEFAULT_RECENT = 12           # 默认回给 planner/composer 的条数
MAX_TEXT_CHARS = 200          # 单条文本上限，超了截断
SELF_LABEL = "我"


@dataclass
class Line:
    ts: float
    sender_id: str
    sender_name: str
    text: str
    is_self: bool = False
    # 「对谁说」的结构化依据。丢了这两个，判对象就只能靠昵称字面出现在文本里猜。
    reply_to: str = ""
    at_names: tuple = ()
    # 彩排里说过但没真发出去。留着是为了让「说过之后的下一轮」不失真，
    # 但必须标出来，否则台账会把虚构当事实。
    unsent: bool = False
    message_id: str = ""
    receipt_groups: tuple = ()
    media_receipts: tuple = ()

    def render(self, self_label: str = SELF_LABEL, max_chars: int = MAX_TEXT_CHARS) -> str:
        """渲染成一行「谁: 说了什么」。自己说的用「我」，模型才分得清哪句是自己接的。"""
        who = self_label if self.is_self else (self.sender_name or self.sender_id or "某人")
        addressee = self.reply_to or "、".join(self.at_names)
        if addressee:
            who = f"{who}→{addressee}"
        body = " ".join(str(self.text or "").split())
        if len(body) > max_chars:
            body = body[:max_chars].rstrip()
        if self.unsent:
            body = f"{body}（彩排，未发出）" if body else "（彩排，未发出）"
        return f"{who}: {body}" if body else f"{who}: （无文字）"


@dataclass
class Ledger:
    """按 umo 隔离的滚动台账。纯内存，不落盘——重启清空是可接受的代价。"""

    max_lines: int = MAX_LINES_PER_CHAT
    max_chats: int = MAX_CHATS
    _chats: dict = field(default_factory=dict)
    _order: deque = field(default_factory=deque)

    def _bucket(self, umo: str) -> deque:
        bucket = self._chats.get(umo)
        if bucket is None:
            bucket = deque(maxlen=max(1, int(self.max_lines)))
            self._chats[umo] = bucket
            self._order.append(umo)
            # 会话数超限，从最老的开始丢
            while len(self._chats) > max(1, int(self.max_chats)) and self._order:
                oldest = self._order.popleft()
                if oldest != umo:
                    self._chats.pop(oldest, None)
        return bucket

    def add(
        self,
        umo: str,
        *,
        text: str,
        sender_id: str = "",
        sender_name: str = "",
        is_self: bool = False,
        ts: float | None = None,
        reply_to: str = "",
        at_names: tuple = (),
        unsent: bool = False,
        message_id: str = "",
        receipt_groups: tuple = (),
        media_receipts: tuple = (),
    ) -> None:
        if not umo:
            return
        self._bucket(umo).append(
            Line(
                ts=time.time() if ts is None else float(ts),
                sender_id=str(sender_id or ""),
                sender_name=str(sender_name or ""),
                text=str(text or ""),
                is_self=bool(is_self),
                reply_to=str(reply_to or ""),
                at_names=tuple(str(x) for x in (at_names or ()) if x),
                unsent=bool(unsent),
                message_id=str(message_id or "").strip(),
                receipt_groups=receipt_groups,
                media_receipts=media_receipts,
            )
        )

    def forget(self, umo: str, message_id: str) -> bool:
        """Invalidate one scoped source, including cached in-turn views."""
        key = str(message_id or "").strip()
        bucket = self._chats.get(umo)
        if not key or not bucket:
            return False
        kept = []
        changed = False
        for row in bucket:
            groups = row.receipt_groups
            if groups and key in delivery_parts.identities(groups):
                changed = True
                remaining = delivery_parts.without(groups, lambda mid: mid == key)
                body = delivery_parts.render(remaining)
                media = tuple((mids, kind) for mids, kind in row.media_receipts if key not in mids)
                if body or media:
                    ids = delivery_parts.identities(remaining)
                    kept.append(replace(row, text=body, receipt_groups=remaining, media_receipts=media,
                                        message_id=ids[-1] if ids else ""))
            elif row.message_id == key:
                changed = True
            else:
                kept.append(row)
        if not changed:
            return False
        # Rotate tail identity to invalidate TurnReads even on non-tail recalls.
        if kept:
            kept[-1] = replace(kept[-1])
        self._chats[umo] = deque(kept, maxlen=bucket.maxlen)
        return True

    def add_self(
        self,
        umo: str,
        text: str,
        ts: float | None = None,
        *,
        unsent: bool = False,
        receipt_groups: tuple = (),
        media_receipts: tuple = (),
    ) -> None:
        """记下自己说过的话。少了这一步，它下一轮会把自己的输出当成别人说的。

        ``unsent=True`` 用于彩排：话没真发出去，但下一轮的判断需要「说过之后」的
        状态。标出来，台账才不会把虚构当事实。
        """
        if unsent or delivery_parts.render(receipt_groups) != text:
            receipt_groups = ()
        ids = delivery_parts.identities(receipt_groups)
        self.add(
            umo,
            text=text,
            message_id=ids[-1] if ids else "",
            receipt_groups=receipt_groups,
            media_receipts=media_receipts if receipt_groups else (),
            sender_name=SELF_LABEL,
            is_self=True,
            ts=ts,
            unsent=unsent,
        )

    def tail(self, umo: str) -> Line | None:
        """Current append marker without creating a bucket or copying history."""
        rows = self._chats.get(umo)
        return rows[-1] if rows else None

    def lines(self, umo: str) -> list[Line]:
        return list(self._chats.get(umo) or ())

    def recent(
        self,
        umo: str,
        limit: int = DEFAULT_RECENT,
        *,
        drop_last: int = 0,
        self_label: str = SELF_LABEL,
    ) -> list[str]:
        """取最近若干条，渲染成可读行。

        ``drop_last`` 用来剔掉「触发这一轮的那条」——它已经在 prompt 里单独出现过，
        再出现在历史里会让模型以为是两件事。
        """
        rows = self.lines(umo)
        if drop_last > 0:
            rows = rows[:-drop_last]
        if not rows:
            return []
        tail = rows[-max(1, int(limit)) :]
        return [line.render(self_label) for line in tail]

    def members(self, umo: str, limit: int = 8, now: float | None = None) -> list[dict]:
        """在场的人，按最近发言排序。planner 需要知道「谁在」，光有「说了什么」不够。

        只统计别人说的——自己不算在场，不然名单里永远躺着「我」。
        """
        rows = self._chats.get(umo) or ()
        now = time.time() if now is None else float(now)
        stat: dict = {}
        for line in rows:
            if line.is_self or not line.sender_name:
                continue
            cur = stat.get(line.sender_name)
            if cur is None:
                stat[line.sender_name] = {"count": 1, "last": line.ts, "id": line.sender_id}
            else:
                cur["count"] += 1
                cur["last"] = max(cur["last"], line.ts)
        ordered = sorted(stat.items(), key=lambda kv: kv[1]["last"], reverse=True)
        out = []
        for name, item in ordered[: max(1, int(limit))]:
            ago = max(0.0, now - item["last"])
            out.append(
                {
                    "name": name,
                    "id": item["id"],
                    "count": item["count"],
                    "ago": ago,
                }
            )
        return out

    @staticmethod
    def render_members(members: list[dict]) -> list[str]:
        """渲染成一行一个「谁，说了几次，多久前」。带次数是因为话多的人往往正被围着说。"""
        rows = []
        for item in members:
            ago = item.get("ago", 0.0)
            if ago < 60:
                span = f"{int(ago)} 秒前"
            elif ago < 3600:
                span = f"{int(ago / 60)} 分钟前"
            elif ago < 86400:
                span = f"{int(ago / 3600)} 小时前"
            else:
                span = f"{int(ago / 86400)} 天前"
            rows.append(f"{item['name']}（{item.get('count', 1)} 句，{span}）")
        return rows

    def last_at(self, umo: str) -> float:
        rows = self._chats.get(umo)
        return float(rows[-1].ts) if rows else 0.0

    def count(self, umo: str) -> int:
        bucket = self._chats.get(umo)
        return len(bucket) if bucket else 0

    def chats(self) -> int:
        return len(self._chats)

    def clear(self, umo: str | None = None) -> None:
        if umo is None:
            self._chats.clear()
            self._order.clear()
            return
        self._chats.pop(umo, None)
        if umo in self._order:
            self._order.remove(umo)


# ---------------------------------------------------------------- 自测
if __name__ == "__main__":
    U = "助手:GroupMessage:1000000001"
    V = "助手:GroupMessage:200000002"

    led = Ledger()
    led.add(U, text="两点半了", sender_id="1", sender_name="阿岚", ts=100.0)
    led.add(U, text="还不睡？", sender_id="2", sender_name="小夏", ts=101.0)
    led.add_self(U, "本王在，说吧", ts=102.0)

    # 1) 基本取用
    rows = led.recent(U, 5)
    assert rows == ["阿岚: 两点半了", "小夏: 还不睡？", "我: 本王在，说吧"], rows
    assert led.count(U) == 3

    # 2) 剔掉触发那条
    assert led.recent(U, 5, drop_last=1) == ["阿岚: 两点半了", "小夏: 还不睡？"]
    assert led.recent(U, 5, drop_last=99) == []

    # 3) 会话隔离
    led.add(V, text="另一个群", sender_name="某人", ts=103.0)
    assert led.count(V) == 1
    assert led.count(U) == 3
    assert led.chats() == 2
    assert "另一个群" not in "".join(led.recent(U, 10))

    # 4) 超长文本截断，不撑爆 prompt
    led.add(U, text="啊" * 500, sender_name="长舌", ts=104.0)
    tail = led.recent(U, 1)[0]
    assert len(tail) <= MAX_TEXT_CHARS + 10, len(tail)

    # 5) 空白文本不产出空行
    led.add(U, text="   \n  ", sender_name="哑巴", ts=105.0)
    assert led.recent(U, 1) == ["哑巴: （无文字）"]

    # 6) 单会话容量裁剪：只留最新
    small = Ledger(max_lines=3)
    for i in range(10):
        small.add(U, text=f"第{i}句", sender_name="人", ts=float(i))
    assert small.count(U) == 3
    assert small.recent(U, 10)[-1] == "人: 第9句"
    assert small.recent(U, 10)[0] == "人: 第7句"

    # 7) 会话数上限：最老的被挤掉
    many = Ledger(max_chats=2)
    many.add("a", text="1", ts=1.0)
    many.add("b", text="2", ts=2.0)
    many.add("c", text="3", ts=3.0)
    assert many.chats() <= 2, many.chats()
    assert many.count("a") == 0

    # 8) 空 umo 不入账
    before = led.chats()
    led.add("", text="x")
    assert led.chats() == before

    # 9) last_at / clear
    assert led.last_at(U) == 105.0
    led.clear(U)
    assert led.count(U) == 0 and led.recent(U, 5) == []
    led.clear()
    assert led.chats() == 0

    # 10) 空台账不崩
    fresh = Ledger()
    assert fresh.recent("none", 5) == []
    assert fresh.last_at("none") == 0.0

    # 11) 在场名单：按最近发言排序，自己不算
    led2 = Ledger()
    now = 1000.0
    led2.add(U, text="a", sender_id="1", sender_name="阿岚", ts=now - 30)
    led2.add(U, text="b", sender_id="2", sender_name="小夏", ts=now - 20)
    led2.add(U, text="c", sender_id="1", sender_name="阿岚", ts=now - 10)
    led2.add_self(U, "我自己", ts=now - 5)
    mem = led2.members(U, now=now)
    assert [m["name"] for m in mem] == ["阿岚", "小夏"], mem
    assert mem[0]["count"] == 2 and mem[0]["id"] == "1"
    assert abs(mem[0]["ago"] - 10.0) < 1e-6
    rendered = Ledger.render_members(mem)
    assert rendered[0] == "阿岚（2 句，10 秒前）", rendered
    assert all("我" not in r for r in rendered)

    # 12) 空台账的名单
    assert Ledger().members("none") == []

    # 13) 「对谁说」要进台账，也要能被 planner 看见
    led3 = Ledger()
    led3.add(U, text="你怎么看", sender_id="1", sender_name="阿岚", reply_to="小夏", ts=1.0)
    led3.add(U, text="都来", sender_id="2", sender_name="小夏", at_names=("阿岚", "长舌"), ts=2.0)
    led3.add(U, text="随便", sender_id="1", sender_name="阿岚", ts=3.0)
    rows3 = led3.recent(U, 5)
    assert rows3[0] == "阿岚→小夏: 你怎么看", rows3
    assert rows3[1] == "小夏→阿岚、长舌: 都来", rows3
    assert rows3[2] == "阿岚: 随便", rows3
    line3 = led3.lines(U)[0]
    assert line3.reply_to == "小夏" and led3.lines(U)[1].at_names == ("阿岚", "长舌")

    # 14) 彩排未发要标出来，不能伪装成真说过
    led4 = Ledger()
    led4.add_self(U, "本王在", ts=1.0, unsent=True)
    led4.add_self(U, "真发了", ts=2.0)
    rows4 = led4.recent(U, 5)
    assert rows4[0] == "我: 本王在（彩排，未发出）", rows4
    assert rows4[1] == "我: 真发了", rows4
    assert led4.lines(U)[0].unsent is True and led4.lines(U)[1].unsent is False
    # 彩排线不影响在场名单（自己本来就不算在场）
    assert led4.members(U) == []

    print("ledger: all assertions passed")
