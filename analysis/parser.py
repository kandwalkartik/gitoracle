"""Read bounded source snapshots and parse them without importing or running code."""
from __future__ import annotations

import ast
from collections import Counter
import hashlib
import io
import os
from pathlib import Path, PurePosixPath
import tokenize

from .models import CallSite, ClassInfo, Diagnostic, ImportBinding, Location, Module, Parameter, Signature, Snapshot, Symbol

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


def _import_base(name: str, path: str, node: ast.ImportFrom) -> str | None:
    if not node.level:
        return node.module
    package = name.split(".") if path.endswith("/__init__.py") else name.split(".")[:-1]
    if not package or node.level > len(package):
        return None
    parent = package[:len(package) - node.level + 1]
    return ".".join(parent + ([node.module] if node.module else []))


def _writes(node: ast.AST) -> tuple[str, ...]:
    if isinstance(node, ast.Attribute) and isinstance(node.ctx, (ast.Store, ast.Del)):
        return _parts(node)
    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
            and node.func.id in {"setattr", "delattr"} and len(node.args) >= 2):
        attribute = node.args[1]
        prefix = _parts(node.args[0])
        if prefix and isinstance(attribute, ast.Constant) and isinstance(attribute.value, str):
            return (*prefix, attribute.value)
        if prefix:
            return (*prefix, "*")
    return ()


def _attribute_writes(tree: ast.Module, path: str, module: str) -> tuple[tuple[str, ...], tuple[Diagnostic, ...]]:
    # Include imports in functions and local classes; over-approximate scope.
    aliases: dict[tuple[str, ...], set[tuple[str, str]]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for item in node.names:
                prefix = (item.asname,) if item.asname else tuple(item.name.split("."))
                aliases.setdefault(prefix, set()).add((item.name, ""))
        elif isinstance(node, ast.ImportFrom):
            base = _import_base(module, path, node)
            if base:
                for item in node.names:
                    if item.name != "*":
                        prefix = (item.asname or item.name,)
                        aliases.setdefault(prefix, set()).update({(f"{base}.{item.name}", ""), (base, item.name)})
        elif isinstance(node, ast.ClassDef):
            aliases.setdefault((node.name,), set()).add((module, node.name))
    writes, diagnostics = set(), []
    for node in ast.walk(tree):
        parts = _writes(node)
        for size in range(1, len(parts)):
            for target, symbol_name in sorted(aliases.get(parts[:size], ())):
                suffix = ".".join(parts[size:])
                symbol = f"{target}:{symbol_name + '.' if symbol_name else ''}{suffix}"
                if symbol not in writes:
                    diagnostics.append(Diagnostic(location(path, node), "possible imported-module or class attribute mutation", symbol))
                writes.add(symbol)
    return tuple(sorted(writes)), tuple(diagnostics)


class _Calls(ast.NodeVisitor):
    def __init__(self, path: str, module: str, caller: str, shadowed: set[str],
                 instances: dict[str, tuple[tuple[str, ...], int]] | None = None,
                 self_name: str | None = None) -> None:
        self.path, self.module, self.caller, self.shadowed = path, module, caller, shadowed
        self.instances, self.self_name = instances or {}, self_name
        self.calls: list[CallSite] = []
        self.diagnostics: list[Diagnostic] = []

    def visit_Call(self, node: ast.Call) -> None:
        parts = _parts(node.func)
        receiver_type = ()
        receiver_self = len(parts) == 2 and parts[0] == self.self_name
        if len(parts) == 2 and parts[0] in self.instances:
            candidate, after_line = self.instances[parts[0]]
            if node.lineno > after_line:
                receiver_type = candidate
        expanded = any(isinstance(arg, ast.Starred) for arg in node.args) or any(k.arg is None for k in node.keywords)
        self.calls.append(CallSite(self.caller, self.module, parts, location(self.path, node),
                                   len(node.args), tuple(k.arg for k in node.keywords if k.arg is not None),
                                   expanded, bool(parts and parts[0] in self.shadowed), receiver_type, receiver_self))
        self.generic_visit(node)

    def _unsupported_scope(self, node: ast.AST) -> None:
        self.diagnostics.append(Diagnostic(location(self.path, node), "nested/class/comprehension scope not analyzed", self.caller))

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
    globals_written = {n for x in ast.walk(tree) if isinstance(x, ast.Global) for n in x.names}
    dynamic = bindings.star or "__getattr__" in bindings.names or any(
        isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in {"exec", "eval", "globals", "locals"}
        for n in ast.walk(tree)
    )
    possible_writes, mutation_diagnostics = _attribute_writes(tree, path, name)
    diagnostics: list[Diagnostic] = list(mutation_diagnostics)
    if dynamic:
        diagnostics.append(Diagnostic(loc, "dynamic module namespace; binding certainty reduced", name))
    symbols, imports, calls, classes = [], [], [], []
    module_calls = _Calls(path, name, f"module:{name}", set())

    def function(stmt, safe, owner=None, method_kind="FUNCTION"):
        qualname = f"{owner.split(':', 1)[1]}.{stmt.name}" if owner else stmt.name
        symbol = Symbol(f"{name}:{qualname}", name, qualname, location(path, stmt), _signature(stmt.args),
                        _fingerprint(stmt), safe, "METHOD" if owner else "FUNCTION", owner, method_kind)
        symbols.append(symbol)
        if not safe:
            diagnostics.append(Diagnostic(symbol.location, "decorated, rebound or dynamic function binding", symbol.id))
        local = _Bindings()
        for part in stmt.body:
            local.visit(part)
        param_names = {p.name for p in symbol.signature.parameters}
        shadowed = set(local.names) | param_names | globals_written
        nodes = tuple(ast.walk(stmt))
        writes = {parts[0] for node in nodes if (parts := _writes(node))}
        # Treat anything besides direct receiver calls as a possible escape
        # (aliasing, passing to another function, return, namespace access).
        receiver_nodes = {id(n.func.value) for n in nodes if isinstance(n, ast.Call)
                          and isinstance(n.func, ast.Attribute) and isinstance(n.func.value, ast.Name)}
        escaped = {n.id for n in nodes if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)
                   and id(n) not in receiver_nodes}
        instances = {}
        # Only once-bound, unconditional direct assignments in the function body.
        for part in stmt.body:
            target = part.targets[0] if isinstance(part, ast.Assign) and len(part.targets) == 1 else (
                part.target if isinstance(part, ast.AnnAssign) else None)
            if not isinstance(target, ast.Name) or not isinstance(part.value, ast.Call):
                continue
            candidate = _parts(part.value.func)
            if (candidate and candidate[0] not in shadowed and target.id not in param_names | globals_written | writes | escaped
                    and local.names[target.id] == 1):
                instances[target.id] = (candidate, part.end_lineno or part.lineno)
        self_name = None
        if owner and method_kind in {"INSTANCE", "CLASS"} and symbol.signature.parameters:
            first = symbol.signature.parameters[0]
            if first.kind in {"POSITIONAL_ONLY", "POSITIONAL_OR_KEYWORD"} and first.name not in local.names:
                self_name = first.name
        visitor = _Calls(path, name, symbol.id, shadowed, instances, self_name)
        for part in stmt.body:
            visitor.visit(part)
        calls.extend(visitor.calls)
        diagnostics.extend(visitor.diagnostics)

    for stmt in tree.body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            safe = bindings.names[stmt.name] == 1 and stmt.name not in globals_written and not stmt.decorator_list and not dynamic
            function(stmt, safe)
        elif isinstance(stmt, ast.ClassDef):
            owner = f"{name}:{stmt.name}"
            safe = bindings.names[stmt.name] == 1 and stmt.name not in globals_written and not stmt.decorator_list and not dynamic and not stmt.keywords and not getattr(stmt, "type_params", ())
            class_bindings = _Bindings()
            for part in stmt.body:
                class_bindings.visit(part)
            base_parts = tuple(_parts(base) for base in stmt.bases)
            hazards = {"__getattr__", "__getattribute__", "__setattr__", "__new__", "__init_subclass__", "__slots__"}
            lookup = safe and len(base_parts) <= 1 and all(base_parts) and not (hazards & class_bindings.names.keys()) and not class_bindings.star
            # Keep class identity separate from method bodies so edits to a method
            # do not mark every constructor as changed.
            header = ast.ClassDef(name=stmt.name, bases=stmt.bases, keywords=stmt.keywords, decorator_list=stmt.decorator_list,
                                  body=[part for part in stmt.body if not isinstance(part, (ast.FunctionDef, ast.AsyncFunctionDef))])
            symbols.append(Symbol(owner, name, stmt.name, location(path, stmt), Signature(()), _fingerprint(header), safe, "CLASS"))
            instance_writes = set()
            for part in stmt.body:
                if not isinstance(part, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                decorators = tuple(_parts(d) for d in part.decorator_list)
                kind = "INSTANCE"
                known = not decorators
                if decorators in {(("staticmethod",),), (("classmethod",),)} and decorators[0][0] not in bindings.names and decorators[0][0] not in class_bindings.names:
                    kind = "STATIC" if decorators[0][0] == "staticmethod" else "CLASS"
                    known = True
                method_safe = safe and class_bindings.names[part.name] == 1 and known
                function(part, method_safe, owner, kind)
                if kind in {"INSTANCE", "CLASS"}:
                    positional = part.args.posonlyargs + part.args.args
                    if positional:
                        first = positional[0].arg
                        instance_writes.update(w[1] for n in ast.walk(part) if len(w := _writes(n)) == 2 and w[0] == first)
                        if any(isinstance(n, ast.Attribute) and _parts(n) == (first, "__dict__") for n in ast.walk(part)):
                            instance_writes.add("*")
            classes.append(ClassInfo(owner, base_parts, tuple(sorted(class_bindings.names)), tuple(sorted(instance_writes)), lookup))
            if not lookup:
                diagnostics.append(Diagnostic(location(path, stmt), "class hierarchy or dynamic attribute lookup not fully modeled", owner))
        elif isinstance(stmt, ast.Import):
            for alias in stmt.names:
                local = alias.asname or alias.name.split(".")[0]
                safe = bindings.names[local] == 1 and local not in globals_written and not dynamic
                prefix = (alias.asname,) if alias.asname else tuple(alias.name.split("."))
                imports.append(ImportBinding(name, local, alias.name, None, location(path, stmt), safe, prefix))
        elif isinstance(stmt, ast.ImportFrom):
            base = _import_base(name, path, stmt)
            for alias in stmt.names:
                local = alias.asname or alias.name
                if alias.name == "*" or not base:
                    diagnostics.append(Diagnostic(location(path, stmt), "wildcard or invalid relative import not resolved", local))
                    continue
                safe = bindings.names[local] == 1 and local not in globals_written and not dynamic
                imports.append(ImportBinding(name, local, base, alias.name, location(path, stmt), safe, (local,)))
        else:
            module_calls.visit(stmt)
    calls.extend(module_calls.calls)
    diagnostics.extend(module_calls.diagnostics)
    return Module(name, path, _fingerprint(text.encode()), loc, tuple(symbols), tuple(imports), tuple(calls),
                  tuple(diagnostics), tuple(sorted(set(bindings.names) | globals_written)), dynamic, possible_writes, tuple(classes))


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
