"""Read bounded source snapshots and parse them without importing or running code."""
from __future__ import annotations

import ast
from collections import Counter
import hashlib
import io
import os
from pathlib import Path, PurePosixPath
import tokenize

from .models import CallSite, Diagnostic, ImportBinding, Location, Module, Parameter, Signature, Snapshot, Symbol

MAX_FILES = 2_000
MAX_FILE_BYTES = 1_000_000
MAX_TOTAL_BYTES = 20_000_000
SKIP_DIRS = {"__pycache__", "venv", "node_modules", "build", "dist"}


def location(path: str, node: ast.AST) -> Location:
    line = getattr(node, "lineno", 1)
    return Location(path, line, getattr(node, "end_lineno", None) or line)


def module_name(path: str) -> str:
    parts = list(PurePosixPath(path).with_suffix("").parts)
    if parts[-1] == "__init__" and len(parts) > 1:
        parts.pop()
    return ".".join(parts)


def _signature(args: ast.arguments) -> Signature:
    parameters: list[Parameter] = []
    positional = args.posonlyargs + args.args
    required_count = len(positional) - len(args.defaults)
    for i, arg in enumerate(positional):
        kind = "POSITIONAL_ONLY" if i < len(args.posonlyargs) else "POSITIONAL_OR_KEYWORD"
        parameters.append(Parameter(arg.arg, kind, i >= required_count))
    if args.vararg:
        parameters.append(Parameter(args.vararg.arg, "VAR_POSITIONAL"))
    for arg, default in zip(args.kwonlyargs, args.kw_defaults):
        parameters.append(Parameter(arg.arg, "KEYWORD_ONLY", default is not None))
    if args.kwarg:
        parameters.append(Parameter(args.kwarg.arg, "VAR_KEYWORD"))
    return Signature(tuple(parameters))


def _fingerprint(value: ast.AST | bytes) -> str:
    data = value if isinstance(value, bytes) else ast.dump(value, include_attributes=False).encode()
    return hashlib.sha256(data).hexdigest()


class _Bindings(ast.NodeVisitor):
    """Collect possible bindings conservatively within a lexical scope."""
    def __init__(self) -> None:
        self.names: Counter[str] = Counter()
        self.star = False

    def visit_Name(self, node: ast.Name) -> None:
        if isinstance(node.ctx, (ast.Store, ast.Del)):
            self.names[node.id] += 1

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self.names[node.name] += 1

    visit_AsyncFunctionDef = visit_FunctionDef
    visit_ClassDef = visit_FunctionDef  # only the binding in this scope

    def visit_Lambda(self, node: ast.Lambda) -> None:
        return

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            self.names[alias.asname or alias.name.split(".")[0]] += 1

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        for alias in node.names:
            if alias.name == "*":
                self.star = True
            else:
                self.names[alias.asname or alias.name] += 1

    def visit_ExceptHandler(self, node: ast.ExceptHandler) -> None:
        if node.name:
            self.names[node.name] += 1
        self.generic_visit(node)

    def visit_MatchAs(self, node: ast.MatchAs) -> None:
        if node.name:
            self.names[node.name] += 1
        self.generic_visit(node)

    def visit_MatchStar(self, node: ast.MatchStar) -> None:
        if node.name:
            self.names[node.name] += 1

    def visit_MatchMapping(self, node: ast.MatchMapping) -> None:
        if node.rest:
            self.names[node.rest] += 1
        self.generic_visit(node)


def _parts(node: ast.AST) -> tuple[str, ...]:
    if isinstance(node, ast.Name):
        return (node.id,)
    if isinstance(node, ast.Attribute):
        prefix = _parts(node.value)
        return (*prefix, node.attr) if prefix else ()
    return ()


def _attribute_writes(tree: ast.Module, path: str) -> tuple[tuple[str, ...], tuple[Diagnostic, ...]]:
    """Conservatively detect direct writes through imported module names.

    Include imports inside functions (without assuming execution order). Alias
    matches may over-approximate; arbitrary runtime mutation is not modeled.
    """
    aliases: dict[tuple[str, ...], set[str]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for item in node.names:
                prefix = (item.asname,) if item.asname else tuple(item.name.split("."))
                aliases.setdefault(prefix, set()).add(item.name)
        elif isinstance(node, ast.ImportFrom) and not node.level and node.module:
            for item in node.names:
                if item.name != "*":
                    aliases.setdefault((item.asname or item.name,), set()).add(f"{node.module}.{item.name}")
    writes, diagnostics = set(), []
    for node in ast.walk(tree):
        parts = ()
        if isinstance(node, ast.Attribute) and isinstance(node.ctx, (ast.Store, ast.Del)):
            parts = _parts(node)
        elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
              and node.func.id in {"setattr", "delattr"} and len(node.args) >= 2):
            attribute = node.args[1]
            if isinstance(attribute, ast.Constant) and isinstance(attribute.value, str):
                prefix = _parts(node.args[0])
                parts = (*prefix, attribute.value) if prefix else ()
        if len(parts) > 1:
            for target in sorted(aliases.get(parts[:-1], ())):
                symbol = f"{target}:{parts[-1]}"
                writes.add(symbol)
                diagnostics.append(Diagnostic(location(path, node), "possible imported-module attribute mutation", symbol))
    return tuple(sorted(writes)), tuple(diagnostics)


class _Calls(ast.NodeVisitor):
    def __init__(self, path: str, module: str, caller: str, shadowed: set[str]) -> None:
        self.path, self.module, self.caller, self.shadowed = path, module, caller, shadowed
        self.calls: list[CallSite] = []
        self.diagnostics: list[Diagnostic] = []

    def visit_Call(self, node: ast.Call) -> None:
        parts = _parts(node.func)
        expanded = any(isinstance(arg, ast.Starred) for arg in node.args) or any(k.arg is None for k in node.keywords)
        self.calls.append(CallSite(self.caller, self.module, parts, location(self.path, node),
                                   len(node.args), tuple(k.arg for k in node.keywords if k.arg is not None),
                                   expanded, bool(parts and parts[0] in self.shadowed)))
        self.generic_visit(node)

    def _unsupported_scope(self, node: ast.AST) -> None:
        self.diagnostics.append(Diagnostic(location(self.path, node), "nested/class/comprehension scope not analyzed in M1", self.caller))

    visit_FunctionDef = _unsupported_scope
    visit_AsyncFunctionDef = _unsupported_scope
    visit_ClassDef = _unsupported_scope
    visit_Lambda = _unsupported_scope
    visit_ListComp = _unsupported_scope
    visit_SetComp = _unsupported_scope
    visit_DictComp = _unsupported_scope
    visit_GeneratorExp = _unsupported_scope


def _parse(path: str, text: str) -> Module:
    name = module_name(path)
    tree = ast.parse(text, filename=path)
    loc = Location(path, 1, max(1, len(text.splitlines())))
    bindings = _Bindings()
    for stmt in tree.body:
        bindings.visit(stmt)
    # Mark explicit dynamic namespace constructs. This is not a complete model
    # of arbitrary Python metaprogramming or import-time side effects.
    globals_written = {n for x in ast.walk(tree) if isinstance(x, ast.Global) for n in x.names}
    dynamic = bindings.star or "__getattr__" in bindings.names or any(
        isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in {"exec", "eval", "globals", "locals"}
        for n in ast.walk(tree)
    )
    possible_writes, mutation_diagnostics = _attribute_writes(tree, path)
    diagnostics: list[Diagnostic] = list(mutation_diagnostics)
    if dynamic:
        diagnostics.append(Diagnostic(loc, "dynamic module namespace; binding certainty reduced", name))
    symbols, imports, calls = [], [], []
    module_calls = _Calls(path, name, f"module:{name}", set())
    for stmt in tree.body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            safe = bindings.names[stmt.name] == 1 and stmt.name not in globals_written and not stmt.decorator_list and not dynamic
            symbol = Symbol(f"{name}:{stmt.name}", name, stmt.name, location(path, stmt), _signature(stmt.args),
                            _fingerprint(stmt), safe)
            symbols.append(symbol)
            if not safe:
                diagnostics.append(Diagnostic(symbol.location, "decorated, rebound or dynamic function binding", symbol.id))
            local_bindings = _Bindings()
            for part in stmt.body:
                local_bindings.visit(part)
            shadowed = set(local_bindings.names) | {p.name for p in symbol.signature.parameters} | globals_written
            visitor = _Calls(path, name, symbol.id, shadowed)
            for part in stmt.body:
                visitor.visit(part)
            calls.extend(visitor.calls)
            diagnostics.extend(visitor.diagnostics)
        elif isinstance(stmt, ast.Import):
            for alias in stmt.names:
                local = alias.asname or alias.name.split(".")[0]
                safe = bindings.names[local] == 1 and local not in globals_written and not dynamic
                if "." in alias.name and not alias.asname:
                    diagnostics.append(Diagnostic(location(path, stmt), "unaliased dotted import not resolved in M1", alias.name))
                    continue
                imports.append(ImportBinding(name, local, alias.name, None, location(path, stmt), safe))
        elif isinstance(stmt, ast.ImportFrom):
            for alias in stmt.names:
                local = alias.asname or alias.name
                if stmt.level or alias.name == "*" or not stmt.module:
                    diagnostics.append(Diagnostic(location(path, stmt), "relative or wildcard import not resolved in M1", local))
                    continue
                safe = bindings.names[local] == 1 and local not in globals_written and not dynamic
                imports.append(ImportBinding(name, local, stmt.module, alias.name, location(path, stmt), safe))
        else:
            module_calls.visit(stmt)
    calls.extend(module_calls.calls)
    diagnostics.extend(module_calls.diagnostics)
    return Module(name, path, _fingerprint(text.encode()), loc, tuple(symbols), tuple(imports), tuple(calls),
                  tuple(diagnostics), tuple(sorted(set(bindings.names) | globals_written)), dynamic, possible_writes)


def index_sources(sources: dict[str, str]) -> Snapshot:
    """Index already-read source strings. Digest covers names and content exactly."""
    if len(sources) > MAX_FILES:
        raise ValueError(f"snapshot exceeds {MAX_FILES} files")
    digest = hashlib.sha256()
    modules, diagnostics = [], []
    total = 0
    for path, text in sorted(sources.items()):
        p = PurePosixPath(path)
        if p.is_absolute() or ".." in p.parts or p.suffix != ".py" or str(p) != path:
            raise ValueError(f"invalid Python source path: {path!r}")
        data = text.encode("utf-8")
        total += len(data)
        if len(data) > MAX_FILE_BYTES or total > MAX_TOTAL_BYTES:
            raise ValueError("snapshot source byte limit exceeded")
        encoded_path = path.encode("utf-8")
        digest.update(len(encoded_path).to_bytes(8, "big") + encoded_path)
        digest.update(len(data).to_bytes(8, "big") + data)
        try:
            modules.append(_parse(path, text))
        except (SyntaxError, ValueError, RecursionError) as exc:
            line = getattr(exc, "lineno", None) or 1
            diagnostics.append(Diagnostic(Location(path, line, line), f"parse failed: {type(exc).__name__}", path))
    counts = Counter(m.name for m in modules)
    for module in modules:
        if counts[module.name] > 1:
            diagnostics.append(Diagnostic(module.location, "ambiguous module path; excluded from resolution", module.name))
    return Snapshot(digest.hexdigest(), tuple(modules), tuple(diagnostics))


def index_directory(root: Path | str) -> Snapshot:
    """Read bounded .py files; reject symlinks and never import repository code."""
    root = Path(root)
    if not root.is_dir() or root.is_symlink():
        raise ValueError("snapshot root must be a non-symlink directory")
    sources: dict[str, str] = {}
    total = 0
    for directory, dirs, files in os.walk(root, followlinks=False, onerror=lambda e: (_ for _ in ()).throw(e)):
        folder = Path(directory)
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d not in SKIP_DIRS and not (folder / d).is_symlink())
        for filename in sorted(files):
            file = folder / filename
            if not filename.endswith(".py") or file.is_symlink() or not file.is_file():
                continue
            if len(sources) >= MAX_FILES:
                raise ValueError("snapshot file limit exceeded")
            with file.open("rb") as stream:
                raw = stream.read(MAX_FILE_BYTES + 1)
            total += len(raw)
            if len(raw) > MAX_FILE_BYTES or total > MAX_TOTAL_BYTES:
                raise ValueError("snapshot source byte limit exceeded")
            encoding, _ = tokenize.detect_encoding(io.BytesIO(raw).readline)
            sources[file.relative_to(root).as_posix()] = raw.decode(encoding)
    return index_sources(sources)
