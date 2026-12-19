"""Static compatibility rules. Evidence is conditional on M1's binding model."""
from __future__ import annotations

from .models import Change, Finding, Resolution, Snapshot, Status
from .resolver import unique_modules, unique_symbols


def signature_findings(changes: tuple[Change, ...], head: Resolution) -> tuple[Finding, ...]:
    modified = {c.symbol: c for c in changes if c.signature_changed and c.before and c.after
                and c.before.safe_binding and c.after.safe_binding}
    findings = []
    for resolution in head.calls:
        call, target = resolution.call, resolution.target
        change = modified.get(target.id)
        if not change or call.expanded:
            continue
        assert change.before is not None
        old_error = change.before.signature.binding_error(call.positional, call.keywords)
        new_error = target.signature.binding_error(call.positional, call.keywords)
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
            if not target or target.id in after or target.id in patched or not target_module or target_module.dynamic_bindings:
                continue
            if binding.target_name in target_module.bound_names:
                continue
            if f"{binding.target_module}.{binding.target_name}" in head_modules:
                continue
            findings.append(Finding(
                "PY_REMOVED_IMPORTED_FUNCTION", Status.VERIFIED_STATIC, "HIGH", f"module:{module.name}",
                f"Explicit import of {target.id} was present in base but the name has no recognized binding in head.",
                (target.location, old_import.binding.location), (binding.location, target_module.location),
            ))
    return tuple(findings)
