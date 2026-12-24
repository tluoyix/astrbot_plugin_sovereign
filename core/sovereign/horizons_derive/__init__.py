"""吸收的角色见闻引擎（活 v0.3.0 core＋adapters）。

core 外部耦合仅 series_panels 桥（经 shim 转发统御顶层）；learning 耦合经 world_bridge
发现式（重定向内部 learning）；world 经 world_bridge 优雅降级（活部署无 world）。
adapters 用 bilibili_api/aiohttp（已装）＋.ssrf 内部。
"""
