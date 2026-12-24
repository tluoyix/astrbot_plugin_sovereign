"""Pytest configuration and environment fixtures for astrbot_plugin_sovereign."""

from __future__ import annotations

import sys
import types
import logging
import importlib.util
import asyncio
import ctypes
import functools
import inspect
import os
import threading
import pytest
from pathlib import Path


class _TestTimeout(BaseException):
    """超时闸专用。故意不继承 Exception：被测代码里到处是 ``except Exception``，
    继承 Exception 的超时会在半路被吞掉，闸就白装了。"""


def _interrupt_main(exc_type):
    """把异常直接塞进主线程。

    有些挂死不是「await 永不返回」，而是忙循环根本不让出事件循环——这种时候
    loop 上的定时器（包括 asyncio 版超时闸）永远轮不到执行。看门狗线程不受
    事件循环调度影响，用异步异常在字节码边界打断主线程，才能把整轮救回来。
    """
    tid = threading.main_thread().ident
    if tid is None:
        return
    ctypes.pythonapi.PyThreadState_SetAsyncExc(ctypes.c_ulong(tid), ctypes.py_object(exc_type))


@pytest.fixture(autouse=True)
def isolated_host_request_hooks(monkeypatch):
    """Unit doubles have no running host registry; real dispatch is tested in integration/."""
    try:
        from astrbot.core.pipeline import context_utils
    except ImportError:
        return

    async def no_registered_hooks(*_args, **_kwargs):
        return False

    monkeypatch.setattr(context_utils, "call_event_hook", no_registered_hooks)


@pytest.fixture(autouse=True)
def isolated_sovereign_ledger(tmp_path, monkeypatch):
    """测试不许写生产账本/状态。

    WebUI「今天本来会说」面板直接读 core/sovereign/adj.log，混进 mock 行会把
    测试假 provider 的固定回复当成助手的彩排展示给用户（2026-12-01 实际发生过）。
    统御自己的测试早就逐个 monkeypatch 了，漏的是其余测试，这里全局兜底。
    """
    from astrbot_plugin_sovereign.core.sovereign import runtime as rt

    # Instantiated hosts use AstrBot's persistent data directory. A saved
    # cooldown must never carry over to an unrelated test or a real install.
    from astrbot_plugin_sovereign import main as plugin_main

    def isolated_root(_legacy):
        root = tmp_path / "host-data"
        root.mkdir(exist_ok=True)
        return root

    monkeypatch.setattr(plugin_main, "resolve_data_root", isolated_root)
    monkeypatch.setattr(rt, "STATE_PATH", tmp_path / "sovereign_state.json")
    monkeypatch.setattr(rt, "ADJ_LOG", tmp_path / "adj.log")


@pytest.fixture
def offline_web_responses(monkeypatch):
    """Route-unit tests exercise payloads; real HTTP serialization lives in integration/."""
    from astrbot_plugin_sovereign.core import web_api

    def response(data=None, *, status_code=200, headers=None):
        return {**(data or {}), "status_code": status_code, "headers": headers or {}}

    def error(message, *, status_code=400, data=None, headers=None):
        return response({"ok": False, "status": "error", "error": message, "message": message, "data": data},
                        status_code=status_code, headers=headers)

    monkeypatch.setattr(web_api, "json_response", response)
    monkeypatch.setattr(web_api, "error_response", error)

# Import the plugin as `astrbot_plugin_sovereign` via its parent directory.
# Putting PLUGIN_DIR first would shadow v1.3.3 with the nested leftover copy.
TEST_DIR = Path(__file__).resolve().parent
PLUGIN_DIR = TEST_DIR.parent
WORKSPACE_ROOT = PLUGIN_DIR.parent

_sys_paths = [path for path in sys.path if path not in {str(PLUGIN_DIR), str(WORKSPACE_ROOT)}]
sys.path[:] = [str(WORKSPACE_ROOT), str(PLUGIN_DIR), *_sys_paths]


def _install_astrbot_test_double() -> None:
    """Install explicit SDK doubles for unit tests when AstrBot is unavailable."""
    spec = importlib.util.find_spec("astrbot")
    api_spec = importlib.util.find_spec("astrbot.api") if spec is not None else None
    # A bare namespace path named astrbot (without astrbot.api) is not a real SDK.
    if spec is not None and api_spec is not None:
        from dataclasses import dataclass
        try:
            from astrbot.core.provider import entities as _ent
            if not hasattr(_ent, "DecisionBooleanAnswer"):
                @dataclass
                class DecisionBooleanQuestion:
                    instructions: str = ""

                @dataclass
                class DecisionChoiceQuestion:
                    criteria: dict
                    instructions: str = ""

                @dataclass
                class DecisionScoreQuestion:
                    criteria: list
                    instructions: str = ""

                @dataclass
                class DecisionBooleanAnswer:
                    probability: float

                @dataclass
                class DecisionChoiceAnswer:
                    choice: str
                    probability: float
                    probabilities: dict
                    confidence: float

                @dataclass
                class DecisionScoreAnswer:
                    score: float
                    legend: dict
                    probabilities: dict
                    confidence: float

                for _cls in (
                    DecisionBooleanQuestion,
                    DecisionChoiceQuestion,
                    DecisionScoreQuestion,
                    DecisionBooleanAnswer,
                    DecisionChoiceAnswer,
                    DecisionScoreAnswer,
                ):
                    setattr(_ent, _cls.__name__, _cls)
            if hasattr(_ent, "ProviderType") and not hasattr(_ent.ProviderType, "DECISION"):
                setattr(_ent.ProviderType, "DECISION", "decision")
        except Exception:
            pass
        try:
            from astrbot.core.provider import provider as _prov
            if not hasattr(_prov, "DecisionProvider"):
                _base = getattr(_prov, "Provider", object)

                class DecisionProvider(_base):
                    def __init__(self, provider_config=None, provider_settings=None):
                        self.provider_config = provider_config or {}
                        self.provider_settings = provider_settings or {}

                _prov.DecisionProvider = DecisionProvider
        except Exception:
            pass
        return

    from dataclasses import dataclass, field

    astrbot = types.ModuleType("astrbot")
    astrbot.__path__ = []
    astrbot.logger = logging.getLogger("astrbot-test")
    api = types.ModuleType("astrbot.api")
    api.__path__ = []
    event = types.ModuleType("astrbot.api.event")
    star = types.ModuleType("astrbot.api.star")
    web = types.ModuleType("astrbot.api.web")
    components = types.ModuleType("astrbot.api.message_components")
    core_mod = types.ModuleType("astrbot.core")
    core_mod.__path__ = []
    provider_pkg = types.ModuleType("astrbot.core.provider")
    provider_pkg.__path__ = []
    provider_entities = types.ModuleType("astrbot.core.provider.entities")
    provider_mod = types.ModuleType("astrbot.core.provider.provider")
    provider_register = types.ModuleType("astrbot.core.provider.register")
    config_pkg = types.ModuleType("astrbot.core.config")
    config_pkg.__path__ = []
    config_default = types.ModuleType("astrbot.core.config.default")
    utils_pkg = types.ModuleType("astrbot.core.utils")
    utils_pkg.__path__ = []
    llm_metadata_mod = types.ModuleType("astrbot.core.utils.llm_metadata")
    dashboard_pkg = types.ModuleType("astrbot.dashboard")
    dashboard_pkg.__path__ = []
    dashboard_services_pkg = types.ModuleType("astrbot.dashboard.services")
    dashboard_services_pkg.__path__ = []
    dashboard_config_service = types.ModuleType("astrbot.dashboard.services.config_service")

    @dataclass
    class DecisionBooleanQuestion:
        instructions: str = ""

    @dataclass
    class DecisionChoiceQuestion:
        criteria: dict
        instructions: str = ""

    @dataclass
    class DecisionScoreQuestion:
        criteria: list
        instructions: str = ""

    @dataclass
    class DecisionBooleanAnswer:
        probability: float

    @dataclass
    class DecisionChoiceAnswer:
        choice: str
        probability: float
        probabilities: dict
        confidence: float

    @dataclass
    class DecisionScoreAnswer:
        score: float
        legend: dict
        probabilities: dict
        confidence: float

    @dataclass
    class TokenUsage:
        input_other: int = 0
        input_cached: int = 0
        output: int = 0

    @dataclass
    class LLMResponse:
        role: str = "assistant"
        completion_text: str = ""
        usage: TokenUsage | None = None

    class DecisionError(RuntimeError):
        pass

    class ProviderType:
        CHAT_COMPLETION = "chat_completion"
        EMBEDDING = "embedding"
        RERANK = "rerank"
        DECISION = "decision"

    class Provider:
        def __init__(self, provider_config=None, provider_settings=None):
            self.provider_config = provider_config or {}
            self.provider_settings = provider_settings or {}
            self.model_name = ""

        def set_model(self, model_name):
            self.model_name = model_name

        def get_model(self):
            return self.model_name

    class DecisionProvider(Provider):
        pass

    class ProviderConfigService:
        async def list_provider_source_models(self, source_id):
            return {"models": [], "provider_source_id": source_id, "model_metadata": {}}

    for _cls in (
        DecisionBooleanQuestion,
        DecisionChoiceQuestion,
        DecisionScoreQuestion,
        DecisionBooleanAnswer,
        DecisionChoiceAnswer,
        DecisionScoreAnswer,
        TokenUsage,
        LLMResponse,
        DecisionError,
        ProviderType,
    ):
        setattr(provider_entities, _cls.__name__, _cls)
    provider_mod.Provider = Provider
    provider_mod.DecisionProvider = DecisionProvider
    provider_register.provider_cls_map = {}
    provider_register.provider_registry = []
    provider_register.llm_tools = []
    provider_register.register_provider_adapter = lambda *a, **kw: (lambda cls: cls)
    config_default.CONFIG_METADATA_2 = {"provider_group": {"metadata": {"provider": {"config_template": {}}}}}
    llm_metadata_mod.LLM_METADATAS = {}
    dashboard_config_service.ProviderConfigService = ProviderConfigService

    class BaseMessageComponent:
        type = "Component"

        def __init__(self, **kwargs):
            for key, value in kwargs.items():
                setattr(self, key, value)

        def toDict(self):
            return {"type": self.type.lower(), "data": {k: v for k, v in self.__dict__.items() if k != "type"}}

    class Plain(BaseMessageComponent):
        type = "Plain"

        def __init__(self, text="", **_):
            super().__init__(text=str(text))

    class Image(BaseMessageComponent):
        type = "Image"

        def __init__(self, file=None, **kwargs):
            super().__init__(file=file, **kwargs)

        @classmethod
        def fromFileSystem(cls, path, **kwargs):
            return cls(file=str(path), path=str(path), **kwargs)

        @classmethod
        def fromURL(cls, url, **kwargs):
            return cls(file=url, url=url, **kwargs)

        @staticmethod
        def fromBase64(data, **kwargs):
            return Image(file=f"base64://{data}", **kwargs)

    class At(BaseMessageComponent):
        type = "At"

        def __init__(self, name="", qq="", **_):
            super().__init__(name=name, qq=qq)

    class Poke(BaseMessageComponent):
        type = "Poke"

        def __init__(self, id=None, **_):
            super().__init__(id=id)

    class Record(BaseMessageComponent):
        type = "Record"

        def __init__(self, file=None, **kwargs):
            super().__init__(file=file, **kwargs)

    class MessageChain:
        def __init__(self, chain=None, use_t2i_=None, use_markdown_=None, type=None):
            self.chain = list(chain or [])
            self.use_t2i_ = use_t2i_
            self.use_markdown_ = use_markdown_
            self.type = type

        def message(self, text):
            self.chain.append(Plain(text))
            return self

        def at(self, name, qq):
            self.chain.append(At(name=name, qq=qq))
            return self

        def get_plain_text(self, *_args):
            # References and media components do not contribute plain text.
            parts = []
            for item in self.chain:
                if isinstance(item, str):
                    parts.append(item)
                else:
                    text = getattr(item, "text", None)
                    if text is not None:
                        parts.append(str(text))
            return "".join(parts)

    class Reply:
        def __init__(self, id):
            self.id = id

    class EventMessageType:
        ALL = "ALL"
        GROUP_MESSAGE = "GROUP_MESSAGE"
        PRIVATE_MESSAGE = "PRIVATE_MESSAGE"

    class PermissionType:
        ADMIN = "ADMIN"
        MEMBER = "MEMBER"

    def decorator(*_args, **_kwargs):
        return lambda target: target

    filter_double = types.SimpleNamespace(
        EventMessageType=EventMessageType,
        PermissionType=PermissionType,
        event_message_type=decorator,
        command=decorator,
        llm_tool=decorator,
        permission_type=decorator,
        on_llm_request=decorator,
        on_llm_response=decorator,
        on_decorating_result=decorator,
        after_message_sent=decorator,
        on_astrbot_loaded=decorator,
        on_plugin_loaded=decorator,
    )

    class Star:
        def __init__(self, context=None):
            self.context = context
            self._kv = {}

        async def put_kv_data(self, key, value):
            self._kv[key] = value

        async def get_kv_data(self, key, default=None):
            return self._kv.get(key, default)

        async def delete_kv_data(self, key):
            self._kv.pop(key, None)

    class Context:
        pass

    class Request:
        args = {}
        query = {}
        username = "pytest"

        async def json(self, default=None):
            return default or {}

    def register(*_args, **_kwargs):
        return lambda target: target

    def json_response(data=None, *, status_code=200, headers=None):
        payload = dict(data) if isinstance(data, dict) else {"data": data}
        if status_code != 200:
            payload["status_code"] = status_code
        return payload

    def error_response(message, *, status_code=400, data=None, headers=None):
        return json_response(
            {"status": "error", "message": message, "data": data, "ok": False, "error": message},
            status_code=status_code,
            headers=headers,
        )

    @dataclass
    class ProviderRequest:
        prompt: str | None = None
        session_id: str | None = ""
        image_urls: list = field(default_factory=list)
        audio_urls: list = field(default_factory=list)
        extra_user_content_parts: list = field(default_factory=list)
        func_tool: object = None
        contexts: list = field(default_factory=list)
        system_prompt: str = ""
        conversation: object = None
        tool_calls_result: object = None
        model: str | None = None

    provider_api = types.ModuleType("astrbot.api.provider")
    provider_api.ProviderRequest = ProviderRequest
    provider_entities.ProviderRequest = ProviderRequest

    api.logger = logging.getLogger("astrbot-test")
    event.AstrMessageEvent = object
    event.EventMessageType = EventMessageType
    event.MessageChain = MessageChain
    event.filter = filter_double
    star.Context = Context
    star.Star = Star
    star.register = register
    web.json_response = json_response
    web.error_response = error_response
    web.request = Request()
    components.Reply = Reply
    components.BaseMessageComponent = BaseMessageComponent
    components.Plain = Plain
    components.Image = Image
    components.At = At
    components.Poke = Poke
    components.Record = Record

    sys.modules.update({
        "astrbot": astrbot,
        "astrbot.api": api,
        "astrbot.api.provider": provider_api,
        "astrbot.api.event": event,
        "astrbot.api.star": star,
        "astrbot.api.web": web,
        "astrbot.api.message_components": components,
        "astrbot.core": core_mod,
        "astrbot.core.provider": provider_pkg,
        "astrbot.core.provider.entities": provider_entities,
        "astrbot.core.provider.provider": provider_mod,
        "astrbot.core.provider.register": provider_register,
        "astrbot.core.config": config_pkg,
        "astrbot.core.config.default": config_default,
        "astrbot.core.utils": utils_pkg,
        "astrbot.core.utils.llm_metadata": llm_metadata_mod,
        "astrbot.dashboard": dashboard_pkg,
        "astrbot.dashboard.services": dashboard_services_pkg,
        "astrbot.dashboard.services.config_service": dashboard_config_service,
    })


_install_astrbot_test_double()


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(config, items):
    """为异步测试设置超时和清理时限。

    套件里有 200 多处无保护的 ``Event().wait()``／``gather``。被测路径一旦漂移，
    这些 await 永不返回，整轮 pytest 被拖死，连失败清单都拿不到。超时闸把挂死
    降级成一条普通失败，让回归网始终能跑完。

    不能用 ``wait_for`` 直接包：它超时后取消协程，而不少测试的 ``finally``
    里还 ``await job`` / ``await p.terminate()``。清理自己挂住，取消就传不下去，
    整轮照样死在原地（test_reaudit_regressions 的参数族就是这样）。
    所以改成显式任务：超时先 cancel，再给清理 GRACE 秒，到点就放弃这个任务。
    放弃会留下「Task was destroyed but it is pending」的噪声，换来的是整轮能跑完。
    """
    limit = float(os.environ.get("SOVEREIGN_TEST_TIMEOUT", "90"))
    grace = float(os.environ.get("SOVEREIGN_TEST_GRACE", "5"))
    for item in items:
        fn = getattr(item, "obj", None)
        if fn is None or not inspect.iscoroutinefunction(fn):
            continue

        @functools.wraps(fn)
        async def guarded(*args, _fn=fn, _limit=limit, _grace=grace, **kwargs):
            task = asyncio.ensure_future(_fn(*args, **kwargs))
            finished = threading.Event()

            def watchdog():
                if not finished.wait(_limit + _grace):
                    _interrupt_main(_TestTimeout)

            threading.Thread(target=watchdog, daemon=True).start()
            try:
                await asyncio.wait({task}, timeout=_limit)
                if not task.done():
                    task.cancel()
                    await asyncio.wait({task}, timeout=_grace)
                    if not task.done():
                        raise _TestTimeout(
                            f"测试超过 {_limit}s 且清理在 {_grace}s 内没结束，已放弃"
                        )
                return task.result()
            finally:
                finished.set()

        item.obj = guarded
