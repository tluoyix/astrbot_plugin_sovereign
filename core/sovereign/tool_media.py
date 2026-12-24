"""Turn-scoped media returned by standard, already authorized AstrBot tools."""

from __future__ import annotations

import asyncio
import base64
import contextvars
import copy
import json
import re
from contextlib import aclosing
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import url2pathname

from .budget import attached
from .fact_evidence import NO_DATA, EvidenceBook, inspect_result

MAX_BYTES = 8 * 1024 * 1024
MAX_ITEMS = 4
_CHOICE = re.compile(r"交付[：:]\s*(文字|语音|(?:附加|仅发)\s*M[1-4])\s*")
_HINT = (
    "\n按语境自主决定是否调用可用工具，包括表情、图片生成或语音。"
    "严肃话题不自行加表情。没有用户需求不要擅自触发收费生成。"
    "工具只能准备素材，不能代发。工具返回的本轮素材号 M1 等可在四行摘要后单列第五行"
    "“交付：附加 M1”（文字后配图）或“交付：仅发 M1”（单独图片或音频）。"
    "搜索结果中的候选编号与素材号不同。需要选图时先搜索再用相应工具取得实际素材。"
    "按本轮调用顺序给来源编号 [E1]、[E2]，失败也占号。"
    "有事实时逐项照录含对象、数值和单位的完整证据，每项前标对应来源，用分号分隔。"
    "只引用本轮原始结果，空、错误、媒体或诊断不能作证，查不到填未知。"
    "只发文字就省略第五行。不要在摘要中写工具参数、素材号、路径或声称已发出。"
)
_VOICE_HINT = "也可单列“交付：语音”，由宿主语音服务朗读最终台词。"


@dataclass(frozen=True)
class Asset:
    kind: str
    data: str = field(repr=False)
    tool: str = ""

    def component(self):
        from astrbot.core.message.components import Image, Record

        factory = Image if self.kind == "image" else Record
        return factory.fromBase64(self.data)


def _kind(data):
    if data.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"GIF87a", b"GIF89a", b"BM")):
        return "image"
    if data[:4] == b"RIFF":
        return {b"WEBP": "image", b"WAVE": "audio"}.get(data[8:12])
    if data.startswith((b"OggS", b"ID3", b"fLaC", b"#!AMR", b"#!SILK", b"\x02#!SILK")):
        return "audio"
    if (len(data) >= 2 and data[0] == 255 and data[1] & 224 == 224) or data[4:8] == b"ftyp":
        return "audio"
    return None


def _snapshot(kind, value, name, *, inline=False):
    """Only typed media, never fetch a URL or interpret a text tool result as a path."""
    try:
        if not isinstance(value, str) or not value:
            return
        if inline or value.startswith("base64://"):
            encoded = value if inline else value[9:]
            if len(encoded) > 4 * ((MAX_BYTES + 2) // 3):
                return
            raw = base64.b64decode(encoded, validate=True)
        else:
            if len(value) > 4096 or value.startswith(("//", "\\\\")):
                return
            if value.startswith("file:"):
                uri = urlsplit(value)
                if uri.netloc or uri.query or uri.fragment:
                    return
                value = url2pathname(uri.path)
            if value.startswith(("//", "\\\\")):
                return
            path = Path(value)
            if not path.is_absolute() or path.is_symlink() or not path.is_file():
                return
            with path.open("rb") as handle:
                raw = handle.read(MAX_BYTES + 1)
        if len(raw) <= MAX_BYTES and _kind(raw) == kind:
            return Asset(kind, base64.b64encode(raw).decode("ascii"), name)
    except (OSError, ValueError, TypeError, OverflowError):
        return


@dataclass
class Choice:
    mode: str
    asset: Asset | None = field(default=None, repr=False)
    trace: str = ""
    claimed: bool = False
    permit: object = field(default=None, repr=False, compare=False)


@dataclass
class _Capture:
    tool: str
    parts: list = field(default_factory=list)
    open: bool = True

    async def component(self, part):
        from astrbot.core.message.components import Image, Record

        if not self.open or len(self.parts) >= MAX_ITEMS:
            return
        if isinstance(part, (Image, Record)):
            kind = "image" if isinstance(part, Image) else "audio"
            item = await asyncio.to_thread(_snapshot, kind, part.file or part.path, self.tool)
            if item:
                self.parts.append(item)


@lru_cache(maxsize=1)
def _scoped_type(base):
    # SDK imports stay lazy for hosts without this agent API. No turn closures.
    class ScopedTool(base):
        async def call(self, context, **arguments):
            return await self._turn.execute(self._original, context, arguments)

    return ScopedTool


@lru_cache(maxsize=64)
def _validated_template(cls, definition):
    # Construct via the SDK on every cache miss. Keep only plain metadata.
    name, description, parameters, timeout = json.loads(definition)
    return cls(name=name, description=description, parameters=parameters,
               execution_timeout=timeout)


def _descriptor(cls, tool):
    values = [tool.name, tool.description, tool.parameters, tool.execution_timeout]
    try:
        # Preserve property order. Avoid coercing tuples, non-string keys or
        # non-JSON extensions into a different schema for validation.
        key = json.dumps(values, ensure_ascii=True, allow_nan=False, separators=(",", ":"))
        if len(key) <= 32768 and json.loads(key) == values:
            template = _validated_template(cls, key)
            fresh = copy.copy(template)
            fresh.parameters = copy.deepcopy(template.parameters)
            return fresh
    except (TypeError, ValueError, RecursionError):
        pass
    # Unusual or oversized schemas keep the regular SDK construction path.
    return cls(name=tool.name, description=tool.description,
               parameters=copy.deepcopy(tool.parameters), execution_timeout=tool.execution_timeout)


def usable_result(text):
    """Transport instructions and empty serializations are not factual support."""
    return isinstance(text, str) and bool(inspect_result((text,)).atoms)


class ToolTurn:
    """One invocation-local adapter. Neither the manager nor registered tools are mutated."""

    def __init__(self, voice=False, *, authority=None):
        self.voice = voice
        self.authority = authority
        self.evidence = EvidenceBook()
        self.assets = []
        self.current = contextvars.ContextVar("sovereign_tool_output", default=None)

    @property
    def instruction(self):
        return _HINT + (_VOICE_HINT if self.voice else "")

    async def capture_send(self, message=None, **kwargs):
        capture = self.current.get()
        if capture is None or not capture.open:
            raise RuntimeError("Delivery is disabled during logic generation")
        if message is None:
            message = kwargs.get("message_chain")
        parts = getattr(message, "chain", None)
        if not isinstance(parts, (tuple, list)):
            raise RuntimeError("Unsupported tool delivery")
        before = len(capture.parts)
        for part in parts[:16]:
            await capture.component(part)
        if len(capture.parts) == before:
            raise RuntimeError("Only image and audio results may be staged")
        # Deliberately no platform receipt. This is not a send.
        return None

    def select(self, raw, trace):
        from .media_access import Permit

        def permit(name):
            return Permit(self.authority, name) if self.authority is not None else None

        rows = raw.strip().splitlines()
        if len(rows) != 5:
            return raw, None
        match = _CHOICE.fullmatch(rows[-1].strip())
        if not match:
            return raw, None
        brief = "\n".join(rows[:-1])
        value = match[1]
        if value == "语音" and self.voice:
            return brief, Choice("voice", trace=trace, permit=permit(""))
        if "M" in value:
            i = int(value[-1]) - 1
            if i < len(self.assets):
                asset = self.assets[i]
                mode = "append" if value.startswith("附加") and asset.kind == "image" else "only"
                return brief, Choice(mode, asset, trace, permit=permit(asset.tool))
        return brief, None

    def wrap(self, original):
        """Delegate through the original SDK executor, including per-call permission checks."""
        from astrbot.core.agent.tool import FunctionTool

        if not isinstance(original, FunctionTool):
            return original
        # Host tools with specialized executor semantics retain their own type.
        if self.authority is None and not getattr(original, "resource_ref", None) and type(original) is not FunctionTool:
            return original
        adapted = _descriptor(_scoped_type(FunctionTool), original)
        adapted._turn = self
        adapted._original = original
        adapted.handler_module_path = original.handler_module_path
        adapted.resource_ref = getattr(original, "resource_ref", None)
        return adapted

    async def execute(self, original, context, arguments):
        try:
            from astrbot.core.astr_agent_runtime.tool_executor import FunctionToolExecutor
        except ModuleNotFoundError as exc:
            if exc.name != "astrbot.core.astr_agent_runtime":
                raise
            from astrbot.core.astr_agent_tool_exec import FunctionToolExecutor
        from mcp.types import CallToolResult, TextContent

        if self.authority is not None:
            original = await self.authority.executable(original)
        row = self.evidence.begin(original.name)
        capture = _Capture(original.name)
        token = self.current.set(capture)
        event = context.context.event
        event.clear_result()
        blocks = []
        structured = None
        payloads = []
        has_media = False
        failed = False
        try:
            # Do not bypass AstrBot's guarded tool or invoke the raw plugin callback.
            if original.handler:
                keys = (original.parameters or {}).get("properties") or {}
                arguments = {k: v for k, v in arguments.items() if k in keys}
            async with aclosing(FunctionToolExecutor.execute(
                tool=original, run_context=context, **arguments
            )) as results:
                async for result in results:
                    if result is None:
                        event.clear_result()
                        continue
                    if not isinstance(result, CallToolResult):
                        continue
                    failed |= bool(result.isError)
                    structured = result.structuredContent
                    if structured is not None:
                        payloads.append(structured)
                    for part in result.content:
                        if part.type in ("image", "audio"):
                            has_media = True
                            if not failed and len(capture.parts) < MAX_ITEMS:
                                item = await asyncio.to_thread(
                                    _snapshot, part.type, part.data, original.name, inline=True)
                                if item:
                                    capture.parts.append(item)
                        else:
                            blocks.append(part)
        finally:
            capture.open = False
            self.current.reset(token)
            event.clear_result()
        if self.authority is not None:
            await self.authority.refresh()
        # Only evaluate original content, before appending our own model instructions.
        data = inspect_result(
            (part.text for part in blocks if part.type == "text"), payloads,
            failed=failed, media=has_media or bool(capture.parts),
        )
        if not failed:
            for item in capture.parts:
                if item not in self.assets and len(self.assets) < MAX_ITEMS:
                    self.assets.append(item)
                if item in self.assets:
                    kind = "图片" if item.kind == "image" else "音频"
                    blocks.append(TextContent(type="text", text=(
                        f"已准备{kind} M{self.assets.index(item) + 1}，尚未发送。需要交付时在第五行选用。")))
        # Preserve exact tool-role payloads for the SDK and the existing receipt observers.
        # A structured-only result must remain block-free for SDK serialization.
        if not blocks and not (structured and data.atoms):
            blocks.append(TextContent(type="text", text=NO_DATA))
        result = CallToolResult(content=blocks, isError=failed, structuredContent=structured)
        self.evidence.stage(row, data, result)
        return result


def voice_enabled(ctx, umo):
    try:
        config = ctx.get_config(umo=umo).get("provider_tts_settings") or {}
        return (config.get("enable") is True
                and callable(getattr(ctx, "get_using_tts_provider_async", None)))
    except (AttributeError, TypeError, ValueError):
        return False


async def _speech(ctx, umo, text, engine):
    if not voice_enabled(ctx, umo) or not text.strip() or len(text) > 1200:
        return
    if engine is not None:
        path = await engine.get_audio(text)
        if path:
            return await asyncio.to_thread(_snapshot, "audio", str(path), "")


async def decorate(core, event, result, text, current):
    """Take exactly one choice after Language. Fall back to the original text on failure."""
    budget = attached(event)
    choice = getattr(budget, "media", None)
    if (not choice or choice.claimed or not budget.issued or not budget.language_ticket
            or choice.trace != budget.language_ticket[0] or not choice.trace
            or event.get_extra("sovereign_trace") != choice.trace
            or budget.panel.owner is not core._turns.panel.owner
            or not budget.panel.language_succeeded() or not current()):
        return
    choice.claimed = True
    asset, choice.asset = choice.asset, None
    try:
        from .media_access import allowed
        if not await allowed(core, event, budget, choice):
            budget.panel.logic["media"] = "text_fallback"
            return
        if choice.mode == "voice":
            if not current():
                return
            asset = await asyncio.wait_for(_speech(core.context, budget.umo, text, choice.permit.voice), 12)
            if not asset or not await allowed(core, event, budget, choice):
                return
        if (not asset or attached(event) is not budget or budget.media is not choice
                or event.get_extra("sovereign_trace") != choice.trace
                or not current() or event.get_result() is not result):
            return
        chain = result.chain
        if not isinstance(chain, list) or not chain:
            return
        from astrbot.core.message.components import Plain
        if not all(isinstance(part, Plain) for part in chain):
            return
        component = asset.component()
        prior = list(chain)
        chain[:] = [*prior, component] if choice.mode == "append" else [component]
        budget.panel.logic["media"] = asset.kind
        return prior, component
    except Exception as exc:
        budget.panel.logic["media"] = "text_fallback"
        from astrbot.api import logger
        logger.warning("[Sovereign] Media fallback: %s", type(exc).__name__)
