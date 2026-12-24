"""见闻 B站配置面板 API（``/astrbot_plugin_sovereign/horizons_bilibili/*``）。

吸收后 horizons 配置由统御 ``_horizons_config`` 代码驱动，B站共享 cookie 一度没接出来。
这里把 ``bilibili_shared_cookie`` / ``bilibili_poll_jitter_max`` 重新暴露给面板：

* ``GET  config``  读回共享 cookie 的**掩码**状态（不回明文）+ 抖动上限。
* ``POST config``  写插件配置（``sovereign_horizons_bilibili_*``）并热应用到见闻引擎，
  下一轮拉取即生效，无需重启。

cookie 是凭证：GET 只回掩码与是否已设；POST 接收明文但落配置后不再回显。
鉴权与限流照现有面板 API：Dashboard 管理员 JWT，写操作带 CSRF。
"""

from __future__ import annotations

import math

from astrbot.api import logger
from .config_commit import ConfigConflict, revision, save_section

from . import web_api as web

CONFIG_PREFIX = "sovereign_"
COOKIE_KEY = "horizons_bilibili_shared_cookie"
JITTER_KEY = "horizons_bilibili_poll_jitter_max"
MAX_COOKIE_CHARS = 4096
ALLOWED_FIELDS = {"shared_cookie", "jitter", "clear_cookie", "revision"}


def _mask(cookie: str) -> str:
    text = str(cookie or "").strip()
    if not text:
        return ""
    if len(text) <= 8:
        return "*" * len(text)
    return f"已设置（{len(text)} 字符）"


class HorizonsBilibiliWebAPI(web.ConsoleWebAPI):
    """B站共享 cookie / 拉取抖动的读写。"""

    def register(self):
        from ..series_workspace import register_panel_api

        context = getattr(self.plugin, "context", None)
        if not context or not hasattr(context, "register_web_api"):
            return
        routes = [
            ("config", self.get_config, ["GET"]),
            ("config", self.save_config, ["POST"]),
        ]
        for name, handler, methods in routes:
            route = f"/{web.PLUGIN_NAME}/horizons_bilibili/{name}"
            key = self._endpoint_key(route, methods)
            if key in self._registered_endpoints:
                continue
            register_panel_api(
                self.plugin, context.register_web_api, route, handler, methods, "见闻 B站配置"
            )
            self._registered_endpoints.add(key)
        self.registered = all(
            self._endpoint_key(f"/{web.PLUGIN_NAME}/horizons_bilibili/{name}", methods)
            in self._registered_endpoints
            for name, _handler, methods in routes
        )

    def _current(self) -> tuple[str, float]:
        """共享 cookie + 抖动：插件配置优先，其次运行时 cfg。"""
        config = getattr(self.plugin, "config", None)
        sovereign = getattr(self.plugin, "sovereign", None)
        runtime_cfg = getattr(sovereign, "cfg", None)
        cookie = ""
        jitter = 1.5
        if isinstance(config, dict):
            raw = config.get(f"{CONFIG_PREFIX}{COOKIE_KEY}")
            if isinstance(raw, str):
                cookie = raw
            raw_j = config.get(f"{CONFIG_PREFIX}{JITTER_KEY}")
            if isinstance(raw_j, (int, float)):
                jitter = float(raw_j)
        if (not isinstance(config, dict) or CONFIG_PREFIX + COOKIE_KEY not in config) and isinstance(runtime_cfg, dict):
            raw = runtime_cfg.get(COOKIE_KEY)
            if isinstance(raw, str):
                cookie = raw
        if (not isinstance(config, dict) or CONFIG_PREFIX + JITTER_KEY not in config) and isinstance(runtime_cfg, dict):
            raw_j = runtime_cfg.get(JITTER_KEY)
            if isinstance(raw_j, (int, float)):
                jitter = float(raw_j)
        return cookie.strip(), jitter

    def _engine(self):
        sovereign = getattr(self.plugin, "sovereign", None)
        horizons = getattr(sovereign, "internal_horizons", None)
        return getattr(horizons, "engine", None)

    async def get_config(self):
        if (denied := await self._require_admin(check_csrf=False)) is not None:
            return denied
        if (limited := self._rate_limit("horizons_bilibili/config", 60)) is not None:
            return limited
        if getattr(self.plugin, "_shutting_down", False):
            return web._json_err("plugin is shutting down", 503)
        cookie, jitter = self._current()
        engine = self._engine()
        engine_cookie = ""
        if engine is not None:
            engine_cookie = str(getattr(engine, "config", {}).get("bilibili_shared_cookie", "") or "")
        return web._json_ok(
            {
                "shared_cookie_set": bool(cookie),
                "shared_cookie_masked": _mask(cookie),
                "jitter": jitter,
                "engine_cookie_set": bool(engine_cookie.strip()),
                "max_cookie_chars": MAX_COOKIE_CHARS,
                "revision": revision(self.plugin, "bilibili"),
            }
        )

    async def save_config(self):
        if (denied := await self._require_admin(check_csrf=True)) is not None:
            return denied
        if (limited := self._rate_limit("horizons_bilibili/config", 20)) is not None:
            return limited
        if getattr(self.plugin, "_shutting_down", False):
            return web._json_err("plugin is shutting down", 503)
        body = await web._json_body()
        invalid = self._validate_fields(body, ALLOWED_FIELDS)
        if invalid is not None:
            return invalid
        clear = body.get("clear_cookie", False)
        cookie = body.get("shared_cookie", "")
        if not isinstance(clear, bool) or not isinstance(cookie, str):
            return web._json_err("凭据必须为文本，清除标记必须为布尔值", 400)
        if len(cookie) > MAX_COOKIE_CHARS:
            return web._json_err(f"shared_cookie must be <= {MAX_COOKIE_CHARS}", 400)
        cookie = cookie.strip()
        if cookie and clear:
            return web._json_err("不能同时替换和清除凭据", 400)
        updates = {}
        if cookie or clear:
            updates[CONFIG_PREFIX + COOKIE_KEY] = cookie
        if "jitter" in body:
            jitter = body["jitter"]
            if (type(jitter) not in (int, float) or not 0 <= jitter <= 5
                    or not math.isfinite(jitter)):
                return web._json_err("抖动上限须在 0 到 5 秒之间", 400)
            updates[CONFIG_PREFIX + JITTER_KEY] = float(jitter)
        try:
            token, persisted = await save_section(self.plugin, "bilibili", updates, body.get("revision"))
        except ConfigConflict as exc:
            return web._json_err(str(exc), 409)
        except ValueError:
            return web._json_err("没有可保存的字段，或配置未通过检查", 400)
        except Exception as exc:
            logger.warning("[HorizonsBilibili] 保存失败 type=%s", type(exc).__name__)
            return web._json_err("bilibili config could not be saved", 503)
        cookie, jitter = self._current()
        return web._json_ok({
            "saved": persisted, "persisted": persisted, "revision": token, "shared_cookie_set": bool(cookie),
            "shared_cookie_masked": _mask(cookie), "jitter": jitter,
        })
