#!/usr/bin/env python3
"""Fail if a function writes an exchange key or secret to a file.

Settings may keep those values only in the encrypted account store, then
copy them into the process environment. A file write in the same function
as KRAKEN_API_KEY, KRAKEN_API_SECRET, COINBASE_API_KEY, or
COINBASE_API_SECRET is the clear-text profile bug.

Exit 0 = clean
Exit 1 = a function both names a secret and writes a file
Exit 2 = a file could not be parsed
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

SECRET_NAMES = (
    "KRAKEN_API_KEY",
    "KRAKEN_API_SECRET",
    "COINBASE_API_KEY",
    "COINBASE_API_SECRET",
)
WRITE_ATTRS = frozenset({"write_text", "write_bytes", "writelines"})
SKIP_DIRS = {
    ".git",
    ".venv",
    "venv",
    "node_modules",
    "__pycache__",
    "dist",
    "build",
    ".pytest_cache",
}


def _open_writes(call: ast.Call) -> bool:
    mode = None
    if len(call.args) >= 2 and isinstance(call.args[1], ast.Constant):
        mode = call.args[1].value
    for kw in call.keywords:
        if kw.arg == "mode" and isinstance(kw.value, ast.Constant):
            mode = kw.value.value
    if not isinstance(mode, str):
        return False
    return any(flag in mode for flag in ("w", "a", "x", "+"))


def _is_file_write(node: ast.AST) -> bool:
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    if isinstance(func, ast.Attribute) and func.attr in WRITE_ATTRS:
        return True
    if isinstance(func, ast.Name) and func.id == "open":
        return _open_writes(node)
    return False


def _names_secret(node: ast.AST) -> bool:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return any(name in node.value for name in SECRET_NAMES)
    return False


def _walk_scope(statements: list[ast.stmt]):
    stack: list[ast.AST] = list(statements)
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        yield node
        stack.extend(ast.iter_child_nodes(node))


def _scope_hits(path: Path, label: str, statements: list[ast.stmt]) -> list[str]:
    writes = False
    names: list[str] = []
    for node in _walk_scope(statements):
        if _is_file_write(node):
            writes = True
        if _names_secret(node) and isinstance(node, ast.Constant):
            names.append(str(node.value)[:80])
    if writes and names:
        shown = ", ".join(names[:4])
        return [f"{path}:{label}: file write in a function that names {shown}"]
    return []


def scan_source(path: Path, source: str) -> list[str]:
    try:
        tree = ast.parse(source, filename=str(path))
    except SyntaxError as exc:
        return [f"{path}: could not parse ({exc.msg})"]
    hits: list[str] = []
    module_stmts = [
        stmt
        for stmt in tree.body
        if not isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
    ]
    hits.extend(_scope_hits(path, "<module>", module_stmts))
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            body = node.body
            if (
                body
                and isinstance(body[0], ast.Expr)
                and isinstance(getattr(body[0], "value", None), ast.Constant)
            ):
                body = body[1:]
            hits.extend(_scope_hits(path, node.name, body))
    return hits


def scan_tree(root: Path) -> list[str]:
    hits: list[str] = []
    for path in root.rglob("*.py"):
        if any(part in SKIP_DIRS for part in path.parts):
            continue
        try:
            source = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            hits.append(f"{path}: could not read ({exc.__class__.__name__})")
            continue
        hits.extend(scan_source(path, source))
    return hits


def main(argv: list[str] | None = None) -> int:
    root = Path(argv[0]) if argv else Path(__file__).resolve().parent.parent
    hits = scan_tree(root)
    if not hits:
        print("secret file gate: clean")
        return 0
    parse_errors = [hit for hit in hits if "could not parse" in hit or "could not read" in hit]
    for hit in hits:
        print(hit, file=sys.stderr)
    return 2 if parse_errors and len(parse_errors) == len(hits) else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
