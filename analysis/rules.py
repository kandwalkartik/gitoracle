"""Static compatibility rules. Evidence is conditional on the supported binding model."""
from __future__ import annotations

from .models import Change, Finding, Resolution, Snapshot, Status
from .resolver import potentially_mutated, unique_modules, unique_symbols


def signature_findings(changes: tuple[Change, ...], base: Resolution, head: Resolution) -> tuple[Finding, ...]:
    modified = {c.symbol: c for c in changes if c.signature_changed and c.before and c.after
                and c.before.safe_binding and c.after.safe_binding}
    old_targets = {(r.call.caller, r.call.parts, r.target.id, r.receiver_class, r.implicit_args)
                   for r in base.calls if r.certain and not r.call.expanded}
    findings = []
    for resolution in head.calls:
        call, target = resolution.call, resolution.target
        change = modified.get(target.id)
        if (not change or call.expanded or not resolution.certain
                or (call.caller, call.parts, target.id, resolution.receiver_class, resolution.implicit_args) not in old_targets):
            continue
        assert change.before is not None
        if change.before.method_kind != target.method_kind or change.before.kind != target.kind:
            continue
        argc = call.positional + resolution.implicit_args
        old_error = change.before.signature.binding_error(argc, call.keywords)
        new_error = target.signature.binding_error(argc, call.keywords)
        if old_error is None and new_error is not None:
            findings.append(Finding(
                "PY_SIGNATURE_INCOMPATIBLE", Status.VERIFIED_STATIC, "HIGH", call.caller,
                f"Call to {target.id} binds against the base signature but not the head signature: {new_error}.",
                (change.before.location,), (target.location, call.location),
            ))
    return tuple(findings)


def removed_import_findings(base: Snapshot, head: Snapshot, baseline_resolution: Resolution) -> tuple[Finding, ...]:
    """Check unchanged explicit from-imports of previously resolved functions.

    Require the target module to be present and statically non-dynamic in head;
    absent/unparsed modules, alternate bindings and possible submodules are
    deliberately not declared broken.
    """
    before, after = unique_symbols(base), unique_symbols(head)
    head_modules = unique_modules(head)
    patched = {symbol for module in head.modules for symbol in module.possible_attribute_writes}
    base_imports = {(i.binding.owner, i.binding.alias, i.binding.target_module, i.binding.target_name): i
                    for i in baseline_resolution.imports if i.binding.target_name}
    findings = []
    for module in head_modules.values():
        for binding in module.imports:
            key = (binding.owner, binding.alias, binding.target_module, binding.target_name)
            old_import = base_imports.get(key)
            if not old_import or not binding.safe_binding or binding.target_name is None:
                continue
            target = before.get(old_import.target)
            target_module = head_modules.get(binding.target_module)
            if not target or target.id in after or potentially_mutated(target.id, patched) or potentially_mutated(f"{binding.target_module}:__getattr__", patched) or not target_module or target_module.dynamic_bindings:
                continue
            if binding.target_name in target_module.bound_names:
                continue
            if f"{binding.target_module}.{binding.target_name}" in head_modules:
                continue
            findings.append(Finding(
                ("PY_REMOVED_IMPORTED_CLASS" if target.kind == "CLASS" else "PY_REMOVED_IMPORTED_FUNCTION"), Status.VERIFIED_STATIC, "HIGH", f"module:{module.name}",
                f"Explicit import of {target.id} was present in base but the name has no recognized binding in head.",
                (target.location, old_import.binding.location), (binding.location, target_module.location),
            ))
    return tuple(findings)


def removed_call_findings(changes: tuple[Change, ...], base: Resolution, head: Resolution, head_snapshot: Snapshot) -> tuple[Finding, ...]:
    """Require a previously resolved call and an explicitly absent head binding."""
    removed = {c.symbol for c in changes if c.kind == "REMOVED"}
    old = {}
    for r in base.calls:
        if r.certain and r.target.id in removed:
            anchor = r.receiver_class or f"module:{r.target.module}"
            old[(r.call.caller, r.call.parts, anchor, r.call.parts[-1])] = r
    locations = {s.id: s.location for s in unique_symbols(head_snapshot).values()}
    locations.update({f"module:{m.name}": m.location for m in unique_modules(head_snapshot).values()})
    findings = []
    for candidate in head.missing_calls:
        call = candidate.call
        match = old.get((call.caller, call.parts, candidate.anchor, candidate.name))
        if not match or candidate.anchor not in locations:
            continue
        findings.append(Finding(
            "PY_REMOVED_CALLED_SYMBOL", Status.VERIFIED_STATIC, "HIGH", call.caller,
            f"Previously resolved call to {match.target.id} has no recognized binding on {candidate.anchor} in head.",
            (match.target.location, match.call.location), (locations[candidate.anchor], call.location),
        ))
    return tuple(findings)
