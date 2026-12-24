"""桥 shim：转发到统御顶层 series_panels（统御自身即系列宿主）。

相对 import（....=插件根），不依赖顶层包名——活 AstrBot 以 data.plugins.* 加载。
"""
from .... import series_panels as _host


def __getattr__(name):
    return getattr(_host, name)


def __dir__():
    return dir(_host)