"""Reject accidental reactivation of the retired unified store in shipped code.

The installed tree may still have dormant pre-refactor sources. Inspect the
live source roots separately from the stricter candidate and ZIP checks.
No scanned module is executed. No data directory or log file is opened.
"""
from __future__ import annotations

import ast
import os
from pathlib import Path
import re

if __package__:
    from .series_layout import is_store_file
else:
    from series_layout import is_store_file


OLD = ("core", "sovereign", "learning")
SYMBOLS = {"UnifiedMemoryStore", "InternalLearningAdapter", "LearningService"}
MODULE = re.compile(r"(?:^|[.])(?:core[.])?sovereign[.]learning(?:[.]|$)|^[.]+learning(?:[.]|$)")
FILE = re.compile(r"(?i)(?:^|[\\\\/])(?:learning|dynamics_memory)[.]db(?:$|[?#])")
BACKUP = re.compile(r"(?i)^pre[a-z0-9_-]*-backup-[0-9]{8}-[0-9]{6}$")


def forbidden_member(relative: str) -> bool:
    parts = tuple(s.lower() for s in relative.replace(chr(92), "/").split("/") if s not in ("", "."))
    for i in range(len(parts) - 2):
        if parts[i:i+2] == OLD[:2] and parts[i+2] in ("learning", "learning.py", "learning.pyc"):
            return True
    return any(is_store_file(part) or BACKUP.fullmatch(part) for part in parts)


def _literal(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = _literal(node.left), _literal(node.right)
        if left is not None and right is not None:
            return left + right
    return None


def references(source: bytes):
    tree = ast.parse(source)
    problems = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.ImportFrom, ast.Import)):
            prefix = "." * getattr(node, "level", 0) + (getattr(node, "module", "") or "")
            for obj in node.names:
                name = prefix + ("." if prefix and not prefix.endswith(".") else "") + obj.name
                if MODULE.search(name) or obj.name in SYMBOLS:
                    problems.add(("import", node.lineno))
        elif isinstance(node, ast.Call):
            func = getattr(node.func, "attr", getattr(node.func, "id", ""))
            if func in SYMBOLS:
                problems.add(("constructor", node.lineno))
            if func in {"import_module", "__import__"} and node.args:
                module = _literal(node.args[0])
                if module and MODULE.search(module):
                    problems.add(("dynamic_import", node.lineno))
        elif isinstance(node, (ast.Constant, ast.BinOp)):
            value = _literal(node)
            if value and FILE.search(value):
                problems.add(("database", node.lineno))
    return sorted(problems)


def _runtime_files(root):
    for path in root.glob("*.py"):
        yield path
    core = root / "core"
    if core.is_symlink() or getattr(core, "is_junction", lambda: False)():
        raise ValueError("linked core")

    def fail(error):
        raise error

    for folder, dirs, files in os.walk(core, onerror=fail):
        base = Path(folder)
        for key in dirs.copy():
            path = base / key
            if path.is_symlink() or getattr(path, "is_junction", lambda: False)():
                raise ValueError("linked directory")
            if key == "__pycache__" or forbidden_member(path.relative_to(root).as_posix()):
                dirs.remove(key)
        for name in files:
            if name.endswith(".py") and not forbidden_member((base/name).relative_to(root).as_posix()):
                yield base / name


def audit(root):
    root = Path(root)
    retired = root.joinpath(*OLD)
    residue = any(path.exists() or path.is_symlink() for path in
                  (retired, retired.with_suffix(".py"), retired.with_suffix(".pyc")))
    issues = []
    seen = 0
    binding = store = False
    try:
        for f in _runtime_files(root):
            if f.is_symlink() or f.stat().st_nlink != 1:
                raise ValueError("linked runtime")
            raw = f.read_bytes()
            relative = f.relative_to(root).as_posix()
            seen += 1
            issues.extend((relative, kind, line) for kind, line in references(raw))
            if relative == "core/sovereign/runtime.py":
                tree = ast.parse(raw)
                binding = any(isinstance(n, ast.ImportFrom) and n.level == 1
                              and n.module == "learning_derive.host_main"
                              and any(a.name == "LearningSubsystem" for a in n.names)
                              for n in ast.walk(tree))
            if relative == "core/sovereign/learning_derive/host_main.py":
                store = any(isinstance(n, ast.BinOp) and isinstance(n.op, ast.Div)
                            and _literal(n.right) == "learning.sqlite3" for n in ast.walk(ast.parse(raw)))
    except (OSError, SyntaxError, ValueError, RecursionError):
        issues.append(("runtime", "unreadable", 0))
    if not (root / "main.py").is_file() or not binding or not store:
        issues.append(("runtime", "current_binding_unverified", 0))
    return dict(runtime_files=seen, retired_code_present=residue, direct_references=sorted(issues),
                current_binding=binding and store, isolated=not issues,
                release_ready=not issues and not residue)


def release_errors(root):
    result = audit(root)
    errors = [f"{name}:{line} retirement check failed ({reason})"
              for name, reason, line in result["direct_references"]]
    if result["retired_code_present"]:
        errors.append("Retired unified store source must not be shipped")
    return errors
