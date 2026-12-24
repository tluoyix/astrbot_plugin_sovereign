"""吸收的群聊学习推导引擎（活 v2.1.0 core＋vendor）。

core 宿主无关，外部耦合仅 series_panels/series_workspace 桥与 vendor.group_relations。
桥经本包 shim 转发到统御顶层 series_panels（共享预算/配置/
telemetry/event_bus 俱全，SOVEREIGN_ID 已指向 sovereign）。core import 不改。
"""