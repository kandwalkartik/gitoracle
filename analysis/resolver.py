"""Resolve supported Python bindings and distinguish exact from virtual dispatch."""
from __future__ import annotations

import builtins
from collections import Counter

from .models import Diagnostic, Edge, MissingCall, Module, Resolution, ResolvedCall, ResolvedImport, Snapshot, Symbol


def unique_modules(snapshot: Snapshot) -> dict[str, Module]:
    counts = Counter(m.name for m in snapshot.modules)
    return {m.name: m for m in snapshot.modules if counts[m.name] == 1}


def unique_symbols(snapshot: Snapshot) -> dict[str, Symbol]:
    symbols = [s for m in unique_modules(snapshot).values() for s in m.symbols]
    counts = Counter(s.id for s in symbols)
    # A duplicated class also makes every method under that owner ambiguous.
    return {s.id: s for s in symbols if counts[s.id] == 1 and (not s.owner_class or counts[s.owner_class] == 1)}


def potentially_mutated(symbol: str, patches: set[str]) -> bool:
    module, _, name = symbol.partition(":")
    parts = name.split(".")
    return symbol in patches or f"{module}:*" in patches or any(
        f"{module}:{'.'.join(parts[:i])}" in patches or f"{module}:{'.'.join(parts[:i])}.*" in patches
        for i in range(1, len(parts))
    )


def resolve(snapshot: Snapshot) -> Resolution:
    modules, symbols = unique_modules(snapshot), unique_symbols(snapshot)
    classes = {c.id: c for m in modules.values() for c in m.classes if c.id in symbols}
    patches = {symbol for module in snapshot.modules for symbol in module.possible_attribute_writes}
    edges, calls, imports, diagnostics, missing = [], [], [], list(snapshot.diagnostics), []
    aliases = {name: {} for name in modules}
    # Unresolved imports must also block fallback to unrelated local functions.
    bound_aliases = {name: {b.alias for b in m.imports} for name, m in modules.items()}

    def patched(symbol: str) -> bool:
        return potentially_mutated(symbol, patches)

    def safe_symbol(symbol: str) -> bool:
        s = symbols.get(symbol)
        return bool(s and s.safe_binding and not patched(symbol))

    def safe_module(name: str) -> bool:
        return name in modules and not modules[name].dynamic_bindings and not patched(f"{name}:__getattr__")

    def no_module_name(module: str, name: str) -> bool:
        return (safe_module(module) and name not in modules[module].bound_names
                and f"{module}.{name}" not in modules and not patched(f"{module}:{name}"))

    for module in modules.values():
        diagnostics.extend(module.diagnostics)
        for symbol in module.symbols:
            if symbol.id in symbols:
                edges.append(Edge(symbol.owner_class or f"module:{module.name}", symbol.id, "contains", symbol.location))
        for binding in module.imports:
            target_id = f"{binding.target_module}:{binding.target_name}" if binding.target_name else f"module:{binding.target_module}"
            if not binding.safe_binding:
                diagnostics.append(Diagnostic(binding.location, "import binding ambiguous or dynamic", binding.alias))
                continue
            if binding.target_name is None:
                usable = safe_module(binding.target_module)
            elif safe_symbol(target_id):
                usable = True
            else:
                # from package import submodule: only if it is an indexed module
                # and the package does not bind the name to something else.
                submodule = f"{binding.target_module}.{binding.target_name}"
                usable = (safe_module(submodule) and safe_module(binding.target_module)
                          and binding.target_name not in modules[binding.target_module].bound_names
                          and not patched(target_id))
                if usable:
                    target_id = f"module:{submodule}"
            if usable:
                imports.append(ResolvedImport(binding, target_id))
                aliases[module.name][binding.prefix or (binding.alias,)] = target_id
                edges.append(Edge(f"module:{module.name}", target_id, "imports", binding.location))
            else:
                diagnostics.append(Diagnostic(binding.location, "import target not uniquely resolved within snapshot", target_id))

    def reference(module: str, parts: tuple[str, ...]) -> tuple[str | None, tuple[str, ...]]:
        """Resolve a module/class/function prefix and return remaining attributes."""
        if not parts:
            return None, ()
        for size in range(len(parts), 0, -1):
            target = aliases[module].get(parts[:size])
            if target:
                rest = parts[size:]
                if target.startswith("module:") and rest:
                    target_module = target.split(":", 1)[1]
                    return f"{target_module}:{rest[0]}", rest[1:]
                return target, rest
        if parts[0] in bound_aliases[module]:
            return None, ()
        return f"{module}:{parts[0]}", parts[1:]

    def class_reference(module: str, parts: tuple[str, ...]) -> str | None:
        target, rest = reference(module, parts)
        return target if target in classes and not rest and safe_symbol(target) else None

    def hierarchy(class_id: str) -> tuple[str, ...] | None:
        chain, seen = [], set()
        while class_id not in seen:
            info = classes.get(class_id)
            if (not info or not info.safe_lookup or not safe_symbol(class_id)
                    or any(patched(f"{class_id}.{name}") for name in ("__getattr__", "__getattribute__", "__new__", "__setattr__", "__bases__", "__slots__"))):
                return None
            chain.append(class_id)
            seen.add(class_id)
            if not info.bases:
                return tuple(chain)
            base = info.bases[0]
            module = symbols[class_id].module
            if base == ("object",) and "object" not in modules[module].bound_names:
                return tuple(chain)
            parent = class_reference(module, base)
            if not parent:
                return None
            class_id = parent
        return None

    chains = {class_id: hierarchy(class_id) for class_id in classes}
    for class_id, chain in chains.items():
        if chain and len(chain) > 1:
            edges.append(Edge(class_id, chain[1], "inherits", symbols[class_id].location))

    def method(class_id: str, name: str, instance: bool) -> tuple[Symbol | None, bool]:
        """Return method and whether absence can be established in supported MRO."""
        chain = chains.get(class_id)
        if not chain:
            return None, False
        # An instance attribute assigned anywhere in the known hierarchy can
        # shadow any inherited descriptor. Likewise direct class patches.
        if any(patched(f"{owner}.{name}") for owner in chain):
            return None, False
        if instance and any(name in classes[owner].instance_writes or "*" in classes[owner].instance_writes for owner in chain):
            return None, False
        for owner in chain:
            if name in classes[owner].bound_names:
                target_id = f"{owner}.{name}"
                target = symbols.get(target_id)
                return (target, False) if target and safe_symbol(target_id) else (None, False)
        # object methods and magic behavior are outside the deletion rule.
        return None, name not in dir(object)

    for module in modules.values():
        for call in module.calls:
            subject = ".".join(call.parts) or "<dynamic expression>"
            reason, target, implicit_args, receiver_class = None, None, 0, None
            certain = True
            if call.caller.startswith("module:"):
                reason = "module-level call order not modeled"
            elif call.caller not in symbols or not symbols[call.caller].safe_binding:
                reason = "caller binding is ambiguous or dynamic"
            elif not call.parts:
                reason = "complex call expression not resolved"
            elif call.receiver_self or call.receiver_type:
                caller = symbols[call.caller]
                receiver_class = caller.owner_class if call.receiver_self else class_reference(module.name, call.receiver_type)
                if receiver_class:
                    instance = not call.receiver_self or caller.method_kind == "INSTANCE"
                    target, absent = method(receiver_class, call.parts[-1], instance)
                    certain = not call.receiver_self
                    if target:
                        implicit_args = int(target.method_kind == "CLASS" or (instance and target.method_kind == "INSTANCE"))
                        if not certain:
                            diagnostics.append(Diagnostic(call.location, "virtual self/cls dispatch may select an override; compatibility not verified", subject))
                    elif absent and certain:
                        missing.append(MissingCall(call, receiver_class, call.parts[-1]))
                if not target:
                    reason = "receiver class or method not uniquely resolved"
            elif call.shadowed:
                reason = "call name shadowed by a local or explicit global binding"
            else:
                ref, rest = reference(module.name, call.parts)
                if ref in classes and safe_symbol(ref):
                    receiver_class = ref
                    if not rest:
                        # Constructor calls also depend on the class definition.
                        if chains.get(ref):
                            edges.append(Edge(call.caller, ref, "constructs", call.location))
                            target, absent = method(ref, "__init__", True)
                            if target and target.method_kind == "INSTANCE":
                                implicit_args = 1
                            elif target:
                                target = None
                                reason = "nonstandard constructor not resolved"
                            elif all("__init__" not in classes[c].bound_names and "__init__" not in classes[c].instance_writes and "*" not in classes[c].instance_writes and not patched(f"{c}.__init__") for c in chains[ref]):
                                # object.__init__ exists; no invented signature.
                                if call.positional or call.keywords or call.expanded:
                                    diagnostics.append(Diagnostic(call.location, "implicit object constructor signature not checked", subject))
                                continue
                        if not target and not reason:
                            reason = "constructor hierarchy or binding not resolved"
                    elif len(rest) == 1:
                        target, absent = method(ref, rest[0], False)
                        if target:
                            implicit_args = int(target.method_kind == "CLASS")
                        elif absent:
                            missing.append(MissingCall(call, ref, rest[0]))
                    else:
                        reason = "complex class attribute call not resolved"
                elif ref and not rest and safe_symbol(ref):
                    target = symbols[ref]
                elif ref and not rest and not ref.startswith("module:") and ":" in ref:
                    owner, member = ref.split(":", 1)
                    if no_module_name(owner, member) and member not in vars(builtins):
                        missing.append(MissingCall(call, f"module:{owner}", member))
                if not target and not reason:
                    reason = "call target external, dynamic, or not uniquely resolved"
            if reason:
                diagnostics.append(Diagnostic(call.location, reason, subject))
                continue
            assert target is not None
            edges.append(Edge(call.caller, target.id, "calls", call.location))
            if call.expanded:
                diagnostics.append(Diagnostic(call.location, "star argument expansion; signature binding not checked", subject))
            calls.append(ResolvedCall(call, target, implicit_args, certain, receiver_class))
    return Resolution(tuple(sorted(set(edges), key=lambda e: (e.source, e.target, e.kind, e.location.path, e.location.line))),
                      tuple(calls), tuple(imports), tuple(diagnostics), tuple(missing))
