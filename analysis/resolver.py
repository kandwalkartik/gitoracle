"""Resolve a conservative subset of static imports and direct function calls."""
from __future__ import annotations

from collections import Counter

from .models import Diagnostic, Edge, Module, Resolution, ResolvedCall, ResolvedImport, Snapshot, Symbol


def unique_modules(snapshot: Snapshot) -> dict[str, Module]:
    counts = Counter(m.name for m in snapshot.modules)
    return {m.name: m for m in snapshot.modules if counts[m.name] == 1}


def unique_symbols(snapshot: Snapshot) -> dict[str, Symbol]:
    symbols = [s for m in unique_modules(snapshot).values() for s in m.symbols]
    counts = Counter(s.id for s in symbols)
    return {s.id: s for s in symbols if counts[s.id] == 1}


def resolve(snapshot: Snapshot) -> Resolution:
    modules, symbols = unique_modules(snapshot), unique_symbols(snapshot)
    patched = {symbol for module in snapshot.modules for symbol in module.possible_attribute_writes}
    edges, calls, imports, diagnostics = [], [], [], list(snapshot.diagnostics)
    for module in modules.values():
        diagnostics.extend(module.diagnostics)
        aliases = {}
        for symbol in module.symbols:
            if symbol.id in symbols:
                edges.append(Edge(f"module:{module.name}", symbol.id, "contains", symbol.location))
        for binding in module.imports:
            target_id = f"{binding.target_module}:{binding.target_name}" if binding.target_name else f"module:{binding.target_module}"
            target_module = modules.get(binding.target_module)
            target_symbol = symbols.get(target_id)
            if not binding.safe_binding:
                diagnostics.append(Diagnostic(binding.location, "import binding ambiguous or dynamic", binding.alias))
                continue
            if target_module and binding.target_name is None:
                imports.append(ResolvedImport(binding, target_id))
                aliases[binding.alias] = (binding, target_id)
                edges.append(Edge(f"module:{module.name}", target_id, "imports", binding.location))
            elif target_symbol and target_symbol.safe_binding and target_id not in patched:
                imports.append(ResolvedImport(binding, target_id))
                aliases[binding.alias] = (binding, target_id)
                edges.append(Edge(f"module:{module.name}", target_id, "imports", binding.location))
            else:
                diagnostics.append(Diagnostic(binding.location, "import target not uniquely resolved within snapshot", target_id))
        for call in module.calls:
            subject = ".".join(call.parts) or "<dynamic expression>"
            reason = None
            target = None
            if call.caller.startswith("module:"):
                reason = "module-level call order not modeled in M1"
            elif call.caller not in symbols or not symbols[call.caller].safe_binding:
                reason = "caller binding is ambiguous or dynamic"
            elif call.shadowed:
                reason = "call name shadowed by a local or explicit global binding"
            elif not call.parts or len(call.parts) > 2:
                reason = "complex call expression not resolved in M1"
            else:
                alias = aliases.get(call.parts[0])
                if alias:
                    binding, target_id = alias
                    if len(call.parts) == 1 and binding.target_name is not None:
                        target = symbols.get(target_id)
                    elif len(call.parts) == 2 and binding.target_name is None:
                        target = symbols.get(f"{binding.target_module}:{call.parts[1]}")
                elif len(call.parts) == 1:
                    target = symbols.get(f"{module.name}:{call.parts[0]}")
                if target and target.id in patched:
                    reason = "possible imported-module attribute mutation; binding uncertain"
                elif not target or not target.safe_binding:
                    reason = "call target external, dynamic, or not uniquely resolved"
            if reason:
                diagnostics.append(Diagnostic(call.location, reason, subject))
                continue
            assert target is not None
            # The edge remains useful even when argument expansion prevents binding.
            edges.append(Edge(call.caller, target.id, "calls", call.location))
            if call.expanded:
                diagnostics.append(Diagnostic(call.location, "star argument expansion; signature binding not checked", subject))
            calls.append(ResolvedCall(call, target))
    # Aliased module-symbol import targets are internal only; unresolved entries
    # remain diagnostics, never invented dependency edges.
    return Resolution(tuple(sorted(set(edges), key=lambda e: (e.source, e.target, e.kind, e.location.path, e.location.line))),
                      tuple(calls), tuple(imports), tuple(diagnostics))
