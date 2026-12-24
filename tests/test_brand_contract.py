"""Public surfaces use one product identity. Persisted identifiers are not labels."""
import ast
import json
import re
from pathlib import Path

import pytest

from scripts.check_release import iter_release_files

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("locale,name", [
    ("zh-CN", "统御核心"), ("en-US", "Sovereign Core"), ("ja-JP", "統御コア"), ("ru-RU", "Ядро управления"),
])
def test_localized_identity(locale, name):
    data = json.loads((ROOT / ".astrbot-plugin" / "i18n" / (locale + ".json")).read_text("utf8"))
    assert data["metadata"]["display_name"] == data["pages"]["app"]["title"] == name
    assert data["metadata"]["desc"] and data["metadata"]["short_desc"]


def test_installed_surface():
    # Unicode escapes keep retired text out of source indexes.
    retired = re.compile(r"\u7fa4[\u95f4\u9593]|\u7fa4\u804a\u52a8\u6001|chat\s*dynam[i]cs|本地 fork", re.I)
    for f in iter_release_files(ROOT):
        if f.name == "LICENSE" or f.suffix.lower() in {".png", ".jpg", ".woff", ".woff2"}:
            continue
        text = f.read_text("utf-8-sig")
        assert retired.search(text) is None, f.relative_to(ROOT)
        if f.suffix == ".json":
            assert retired.search(json.dumps(json.loads(text), ensure_ascii=False)) is None


def test_command_names_and_roles():
    tree = ast.parse((ROOT / "main.py").read_bytes())
    names = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.AsyncFunctionDef):
            for deco in node.decorator_list:
                if isinstance(deco, ast.Call) and getattr(deco.func, "attr", "") == "command":
                    names[ast.literal_eval(deco.args[0])] = ast.unparse(node)
    assert {"核心菜单", "核心帮助", "核心管理", "停止回复", "角色世界", "世界手账"} <= names.keys()
    assert "is_admin()" in names["核心菜单"]
    for n in ("核心管理", "角色世界"):
        assert "permission_type" in names[n]
