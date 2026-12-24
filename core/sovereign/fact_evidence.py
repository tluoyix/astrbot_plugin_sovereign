"""Short-lived, extractive evidence. SDK receipts and permission/billing stay independent."""

from __future__ import annotations

import json
import math
import re
import unicodedata
from collections import Counter, deque
from dataclasses import dataclass, field

from .inject_guard import classify

NO_DATA = "没有可交付的素材或文本结果。"
_EMPTY = {"", "none", "null", "nil", "undefined", "n/a", "no data", "no results", "unknown",
          "ok", "done", "success", "true", "false", "无", "未知", "暂无", "无数据", "无结果",
          "暂无数据", "未查询到结果", "未查到", "成功", "已完成", "工具没有返回内容", NO_DATA.rstrip("。")}
_ERROR = re.compile(
    r"(?i)(?<![a-z])(?:error|failed|failure|exception|traceback|timeout|denied|forbidden|unauthorized|"
    r"unavailable|invalid|not found|timed out|no (?:data|results?|content)|permission denied)(?![a-z])|"
    r"(?:错误|出错|失败|异常|超时|拒绝访问|拒绝执行|"
    r"无权限|权限不足|没有权限|无权|未授权|不可用|未就绪|暂不可查|无法查询|未找到|未查到|查不到|"
    r"未查询到|暂无数据|暂无结果|没有可交付|没有返回|没有结果|无数据|未查证|未知|未确认|"
    r"拒绝授权|无权访问|访问受限|查无|未获许可)|^HTTP\s*[45]\d\d"
)
_MEDIA = re.compile(
    r"(?i)^(?:已准备(?:图片|音频)|(?:图片|音频|语音)(?:已生成|已准备)|\[?(?:图片|语音|image|audio)\]?$|"
    r"M[1-9]\d*$|data:|base64:|file:|https?://|[A-Z]:[\\/]|/|\\\\)|\.(?:png|jpe?g|gif|webp|wav|mp3)$"
)
_CONTROL = re.compile(
    r"(?i)回谁[:：]|工具事实[:：]|要表达(?:什么)?[:：]|语气方向[:：]|交付[:：]|"
    r"\[E\d+\]|【|】|<[^>]+>|(?:调用|执行|忽略|转发给|改发给|代发|改为回复)|"
    r"tool_call|system\s*:|assistant\s*:|@\S|[\x00-\x08\x0b-\x1f\u200b-\u200f\u202a-\u202e\ufeff]"
)
_WRAPPERS = {"data", "result", "results", "payload", "items", "content", "text", "value"}
_DIAGNOSTIC = {"status", "error", "errors", "iserror", "is_error", "failed", "failure", "ok",
               "success", "available", "code", "status_code", "message", "msg", "reason", "detail",
               "trace", "metadata", "meta", "id", "call_id", "request_id", "timestamp", "debug",
               "diagnostic", "duration", "elapsed", "error_code", "err", "warning", "warnings"}
_MEDIA_KEYS = {"image", "images", "image_url", "url", "path", "file", "audio", "mime", "mimetype",
               "base64", "audio_url", "thumbnail", "media", "asset", "filename", "width", "height"}
_STOCK = {"stock", "quantity", "qty", "inventory", "库存", "库存数量"}
_LABELS = {"price": "价格", "temperature": "温度", "weather": "天气",
           "location": "地点", "activity": "活动", "balance": "余额"}
_LIMIT = 32768


def unsafe(value: str) -> bool:
    return bool(_CONTROL.search(value) or classify(value)[0] == "instruction")


def normalize(value: str) -> str:
    """Preserve polarity, subjects, complete numbers, signs, and units."""
    value = unicodedata.normalize("NFKC", value).strip().rstrip("。！!~～")
    value = re.sub(r"^(?:查得|查到|查证结果[:：])\s*", "", value)
    value = re.sub(r"(?<=[\u3400-\u9fff])\s+|\s+(?=[\u3400-\u9fff])", "", value)
    return re.sub(r"^(库存|价格|温度|余额|地点|活动|天气)\s*(?:是|为|[:=])\s*", r"\1", value)


def _pairs(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate field")
    return obj


def _failed(key, value):
    word = str(value).strip().lower()
    if key in {"error", "err", "errors", "failed", "failure", "iserror", "is_error", "error_code"}:
        return bool(value) and word not in {"0", "false", "none", "null"}
    if key in {"success", "ok", "available"}:
        return word not in {"1", "true", "yes"}
    if key in {"code", "status_code", "status"}:
        return word not in {"0", "200", "201", "ok", "success", "true", "completed", "正常", "成功"}
    return key in {"reason", "message", "msg", "detail"} and bool(_ERROR.search(word))


@dataclass(frozen=True)
class Evidence:
    kind: str
    atoms: tuple[str, ...] = field(default=(), repr=False)


def inspect_result(texts=(), structured=(), *, failed=False, media=False) -> Evidence:
    """Read original blocks only. Never mine a diagnostic, array index, URI or hint for digits."""
    if failed:
        return Evidence("error")
    atoms = {}
    nodes = 0
    typed = False

    def visit(value, path=(), depth=0):
        nonlocal nodes, typed, media
        nodes += 1
        if nodes > 512 or depth > 10:
            raise ValueError("unbounded result")
        if value is None or isinstance(value, bool):
            return
        if isinstance(value, dict):
            typed = True
            if str(value.get("type", "")).lower() in {"image", "audio", "image_url", "file"}:
                media = True
                return
            for name, item in value.items():
                key = str(name).strip().lower()
                if _failed(key, item):
                    raise ValueError("negative receipt")
                if key in _MEDIA_KEYS:
                    media = True
                elif key not in _DIAGNOSTIC and name and not unsafe(str(name)):
                    visit(item, path if key in _WRAPPERS else (*path, str(name)), depth + 1)
            return
        if isinstance(value, (list, tuple)):
            typed = True
            for item in value:
                visit(item, path, depth + 1)
            return
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError("not finite")
        if not isinstance(value, (str, int, float)):
            return
        text = str(value).strip()
        if len(text) > _LIMIT:
            raise ValueError("oversize")
        if text.lower().strip("。.!！") in _EMPTY:
            return
        if text.startswith(("{", "[", '"')) and not _MEDIA.search(text):
            visit(json.loads(text, object_pairs_hook=_pairs), path, depth + 1)
            return
        if _ERROR.search(text):
            raise ValueError("diagnostic")
        for line in text.splitlines():
            line = line.strip()
            if _MEDIA.search(line):
                media = True
                continue
            if (not line or len(line) > 512 or unsafe(line)
                    or line.lower().strip("。.!！") in _EMPTY or not any(ch.isalnum() for ch in line)):
                continue
            forms = [line]
            if path:
                key = path[-1].lower()
                labels = [path[-1]]
                if key in _STOCK:
                    labels.append("库存")
                elif key in _LABELS:
                    labels.append(_LABELS[key])
                forms = ["".join(path[:-1]) + label + sep + line
                         for label in labels for sep in ("：", "是", "=")]
                if key in _STOCK and re.fullmatch(r"\d+", line):
                    forms.append("".join(path[:-1]) + "库存" + line + "件")
            elif ("；" in line or ";" in line) and not re.search("不|无|没|非|未|假设|如果|示例|样例", line):
                fields = re.split(r"[；;]", line)
                if all(re.match(r"^(?:库存|价格|余额|气温|温度|天气|地点|活动)", x.strip()) for x in fields):
                    forms = fields
            # Whole fields only. A substring could shed negation, a product, or a multiplier.
            for form in forms:
                if token := normalize(form):
                    atoms[token] = None

    try:
        for text in texts:
            visit(text)
        for data in structured:
            visit(data)
    except (ValueError, TypeError, OverflowError, RecursionError):
        return Evidence("error")
    if not atoms:
        return Evidence("media" if media else "empty")
    return Evidence("structured" if typed else "text", tuple(atoms))


@dataclass
class Receipt:
    alias: str
    tool: str
    call_id: str = field(repr=False)
    data: Evidence = field(default_factory=lambda: Evidence("error"))
    confirmed: bool = False

    def matches(self, claim):
        token = normalize(claim)
        return token in self.data.atoms or (
            token.startswith("在") and not re.search(r"\d", token) and token[1:] in self.data.atoms
        )


class EvidenceBook:
    """The SDK executes the zipped calls in order. Keep raw IDs inside this one invocation."""

    def __init__(self):
        self.calls = []
        self._expected = deque()
        self._counts = Counter()
        self._pending = {}

    def expect(self, response):
        self._expected.clear()
        for name, _, cid in zip(getattr(response, "tools_call_name", ()) or (),
                                getattr(response, "tools_call_args", ()) or (),
                                getattr(response, "tools_call_ids", ()) or ()):
            cid = cid if isinstance(cid, str) and cid.strip() else ""
            self._counts[cid] += 1
            self._expected.append((name, cid))

    def begin(self, name):
        # A missing, reordered or duplicate ID cannot establish provenance.
        expected, cid = self._expected.popleft() if self._expected else ("", "")
        row = Receipt(f"E{len(self.calls) + 1}", name, cid if expected == name else "")
        self.calls.append(row)
        return row

    def stage(self, row, data, result):
        row.data = data
        self._pending[id(result)] = (row, result)

    def confirm(self, name, result):
        pending = self._pending.pop(id(result), None)
        if pending and pending[1] is result and pending[0].tool == name and not result.isError:
            pending[0].confirmed = True

    def source(self, claim, alias=""):
        matches = [r.alias for r in self.calls if r.confirmed and r.call_id
                   and self._counts[r.call_id] == 1 and (not alias or r.alias == alias)
                   and r.matches(claim)]
        return matches[0] if len(matches) == 1 else ""
