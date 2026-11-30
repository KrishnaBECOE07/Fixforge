from __future__ import annotations

import ast
import hashlib
import os
import re
from collections import defaultdict
from functools import lru_cache
from pathlib import Path

EXCLUDED = {".git", ".venv", "venv", "node_modules", "__pycache__", "dist", "build", ".fixforge"}
MAX_FILES = 200
MAX_FILE_BYTES = 64_000
MAX_REPO_BYTES = 2_000_000


def safe_path(root: Path, relative: str) -> Path:
    """Reject absolute paths, traversal, Windows drive/ADS syntax, hidden and linked paths."""
    if not relative or "\\" in relative or ":" in relative:
        raise ValueError("Paths must be relative POSIX paths")
    parts = relative.split("/")
    if any(not p or p in {".", ".."} or p.startswith(".") for p in parts):
        raise ValueError("Hidden paths and traversal are forbidden")
    result = root.joinpath(*parts)
    if any(p.is_symlink() or (hasattr(p, "is_junction") and p.is_junction())
           for p in [result, *list(result.parents)[:len(parts)]]):
        raise ValueError("Linked paths are forbidden")
    if not result.resolve().is_relative_to(root.resolve()):
        raise ValueError("Path escapes repository")
    return result


def read_sources(source: Path) -> dict[str, str]:
    if not source.is_dir():
        raise ValueError("Configured repository does not exist")
    files: dict[str, str] = {}
    total = 0
    for directory, dirs, names in os.walk(source, followlinks=False):
        dirs[:] = sorted(d for d in dirs if d not in EXCLUDED and not d.startswith(".")
                         and not Path(directory, d).is_symlink()
                         and not (hasattr(Path(directory, d), "is_junction") and Path(directory, d).is_junction()))
        for name in sorted(names):
            if not name.endswith(".py") or name.startswith("."):
                continue
            path = Path(directory, name)
            if path.is_symlink():
                continue
            relative = path.relative_to(source).as_posix()
            safe_path(source, relative)
            size = path.stat().st_size
            total += size
            if size > MAX_FILE_BYTES or total > MAX_REPO_BYTES or len(files) >= MAX_FILES:
                raise ValueError("Repository exceeds v0.1 limits: 200 Python files / 2 MB / 64 KB per file")
            text = path.read_text(encoding="utf-8")
            files[relative] = text
    if not files:
        raise ValueError("No Python source files found")
    return files


def snapshot(source: Path, destination: Path) -> dict[str, str]:
    files = read_sources(source)
    for relative, text in files.items():
        target = safe_path(destination, relative)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    return files


def is_test_path(path: str) -> bool:
    return any(part.startswith("test") for part in path.split("/")) or path.endswith(("conftest.py", "_test.py"))


def _tokens(text: str) -> set[str]:
    return set(re.findall(r"[a-z][a-z0-9_]{2,}", text.lower()))


class _PythonIndex(ast.NodeVisitor):
    def __init__(self, module: str, package: str):
        self.module, self.package = module, package
        self.scope: list[tuple[str, str]] = []
        self.symbols: list[dict] = []
        self.imports: set[str] = set()
        self.aliases: dict[str, str] = {}
        self.calls: list[tuple[str, str, str | None]] = []

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            self.imports.add(alias.name)
            name = alias.asname or alias.name.split(".")[0]
            self.aliases[name] = alias.name if alias.asname else name

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        parent = self.package.split(".") if self.package else []
        if node.level > len(parent):
            return
        parts = parent[:len(parent) - node.level + 1] if node.level else []
        module = ".".join(filter(None, [*parts, node.module]))
        if module:
            self.imports.add(module)
        for alias in node.names:
            if alias.name != "*":
                self.aliases[alias.asname or alias.name] = ".".join(filter(None, [module, alias.name]))

    def _definition(self, node: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef) -> None:
        kind = "class" if isinstance(node, ast.ClassDef) else "function"
        if kind == "function" and self.scope and self.scope[-1][1] == "class":
            kind = "method"
        self.scope.append((node.name, kind))
        qualified = ".".join(name for name, _ in self.scope)
        self.symbols.append(dict(name=node.name, qualified_name=qualified, kind=kind,
                                 line=node.lineno, end_line=node.end_lineno))
        self.generic_visit(node)
        self.scope.pop()

    visit_ClassDef = visit_FunctionDef = visit_AsyncFunctionDef = _definition

    def visit_Call(self, node: ast.Call) -> None:
        parts = []
        target = node.func
        while isinstance(target, ast.Attribute):
            parts.append(target.attr)
            target = target.value
        if isinstance(target, ast.Name):
            caller = ".".join(name for name, _ in self.scope)
            owner = next((".".join(name for name, _ in self.scope[:i + 1])
                          for i in reversed(range(len(self.scope))) if self.scope[i][1] == "class"), None)
            self.calls.append((caller, ".".join([target.id, *reversed(parts)]), owner))
        self.generic_visit(node)


@lru_cache(maxsize=8)
def _index_snapshot(revision_key: str | None, items: tuple[tuple[str, str], ...]) -> tuple[dict, ...]:
    modules = {}
    analysts = {}
    for path, source in items:
        module = path[:-3].replace("/", ".")
        package = module.rpartition(".")[0]
        if module == "__init__" or module.endswith(".__init__"):
            module = package
        modules[module] = path
        analyst = analysts[path] = _PythonIndex(module, package)
        try:
            analyst.visit(ast.parse(source))
        except SyntaxError:
            pass

    definitions = {f"{analyst.module}.{symbol['qualified_name']}".lstrip("."):
                   (path, symbol["qualified_name"])
                   for path, analyst in analysts.items() for symbol in analyst.symbols}
    calls = defaultdict(set)
    callers = defaultdict(set)
    imports = defaultdict(set)
    for path, analyst in analysts.items():
        for module in analyst.imports | set(analyst.aliases.values()):
            while module and module not in modules:
                module = module.rpartition(".")[0]
            if module in modules and modules[module] != path:
                imports[path].add(modules[module])
        for caller, expression, owner in analyst.calls:
            name, _, attributes = expression.partition(".")
            candidates = [f"{analyst.module}.{expression}".lstrip(".")]
            if name in analyst.aliases:
                candidates.insert(0, ".".join(filter(None, [analyst.aliases[name], attributes])))
            if owner and name in {"self", "cls"} and attributes:
                candidates.insert(0, f"{analyst.module}.{owner}.{attributes}".lstrip("."))
            target = next((definitions[candidate] for candidate in candidates if candidate in definitions), None)
            if target:
                calls[path, caller].add(target)
                callers[target].add((path, caller))

    def references(keys: set[tuple[str, str]]) -> list[dict]:
        return [{"path": path, "symbol": symbol} for path, symbol in sorted(keys)[:30]]

    rows = []
    for path, source in items:
        analyst = analysts[path]
        symbols = []
        for symbol in analyst.symbols:
            key = path, symbol["qualified_name"]
            symbols.append({**symbol, "calls": references(calls[key]), "callers": references(callers[key]),
                            "tests": references({caller for caller in callers[key] if is_test_path(caller[0])})})
        rows.append(dict(path=path, symbols=symbols, imports=sorted(analyst.imports),
                         dependencies=sorted(imports[path]), lines=len(source.splitlines()),
                         sha256=hashlib.sha256(source.encode()).hexdigest(), tokens=_tokens(source)))
    return tuple(rows)


def index_repository(files: dict[str, str], issue: str, *, revision_key: str | None = None) -> list[dict]:
    terms = _tokens(issue)
    snapshot = _index_snapshot(revision_key, tuple(sorted(files.items())))
    scores = {}
    for row in snapshot:
        path = row["path"]
        scores[path] = len(terms & row["tokens"]) + 3 * len(terms & _tokens(path))
    matching_paths = {path for path, score in scores.items() if score}
    for row in snapshot:
        for symbol in row["symbols"]:
            if symbol["name"].lower() not in terms:
                continue
            scores[row["path"]] += 12
            for neighbor in {ref["path"] for key in ("callers", "calls", "tests") for ref in symbol[key]} - {row["path"]}:
                scores[neighbor] += 5
        if row["path"] in matching_paths:
            for dependency in row["dependencies"]:
                scores[dependency] += 1
    ranked = [{**{key: value for key, value in row.items() if key != "tokens"}, "relevance": scores[row["path"]]}
              for row in snapshot]
    return sorted(ranked, key=lambda item: (-item["relevance"], item["path"]))


def legacy_disclosure_order(index: list[dict], files: dict[str, str], issue: str) -> list[dict]:
    """Recreate the selection order of previously reviewed, still-queued repairs."""
    terms = _tokens(issue)

    def score(row: dict) -> int:
        path = row["path"]
        return (len(terms & _tokens(path + " " + files[path]))
                + 3 * sum(symbol["name"].lower() in terms for symbol in row["symbols"]))

    return sorted(index, key=lambda row: (-score(row), row["path"]))
