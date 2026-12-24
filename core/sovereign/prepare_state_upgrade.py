"""Prepare a local Sovereign state upgrade before replacing a 1.21.2 installation.

Uses only the Python standard library. Run while AstrBot is stopped. No network
access, no deletion and no replacement of an existing destination.
"""
import argparse
import json
import math
import os
import tempfile
from pathlib import Path

PLUGIN = "astrbot_plugin_sovereign"
STATE = "sovereign_state.json"


def safe_subdir(base, *parts):
    path = base
    for part in parts:
        path = path / part
        if path.is_symlink() or getattr(path, "is_junction", lambda: False)():
            raise ValueError("路径包含链接或联接，请核对实际数据目录。")
        if path.exists() and not path.is_dir():
            raise ValueError("预期的目录位置存在普通文件。")
    return path


def _unique_fields(items):
    fields = dict(items)
    if len(fields) != len(items):
        raise ValueError("状态文件中有重复字段，请保留原件并核对。")
    return fields


def decode_state(raw):
    """Validate before restore can silently replace an unreadable session with defaults."""
    try:
        obj = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique_fields)
        if not isinstance(obj, dict):
            raise ValueError
        for scope, item in obj.items():
            if not scope.strip() or not isinstance(item, dict):
                raise ValueError
            affect = item.get("affect", {})
            if not isinstance(affect, dict):
                raise ValueError
            count = item.get("spoken_count", 0)
            if isinstance(count, bool) or int(count) < 0 or (
                isinstance(count, float) and not count.is_integer()
            ):
                raise ValueError
            for record, keys in (
                (item, ("energy", "energy_ts", "affect_ts", "last_spoke_ts", "tick_ts")),
                (affect, ("warmth", "volatility", "focus")),
            ):
                for key in keys:
                    if key in record and (isinstance(record[key], bool) or not math.isfinite(float(record[key]))):
                        raise ValueError
    except (TypeError, ValueError, OverflowError, RecursionError):
        raise ValueError("状态文件内容不符合预期，请保留原件并核对。") from None
    return obj


def read_state(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError("请选择已有的普通状态文件。")
    raw = path.read_bytes()
    obj = decode_state(raw)
    return raw.removeprefix(b"\xef\xbb\xbf"), len(obj)


def prepare(root, apply=False):
    data = safe_subdir(Path(root).resolve(strict=True), "data")
    plugin = safe_subdir(data, "plugins", PLUGIN)
    target = safe_subdir(data, "plugin_data", PLUGIN, "sovereign") / STATE
    if target.is_symlink() or target.exists():
        read_state(target)
        return "目标已有状态，保留原文件，未覆盖。"
    if not (plugin / "metadata.yaml").is_file():
        raise ValueError("未找到旧版插件。请提供包含 data 的 AstrBot 根目录。")
    old = safe_subdir(plugin, "core", "sovereign") / STATE
    if not old.exists() and not old.is_symlink():
        old = plugin / STATE
    if not old.exists() and not old.is_symlink():
        return "没有旧状态文件，无需迁移。"
    raw, count = read_state(old)
    if not count:
        return "旧状态为空，无需迁移。"
    if not apply:
        return f"检查通过，共 {count} 条会话状态。没有写入文件。确认 AstrBot 已停止后可加 --apply。"
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as fh:
        tmp = Path(fh.name)
        try:
            fh.write(raw)
            fh.flush()
            os.fsync(fh.fileno())
        except BaseException:
            fh.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        if tmp.read_bytes() != raw or read_state(old)[0] != raw:
            raise OSError("源或临时文件已变化，请停止写入后重试。")
        os.link(tmp, target)
        if target.read_bytes() != raw:
            raise OSError("目标校验不通过，请保留备份。")
    finally:
        tmp.unlink(missing_ok=True)
    return f"已复制并核对 {count} 条会话状态。旧文件保留，未迁移日志或快照。"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="停止 AstrBot 后，在覆盖安装统御核心之前迁移会话状态。")
    parser.add_argument("--root", type=Path, required=True, help="包含 data 文件夹的 AstrBot 根目录")
    parser.add_argument("--apply", action="store_true", help="执行复制。默认只检查")
    args = parser.parse_args()
    try:
        print(prepare(args.root, args.apply))
    except (ValueError, OSError) as exc:
        parser.exit(1, f"迁移未完成（{type(exc).__name__}）。请核对目录、文件完整性和写入权限，保留原件。{exc if type(exc) is ValueError else ''}\n")
