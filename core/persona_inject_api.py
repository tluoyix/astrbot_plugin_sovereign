"""人设注入面板 API（``/astrbot_plugin_sovereign/persona/*``）。

面板管四份注入内容：逻辑区 / 语言区 / planner 小模型 / jev 决策。
运行时**直接注入不解析**，这里只做三件事：

* ``GET  overview``  读回四份内容 + 当前人设的分节建议（每节标一个建议区）。
* ``POST save``      把四份内容写进插件配置（``sovereign_persona_inject_*``）。
* ``POST import``    读当前人设，按 ``persona_split`` 摊成四份**返回**。
  导入不写配置——前端填进文本域，用户审阅后自己点保存。

鉴权与限流照现有面板 API：Dashboard 管理员 JWT，写操作带 CSRF。
"""

from __future__ import annotations

import inspect
import json

from astrbot.api import logger

from . import web_api as web
from .sovereign import persona_split
from .config_commit import ConfigConflict, revision, save_section

# 区 → 面板字段名。落配置时统一加 sovereign_ 前缀（统御配置约定）。
FIELD_KEYS = dict(persona_split.FIELD_KEYS)
CONFIG_PREFIX = "sovereign_"
MAX_FIELD_CHARS = persona_split.MAX_FIELD_CHARS
ALLOWED_FIELDS = set(FIELD_KEYS.values()) | {"revision"}

# 面板通用的请求体上限是 64KB，四份人设各 20000 字装不下，这里自己读。
_MAX_BODY_BYTES = 512 * 1024


async def _json_body() -> dict:
    """读请求体，只认 JSON 对象。超限/畸形一律回 ``__invalid_body__``，由调用方报 400。"""
    request = web.request
    try:
        declared = getattr(request, "content_length", None)
        if declared is None:
            try:
                declared = request.headers.get("content-length")
            except Exception:
                declared = None
        if declared is not None and int(declared) > _MAX_BODY_BYTES:
            return {"__invalid_body__": "body too large"}
        loader = getattr(request, "body", None)
        if not callable(loader):
            loader = getattr(request, "get_data", None)
        if not callable(loader):
            return await web._json_body()
        raw = loader()
        if inspect.isawaitable(raw):
            raw = await raw
        if isinstance(raw, str):
            raw = raw.encode("utf-8")
        if not isinstance(raw, (bytes, bytearray)):
            return {"__invalid_body__": "invalid JSON body"}
        if len(raw) > _MAX_BODY_BYTES:
            return {"__invalid_body__": "body too large"}
        payload = json.loads(raw)
    except Exception:
        return {"__invalid_body__": "invalid JSON body"}
    if isinstance(payload, dict):
        return payload
    return {"__invalid_body__": "JSON body must be an object"}


class PersonaInjectWebAPI(web.ConsoleWebAPI):
    """人设注入面板的三个端点。"""

    def register(self):
        from ..series_workspace import register_panel_api

        context = getattr(self.plugin, "context", None)
        if not context or not hasattr(context, "register_web_api"):
            return
        routes = [
            ("overview", self.overview, ["GET"]),
            ("save", self.save, ["POST"]),
            ("import", self.import_persona, ["POST"]),
        ]
        for name, handler, methods in routes:
            route = f"/{web.PLUGIN_NAME}/persona/{name}"
            key = self._endpoint_key(route, methods)
            if key in self._registered_endpoints:
                continue
            register_panel_api(
                self.plugin, context.register_web_api, route, handler, methods, "人设注入"
            )
            self._registered_endpoints.add(key)
        self.registered = all(
            self._endpoint_key(f"/{web.PLUGIN_NAME}/persona/{name}", methods)
            in self._registered_endpoints
            for name, _handler, methods in routes
        )

    # ------------------------------------------------------------ 取值
    def _values(self) -> dict:
        """四份内容的当前值：插件配置优先，其次运行时已热应用的 cfg。"""
        config = getattr(self.plugin, "config", None)
        sovereign = getattr(self.plugin, "sovereign", None)
        runtime_cfg = getattr(sovereign, "cfg", None)
        values = {}
        for field in FIELD_KEYS.values():
            text = ""
            if isinstance(config, dict):
                raw = config.get(f"{CONFIG_PREFIX}{field}")
                if isinstance(raw, str):
                    text = raw
            if (not isinstance(config, dict) or f"{CONFIG_PREFIX}{field}" not in config) and isinstance(runtime_cfg, dict):
                raw = runtime_cfg.get(field)
                if isinstance(raw, str):
                    text = raw
            values[field] = text
        return values

    async def _current_persona(self) -> tuple[str, str]:
        """当前人设长文 + persona_id。照 runtime._persona_text 的读法。"""
        sovereign = getattr(self.plugin, "sovereign", None)
        reader = getattr(sovereign, "_persona_text", None)
        if callable(reader):
            try:
                text = reader()
                if inspect.isawaitable(text):
                    text = await text
                cfg = getattr(sovereign, "cfg", None) or {}
                return str(text or ""), str(cfg.get("persona_id") or "")
            except Exception as exc:
                logger.warning("[PersonaInject] 读统御人设失败：%s", exc)

        text, persona_id = "", ""
        try:
            override = str((getattr(self.plugin, "config", None) or {}).get("sovereign_persona_text") or "").strip()
            if override:
                text = override
            context = getattr(self.plugin, "context", None)
            manager = getattr(context, "persona_manager", None)
            persona_id = str(
                (getattr(self.plugin, "config", None) or {}).get("sovereign_persona_id")
                or getattr(manager, "default_persona", "")
                or ""
            )
            if not text and manager is not None and persona_id:
                persona = await manager.get_persona(persona_id)
                text = str(getattr(persona, "system_prompt", "") or "")
        except Exception as exc:
            logger.warning("[PersonaInject] 读人格库失败：%s", exc)
        return text, persona_id

    @staticmethod
    def _persona_meta(text: str, persona_id: str) -> dict:
        return {
            "persona_id": persona_id,
            "chars": len(text or ""),
            "sections": persona_split.describe_sections(text),
        }

    # ------------------------------------------------------------ 端点
    async def overview(self):
        if (denied := await self._require_admin(check_csrf=False)) is not None:
            return denied
        if (limited := self._rate_limit("persona/overview", 60)) is not None:
            return limited
        if getattr(self.plugin, "_shutting_down", False):
            return web._json_err("plugin is shutting down", 503)
        try:
            text, persona_id = await self._current_persona()
            return web._json_ok(
                {
                    "fields": self._values(),
                    "revision": revision(self.plugin, "persona"),
                    "zones": list(persona_split.ZONES),
                    "max_chars": MAX_FIELD_CHARS,
                    "persona": self._persona_meta(text, persona_id),
                }
            )
        except Exception as exc:
            logger.warning("[PersonaInject] 总览读失败 type=%s", type(exc).__name__)
            return web._json_err("persona inject unavailable", 503)

    async def save(self):
        if (denied := await self._require_admin(check_csrf=True)) is not None:
            return denied
        if (limited := self._rate_limit("persona/save", 20)) is not None:
            return limited
        if getattr(self.plugin, "_shutting_down", False):
            return web._json_err("plugin is shutting down", 503)
        body = await _json_body()
        invalid = self._validate_fields(body, ALLOWED_FIELDS)
        if invalid is not None:
            return invalid
        values = {}
        for field in FIELD_KEYS.values():
            if field not in body:
                continue
            value = body[field]
            if not isinstance(value, str):
                return web._json_err(f"{field} must be a string", 400)
            if len(value) > MAX_FIELD_CHARS:
                return web._json_err(f"{field} must be <= {MAX_FIELD_CHARS}", 400)
            values[field] = value

        updates = {f"{CONFIG_PREFIX}{field}": value for field, value in values.items()}
        try:
            token, persisted = await save_section(self.plugin, "persona", updates, body.get("revision"))
        except ConfigConflict as exc:
            return web._json_err(str(exc), 409)
        except ValueError:
            return web._json_err("没有可保存的字段，或配置未通过检查", 400)
        except Exception as exc:
            logger.warning("[PersonaInject] 保存失败 type=%s", type(exc).__name__)
            return web._json_err("persona inject could not be saved", 503)
        return web._json_ok({
            "saved": persisted, "persisted": persisted, "revision": token,
            "chars": {field: len(value) for field, value in values.items()},
        })

    async def import_persona(self):
        if (denied := await self._require_admin(check_csrf=True)) is not None:
            return denied
        if (limited := self._rate_limit("persona/import", 20)) is not None:
            return limited
        if getattr(self.plugin, "_shutting_down", False):
            return web._json_err("plugin is shutting down", 503)
        try:
            text, persona_id = await self._current_persona()
        except Exception as exc:
            logger.warning("[PersonaInject] 导入读人设失败 type=%s", type(exc).__name__)
            return web._json_err("persona unavailable", 503)
        if not text.strip():
            return web._json_err("persona unavailable", 503)
        imported = persona_split.import_from_persona(text)
        # planner 不按节摘禁令——LLM 把整坨人设压缩成「她是谁」的简单画像。
        # 无兜底：压缩失败/无模型则 planner 留空，提示手动填写。
        planner_text = ""
        note = ""
        sovereign = getattr(self.plugin, "sovereign", None)
        maker = getattr(sovereign, "_make_planner_call", None)
        if callable(maker):
            try:
                planner_text = await persona_split.compress_planner_persona(maker("", purpose="persona_import"), text)
            except Exception as exc:
                logger.warning("[PersonaInject] planner 压缩失败 type=%s", type(exc).__name__)
                note = f"planner 压缩失败（{type(exc).__name__}），可手动填写简单人设。"
        else:
            note = "planner 压缩不可用（无统御运行时），可手动填写简单人设。"
        fields = {
            FIELD_KEYS["logic"]: persona_split.clip_field(imported.get("logic", "")),
            FIELD_KEYS["language"]: persona_split.clip_field(imported.get("language", "")),
            FIELD_KEYS["planner"]: persona_split.clip_field(planner_text, persona_split.PLANNER_SUMMARY_LIMIT),
            FIELD_KEYS["jev"]: persona_split.clip_field(imported.get("jev", "")),
        }
        # 只返回内容，不写配置：用户审阅后自己点保存。
        return web._json_ok({"fields": fields, "persona": self._persona_meta(text, persona_id), "note": note})
