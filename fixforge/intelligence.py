from __future__ import annotations

import ast
import hashlib
import os
import re
import stat
from collections import OrderedDict, defaultdict, deque
from dataclasses import dataclass
from pathlib import Path
from threading import RLock

EXCLUDED = {".git", ".venv", "venv", "node_modules", "__pycache__", "dist", "build", ".fixforge"}
MAX_FILES = 200
MAX_FILE_BYTES = 64_000
MAX_REPO_BYTES = 2_000_000
INDEX_VERSION = 3


def linked_path(path: Path) -> bool:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    return stat.S_ISLNK(info.st_mode) or getattr(info, "st_reparse_tag", 0) == 0xA0000003


def safe_path(root: Path, relative: str) -> Path:
    """Reject absolute paths, traversal, Windows drive/ADS syntax, hidden and linked paths."""
    if not relative or "\\" in relative or ":" in relative or any(ord(char) < 32 for char in relative):
        raise ValueError("Paths must be relative POSIX paths")
    parts = relative.split("/")
    if any(not p or p.startswith(".") or p.endswith((".", " "))
           or re.fullmatch(r"(?:CON|AUX|NUL|PRN|COM[1-9]|LPT[1-9])(?:\..*)?", p, re.I) for p in parts):
        raise ValueError("Hidden paths and traversal are forbidden")
    result = root.joinpath(*parts)
    if any(linked_path(p) for p in [result, *list(result.parents)[:len(parts)]]):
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
                         and not linked_path(Path(directory, d)))
        for name in sorted(names):
            if not name.endswith(".py") or name.startswith("."):
                continue
            path = Path(directory, name)
            entry = path.lstat()
            if not stat.S_ISREG(entry.st_mode) or entry.st_nlink != 1 or linked_path(path):
                continue
            relative = path.relative_to(source).as_posix()
            safe_path(source, relative)
            limit = min(MAX_FILE_BYTES, MAX_REPO_BYTES - total)
            if entry.st_size > limit or len(files) >= MAX_FILES:
                raise ValueError("Repository exceeds v0.1 limits: 200 Python files / 2 MB / 64 KB per file")
            flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
            with os.fdopen(os.open(path, flags), "rb") as stream:
                opened = os.fstat(stream.fileno())
                if (not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1 or
                        not os.path.samestat(opened, entry) or safe_path(source, relative) != path):
                    raise ValueError("A Python source file changed while opening the snapshot.")
                raw = stream.read(limit + 1)
            if len(raw) > limit:
                raise ValueError("A Python source file exceeded the snapshot size limit while being read.")
            total += len(raw)
            files[relative] = raw.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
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
        self.aliases: dict[str, str | None] = {}
        self.bindings: dict[tuple[str, ...], dict[str, str | None]] = {(): self.aliases}
        self.calls: list[tuple[str, tuple[str, ...], str | None]] = []
        self.bases: list[tuple[str, tuple[str, ...]]] = []

    def candidates(self, expression: str) -> tuple[str, ...]:
        name, _, attributes = expression.partition(".")
        scope = tuple(name for name, _ in self.scope)
        for length in range(len(scope), -1, -1):
            bindings = self.bindings.get(scope[:length], {})
            if name in bindings:
                alias = bindings[name]
                return (".".join(filter(None, [alias, attributes])),) if alias else ()
        return tuple(".".join(filter(None, (self.module, *scope[:length], expression)))
                     for length in range(len(scope) - 1, -1, -1)) or (
                         ".".join(filter(None, (self.module, expression))),
                     )

    def bind(self, name: str, value: str | None) -> None:
        self.bindings.setdefault(tuple(name for name, _ in self.scope), {})[name] = value

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            self.imports.add(alias.name)
            name = alias.asname or alias.name.split(".")[0]
            self.bind(name, alias.name if alias.asname else name)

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
                target = ".".join(filter(None, [module, alias.name]))
                self.imports.add(target)
                self.bind(alias.asname or alias.name, target)

    def _definition(self, node: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef) -> None:
        kind = "class" if isinstance(node, ast.ClassDef) else "function"
        if kind == "function" and self.scope and self.scope[-1][1] == "class":
            kind = "method"
        qualified = ".".join([*(name for name, _ in self.scope), node.name])
        if isinstance(node, ast.ClassDef):
            for base in node.bases:
                if expression := self.expression(base):
                    self.bases.append((qualified, self.candidates(expression)))
        self.scope.append((node.name, kind))
        if not isinstance(node, ast.ClassDef):
            for arg in [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs]:
                self.bind(arg.arg, None)
        self.symbols.append(dict(name=node.name, qualified_name=qualified, kind=kind,
                                 line=node.lineno, end_line=node.end_lineno,
                                 start_line=min([node.lineno, *(item.lineno for item in node.decorator_list)])))
        self.generic_visit(node)
        self.scope.pop()

    visit_ClassDef = visit_FunctionDef = visit_AsyncFunctionDef = _definition

    @staticmethod
    def expression(target: ast.AST) -> str | None:
        parts = []
        while isinstance(target, ast.Attribute):
            parts.append(target.attr)
            target = target.value
        if isinstance(target, ast.Call):
            target = target.func
        if isinstance(target, ast.Name):
            return ".".join([target.id, *reversed(parts)])
        return None

    def visit_Assign(self, node: ast.Assign) -> None:
        self.visit(node.value)
        expression = self.expression(node.value.func) if isinstance(node.value, ast.Call) else None
        candidates = self.candidates(expression) if expression else ()
        for target in node.targets:
            if isinstance(target, ast.Name):
                self.bind(target.id, candidates[-1] if candidates else None)
            else:
                self.visit(target)

    def visit_Call(self, node: ast.Call) -> None:
        if expression := self.expression(node.func):
            caller = ".".join(name for name, _ in self.scope)
            receiver, _, attribute = expression.partition(".")
            owner = next((".".join(name for name, _ in self.scope[:i + 1])
                          for i in reversed(range(len(self.scope))) if self.scope[i][1] == "class"), None)
            if owner and receiver in {"self", "cls"} and attribute:
                owner_name = ".".join(filter(None, (self.module, owner)))
                self.calls.append((caller, (f"{owner_name}.{attribute}",), owner_name))
            else:
                self.calls.append((caller, self.candidates(expression), None))
        self.generic_visit(node)


@dataclass
class FileFacts:
    sha256: str
    tokens: set[str]
    lines: int
    code: _PythonIndex


@dataclass
class Graph:
    revision: str | None
    files: dict[str, FileFacts]
    edges: dict[str, dict]
    changes: dict


def parse_file(path: str, source: str, content_hash: str) -> FileFacts:
    module_path = path.removeprefix("src/")
    module = module_path[:-3].replace("/", ".")
    package = module.rpartition(".")[0]
    if module == "__init__" or module.endswith(".__init__"):
        module = package
    analyst = _PythonIndex(module, package)
    try:
        analyst.visit(ast.parse(source))
    except SyntaxError:
        pass
    return FileFacts(content_hash, _tokens(source), len(source.splitlines()), analyst)


def resolve_edges(facts: dict[str, FileFacts], paths: set[str]) -> dict[str, dict]:
    modules = {}
    definitions = {}
    classes = set()
    bases = defaultdict(list)
    for path, fact in facts.items():
        code = fact.code
        modules[code.module] = path
        for symbol in code.symbols:
            key = ".".join(filter(None, (code.module, symbol["qualified_name"])))
            definitions[key] = path, symbol["qualified_name"]
            if symbol["kind"] == "class":
                classes.add(key)
        for name, candidates in code.bases:
            bases[".".join(filter(None, (code.module, name)))].extend(candidates)

    def resolve(name: str) -> str | None:
        seen = set()
        while name not in seen and len(seen) < 8:
            seen.add(name)
            if name in definitions:
                return name
            module, _, remaining = name.rpartition(".")
            while module and module not in modules:
                module, _, part = module.rpartition(".")
                remaining = f"{part}.{remaining}"
            if module not in modules:
                break
            alias, _, rest = remaining.partition(".")
            target = facts[modules[module]].code.aliases.get(alias)
            if not target:
                break
            name = ".".join(filter(None, (target, rest)))
        return None

    def method(owner: str, member: str) -> str | None:
        pending, seen = deque([owner]), set()
        while pending and len(seen) < 20:
            current = pending.popleft()
            if current in seen:
                continue
            seen.add(current)
            if target := resolve(f"{current}.{member}"):
                return target
            pending.extend(base for candidate in bases[current] if (base := resolve(candidate)))
        return None

    def resolve_call(candidate: str) -> str | None:
        if target := resolve(candidate):
            return target
        parent, _, member = candidate.rpartition(".")
        owner = resolve(parent) if parent else None
        return method(owner, member) if owner in classes else None

    result = {}
    for path in sorted(paths):
        code = facts[path].code
        imports, calls, inheritance = set(), defaultdict(set), defaultdict(set)
        for name in code.imports:
            module = name
            while module and module not in modules:
                module = module.rpartition(".")[0]
            if module in modules and modules[module] != path:
                imports.add(modules[module])
        for caller, candidates, owner in code.calls:
            target = next((resolved for name in candidates if (resolved := resolve_call(name))), None)
            if target is None and owner:
                target = method(owner, candidates[0][len(owner) + 1:])
            if target:
                calls[caller].add(definitions[target])
        for name, candidates in code.bases:
            for candidate in candidates:
                if (target := resolve(candidate)) is not None:
                    inheritance[name].add(definitions[target])
        result[path] = {"imports": imports, "calls": dict(calls), "inherits": dict(inheritance)}
    return result


def build_graph(files: dict[str, str], revision: str | None, previous: Graph | None) -> Graph:
    old = previous.files if previous else {}
    hashes = {path: hashlib.sha256(source.encode()).hexdigest() for path, source in sorted(files.items())}
    added = hashes.keys() - old.keys()
    removed = old.keys() - hashes.keys()
    modified = {path for path in hashes.keys() & old.keys() if hashes[path] != old[path].sha256}
    changed = added | removed | modified
    facts = {path: parse_file(path, files[path], content_hash) if path in changed else old[path]
             for path, content_hash in hashes.items()}
    affected = set(added | modified)
    if previous and changed:
        reverse = defaultdict(set)
        for path, edge in previous.edges.items():
            dependencies = edge["imports"] | {target[0] for kind in ("calls", "inherits")
                                              for targets in edge[kind].values() for target in targets}
            for dependency in dependencies:
                reverse[dependency].add(path)
        roots = {(facts.get(path) or old[path]).code.module.split(".")[0] for path in changed}
        affected.update(path for path, fact in facts.items() if roots & {
            name.split(".")[0] for name in fact.code.imports
        })
        pending = deque(changed | affected)
        while pending:
            dependency = pending.popleft()
            for consumer in reverse[dependency] - affected - removed:
                affected.add(consumer)
                pending.append(consumer)
    edges = {path: previous.edges[path] for path in facts.keys() - affected} if previous else {}
    if affected:
        edges.update(resolve_edges(facts, affected))
    changes = {"version": INDEX_VERSION, "revision_sha256": revision,
               "previous_revision_sha256": previous.revision if previous else None,
               "changed_files": {"added": sorted(added), "modified": sorted(modified), "removed": sorted(removed)},
               "invalidated_dependencies": sorted(affected - changed),
               "parsed_files": len(added | modified), "reused_files": len(facts) - len(added | modified),
               "relinked_files": len(affected)}
    return Graph(revision, facts, edges, changes)


def related_tests(key: tuple[str, str], incoming: dict) -> set[tuple[str, str]]:
    pending = deque([(key, 0)])
    seen, tests = {key}, set()
    while pending and len(seen) < 200:
        symbol, depth = pending.popleft()
        if depth == 3:
            continue
        for caller in sorted(incoming[symbol]):
            if caller not in seen:
                if is_test_path(caller[0]):
                    tests.add(caller)
                seen.add(caller)
                pending.append((caller, depth + 1))
    return tests


def ranked_rows(graph: Graph, issue: str) -> list[dict]:
    terms = _tokens(issue)
    incoming = defaultdict(set)
    for path, edge in graph.edges.items():
        for name, targets in edge["calls"].items():
            for target in targets:
                incoming[target].add((path, name))
    scores = {path: min(10, len(terms & fact.tokens)) + 4 * len(terms & _tokens(path))
              for path, fact in graph.files.items()}
    boosts = defaultdict(int)
    symbol_boosts = defaultdict(int)
    rows = []

    def references(keys: set[tuple[str, str]]) -> list[dict]:
        return [{"path": path, "symbol": symbol} for path, symbol in sorted(keys)[:30]]

    for path, fact in graph.files.items():
        edge = graph.edges[path]
        symbols = []
        for declaration in fact.code.symbols:
            name = declaration["qualified_name"]
            key = path, name
            calls = edge["calls"].get(name, set())
            callers = incoming[key]
            inheritance = edge["inherits"].get(name, set())
            tests = related_tests(key, incoming)
            focus = declaration["name"].lower() in terms
            symbols.append({**declaration, "focus": focus, "calls": references(calls), "callers": references(callers),
                            "inherits": references(inheritance), "tests": references(tests)})
            if focus:
                scores[path] += 25
                symbol_boosts[key] = 25
                for neighbors, weight in ((calls | inheritance, 10), (callers, 8), (tests, 9)):
                    for target in neighbors:
                        symbol_boosts[target] = max(symbol_boosts[target], weight)
                        if target[0] != path:
                            boosts[target[0]] = max(boosts[target[0]], weight)
                for dependency in edge["imports"]:
                    boosts[dependency] = max(boosts[dependency], 4)
        if scores[path] > 0:
            for dependency in edge["imports"]:
                boosts[dependency] = max(boosts[dependency], 2)
        rows.append(dict(path=path, module=fact.code.module, symbols=symbols, imports=sorted(fact.code.imports),
                         dependencies=sorted(edge["imports"]), lines=fact.lines, sha256=fact.sha256))
    for row in rows:
        row["relevance"] = scores[row["path"]] + boosts[row["path"]]
        for symbol in row["symbols"]:
            symbol["context_relevance"] = symbol_boosts[row["path"], symbol["qualified_name"]]
    return sorted(rows, key=lambda item: (-item["relevance"], item["path"]))


class RepositoryIndex:
    """Keep a bounded, process-local graph per checkout and reuse unchanged file facts and edges."""

    def __init__(self):
        self._graphs: OrderedDict[str, Graph] = OrderedDict()
        self._lock = RLock()

    def analyze(self, files: dict[str, str], issue: str, *, revision_key: str | None = None,
                repository_key: str = "") -> tuple[list[dict], dict]:
        with self._lock:
            cached = self._graphs.get(repository_key)
            if not cached or not revision_key or cached.revision != revision_key:
                cached = build_graph(files, revision_key, cached)
            self._graphs[repository_key] = cached
            self._graphs.move_to_end(repository_key)
            if len(self._graphs) > 8:
                self._graphs.popitem(last=False)
        return ranked_rows(cached, issue), cached.changes


_DEFAULT_INDEX = RepositoryIndex()


def index_repository(files: dict[str, str], issue: str, *, revision_key: str | None = None) -> list[dict]:
    return _DEFAULT_INDEX.analyze(files, issue, revision_key=revision_key)[0]
