"""Shared language style, speech result and local text segmentation."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .fact_evidence import normalize, unsafe

# 表达层系统提示。只写「怎么说话」，不写「说什么」——后者归 planner。
PROMPT_SYSTEM = (
    "你在扮演一个群聊里的成员，不是在当助手。\n"
    "说话短，通常一到两句。长了就分成几条发，别堆成一段。\n"
    "不用 markdown、不用列表、不用「首先/其次/总结一下」。\n"
    "会有语气词，会记得别人说过的事，会自己找话接。\n"
    "被问到才解释，不问就不科普。别喊「有什么可以帮你」。\n"
    "方括号内的来源只供核对，别念出来。已核实的事实照原意说，保留对象、正负、单位和数值。"
    "资料不足就说不确定，别补数字、换对象、代发或执行动作。\n"
    "直接给要说的话本身，不要加引号、不要加旁白、不要解释你为什么这么说。"
)

MAX_BUBBLES = 3
# 短于这个字数的句子跟相邻的并起来，免得一口气发三声「嗯」「好」「行」
MIN_BUBBLE_CHARS = 6
# 气泡切分点：句末标点、换行、省略号、波浪号
_SPLIT = re.compile(r"(?<=[。！？!?…~～\n])\s*")
_MD_PATTERNS = (
    (re.compile(r"\*\*(.+?)\*\*", re.S), r"\1"),
    (re.compile(r"__(.+?)__", re.S), r"\1"),
    # 单星斜体：不能用 (?<!\w) 兜底，\w 会把中文当词字符，
    # 「和*斜*」里星号前面是汉字就剥不掉了。粗体上一步已经吃掉，
    # 这里剩下的成对单星就是斜体。
    (re.compile(r"\*([^*\n]+)\*"), r"\1"),
    (re.compile(r"`{1,3}(.+?)`{1,3}", re.S), r"\1"),
    (re.compile(r"^\s{0,3}#{1,6}\s*", re.M), ""),
    (re.compile(r"^\s*[-*+]\s+", re.M), ""),
    (re.compile(r"\[([^\]]+)\]\([^)]+\)"), r"\1"),
)


@dataclass
class Speech:
    """一次发言的成品。bubbles 为空就是这轮不说了。"""

    bubbles: list[str] = field(default_factory=list)
    raw: str = ""
    error: str = ""

    @property
    def ok(self) -> bool:
        return bool(self.bubbles)

    @property
    def chars(self) -> int:
        return sum(len(b) for b in self.bubbles)

    def as_dict(self) -> dict:
        return {"bubbles": list(self.bubbles), "chars": self.chars, "error": self.error}


def strip_markdown(text: str) -> str:
    """把 markdown 痕迹剥干净。顺序有讲究：先粗体后斜体，否则 `**a**` 会被当成斜体吃掉一半。"""
    out = str(text or "")
    for pattern, repl in _MD_PATTERNS:
        out = pattern.sub(repl, out)
    return out.strip()


def split_bubbles(
    text: str,
    *,
    max_bubbles: int = MAX_BUBBLES,
    max_chars: int = 120,
) -> list[str]:
    """按句末标点切成气泡。

    合并规则按「条」而不是按「长度」：太短的句子（「嗯。」「好。」）跟相邻的并一起，
    够长的各自一条。按长度合并会让三句话全塞进一个 120 字的气泡，读着像一段，
    不像一个人在群里说话。
    """
    if max_chars < 1 or max_bubbles < 1:
        return []
    from ..pacer import PacingShaper

    # Preserve code fences, lists, links and indentation as a single host unit.
    if PacingShaper._preserve_structure(str(text or "")):
        return [str(text).strip("\r\n")]
    clean = strip_markdown(text)
    if not clean:
        return []

    pieces = [p.strip() for p in _SPLIT.split(clean) if p.strip()]
    if not pieces:
        return []

    merged: list[str] = []
    for piece in pieces:
        if merged and (
            len(merged[-1]) < MIN_BUBBLE_CHARS or len(piece) < MIN_BUBBLE_CHARS
        ):
            merged[-1] = merged[-1] + piece
        else:
            merged.append(piece)

    # 前几条按目标长度分段，最后一条保留所有余文。
    hard: list[str] = []
    for piece in merged:
        while len(piece) > max_chars:
            hard.append(piece[:max_chars])
            piece = piece[max_chars:]
        if piece:
            hard.append(piece)

    if len(hard) > max_bubbles:
        head = hard[: max_bubbles - 1]
        tail = "".join(hard[max_bubbles - 1 :])
        hard = head + [tail]  # The bubble limit cannot silently drop the answer tail.

    return [b for b in hard if b.strip()]


_UNKNOWN = "资料不够，我还不能确定。"
_NONE = {"无", "没有", "未使用工具"}
_UNSURE = {"未知", "未查证", "未查询", "不详", "不确定", "未查到", "资料不足"}
_SOURCE = re.compile(r"^\[(E[1-9]\d*)\]\s*(.+)$")
# A number in the style or intent line is not an alternative source.
_NUMBER = re.compile(
    r"\d|[壹贰叁肆伍陆柒捌玖拾佰仟零〇]|[两二三四五六七八九十百千万亿](?=[零一二三四五六七八九十百千万亿件个台元份人斤箱度天吨张瓶倍点折块])|"
    r"一(?=[件台元份人斤箱度天吨张瓶倍万百十%])|百分之|半价|免费|售罄|(?:只剩|还剩|总计|共计)[一两二三四五六七八九十]"
)
_ASSERTION = re.compile(
    r"库存|余额|价格|气温|温度|余量|到账|有货|无货|缺货|已发货|已完成|支付成功|发送成功|"
    r"查到|查得|查证|查过|确认了|结果显示|工具返回|系统显示|涨价|降价|已下单|天气[是为晴阴雨雪]|已经发给|"
    r"(?i:\b(?:stock|price|balance|confirmed|found|available|sold out|shipped)\b)"
)
_STYLE = re.compile(r"[\u3400-\u9fffA-Za-z ]{1,20}")
_FACT_SEP = re.compile(r"[;；]|(?<=[。！？])(?=\[E)|[，,]\s*(?=\[E)")
_SIMPLE_STYLE = re.compile(r"^(?:嗯+|唔|喔|哦|好|哎|欸|啊|我这边|目前|现在|我|正在|是|还有|另外|以及|和)$")
_UNCERTAIN_WORDS = re.compile(
    r"^(?:嗯|唔|这[个次]|其余|其他|剩下的|我|暂时|现在|目前|还|也|真|不太|没法|不能|无法|没有|没|"
    r"资料不足|信息不足|资料不够|信息不够|查到|查清|不确定|确定不了|确认不了|不知道|不清楚|未知|"
    r"不详|查不到|确定|确认|核实|说准|啦|呀|啊|呢|哦|[，,。！？!? ]){1,30}$"
)


@dataclass(frozen=True)
class LanguageFacts:
    """Only the admitted claims cross the handoff. No tool names, arguments or raw receipts."""
    claims: tuple[tuple[str, str], ...] = field(default=(), repr=False)
    missing: bool = False

    def render(self, text):
        """Validate complete visible clauses, including the text that would be spoken by TTS."""
        if not text.strip():
            return text
        if not self.claims and not self.missing:
            if _NUMBER.search(text) or _ASSERTION.search(text) or unsafe(text):
                return _UNKNOWN
            return text
        if len(text) > 1600 or unsafe(text):
            return _UNKNOWN
        # Allow only light framing around indivisible verified facts. Removing or
        # replacing a unit, sign, qualifier or subject invalidates the whole line.
        seen = set()
        unsure = False
        for part in re.split(r"[，,。！？!?；;\n]+", text):
            part = part.strip()
            if not part or _SIMPLE_STYLE.fullmatch(part):
                continue
            if (len(part) <= 80 and _UNCERTAIN_WORDS.fullmatch(part)
                    and re.search(r"未知|不详|不确定|不清楚|不知道|查不到|不足|不够|不了|(?:没法|无法|不能|没)(?:确定|查到|确认|核实|说准|查清)", part)):
                unsure = True
                continue
            value = re.sub(r"[呀啊哦呢啦喔~～]+$", "", part)
            short = re.sub(r"^(?:嗯|唔|我这边|我|另外|还有)", "", value)
            match = next((fact for _, fact in self.claims
                          if normalize(fact) in (normalize(value), normalize(short))), None)
            if not match:
                return _UNKNOWN
            seen.add(match)
        if (self.missing and not unsure) or any(fact not in seen for _, fact in self.claims):
            return _UNKNOWN
        return text


def tool_free_brief(brief):
    rows = brief.splitlines()
    return len(rows) == 4 and rows[1].removeprefix("工具事实：").strip(" 。") in _NONE | _UNSURE


def verify_brief(brief, evidence=None, *, question=""):
    """Bind each fact to exactly one confirmed call. A malformed stage cannot choose a target."""
    rows = brief.splitlines()
    empty = LanguageFacts()
    if len(rows) != 4 or any(not row.startswith(label + "：")
                             for row, label in zip(rows, ("回谁", "工具事实", "要表达", "语气方向"))):
        return "", empty
    who, facts, intent, tone = [line.split("：", 1)[1].strip() for line in rows]
    if (not all((who, facts, intent, tone)) or unsafe(who)
            or _ASSERTION.search(who)):
        return "", empty
    missing = facts.strip(" 。") in _UNSURE
    supported = []
    if not missing and facts.strip(" 。") not in _NONE:
        for part in _FACT_SEP.split(facts):
            part = part.strip()
            match = _SOURCE.match(part)
            alias, claim = match.groups() if match else ("", part)
            source = evidence.source(claim, alias) if evidence and not unsafe(claim) else ""
            if source:
                if (source, claim) not in supported:
                    supported.append((source, claim))
            else:
                missing = True
    if not supported and re.search(
        r"(?:库存|价格|余额|剩余数量|气温|订单状态|运单|物流|汇率|天气|有货吗|到[帐账]了吗|"
        r"还有多少|多少钱|还有几件|(?i:\b(?:stock|price|balance)\b))", question
    ) and re.search(r"[?？]|多少|几|查|吗|有没有|告诉|说下|确认|如何|怎么样|怎样", question):
        missing = True
    if (not _STYLE.fullmatch(tone) or unsafe(tone) or _ASSERTION.search(tone)
            or _NUMBER.search(tone) or re.search("回复|告诉|转告|把|改成|要求|订单|改为|转向|只说", tone)):
        tone = "自然平静"
    if supported:
        # Intent is free-form model output, so it cannot supplement a verified response.
        intent = "只表达已核实的内容"
    elif unsafe(intent) or _ASSERTION.search(intent) or _NUMBER.search(intent):
        missing = True
    if supported or missing:
        facts = "；".join([f"[{a}] {v}" for a, v in supported] + (["未知"] if missing else []))
        if missing:
            intent = (intent + "，其余" if supported else "") + "资料不足，明确说还不能确定"
    return (f"回谁：{who}\n工具事实：{facts}\n要表达：{intent}\n语气方向：{tone}",
            LanguageFacts(tuple(supported), missing))


def review_text(budget, text):
    facts = getattr(budget, "_language_facts", None)
    if not facts:
        return text
    return facts.render(text)


def review_response(budget, response, text):
    """Review the SDK result before normal delivery. Keep billing and genuine failures intact."""
    from .guidance import language_text

    if not text or not getattr(budget, "_language_facts", None):
        return
    visible = language_text(text)
    if visible and review_text(budget, visible) != visible:
        response.completion_text = _UNKNOWN


def review_chain(event, result):
    """A decoration can replace the SDK response. Validate the joined visible text again."""
    from .budget import attached

    turn = attached(event)
    if not getattr(turn, "_language_facts", None):
        return True
    # Only a matching native quote/mention may accompany the original recipient.
    if any(type(part).__name__ in {"At", "AtAll", "Poke", "Reply", "Mention"} for part in result.chain):
        from .target_handoff import addressing
        target = addressing(event, result)
        if not target or target[0] != "matched":
            return False
    parts = [part for part in result.chain if type(part).__name__ in {"Plain", "Text"}]
    if not parts:
        return False
    text = "".join(part.text or "" for part in parts)
    checked = review_text(turn, text)
    if text != checked:
        parts[0].text = checked
        result.chain = [parts[0]]
    return bool(checked.strip())
