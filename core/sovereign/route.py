"""统御核心 · 话题归属。

jev 判「该不该接」，但有一种情况它看不见：**两个人在那儿一对一聊，跟你没关系。**
这时候哪怕群里再热闹，插一句都是打扰。本模块就判这一件事。

不做真正的 NLP 聚类——那是给离线分析用的，线上要的是毫秒级的粗判。
只看三个信号，都可解释：

    提没提我      文本里出现我的名字，这条线是我的
    我最近在不在  最近几条里有没有我说的话，有就是我的线
    是不是两人转  尾部连续两个固定的人在互说，第三个人插进去就是外人

四档：``mine`` / ``adjacent`` / ``open`` / ``foreign``。
``foreign`` 不直接掐死，只把权重压很低——完全禁掉会漏掉那些值得插一句的场合。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

THREAD_MINE = "mine"
THREAD_ADJACENT = "adjacent"
THREAD_OPEN = "open"
THREAD_FOREIGN = "foreign"
KINDS = (THREAD_MINE, THREAD_ADJACENT, THREAD_OPEN, THREAD_FOREIGN)

MINE_WINDOW = 5        # 往回看几条找自己
PAIR_RUN = 3           # 连续几条由同两个人交替才算「两人转」
MAX_SCAN = 12          # 最多往回扫几条


@dataclass
class Thread:
    kind: str = THREAD_OPEN
    reason: str = ""
    pair: tuple = ()
    self_recent: int = 0

    @property
    def foreign(self) -> bool:
        return self.kind == THREAD_FOREIGN

    @property
    def mine(self) -> bool:
        return self.kind == THREAD_MINE

    def one_line(self) -> str:
        pair = "|".join(self.pair) if self.pair else "-"
        return f"thread={self.kind} reason={self.reason} pair={pair} self_recent={self.self_recent}"


def _norm(text: str) -> str:
    return " ".join(str(text or "").split())


def classify(
    history: list,
    *,
    text: str,
    self_names: tuple = (),
    sender_id: str = "",
    mine_window: int = MINE_WINDOW,
    pair_run: int = PAIR_RUN,
    max_scan: int = MAX_SCAN,
) -> Thread:
    """判这条消息落在哪条线上。纯函数，不碰网络也不碰状态。"""
    body = _norm(text)

    # 1) 点我名字了，这条线就是我的
    for name in self_names or ():
        name = str(name or "").strip()
        if name and name in body:
            return Thread(THREAD_MINE, "named")

    # An explicit invitation to the group is not a private exchange.
    if re.match(r"^(?:请问|麻烦)?(?:大家|大伙|各位|群友们?|有没有人|谁知道|有人知道)", body):
        return Thread(THREAD_OPEN, "public_invitation")

    # 2) 我最近正在这条线上
    delivered = [row for row in history or () if not getattr(row, "unsent", False)]
    window = delivered[-max(1, int(mine_window)) :]
    self_recent = sum(1 for line in window if getattr(line, "is_self", False))
    if self_recent:
        return Thread(THREAD_ADJACENT, "i_was_there", self_recent=self_recent)

    # 3) 两人转：从尾部往回扫，超过两个人就停
    labels = {}
    turns = []
    for line in reversed(delivered[-max(1, int(max_scan)) :]):
        if getattr(line, "is_self", False):
            break
        uid = str(getattr(line, "sender_id", "") or "").strip()
        name = str(getattr(line, "sender_name", "") or "").strip()
        if not (uid or name):
            break
        key = ("id", uid) if uid else ("name", name)
        if key not in labels and len(labels) == 2:
            break
        labels.setdefault(key, name or "群成员")
        if not turns or key != turns[-1]:
            turns.append(key)
    if len(turns) >= max(3, int(pair_run)) and len(labels) == 2:
        if sender_id and all(k[0] == "id" for k in labels) and ("id", str(sender_id)) not in labels:
            return Thread(THREAD_OPEN, "third_speaker")
        return Thread(THREAD_FOREIGN, "two_party", tuple(sorted(labels.values())))

    # 4) 其余：开放话题
    return Thread(THREAD_OPEN, "open")
