"""桥 shim：转发到统御顶层 series_workspace（相对 import，不依赖顶层包名）。"""
from .... import series_workspace as _host


def __getattr__(name):
    return getattr(_host, name)


def __dir__():
    return dir(_host)