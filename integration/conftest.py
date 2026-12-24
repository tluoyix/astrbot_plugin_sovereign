"""integration/ 跑真宿主 SDK，但同样不许写生产账本/状态。

tests/conftest.py 的全局兜底覆盖不到这个目录（conftest 只作用于自己子树），
而这里恰恰是 mock 会话写进 core/sovereign/adj.log 的主要来源之一。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

WORKSPACE_ROOT = Path(__file__).resolve().parent.parent.parent
if str(WORKSPACE_ROOT) not in sys.path:
    sys.path.insert(0, str(WORKSPACE_ROOT))


@pytest.fixture(autouse=True)
def isolated_sovereign_ledger(tmp_path, monkeypatch):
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