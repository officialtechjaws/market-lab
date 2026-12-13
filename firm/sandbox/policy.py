"""Static checks on uploaded strategy code (first of three layers; see sandbox/worker.py and docker/sandbox).

This rejects obviously dangerous code early with a clear message and line number. It is NOT the security
boundary by itself: the worker also blocks imports, file, process and network access at runtime, and in Docker
the sandbox container has no network and no secrets."""
from __future__ import annotations

import ast
from dataclasses import dataclass

MAX_CODE_BYTES = 100_000
ALLOWED_IMPORTS = {
    "__future__", "math", "statistics", "datetime", "collections", "itertools", "functools", "dataclasses",
    "typing", "enum", "decimal", "fractions", "numpy", "pandas",
    "firm.strategy", "firm.strategy.base", "firm.strategy.indicators", "firm.strategy.lab_adapter", "firm.core.models",
}
ALLOWED_PREFIXES = ("numpy.",)
BANNED_NAMES = {"eval", "exec", "compile", "open", "__import__", "globals", "locals", "vars", "getattr", "setattr",
                "delattr", "input", "breakpoint", "help", "memoryview", "exit", "quit", "__builtins__", "__loader__",
                "__spec__", "classmethod.__get__"}
ALLOWED_DUNDERS = {"__init__", "__name__"}


@dataclass
class Issue:
    line: int
    message: str

    def __str__(self) -> str:
        return f"line {self.line}: {self.message}"


def import_allowed(name: str) -> bool:
    return name in ALLOWED_IMPORTS or name.startswith(ALLOWED_PREFIXES)


def check(code: str) -> list[Issue]:
    if len(code.encode()) > MAX_CODE_BYTES:
        return [Issue(0, f"file is larger than {MAX_CODE_BYTES // 1000} KB")]
    try:
        tree = ast.parse(code, filename="<strategy>")
    except SyntaxError as e:
        return [Issue(e.lineno or 0, f"syntax error: {e.msg}")]
    issues: list[Issue] = []
    has_strategy = False
    for node in ast.walk(tree):
        ln = getattr(node, "lineno", 0)
        if isinstance(node, ast.Import):
            for a in node.names:
                if not import_allowed(a.name):
                    issues.append(Issue(ln, f"import of '{a.name}' is not allowed"))
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if node.level or not import_allowed(mod):
                issues.append(Issue(ln, f"import from '{'.' * node.level}{mod}' is not allowed"))
        elif isinstance(node, ast.Name) and node.id in BANNED_NAMES:
            issues.append(Issue(ln, f"'{node.id}' is not allowed in strategies"))
        elif isinstance(node, ast.Attribute):
            a = node.attr
            if a.startswith("__") and a.endswith("__"):
                if a not in ALLOWED_DUNDERS:
                    issues.append(Issue(ln, f"attribute '{a}' is not allowed"))
            elif a.startswith("_") and not (isinstance(node.value, ast.Name) and node.value.id in ("self", "cls")):
                issues.append(Issue(ln, f"private attribute '{a}' is only allowed on self"))
        elif isinstance(node, ast.ClassDef) and node.name == "Strategy":
            has_strategy = True
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            issues.append(Issue(ln, "global/nonlocal statements are not allowed"))
    if not has_strategy and not issues:
        issues.append(Issue(0, "define a class named Strategy that subclasses BaseStrategy (see the template)"))
    return issues
