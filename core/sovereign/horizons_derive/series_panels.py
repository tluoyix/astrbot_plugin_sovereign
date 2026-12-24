"""桥 shim：转发到统御顶层 series_panels（相对 import，不依赖顶层包名）。"""
from .... import series_panels as _host


def __getattr__(name):
    return getattr(_host, name)


def __dir__():
    return dir(_host)
