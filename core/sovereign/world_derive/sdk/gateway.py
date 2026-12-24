"""Unified LLM, Rerank, Embedding, Token Usage Tracking, and bounded background queue gateway."""

from __future__ import annotations

import asyncio
import inspect
import logging
import math
import time
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from dataclasses import asdict, dataclass, field
from typing import Any

logger = logging.getLogger("sovereign.sdk.gateway")

_CAPTURED_RAW_RESP: ContextVar[Any] = ContextVar("_dynamics_sdk_raw_resp", default=None)


@dataclass(slots=True)
class TokenUsageRecord:
    """Normalized LLM / Rerank / Embedding token usage event emitted by ``LLMGateway``."""

    plugin_id: str
    call_type: str  # "chat" | "rerank" | "embed"
    provider_id: str = ""
    model: str = ""
    umo: str = ""
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    latency_ms: float = 0.0
    estimated: bool = True
    ok: bool = True
    error: str = ""
    created_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def estimate_tokens(text: str) -> int:
    """Fast CJK + Latin token estimator (zero heavy dependencies)."""
    if not text:
        return 0
    cjk = 0
    other = 0
    for ch in text:
        code = ord(ch)
        if 0x4E00 <= code <= 0x9FFF or 0x3040 <= code <= 0x30FF or 0xAC00 <= code <= 0xD7AF or 0x3000 <= code <= 0x303F or 0xFF00 <= code <= 0xFFEF:
            cjk += 1
        elif not ch.isspace():
            other += 1
    if cjk == 0 and other == 0:
        return 0
    return max(1, math.ceil(cjk * 0.85 + other / 4.0))


def _read_attr_or_key(obj: Any, *names: str) -> Any:
    if obj is None:
        return None
    if isinstance(obj, dict):
        for name in names:
            if name in obj and obj[name] is not None:
                return obj[name]
        return None
    for name in names:
        val = getattr(obj, name, None)
        if val is not None:
            return val
    return None


def _as_nonneg_int(value: Any) -> int:
    if value is None or isinstance(value, bool):
        return 0
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def _extract_usage_counts(usage_obj: Any) -> tuple[int, int, int]:
    p = _as_nonneg_int(_read_attr_or_key(usage_obj, "prompt_tokens", "input_tokens", "prompt_token_count", "input"))
    if p == 0:
        p = _as_nonneg_int(_read_attr_or_key(usage_obj, "input_other")) + _as_nonneg_int(
            _read_attr_or_key(usage_obj, "input_cached")
        )
    c = _as_nonneg_int(
        _read_attr_or_key(usage_obj, "completion_tokens", "output_tokens", "candidates_token_count", "output")
    )
    t = _as_nonneg_int(_read_attr_or_key(usage_obj, "total_tokens", "total_token_count", "total"))
    return p, c, t


def _format_exc(exc: BaseException, *, timeout: float | None = None) -> str:
    detail = str(exc).strip()
    name = type(exc).__name__
    if isinstance(exc, TimeoutError) and timeout is not None:
        return f"{name} (timeout={timeout}s): {detail}" if detail else f"{name} (timeout={timeout}s)"
    return f"{name}: {detail}" if detail else name


def extract_or_estimate_usage(
    raw_resp: Any,
    prompt_text: str = "",
    output_text: str = "",
) -> tuple[int, int, int, bool, str]:
    """Extract real token usage from provider/AstrBot responses or fall back to CJK+Latin estimation.

    Returns ``(prompt_tokens, completion_tokens, total_tokens, estimated, model)``.
    """
    model = ""
    candidates: list[Any] = []
    if raw_resp is not None:
        candidates.append(raw_resp)
        raw_comp = _read_attr_or_key(raw_resp, "raw_completion", "raw_response", "response")
        if raw_comp is not None:
            candidates.append(raw_comp)

    usage_candidates: list[Any] = []
    for cand in candidates:
        if not model:
            m = _read_attr_or_key(cand, "model", "model_version", "model_name", "model_id")
            if isinstance(m, str) and m.strip():
                model = m.strip()
        for attr in ("usage", "usage_metadata", "token_usage"):
            u = _read_attr_or_key(cand, attr)
            if u is not None:
                usage_candidates.append(u)

    for usage_obj in usage_candidates:
        p, c, t = _extract_usage_counts(usage_obj)
        if p > 0 or c > 0 or t > 0:
            total = t if t > 0 else (p + c)
            if p == 0 and c == 0 and total > 0:
                p = total
            return p, c, total, False, model

    p_est = estimate_tokens(prompt_text)
    c_est = estimate_tokens(output_text)
    return p_est, c_est, p_est + c_est, True, model


class LLMGateway:
    """Resource-bounded gateway keeping concurrency, queues, and token telemetry safe on 2G RAM hosts."""

    def __init__(
        self,
        *,
        concurrency_limit: int = 2,
        bg_queue_maxsize: int = 32,
        bg_workers: int = 2,
        bg_per_plugin_limit: int = 8,
        default_timeout: float = 20.0,
    ) -> None:
        self._limit = max(1, concurrency_limit)
        self._bg_max = max(1, bg_queue_maxsize)
        self._bg_workers = max(1, bg_workers)
        self._bg_per_plugin_limit = max(1, bg_per_plugin_limit)
        self._timeout = default_timeout
        self._sem: asyncio.Semaphore | None = None
        self._sem_loop: asyncio.AbstractEventLoop | None = None
        self._bg_q: asyncio.Queue[tuple[str, str, Callable[[], Awaitable[Any]], float | None]] | None = None
        self._bg_tasks: list[asyncio.Task[None]] = []
        self._bg_loop: asyncio.AbstractEventLoop | None = None
        self._bg_owner_counts: dict[str, int] = {}
        self._backends: dict[str, Callable[..., Awaitable[Any]] | None] = {"chat": None, "rerank": None, "embed": None}
        self._usage_listener: Callable[[TokenUsageRecord], Any] | None = None
        self._stats = {"inflight": 0, "completed": 0, "errors": 0, "bg_queued": 0, "bg_dropped": 0, "tokens_total": 0}

    def bind_chat(self, fn: Callable[..., Awaitable[str]]) -> None:
        self._backends["chat"] = fn

    def bind_rerank(self, fn: Callable[..., Awaitable[list[dict[str, Any]]]]) -> None:
        self._backends["rerank"] = fn

    def bind_embed(self, fn: Callable[..., Awaitable[list[list[float]]]]) -> None:
        self._backends["embed"] = fn

    def set_usage_listener(self, listener: Callable[[TokenUsageRecord], Any] | None) -> None:
        """Register a fail-open usage telemetry listener (zero overhead when ``None``)."""
        self._usage_listener = listener

    @staticmethod
    def capture_raw_response(raw_resp: Any) -> None:
        """Attach a provider's raw response inside a bound backend so real usage is extracted."""
        _CAPTURED_RAW_RESP.set(raw_resp)

    def record_usage(
        self,
        *,
        plugin_id: str = "astrbot_plugin_sovereign",
        call_type: str = "chat",
        provider_id: str = "",
        model: str = "",
        umo: str = "",
        raw_resp: Any = None,
        prompt_text: str = "",
        output_text: str = "",
        prompt_tokens: int | None = None,
        completion_tokens: int | None = None,
        total_tokens: int | None = None,
        latency_ms: float = 0.0,
        estimated: bool | None = None,
        ok: bool = True,
        error: str = "",
    ) -> TokenUsageRecord:
        """Normalize and emit a ``TokenUsageRecord`` to the registered listener (fail-open)."""
        if prompt_tokens is None and completion_tokens is None and total_tokens is None:
            p, c, t, est, detected_model = extract_or_estimate_usage(raw_resp, prompt_text, output_text)
        else:
            p = _as_nonneg_int(prompt_tokens)
            c = _as_nonneg_int(completion_tokens)
            t = _as_nonneg_int(total_tokens) if total_tokens is not None else (p + c)
            est = False if estimated is None else bool(estimated)
            detected_model = ""
        rec = TokenUsageRecord(
            plugin_id=plugin_id or "astrbot_plugin_sovereign",
            call_type=call_type or "chat",
            provider_id=str(provider_id or ""),
            model=str(model or detected_model or ""),
            umo=str(umo or ""),
            prompt_tokens=p,
            completion_tokens=c,
            total_tokens=t,
            latency_ms=round(max(0.0, float(latency_ms)), 2),
            estimated=est if estimated is None else bool(estimated),
            ok=bool(ok),
            error=str(error or "")[:300],
        )
        self._stats["tokens_total"] += rec.total_tokens
        if self._usage_listener is not None:
            try:
                res = self._usage_listener(rec)
                if inspect.isawaitable(res):
                    try:
                        asyncio.get_running_loop().create_task(res)
                    except RuntimeError:
                        pass
            except Exception as exc:
                logger.warning("LLMGateway usage listener failed: %s", exc)
        return rec

    async def _run(self, kind: str, timeout: float | None, *args: Any, **kwargs: Any) -> Any:
        fn = self._backends.get(kind)
        if fn is None:
            raise RuntimeError(f"LLMGateway '{kind}' backend is not bound.")
        loop = asyncio.get_running_loop()
        if self._sem is None or self._sem_loop is not loop:
            self._sem, self._sem_loop = asyncio.Semaphore(self._limit), loop
        async with self._sem:
            self._stats["inflight"] += 1
            try:
                res = await asyncio.wait_for(fn(*args, **kwargs), timeout=self._timeout if timeout is None else timeout)
                self._stats["completed"] += 1
                return res
            except Exception:
                self._stats["errors"] += 1
                raise
            finally:
                self._stats["inflight"] -= 1

    async def chat(
        self,
        prompt: str,
        *,
        system: str = "",
        provider_id: str = "",
        timeout: float | None = None,
        plugin_id: str = "",
        umo: str = "",
        model: str = "",
        **kwargs: Any,
    ) -> str:
        t0 = time.perf_counter()
        tok = _CAPTURED_RAW_RESP.set(None)
        full_in = f"{system}\n{prompt}" if system else prompt
        try:
            res = await self._run("chat", timeout, prompt, system=system, provider_id=provider_id, **kwargs)
            raw_resp = _CAPTURED_RAW_RESP.get()
            if self._usage_listener is not None or raw_resp is not None:
                self.record_usage(
                    plugin_id=plugin_id or "astrbot_plugin_sovereign",
                    call_type="chat",
                    provider_id=provider_id,
                    model=model,
                    umo=umo,
                    raw_resp=raw_resp,
                    prompt_text=full_in,
                    output_text=str(res or ""),
                    latency_ms=(time.perf_counter() - t0) * 1000.0,
                    ok=True,
                )
            return res
        except Exception as exc:
            if self._usage_listener is not None:
                self.record_usage(
                    plugin_id=plugin_id or "astrbot_plugin_sovereign",
                    call_type="chat",
                    provider_id=provider_id,
                    model=model,
                    umo=umo,
                    prompt_text=full_in,
                    output_text="",
                    latency_ms=(time.perf_counter() - t0) * 1000.0,
                    ok=False,
                    error=_format_exc(exc, timeout=self._timeout if timeout is None else timeout),
                )
            raise
        finally:
            _CAPTURED_RAW_RESP.reset(tok)

    async def rerank(
        self,
        query: str,
        documents: list[str],
        *,
        top_n: int | None = None,
        provider_id: str = "",
        timeout: float | None = None,
        plugin_id: str = "",
        umo: str = "",
        model: str = "",
    ) -> list[dict[str, Any]]:
        t0 = time.perf_counter()
        tok = _CAPTURED_RAW_RESP.set(None)
        full_in = query + "\n" + "\n".join(documents)
        try:
            res = await self._run("rerank", timeout, query, documents, top_n=top_n, provider_id=provider_id)
            if self._usage_listener is not None:
                self.record_usage(
                    plugin_id=plugin_id or "astrbot_plugin_sovereign",
                    call_type="rerank",
                    provider_id=provider_id,
                    model=model,
                    umo=umo,
                    raw_resp=_CAPTURED_RAW_RESP.get(),
                    prompt_text=full_in,
                    output_text="",
                    latency_ms=(time.perf_counter() - t0) * 1000.0,
                    ok=True,
                )
            return res
        except Exception as exc:
            if self._usage_listener is not None:
                self.record_usage(
                    plugin_id=plugin_id or "astrbot_plugin_sovereign",
                    call_type="rerank",
                    provider_id=provider_id,
                    model=model,
                    umo=umo,
                    prompt_text=full_in,
                    output_text="",
                    latency_ms=(time.perf_counter() - t0) * 1000.0,
                    ok=False,
                    error=_format_exc(exc, timeout=self._timeout if timeout is None else timeout),
                )
            raise
        finally:
            _CAPTURED_RAW_RESP.reset(tok)

    async def embed(
        self,
        texts: list[str],
        *,
        provider_id: str = "",
        timeout: float | None = None,
        plugin_id: str = "",
        umo: str = "",
        model: str = "",
    ) -> list[list[float]]:
        t0 = time.perf_counter()
        tok = _CAPTURED_RAW_RESP.set(None)
        full_in = "\n".join(texts)
        try:
            res = await self._run("embed", timeout, texts, provider_id=provider_id)
            if self._usage_listener is not None:
                self.record_usage(
                    plugin_id=plugin_id or "astrbot_plugin_sovereign",
                    call_type="embed",
                    provider_id=provider_id,
                    model=model,
                    umo=umo,
                    raw_resp=_CAPTURED_RAW_RESP.get(),
                    prompt_text=full_in,
                    output_text="",
                    latency_ms=(time.perf_counter() - t0) * 1000.0,
                    ok=True,
                )
            return res
        except Exception as exc:
            if self._usage_listener is not None:
                self.record_usage(
                    plugin_id=plugin_id or "astrbot_plugin_sovereign",
                    call_type="embed",
                    provider_id=provider_id,
                    model=model,
                    umo=umo,
                    prompt_text=full_in,
                    output_text="",
                    latency_ms=(time.perf_counter() - t0) * 1000.0,
                    ok=False,
                    error=_format_exc(exc, timeout=self._timeout if timeout is None else timeout),
                )
            raise
        finally:
            _CAPTURED_RAW_RESP.reset(tok)

    def submit_background(
        self,
        coro_factory: Callable[[], Awaitable[Any]],
        *,
        name: str = "bg",
        timeout: float | None = None,
        plugin_id: str = "",
    ) -> bool:
        loop = asyncio.get_running_loop()
        if self._bg_q is None or self._bg_loop is not loop or not any(not t.done() for t in self._bg_tasks):
            self._bg_q = asyncio.Queue(maxsize=self._bg_max)
            self._bg_owner_counts.clear()
            self._bg_tasks = [
                loop.create_task(self._drain(), name=f"dynamics-sdk-bg-{i}")
                for i in range(self._bg_workers)
            ]
            self._bg_loop = loop
        owner = plugin_id or (name.split(":", 1)[0] if ":" in name else "")
        if owner and self._bg_owner_counts.get(owner, 0) >= self._bg_per_plugin_limit:
            self._stats["bg_dropped"] += 1
            logger.warning("LLMGateway per-plugin limit reached for '%s'; dropped '%s'.", owner, name)
            return False
        try:
            self._bg_q.put_nowait((owner, name, coro_factory, timeout))
            if owner:
                self._bg_owner_counts[owner] = self._bg_owner_counts.get(owner, 0) + 1
            self._stats["bg_queued"] += 1
            return True
        except asyncio.QueueFull:
            self._stats["bg_dropped"] += 1
            logger.warning("LLMGateway background queue full; dropped '%s'.", name)
            return False

    async def _drain(self) -> None:
        assert self._bg_q is not None
        while True:
            owner, name, factory, task_timeout = await self._bg_q.get()
            try:
                limit = self._timeout if task_timeout is None else task_timeout
                await asyncio.wait_for(factory(), timeout=limit)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._stats["errors"] += 1
                logger.warning("Background task '%s' failed: %s", name, _format_exc(exc, timeout=limit))
            finally:
                if owner:
                    remaining = self._bg_owner_counts.get(owner, 0) - 1
                    if remaining <= 0:
                        self._bg_owner_counts.pop(owner, None)
                    else:
                        self._bg_owner_counts[owner] = remaining
                self._bg_q.task_done()

    def stats(self) -> dict[str, int]:
        return {
            **self._stats,
            "bg_pending": self._bg_q.qsize() if self._bg_q else 0,
            "bg_workers": self._bg_workers,
            "concurrency_limit": self._limit,
        }

    async def shutdown(self) -> None:
        for task in self._bg_tasks:
            if not task.done():
                task.cancel()
        for task in self._bg_tasks:
            try:
                await task
            except asyncio.CancelledError:
                pass
        self._bg_tasks = []
        self._bg_q = self._bg_loop = None
        self._bg_owner_counts.clear()


class _ScopedLLMGateway:
    """Thin per-extension proxy automatically tagging ``plugin_id`` on all gateway calls."""

    def __init__(self, gateway: LLMGateway, plugin_id: str) -> None:
        self._gw = gateway
        self._plugin_id = plugin_id

    async def chat(self, prompt: str, *, system: str = "", provider_id: str = "", timeout: float | None = None, plugin_id: str = "", umo: str = "", model: str = "", **kwargs: Any) -> str:
        return await self._gw.chat(prompt, system=system, provider_id=provider_id, timeout=timeout, plugin_id=plugin_id or self._plugin_id, umo=umo, model=model, **kwargs)

    async def rerank(self, query: str, documents: list[str], *, top_n: int | None = None, provider_id: str = "", timeout: float | None = None, plugin_id: str = "", umo: str = "", model: str = "") -> list[dict[str, Any]]:
        return await self._gw.rerank(query, documents, top_n=top_n, provider_id=provider_id, timeout=timeout, plugin_id=plugin_id or self._plugin_id, umo=umo, model=model)

    async def embed(self, texts: list[str], *, provider_id: str = "", timeout: float | None = None, plugin_id: str = "", umo: str = "", model: str = "") -> list[list[float]]:
        return await self._gw.embed(texts, provider_id=provider_id, timeout=timeout, plugin_id=plugin_id or self._plugin_id, umo=umo, model=model)

    def submit_background(self, coro_factory: Callable[[], Awaitable[Any]], *, name: str = "bg", timeout: float | None = None, plugin_id: str = "") -> bool:
        return self._gw.submit_background(coro_factory, name=name, timeout=timeout, plugin_id=plugin_id or self._plugin_id)

    def record_usage(self, **kwargs: Any) -> TokenUsageRecord:
        kwargs.setdefault("plugin_id", self._plugin_id)
        return self._gw.record_usage(**kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._gw, name)
